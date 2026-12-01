"""GPT-5.4 questions for the office-file sets (same gateway endpoint as gen_sandbox_questions.py).

One call per file. The writer sees the file's statistics, its slide titles or headings, and text from a few
slides or places, and writes questions that need code on the file plus read-only questions that mirror them
in topic, terms and tone (so the router must learn the need, not the wording). Labels still come from Fable.

    synth_slides   Zenodo10K decks (data/synth_office/synth_slides_decks.json): 2 + 2 questions per deck.
                   Decks with a 5-slide copy: the writer sees only the 5 kept slides, never cites slide
                   numbers, and every question is asked on both the full deck and the 5-slide copy.
    synth_docx     docx converted from benchmark PDFs (data/synth_office/docx_files.json): 1 + 1 per file,
                   no page numbers (a Word file has no fixed pages).

    python gen_office_questions.py synth_slides|synth_docx [--workers 4]
"""

from __future__ import annotations

import argparse
import json
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed

from gen_sandbox_questions import BANNED, DOC_QNA, OPENAI_MODEL, ROUTER, ContentFiltered, call_openai, parse_json

OUT = ROUTER / "data/synth_office"
NUM_REF = {"synth_slides": re.compile(r"\bslides?\s*(no\.?|number|#)?\s*\d", re.I),
           "synth_docx": re.compile(r"\b(pages?|p\.)\s*\d|\bpage\b", re.I)}

NEEDS = {
    "count_many": "an exact count over many items across the file (occurrences of a term, bullet points, tables, "
                  "images, rows of long tables, {units} that contain something)",
    "aggregate_many": "a sum, average, minimum or maximum over many values spread across the file",
    "sort_filter_many": "sorting, ranking or filtering many rows or items gathered from across the file",
    "distinct_values": "the complete list of unique values of something across the file (every distinct name, "
                       "year, organisation, country or unit)",
    "exhaustive_search": "every place something occurs ({units} or sections that mention a term, every table that "
                         "reports a quantity)",
    "produce_file": "a new file made from the content (tables exported to Excel or CSV, every image saved, a "
                    "chart plotted from figures in the file, the file saved in another format)",
    "modify_file": "a changed copy of the file ({modify})",
    "file_structure": "exact facts about the file that reading cannot give reliably (fonts used, {structure}, "
                      "embedded image count and resolution, metadata such as author or last-modified date, exact "
                      "word count)",
}
KINDS = {
    "count_few": "an exact count of a few items in one place (bullets of one {unit}, rows of one short table), "
                 "at most about 15 items",
    "aggregate_few": "a sum, average, minimum or maximum over a handful of values in one table or {unit}",
    "list_one_place": "the items of one list, one table column or one {unit}, as stated",
    "locate": "which {unit} or section covers a topic, findable from {locate}",
    "extract_to_reply": "values copied from one table into the reply (as a small table in the answer; no file)",
    "summarise_compare": "a summary, explanation or comparison of parts or of the whole file",
    "visible_fact": "a fact a reader sees directly (the title, the presenter or author, a heading, what one "
                    "{unit} says)",
}
FILL = {
    "synth_slides": {"units": "slides", "unit": "slide", "locate": "slide titles",
                     "modify": "slides deleted, reordered or merged, a term replaced on every slide, fonts or "
                               "colours changed, the deck split into parts",
                     "structure": "slide layouts used, which slides have speaker notes"},
    "synth_docx": {"units": "sections", "unit": "section", "locate": "headings",
                   "modify": "a section removed, a term replaced throughout, headings restyled, tables "
                             "reformatted, the document split into parts",
                   "structure": "styles used, number of tables"},
}

