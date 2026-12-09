#!/usr/bin/env python3
"""Predict quality of a PPTX deck: ACCEPT or REJECT with per-slide breakdown.

Runs the full structural eval + chart/table checks + rule gate on a .pptx,
renders slides for accurate background detection, and prints:
  - Final verdict (ACCEPT / REJECT)
  - Per-slide issues (which slide, which defect)
  - Summary of reject reasons

Usage:
    python predict_quality.py path/to/deck.pptx
    python predict_quality.py path/to/deck.pptx --json        # machine-readable output
    python predict_quality.py path/to/folder/               # batch mode
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from typing import Any, Dict, List


import deck_eval.metrics.structural as structural_module
from deck_eval.metrics.chart_table_metrics import evaluate_chart_table
from deck_eval.core.render import render_pptx_to_images
from deck_eval.core.background import detect_background_rgb

from deck_eval.gate.slide_gate import gate_from_details


def evaluate(pptx_path: str) -> Dict[str, Any]:
    """Full eval + gate on a single .pptx. Returns the gate result dict."""
    with tempfile.TemporaryDirectory() as tmp:
        imgs = render_pptx_to_images(pptx_path, tmp, dpi=150)
        bg = [detect_background_rgb(p) for p in imgs]

    struct = structural_module.evaluate_structural(
        pptx_path, background_rgb_per_slide=bg
    ).to_dict()

    ct = evaluate_chart_table(pptx_path).to_dict()
    ct_details = ct.pop("details", {})
    struct.setdefault("details", {})["chart_table"] = ct_details

    result = gate_from_details(struct["details"])
    result["pptx_path"] = pptx_path
    result["metrics"] = {k: v for k, v in struct.items() if k != "details"}
    return result


def print_result(result: Dict[str, Any]) -> None:
    name = os.path.basename(result.get("pptx_path", ""))
    verdict = result["verdict"].upper()
    n_bad = result["n_bad_slides"]
    n_total = result["n_slides"]

    print(f"\n{'='*60}")
    print(f"  {name}")
    print(f"{'='*60}")
    print(f"\n  VERDICT:  {verdict}")
    print(f"  Slides:   {n_bad} defective / {n_total} total")

    if result["reasons"]:
        print(f"\n  REJECT REASONS ({len(result['reasons'])}):")
        for r in result["reasons"]:
            print(f"    - {r}")

    if result.get("warnings"):
        print(f"\n  WARNINGS ({len(result['warnings'])}):")
        for w in result["warnings"]:
            print(f"    - {w}")

    # per-slide breakdown
    per_slide = result.get("per_slide", [])
    bad_slides = [s for s in per_slide if not s["ok"] or s.get("warnings")]
    if bad_slides:
        print(f"\n  PER-SLIDE BREAKDOWN:")
        for s in bad_slides:
            sn = s["slide"]
            status = "REJECT" if not s["ok"] else "WARN"
            print(f"    slide {sn:>2} [{status}]")
            for issue in s.get("issues", []):
                print(f"      - {issue}")
            for warn in s.get("warnings", []):
                print(f"      ~ {warn}")

    if not result["reasons"] and not result.get("warnings"):
        print(f"\n  No issues found — deck is clean.")

    print()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pptx", help="Path to a .pptx file or directory of .pptx files")
    ap.add_argument("--json", action="store_true", help="Output JSON instead of human-readable text")
    ap.add_argument("--output", "-o", help="Write JSON output to this file")
    args = ap.parse_args()

    path = os.path.expanduser(args.pptx)
    if not os.path.exists(path):
        print(f"Error: {path} not found", file=sys.stderr)
        sys.exit(1)

    if os.path.isdir(path):
        from pathlib import Path
        pptx_files = sorted(str(p) for p in Path(path).rglob("*.pptx"))
        if not pptx_files:
            print(f"No .pptx files found in {path}", file=sys.stderr)
            sys.exit(1)
        results = []
        for i, f in enumerate(pptx_files, 1):
            print(f"[{i}/{len(pptx_files)}] {os.path.basename(f)}...", file=sys.stderr)
            results.append(evaluate(f))
            if not args.json:
                print_result(results[-1])

        n_reject = sum(1 for r in results if r["verdict"] == "reject")
        print(f"\nSUMMARY: {n_reject}/{len(results)} decks rejected "
              f"({n_reject/len(results)*100:.1f}%)", file=sys.stderr)

        if args.json or args.output:
            out = json.dumps(results, indent=2, default=str)
            if args.output:
                with open(args.output, "w") as f:
                    f.write(out)
                print(f"Written to {args.output}", file=sys.stderr)
            else:
                print(out)
    else:
        result = evaluate(path)
        if args.json:
            out = json.dumps(result, indent=2, default=str)
            if args.output:
                with open(args.output, "w") as f:
                    f.write(out)
                print(f"Written to {args.output}", file=sys.stderr)
            else:
                print(out)
        else:
            print_result(result)
            if args.output:
                with open(args.output, "w") as f:
                    json.dump(result, f, indent=2, default=str)


if __name__ == "__main__":
    main()
