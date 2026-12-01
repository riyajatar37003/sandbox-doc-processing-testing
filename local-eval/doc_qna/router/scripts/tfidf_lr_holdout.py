"""TF-IDF + logistic regression router, on the same held-out split as train_fused.py --holdout-ids.

Input per question: TF-IDF of the question (word 1-2 grams + character 2-5 grams, file type tag "[pdf]" included)
plus the 24 file statistics (log-scaled, standardised, a missing flag per statistic). One logistic regression.
Training rows: everything except the held-out ids and every row on their files (+ the training rewordings of the
rows kept, as for design C). The regularisation strength C is picked by 5-fold GroupKFold (by file) inside the
training rows only, by MCC at the 1/3 threshold; the held-out rows are never used for any choice.
Scores: the held-out rows, their held-out rewordings, and ScopeTest, all at threshold 1/3.

    python scripts/tfidf_lr_holdout.py --data data/combined_v7/dataset_nosheet.jsonl --out models/holdout997/tfidf_base
    python scripts/tfidf_lr_holdout.py --data data/newstyle/dataset_plus_new.jsonl  --out models/holdout997/tfidf_new
"""

import argparse
import json
import math
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
from scipy.sparse import csr_matrix, hstack
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import matthews_corrcoef
from sklearn.model_selection import GroupKFold
from sklearn.preprocessing import StandardScaler

ROUTER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROUTER))
from featurize import columns  # noqa: E402
from train_fused import CASE_FILES, DOC_QNA, metrics  # noqa: E402

T = 1 / 3
GRID = (0.25, 0.5, 1, 2, 4, 8, 16)
jl = lambda p: [json.loads(l) for l in Path(p).read_text(encoding="utf-8").splitlines() if l.strip()]  # noqa: E731
COLS = columns(2)


def sources() -> dict:
    out = {}
    for f, name in CASE_FILES.items():
        p = DOC_QNA / f
        if p.exists():
            for c in json.loads(p.read_text(encoding="utf-8")):
                out[c["id"]] = name or (c.get("source") or {}).get("dataset") or "pdfbench"
    return out


def num(rows):
    X = np.zeros((len(rows), 2 * len(COLS)))
    for i, r in enumerate(rows):
        for j, k in enumerate(COLS):
            v = r.get(f"f_{k}")
            if isinstance(v, (int, float)) and not (isinstance(v, float) and math.isnan(v)):
                X[i, j] = math.copysign(math.log1p(abs(v)), v)
            else:
                X[i, len(COLS) + j] = 1.0
    return X


class Model:
    def __init__(self, C):
        self.C = C

    def fit(self, texts, rows, y):
        self.w = TfidfVectorizer(ngram_range=(1, 2), min_df=2, sublinear_tf=True, lowercase=True)
        self.c = TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 5), min_df=3, sublinear_tf=True, max_features=200_000)
        self.s = StandardScaler()
        X = hstack([self.w.fit_transform(texts), self.c.fit_transform(texts), csr_matrix(self.s.fit_transform(num(rows)))]).tocsr()
        self.lr = LogisticRegression(C=self.C, max_iter=4000, solver="liblinear").fit(X, y)
        return self

    def predict(self, texts, rows):
        X = hstack([self.w.transform(texts), self.c.transform(texts), csr_matrix(self.s.transform(num(rows)))]).tocsr()
        return self.lr.predict_proba(X)[:, 1]


