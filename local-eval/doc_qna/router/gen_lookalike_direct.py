"""Write DIRECT questions that look like the generated sandbox questions, on the same PDFs.

The generated sandbox questions (cases_synth_sandbox.json) all come from one generator, so a router can
learn their wording instead of their need. For every file this asks GPT-5.4 (same gateway endpoint) for
questions that mirror that file's sandbox questions in topic, terms and tone, but that a model given the
whole file can answer by reading. Labels still come from the labeller (Fable).

    python gen_lookalike_direct.py --per-file 2 --workers 4     # -> data/synth_direct/raw.jsonl
    python gen_lookalike_direct.py --cases-only                  # raw.jsonl -> ../cases_synth_direct.json
"""

from __future__ import annotations

import argparse
import json
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from gen_sandbox_questions import (BANNED, DOC_QNA, OPENAI_MODEL, ROUTER, ContentFiltered, call_openai, excerpt,
                                   features_from_path, load_files, parse_json)

OUT_DIR = ROUTER / "data/synth_direct"
RAW = OUT_DIR / "raw.jsonl"
SANDBOX_CASES = DOC_QNA / "cases_synth_sandbox.json"
CASES_OUT = DOC_QNA / "cases_synth_direct.json"

KINDS = {
    "count_few": "an exact count of a few items in one place the reader can see (rows of one short table, "
                 "bullets of one list, entries on one page), at most about 15 items",
    "aggregate_few": "a sum, average, minimum or maximum over a handful of values in one table or figure",
    "sort_filter_few": "ranking or filtering the rows of one short table (about 10 rows or fewer)",
    "list_one_place": "the items of one list, one table column or one outline section, as stated",
    "locate": "which page or section covers a topic, findable from headings or the outline",
    "extract_to_reply": "values copied from one table or figure into the reply (for example as a small table "
                        "in the answer; no file is produced)",
    "read_chart_figure": "a value, label or trend read from one chart, figure or image",
    "summarise_compare": "a summary, explanation or comparison of sections or of the whole document",
    "visible_fact": "a fact a reader sees directly (title, author or date on the cover, what a figure shows, "
                    "the heading of a section)",
}
NO_TEXT_KINDS = ["count_few", "read_chart_figure", "visible_fact", "extract_to_reply", "summarise_compare"]

SYSTEM = """You write questions that a user of a document question-answering assistant could ask about one
attached PDF. They will train a router that decides whether a question needs code run on the file.

Every question you write must NOT need code: a model given the whole file (pages, images, scans) answers
it in one reply by reading, finding values, or doing arithmetic on a handful of numbers it can see.
No file is produced or changed; the answer is text in the reply.

The point is to make questions that LOOK like the code-needing questions shown for this file, so the
router has to learn what a question needs rather than how it is worded. Mirror one of those questions in
topic, terms and tone (similar length, similar phrasing, the same section, table or term), but change
what is asked so that reading is enough: one place instead of the whole file, a few items instead of
many, the reply instead of a new file, a stated fact instead of a computed one.

Fit the questions to THIS file: use terms, tables, sections, figures and page ranges that appear in what
you are given. Do not invent content the file gives no sign of. Page numbers must be within the page count.
Write like a real user. Never mention code, Python, scripts, programs, a sandbox or tools.

Kinds of question:
""" + "\n".join(f"- {k}: {v}" for k, v in KINDS.items()) + """

Reply with JSON only:
{"questions": [{"question": "...", "kind": "<kind>", "mirrors": <index of the code-needing question it mirrors>,
  "why_reading": "one sentence: why reading the file is enough",
  "evidence": ["text" | "table" | "chart" | "figure" | "image" | "form" | "layout" | "metadata"],
  "scope": "single_location" | "few_pages" | "whole_document"}]}"""

_lock = threading.Lock()


def sandbox_by_file() -> dict:
    out = defaultdict(list)
    if SANDBOX_CASES.exists():
        for c in json.loads(SANDBOX_CASES.read_text(encoding="utf-8")):
            out[c["file_path"]].append(c["test_query"])
    return out


def pick_kinds(f: dict, k: int, used: Counter) -> list:
    pool = list(KINDS) if (f.get("text_layer_ratio") or 0) >= 0.25 else NO_TEXT_KINDS
    with _lock:
        chosen = sorted(pool, key=lambda n: (used[n], list(KINDS).index(n)))[:k]
        used.update(chosen)
    return chosen


def user_prompt(path: Path, f: dict, pages, outline, asked: list, sandbox_qs: list, kinds: list) -> str:
    mb = (f.get("size_bytes") or 0) / 1e6
    parts = [f"FILE: {path.name} ({f.get('pages')} pages, {mb:.2f} MB, text layer on "
             f"{f.get('text_layer_ratio')} of sampled pages, pages with images {f.get('image_page_ratio')})"]
    parts.append("OUTLINE:\n" + ("\n".join(f"{'  ' * (l - 1)}- {t} (p. {p})" for l, t, p in outline) or "(none)"))
    parts.append("SAMPLED PAGES:\n" + "\n".join(
        f"--- page {i} ({m} images) ---\n{t or '(no text layer: scanned page)'}" for i, m, t in pages))
    parts.append("CODE-NEEDING QUESTIONS ALREADY WRITTEN FOR THIS FILE (mirror these):\n"
                 + "\n".join(f"{i}. {q}" for i, q in enumerate(sandbox_qs)))
    parts.append("QUESTIONS USERS ALREADY ASKED ABOUT THIS FILE (do not repeat):\n" + "\n".join(f"- {q}" for q in asked))
    parts.append(f"WRITE {len(kinds)} QUESTIONS that do not need code, kinds: {', '.join(kinds)}")
    return "\n\n".join(parts)


