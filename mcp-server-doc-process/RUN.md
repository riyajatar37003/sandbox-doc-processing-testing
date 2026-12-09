# RUN — exact commands

Copy-paste commands for the three things this repo does.

## What this is

This repo talks to a **NextWave** instance, where an AI **agent** can open a document in a
sandbox, run code against it, and answer questions or generate new documents from it.

| Name | What it does | Script |
|---|---|---|
| **doc-qna** | You give it a document and a question; the agent reads the document and answers | `qna.py` |
| **judge** | Compares an answer against a known-correct one and says correct / incorrect, and why | `run_qna_eval.py` (uses `judge.py`) |
| **doc-gen** | You give it a document; the agent produces a PPTX / PDF / DOCX from it | `docgen.py` |

Terms used below:

- **sandbox run** — one piece of code the agent ran against your document (e.g. a PDF
  parser). It is the proof the agent actually opened the file.
- **gold / gold standard / ground truth** — the known-correct answer you score against.
- **case** — one `(document, question, expected answer)` triple.
- **query_type** — a label on a case (in the bundled suite: `A` summaries, `B` figure/page
  questions, `C` other). Only used for grouping results.

---

## Quick pick

| I want to… | Command |
|---|---|
| Ask one question | `.venv/bin/python qna.py --file FILE --question "..."` |
| Ask many questions | `.venv/bin/python qna.py --cases cases.json` |
| Ask **and score** one question | `.venv/bin/python run_qna_eval.py --file FILE --question "..." --gold "..."` |
| Ask **and score** many | `.venv/bin/python run_qna_eval.py --cases cases.json` |
| Score answers I already have (from elsewhere) | `.venv/bin/python judge.py --in answers.json` |
| Generate a PPTX / PDF / DOCX | `.venv/bin/python docgen.py --file FILE --format pptx` |

All commands run **from this folder** and need **VPN**.

---

## What file does each command take?

Only the batch commands take a JSON file. Each is a **list of rows**; one row = one case.

| Command | Flag | Each row must have | Ground truth needed? |
|---|---|---|---|
| `qna.py` | `--cases FILE.json` | a file + a question | no |
| `run_qna_eval.py` | `--cases FILE.json` | a file + a question + the expected answer | **yes** (to score) |
| `judge.py` | `--in FILE.json` | a question + the answer given + the expected answer | **yes** |
| `docgen.py` | — | takes `--file` / `--files`, no JSON | — |

### A real row (from `test-dataset/cases_dataset_V0.json`, 171 rows like this)

This is the format `qna.py --cases` and `run_qna_eval.py --cases` read:

```json
{
  "id": "pdf-Smal-3",
  "category": "pdf",
  "sheet": "Small to Medium (10KB–5.4MB)",
  "file_name": "pdf_14_patch_management_report.pdf",
  "file_path": "test-dataset/doc-qna-dataset_v0/pdf/pdf_14_patch_management_report.pdf",
  "file_exists": true,
  "query_type": "Compliance Check",
  "test_query": "Which platform missed the 72-hour Critical patch target and by how many percentage points?",
  "expected_behaviour": "Identify the platform below the 95% policy target for 72-hour compliance with exact gap calculation.",
  "gold_standard": "Windows Server 2019 failed at 71.8% — 23.2 percentage points below the 95% target. 11 servers are outstanding...",
  "notes": "Must calculate the gap (23.2pp), not just state the percentage.",
  "files": ["test-dataset/doc-qna-dataset_v0/pdf/pdf_14_patch_management_report.pdf"]
}
```

Of those 12 fields, **only three matter** to the commands — the rest are ignored:

| Used | Field (any one of these names) | In the row above |
|---|---|---|
| the document | `file_path` or `file` | `test-dataset/.../pdf_14_patch_management_report.pdf` |
| the question | `test_query` or `question` | `"Which platform missed the 72-hour..."` |
| the expected answer | `gold_standard`, `answer` or `ground_truth` | `"Windows Server 2019 failed at 71.8%..."` |

So the smallest valid row is:

```json
{"file": "/abs/path/report.pdf", "question": "How many pages is this?", "answer": "40 pages."}
```

`file_path` may be **relative** — it is resolved against the JSON file's own folder, then
that folder's parent, then the current directory (so `test-dataset/cases_dataset_V0.json`
finds `test-dataset/doc-qna-dataset_v0/...` from the repo root). Full rules: §2.8.

