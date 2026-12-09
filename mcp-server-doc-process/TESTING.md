# Testing `docgen.py` and `qna.py`

Three ways to exercise the two code paths, cheapest first. Pick by what you are debugging.

| Route | Tests | Needs | Use when |
|---|---|---|---|
| **A. Direct Python** | `qna.ask_one` / `docgen.process_one` only | VPN + `.env.instance` | Debugging the NextWave calls, turns, or file download |
| **B. HTTP / curl** | + job queue, staging, result packaging | A running `server.py` | Debugging the MCP server itself |
| **C. Claude Code** | the whole chain as a user sees it | server + `claude mcp add` | Final check (see `README.md` §4) |

**Neither `docgen.py` nor `qna.py` has a CLI** — no `argparse`, no `__main__`. They are
library modules called by `server.py`, so route A imports and calls them.

All routes hit a live instance: **VPN must be up** and `.env.instance` must be filled in.
Check first:

```bash
cd mcp-server-doc-process
.venv/bin/python -c "
import sys; sys.path.insert(0,'.')
from dotenv import load_dotenv; load_dotenv('.env.instance')
import server as S
print(S.check_session())"
```

Expected: `{'instance': '...', 'accounts': {'<user>': 'ok session=xxxxxxxx'}}`.
`FAILED` here means credentials or VPN, and every route below will fail too.

---

## A. Direct Python (fastest, no server)

### A.1 `qna.py` — ask one question

```bash
cd mcp-server-doc-process
cat > /tmp/t_qna.py <<'PY'
import sys; sys.path.insert(0, ".")
from dotenv import load_dotenv; load_dotenv(".env.instance")
import server as S
from qna import ask_one

rec = S._with_account(lambda c: ask_one(
    c, {"id": "smoke", "file": sys.argv[1], "question": sys.argv[2]},
    True))                      # fetch_trace -- MUST be True or runs/tool_calls come back empty
print("ERROR :", rec["error"] or "none")
print("ANSWER:", (rec["answer"] or "")[:400])
print("elapsed_s:", rec["elapsed_s"], "| sandbox runs:", len(rec["runs"]),
      "| tool calls:", len(rec["tool_calls"]))
for r in rec["runs"]:
    print(f"--- run {r['run_index']} ({r['status']}, {r['duration_ms']}ms) ---")
    print(r["code"][:500])
    print("stdout:", r["stdout"][:300])
PY
.venv/bin/python /tmp/t_qna.py /full/path/to/file.pdf "What is this document about? One sentence."
```

> **`fetch_trace` is the third positional arg and there is no default.** Pass `True`.
> With `False` the answer is still correct but `rec["runs"]` and `rec["tool_calls"]` are
> `[]` — the agent *did* run code, you just never asked for the trace. `server.py` always
> passes `True` (line 225), so a `0` here while the server reports `1` means your test
> script, not the agent.

**Sanity check — a document Q&A should show at least one sandbox run.** A real run on a
63-page PDF produced `sandbox runs: 1 | tool calls: 3`:

| tool | what it did | ms |
|---|---|---|
| `load_attachment` | loaded the PDF | 1001 |
| `skill` | loaded the PDF-reading skill | 2 |
| `bash` | **ran python3 + PyMuPDF against the file** | 1110 |

and the bash `code` was:

```python
python3 - <<'PY'
import fitz
path = '/workspace/On-Device_and_Edge_AI__....pdf'
doc = fitz.open(path)
print('PAGES', doc.page_count)
print('TITLE', doc.metadata.get('title'))
for i in range(min(3, doc.page_count)):
    print(f'--- PAGE {i+1} ---'); print(doc[i].get_text().strip()[:5000])
PY
```
```
stdout: PAGES 63
        TITLE On-Device and Edge AI: Moving Intelligence Closer to the User
        --- PAGE 1 --- ...
```

