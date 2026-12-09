#!/usr/bin/env python3
"""
Flatten ppt_eval_metrics JSON files into a single Excel workbook
with three sheets: structural, aesthetics, editability_pei.

Run:
    python3 json_to_excel.py --json-dir /path/to/folder/of/json/files
    python3 json_to_excel.py --json-dir /path/to/folder/of/json/files --out report.xlsx
"""
import argparse
import json
import glob
import os
import openpyxl

STRUCTURAL_FEATURES = [
    "success", "overflow", "overlap", "margin", "word_count",
    "font_consistency", "color_contrast", "editability",
    "text_density", "alignment", "content_crowding",
]


def build_workbook_from_json_dir(json_dir: str, out_path: str) -> int:
    """Flatten every *.json metrics file in json_dir into out_path (.xlsx),
    one sheet each for structural / aesthetics / editability_pei. Returns the
    number of decks (JSON files) written. Raises SystemExit if json_dir has
    no *.json files."""
    DIR = os.path.abspath(json_dir)
    files = sorted(glob.glob(os.path.join(DIR, "*.json")))
    if not files:
        raise SystemExit(f"No *.json files found in {DIR}")

    structural_rows = []
    aesthetics_rows = []
    editability_rows = []

    for fp in files:
        with open(fp) as f:
            d = json.load(f)
        name = os.path.basename(fp)

        s = d.get("structural", {})
        row = {"file": name}
        for feat in STRUCTURAL_FEATURES:
            row[feat] = s.get(feat)
        structural_rows.append(row)

        a = d.get("aesthetics", {})
        aesthetics_rows.append({
            "file": name,
            "harmony": a.get("harmony", {}).get("score"),
            "engagement": a.get("engagement", {}).get("score"),
            "usability": a.get("usability", {}).get("score"),
            "visual_rhythm": a.get("visual_rhythm", {}).get("score"),
            "whitespace": a.get("whitespace", {}).get("score"),
            "total_score": a.get("total_score"),
        })

        e = d.get("editability_pei", {})
        sub = e.get("subcriteria", {})
        editability_rows.append({
            "file": name,
            "level": e.get("level"),
            "level_name": e.get("level_name"),
            "max_attainable_level": e.get("max_attainable_level"),
            "text_object_editability": sub.get("text_object_editability"),
            "object_separability": sub.get("object_separability"),
            "grouping": sub.get("grouping"),
            "native_chart_table_editability": sub.get("native_chart_table_editability"),
            "narrative_structure": sub.get("narrative_structure"),
            "animation_multimedia_support": sub.get("animation_multimedia_support"),
        })

    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    for sheet_name, rows in [
        ("structural", structural_rows),
        ("aesthetics", aesthetics_rows),
        ("editability_pei", editability_rows),
    ]:
        ws = wb.create_sheet(title=sheet_name)
        if not rows:
            continue
        ws.append(list(rows[0].keys()))
        for row in rows:
            ws.append(list(row.values()))

    wb.save(out_path)
    return len(structural_rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json-dir", required=True, help="Directory of per-deck *.json metrics files")
    parser.add_argument("--out", default="ppt_eval_metrics.xlsx",
                         help="Output .xlsx path (relative paths are written inside --json-dir)")
    args = parser.parse_args()

    DIR = os.path.abspath(args.json_dir)
    out_path = os.path.join(DIR, args.out) if not os.path.isabs(args.out) else args.out
    n = build_workbook_from_json_dir(DIR, out_path)
    print(f"Wrote {n} rows to {out_path}")


if __name__ == "__main__":
    main()