Run it:

```bash
.venv/bin/python run_qna_eval.py --cases test-dataset/cases_dataset_V0.json --limit 3 --out-dir output/qna_eval
```

> 167 of the 171 rows load. The other 4 point at `combo_03_capacity_planning_report.docx`,
> which is missing from that folder; they are skipped and counted in the output.

### The `judge.py --in` row (answers that already exist)

A different shape — it carries the answer that was **given**, so it has `predicted`:

```json
{"id": "x1",
 "question": "Which platform missed the 72-hour Critical patch target?",
 "predicted": "Windows Server 2019 was the one that missed it, at 71.8%.",
 "ground_truth": "Windows Server 2019 failed at 71.8% — 23.2 percentage points below the 95% target."}
```

Do not mix them up: `run_qna_eval.py` wants rows **without** `predicted` (it makes the
answer); `judge.py` wants rows **with** `predicted`. Details: §2.0.

---

## 0. Setup (once)

```bash
cd <path-to>/mcp-server-doc-process        # the folder containing this file
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

You also need a **`.env.instance`** file in this folder holding your NextWave login. It is
not in git. How to create it: `README.md` §1.

Check it works — do this before anything else:

```bash
.venv/bin/python -c "
import sys; sys.path.insert(0,'.')
from dotenv import load_dotenv; load_dotenv('.env.instance')
import server as S; print(S.check_session())"
```

```
{'instance': '<your-instance-host>', 'accounts': {'<your-username>': 'ok session=xxxxxxxx'}}
```

`FAILED` means VPN is down or `.env.instance` is wrong. Nothing below works until this passes.

## 0.1 Pick a document (every new terminal)

The examples below use `$DOC`. Set it to any PDF/DOCX/PPTX. This one ships with the repo:

```bash
DOC="$PWD/test-dataset/doc-qna-synthdocbench-dataset_v1/original/software_it/Decentralized_Identity_and_Web3__Self-Sovereign_Credentials_and_Data_Ownership_gemini_3.1_pro_preview_report.pdf"
```

Use an **absolute path**. A relative path breaks if the working directory differs.

---

## 1. doc-qna — ask about a document

### 1.1 One question

```bash
.venv/bin/python qna.py --file "$DOC" --question "How many pages is this document and what is its title?"
```

Real output (~36 s):

```
[22:18:56] [case-1] uploading Decentralized_Identity_and_Web3__....pdf and asking: How many pages...
[22:19:32] [case-1] answer: 124 chars | sandbox runs: 1

ERROR : none
ANSWER: It’s **40 pages** long, and the title is **Decentralized Identity and Web3: Self-Sovereign Credentials and Data Ownership**.
elapsed_s: 36.1 | sandbox runs: 1 | tool calls: 3
--- sandbox run 1 (Success, 945ms) ---
python3 - <<'PY'
import fitz
doc = fitz.open('/workspace/Decentralized_Identity_and_Web3__....pdf')
print(f'Pages: {doc.page_count}')
print(f"Title: {doc.metadata.get('title')}")
PY
stdout: Pages: 40
Title: Decentralized Identity and Web3: Self-Sovereign Credentials and Data Ownership
```

The answer is grounded in code the agent actually ran — `sandbox runs: 1`.

> **`sandbox runs: 0` is a red flag.** It means the agent answered from the filename or its
> own knowledge instead of reading the document. (Exception: you passed `--no-trace`,
> which skips fetching the trace and always reports 0.)

### 1.2 Many questions from a JSON file

```bash
cat > /tmp/cases.json <<'JSON'
[
  {"id": "q1", "file": "/abs/path/a.pdf", "question": "What is this about?"},
  {"id": "q2", "file": "/abs/path/b.pdf", "question": "How many pages?"}
]
JSON

