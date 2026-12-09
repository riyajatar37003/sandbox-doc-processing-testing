"""Multi-turn document generation on one NextWave thread: extract key points from the source, then generate a
PPTX / PDF / DOCX and download the file the agent attaches. Turns come from utterances/*.json."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from nextwave import NextWaveClient
from nextwave.models import NextWaveError
from nextwave.parsing import extract_file_attachments
from qna import extract_all_tool_calls, extract_tool_runs

HERE = Path(__file__).resolve().parent


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load_turns(utterances_file: str | Path) -> list[dict[str, Any]]:
    turns = json.loads(Path(utterances_file).read_text())["turns"]
    for i, t in enumerate(turns):
        t.setdefault("id", f"turn{i + 1}")
        t.setdefault("attach_source_file", False)
        t.setdefault("expect_file_attachment", False)
    return turns


def is_stale_session_error(exc: Exception) -> bool:
    """The OAuth token is fetched once at connect() and never refreshed; when it goes stale the thread-create SSE
    returns a handshake error (code 100-102-1000). The caller reconnects and retries."""
    text = str(exc).lower()
    return isinstance(exc, NextWaveError) and ("handshake" in text or "100-102-1000" in text)


def process_one(client: NextWaveClient, source_path: Path, output_dir: Path, turns: list[dict[str, Any]],
                dump_dir: Path | None = None) -> bool:
    """Run every turn on one thread; save the file from the (single) turn that expects an attachment as
    <output_dir>/<source_stem>.<ext>. Returns True on success."""
    thread_id: str | None = None
    transcript: list[dict[str, Any]] = []

    def _dump(ok: bool) -> bool:
        """Write ONE log.json (turn replies, bash runs, all tool calls, full trace) to dump_dir."""
        if dump_dir is None:
            return ok
        dump_dir.mkdir(parents=True, exist_ok=True)
        log_doc: dict[str, Any] = {"ok": ok, "thread_id": thread_id, "turns": transcript,
                                   "sandbox_runs": [], "tool_calls": [], "trace": {}}
        if thread_id:
            try:
                trace = client.fetch_trace(thread_id).to_dict()
                log_doc.update(trace=trace, sandbox_runs=extract_tool_runs(trace), tool_calls=extract_all_tool_calls(trace))
            except Exception as e:  # noqa: BLE001
                log_doc["trace_error"] = f"{type(e).__name__}: {e}"
        (dump_dir / "log.json").write_text(json.dumps(log_doc, indent=2, default=str, ensure_ascii=False))
        return ok

    for i, turn in enumerate(turns, 1):
        log(f"  Turn {i}/{len(turns)} [{turn['id']}]")
        attach = [str(source_path)] if turn["attach_source_file"] else None
        result = client.send_message(turn["utterance"], thread_id=thread_id, attachment_files=attach)
        transcript.append({"turn_id": turn["id"], "utterance": turn["utterance"], "reply": result.response_text,
                           "ok": result.ok, "error": result.error, "ttfb_ms": result.ttfb_ms,
                           "response_time_ms": result.response_time_ms})
        if not result.ok:
            log(f"  FAILED turn '{turn['id']}': {result.error}")
            return _dump(False)
        thread_id = result.thread_id
        log(f"    reply: {len(result.response_text)} chars")
        if not turn["expect_file_attachment"]:
            continue

        files = extract_file_attachments(result.events)
        wanted_ext = (turn.get("save_as") or "").lower()
        matched = [f for f in files if f.get("title", "").lower().endswith(f".{wanted_ext}")] if wanted_ext else []
        chosen = matched[0] if matched else (files[0] if files else None)
        if chosen is None or not chosen.get("download_url"):
            log(f"  FAILED: turn '{turn['id']}' expected a file attachment but got none: {result.response_text[:300]}")
            return _dump(False)

        resp = client.requests_session.get(chosen["download_url"], headers={"X-UserToken": client.g_ck}, timeout=(10, 60))
        resp.raise_for_status()
        ext = Path(chosen.get("title") or "").suffix or ".bin"
        out_path = output_dir / f"{source_path.stem}{ext}"
        output_dir.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(resp.content)
        log(f"    saved -> {out_path} ({len(resp.content)} bytes)")
    return _dump(True)


def main() -> None:
    """CLI: generate a document from a source file.

        python docgen.py --file report.pdf --format pptx --out-dir out/
        python docgen.py --file report.pdf --format pptx --instructions "executive audience, 8 slides"
        python docgen.py --files a.pdf b.pdf --format pdf --out-dir out/
    """
    import argparse
    import sys

    here = Path(__file__).resolve().parent
    sys.path.insert(0, str(here))
    from dotenv import load_dotenv
    load_dotenv(here / ".env.instance")

    ap = argparse.ArgumentParser(description="Generate a PPTX / PDF / DOCX from a source document.")
    ap.add_argument("--file", help="source document")
    ap.add_argument("--files", nargs="+", help="several source documents")
    ap.add_argument("--format", default="pptx", choices=["pptx", "pdf", "docx"],
                    help="output format (default: pptx)")
    ap.add_argument("--instructions", default="",
                    help="extra requirements, e.g. 'executive audience, 8 slides max'")
    ap.add_argument("--out-dir", default="output/docgen_cli", help="where to save (default: output/docgen_cli)")
    a = ap.parse_args()

    sources = [Path(f).expanduser() for f in (a.files or ([a.file] if a.file else []))]
    if not sources:
        ap.error("need --file or --files")
    missing = [str(s) for s in sources if not s.is_file()]
    if missing:
        sys.exit(f"file not found: {missing[0]}")

    import server as S  # noqa: E402 -- needs the env loaded first

    turns = S._turns_for(a.format, a.instructions)
    log(f"format={a.format} turns={[t['id'] for t in turns]}"
        + (f" instructions={a.instructions!r}" if a.instructions else ""))

    out_dir = Path(a.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    failures = 0
    for i, src in enumerate(sources, 1):
        log(f"[{i}/{len(sources)}] {src.name}")
        dump = out_dir / src.stem if len(sources) > 1 else out_dir
        ok = S._with_account(lambda c, src=src, dump=dump: process_one(
            c, src, out_dir, turns, dump_dir=dump))
        failures += 0 if ok else 1
        log(f"  {'OK' if ok else 'FAILED'}")

    print(f"\n{len(sources) - failures}/{len(sources)} generated -> {out_dir}")
    print("files:", sorted(p.name for p in out_dir.iterdir()))
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
