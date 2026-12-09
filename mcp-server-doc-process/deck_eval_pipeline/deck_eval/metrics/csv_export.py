"""Flatten one or more eval_ppt.py JSON reports into a single CSV: one row per
slide, one column per metric. Deck-level-only metrics (success, element_overflow,
overlap, margin, font_consistency, color_contrast, editability, pei,
coherence, content accuracy) don't have a per-slide breakdown today -- their
single deck value is repeated on every slide row of that file so the CSV
stays fully denormalized (easy to filter/pivot in Excel/pandas without joins).
"""

from __future__ import annotations

import csv
import os
from typing import Any, Dict, List, Optional

# Per-slide columns, in output order, with how to pull them out of a report.
_PER_SLIDE_SOURCES = [
    ("word_count", lambda r: r.get("structural", {}).get("details", {}).get("per_slide_word_counts")),
    ("text_density", lambda r: r.get("structural", {}).get("details", {}).get("per_slide_text_density")),
    ("overlap", lambda r: r.get("structural", {}).get("details", {}).get("per_slide_overlap")),
    ("alignment", lambda r: r.get("structural", {}).get("details", {}).get("per_slide_alignment")),
    ("empty_placeholders", lambda r: r.get("structural", {}).get("details", {}).get("per_slide_empty_placeholders")),
    ("harmony_score", lambda r: r.get("aesthetics", {}).get("harmony", {}).get("per_slide_score")),
    ("colorfulness", lambda r: r.get("aesthetics", {}).get("engagement", {}).get("raw_colorfulness")),
    ("usability_contrast", lambda r: r.get("aesthetics", {}).get("usability", {}).get("per_slide_contrast_mean")),
    ("visual_rhythm_score", lambda r: r.get("aesthetics", {}).get("visual_rhythm", {}).get("hrv", {}).get("normalized_scores")),
    ("whitespace", lambda r: r.get("aesthetics", {}).get("whitespace", {}).get("per_slide")),
]

# Deck-level columns, repeated on every slide row for that file.
_DECK_LEVEL_SOURCES = [
    ("success", lambda r: r.get("structural", {}).get("success")),
    ("element_overflow", lambda r: r.get("structural", {}).get("element_overflow")),
    ("text_overflow", lambda r: r.get("structural", {}).get("text_overflow")),
    ("overlap", lambda r: r.get("structural", {}).get("overlap")),
    ("margin", lambda r: r.get("structural", {}).get("margin")),
    ("font_consistency", lambda r: r.get("structural", {}).get("font_consistency")),
    ("color_contrast", lambda r: r.get("structural", {}).get("color_contrast")),
    ("editability", lambda r: r.get("structural", {}).get("editability")),
    ("empty_placeholder", lambda r: r.get("structural", {}).get("empty_placeholder")),
    ("pei_level", lambda r: r.get("editability_pei", {}).get("level")),
    ("pei_level_name", lambda r: r.get("editability_pei", {}).get("level_name")),
    ("aesthetics_total_score", lambda r: r.get("aesthetics", {}).get("total_score")),
    ("coherence_score", lambda r: r.get("coherence", {}).get("score")),
    ("content_accuracy", lambda r: r.get("content_fidelity", {}).get("accuracy")),
]


def _n_slides(report: Dict[str, Any]) -> int:
    n = report.get("structural", {}).get("details", {}).get("n_slides")
    if n:
        return int(n)
    for _, getter in _PER_SLIDE_SOURCES:
        vals = getter(report)
        if vals:
            return len(vals)
    return 1  # deck-level-only report (e.g. --metrics pei alone) -> one summary row


def export_csv(reports: List[Dict[str, Any]], out_path: str) -> None:
    per_slide_cols = [name for name, _ in _PER_SLIDE_SOURCES]
    deck_cols = [name for name, _ in _DECK_LEVEL_SOURCES]
    header = ["file", "slide_index"] + per_slide_cols + deck_cols

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(header)

        for report in reports:
            file_name = os.path.basename(report.get("pptx_path", ""))
            n_slides = _n_slides(report)

            per_slide_values: Dict[str, Optional[List[Any]]] = {
                name: getter(report) for name, getter in _PER_SLIDE_SOURCES
            }
            deck_values = {name: getter(report) for name, getter in _DECK_LEVEL_SOURCES}

            for slide_idx in range(1, n_slides + 1):
                row = [file_name, slide_idx]
                for name in per_slide_cols:
                    vals = per_slide_values[name]
                    row.append(vals[slide_idx - 1] if vals and slide_idx - 1 < len(vals) else "")
                for name in deck_cols:
                    row.append(deck_values[name] if deck_values[name] is not None else "")
                writer.writerow(row)
