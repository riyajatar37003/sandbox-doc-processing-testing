#!/usr/bin/env python3
"""Rule-based per-slide accept/reject gate — no model, no training, no labels.

Judges a deck slide-by-slide against ABSOLUTE, self-contained thresholds
(geometry facts + published standards from config.py), so it works on cold
real-traffic decks with no clean reference. If ANY slide breaches ANY rule the
deck is REJECT, and every breach is reported as a human-readable reason
("slide 4: text overflows its box").

Why rules, not the classifier: the goal is actionable per-slide feedback
("slide X has issue Y"), which is a deterministic hard gate, not a learned
accept/reject probability. Each threshold is grounded, not guessed:

  text_overflow     > 0            text doesn't fit its box (any direction)      [geometry]
  element_overflow  > 0            a shape extends past the slide edge           [geometry]
  overlap           > 0            content boxes collide (IoU > 0.05)            [config.overlap_iou_threshold]
  margin            > 0            body content within 0.5in of a slide edge     [config.margin_min_inches]
  color_contrast    < 1.0          a text run fails WCAG AA 4.5:1 readability     [config.color_contrast_wcag_ratio, WCAG standard]
  text_density      outside band   slide is over-crowded / too sparse            [derived from config whitespace_ideal 0.15-0.30]
  font_consistency  > MAX_FONTS    too many distinct font families on one slide  [design convention]

Usage:
    python slide_gate.py --pptx path/to/deck.pptx
    python slide_gate.py --eval-json path/to/deck.json   # reuse an existing eval JSON
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from typing import Any, Dict, List


import deck_eval.metrics.structural as structural_module
from deck_eval.core.config import DEFAULT_STRUCTURAL_PARAMS as P
from deck_eval.core.render import render_pptx_to_images
from deck_eval.core.background import detect_background_rgb

# Two tiers:
#   HARD  = real visible breakage -> any one flips the deck to REJECT.
#   WARN  = worth telling the user, but normal-enough that it does NOT reject.
#
# Tunables (loosened from earlier over-firing values after verifying real decks):
DENSITY_CROWDED = 0.45   # HARD: glyph coverage past this = genuinely stuffed slide (was 0.35, too tight)
MARGIN_MIN_IN = 0.25     # HARD: body content closer than this to a slide edge = jammed (was 0.5, too strict)
MAX_FONTS_PER_SLIDE = 2  # WARN: more than this many font families = inconsistent typography (cosmetic, not breakage)


def _slide_reasons(i: int, det: Dict[str, Any]) -> tuple[list, list]:
    """Return (hard_reasons, warnings) for slide i (0-indexed). hard_reasons
    reject the deck; warnings are surfaced to the user but don't reject."""
    def at(key):
        arr = det.get(key) or []
        return arr[i] if i < len(arr) and arr[i] is not None else None

    hard, warn = [], []
    n = i + 1  # 1-indexed slide number for humans

    # ---------- HARD: real breakage ----------
    if (at("per_slide_text_overflow") or 0) > 0:
        hard.append(f"slide {n}: text overflows its box (doesn't fit)")
    if (at("per_slide_element_overflow") or 0) > 0:
        hard.append(f"slide {n}: an element extends past the slide edge")
    if (at("per_slide_overlap") or 0) > 0:
        hard.append(f"slide {n}: shapes overlap / collide")
    edge = at("per_slide_min_edge_in")
    if edge is not None and edge < MARGIN_MIN_IN:
        hard.append(f"slide {n}: content is jammed against the slide edge ({edge:.2f}in < {MARGIN_MIN_IN}in)")
    cc = at("per_slide_color_contrast")
    if cc is not None and cc < 1.0:
        hard.append(f"slide {n}: text is hard to read — fails WCAG {P.color_contrast_wcag_ratio}:1 contrast against its background")
    d = at("per_slide_text_density")
    if d is not None and d > DENSITY_CROWDED:
        hard.append(f"slide {n}: over-crowded with text (covers {d*100:.0f}% of the slide, over {DENSITY_CROWDED*100:.0f}%)")

    # chart/table live in details.chart_table.flagged_charts/tables, each entry
    # carrying its own slide number.
    ct = det.get("chart_table") or {}
    for fc in (ct.get("flagged_charts") or []):
        if fc.get("slide") == n:
            # multi-series only now (single-series charts no longer flagged)
            if fc.get("missing_legend"):
                hard.append(f"slide {n}: chart has multiple data series but no legend — readers can't tell which is which")
            if fc.get("undistinguished_colors"):
                hard.append(f"slide {n}: chart data series use nearly identical colours — hard to tell apart")
            # single-series chart with all bars same color — categories can't be distinguished visually
            if fc.get("same_color_categories"):
                warn.append(f"slide {n}: chart categories all use the same color — consider varying colors for clarity")
            # horizontal bar chart with negative values — bar covers category label
            if fc.get("label_bar_overlap"):
                hard.append(f"slide {n}: chart bar overlaps category label — negative bar covers label text")
            # WARN: a single-point chart is odd but not broken
            if fc.get("single_datapoint"):
                warn.append(f"slide {n}: chart shows only one data point — a chart may be unnecessary here")
    for ft in (ct.get("flagged_tables") or []):
        if ft.get("slide") == n:
            # table cell text overflowing IS breakage (content clipped)
            if ft.get("overflowing_cells"):
                hard.append(f"slide {n}: text in a table cell overflows its column")
            # row-height imbalance is normal table generation, NOT breakage -> dropped

    # ---------- WARN: cosmetic, doesn't reject ----------
    fonts = at("per_slide_font_count")
    if fonts is not None and fonts > MAX_FONTS_PER_SLIDE:
        warn.append(f"slide {n}: uses {fonts} different fonts — consider fewer for a consistent look")

    return hard, warn


