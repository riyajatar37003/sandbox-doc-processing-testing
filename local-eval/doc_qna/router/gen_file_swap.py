"""Same question, different file size: twins of the synthetic spreadsheets.

v5 learned that "How many rows of data are in this sheet?" is sandbox even on a 7-row sheet, because every
plain row-count question it saw was on a large sheet. This rebuilds each of the 160 synthetic workbooks at two
other sizes (same recipe and seed, so the same sheets, columns, ID scheme and first rows; only the row count
differs) and asks the file's size_dependent and reading questions again on each twin. Fable labels them like
any other question, so the model sees the same words on 7, 700 and 30,000 rows with their own routes.

    python gen_file_swap.py      # -> data/synth_sheets/swap_files/, data/synth_sheets/swap.jsonl, ../cases_synth_swap.json

No LLM here: the questions are the existing GPT-5.4 questions, the files are rebuilt locally.
A question is not reused on a twin when it names an ID the twin doesn't contain, quotes the original row
count, or names the original file.
"""

from __future__ import annotations

import json
import random
import re
import zipfile
from collections import Counter
from pathlib import Path

import make_synth_sheets as mss

ROUTER = Path(__file__).resolve().parent
DOC_QNA = ROUTER.parent
RAW = ROUTER / "data/synth_sheets/raw.jsonl"
SWAP_DIR = ROUTER / "data/synth_sheets/swap_files"
OUT = ROUTER / "data/synth_sheets/swap.jsonl"
CASES_OUT = DOC_QNA / "cases_synth_swap.json"
KINDS = ("size_dependent", "reading")          # needs_code (make/change a file) is sandbox at any size
SIZES = {"small": (6, 80), "medium": (81, 5000), "large": (5001, 40000)}
ID = re.compile(r"\b[A-Z]{1,4}-?\d{3,}\b")


def size_of(rows: int) -> str:
    return next(k for k, (lo, hi) in SIZES.items() if rows <= hi)


def twin_rows(idx: int, rows: int) -> list:
    r = random.Random(5000 + idx)
    out = []
    for k in [s for s in SIZES if s != size_of(rows)]:
        lo, hi = SIZES[k]
        out.append((k, int(round(lo * (hi / lo) ** r.random()))))
    return out


def file_text(path: Path) -> str:
    if path.suffix == ".csv":
        return path.read_text(encoding="utf-8")
    with zipfile.ZipFile(path) as z:
        return " ".join(z.read(n).decode("utf-8", "replace") for n in z.namelist()
                        if n == "xl/sharedStrings.xml" or n.startswith("xl/worksheets/"))


def usable(q: str, src: dict, text: str) -> str:
    """'' if the question can be asked on the twin, else why not."""
    missing = [t for t in ID.findall(q) if t not in text]
    if missing:
        return f"names {missing[0]}, not in the twin"
    if re.search(rf"\b{src['rows']}\b", q.replace(",", "")):
        return "quotes the original row count"
    if Path(src["name"]).stem.lower() in q.lower():
        return "names the original file"
    return ""


def main() -> None:
    SWAP_DIR.mkdir(parents=True, exist_ok=True)
    mss.FILES = SWAP_DIR
    raw = sorted((json.loads(l) for l in RAW.read_text(encoding="utf-8").splitlines() if l.strip()), key=lambda r: r["idx"])
    recs, cases, skipped = [], [], Counter()
    for src in raw:
        p0 = mss.plan(src["idx"])
        assert p0["rows"] == src["rows"] and p0["name"] == src["name"], src["name"]
        stem, ext = Path(src["name"]).stem, Path(src["name"]).suffix
        for t, (size, rows) in enumerate(twin_rows(src["idx"], src["rows"]), 1):
            p = {**p0, "rows": rows, "name": f"{stem}_t{t}{ext}"}
            mss.build(p)
            path = SWAP_DIR / p["name"]
            text = file_text(path)
            size_mb = round(path.stat().st_size / 1e6, 3)
            kept = []
            for j, q in enumerate(src.get("questions", []), 1):
                if q["kind"] not in KINDS:
                    continue
                why_not = usable(q["question"], src, text)
                if why_not:
                    skipped[why_not.split(",")[0].split(" ")[0] if why_not.startswith("names") and "file" not in why_not else why_not] += 1
                    continue
                kept.append(j)
                cases.append({
                    "id": f"SynthSwap__w{src['idx']:03d}_q{j}_t{t}", "category": "excel",
                    "file_name": p["name"], "file_path": str(path.relative_to(DOC_QNA)), "file_exists": True,
                    "query_type": q["kind"], "test_query": q["question"], "gold_standard": "",
                    "source": {"dataset": "SynthSwap", "generator": src["model"], "need": q["kind"], "why": q["why"],
                               "mirrors": f"SynthSheets__w{src['idx']:03d}_q{j}", "orig_rows": src["rows"],
                               "domain": p["domain"], "rows": rows, "size": size, "csv": p["csv"],
                               "extras": p["extras"], "chart": p["chart"], "highlight": p["highlight"],
                               "formula": p["formula"], "size_mb": size_mb},
                })
            recs.append({"idx": src["idx"], "twin": t, "size": size, "rows": rows, "orig_rows": src["rows"],
                         "name": p["name"], "file_path": str(path.relative_to(DOC_QNA)), "size_mb": size_mb,
                         "questions_reused": kept})
    OUT.write_text("".join(json.dumps(r) + "\n" for r in recs), encoding="utf-8")
    CASES_OUT.write_text(json.dumps(cases, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"-> {CASES_OUT}  ({len(cases)} questions on {len(recs)} twin files; not reused: {dict(skipped)})")
    print("  kinds:", dict(Counter(c["query_type"] for c in cases)))
    print("  twin sizes:", dict(Counter(c["source"]["size"] for c in cases)))
    print(f"  files: {sum(r['size_mb'] for r in recs):.0f} MB")


if __name__ == "__main__":
    main()
