"""Side-by-side comparison of router designs on the same rows, folds and threshold (1/3).

  A  fused       question encoder + file-statistics branch in one network (shipped)
  Q  q_only      question encoder only ("[pdf] question"): the text score alone
  C  text_feats  file statistics written as words in front of the question, no file branch

Scores are out-of-fold (GroupKFold 5 by file group, the same split train_fused.py makes).

    python compare_arch.py --data data/combined_v7/dataset_nosheet.jsonl --oof DIR_OR_FILE [...] --out results.json
"""

from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from pathlib import Path

import numpy as np
from sklearn.metrics import average_precision_score

import train_fused as T

THR = 1 / 3


def jl(p: Path) -> list:
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def metrics(y: np.ndarray, p: np.ndarray) -> dict:
    s = p > THR
    tp, fn, fp, tn = int((s & y).sum()), int((~s & y).sum()), int((s & ~y).sum()), int((~s & ~y).sum())
    d = math.sqrt((tp + fp) * (tp + fn) * (tn + fp) * (tn + fn))
    out = {"n": len(y), "need_code": int(y.sum()), "tp": tp, "fn": fn, "fp": fp, "tn": tn,
           "accuracy": (tp + tn) / len(y), "recall": tp / (tp + fn) if tp + fn else None,
           "specificity": tn / (tn + fp) if tn + fp else None, "precision": tp / (tp + fp) if tp + fp else None,
           "mcc": (tp * tn - fp * fn) / d if d else None}
    out["f1"] = 2 * tp / (2 * tp + fp + fn) if tp else 0.0
    out["pr_auc"] = float(average_precision_score(y, p)) if 0 < y.sum() < len(y) else None
    return out


def length_band(r: dict) -> str:
    n = float(r.get("f_slides_total") or 0) or float(r.get("f_pdf_pages_max") or 0)
    if not n:
        return "no pages (Word, text, image)"
    return "1 page" if n <= 1 else "2-9" if n < 10 else "10" if n == 10 else "11-60" if n <= 60 else "61-300" if n <= 300 else "300+"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--oof", type=Path, nargs="+", required=True, help="oof_predictions.jsonl files or folders (p_<variant> columns)")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()

    rows = [r for r in jl(a.data) if r.get("route") in ("direct", "sandbox") and r.get("category") not in (None, "new")]
    src = T.sources()
    for r in rows:
        r["source"] = src.get(r["id"], "unknown")
    idx = {r["id"]: i for i, r in enumerate(rows)}
    y = np.array([r["route"] == "sandbox" for r in rows])
    groups = np.array([r["group"] for r in rows], dtype=object)

    P, PARA = {}, {}
    for o in a.oof:   # a job folder holds one run: its name (e.g. q_only_last2) names the variant
        f = o / "oof_predictions.jsonl" if o.is_dir() else o
        rs = jl(f)
        cols = [k for k in rs[0] if k.startswith("p_")]
        name = (lambda k: o.name.replace("_all12", "")) if o.is_dir() and len(cols) == 1 else (lambda k: k[2:])
        for r in rs:
            for k in cols:
                if r["id"] in idx:
                    P.setdefault(name(k), np.full(len(rows), np.nan))[idx[r["id"]]] = r[k]
        for pf in f.parent.glob("paraphrase_predictions*.jsonl"):
            v = o.name.replace("_all12", "") if o.is_dir() and len(cols) == 1 else (pf.stem.replace("paraphrase_predictions", "").lstrip("_") or "fused")
            PARA[v] = [x for x in jl(pf) if x["id"] in idx]
    for k in list(P):
        if np.isnan(P[k]).any():
            print(f"{k}: {int(np.isnan(P[k]).sum())} rows without a score, dropped")
            del P[k]
    print("scores:", {k: int((~np.isnan(v)).sum()) for k, v in P.items()}, "| rewordings:", {k: len(v) for k, v in PARA.items()})

    order = [f"{d}{t}" for d in ("fused", "q_only", "text_feats") for t in ("", "_last4", "_last2")]
    names = [k for k in order if k in P] + [k for k in P if k not in order]
    res = {"threshold": THR, "n": len(rows), "variants": names, "all": {}, "by_set": defaultdict(dict),
           "by_length": defaultdict(dict), "rewording_flip_rate": {}}
    for k in names:
        res["all"][k] = metrics(y, P[k])
        for s in sorted({r["source"] for r in rows}):
            sel = np.array([r["source"] == s for r in rows])
            res["by_set"][s][k] = metrics(y[sel], P[k][sel])
        for b in ("1 page", "2-9", "10", "11-60", "61-300", "300+", "no pages (Word, text, image)"):
            sel = np.array([length_band(r) == b for r in rows])
            if sel.any():
                res["by_length"][b][k] = metrics(y[sel], P[k][sel])
        if k in PARA and PARA[k]:
            po = np.array([x["p_original"] for x in PARA[k]]) > THR
            pr = np.array([x["p_rewording"] for x in PARA[k]]) > THR
            res["rewording_flip_rate"][k] = {"n": len(po), "flip_rate": float(np.mean(po != pr))}
    if "fused" in P:   # McNemar against the shipped design: questions right with one and wrong with the other
        from scipy.stats import binomtest
        ra = (P["fused"] > THR) == y
        res["vs_fused"] = {}
        for k in names:
            if k != "fused":
                rb = (P[k] > THR) == y
                b_, c_ = int((rb & ~ra).sum()), int((ra & ~rb).sum())
                res["vs_fused"][k] = {"right_only_this": b_, "right_only_fused": c_,
                                      "mcnemar_p": float(binomtest(b_, b_ + c_).pvalue) if b_ + c_ else 1.0}
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(res, indent=1), encoding="utf-8")

    pct = lambda v: "   –  " if v is None else f"{100 * v:5.1f}%"  # noqa: E731
    print(f"\nALL {len(rows)} questions, threshold 1/3")
    print(f"{'':16}" + "".join(f"{k:>15}" for k in names))
    for m, f in (("accuracy", pct), ("recall", pct), ("specificity", pct), ("precision", pct), ("mcc", lambda v: f"{v:6.3f}"),
                 ("pr_auc", lambda v: f"{v:6.3f}"), ("fn", str), ("fp", str)):
        print(f"{m:16}" + "".join(f"{f(res['all'][k][m]):>15}" for k in names))
    print(f"{'reworded flips':16}" + "".join(f"{pct(res['rewording_flip_rate'].get(k, {}).get('flip_rate')):>15}" for k in names))
    print("\nRECALL (code questions caught) by file length")
    for b, d in res["by_length"].items():
        print(f"{b:16}" + "".join(f"{pct(d[k]['recall']):>15}" for k in names) + f"   (n={d[names[0]]['n']}, need code {d[names[0]]['need_code']})")
    print("\nBY SET: recall / specificity")
    for s, d in res["by_set"].items():
        print(f"{s[:16]:16}" + "".join(f"{pct(d[k]['recall']).strip():>7}/{pct(d[k]['specificity']).strip():<7}" for k in names)
              + f"   (n={d[names[0]]['n']}, need code {d[names[0]]['need_code']})")
    print(f"\n-> {a.out}")


if __name__ == "__main__":
    main()