.venv/bin/python qna.py --cases /tmp/cases.json --out /tmp/answers.json
```

Key names and file format: **§2.8**. Answers go to `--out`, default
`output/qna_answers.json`.

### 1.3 Flags

| Flag | Meaning |
|---|---|
| `--file FILE --question "..."` | one question |
| `--cases FILE.json` | many cases (format: §2.8) |
| `--out FILE` | where to write answers (default `output/qna_answers.json`) |
| `--limit N` | with `--cases`, stop after N |
| `--base-dir DIR` | resolve relative file paths in `--cases` against DIR |
| `--no-trace` | skip the trace — faster, but `sandbox runs` is then always 0 |

---

## 2. judge — score answers against a known answer

### 2.0 Which command?

**Use `run_qna_eval.py`.** It asks the questions *and* judges the answers in one command.
You do **not** run `judge.py` afterwards.

```
run_qna_eval.py --cases cases.json     questions -> [ask doc-qna] -> answers -> [judge] -> accuracy
judge.py        --in answers.json                                    answers -> [judge] -> accuracy
```

| | `run_qna_eval.py` | `judge.py` |
|---|---|---|
| Input file contains | **questions** + expected answers | **answers that already exist** + expected answers |
| Calls doc-qna? | yes — asks every question | no |
| Needs a `predicted` field? | no (it produces it) | **yes** |
| Typical use | measure the pipeline end to end | grade answers produced somewhere else |

So the two take **different files**. Give `judge.py` a questions file and it stops and tells
you to use `run_qna_eval.py` instead.

Use `judge.py` directly only when the answers came from **elsewhere**, or to grade **one pair
by hand** (§2.5).

### 2.1 One case

```bash
.venv/bin/python run_qna_eval.py \
  --file "$DOC" \
  --question "How many pages is this document?" \
  --gold "The document has 40 pages." \
  --out-dir output/qna_eval
```

`--file`, `--question` and `--gold` must be given together.

### 2.2 Many cases

```bash
.venv/bin/python run_qna_eval.py --cases /tmp/mycases.json --out-dir output/qna_eval
```

(`--suite` is an alias of `--cases`.) Real output:

```
[22:33:30] [c1] uploading Decentralized_Identity_and_Web3__....pdf and asking: How many pages is this document?
[22:33:58] [c1] answer: 20 chars | sandbox runs: 1
[22:33:58] saved output/qna_eval/qna_answers.json
[22:33:58] judging 1 answer(s) with provider=gpt4.1

======================================================================
accuracy: 1/1 = 1.0
======================================================================

full results -> output/qna_eval/qna_eval_results.json
```

Each incorrect case is then printed with the predicted answer, the expected answer, and the
judge's reason.

**Each case is one agent call (~20–40 s).** The bundled suite has 1493 cases, so **always
bound it with `--limit`**:

```bash
.venv/bin/python run_qna_eval.py \
  --suite test-dataset/synthdocbench_test_suite_generated.json \
  --query-type B --limit 2 --out-dir output/qna_eval
```

> **Read this before using the bundled suite on a different machine.**
> `synthdocbench_test_suite_generated.json` stores **absolute** file paths from the machine
> that generated it (`/Users/riyaj.atar/Documents/offglide/doc-labeler/qna-eval-standalone/test-dataset/...`).
> On any other machine those files do not exist and every case is skipped, ending in
> `no cases matched`. Rewrite the prefix to your own checkout first (this makes all 1493
> resolve):
>
> ```bash
> sed "s#/Users/riyaj.atar/Documents/offglide/doc-labeler/qna-eval-standalone/test-dataset#$PWD/test-dataset#g" \
>   test-dataset/synthdocbench_test_suite_generated.json > /tmp/suite_local.json
> # then use --suite /tmp/suite_local.json
> ```
>
> Your own cases file with relative paths needs none of this (§2.8).

### 2.3 Choosing which cases run

```bash
--limit 20                            # first 20 matching
--ids routing-01,routing-02           # specific ids
--query-type B                        # one query type
--filter-path SynthDocBench_scanned   # only cases whose file path contains this text
--base-dir /path/to/eval-root         # resolve relative file paths against this
```

`--filter-path` is a **substring match on each case's file-path string**, not a folder on
disk. Filtering on text that appears in no path gives `no cases matched`.

### 2.4 Re-score without re-asking

Asking is the slow half. To try a different judge model on answers you already have:

```bash
.venv/bin/python run_qna_eval.py \
  --answers output/qna_eval/qna_answers.json \
  --judge-provider claude \
  --out-dir output/qna_eval
