"""Non-neural routers on the same held-out split as train_fused.py --holdout-ids (the 997 Internal + benchmark questions,
their files and rewordings never trained on).

Inputs, the same for every model: the question (word 1-2 grams + character 2-5 grams TF-IDF, file type tag included) and
the 24 file statistics (log-scaled, a missing flag each). Training rewordings of the kept rows are added, as for design C.
    lr      logistic regression (TF-IDF + statistics)
    svm     linear SVM (TF-IDF + statistics), probabilities by sigmoid calibration (3-fold inside the training rows)
    nb      complement naive Bayes (TF-IDF + statistics binned into 8 quantile bins), sigmoid-calibrated
    gbt     gradient-boosted trees (300-dim SVD of the TF-IDF + the raw statistics)
    rf      random forest (same inputs as gbt), 500 trees
One setting per model is picked by 5-fold GroupKFold (by file) inside the training rows, by MCC at threshold 1/3;
the held-out rows are never used for any choice. Scores: the held-out rows, their rewordings, ScopeTest (all at 1/3).

    python scripts/classic_holdout.py --data data/combined_v7/dataset_nosheet.jsonl --out models/holdout997/classic_base
    python scripts/classic_holdout.py --data data/newstyle_r2/dataset_plus_new.jsonl --out models/holdout997/classic_new2
"""

import argparse
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
from scipy.sparse import csr_matrix, hstack
from sklearn.calibration import CalibratedClassifierCV
from sklearn.decomposition import TruncatedSVD
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import matthews_corrcoef
from sklearn.model_selection import GroupKFold
from sklearn.naive_bayes import ComplementNB
from sklearn.preprocessing import KBinsDiscretizer, StandardScaler
from sklearn.svm import LinearSVC

ROUTER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROUTER))
sys.path.insert(0, str(ROUTER / "scripts"))
from tfidf_lr_holdout import expand, num, sources  # noqa: E402
from train_fused import metrics  # noqa: E402

T = 1 / 3
jl = lambda p: [json.loads(l) for l in Path(p).read_text(encoding="utf-8").splitlines() if l.strip()]  # noqa: E731
GRID = {"lr": [1, 4, 16], "svm": [0.05, 0.2, 1.0], "nb": [0.1, 0.3, 1.0],
        "gbt": [(0.05, 400), (0.1, 250)], "rf": [1, 3]}


