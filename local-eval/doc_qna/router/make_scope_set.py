"""Scope x length contrast set for PDFs: the same counting / listing question on a long PDF and on its first pages.

v6 learned words ("figure" -> direct) instead of what a question covers: "How many figures appear in the report?"
on a 300-page report scored 0.001. This set teaches that the scope asked about and the file's length decide.

For each unused long text PDF (30-400 pages) a short copy holds its first 5-10 pages (same file name, so both
copies share a file group and never sit on both sides of a split). GPT-5.4 (same gateway endpoint) writes 6
questions about countable or listable things: 3 about the whole document, 3 about one page or a small range
inside the short copy, each local question mirroring a whole question's object. Every question is asked on
both copies. Fable labels them like any other question; no label comes from here.

    python make_scope_set.py          # -> data/synth_scope/, ../cases_synth_scope.json, ../cases_scope_test.json
SynthScope: 100 PDFs for training. ScopeTest: 20 other PDFs, labelled but never trained on.
"""

from __future__ import annotations

import json
import os
import random
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import fitz

from gen_sandbox_questions import BANNED, DOC_QNA, OPENAI_MODEL, ROUTER, ContentFiltered, call_openai, parse_json

OUT = ROUTER / "data/synth_scope"
PDFBENCH = DOC_QNA / "dataset/pdfbench/unified"
USED = ["cases.json", "cases_pdfbench_small.json", "cases_synthdoc.json", "cases_synth_sandbox.json", "cases_synth_direct.json"]
N_TRAIN, N_TEST = 100, 20

SYSTEM = """You write questions that a user of a document question-answering assistant could ask about one
attached PDF. They will train a router that decides whether a question needs code run on the file.

Write 6 questions about things in this PDF that can be counted, listed or located: figures, charts, images,
tables, footnotes, references or citations, headings, mentions of a term, numbers of one kind, pages that
contain something.
- 3 "whole" questions ask about the ENTIRE document. Do not cite page numbers or ranges.
- 3 "local" questions ask about one page or a small page range INSIDE PAGES 1-{k} (cite the pages). Each
  local question asks about the same kind of thing as one whole question (same object, similar wording).
Use different objects across the 3 pairs, and vary the wording a lot (how many / count / number of / list
every / which pages / give me all), length and tone, like different real users. Fit the questions to THIS
file: use objects and terms that appear in what you are given. Never mention code, Python, scripts, programs,
a sandbox or tools. Do not say whether a question is easy or hard.

Reply with JSON only:
{{"questions": [{{"scope": "whole" | "local", "object": "<figures|charts|images|tables|footnotes|references|headings|term|numbers|pages>",
  "question": "...", "pair": <1-3, the pair it belongs to>}}]}}"""
_lock = threading.Lock()


def pick_pdfs() -> list:
    used = set()
    for f in USED:
        for c in json.loads((DOC_QNA / f).read_text(encoding="utf-8")):
            if c.get("file_path"):
                used.add(Path(c["file_path"]).name)
    conv = ROUTER / "data/synth_office/docx_conversions.jsonl"
    used |= {Path(json.loads(l)["pdf"]).name for l in conv.read_text().splitlines() if l.strip()}
    full = json.loads((PDFBENCH / "full.json").read_text(encoding="utf-8"))
    pdfs = {}
    for r in full:
        f = r["pdf"]
        if (r["dataset"] != "SlideVQA" and f["file_name"] not in used and f.get("document_type") == "native"
                and (f.get("avg_chars_per_page") or 0) >= 300 and 30 <= (f.get("num_pages") or 0) <= 400):
            pdfs[f["path"]] = {"path": f["path"], "dataset": r["dataset"], "pages": f["num_pages"]}
    rng = random.Random(31)
    longs = sorted((p for p in pdfs.values() if p["pages"] >= 61), key=lambda p: p["path"])
    mids = sorted((p for p in pdfs.values() if p["pages"] < 61), key=lambda p: p["path"])
    rng.shuffle(longs), rng.shuffle(mids)
    chosen = (longs + mids)[: N_TRAIN + N_TEST]
    rng.shuffle(chosen)
    return chosen


def build(i: int, p: dict) -> dict:
    src = PDFBENCH / p["path"]
    k = random.Random(100 + i).randint(5, 10)
    name = f"{p['dataset'].replace('-', '')}__{src.stem}.pdf"
    short = OUT / "short" / name
    long_ = OUT / "long" / name
    short.parent.mkdir(parents=True, exist_ok=True)
    long_.parent.mkdir(parents=True, exist_ok=True)
    if not long_.exists():
        os.link(src, long_) if src.stat().st_dev == long_.parent.stat().st_dev else long_.write_bytes(src.read_bytes())
    doc = fitz.open(src)
    try:
        if not short.exists():
            s = fitz.open()
            s.insert_pdf(doc, from_page=0, to_page=k - 1)
            s.save(short, garbage=3, deflate=True)
            s.close()
        first = [(j + 1, len(doc[j].get_images(full=False)), doc[j].get_text("text").strip()[:700]) for j in range(k)]
        n = doc.page_count
        later = [(j + 1, len(doc[j].get_images(full=False)), doc[j].get_text("text").strip()[:500])
                 for j in sorted({round(k + t * (n - 1 - k) / 3) for t in range(4)}) if j < n]
        outline = [(lvl, t.strip()[:90], pg) for lvl, t, pg in doc.get_toc()[:40]]
    finally:
        doc.close()
    return {"i": i, "name": name, "dataset": p["dataset"], "pages": n, "k": k, "short": str(short.relative_to(DOC_QNA)),
            "long": str(long_.relative_to(DOC_QNA)), "first": first, "later": later, "outline": outline}


