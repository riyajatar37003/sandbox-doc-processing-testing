"""Claude calls on the gateway endpoint used by diagram2graph/src/netlist_extract.py.

    call_claude(system, user)  -> reply text      (used by router/labeler.py)
    call_judge(cases)          -> evaluations     (answer judge: same prompt, input and output
                                                   shape as the gpt-4.1 judge it replaced)

The endpoint URL and auth headers are read from that file's PROVIDERS["claude"] and
BASE_HEADERS as plain literals (ast.literal_eval -- none of its code is executed), so
the gateway key stays in that one file and is never copied here. Set
JUDGE_ENDPOINT_PY to point at another copy.

The gateway rejects the TLS handshake from Pythons built on old LibreSSL (the macOS
system Python 3.9 the harness runs under). There, each call runs this file under
Python 3.13 via `uv run` and talks to it over stdin/stdout, so the gateway key never
appears in a command line or a file.

    python3 claude_judge.py              # two-item judge smoke test
"""

from __future__ import annotations

import ast
import json
import os
import shutil
import ssl
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENDPOINT_PY = Path(os.getenv(
    "JUDGE_ENDPOINT_PY", str(HERE.parents[2] / "diagram2graph" / "src" / "netlist_extract.py")))
PROMPT_FILE = HERE / "prompts" / "judge_prompt.md"
TIMEOUT = 300
MAX_TOKENS = 8000
RETRIES = 4


class ContentFiltered(RuntimeError):
    """The gateway's content filter blocked the request: the model produced no output."""


class TruncatedReply(RuntimeError):
    """The reply hit maxTokens before the model finished (its reasoning counts against maxTokens)."""


OPENAI_MODEL = "gpt-5.4"  # pinned in the gateway URL path of PROVIDERS["openai"] in netlist_extract.py


def _endpoint(provider: str = "claude") -> tuple:
    found = {}
    for node in ast.parse(ENDPOINT_PY.read_text(encoding="utf-8")).body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id in ("BASE_HEADERS", "PROVIDERS")):
            found[node.targets[0].id] = ast.literal_eval(node.value)
    cfg = found["PROVIDERS"][provider]
    return cfg["url"], {**found["BASE_HEADERS"], **cfg["headers"]}


def model_name() -> str:
    return _endpoint()[0].rsplit("/", 1)[-1]


def _tls_too_old() -> bool:
    return ssl.OPENSSL_VERSION.startswith("LibreSSL 2")


def _post(system: str, user: str, max_tokens: int) -> str:
    import requests
    import urllib3

    urllib3.disable_warnings()  # the gateway is called with verify=False, as netlist_extract.py does
    url, headers = _endpoint()
    payload = {  # Bedrock Converse format, as netlist_extract.build_payload("claude", ...)
        "system": [{"text": system}],
        "messages": [{"role": "user", "content": [{"text": user}]}],
        "inferenceConfig": {"maxTokens": max_tokens},
    }
    last = None
    for attempt in range(1, RETRIES + 1):
        try:
            r = requests.post(url, headers=headers, json=payload, timeout=TIMEOUT, verify=False)
            if r.status_code == 429 or r.status_code >= 500:  # rate limit / gateway hiccup: retry
                last = RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
            elif r.status_code >= 400:
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
            else:
                data = r.json()
                if data.get("stopReason") == "content_filtered":  # blocked on input: a retry gets the same
                    raise ContentFiltered(f"{model_name()}: blocked by the gateway content filter")
                if data.get("stopReason") == "max_tokens":  # reasoning + answer ran past the limit
                    raise TruncatedReply(f"{model_name()}: reply cut off at maxTokens={max_tokens} "
                                         f"(outputTokens {data.get('usage', {}).get('outputTokens')}, incl. reasoning)")
                blocks = data["output"]["message"]["content"]
                return "".join(b.get("text", "") for b in blocks)
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
            last = e
        if attempt < RETRIES:
            time.sleep(10 * attempt)
    raise last


