"""Does reading only 8 sampled pages of a PDF change the route?

For every scored question (6,390, plus the 240 held-out ScopeTest questions) whose PDF has more than 8 pages,
the file statistics are computed twice:
  sampled = doc_features as used today (8 evenly spaced pages, characters = 75th-percentile page x pages)
  full    = every page read (exact share of pages with images / text, exact total characters)
and the design-C model scores the question with each. Reports how much the statistics move and how many
routes change (threshold 1/3), and whether each change moves toward or away from the label.

Note: the model was trained on these 6,390 questions with sampled statistics, so for them the "toward / away"
counts are in-sample; ScopeTest is the held-out check.

    .venv/bin/python scripts/sampling_check.py   -> models/combined_v7_C/sampling_check/{summary.json,per_question.jsonl}
"""

import json
import statistics as st
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROUTER = Path(__file__).resolve().parents[1]
DOC_QNA = ROUTER.parent
sys.path.insert(0, str(ROUTER))
sys.path.insert(0, str(DOC_QNA))
import doc_features as DF  # noqa: E402

OUT = ROUTER / "models/combined_v7_C/sampling_check"
jl = lambda p: [json.loads(l) for l in Path(p).read_text().splitlines() if l.strip()]  # noqa: E731
_orig = DF._sample_indices


def both(path: str):
    DF._sample_indices = _orig
    s = DF.features_from_path(path)
    DF._sample_indices = lambda n, k=None: list(range(n))
    f = DF.features_from_path(path)
    DF._sample_indices = _orig
    if f.get("text_chars_sampled"):
        f["est_text_chars"] = int(sum(f["text_chars_sampled"]))   # exact total, not an estimate
    for d in (s, f):                                              # keep the dicts small
        for k in ("text_chars_sampled", "images_sampled", "sampled_pages"):
            d.pop(k, None)
    return path, s, f


def main():
    from predict_fused import FusedRouter
    scored = {r["id"] for r in jl(ROUTER / "models/combined_v7_C/oof_predictions.jsonl")}
    rows = [dict(r, split="train") for r in jl(ROUTER / "data/combined_v7/dataset_nosheet.jsonl") if r["id"] in scored]
    rows += [dict(r, split="scopetest") for r in jl(ROUTER / "data/combined_v7/dataset_scopetest.jsonl")]
    long_rows = [r for r in rows if (r.get("f_pdf_pages_max") or 0) > 8 and r.get("paths")]
    paths = sorted({p for r in long_rows for p in r["paths"]})
    print(f"{len(long_rows)} questions on PDFs over 8 pages ({sum(r['split'] == 'scopetest' for r in long_rows)} ScopeTest), "
          f"{len(paths)} files", flush=True)
    F = {}
    with ProcessPoolExecutor(8) as ex:
        for i, (p, s, f) in enumerate(ex.map(both, paths, chunksize=4), 1):
            F[p] = (s, f)
            if i % 200 == 0:
                print(f"  read {i}/{len(paths)} files", flush=True)
    r_ = FusedRouter(ROUTER / "models/combined_v7_C/router")
    th = r_.threshold
    per = []
    for r in long_rows:
        fs = [F[p][0] for p in r["paths"]]
        ff = [F[p][1] for p in r["paths"]]
        ps, pf = r_.p_sandbox(r["question"], fs), r_.p_sandbox(r["question"], ff)
        y = r["route"] == "sandbox"
        per.append({"id": r["id"], "split": r["split"], "route": r["route"], "pages": r.get("f_pdf_pages_max"),
                    "p_sampled": round(ps, 4), "p_full": round(pf, 4), "changed": (ps > th) != (pf > th),
                    "right_sampled": (ps > th) == y, "right_full": (pf > th) == y,
                    "img_sampled": fs[0].get("image_page_ratio"), "img_full": ff[0].get("image_page_ratio"),
                    "text_sampled": fs[0].get("text_layer_ratio"), "text_full": ff[0].get("text_layer_ratio"),
                    "chars_sampled": fs[0].get("est_text_chars"), "chars_full": ff[0].get("est_text_chars")})

    def stats_move(xs):
        img = [abs((x["img_full"] or 0) - (x["img_sampled"] or 0)) for x in xs]
        txt = [abs((x["text_full"] or 0) - (x["text_sampled"] or 0)) for x in xs]
        ch = [(x["chars_sampled"] or 0) / x["chars_full"] for x in xs if x["chars_full"]]
        return {"image_share_off_by_25_points_or_more": sum(v >= 0.25 for v in img), "image_share_median_gap": round(st.median(img), 3),
                "text_share_off_by_25_points_or_more": sum(v >= 0.25 for v in txt),
                "chars_sampled_over_full_median": round(st.median(ch), 2) if ch else None,
                "chars_overestimated_2x_or_more": sum(v >= 2 for v in ch), "chars_underestimated_2x_or_more": sum(v <= 0.5 for v in ch)}

    files = {}
    for r, x in zip(long_rows, per):
        files.setdefault(r["paths"][0], x)
    summary = {"threshold": th, "files_over_8_pages": len(paths), "statistics_move_per_file": stats_move(list(files.values()))}
    for split in ("train", "scopetest"):
        xs = [x for x in per if x["split"] == split]
        if not xs:
            continue
        summary[split] = {"questions": len(xs), "routes_changed": sum(x["changed"] for x in xs),
                          "changed_wrong_to_right": sum(x["changed"] and x["right_full"] for x in xs),
                          "changed_right_to_wrong": sum(x["changed"] and x["right_sampled"] for x in xs),
                          "right_with_sampled": sum(x["right_sampled"] for x in xs), "right_with_full": sum(x["right_full"] for x in xs),
                          "by_pages": {}}
        for lo, hi in ((9, 30), (31, 100), (101, 300), (301, 10 ** 6)):
            b = [x for x in xs if lo <= (x["pages"] or 0) <= hi]
            if b:
                summary[split]["by_pages"][f"{lo}-{hi if hi < 10 ** 6 else 'more'}"] = {"questions": len(b), "routes_changed": sum(x["changed"] for x in b)}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "per_question.jsonl").write_text("".join(json.dumps(x) + "\n" for x in per))
    (OUT / "summary.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
