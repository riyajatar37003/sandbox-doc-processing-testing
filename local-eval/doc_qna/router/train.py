"""Train and evaluate the router: text model (question -> reason category) + tree
(category scores + file features -> route). No LLM anywhere.

    python train.py --data data/<name>/dataset.jsonl --out artifacts/<name>
                    [--text-model setfit|frozen] [--folds 5] [--threshold 0.33]
                    [--gate /path/to/sandbox_gate.py]

Evaluation is nested and split by file group, so no file is ever in both train and
test. Inside each outer fold the tree is trained on category scores that came from
text models which never saw those rows (inner folds), i.e. the scores it will really
get in production. The final artifacts are then fit on all rows.

Variants compared (route = p_sandbox > threshold):
    always_sandbox     today's behaviour
    text_only          route of the predicted category (no file features)
    tree_l1 / gbt_l1   + level-1 file features (name, type, size: no file fetch needed)
    tree_l2 / gbt_l2   + level-2 file features (pages, rows, slides, ...: needs the bytes)
    gate               the rule-based sandbox_gate.py, when --gate is given

Writes to --out: text_model/, tree_*.joblib, gbt_*.joblib, rules_tree_l2.txt,
meta.json, metrics.json, oof_predictions.jsonl
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import joblib
import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import GroupKFold
from sklearn.tree import DecisionTreeClassifier, export_text

ROUTER = Path(__file__).resolve().parent
sys.path.insert(0, str(ROUTER))
from featurize import columns  # noqa: E402

BASE_MODEL = "BAAI/bge-small-en-v1.5"
MIN_PER_CATEGORY = 8      # rarer categories are merged into other_<route> for the text model
WRONG_DIRECT_TARGET = 0.02
INNER_FOLDS = 3


# ---------------------------------------------------------------- text model

_ENCODER = {}
_EMB_CACHE = {}


def _encoder(name: str):
    if name not in _ENCODER:
        from sentence_transformers import SentenceTransformer

        _ENCODER[name] = SentenceTransformer(name)
    return _ENCODER[name]


def _embed(name: str, texts: list) -> np.ndarray:
    todo = [t for t in dict.fromkeys(texts) if (name, t) not in _EMB_CACHE]
    if todo:
        for t, v in zip(todo, _encoder(name).encode(todo, normalize_embeddings=True, show_progress_bar=False)):
            _EMB_CACHE[(name, t)] = v
    return np.stack([_EMB_CACHE[(name, t)] for t in texts])


class TextModel:
    """kind="setfit": contrastive fine-tune of the encoder + logistic head (SetFit).
    kind="frozen": frozen encoder embeddings + logistic regression (seconds; for large data / quick runs)."""

    def __init__(self, kind: str, categories: list, base: str = BASE_MODEL, seed: int = 0, iterations: int = 10):
        self.kind, self.categories, self.base, self.seed, self.iterations = kind, list(categories), base, seed, iterations
        self.model = None
        self.const = None

    def fit(self, texts, labels):
        y = np.array([self.categories.index(x) for x in labels])
        if len(set(y)) < 2:  # one class only: constant prediction
            self.const = int(y[0])
            return self
        if self.kind == "frozen":
            self.model = LogisticRegression(max_iter=4000, class_weight="balanced", C=2.0)
            self.model.fit(_embed(self.base, list(texts)), y)
        else:
            from datasets import Dataset
            from setfit import SetFitModel, Trainer, TrainingArguments

            self.model = SetFitModel.from_pretrained(self.base)
            args = TrainingArguments(batch_size=16, num_epochs=1, num_iterations=self.iterations, seed=self.seed)
            Trainer(model=self.model, args=args,
                    train_dataset=Dataset.from_dict({"text": list(texts), "label": [int(v) for v in y]})).train()
        return self

    def _head_classes(self):
        head = self.model if self.kind == "frozen" else self.model.model_head
        return list(head.classes_)

    def predict_proba(self, texts) -> np.ndarray:
        out = np.zeros((len(texts), len(self.categories)))
        if self.const is not None:
            out[:, self.const] = 1.0
            return out
        if self.kind == "frozen":
            raw = self.model.predict_proba(_embed(self.base, list(texts)))
        else:
            raw = np.asarray(self.model.predict_proba(list(texts)))
        for j, cls in enumerate(self._head_classes()):  # classes absent from training stay 0
            out[:, int(cls)] = raw[:, j]
        return out

    def save(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        info = {"kind": self.kind, "base": self.base, "categories": self.categories, "const": self.const}
        (path / "text_model.json").write_text(json.dumps(info, indent=1), encoding="utf-8")
        if self.const is None:
            if self.kind == "frozen":
                joblib.dump(self.model, path / "head.joblib")
            else:
                self.model.save_pretrained(str(path / "setfit"))

    @classmethod
    def load(cls, path: Path) -> "TextModel":
        info = json.loads((path / "text_model.json").read_text(encoding="utf-8"))
        m = cls(info["kind"], info["categories"], info["base"])
        m.const = info["const"]
        if m.const is None:
            if m.kind == "frozen":
                m.model = joblib.load(path / "head.joblib")
            else:
                from setfit import SetFitModel

                m.model = SetFitModel.from_pretrained(str(path / "setfit"))
        return m


# ---------------------------------------------------------------- trees

class Constant:
    def __init__(self, p):
        self.p = float(p)

    def predict_proba(self, X):
        return np.column_stack([np.full(len(X), 1 - self.p), np.full(len(X), self.p)])


def fit_tree(kind: str, X, y):
    if len(set(y)) < 2:
        return Constant(y[0])
    if kind == "tree":
        return DecisionTreeClassifier(max_depth=3, min_samples_leaf=3, random_state=0).fit(X, y)
    # A column with no value in any training row (e.g. image features before any image
    # case exists) breaks the booster's binning; a constant column is simply never split on.
    X = X.copy()
    X[:, np.all(np.isnan(X), axis=0)] = 0.0
    return HistGradientBoostingClassifier(max_depth=3, max_iter=100, learning_rate=0.1,
                                          min_samples_leaf=5, random_state=0).fit(X, y)


def p_sandbox(model, X) -> np.ndarray:
    proba = model.predict_proba(X)
    classes = list(getattr(model, "classes_", [0, 1]))
    return proba[:, classes.index(1)] if 1 in classes else np.zeros(len(X))


# ---------------------------------------------------------------- helpers

def load_rows(path: Path) -> list:
    rows = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    return [r for r in rows if r.get("route") in ("direct", "sandbox") and r.get("category") not in (None, "new")]


def merge_rare(rows: list) -> dict:
    counts = Counter(r["category"] for r in rows)
    merged = {}
    for r in rows:
        if counts[r["category"]] < MIN_PER_CATEGORY:
            merged[r["category"]] = f"other_{r['route']}"
    for r in rows:
        r["target"] = merged.get(r["category"], r["category"])
    return merged


def feature_matrix(rows: list, level: int) -> np.ndarray:
    return np.array([[np.nan if r.get(f"f_{c}") is None else float(r[f"f_{c}"]) for c in columns(level)]
                     for r in rows], dtype=float)


def metrics(y: np.ndarray, p: np.ndarray, thr: float) -> dict:
    sandbox = p > thr
    return {
        "route_accuracy": round(float(np.mean(sandbox == (y == 1))), 4),
        "direct_rate": round(float(np.mean(~sandbox)), 4),           # pods saved
        "wrong_direct_rate": round(float(np.mean(~sandbox & (y == 1))), 4),   # the costly error
        "missed_direct_rate": round(float(np.mean(sandbox & (y == 0))), 4),   # pods wasted
        "n": int(len(y)),
    }


def n_splits(groups, want: int) -> int:
    return max(2, min(want, len(set(groups))))


def load_gate(path: Path):
    spec = importlib.util.spec_from_file_location("sandbox_gate", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # @dataclass needs the module registered while it executes
    spec.loader.exec_module(mod)

    def decide(row) -> float:
        paths = row.get("paths") or []
        try:
            return float(any(mod.needs_sandbox(p, row["question"], n_files=len(paths)) for p in paths))
        except Exception:  # noqa: BLE001 -- unreadable file: the gate would claim a pod
            return 1.0
    return decide


# ---------------------------------------------------------------- main

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--text-model", choices=["setfit", "frozen"], default="setfit")
    ap.add_argument("--iterations", type=int, default=10, help="SetFit pair-sampling iterations")
    ap.add_argument("--folds", type=int, default=5)
    ap.add_argument("--threshold", type=float, default=1 / 3,
                    help="p_sandbox above this -> sandbox (wrong direct ~2x the cost of a wasted pod)")
    ap.add_argument("--gate", type=Path, default=None, help="sandbox_gate.py, to add the rule-based baseline")
    a = ap.parse_args()
    t_start = time.time()

    rows = load_rows(a.data)
    merged = merge_rare(rows)
    cats = sorted({r["target"] for r in rows})
    cat_route = {}
    for r in rows:
        cat_route.setdefault(r["target"], r["route"])
    texts = np.array([r["text_input"] for r in rows], dtype=object)
    targets = np.array([r["target"] for r in rows], dtype=object)
    groups = np.array([r["group"] for r in rows], dtype=object)
    y = np.array([1 if r["route"] == "sandbox" else 0 for r in rows])
    X = {1: feature_matrix(rows, 1), 2: feature_matrix(rows, 2)}
    sandbox_cols = np.array([cat_route[c] == "sandbox" for c in cats])
    print(f"{len(rows)} rows, {len(set(groups))} file groups, {len(cats)} categories "
          f"({len(merged)} rare merged), {int(y.sum())} sandbox / {int((1 - y).sum())} direct, text model {a.text_model}")

    def text_scores(train_idx, score_idx, k):
        """category scores for score_idx from a model fit on train_idx, plus out-of-fold
        scores for train_idx itself (for training the tree)."""
        m = TextModel(a.text_model, cats, iterations=a.iterations).fit(texts[train_idx], targets[train_idx])
        test_scores = m.predict_proba(list(texts[score_idx]))
        oof = np.zeros((len(train_idx), len(cats)))
        for itr, ite in GroupKFold(n_splits(groups[train_idx], k)).split(train_idx, groups=groups[train_idx]):
            mi = TextModel(a.text_model, cats, iterations=a.iterations).fit(texts[train_idx[itr]], targets[train_idx[itr]])
            oof[ite] = mi.predict_proba(list(texts[train_idx[ite]]))
        return test_scores, oof

    # ---- nested evaluation
    variants = ["always_sandbox", "text_only", "tree_l1", "gbt_l1", "tree_l2", "gbt_l2"]
    P = {v: np.zeros(len(rows)) for v in variants}
    cat_pred = np.empty(len(rows), dtype=object)
    outer = GroupKFold(n_splits(groups, a.folds))
    for fold, (tr, te) in enumerate(outer.split(np.arange(len(rows)), groups=groups), 1):
        t0 = time.time()
        s_te, s_tr = text_scores(tr, te, INNER_FOLDS)
        cat_pred[te] = [cats[i] for i in s_te.argmax(1)]
        P["always_sandbox"][te] = 1.0
        P["text_only"][te] = s_te[:, sandbox_cols].sum(1)
        for lvl in (1, 2):
            for kind in ("tree", "gbt"):
                m = fit_tree(kind, np.hstack([s_tr, X[lvl][tr]]), y[tr])
                P[f"{kind}_l{lvl}"][te] = p_sandbox(m, np.hstack([s_te, X[lvl][te]]))
        print(f"  fold {fold}: {len(te)} test rows, {time.time() - t0:.0f}s")

    if a.gate:
        decide = load_gate(a.gate)
        P["gate"] = np.array([decide(r) for r in rows])
        variants.append("gate")

    results = {v: metrics(y, P[v], a.threshold) for v in variants}
    results["text_model_category_accuracy"] = round(float(np.mean(cat_pred == targets)), 4)
    learned = [v for v in variants if v not in ("always_sandbox", "gate")]
    ok = [v for v in learned if results[v]["wrong_direct_rate"] <= WRONG_DIRECT_TARGET]
    target_met = bool(ok)
    # Target met: send the most turns direct. Not met: the learned variant with the fewest
    # wrong directs (ties -> more direct), flagged in meta so nobody ships it unnoticed.
    chosen = (max(ok, key=lambda v: results[v]["direct_rate"]) if ok
              else min(learned, key=lambda v: (results[v]["wrong_direct_rate"], -results[v]["direct_rate"])))
    if not target_met:
        print(f"NOTE: no variant reaches wrong-direct <= {WRONG_DIRECT_TARGET:.0%}; chosen is the closest, not shippable")

    fam_of = [next((f[4:] for f in ("has_pdf", "has_sheet", "has_doc", "has_slides", "has_image", "has_text")
                    if r.get(f"f_{f}")), "other") for r in rows]
    per_family = {}
    for fam in sorted(set(fam_of)):
        idx = np.array([i for i, f in enumerate(fam_of) if f == fam])
        per_family[fam] = metrics(y[idx], P[chosen][idx], a.threshold)

    print(f"\n{'variant':16} {'route acc':>10} {'sent direct':>12} {'wrong direct':>13} {'wasted pod':>11}")
    for v in variants:
        m = results[v]
        mark = "  <- chosen" if v == chosen else ""
        print(f"{v:16} {m['route_accuracy']:>10.1%} {m['direct_rate']:>12.1%} {m['wrong_direct_rate']:>13.1%} "
              f"{m['missed_direct_rate']:>11.1%}{mark}")
    print(f"text model category accuracy: {results['text_model_category_accuracy']:.1%}")
    print(f"per file family ({chosen}):")
    for fam, m in per_family.items():
        print(f"  {fam:8} n={m['n']:<4} acc {m['route_accuracy']:.1%}  direct {m['direct_rate']:.1%}  "
              f"wrong direct {m['wrong_direct_rate']:.1%}")

    # ---- final fit on all rows
    a.out.mkdir(parents=True, exist_ok=True)
    allidx = np.arange(len(rows))
    final_text = TextModel(a.text_model, cats, iterations=a.iterations).fit(texts, targets)
    final_text.save(a.out / "text_model")
    oof_all = np.zeros((len(rows), len(cats)))
    for tr, te in GroupKFold(n_splits(groups, a.folds)).split(allidx, groups=groups):
        oof_all[te] = TextModel(a.text_model, cats, iterations=a.iterations).fit(texts[tr], targets[tr]).predict_proba(list(texts[te]))
    names = {lvl: [f"score_{c}" for c in cats] + columns(lvl) for lvl in (1, 2)}
    for lvl in (1, 2):
        for kind in ("tree", "gbt"):
            m = fit_tree(kind, np.hstack([oof_all, X[lvl]]), y)
            joblib.dump(m, a.out / f"{kind}_l{lvl}.joblib")
            if kind == "tree" and lvl == 2 and isinstance(m, DecisionTreeClassifier):
                (a.out / "rules_tree_l2.txt").write_text(export_text(m, feature_names=names[lvl]), encoding="utf-8")

    with (a.out / "oof_predictions.jsonl").open("w", encoding="utf-8") as fh:
        for i, r in enumerate(rows):
            fh.write(json.dumps({"id": r["id"], "question": r["question"], "route": r["route"], "category": r["target"],
                                 "predicted_category": cat_pred[i],
                                 **{f"p_{v}": round(float(P[v][i]), 4) for v in variants}}, ensure_ascii=False) + "\n")
    meta = {
        "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "data": str(a.data), "n_rows": len(rows),
        "taxonomy_version": rows[0].get("taxonomy_version") if rows else None,
        "text_model": {"kind": a.text_model, "base": BASE_MODEL, "iterations": a.iterations},
        "categories": cats, "category_route": cat_route, "merged_rare_categories": merged,
        "feature_columns": {"l1": columns(1), "l2": columns(2)}, "threshold": a.threshold,
        "chosen_variant": chosen, "wrong_direct_target": WRONG_DIRECT_TARGET, "target_met": target_met,
        "train_seconds": round(time.time() - t_start),
    }
    (a.out / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    (a.out / "metrics.json").write_text(json.dumps({"variants": results, "per_family": per_family}, indent=2),
                                        encoding="utf-8")
    print(f"\n-> {a.out}  (chosen: {chosen}, {meta['train_seconds']}s)")


if __name__ == "__main__":
    main()