class Model:
    def __init__(self, kind, h):
        self.kind, self.h = kind, h

    def _text(self, texts, fit):
        if fit:
            self.w = TfidfVectorizer(ngram_range=(1, 2), min_df=2, sublinear_tf=True)
            self.c = TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 5), min_df=3, sublinear_tf=True, max_features=200_000)
            return hstack([self.w.fit_transform(texts), self.c.fit_transform(texts)]).tocsr()
        return hstack([self.w.transform(texts), self.c.transform(texts)]).tocsr()

    def _X(self, texts, rows, fit=False):
        Xt, Xn = self._text(texts, fit), num(rows)
        if self.kind in ("lr", "svm"):
            if fit:
                self.s = StandardScaler().fit(Xn)
            return hstack([Xt, csr_matrix(self.s.transform(Xn))]).tocsr()
        if self.kind == "nb":
            if fit:
                self.k = KBinsDiscretizer(n_bins=8, encode="onehot", strategy="quantile", subsample=None).fit(Xn)
            return hstack([Xt, self.k.transform(Xn)]).tocsr()
        if fit:   # trees: dense SVD of the text + raw statistics
            self.svd = TruncatedSVD(300, random_state=0).fit(Xt)
        return np.hstack([self.svd.transform(Xt), Xn])

    def fit(self, texts, rows, y):
        X = self._X(texts, rows, fit=True)
        k, h = self.kind, self.h
        if k == "lr":
            self.m = LogisticRegression(C=h, max_iter=4000, solver="liblinear")
        elif k == "svm":
            self.m = CalibratedClassifierCV(LinearSVC(C=h, max_iter=20000), method="sigmoid", cv=3)
        elif k == "nb":
            self.m = CalibratedClassifierCV(ComplementNB(alpha=h), method="sigmoid", cv=3)
        elif k == "gbt":
            self.m = HistGradientBoostingClassifier(learning_rate=h[0], max_iter=h[1], max_leaf_nodes=31, l2_regularization=1.0,
                                                    random_state=0)
        else:
            self.m = RandomForestClassifier(n_estimators=500, min_samples_leaf=h, n_jobs=-1, random_state=0)
        self.m.fit(X, y)
        return self

    def predict(self, texts, rows):
        return self.m.predict_proba(self._X(texts, rows))[:, 1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--holdout-ids", type=Path, default=ROUTER / "data/combined_v7/holdout_997_ids.txt")
    ap.add_argument("--paraphrases", type=Path, default=ROUTER / "data/paraphrases_v6o")
    ap.add_argument("--extra-eval", type=Path, default=ROUTER / "data/combined_v7/dataset_scopetest.jsonl")
    ap.add_argument("--models", default="lr,svm,nb,gbt,rf")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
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
    ex = [r for r in jl(a.extra_eval) if r.get("route") in ("direct", "sandbox")]
    y_ex = np.array([r["route"] == "sandbox" for r in ex])
    pre = lambda i: rows[i]["text_input"].split("] ", 1)[0] + "] "  # noqa: E731
    pairs = [(i, q) for i in te for q in para_te.get(i, [])]
    print(f"held out {len(te)}; training on {len(tr)} rows", flush=True)
    a.out.mkdir(parents=True, exist_ok=True)
    summary = {}
    for kind in a.models.split(","):
        t0 = time.time()
        cv = {}
        for h in GRID[kind]:
            oof = np.zeros(len(tr))
            for i_, j_ in GroupKFold(5).split(tr, groups=groups[tr]):
                m = Model(kind, h).fit(*expand(tr[i_], rows, para_tr))
                oof[j_] = m.predict([rows[i]["text_input"] for i in tr[j_]], [rows[i] for i in tr[j_]])
            cv[str(h)] = round(float(matthews_corrcoef(y[tr], oof > T)), 4)
            print(f"  {kind} {h}: inner-CV MCC {cv[str(h)]}", flush=True)
        best = max(GRID[kind], key=lambda h: cv[str(h)])
        m = Model(kind, best).fit(*expand(tr, rows, para_tr))
        p = m.predict([rows[i]["text_input"] for i in te], [rows[i] for i in te])
        pr = m.predict([pre(i) + q for i, q in pairs], [rows[i] for i, _ in pairs])
        po = dict(zip(te.tolist(), p))
        pe = m.predict([r["text_input"] for r in ex], ex)
        rep = {"model": kind, "setting": str(best), "inner_cv_mcc": cv, "data": str(a.data), "n_train": int(len(tr)),
               "holdout": metrics(y[te], p, T), "holdout_mcc": round(float(matthews_corrcoef(y[te], p > T)), 4),
               "by_source": {s: metrics(y[te][ix], p[ix], T) for s in sorted({rows[i]["source"] for i in te})
                             for ix in [np.array([rows[i]["source"] == s for i in te])]},
               "rewording_flips": f"{int(sum((x > T) != (po[i] > T) for (i, _), x in zip(pairs, pr)))}/{len(pairs)}",
               "extra_eval": metrics(y_ex, pe, T), "seconds": round(time.time() - t0)}
        with (a.out / f"{kind}_holdout_predictions.jsonl").open("w", encoding="utf-8") as fh:
            for i, x in zip(te, p):
                fh.write(json.dumps({"id": rows[i]["id"], "route": rows[i]["route"], "source": rows[i]["source"],
                                     "p_sandbox": round(float(x), 4)}) + "\n")
        summary[kind] = rep
        (a.out / "classic_metrics.json").write_text(json.dumps(summary, indent=1))
        h_ = rep["holdout"]
        print(f"{kind}: code {h_['sandbox_caught']}, reading kept {h_['direct_kept']}, MCC {rep['holdout_mcc']}, "
              f"Internal code {rep['by_source'].get('doc_qna_174', {}).get('sandbox_caught')}, "
              f"ScopeTest right {round(rep['extra_eval']['route_accuracy'] * len(ex))}/{len(ex)} ({rep['seconds']}s)", flush=True)


if __name__ == "__main__":
    main()