**`sandbox runs: 0` with `fetch_trace=True` is a red flag** — it means the agent answered
without opening the file (from the filename, or from context you pasted). Check
`rec["tool_calls"]`: if `load_attachment` is missing too, the file never reached the agent.

### A.2 `docgen.py` — generate a document

`process_one` needs a turn list. `server.py` builds it with `_turns_for(fmt, instructions)`
from `utterances/*.json`, so reuse that rather than hand-writing turns:

```bash
cd mcp-server-doc-process
cat > /tmp/t_docgen.py <<'PY'
import sys; sys.path.insert(0, ".")
from pathlib import Path
from dotenv import load_dotenv; load_dotenv(".env.instance")
import server as S
import docgen as dg

src, fmt, out = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
turns = S._turns_for(fmt, "")                       # "" = no extra instructions
out.mkdir(parents=True, exist_ok=True)
ok = S._with_account(lambda c: dg.process_one(c, src, out, turns, dump_dir=out))
print("OK" if ok else "FAILED", "->", list(out.iterdir()))
PY
.venv/bin/python /tmp/t_docgen.py /full/path/to/file.pdf pptx /tmp/docgen_out
```

`format` is `pptx`, `pdf` or `docx`. Minutes, not seconds — it is a multi-turn thread
(extract key points, then generate, then download the attachment).

Output in `/tmp/docgen_out/`:
- `<source_stem>.pptx` — the generated file
- `log.json` — every turn's reply, the bash the agent ran, all tool calls, the full trace

With extra requirements:

```bash
# edit the script: S._turns_for(fmt, "executive audience, 8 slides max, key findings only")
```

### A.3 Inspect what came back

```bash
python3 -c "
import json; d=json.load(open('/tmp/docgen_out/log.json'))
print('ok:', d['ok'], '| thread:', d['thread_id'])
for t in d['turns']:
    print(f\"  {t['turn_id']}: ok={t['ok']} reply={len(t['reply'] or '')} chars {t['response_time_ms']}ms\")
print('sandbox runs:', len(d['sandbox_runs']), '| tool calls:', len(d['tool_calls']))"
```

A failed run still writes `log.json` — read `turns[].error` to see which turn broke.

---

## B. Over HTTP (tests the server too)

### B.1 Start the server

```bash
cd mcp-server-doc-process
PORT=8711 .venv/bin/python server.py
```

```bash
curl -s localhost:8711/health          # -> ok
```

**Port note:** pick a free port. On this machine `8765` was already bound by podman's
`gvproxy`, and every request returned `{"detail":"Not Found"}` even though `server.py`
logged "Uvicorn running" — the request never reached it. If you get `Not Found` on
`/health`, something else owns the port:

```bash
lsof -ti:8711 | while read p; do ps -o args= -p $p | cut -c1-100; done
```

### B.2 List the tools

```bash
curl -s -X POST localhost:8711/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

Both headers are required — without `Accept: text/event-stream` the MCP transport rejects
the request. With `MCP_TOKEN` set, add `-H "Authorization: Bearer $MCP_TOKEN"`.

### B.3 Ask a question

Tools are asynchronous: the call returns a `job_id`, then you poll `get_result`.

An MCP tool result wraps the tool's own JSON as a **string** inside
`result.content[0].text`, so parse two levels — a plain `grep '"job_id"'` finds nothing:

```json
{"jsonrpc":"2.0","id":2,"result":{"content":[{"text":"{\n  \"job_id\": \"15c43c524298\",\n  \"status\": \"queued\"\n}","type":"text"}],"isError":false}}
```

```bash
F=/full/path/to/file.pdf

