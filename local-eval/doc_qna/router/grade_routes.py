"""Independent route graders: other LLMs label direct / sandbox on the same questions, to measure agreement with Fable.

Each grader sees exactly what Fable saw in pass 1 (the question, the file statistics and, for real questions, the
AO-v2 run evidence and gold answer) and the same decision rule, and returns the route only. 10 questions per
call, shuffled with a fixed seed so a call never holds one set or one question's size copies. Spreadsheet turns
are graded separately (--sheets): a rule sends them to the sandbox, so they count only for agreement. Gateway endpoints come from netlist_extract.py via
claude_judge._endpoint (the key stays in that file).

    python grade_routes.py gpt54 | gemini_flash | gemini_small  [--workers 4]   # -> data/graders/<grader>.jsonl
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROUTER = Path(__file__).resolve().parent
DOC_QNA = ROUTER.parent
sys.path.insert(0, str(DOC_QNA))
sys.path.insert(0, str(ROUTER))
import labeler as L  # noqa: E402
from claude_judge import ContentFiltered, _endpoint, call_claude, call_openai, parse_json  # noqa: E402

OUT = ROUTER / "data/graders"
RUNS = ROUTER / "runs/pdfbench_small/pdf/withskills"
STUBS = [ROUTER / "data/combined_v3/run174_stub", ROUTER / "data/combined_v4/synth_stub", ROUTER / "data/combined_v5/synth5_stub",
         ROUTER / "data/combined_v6/swap_stub", ROUTER / "data/combined_v6o/office_stub"]
CASES = ["cases.json", "cases_pdfbench_small.json", "cases_synthdoc.json", "cases_synth_sandbox.json", "cases_synth_direct.json",
         "cases_synth_sheets.json", "cases_synth_swap.json", "cases_slides_bench.json", "cases_synth_slides.json",
         "cases_docx_bench.json", "cases_synth_docx.json", "cases_synth_scope.json", "cases_scope_test.json"]
GRADERS = {"gpt54": ("openai", "gpt-5.4"), "gemini_flash": ("gemini_flash", "gemini-3.5-flash"),
           "gemini_small": ("gemini", "gemini_small"), "claude": ("claude", "claude-fable-5-1")}

RULE_V2 = """You label turns of a document question-answering assistant, to train a router.
For each turn the router must choose one route:
- direct: the user's file(s) are given to the model as-is (PDF pages including images and scans, images, office
  files) and the model answers in one response. No code runs.
- sandbox: the model writes and runs code against the file(s).

Choose SANDBOX when answering needs any of:
1. Counting, listing or finding EVERY item or occurrence of something (headings, captions, figures, charts, tables,
   images, mentions of a term, references, rows, pages that contain something) over 10 or more pages or slides: the
   whole file when it has 10 or more pages, or a stated range of 10 or more pages. A Word file of more than about
   300 paragraphs counts as 10 or more pages.
2. A calculation that combines more than two values or applies a formula: averages, ratios, percentage changes,
   totals of a list, growth over several years, multi-step formulas, ranking or grouping by a computed value.
3. Exact facts about the file's insides: the page count of a file with 10 or more pages, word or character counts,
   the number of embedded images, charts or other objects, fonts, metadata, page sizes, which pages are scanned.
4. Producing a new file or changing the file (export, chart image, split, merge, redact, convert, crop, fill).

Choose DIRECT for everything else: finding, reading or quoting a stated value or passage; summarising, explaining or
comparing content; describing what a page, chart, figure or image shows; reading values off one table or chart;
a single sum or difference of two stated numbers; counting or listing a few items within fewer than 10 pages
(one page, a short page range, or a short file); saying what kind of file or image it is.

File size alone is never a reason; what the question asks decides. Judge what the question needs, not what any
agent did."""
RULE_V3 = """You label turns of a document question-answering assistant, to train a router.
For each turn, decide which of two routes will give this user the best answer to their question about the attached file(s).
- direct: the file(s) are given to the AI model as they are (every page of a PDF with its text, scans, images, charts and
  layout; office files; images) and the model answers in one response. No code runs.
