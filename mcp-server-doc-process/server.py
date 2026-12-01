"""MCP server (streamable HTTP, /mcp) exposing document Q&A and document generation over a NextWave instance.

    python server.py        # 0.0.0.0:$PORT (8000); MCP at /mcp, health at /health

Tools are asynchronous (a Q&A or generation takes minutes): ask_document / generate_document return a job_id,
get_result(job_id) returns the status and, when done, the answer or the generated file.

Environment (read from .env.instance next to this file, or the process env):
    SNC_HOST, SNC_PROTOCOL, INSTANCE_NAME, NW_USERNAME, NW_PASSWORD, OAUTH_CLIENT_ID, OAUTH_REDIRECT_URI,
    DEPLOYMENT_DOC_ID, VERIFY_SSL
    NW_USERNAME_POOL   comma list of accounts, one concurrent job each (default: just NW_USERNAME)
    MCP_TOKEN          if set, every /mcp request must send "Authorization: Bearer <MCP_TOKEN>"
    PORT, ALLOWED_HOSTS
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import queue
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402
from dotenv import load_dotenv  # noqa: E402
from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402
from mcp.types import BlobResourceContents, EmbeddedResource, TextContent  # noqa: E402
from starlette.middleware.base import BaseHTTPMiddleware  # noqa: E402
from starlette.responses import JSONResponse, PlainTextResponse  # noqa: E402

load_dotenv(ROOT / ".env.instance")

from nextwave import NextWaveClient, NextWaveConfig  # noqa: E402
from nextwave.aia import AiaTraceConfig  # noqa: E402

import docgen as dg  # noqa: E402
from qna import ask_one  # noqa: E402

OUTPUT_DIR = ROOT / "output"          # output/qna/<timestamp>__<job>.json, output/docgen/<timestamp>__<job>/<file>
MAX_FILE_BYTES = 50 * 1024 * 1024
FORMATS = {"pptx": ("PowerPoint", "ppt.json"), "pdf": ("PDF", "pdf.json"), "docx": ("Word document", None)}
MIME = {
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


class _Tee:
    """Mirror stdout/stderr (all server, qna and docgen log lines) into output/logs/server.log."""
    def __init__(self, stream, fh):
        self.stream, self.fh = stream, fh

    def write(self, data):
        self.stream.write(data)
        self.fh.write(data)
        self.fh.flush()

    def flush(self):
        self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


def _start_file_log() -> None:
    d = OUTPUT_DIR / "logs"
    d.mkdir(parents=True, exist_ok=True)
    fh = open(d / "server.log", "a", buffering=1)
    sys.stdout, sys.stderr = _Tee(sys.stdout, fh), _Tee(sys.stderr, fh)


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


# ------------------------------------------------------------------------------------------ accounts / clients
ACCOUNTS = [u.strip() for u in (os.getenv("NW_USERNAME_POOL") or os.getenv("NW_USERNAME", "")).split(",") if u.strip()]
_free_accounts: "queue.Queue[str]" = queue.Queue()
for _u in ACCOUNTS:
    _free_accounts.put(_u)
_clients: dict[str, NextWaveClient] = {}
_clients_lock = threading.Lock()


def _config(username: str) -> NextWaveConfig:
    host = os.environ["SNC_HOST"]
    return NextWaveConfig(
        snc_host=host,
        snc_protocol=os.getenv("SNC_PROTOCOL", "https"),
        instance_name=os.getenv("INSTANCE_NAME") or host.split(".")[0],
        username=username,
        password=os.environ["NW_PASSWORD"],
        oauth_client_id=os.getenv("OAUTH_CLIENT_ID", "46e42d08770746f1802167828fcc6132"),
        oauth_redirect_uri=os.getenv("OAUTH_REDIRECT_URI", "/api/snc/aiexauth/oauth/authorize"),
        deployment_doc_id=os.getenv("DEPLOYMENT_DOC_ID", ""),
        verify_ssl=os.getenv("VERIFY_SSL", "false").lower() in ("1", "true", "yes"),
        stream_timeout=1200,
        idle_timeout=360,
    )


def _connect(username: str) -> NextWaveClient:
    client = NextWaveClient(_config(username), trace_cfg=AiaTraceConfig(fetch_genai_logs=False, poll_attempts=15, poll_interval=2.0))
    client.connect()
    log(f"connected as {username}")
    return client


def _client_for(username: str, fresh: bool = False) -> NextWaveClient:
    with _clients_lock:
        if fresh or username not in _clients:
            _clients[username] = _connect(username)
        return _clients[username]


def _with_account(fn):
    """Run fn(client) holding one account exclusively (the backend locks per account); reconnect once on a stale session."""
    username = _free_accounts.get()
    try:
        try:
            return fn(_client_for(username))
        except Exception as e:  # noqa: BLE001
            if dg.is_stale_session_error(e):
                log(f"stale session for {username}, reconnecting")
                return fn(_client_for(username, fresh=True))
            raise
    finally:
        _free_accounts.put(username)


# ------------------------------------------------------------------------------------------ jobs
WORK_DIR = Path(tempfile.mkdtemp(prefix="docqna_mcp_"))
_jobs: dict[str, dict] = {}
_jobs_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=max(1, len(ACCOUNTS)), thread_name_prefix="job")


def _submit(kind: str, work) -> str:
    job_id = uuid.uuid4().hex[:12]
    with _jobs_lock:
        _jobs[job_id] = {"job_id": job_id, "kind": kind, "status": "queued", "created": time.time()}

    def run():
        _jobs[job_id]["status"] = "running"
        try:
            _jobs[job_id].update(work(job_id))
            _jobs[job_id]["status"] = "done"
        except Exception as e:  # noqa: BLE001
            _jobs[job_id].update(status="failed", error=f"{type(e).__name__}: {e}")
            log(f"job {job_id} failed: {e}")
        _jobs[job_id]["finished"] = time.time()

    _pool.submit(run)
    return job_id


def _stage_source(job_id: str, file_base64: str, file_name: str, context: str, file_path: str = "") -> Path:
    """Write the caller's file (or pasted text) into the job's own folder and return its path."""
    d = WORK_DIR / job_id / "src"
    d.mkdir(parents=True, exist_ok=True)
    if file_path:
        src = Path(file_path).expanduser()
        if not src.is_file():
            raise ValueError(f"file_path not found on the server machine: {src}")
        if src.stat().st_size > MAX_FILE_BYTES:
            raise ValueError(f"file is {src.stat().st_size} bytes; limit is {MAX_FILE_BYTES}")
        path = d / src.name
        path.write_bytes(src.read_bytes())
        return path
    if file_base64:
        name = Path(file_name or "").name
        if not name:
            raise ValueError("file_name (with extension) is required with file_base64")
        try:
            data = base64.b64decode(file_base64, validate=False)
        except (binascii.Error, ValueError) as e:
            raise ValueError(f"file_base64 is not valid base64: {e}") from e
        if len(data) > MAX_FILE_BYTES:
            raise ValueError(f"file is {len(data)} bytes; limit is {MAX_FILE_BYTES}")
        path = d / name
        path.write_bytes(data)
        return path
    if context.strip():
        path = d / "context.md"
        path.write_text(context, encoding="utf-8")
        return path
    raise ValueError("provide file_path, or file_base64+file_name, or context text")


# ------------------------------------------------------------------------------------------ tools
mcp = MCPServer(
    "doc-qna-docgen",
    instructions=(
        "Document Q&A and document generation on a ServiceNow NextWave instance. Both tools are asynchronous: "
        "call ask_document or generate_document, then poll get_result(job_id) every ~20s until status is done or failed. "
        "Jobs take 1-10 minutes."
    ),
)


@mcp.tool()
def ask_document(question: str, file_path: str = "", file_base64: str = "", file_name: str = "", context: str = "", include_trace: bool = False) -> dict:
    """Start a question about a document. Give the document as file_path (absolute path on the machine running this server; easiest),
    or file_base64 (base64 text) with file_name including its extension, or paste text in context. Returns {job_id}; poll get_result for the answer.
    include_trace=true also returns the code the agent ran in its sandbox against the file."""
    if not question.strip():
        raise ValueError("question is required")
    job_id = _submit("qna", lambda jid: _do_qna(jid, question, file_base64, file_name, context, include_trace, file_path))
    return {"job_id": job_id, "status": "queued"}


def _do_qna(job_id, question, file_base64, file_name, context, include_trace, file_path=""):  # trace is always fetched + saved
    src = _stage_source(job_id, file_base64, file_name, context, file_path)
    rec = _with_account(lambda c: ask_one(c, {"id": job_id, "file": str(src), "question": question}, True))
    if rec["error"]:
        raise RuntimeError(rec["error"])
    out = {"answer": rec["answer"], "elapsed_s": rec["elapsed_s"], "response_time_ms": rec["response_time_ms"]}
    full = {"thread_id": rec["thread_id"], "sandbox_runs": rec["runs"], "tool_calls": rec["tool_calls"], "trace": rec["trace"]}
    if include_trace:
        out["sandbox_runs"] = rec["runs"]
    qdir = OUTPUT_DIR / "qna"
    qdir.mkdir(parents=True, exist_ok=True)
    saved = qdir / f"{time.strftime('%Y%m%d_%H%M%S')}__{job_id}.json"
    saved.write_text(json.dumps({"job_id": job_id, "question": question, "file": file_path or file_name or "(pasted context)",
                                 **out, **full}, indent=2, ensure_ascii=False, default=str))
    out["saved_to"] = str(saved)
    return {"result": out}


@mcp.tool()
def generate_document(format: str, file_path: str = "", file_base64: str = "", file_name: str = "", context: str = "", instructions: str = "", output_dir: str = "") -> dict:
    """Start generating a document. format is pptx, pdf or docx. The source is a file (file_path on the server machine, or file_base64 + file_name) or pasted
    text (context). output_dir (optional, on the server machine) saves the generated file there. Key points are extracted first, then the document is generated from them; instructions (optional)
    carries the user's extra requirements (audience, tone, length, sections). Returns {job_id}; poll get_result for the file."""
    fmt = format.lower().lstrip(".")
    if fmt not in FORMATS:
        raise ValueError(f"format must be one of {sorted(FORMATS)}")
    job_id = _submit("docgen", lambda jid: _do_docgen(jid, fmt, file_base64, file_name, context, instructions, file_path, output_dir))
    return {"job_id": job_id, "status": "queued"}