SYSTEM = """You write questions that a user of a document question-answering assistant could ask about one
attached {what}. They will train a router that decides whether a question needs code run on the file.

Write two groups:
A. {n} question(s) that NEED code: a model given the whole file that reads it perfectly still could not
   answer reliably, or could not deliver what is asked, without running code on the file. A long file is
   not a reason by itself; the question itself must need code.
B. {n} question(s) that do NOT need code: a model given the whole file answers them in one reply by reading,
   finding values or doing arithmetic on a handful of numbers it can see. No file is produced or changed.
   Each mirrors one group-A question in topic, terms and tone (similar length and phrasing, the same table
   or term) but changes what is asked so that reading is enough: one place instead of the whole file, a
   few items instead of many, the reply instead of a new file, a stated fact instead of a computed one.

Fit every question to THIS file: use terms, tables and sections that appear in what you are given; do not
invent content the file gives no sign of. {extra}
Write like a real user: plain, natural wording, varied length and style. Never mention code, Python,
scripts, programs, a sandbox or tools.

Kinds of need for group A:
{needs}

Kinds for group B:
{kinds}

Reply with JSON only:
{{"questions": [{{"group": "A" | "B", "question": "...", "kind": "<kind>", "why": "one sentence"}}]}}"""

EXTRA = {
    "synth_slides": "Never cite slide numbers: ask about content, titles or topics instead. Only ask about content "
                    "in the slides whose text you are shown (other slides are listed by title only).",
    "synth_docx": "Never cite page numbers (a Word document has no fixed pages): refer to sections, headings and "
                  "tables instead.",
}
_lock = threading.Lock()


def system(which: str, n: int) -> str:
    f = FILL[which]
    return SYSTEM.format(what="PowerPoint deck (.pptx)" if which == "synth_slides" else "Word document (.docx)", n=n,
                         extra=EXTRA[which],
                         needs="\n".join(f"- {k}: {v.format(**f)}" for k, v in NEEDS.items()),
                         kinds="\n".join(f"- {k}: {v.format(**f)}" for k, v in KINDS.items()))


def user_slides(d: dict, needs: list, kinds: list) -> str:
    parts = [f"FILE: {d['name']} ({d['slides']} slides, {d['tables']} tables, {d['pictures']} pictures). "
             f"Deck title: {d['title']}",
             "SLIDE TITLES (all slides):\n" + "\n".join(f"- {t}" for t in d["titles"] if t),
             "TEXT OF THE SLIDES YOU MAY ASK ABOUT:\n" + "\n".join(
                 f"--- slide ({s['tables']} tables, {s['pictures']} pictures) ---\n{s['text']}" for s in d["shown_text"])]
    parts.append(f"WRITE {len(needs)} group-A questions (kinds: {', '.join(needs)}) and {len(kinds)} group-B "
                 f"questions (kinds: {', '.join(kinds)})")
    return "\n\n".join(parts)


def user_docx(d: dict, needs: list, kinds: list) -> str:
    parts = [f"FILE: {d['docx']} ({d['paragraphs']} paragraphs, {d['tables']} tables, {d['chars']:,} characters)",
             "HEADINGS:\n" + ("\n".join(f"- {h}" for h in d["headings"]) or "(no heading styles)"),
             "TEXT FROM A FEW PLACES:\n" + "\n".join(f"--- excerpt {i + 1} ---\n{t}" for i, t in enumerate(d["sample"])),
             "QUESTIONS USERS ALREADY ASKED ABOUT THIS FILE (do not repeat):\n"
             + ("\n".join(f"- {q}" for q in d["bench_questions"]) or "(none)")]
    parts.append(f"WRITE {len(needs)} group-A questions (kinds: {', '.join(needs)}) and {len(kinds)} group-B "
                 f"questions (kinds: {', '.join(kinds)})")
    return "\n\n".join(parts)


def pick(pool: list, k: int, used: Counter) -> list:
    with _lock:
        chosen = sorted(pool, key=lambda n: (used[n], pool.index(n)))[:k]
        used.update(chosen)
    return chosen


def one(which: str, d: dict, n: int, used_a: Counter, used_b: Counter) -> dict:
    needs, kinds = pick(list(NEEDS), n, used_a), pick(list(KINDS), n, used_b)
    user = (user_slides if which == "synth_slides" else user_docx)(d, needs, kinds)
    key = d.get("deck", d.get("file"))
    rec = {"key": key, "needs": needs, "kinds": kinds, "model": OPENAI_MODEL, "ts": time.time()}
    try:
        obj = parse_json(call_openai(system(which, n), user))
    except ContentFiltered as e:
        return {**rec, "error": f"content_filtered: {e}"}
    seen = {q.lower() for q in d.get("bench_questions", [])}
    qs, dropped = [], []
    for q in obj.get("questions", []):
        text, grp = str(q.get("question", "")).strip(), q.get("group")
        ok_kind = q.get("kind") in (NEEDS if grp == "A" else KINDS)
        if not text or text.lower() in seen or BANNED.search(text) or NUM_REF[which].search(text) or not ok_kind:
            dropped.append(q)
            continue
        seen.add(text.lower())
        qs.append({"question": text, "group": grp, "kind": q["kind"], "why": str(q.get("why", ""))})
    return {**rec, "questions": qs, "dropped": dropped}


