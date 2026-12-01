"""Write questions that NEED the sandbox, on the same PDFs as the benchmark cases, to balance the router data.

GPT-5.4 (same gateway endpoint as claude_judge.call_openai) gets one file at a time: its features, outline,
text from a few sampled pages, the questions already asked about it, and the kinds of need to write.
Every question must need code on the file; the wording must not mention code, so the router cannot learn
style instead of need. Labels still come from the labeller (Fable), which sees only question + files.

    python gen_sandbox_questions.py --per-file 2 --workers 4          # -> data/synth_sandbox/raw.jsonl
    python gen_sandbox_questions.py --cases-only                       # raw.jsonl -> ../cases_synth_sandbox.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROUTER = Path(__file__).resolve().parent
DOC_QNA = ROUTER.parent
sys.path.insert(0, str(DOC_QNA))
sys.path.insert(0, str(ROUTER))

from claude_judge import OPENAI_MODEL, ContentFiltered, call_openai, parse_json  # noqa: E402
from doc_features import features_from_path  # noqa: E402

SOURCES = ["cases_pdfbench_small.json", "cases_synthdoc.json"]
OUT_DIR = ROUTER / "data/synth_sandbox"
RAW = OUT_DIR / "raw.jsonl"
CASES_OUT = DOC_QNA / "cases_synth_sandbox.json"
EXCERPT_PAGES, EXCERPT_CHARS, OUTLINE_MAX = 6, 1200, 40
BANNED = re.compile(r"\b(python|script|sandbox|programmatic\w*|write (some )?code|run (some )?code)\b", re.I)

NEEDS = {
    "count_many": "an exact count over many items across the file (occurrences of a term, tables, figures, "
                  "images, footnotes, rows of a long table, pages that contain something)",
    "aggregate_many": "a sum, average, minimum or maximum over many values (a long column, every amount of one "
                      "kind in the document)",
    "sort_filter_many": "sorting, ranking or filtering many rows or items (top 10 across a long table, every row "
                        "that meets a condition)",
    "distinct_values": "the complete list of unique values of something across the file (every distinct year, "
                       "country, company or unit)",
    "exhaustive_search": "every place something occurs, with page numbers (every page that mentions a term, "
                         "every table that reports a quantity)",
    "produce_file": "a new file made from the content (a table exported to CSV or Excel, a chart image plotted "
                    "from figures in the file, selected pages saved as images)",
    "modify_file": "a changed copy of the file (split into parts, pages M-N extracted into a new PDF, pages "
                   "rotated, merged, a term redacted, compressed)",
    "file_structure": "exact facts about the file's structure or properties that reading cannot give reliably "
                      "(exact page count, fonts used, embedded image count and resolution, page sizes, which "
                      "pages are scanned, metadata such as author or creation date)",
    "image_ops": "work on the images in the file (crop the figure on page N and save it, extract every "
                 "embedded image, measure image sizes)",
}
NO_TEXT_NEEDS = ["modify_file", "produce_file", "file_structure", "image_ops", "count_many"]

SYSTEM = """You write questions that a user of a document question-answering assistant could ask about one
attached PDF. They will train a router that decides whether a question needs code run on the file.

Every question MUST need code: a model that is given the whole file and reads it perfectly still could not
answer it reliably, or could not deliver what is asked, without running code on the file. Questions that
only need reading, finding a stated value, or arithmetic on a handful of values are NOT allowed. A long
file is not a reason by itself: the question itself must need code.

Fit the questions to THIS file: use terms, tables, sections, figures and page ranges that appear in what
you are given. Do not invent content the file gives no sign of. Page numbers must be within the page count.

Write like a real user: plain, natural wording, varied length and style. Never mention code, Python,
scripts, programs, a sandbox or tools; just ask for the result.

You get the file's features, its outline, text from a few sampled pages, the questions users already asked
about it (do not repeat them) and the kind of need each question should have. If a requested kind does
not fit this file, use another kind from the list that does.

Kinds of need:
""" + "\n".join(f"- {k}: {v}" for k, v in NEEDS.items()) + """