def user(d: dict) -> str:
    parts = [f"FILE: {d['name']} ({d['pages']} pages). Local questions must stay inside pages 1-{d['k']}.",
             "OUTLINE:\n" + ("\n".join(f"{'  ' * (l - 1)}- {t} (p. {pg})" for l, t, pg in d["outline"]) or "(none)"),
             f"PAGES 1-{d['k']}:\n" + "\n".join(f"--- page {j} ({m} images) ---\n{t or '(no text)'}" for j, m, t in d["first"]),
             "SAMPLED LATER PAGES:\n" + "\n".join(f"--- page {j} ({m} images) ---\n{t or '(no text)'}" for j, m, t in d["later"])]
    return "\n\n".join(parts)


def page_ok(q: str, k: int) -> bool:
    nums = []
    for a, b in re.findall(r"\b(?:pages?|p\.)\s*(\d+)(?:\s*(?:-|–|to|and|through)\s*(\d+))?", q, re.I):
        nums += [int(a)] + ([int(b)] if b else [])
    return all(1 <= n <= k for n in nums)


def gen(d: dict) -> dict:
    rec = {"i": d["i"], "model": OPENAI_MODEL, "ts": time.time()}
    try:
        obj = parse_json(call_openai(SYSTEM.format(k=d["k"]), user(d)))
    except ContentFiltered as e:
        return {**rec, "error": f"content_filtered: {e}"}
    qs, dropped = [], []
    for q in obj.get("questions", []):
        text, scope = str(q.get("question", "")).strip(), q.get("scope")
        has_pages = bool(re.search(r"\b(pages?|p\.)\s*\d", text, re.I))
        bad = (not text or BANNED.search(text) or scope not in ("whole", "local") or (scope == "whole" and has_pages)
               or (scope == "local" and (not has_pages or not page_ok(text, d["k"]))))
        (dropped if bad else qs).append({"question": text, "scope": scope, "object": q.get("object"), "pair": q.get("pair")})
    return {**rec, "questions": qs, "dropped": dropped}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    chosen = pick_pdfs()
    print(f"{len(chosen)} PDFs: {dict(Counter(p['dataset'] for p in chosen))}; pages "
          f"{min(p['pages'] for p in chosen)}-{max(p['pages'] for p in chosen)}", flush=True)
    files = [build(i, p) for i, p in enumerate(chosen)]
    (OUT / "files.json").write_text(json.dumps(files, indent=1, ensure_ascii=False), encoding="utf-8")
    raw_p = OUT / "raw.jsonl"
    done = {json.loads(l)["i"]: json.loads(l) for l in raw_p.read_text().splitlines() if l.strip()} if raw_p.exists() else {}
    todo = [d for d in files if d["i"] not in done or done[d["i"]].get("error")]
    with ThreadPoolExecutor(max_workers=4) as ex:
        for fut in as_completed([ex.submit(gen, d) for d in todo]):
            try:
                rec = fut.result()
            except Exception as e:  # noqa: BLE001
                print(f"  failed: {type(e).__name__}: {str(e)[:160]}", flush=True)
                continue
            with _lock, raw_p.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            done[rec["i"]] = rec
    sets = {"SynthScope": ([], DOC_QNA / "cases_synth_scope.json"), "ScopeTest": ([], DOC_QNA / "cases_scope_test.json")}
    for d in files:
        ds = "SynthScope" if d["i"] < N_TRAIN else "ScopeTest"
        for j, q in enumerate(done.get(d["i"], {}).get("questions", []), 1):
            for size in ("long", "short"):
                sets[ds][0].append({
                    "id": f"{ds}__f{d['i']:03d}_q{j}_{size}", "category": "pdf", "file_name": d["name"], "file_path": d[size],
                    "file_exists": True, "query_type": f"{q['scope']}_{q['object']}", "test_query": q["question"], "gold_standard": "",
                    "source": {"dataset": ds, "generator": OPENAI_MODEL, "scope": q["scope"], "object": q["object"],
                               "size": size, "pages": d["k"] if size == "short" else d["pages"], "file_dataset": d["dataset"],
                               "mirrors": f"{ds}__f{d['i']:03d}_q{j}"}})
    for ds, (cases, path) in sets.items():
        path.write_text(json.dumps(cases, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"-> {path.name}: {len(cases)} questions; scope {dict(Counter(c['source']['scope'] for c in cases))}", flush=True)
    print("dropped:", sum(len(r.get("dropped", [])) for r in done.values()), "errors:", sum(1 for r in done.values() if r.get("error")))


if __name__ == "__main__":
    main()