- sandbox: the AI model writes and runs code on the file(s), usually over several steps (for example to extract text or
  tables, search, go through every page or item, count, calculate, inspect the file's structure or properties, or create
  or change files), and answers from the results.

How to decide:
1. Work out what the user really wants: the answer they expect and what a complete, correct answer takes. Go by the
   intent of the question, not by its surface words: "how many", "list", "total", "summarise" or "extract" can mean very
   different work depending on what is asked and on the file.
2. Look at the file(s) as described under ATTACHED FILES (type, number of pages, how much text, scans or images, tables,
   size) and picture a capable model answering on each route.
3. Choose the route more likely to give a correct and complete answer. When both would do it equally well, choose
   direct: one call is faster and cheaper.

What each route does well and less well (a guide, not a checklist):
- Direct reads and understands the way a person reads the document: finding and quoting information, explaining,
  summarising, comparing, describing pages, figures, charts and images, reading values from a table or chart, simple
  arithmetic on a few numbers it can see. It takes in the whole file at once, so it gets less reliable when the answer
  needs exact, exhaustive coverage of many items, long or precise calculation, or more content than can be read well in
  one go.
- Sandbox is exact and systematic: it can go through every page or item, count and calculate precisely, work through a
  long file in parts, report facts about the file itself (page count, metadata, embedded objects, fonts), and produce
  new or changed files. It is slower, takes several calls, and code handles scanned pages, pictures, charts and visual
  layout less well than a model looking at them.