Reply with JSON only:
{"questions": [{"question": "...", "need": "<kind>", "why_code": "one sentence: why reading alone is not enough",
  "evidence": ["text" | "table" | "chart" | "figure" | "image" | "form" | "layout" | "metadata"],
  "scope": "single_location" | "few_pages" | "whole_document"}]}"""

_lock = threading.Lock()


def load_files() -> dict:
    files = defaultdict(list)
    for f in SOURCES:
        for c in json.loads((DOC_QNA / f).read_text(encoding="utf-8")):
            files[c["file_path"]].append(c)
    return dict(sorted(files.items()))


def excerpt(path: Path) -> tuple:
    import fitz
    doc = fitz.open(path)
    try:
        n = doc.page_count
        idx = sorted({round(i * (n - 1) / (EXCERPT_PAGES - 1)) for i in range(EXCERPT_PAGES)}) if n > EXCERPT_PAGES else list(range(n))
        pages = []
        for i in idx:
            p = doc.load_page(i)
            pages.append((i + 1, len(p.get_images(full=False)), p.get_text("text").strip()[:EXCERPT_CHARS]))
        outline = [(lvl, title.strip()[:90], pg) for lvl, title, pg in doc.get_toc()[:OUTLINE_MAX]]
        return pages, outline
    finally:
        doc.close()


def has_text(f: dict) -> bool:
    return (f.get("text_layer_ratio") or 0) >= 0.25


def pick_needs(f: dict, k: int, used: Counter) -> list:
    pool = list(NEEDS) if has_text(f) else NO_TEXT_NEEDS
    with _lock:
        chosen = sorted(pool, key=lambda n: (used[n], list(NEEDS).index(n)))[:k]
        used.update(chosen)
    return chosen


def user_prompt(path: Path, f: dict, pages, outline, asked: list, needs: list) -> str:
    mb = (f.get("size_bytes") or 0) / 1e6
    parts = [f"FILE: {path.name} ({f.get('pages')} pages, {mb:.2f} MB, text layer on "
             f"{f.get('text_layer_ratio')} of sampled pages, pages with images {f.get('image_page_ratio')})"]
    parts.append("OUTLINE:\n" + ("\n".join(f"{'  ' * (l - 1)}- {t} (p. {p})" for l, t, p in outline) or "(none)"))
    parts.append("SAMPLED PAGES:\n" + "\n".join(
        f"--- page {i} ({m} images) ---\n{t or '(no text layer: scanned page)'}" for i, m, t in pages))
    parts.append("QUESTIONS ALREADY ASKED ABOUT THIS FILE:\n" + "\n".join(f"- {q}" for q in asked))
    parts.append(f"WRITE {len(needs)} QUESTIONS, kinds of need: {', '.join(needs)}")
    return "\n\n".join(parts)


def one(fp: str, cases: list, k: int, used: Counter) -> dict:
    path = DOC_QNA / fp
    f = features_from_path(str(path))
    pages, outline = excerpt(path)
    needs = pick_needs(f, k, used)
    asked = [c["test_query"] for c in cases]
    rec = {"file_path": fp, "file_name": path.name, "requested_needs": needs, "model": OPENAI_MODEL, "ts": time.time()}
    try:
        obj = parse_json(call_openai(SYSTEM, user_prompt(path, f, pages, outline, asked, needs)))
    except ContentFiltered as e:
        return {**rec, "error": f"content_filtered: {e}"}
    qs, dropped = [], []
    seen = {q.lower() for q in asked}
    for q in obj.get("questions", []):
        text = str(q.get("question", "")).strip()
        if not text or text.lower() in seen or BANNED.search(text) or q.get("need") not in NEEDS:
            dropped.append(q)
            continue
        seen.add(text.lower())
        qs.append({"question": text, "need": q["need"], "why_code": str(q.get("why_code", "")),
                   "evidence": q.get("evidence") or [], "scope": q.get("scope", "")})
    return {**rec, "questions": qs, "dropped": dropped}


def write_cases() -> None:
    raw = [json.loads(l) for l in RAW.read_text(encoding="utf-8").splitlines() if l.strip()]
    files = load_files()
    order = {fp: i for i, fp in enumerate(files)}
    cases = []
    for r in sorted(raw, key=lambda r: order.get(r["file_path"], 1e9)):
        src = files.get(r["file_path"], [{}])[0].get("source") or {}
        for j, q in enumerate(r.get("questions", []), 1):
            cases.append({
                "id": f"SynthSandbox__f{order[r['file_path']]:03d}_q{j}", "category": "pdf",
                "file_name": r["file_name"], "file_path": r["file_path"], "file_exists": True,
                "query_type": q["need"], "test_query": q["question"], "gold_standard": "",
                "source": {"dataset": "SynthSandbox", "generator": r["model"], "need": q["need"],
                           "why_code": q["why_code"], "evidence": q["evidence"], "scope": q["scope"],
                           "file_dataset": src.get("dataset"), "domain": src.get("domain"),
                           "size_tier": src.get("size_tier"), "document_type": src.get("document_type"),
                           "num_pages": src.get("num_pages"), "size_mb": src.get("size_mb")},
            })
    CASES_OUT.write_text(json.dumps(cases, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"-> {CASES_OUT}  ({len(cases)} questions from {len(raw)} files)")
    print("  needs:", dict(Counter(c["query_type"] for c in cases).most_common()))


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

    files = load_files()
    done = {json.loads(l)["file_path"] for l in RAW.read_text(encoding="utf-8").splitlines() if l.strip()} if RAW.exists() else set()
    todo = [(fp, cs) for fp, cs in files.items() if fp not in done][: a.limit or None]
    used = Counter(n for l in (RAW.read_text(encoding="utf-8").splitlines() if RAW.exists() else []) if l.strip()
                   for n in json.loads(l).get("requested_needs", []))
    print(f"{len(files)} files, {len(done)} done, {len(todo)} to do, {a.per_file} questions each, model {OPENAI_MODEL}")
    n_ok = n_fail = n_q = 0
    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        futs = {ex.submit(one, fp, cs, a.per_file, used): fp for fp, cs in todo}
        for fut in as_completed(futs):
            try:
                rec = fut.result()
            except Exception as e:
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