def _via_modern_python(request: dict) -> str:
    uv = os.getenv("UV_BIN") or shutil.which("uv") or "/usr/local/bin/uv"
    if not Path(uv).exists():
        raise RuntimeError(f"{ssl.OPENSSL_VERSION} cannot reach the Claude gateway and `uv` was not found")
    r = subprocess.run(
        [uv, "run", "--no-project", "--quiet", "--python", "3.13", "--with", "requests",
         "python", str(Path(__file__).resolve()), "--raw-stdin"],
        input=json.dumps(request), capture_output=True, text=True, timeout=TIMEOUT * RETRIES + 120,
    )
    if r.returncode != 0:
        if "ContentFiltered" in r.stderr:
            raise ContentFiltered(f"{model_name()}: blocked by the gateway content filter")
        if "TruncatedReply" in r.stderr:
            raise TruncatedReply(f"{model_name()}: reply cut off at maxTokens")
        raise RuntimeError(f"Claude subprocess failed (exit {r.returncode}): {r.stderr.strip()[-400:]}")
    return json.loads(r.stdout)["text"]


def call_claude(system: str, user: str, max_tokens: int = MAX_TOKENS) -> str:
    if _tls_too_old():
        return _via_modern_python({"system": system, "user": user, "max_tokens": max_tokens})
    return _post(system, user, max_tokens)


def call_openai(system: str, user: str) -> str:
    """GPT-5.4 on the same gateway (PROVIDERS["openai"], Azure chat-completions shape). No token
    limit is sent, as netlist_extract.py sends none for this provider."""
    import requests
    import urllib3

    if _tls_too_old():
        raise RuntimeError(f"{ssl.OPENSSL_VERSION} cannot reach the gateway; run under Python 3.10+")
    urllib3.disable_warnings()
    url, headers = _endpoint("openai")
    payload = {"messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    last = None
    for attempt in range(1, RETRIES + 1):
        try:
            r = requests.post(url, headers=headers, json=payload, timeout=TIMEOUT, verify=False)
            if r.status_code == 400 and "content_filter" in r.text:
                raise ContentFiltered(f"{OPENAI_MODEL}: blocked by the gateway content filter")
            if r.status_code == 429 or r.status_code >= 500:
                last = RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
            elif r.status_code >= 400:
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
            else:
                choice = r.json()["choices"][0]
                if choice.get("finish_reason") == "content_filter":
                    raise ContentFiltered(f"{OPENAI_MODEL}: reply blocked by the gateway content filter")
                return choice["message"].get("content") or ""
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
            last = e
        if attempt < RETRIES:
            time.sleep(10 * attempt)
    raise last


def parse_json(text: str):
    """First JSON object or array in a model reply (tolerates code fences and prose)."""
    text = text.strip()
    starts = [i for i in (text.find("{"), text.find("[")) if i >= 0]
    if not starts:
        raise ValueError(f"reply has no JSON: {text[:200]!r}")
    start = min(starts)
    end = text.rfind("}" if text[start] == "{" else "]")
    return json.loads(text[start:end + 1])


def call_judge(cases: list) -> list:
    user = json.dumps([
        {"question_id": c["case_id"], "question": c["question"],
         "predicted_answer": c["bot_response"], "ground_truth": c["gold_standard"]}
        for c in cases
    ], indent=2)
    return parse_json(call_claude(PROMPT_FILE.read_text(encoding="utf-8"), user))["evaluations"]


if __name__ == "__main__":
    if "--raw-stdin" in sys.argv:
        req = json.loads(sys.stdin.read())
        print(json.dumps({"text": _post(req["system"], req["user"], req["max_tokens"])}))
        sys.exit(0)
    print("model:", model_name())
    print(json.dumps(call_judge([
        {"case_id": "smoke-1", "question": "How many rows are in the CSV?",
         "bot_response": "The CSV has 3000 data rows.", "gold_standard": "3,000 data rows."},
        {"case_id": "smoke-2", "question": "What is the RTO for Tier 1?",
         "bot_response": "4 hours.", "gold_standard": "RTO 1 hour."},
    ]), indent=1))