JOB=$(curl -s -X POST localhost:8711/mcp \
  -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" \
  -d "{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"tools/call\",\"params\":{\"name\":\"ask_document\",
       \"arguments\":{\"question\":\"What is this document about?\",\"file_path\":\"$F\"}}}" \
  | python3 -c "import sys,json; print(json.loads(json.load(sys.stdin)['result']['content'][0]['text'])['job_id'])")
echo "job_id=$JOB"

# poll until done / failed
while :; do
  R=$(curl -s -X POST localhost:8711/mcp \
    -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" \
    -d "{\"jsonrpc\":\"2.0\",\"id\":3,\"method\":\"tools/call\",\"params\":{\"name\":\"get_result\",
         \"arguments\":{\"job_id\":\"$JOB\"}}}")
  S=$(echo "$R" | python3 -c "
import sys,json; print(json.loads(json.load(sys.stdin)['result']['content'][0]['text'])['status'])")
  echo "status: $S"
  case "$S" in done|failed)
    echo "$R" | python3 -c "
import sys,json
s=json.loads(json.load(sys.stdin)['result']['content'][0]['text'])
r=s.get('result') or {}
print('age_s   :', s.get('age_s'))
print('answer  :', str(r.get('answer'))[:400])
print('saved_to:', r.get('saved_to'))
print('error   :', s.get('error') or 'none')"
    break;;
  esac
  sleep 10
done
```

### B.4 Generate a document

Same shape, `generate_document` instead:

```bash
curl -s -X POST localhost:8711/mcp \
  -H "Content-Type: application/json" -H "Accept: application/json, text/event-stream" \
  -d "{\"jsonrpc\":\"2.0\",\"id\":4,\"method\":\"tools/call\",\"params\":{\"name\":\"generate_document\",
       \"arguments\":{\"format\":\"pptx\",\"file_path\":\"$F\",
                      \"instructions\":\"executive audience, 8 slides max\",
                      \"output_dir\":\"/tmp/docgen_out\"}}}"
```

Then poll `get_result` as above. When `done`, the response carries the file as a base64
embedded resource **and** the path in `saved_to`.

### B.5 Text instead of a file

Every tool accepts `context` (pasted text) in place of `file_path`:

```bash
-d '{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"generate_document",
     "arguments":{"format":"pptx","context":"Q3 revenue grew 12% to $4.1M. Churn fell to 2.1%."}}}'
```

`file_path` is resolved **on the machine running the server**, so it only works when the
server is local. `file_base64` + `file_name` works remotely. Limit: 50 MB.

---

## C. Through Claude Code

See `README.md` §3–4. That is the only route that also tests tool discovery and schemas.

---

## D. Scored against ground truth

Moved. Scoring answers against a known answer is now a plain CLI — see **`RUN.md` §2**
(`run_qna_eval.py`, which asks *and* judges in one command). The judge lives in this
folder as `judge.py`; there is no separate judge repo to point at any more.

---

## Where to look when something fails

| Where | What it holds |
|---|---|
| `output/logs/server.log` | the server's own log (also mirrors qna/docgen log lines) |
| `output/qna/<ts>__<job>.json` | answer, bash the agent ran, all tool calls, full trace |
| `output/docgen/<ts>__<job>/log.json` | per-turn replies + errors, bash runs, tool calls, trace |
| `output/docgen/<ts>__<job>/<file>` | the generated document |

## Common failures

| Symptom | Cause |
|---|---|
| `check_session` → `FAILED` | VPN down, or `.env.instance` wrong |
| `/health` → `{"detail":"Not Found"}` | another process owns that port (see B.1) |
| HTTP 406 / transport error | missing `Accept: application/json, text/event-stream` |
| `file_path not found on the server machine` | path must exist where `server.py` runs, not where the client runs |
| `unknown job_id` | the server restarted — jobs are in memory only |
| docgen: "expected a file attachment but got none" | the agent replied without attaching; read `turns[].reply` in `log.json` |
| handshake / `100-102-1000` | stale OAuth token; `is_stale_session_error()` triggers a reconnect and retry |

## Then evaluate the generated deck

```bash
cd ../deck_eval_pipeline
.venv/bin/python run_deck_eval.py \
  --pptx ../mcp-server-doc-process/output/docgen/<ts>__<job>/<file>.pptx \
  --only structural,gate -o metrics.json
```

See `deck_eval_pipeline/COMMANDS.md`.