```

Use this rather than `judge.py` — you get the same summary, including
`answered_without_opening_the_file`.

### 2.5 `judge.py` directly

One pair, no document involved:

```bash
.venv/bin/python judge.py \
  --question "How many pages is this document?" \
  --predicted "It is 40 pages long." \
  --ground-truth "The document has 40 pages."
```

```
verdict:   CORRECT
why:       It is 40 pages long. vs The document has 40 pages.
wrote output/judge_result.txt
```

A file of answers from elsewhere — a JSON list where each item has `question`, `predicted`
(the answer being graded) and `ground_truth` (the correct one). `ground_truth` may also be
spelled `gold_standard`, `answer` or `expected`; `predicted` has no alternate spelling:

```bash
.venv/bin/python judge.py --in answers.json --out results.json
```

### 2.6 Output

| File | Contents |
|---|---|
| `output/qna_eval/qna_answers.json` | what the agent answered, plus `sandbox_runs`, `tool_calls` |
| `output/qna_eval/qna_eval_results.json` | `{"summary": {...}, "results": [...]}` |

`summary` has `accuracy`, `correct`/`total`, `by_query_type`, `error_classes`, and
**`answered_without_opening_the_file`** — ids of cases where `sandbox_runs == 0`.

> Treat a non-empty `answered_without_opening_the_file` as a finding **even if the answer
> was graded correct**. It means the answer did not come from the document.

### 2.7 Flags (`run_qna_eval.py`)

| Flag | Meaning |
|---|---|
| `--file F --question Q --gold G` | one case; all three required together |
| `--cases FILE` / `--suite FILE` | many cases (format: §2.8) |
| `--answers FILE` | score existing answers; no asking |
| `--limit N` · `--ids a,b` · `--query-type X` · `--filter-path S` | choose cases |
| `--base-dir DIR` | resolve relative file paths against DIR |
| `--judge-provider claude\|gpt4.1` | judge model (default `gpt4.1`) |
| `--chunk N` | cases per judge call |
| `--no-trace` | skip the trace (then `sandbox_runs` is always 0) |
| `--out-dir DIR` | default `output/qna_eval` |

### 2.8 The cases file format

A JSON list of objects. **Key names are flexible**, so evaluation files written for other
tools run unchanged:

| Field | Accepted keys | Required |
|---|---|---|
| document | `file` · `file_path` | yes |
| question | `question` · `test_query` | yes |
| expected answer | `gold_standard` · `answer` · `ground_truth` | only to score |
| case id | `id` (auto-numbered `case-N` if absent) | no |
| grouping | `query_type`, `category` | no |

Any other keys (`notes`, `expected_skill`, `sheet`, …) are ignored.

Minimal:

```json
[
  {"id": "c1", "file": "/abs/path/report.pdf",
   "question": "How many pages is this document?",
   "answer": "The document has 40 pages."}
]
```

An existing eval format, with relative paths and extra fields — works as-is:

```json
[
  {"id": "routing-01", "category": "routing", "query_type": "Summarization",
   "file_path": "dataset/routing/sample_4_market_report.pdf",
   "test_query": "Summarize this report.",
   "gold_standard": "A short prose summary: Q1 industrial-fastener demand softened...",
   "expected_skill": "read-pdf", "notes": "Summarization intent -> prose."}
]
```

**Relative paths** are resolved against, in order: `--base-dir` if given; else the cases
file's own folder; else that folder's parent; else the current directory. So a
`scripts/cases.json` that points at `dataset/...` one level up needs no flag. This applies to
both `qna.py --cases` and `run_qna_eval.py --cases`.

Rows with no question or no file are skipped; rows whose file does not exist are skipped and
counted in the output.

---

## 3. doc-gen — generate a document

```bash
.venv/bin/python docgen.py --file "$DOC" --format pptx --out-dir /tmp/docgen_out
```

Real output (~3.5 min):

```
[22:20:02] format=pptx turns=['extract', 'generate_ppt']
[22:20:02] [1/1] Decentralized_Identity_and_Web3__....pdf
[22:20:02]   Turn 1/2 [extract]
[22:22:08]     reply: 10235 chars
[22:22:08]   Turn 2/2 [generate_ppt]
[22:23:17]     reply: 437 chars
[22:23:31]     saved -> /tmp/docgen_out/Decentralized_Identity_and_Web3__....pptx (9101498 bytes)
[22:23:31]   OK

