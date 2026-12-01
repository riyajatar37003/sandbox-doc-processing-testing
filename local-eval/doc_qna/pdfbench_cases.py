"""Convert a pdfbench unified JSON (small.json / full.json) into the harness case format.

    python3 pdfbench_cases.py dataset/pdfbench/unified/small.json cases_pdfbench_small.json

Every case gets category "pdf" (the auto-judge only knows fixed category names); the
source fields (dataset, domain, size tier, pages, ...) are kept on the case. File paths
are relative to doc_qna/ when the PDFs live under it (dataset/pdfbench/...), the same
root the harness and the labeler resolve against; otherwise they are absolute.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path


DOC_QNA = Path(__file__).resolve().parent


def rel_or_abs(path: Path) -> str:
    try:
        return str(path.relative_to(DOC_QNA))
    except ValueError:
        return str(path)


def convert(src: Path) -> list:
    base = src.resolve().parent
    out = []
    for it in json.loads(src.read_text(encoding="utf-8")):
        pdf = it["pdf"]
        path = base / pdf["path"]
        out.append({
            "id": it["qa_id"].replace(":", "__"),
            "category": "pdf",
            "file_name": pdf["file_name"],
            "file_path": rel_or_abs(path),
            "file_exists": path.exists(),
            "query_type": it.get("question_type") or "",
            "test_query": it["question"],
            "gold_standard": it["answer"],
            "source": {
                "qa_id": it["qa_id"], "dataset": it["dataset"], "domain": it["domain"],
                "size_tier": pdf.get("size_tier"), "document_type": pdf.get("document_type"),
                "num_pages": pdf.get("num_pages"), "size_mb": pdf.get("size_mb"),
                "unanswerable": it.get("unanswerable"), "answer_type": it.get("answer_type"),
                "answer_pages": it.get("answer_pages"), "answer_source_types": it.get("answer_source_types"),
            },
        })
    return out


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    cases = convert(Path(sys.argv[1]))
    ids = Counter(c["id"] for c in cases)
    dup = [i for i, n in ids.items() if n > 1]
    if dup:
        sys.exit(f"duplicate ids after conversion: {dup[:5]}")
    missing = [c["id"] for c in cases if not c["file_exists"]]
    Path(sys.argv[2]).write_text(json.dumps(cases, indent=1, ensure_ascii=False), encoding="utf-8")
    tiers = Counter(c["source"]["size_tier"] for c in cases)
    print(f"{len(cases)} cases -> {sys.argv[2]}  (missing files: {len(missing)}; tiers: {dict(tiers)})")


if __name__ == "__main__":
    main()