def _turns_for(fmt: str, instructions: str) -> list[dict]:
    label, utt_file = FORMATS[fmt]
    if utt_file:
        turns = dg.load_turns(str(ROOT / "utterances" / utt_file))
    else:
        base = dg.load_turns(str(ROOT / "utterances" / "pdf.json"))
        gen = dict(base[1])
        gen.update(id="generate_docx", label="DOCX generation", save_as="docx",
                   utterance=gen["utterance"].replace("PDF", label).replace("page", "section"))
        turns = [base[0], gen]
    if instructions.strip():
        turns[-1]["utterance"] += f"\n\nAdditional requirements from the user: {instructions.strip()}"
    return turns


def _do_docgen(job_id, fmt, file_base64, file_name, context, instructions, file_path="", output_dir=""):
    src = _stage_source(job_id, file_base64, file_name, context, file_path)
    out_dir = WORK_DIR / job_id / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    turns = _turns_for(fmt, instructions)
    gdir = OUTPUT_DIR / "docgen" / f"{time.strftime('%Y%m%d_%H%M%S')}__{job_id}"
    ok = _with_account(lambda c: dg.process_one(c, src, out_dir, turns, dump_dir=gdir))
    files = [p for p in out_dir.iterdir() if p.is_file()]
    if not ok or not files:
        raise RuntimeError("generation failed: the agent returned no file (see server log)")
    f = files[0]
    result = {"file_name": f.name, "bytes": f.stat().st_size}
    gdir.mkdir(parents=True, exist_ok=True)
    (gdir / f.name).write_bytes(f.read_bytes())
    result["saved_to"] = str(gdir / f.name)
    if output_dir:
        dest = Path(output_dir).expanduser()
        dest.mkdir(parents=True, exist_ok=True)
        (dest / f.name).write_bytes(f.read_bytes())
        result["also_saved_to"] = str(dest / f.name)
    return {"result": result, "file_path": str(f)}