1/1 generated -> /tmp/docgen_out
files: ['Decentralized_Identity_and_Web3__....pptx', 'log.json']
```

It is a **multi-turn conversation** (extract key points → generate → download the file), so
expect minutes, not seconds. Exit code is non-zero if any file failed.

With extra requirements:

```bash
.venv/bin/python docgen.py --file "$DOC" --format pptx --out-dir /tmp/docgen_out \
  --instructions "executive audience, 8 slides max, key findings only"
```

Several files at once:

```bash
.venv/bin/python docgen.py --files a.pdf b.pdf --format pdf --out-dir /tmp/docgen_out
```

### Flags

| Flag | Meaning |
|---|---|
| `--file FILE` / `--files A B C` | source document(s) |
| `--format pptx\|pdf\|docx` | default `pptx` |
| `--instructions "..."` | audience, tone, length, sections |
| `--out-dir DIR` | default `output/docgen_cli` |

### What the agent did

```bash
python3 -c "
import json; d=json.load(open('/tmp/docgen_out/log.json'))
print('ok:', d['ok'], '| thread:', d['thread_id'])
for t in d['turns']:
    print(f\"  {t['turn_id']}: ok={t['ok']} reply={len(t['reply'] or '')} chars {t['response_time_ms']}ms\")
print('sandbox runs:', len(d['sandbox_runs']), '| tool calls:', len(d['tool_calls']))"
```

A failed run still writes `log.json` — read `turns[].error` to see which turn broke.

### Score the generated deck (optional, separate tool)

Deck scoring lives in `deck_eval_pipeline/` and has **its own Python environment and
dependencies** — set it up first with `deck_eval_pipeline/README.md` §1. Then:

```bash
cd deck_eval_pipeline
.venv/bin/python run_deck_eval.py \
  --pptx /tmp/docgen_out/<generated-file>.pptx \
  --only structural,gate \
  -o /tmp/docgen_out/metrics.json
```

```
[run_deck_eval] gate: ACCEPT (0/18 slide(s) with hard defects, 0 warning(s))
```

All metrics and per-metric commands: `deck_eval_pipeline/COMMANDS.md`.

---

## 4. Optional: drive it from Claude Code (MCP server)

The commands above call the code directly and **need no server**. Run the server only if you
want Claude Code (or another MCP client) to use these as tools.

```bash
PORT=8711 .venv/bin/python server.py      # leave running
curl -s localhost:8711/health             # -> ok
```

Connecting Claude Code: `README.md` §3–4. Raw HTTP/curl examples: `TESTING.md` §B.

> If `/health` returns `{"detail":"Not Found"}`, a different program owns that port (it
> happened here on 8765 — podman's `gvproxy`). Find the owner, or pick another port:
> `lsof -ti:8711 | while read p; do ps -o args= -p $p | cut -c1-100; done`

---

## 5. Where output goes

| Path | Contents |
|---|---|
| `output/qna_eval/` | `qna_answers.json`, `qna_eval_results.json` (`run_qna_eval.py`) |
| `output/qna_answers.json` | `qna.py --cases` default |
| `output/docgen_cli/` | `docgen.py` default |
| `output/judge_result.txt` | `judge.py` one-pair default |
| `output/qna/`, `output/docgen/`, `output/logs/` | written by the **server** (§4) |

`output/` is git-ignored. Any `--out` / `--out-dir` you pass overrides these.

---

## 6. When it fails

| You see | Cause / fix |
|---|---|
| `check_session` → `FAILED` | VPN down, or `.env.instance` wrong |
| `file not found: ...` | wrong path; use an absolute path |
| `no cases matched` | every case was filtered out or its file is missing — on another machine, see the `sed` fix in §2.2; or check `--filter-path` (§2.3) |
| `sandbox runs: 0` | agent never opened the file — or you passed `--no-trace` |
| `--file, --question and --gold must be given together` | pass all three |
| `no case has a predicted answer` (from `judge.py`) | you gave it a questions file; use `run_qna_eval.py` (§2.0) |
| docgen: "expected a file attachment but got none" | the agent replied without attaching; read `turns[].reply` in `log.json` |
| `/health` → `{"detail":"Not Found"}` | another program owns the port (§4) |
| `unknown job_id` | server restarted — its jobs are held in memory only |
| handshake / `100-102-1000` | stale login token; the code reconnects and retries automatically |