def write_cases(which: str) -> None:
    raw = {json.loads(l)["key"]: json.loads(l) for l in (OUT / f"{which}_raw.jsonl").read_text().splitlines() if l.strip()}
    cases = []
    if which == "synth_slides":
        for d in json.loads((OUT / "synth_slides_decks.json").read_text()):
            for j, q in enumerate(raw.get(d["deck"], {}).get("questions", []), 1):
                for size, path in d["paths"].items():
                    cases.append({
                        "id": f"SynthSlides__d{d['deck']:03d}_q{j}_{size}", "category": "pptx", "file_name": d["name"],
                        "file_path": path, "file_exists": True, "query_type": q["kind"], "test_query": q["question"],
                        "gold_standard": "",
                        "source": {"dataset": "SynthSlides", "generator": OPENAI_MODEL, "group": q["group"],
                                   "kind": q["kind"], "why": q["why"], "deck": d["deck"], "size": size,
                                   "slides": 5 if size == "s5" else d["slides"], "zenodo_doi": d["doi"],
                                   "licence": d["license"], "mirrors": f"SynthSlides__d{d['deck']:03d}_q{j}"},
                    })
        out = DOC_QNA / "cases_synth_slides.json"
    else:
        for d in json.loads((OUT / "docx_files.json").read_text()):
            for j, q in enumerate(raw.get(d["file"], {}).get("questions", []), 1):
                cases.append({
                    "id": f"SynthDocx__f{d['file']:03d}_q{j}", "category": "docx", "file_name": d["docx"],
                    "file_path": d["path"], "file_exists": True, "query_type": q["kind"], "test_query": q["question"],
                    "gold_standard": "",
                    "source": {"dataset": "SynthDocx", "generator": OPENAI_MODEL, "group": q["group"], "kind": q["kind"],
                               "why": q["why"], "file": d["file"], "tier": d["tier"], "pdf": d["pdf"],
                               "pdf_pages": d["pdf_pages"]},
                })
        out = DOC_QNA / "cases_synth_docx.json"
    out.write_text(json.dumps(cases, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"-> {out.name}: {len(cases)} questions; groups {dict(Counter(c['source']['group'] for c in cases))}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("which", choices=["synth_slides", "synth_docx"])
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args()
    items = json.loads((OUT / ("synth_slides_decks.json" if a.which == "synth_slides" else "docx_files.json")).read_text())
    n = 2 if a.which == "synth_slides" else 1
    raw_p = OUT / f"{a.which}_raw.jsonl"
    prev = [json.loads(l) for l in raw_p.read_text().splitlines() if l.strip()] if raw_p.exists() else []
    done = {r["key"] for r in prev if not r.get("error")}
    used_a = Counter(x for r in prev for x in r.get("needs", []))
    used_b = Counter(x for r in prev for x in r.get("kinds", []))
    todo = [d for d in items if d.get("deck", d.get("file")) not in done]
    print(f"{a.which}: {len(items)} files, {len(done)} done, {len(todo)} to do, model {OPENAI_MODEL}", flush=True)
    nq = fail = 0
    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        futs = {ex.submit(one, a.which, d, n, used_a, used_b): d for d in todo}
        for k, fut in enumerate(as_completed(futs), 1):
            try:
                rec = fut.result()
            except Exception as e:  # noqa: BLE001
                fail += 1
                print(f"  failed: {type(e).__name__}: {str(e)[:160]}", flush=True)
                continue
            with _lock, raw_p.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            nq += len(rec.get("questions", []))
            if k % 20 == 0 or k == len(todo):
                print(f"  {k}/{len(todo)} files, {nq} questions, {fail} failed", flush=True)
    write_cases(a.which)


if __name__ == "__main__":
    main()