def expand(idx, rows, para_tr):
    """training texts/rows/labels for row indices idx, with their training rewordings"""
    T_, R_, Y_ = [], [], []
    for i in idx:
        r = rows[i]
        pre = r["text_input"].split("] ", 1)[0] + "] " if r["text_input"].startswith("[") else ""
        for t in [r["text_input"]] + [pre + q for q in para_tr.get(i, [])]:
            T_.append(t)
            R_.append(r)
            Y_.append(r["route"] == "sandbox")
    return T_, R_, np.array(Y_)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--holdout-ids", type=Path, default=ROUTER / "data/combined_v7/holdout_997_ids.txt")
    ap.add_argument("--paraphrases", type=Path, default=ROUTER / "data/paraphrases_v6o")
    ap.add_argument("--extra-eval", type=Path, default=ROUTER / "data/combined_v7/dataset_scopetest.jsonl")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    t0 = time.time()
    rows = [r for r in jl(a.data) if r.get("route") in ("direct", "sandbox") and r.get("category") not in (None, "new")]
    src = sources()
    for r in rows:
        r["source"] = src.get(r["id"], r.get("source") or "unknown")
    by_id = {r["id"]: i for i, r in enumerate(rows)}
    para_tr, para_te = defaultdict(list), defaultdict(list)
    for p in jl(a.paraphrases / "train.jsonl"):
        if p["id"] in by_id:
            para_tr[by_id[p["id"]]].append(p["question"])
    for p in jl(a.paraphrases / "test.jsonl"):
        if p["id"] in by_id:
            para_te[by_id[p["id"]]].append(p["question"])
    keep = {l.strip() for l in a.holdout_ids.read_text().splitlines() if l.strip()}
    groups = np.array([r["group"] for r in rows], dtype=object)
    y = np.array([r["route"] == "sandbox" for r in rows])
    te = np.array([i for i, r in enumerate(rows) if r["id"] in keep])
    held = set(groups[te])
    tr = np.array([i for i in range(len(rows)) if rows[i]["id"] not in keep and groups[i] not in held])
    print(f"held out {len(te)}; training on {len(tr)} rows", flush=True)

    # pick C inside the training rows only
    cv = {}
    for C in GRID:
        oof = np.zeros(len(tr))
        for a_, b_ in GroupKFold(5).split(tr, groups=groups[tr]):
            m = Model(C).fit(*expand(tr[a_], rows, para_tr))
            oof[b_] = m.predict([rows[i]["text_input"] for i in tr[b_]], [rows[i] for i in tr[b_]])
        cv[C] = round(float(matthews_corrcoef(y[tr], oof > T)), 4)
        print(f"  C={C}: inner-CV MCC {cv[C]}", flush=True)
    best = max(cv, key=cv.get)
    m = Model(best).fit(*expand(tr, rows, para_tr))
    p = m.predict([rows[i]["text_input"] for i in te], [rows[i] for i in te])
    rep = {"model": "tfidf_logreg", "data": str(a.data), "n_train": int(len(tr)), "n_holdout": int(len(te)), "threshold": T,
           "C": best, "inner_cv_mcc": cv, "holdout": metrics(y[te], p, T),
           "holdout_mcc": round(float(matthews_corrcoef(y[te], p > T)), 4),
           "by_source": {s: metrics(y[te][ix], p[ix], T) for s in sorted({rows[i]["source"] for i in te})
                         for ix in [np.array([rows[i]["source"] == s for i in te])]}}
    pairs = [(i, q) for i in te for q in para_te.get(i, [])]
    if pairs:
        pre = lambda i: rows[i]["text_input"].split("] ", 1)[0] + "] "  # noqa: E731
        pr = m.predict([pre(i) + q for i, q in pairs], [rows[i] for i, _ in pairs])
        po = dict(zip(te.tolist(), p))
        rep["rewording_flips"] = f"{int(sum((x > T) != (po[i] > T) for (i, _), x in zip(pairs, pr)))}/{len(pairs)}"
    ex = [r for r in jl(a.extra_eval) if r.get("route") in ("direct", "sandbox")]
    pe = m.predict([r["text_input"] for r in ex], ex)
    rep["extra_eval"] = metrics(np.array([r["route"] == "sandbox" for r in ex]), pe, T)
    rep["seconds"] = round(time.time() - t0)
    a.out.mkdir(parents=True, exist_ok=True)
    with (a.out / "holdout_predictions.jsonl").open("w", encoding="utf-8") as fh:
        for i, x in zip(te, p):
            fh.write(json.dumps({"id": rows[i]["id"], "route": rows[i]["route"], "source": rows[i]["source"],
                                 "p_sandbox": round(float(x), 4)}) + "\n")
    (a.out / "holdout_metrics.json").write_text(json.dumps(rep, indent=1))
    print(json.dumps({k: rep[k] for k in ("C", "holdout", "holdout_mcc", "rewording_flips", "extra_eval")}, indent=1))


if __name__ == "__main__":
    main()