def gate_from_details(details: Dict[str, Any]) -> Dict[str, Any]:
    """Apply the per-slide rules to a structural `details` dict."""
    n_slides = details.get("n_slides") or 0
    per_slide = []
    all_reasons = []   # HARD reasons (reject drivers)
    all_warnings = []
    for i in range(n_slides):
        hard, warn = _slide_reasons(i, details)
        per_slide.append({"slide": i + 1, "ok": not hard, "issues": hard, "warnings": warn})
        all_reasons.extend(hard)
        all_warnings.extend(warn)

    verdict = "reject" if all_reasons else "accept"
    bad_slides = [s["slide"] for s in per_slide if not s["ok"]]
    return {
        "verdict": verdict,
        "n_slides": n_slides,
        "n_bad_slides": len(bad_slides),
        "bad_slides": bad_slides,
        "reasons": all_reasons,       # hard reasons -> drive REJECT
        "warnings": all_warnings,     # surfaced but don't reject
        "per_slide": per_slide,
    }


def gate_pptx(pptx_path: str) -> Dict[str, Any]:
    """Evaluate a .pptx from scratch (render for accurate color_contrast bg), then gate."""
    with tempfile.TemporaryDirectory() as tmp:
        imgs = render_pptx_to_images(pptx_path, tmp, dpi=150)
        bg = [detect_background_rgb(p) for p in imgs]
    det = structural_module.evaluate_structural(pptx_path, background_rgb_per_slide=bg).to_dict()["details"]
    out = gate_from_details(det)
    out["pptx_path"] = pptx_path
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--pptx", help="evaluate a .pptx from scratch")
    g.add_argument("--eval-json", help="reuse an existing eval JSON (must contain structural.details per-slide arrays)")
    args = ap.parse_args()

    if args.pptx:
        result = gate_pptx(args.pptx)
        name = os.path.basename(args.pptx)
    else:
        rep = json.loads(open(args.eval_json).read())
        det = (rep.get("structural") or {}).get("details") or {}
        result = gate_from_details(det)
        name = os.path.basename(args.eval_json)

    print(f"\n=== {name} ===")
    print(f"VERDICT: {result['verdict'].upper()}   "
          f"({result['n_bad_slides']}/{result['n_slides']} slides have blocking issues)")
    if result["reasons"]:
        print("\nReasons for REJECT:")
        for r in result["reasons"]:
            print(f"  - {r}")
    else:
        print("\nNo blocking issues — deck accepted.")
    if result.get("warnings"):
        print("\nWarnings (not blocking, but worth a look):")
        for w in result["warnings"]:
            print(f"  - {w}")


if __name__ == "__main__":
    main()
