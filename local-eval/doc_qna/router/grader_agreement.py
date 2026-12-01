"""Agreement between Fable's final labels, the independent route graders and the model.

Three graders, each with one look at the same inputs and rule: claude (Fable's pass-1
route), gpt54 and gemini_flash (grade_routes.py, route only). Also: fable_final (Fable's label after taxonomy and
re-check), final (the training label: majority of the three graders) and the model (out-of-fold p_sandbox on training rows; the
final model on ScopeTest, which it never saw). For each pair: n, percent agreement, Cohen's kappa and MCC (phi,
the correlation of two binary labels). Fleiss' kappa over the three LLM raters. Grouped by real vs generated,
by question set and by file type. "all" excludes spreadsheet turns (a rule routes them); they have their own group.

    python grader_agreement.py --work data/combined_v6o --model models/combined_v6o   # -> <model>/grader_agreement.json
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROUTER = Path(__file__).resolve().parent
sys.path.insert(0, str(ROUTER))
sys.path.insert(0, str(ROUTER.parent))
import train_fused as T  # noqa: E402

GRADERS = ("gpt54", "gemini_flash")


def pair_stats(a: list, b: list) -> dict:
    n = len(a)
    if not n:
        return {"n": 0}
    tp = sum(x == "sandbox" and y == "sandbox" for x, y in zip(a, b))
    tn = sum(x == "direct" and y == "direct" for x, y in zip(a, b))
    fp = sum(x == "direct" and y == "sandbox" for x, y in zip(a, b))
    fn = sum(x == "sandbox" and y == "direct" for x, y in zip(a, b))
    po = (tp + tn) / n
    pa, pb = (tp + fn) / n, (tp + fp) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    kappa = (po - pe) / (1 - pe) if pe < 1 else 1.0
    den = math.sqrt((tp + fp) * (tp + fn) * (tn + fp) * (tn + fn))
    mcc = (tp * tn - fp * fn) / den if den else 0.0
    return {"n": n, "agreement": round(po, 4), "cohen_kappa": round(kappa, 4), "mcc": round(mcc, 4),
            "both_sandbox": tp, "both_direct": tn, "first_sandbox_second_direct": fn, "first_direct_second_sandbox": fp,
            "sandbox_share_first": round(pa, 4), "sandbox_share_second": round(pb, 4)}


def fleiss(rows: list) -> float:
    """rows: list of label lists (same raters per row)."""
    if not rows:
        return float("nan")
    m = len(rows[0])
    p_s = sum(r.count("sandbox") for r in rows) / (len(rows) * m)
    pj = [p_s, 1 - p_s]
    pi = [(r.count("sandbox") ** 2 + r.count("direct") ** 2 - m) / (m * (m - 1)) for r in rows]
    pbar, pe = sum(pi) / len(pi), sum(x * x for x in pj)
    return round((pbar - pe) / (1 - pe), 4) if pe < 1 else 1.0


def family(r: dict) -> str:
    fams = [f for f in ("pdf", "doc", "slides", "image", "text", "other") if r.get(f"f_has_{f}")]
    return "+".join(fams) or "none"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, default=ROUTER / "data/combined_v6o")
    ap.add_argument("--model", type=Path, default=ROUTER / "models/combined_v6o")
    ap.add_argument("--graders-dir", type=Path, default=ROUTER / "data/graders")
    a = ap.parse_args()
    data = a.work / "dataset_final.jsonl"
    rows = [r for r in T.jl(data if data.exists() else a.work / "dataset_consistent.jsonl")
            if r.get("route") in ("direct", "sandbox") and r.get("category") not in (None, "new")]
    src = T.sources()
    grades = {g: {r["id"]: r["route"] for r in T.jl(a.graders_dir / f"{g}.jsonl") if r.get("route")} for g in GRADERS}
    oof = {r["id"]: r["p_fused"] for r in T.jl(a.model / "oof_predictions.jsonl")}
    thr = json.loads((a.model / "router" / "router.json").read_text())["threshold"]
    model = {k: ("sandbox" if p > thr else "direct") for k, p in oof.items()}
    test = [r for r in rows if src.get(r["id"]) == "ScopeTest"]
    if test and (a.model / "router" / "heads.pt").exists():  # the final model never saw ScopeTest (no saved model: skipped)
        sys.path.insert(0, str(ROUTER))
        from doc_features import features_from_path
        from predict_fused import FusedRouter
        fr = FusedRouter(a.model / "router")
        feats = {}
        for r in test:
            key = tuple(r["paths"])
            if key not in feats:
                feats[key] = [features_from_path(p) for p in r["paths"]]
            model[r["id"]] = "sandbox" if fr.p_sandbox(r["question"], feats[key]) > fr.threshold else "direct"

    def group_of(r):
        s = src.get(r["id"], "unknown")
        return s, ("generated" if s in T.GENERATED else "real"), family(r)

    cl = a.graders_dir / "claude.jsonl"   # rule v2: Claude votes route-only like the other two; else its pass-1 route
    p1 = {r["id"]: r["route"] for r in (T.jl(cl) if cl.exists() else T.jl(a.work / "pass1.jsonl")) if r.get("route") in ("direct", "sandbox")}
    H1, H2 = "human_grader_1", "human_grader_2"
    raters = {"claude": p1, H1: grades["gpt54"], H2: grades["gemini_flash"], "final": {r["id"]: r["route"] for r in rows},
              "fable_final": {r["id"]: r.get("fable_route", r["route"]) for r in rows}, "model": model}
    G3 = ("claude", H1, H2)
    pairs = [("claude", H1), ("claude", H2), (H1, H2), ("fable_final", "claude"), ("fable_final", H1), ("fable_final", H2),
             ("final", "fable_final"), ("model", "final"), ("model", "fable_final"), ("model", "claude"), ("model", H1), ("model", H2)]
    groups = defaultdict(list)
    for r in rows:
        s, kind, fam = group_of(r)
        if r.get("f_has_sheet"):          # routed by rule, not by the model: reported on their own
            for g in ("spreadsheets (rule)", f"set:{s}"):
                groups[g].append(r["id"])
            continue
        for g in ("all", f"kind:{kind}", f"set:{s}", f"file:{fam}"):
            groups[g].append(r["id"])
    out = {"threshold": thr, "n_rows": len(rows), "raters": {k: len(v) for k, v in raters.items()},
           "note": "claude = Fable pass-1 route; human_grader_1 / human_grader_2 = the other two graders, route only, same inputs and rule; "
                   "final = training label; model = out-of-fold prediction (ScopeTest: final model, never trained on it)", "groups": {}}
    for g, ids in sorted(groups.items(), key=lambda x: (x[0] != "all", x[0])):
        res = {"n": len(ids)}
        for x, y in pairs:
            both = [i for i in ids if i in raters[x] and i in raters[y]]
            res[f"{x}~{y}"] = pair_stats([raters[x][i] for i in both], [raters[y][i] for i in both])
        three = [i for i in ids if all(i in raters[k] for k in G3)]
        res["n_all_three_graders"] = len(three)
        res["fleiss_kappa_3_graders"] = fleiss([[raters[k][i] for k in G3] for i in three])
        res["all_three_agree"] = round(sum(len({raters[k][i] for k in G3}) == 1 for i in three) / max(1, len(three)), 4)
        maj = {i: Counter(raters[k][i] for k in G3).most_common(1)[0][0] for i in three}
        res["fable_final~majority3"] = pair_stats([raters["fable_final"][i] for i in three], [maj[i] for i in three])
        mm = [i for i in three if i in model]
        res["model~majority3"] = pair_stats([model[i] for i in mm], [maj[i] for i in mm])
        out["groups"][g] = res
    path = a.model / "grader_agreement.json"
    path.write_text(json.dumps(out, indent=1), encoding="utf-8")
    al = out["groups"]["all"]
    print(f"-> {path}")
    for k in [p for p in al if "~" in p]:
        v = al[k]
        if v.get("n"):
            print(f"  {k:32} n={v['n']:5}  agree {v['agreement']:.3f}  kappa {v['cohen_kappa']:.3f}  mcc {v['mcc']:.3f}")
    print(f"  fleiss kappa (claude, human_grader_1, human_grader_2): {al['fleiss_kappa_3_graders']}; "
          f"all three agree on {al['all_three_agree']:.1%} of {al['n_all_three_graders']}")


if __name__ == "__main__":
    main()