def one(fp: str, cases: list, sandbox_qs: list, k: int, used: Counter) -> dict:
    path = DOC_QNA / fp
    f = features_from_path(str(path))
    pages, outline = excerpt(path)
    kinds = pick_kinds(f, k, used)
    asked = [c["test_query"] for c in cases]
    rec = {"file_path": fp, "file_name": path.name, "requested_kinds": kinds, "model": OPENAI_MODEL, "ts": time.time()}
    try:
        obj = parse_json(call_openai(SYSTEM, user_prompt(path, f, pages, outline, asked, sandbox_qs, kinds)))
    except ContentFiltered as e:
        return {**rec, "error": f"content_filtered: {e}"}
    qs, dropped = [], []
    seen = {q.lower() for q in asked + sandbox_qs}
    for q in obj.get("questions", []):
        text = str(q.get("question", "")).strip()
        if not text or text.lower() in seen or BANNED.search(text) or q.get("kind") not in KINDS:
            dropped.append(q)
            continue
        seen.add(text.lower())
        m = q.get("mirrors")
        qs.append({"question": text, "kind": q["kind"], "why_reading": str(q.get("why_reading", "")),
                   "mirrors": sandbox_qs[m] if isinstance(m, int) and 0 <= m < len(sandbox_qs) else "",
                   "evidence": q.get("evidence") or [], "scope": q.get("scope", "")})
    return {**rec, "questions": qs, "dropped": dropped}


def write_cases() -> None:
    raw = [json.loads(l) for l in RAW.read_text(encoding="utf-8").splitlines() if l.strip()]
    files = load_files()
    order = {fp: i for i, fp in enumerate(files)}  # same file index as SynthSandbox__f<idx>
    cases = []
    for r in sorted(raw, key=lambda r: order.get(r["file_path"], 1e9)):
        src = files.get(r["file_path"], [{}])[0].get("source") or {}
        for j, q in enumerate(r.get("questions", []), 1):
            cases.append({
                "id": f"SynthDirect__f{order[r['file_path']]:03d}_q{j}", "category": "pdf",
                "file_name": r["file_name"], "file_path": r["file_path"], "file_exists": True,
                "query_type": q["kind"], "test_query": q["question"], "gold_standard": "",
                "source": {"dataset": "SynthDirect", "generator": r["model"], "need": q["kind"],
                           "why_reading": q["why_reading"], "mirrors": q["mirrors"], "evidence": q["evidence"],
                           "scope": q["scope"], "file_dataset": src.get("dataset"), "domain": src.get("domain"),
                           "num_pages": src.get("num_pages"), "size_mb": src.get("size_mb")},
            })
    CASES_OUT.write_text(json.dumps(cases, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"-> {CASES_OUT}  ({len(cases)} questions from {len(raw)} files)")
    print("  kinds:", dict(Counter(c["query_type"] for c in cases).most_common()))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-file", type=int, default=2)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0, help="only the first N files (smoke test)")
    ap.add_argument("--cases-only", action="store_true")
    a = ap.parse_args()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if a.cases_only:
        return write_cases()

    files, sbx = load_files(), sandbox_by_file()
    lines = RAW.read_text(encoding="utf-8").splitlines() if RAW.exists() else []
    done = {json.loads(l)["file_path"] for l in lines if l.strip()}
    used = Counter(n for l in lines if l.strip() for n in json.loads(l).get("requested_kinds", []))
    todo = [(fp, cs) for fp, cs in files.items() if fp not in done][: a.limit or None]
    print(f"{len(files)} files, {len(done)} done, {len(todo)} to do, {a.per_file} questions each, model {OPENAI_MODEL}")
    n_ok = n_fail = n_q = 0
    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        futs = {ex.submit(one, fp, cs, sbx.get(fp, []), a.per_file, used): fp for fp, cs in todo}
        for fut in as_completed(futs):
            try:
                rec = fut.result()
            except Exception as e:  # noqa: BLE001
                n_fail += 1
                print(f"  failed {futs[fut]}: {type(e).__name__}: {str(e)[:160]}", flush=True)
                continue
            with _lock, RAW.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            n_ok += 1
            n_q += len(rec.get("questions", []))
            if (n_ok + n_fail) % 20 == 0 or n_ok + n_fail == len(todo):
                print(f"  {n_ok + n_fail}/{len(todo)} files, {n_q} questions, {n_fail} failed", flush=True)
    write_cases()


if __name__ == "__main__":
    main()
