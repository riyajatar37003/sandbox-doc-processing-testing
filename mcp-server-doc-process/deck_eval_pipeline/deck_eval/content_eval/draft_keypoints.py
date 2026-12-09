"""Phase I: Draft key factual claims from a source extraction JSON.

Reads the structured .json produced by extract_layout.py (via batch_extract.py
--extract-backend layout). For each page, separately drafts key facts from:
  - raw_text  (prose only)  → modality "text"
  - each visuals[i]         → modality mapped from visual_type

The LLM sees one block at a time so modality tagging is exact — a fact from a
chart is tagged "chart", not guessed from markdown parsing.

CLI (standalone test):
    .venv/bin/python -m content_eval.draft_keypoints \
        --source-json path/to/source_package.json \
        --out keypoints.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from deck_eval.core.llm_client import LLMClient, extract_json_list


def _visual_type_to_modality(visual_type: str) -> str:
    """Map VLM's visual_type string to one of the 4 modality buckets."""
    vt = (visual_type or "").lower()
    if "table" in vt:
        return "table"
    if any(k in vt for k in ("chart", "bar", "line", "pie", "scatter", "area", "histogram")):
        return "chart"
    if any(k in vt for k in ("figure", "image", "photo", "diagram", "illustration")):
        return "figure"
    return "chart"


def _serialize_visual(visual: dict) -> str:
    """Render a visual dict into LLM-readable plain text."""
    vtype = visual.get("visual_type", "unknown")
    title = visual.get("title") or "(untitled)"
    lines = [f"[{vtype.upper()}: {title}]"]

    table = visual.get("table")
    if table and table.get("headers"):
        headers = table["headers"]
        lines.append("  Columns: " + " | ".join(h or "(blank)" for h in headers))
        for row in (table.get("rows") or []):
            lines.append("  " + " | ".join(str(c) for c in row))
    else:
        categories = visual.get("categories") or []
        series_list = visual.get("series") or []
        if categories:
            lines.append("  Categories: " + ", ".join(categories))
        for s in series_list:
            name = s.get("name") or "(unnamed)"
            vals = s.get("values") or []
            lines.append(f"  Series \"{name}\": {vals}")

    return "\n".join(lines)


_DRAFT_TEXT_PROMPT = """You are a forensic analyst examining a document page's prose text.

Extract the key factual claims — specific numbers, names, dates, percentages,
outcomes, thresholds, and cause-effect relationships. Each fact must be a single
self-contained sentence that someone could verify. Skip vague or generic statements.

Source text (page {page_num}):
---
{text}
---

OUTPUT (JSON array only, no prose):
[
  {{"fact": "one-sentence factual claim", "evidence": "verbatim quote or data from the text above"}}
]

Return at most 8 facts. If the text has fewer than 2 meaningful facts, return []."""


_DRAFT_VISUAL_PROMPT = """You are a forensic analyst examining extracted data from a {modality}.

Extract the key factual claims — specific numbers, totals, comparisons, trends,
rankings, and notable values. Each fact must be a single self-contained sentence.

Extracted data:
---
{visual_text}
---

OUTPUT (JSON array only, no prose):
[
  {{"fact": "one-sentence factual claim", "evidence": "the specific data point(s) from above"}}
]

Return at most 5 facts per visual. If the data is trivial or has fewer than 2 facts, return []."""


def draft_keypoints_from_json(source_json: dict, llm: LLMClient) -> list[dict]:
    """Draft key factual claims from every page's raw_text and visuals.

    Returns a flat list of KeyPoint dicts (see quiz_schema.py).
    """
    keypoints: list[dict] = []

    for page_key in sorted(source_json.keys(), key=lambda k: int(k)):
        page = source_json[page_key]
        page_num = int(page_key)

        # --- prose text ---
        raw_text = (page.get("raw_text") or "").strip()
        if len(raw_text) > 50:
            prompt = _DRAFT_TEXT_PROMPT.format(page_num=page_num, text=raw_text)
            try:
                raw_resp = llm.complete(prompt)
                facts = extract_json_list(raw_resp, "facts")
                if not isinstance(facts, list):
                    facts = []
            except Exception as exc:
                print(f"[draft_keypoints] page {page_num} text: LLM failed ({exc})", file=sys.stderr)
                facts = []

            for f in facts:
                if isinstance(f, dict) and f.get("fact"):
                    keypoints.append({
                        "fact": f["fact"],
                        "source_page": page_num,
                        "modality": "text",
                        "evidence": f.get("evidence", ""),
                        "verified": False,
                    })

        # --- visuals ---
        for vi, visual in enumerate(page.get("visuals") or []):
            modality = _visual_type_to_modality(visual.get("visual_type", ""))
            visual_text = _serialize_visual(visual)

            if len(visual_text.strip()) < 20:
                continue

            prompt = _DRAFT_VISUAL_PROMPT.format(modality=modality, visual_text=visual_text)
            try:
                raw_resp = llm.complete(prompt)
                facts = extract_json_list(raw_resp, "facts")
                if not isinstance(facts, list):
                    facts = []
            except Exception as exc:
                print(f"[draft_keypoints] page {page_num} visual {vi}: LLM failed ({exc})", file=sys.stderr)
                facts = []

            for f in facts:
                if isinstance(f, dict) and f.get("fact"):
                    keypoints.append({
                        "fact": f["fact"],
                        "source_page": page_num,
                        "modality": modality,
                        "evidence": f.get("evidence", ""),
                        "verified": False,
                    })

    return keypoints


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source-json", required=True, help="Path to *_source_package.json")
    parser.add_argument("--out", required=True, help="Output keypoints JSON path")
    args = parser.parse_args()

    with open(args.source_json) as f:
        source = json.load(f)

    llm = LLMClient()
    keypoints = draft_keypoints_from_json(source, llm)

    with open(args.out, "w") as f:
        json.dump(keypoints, f, ensure_ascii=False, indent=2)

    by_mod = {}
    for kp in keypoints:
        m = kp["modality"]
        by_mod[m] = by_mod.get(m, 0) + 1
    print(f"[draft_keypoints] {len(keypoints)} keypoints drafted: {by_mod}", file=sys.stderr)


if __name__ == "__main__":
    main()