@mcp.tool()
def get_result(job_id: str):
    """Status of a job started by ask_document / generate_document. status is queued, running, done or failed.
    When done: Q&A returns the answer; generation returns the file as an embedded resource (base64)."""
    job = _jobs.get(job_id)
    if job is None:
        raise ValueError(f"unknown job_id {job_id} (jobs are lost when the server restarts)")
    summary = {k: job[k] for k in ("job_id", "kind", "status", "result", "error") if k in job}
    summary["age_s"] = round((job.get("finished") or time.time()) - job["created"], 1)
    blocks = [TextContent(type="text", text=json.dumps(summary, indent=2))]
    if job["status"] == "done" and job.get("file_path"):
        p = Path(job["file_path"])
        blocks.append(EmbeddedResource(type="resource", resource=BlobResourceContents(
            uri=f"file:///{p.name}", mimeType=MIME.get(p.suffix.lower(), "application/octet-stream"),
            blob=base64.b64encode(p.read_bytes()).decode())))
    return blocks


@mcp.tool()
def check_session() -> dict:
    """Log in with each configured account and report whether auth works against the instance."""
    out = {}
    for u in ACCOUNTS:
        try:
            c = _client_for(u, fresh=True)
            out[u] = f"ok session={c.session_id[:8]}"
        except Exception as e:  # noqa: BLE001
            out[u] = f"FAILED {type(e).__name__}: {e}"
    return {"instance": os.getenv("SNC_HOST"), "accounts": out}


# ------------------------------------------------------------------------------------------ app
class BearerAuth(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        token = os.getenv("MCP_TOKEN", "")
        if token and request.url.path != "/health" and request.headers.get("authorization") != f"Bearer {token}":
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)


hosts = [h.strip() for h in os.environ.get("ALLOWED_HOSTS", "").split(",") if h.strip()]
security = TransportSecuritySettings(enable_dns_rebinding_protection=bool(hosts), allowed_hosts=hosts, allowed_origins=["*"])
app = mcp.streamable_http_app(stateless_http=True, json_response=True, transport_security=security,
                              max_request_body_size=30 * 1024 * 1024)
app.add_middleware(BearerAuth)


async def health(request):
    return PlainTextResponse("ok")


app.add_route("/health", health, methods=["GET"])

if __name__ == "__main__":
    _start_file_log()
    log(f"accounts={ACCOUNTS} instance={os.getenv('SNC_HOST')} auth={'on' if os.getenv('MCP_TOKEN') else 'OFF'}")
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
