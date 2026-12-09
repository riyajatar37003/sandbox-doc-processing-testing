#!/usr/bin/env python3
"""Compare per-defect-class prevalence between two folders of decks, using the
rule gate. For each defect CLASS, computes the fraction of decks in each folder
that have >=1 slide exhibiting it, joined on TOPIC (the filename minus the
__otto_evalN suffix) so it's a fair same-topic 109-vs-109 comparison.

Produces a grouped bar chart (old_skill vs two_turn) + prints the table.

    python compare_defects.py
"""
from __future__ import annotations
import sys, os, json, glob, re
from collections import defaultdict

import deck_eval.gate.slide_gate as G

# eval-JSON dirs for the two skills being compared, set via --old / --new.
# e.g. --old datasets/classifier_v1/old_skill_eval --new datasets/classifier_strong/eval/clean

# map a gate reason string -> a short defect-class label
def classify(reason: str) -> str:
    r = reason.lower()
    if "overflows its box" in r:            return "text_overflow"
    if "extends past the slide edge" in r:  return "element_off_slide"
    if "overlap" in r or "collide" in r:    return "overlap"
    if "jammed against the slide edge" in r: return "margin_jammed"
    if "wcag" in r or "contrast" in r:      return "low_contrast"
    if "over-crowded" in r:                 return "over_crowded"
    if "no legend" in r:                    return "chart_no_legend"
    if "identical colours" in r or "same colour" in r: return "chart_same_colors"
    if "bar overlaps category label" in r:  return "label_bar_overlap"
    if "table cell" in r:                   return "table_cell_overflow"
    if "same color" in r or "varying colors" in r: return "chart_same_color_cats (warn)"
    if "different fonts" in r:              return "many_fonts (warn)"
    if "one data point" in r:               return "chart_single_point (warn)"
    return "other"

def topic(fname: str) -> str:
    return re.sub(r"__otto_eval\d*\.json$", "", os.path.basename(fname))

def folder_defects(eval_dir: str) -> dict:
    """topic -> set(defect classes present in that deck)."""
    out = {}
    for jp in glob.glob(os.path.join(eval_dir, "*.json")):
        det = (json.load(open(jp)).get("structural") or {}).get("details") or {}
        g = G.gate_from_details(det)
        classes = set()
        for reason in g["reasons"] + g.get("warnings", []):
            classes.add(classify(reason))
        out[topic(jp)] = classes
    return out

def main():
    import argparse
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--old", required=True, help="eval-JSON dir for the baseline skill")
    ap.add_argument("--new", required=True, help="eval-JSON dir for the new skill")
    args = ap.parse_args()
    old = folder_defects(args.old)
    new = folder_defects(args.new)
    shared = sorted(set(old) & set(new))
    print(f"old_skill decks: {len(old)} | two_turn decks: {len(new)} | shared topics: {len(shared)}")
    if not shared:
        print("no shared topics -- check folders"); return

    # all defect classes seen across the shared set
    classes = set()
    for t in shared:
        classes |= old[t] | new[t]
    classes.discard("other")
    classes = sorted(classes)

    n = len(shared)
    frac_old = {c: sum(c in old[t] for t in shared) / n for c in classes}
    frac_new = {c: sum(c in new[t] for t in shared) / n for c in classes}

    # order by old_skill prevalence desc
    classes.sort(key=lambda c: frac_old[c], reverse=True)

    print(f"\nFraction of decks with each defect class (over {n} shared topics):")
    print(f"{'defect class':24} {'old_skill':>10} {'two_turn':>10}")
    for c in classes:
        print(f"{c:24} {frac_old[c]*100:9.1f}% {frac_new[c]*100:9.1f}%")

    # deck-level reject rate (any HARD defect)
    HARD = {c for c in classes if "warn" not in c}
    rej_old = sum(1 for t in shared if old[t] & HARD) / n
    rej_new = sum(1 for t in shared if new[t] & HARD) / n
    print(f"\noverall REJECT rate (>=1 hard defect): old_skill {rej_old*100:.1f}%  two_turn {rej_new*100:.1f}%")

    # ---- chart ----
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    x = np.arange(len(classes)); w = 0.38
    fig, ax = plt.subplots(figsize=(max(9, 1.1*len(classes)), 5.5))
    ax.bar(x - w/2, [frac_old[c]*100 for c in classes], w, label="old_skill", color="#d62728")
    ax.bar(x + w/2, [frac_new[c]*100 for c in classes], w, label="new_skill", color="#1f77b4")
    ax.set_ylabel("% of decks with this defect")
    ax.set_title(f"Defect prevalence by class — old_skill vs new_skill ({n} matched topics)")
    ax.set_xticks(x); ax.set_xticklabels(classes, rotation=35, ha="right")
    ax.legend(); ax.grid(axis="y", alpha=0.3)
    for i, c in enumerate(classes):
        ax.text(i - w/2, frac_old[c]*100 + 1, f"{frac_old[c]*100:.0f}", ha="center", fontsize=7)
        ax.text(i + w/2, frac_new[c]*100 + 1, f"{frac_new[c]*100:.0f}", ha="center", fontsize=7)
    plt.tight_layout()
    outpng = os.path.join(HERE, "defect_comparison.png")
    plt.savefig(outpng, dpi=130)
    print(f"\nchart saved -> {outpng}")

if __name__ == "__main__":
    main()