Weigh everything together for each turn; there are no fixed cut-offs. Notes about an earlier run (what a sandbox agent
did and whether its answer was judged correct) are context only: today every turn goes through the sandbox, so code
having been run is not by itself a reason."""
BATCH, RETRIES, TIMEOUT = 10, 4, 300
SCHEMA = {"type": "OBJECT", "properties": {"labels": {"type": "ARRAY", "items": {
    "type": "OBJECT", "properties": {"id": {"type": "STRING"}, "route": {"type": "STRING", "enum": ["direct", "sandbox"]}},
    "required": ["id", "route"]}}}, "required": ["labels"]}
_lock = threading.Lock()


RULE = "v1"


def system_prompt() -> str:
    rule = RULE_V3 if RULE == "v3" else RULE_V2 if RULE == "v2" else L.pass1_system(100, 30.0, size_rule=False, need_fields=True).split("\nreason_tag:")[0].rstrip()
    return (rule + "\n\nYou get several turns, each starting with a line \"=== TURN <id> ===\". Judge each turn on its "
            "own. For every turn return its id and the route.\n\nReply with JSON only:\n"
            '{"labels": [{"id": "<id>", "route": "direct" | "sandbox"}]}')


def call_gemini(provider: str, system: str, user: str, schema: bool = True) -> str:
    import requests
    import urllib3
    urllib3.disable_warnings()
    url, headers = _endpoint(provider)
    gen = {"responseMimeType": "application/json", **({"responseSchema": SCHEMA} if schema else {})}
    payload = {"systemInstruction": {"parts": [{"text": system}]},
               "contents": [{"role": "user", "parts": [{"text": user}]}], "generation_config": gen}
    last = None
    for attempt in range(1, RETRIES + 1):
        try:
            r = requests.post(url, headers=headers, json=payload, timeout=TIMEOUT, verify=False)
            if r.status_code == 400 and schema and "schema" in r.text.lower():
                return call_gemini(provider, system, user, schema=False)
            if r.status_code == 429 or r.status_code >= 500:
                last = RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
            elif r.status_code >= 400:
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
            else:
                cand = (r.json().get("candidates") or [{}])[0]
                if cand.get("finishReason") in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST"):
                    raise ContentFiltered(f"{provider}: blocked ({cand.get('finishReason')})")
                return "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts", []) if not p.get("thought"))
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
            last = e
        if attempt < RETRIES:
            time.sleep(10 * attempt)
    raise last


def load_turns(sheets: bool = False) -> list:
    runs = [str(s) for s in STUBS[:1]] + sorted(str(d) for d in RUNS.iterdir() if (d / "metadata_dump.json").exists()) \
        + [str(s) for s in STUBS[1:]]
    cases, verdicts = L.load_runs(runs)
    paths = {cid: p for f in CASES for cid, p in L.case_paths(DOC_QNA / f).items()}
    feats, turns = {}, []
    for cid in sorted(paths):
        c = cases.get(cid)
        if not c:
            continue
        key = tuple(paths[cid])
        if key not in feats:
            feats[key] = L.case_files(c, paths[cid])
        files = feats[key]
        if any(f.get("family") == "sheet" for f in files) != sheets:
            continue
        turns.append({"id": cid, "prompt": L.case_prompt(c, files, verdicts.get(cid))})
    return turns


def one(grader: str, batch: list, system: str) -> list:
    provider, model = GRADERS[grader]
    user = "\n\n".join(f"=== TURN {t['id']} ===\n{t['prompt']}" for t in batch)
    try:
        text = (call_openai(system, user) if provider == "openai" else call_claude(system, user, 8000) if provider == "claude"
                else call_gemini(provider, system, user))
        obj = parse_json(text)
    except ContentFiltered as e:
        return [{"id": t["id"], "route": None, "error": f"content_filtered: {str(e)[:100]}", "model": model} for t in batch]
    got = {str(x.get("id")): str(x.get("route", "")).strip().lower() for x in (obj.get("labels") or [])}
    return [{"id": t["id"], "route": got.get(t["id"]) if got.get(t["id"]) in ("direct", "sandbox") else None,
             "model": model, "ts": round(time.time())} for t in batch]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("grader", choices=list(GRADERS))
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--rule", choices=["v1", "v2", "v3"], default="v1",
                    help="v2: the explicit counting / calculation / file-facts rule; v3: judge the intent and the best route, no fixed cut-offs")
    ap.add_argument("--ids", type=Path, default=None, help="only these case ids (one per line)")
    ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--sheets", action="store_true", help="grade only the spreadsheet turns (routed by rule; for agreement only)")
    a = ap.parse_args()
    global RULE, OUT
    RULE = a.rule
    OUT = a.out_dir or (ROUTER / "data/graders_v3" if a.rule == "v3" else ROUTER / "data/graders_v2" if a.rule == "v2" else OUT)
    OUT.mkdir(parents=True, exist_ok=True)
    out = OUT / f"{a.grader}.jsonl"
    done = {json.loads(l)["id"] for l in out.read_text().splitlines() if l.strip() and json.loads(l).get("route")} if out.exists() else set()
    turns = load_turns(a.sheets)
    if a.ids:
        keep = {l.strip() for l in a.ids.read_text().splitlines() if l.strip()}
        turns = [t for t in turns if t["id"] in keep]
    todo = [t for t in turns if t["id"] not in done]
    random.Random(17).shuffle(todo)
    todo = todo[: a.limit or None]
    batches = [todo[i:i + BATCH] for i in range(0, len(todo), BATCH)]
    system = system_prompt()
    print(f"{a.grader}: {len(turns)} {'spreadsheet' if a.sheets else 'non-spreadsheet'} turns, {len(done)} done, {len(todo)} to do in {len(batches)} calls",
          flush=True)
    n = miss = fail = 0
    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        futs = [ex.submit(one, a.grader, b, system) for b in batches]
        for k, fut in enumerate(as_completed(futs), 1):
            try:
                recs = fut.result()
            except Exception as e:  # noqa: BLE001
                fail += 1
                print(f"  call failed: {type(e).__name__}: {str(e)[:160]}", flush=True)
                continue
            with _lock, out.open("a", encoding="utf-8") as fh:
                for r in recs:
                    fh.write(json.dumps(r) + "\n")
            n += sum(1 for r in recs if r["route"])
            miss += sum(1 for r in recs if not r["route"])
            if k % 50 == 0 or k == len(batches):
                print(f"  {k}/{len(batches)} calls, {n} labels, {miss} missing, {fail} failed", flush=True)
    print(f"-> {out}", flush=True)


if __name__ == "__main__":
    main()
