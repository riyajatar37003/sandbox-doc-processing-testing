"""Leave one set out for the non-neural routers, exactly as train_fused.py --loso-only does for design C:
each Internal / benchmark set with 50+ questions is held out in turn (its files removed from training too), the model is
trained on every other row (+ the training rewordings of the kept rows) and scored on the held-out set at threshold 1/3.
Each model uses the setting it picked by inner CV in classic_holdout.py (fixed, like design C's fixed settings).

    python scripts/classic_loso.py --data data/combined_v7/dataset_nosheet.jsonl --settings models/holdout997/classic_base/classic_metrics.json --out models/holdout997/classic_loso_base
    python scripts/classic_loso.py --data data/newstyle_r2/dataset_plus_new.jsonl --settings models/holdout997/classic_new2/classic_metrics.json --out models/holdout997/classic_loso_new2
"""

import argparse
import ast
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

ROUTER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROUTER))
sys.path.insert(0, str(ROUTER / "scripts"))
from classic_holdout import Model  # noqa: E402
from tfidf_lr_holdout import expand, sources  # noqa: E402
from train_fused import GENERATED, metrics  # noqa: E402

T = 1 / 3
jl = lambda p: [json.loads(l) for l in Path(p).read_text(encoding="utf-8").splitlines() if l.strip()]  # noqa: E731


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--settings", type=Path, required=True)
    ap.add_argument("--paraphrases", type=Path, default=ROUTER / "data/paraphrases_v6o")
    ap.add_argument("--models", default="lr,svm,nb,gbt,rf")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    settings = {k: v["setting"] for k, v in json.loads(a.settings.read_text()).items()}
    rows = [r for r in jl(a.data) if r.get("route") in ("direct", "sandbox") and r.get("category") not in (None, "new")]
    src = sources()
    for r in rows:
        r["source"] = src.get(r["id"], r.get("source") or "unknown")
        r["real"] = r["source"] not in GENERATED
    by_id = {r["id"]: i for i, r in enumerate(rows)}
    para_tr = defaultdict(list)
    for p in jl(a.paraphrases / "train.jsonl"):
        if p["id"] in by_id:
            para_tr[by_id[p["id"]]].append(p["question"])
    groups = np.array([r["group"] for r in rows], dtype=object)
    y = np.array([r["route"] == "sandbox" for r in rows])
    real_src = [s for s, n in Counter(r["source"] for r in rows if r["real"]).most_common() if n >= 50]
    print(f"{len(rows)} rows; sets held out in turn: {real_src}", flush=True)
    a.out.mkdir(parents=True, exist_ok=True)
    out = {}
    for kind in a.models.split(","):
        h = settings[kind]
        h = ast.literal_eval(h) if kind == "gbt" else float(h) if kind != "rf" else int(h)
        res, t0 = {}, time.time()
        for s in real_src:
            te = np.array([i for i, r in enumerate(rows) if r["source"] == s])
            held = set(groups[te])
            tr = np.array([i for i in range(len(rows)) if rows[i]["source"] != s and groups[i] not in held])
            m = Model(kind, h).fit(*expand(tr, rows, para_tr))
            p = m.predict([rows[i]["text_input"] for i in te], [rows[i] for i in te])
            res[f"{s} (train {len(tr)})"] = metrics(y[te], p, T)
        out[kind] = {"setting": str(h), "loso": res}
        (a.out / "classic_loso_metrics.json").write_text(json.dumps(out, indent=1))
        tot = lambda key: [sum(int(v[key].split("/")[j]) for v in res.values()) for j in (0, 1)]  # noqa: E731
        c, d = tot("sandbox_caught"), tot("direct_kept")
        print(f"{kind}: code {c[0]}/{c[1]}, reading kept {d[0]}/{d[1]} | " +
              ", ".join(f"{k.split(' (')[0]} {v['sandbox_caught']} {v['direct_kept']}" for k, v in res.items()) +
              f" ({time.time() - t0:.0f}s)", flush=True)


if __name__ == "__main__":
    main()
