"""Which classifier to host: the fused MLP or trees, on the same rows, folds and tests as train_fused.py.

    A  fused MLP: fine-tuned bge-small + file features (train_fused.py; scores read from its output folder)
    B  frozen bge-small [CLS] + file features -> gradient-boosted trees (sklearn HistGradientBoosting)
    D  word 1-2-gram counts + file features   -> gradient-boosted trees
    E  word 1-2-gram counts + file features   -> one decision tree, depth 6 (readable rules)

Same rows (train_fused's filter), same 5 GroupKFold folds by file, same training rewordings as augmentation, same
test rewordings, same leave-one-real-source-out and the same metrics code. File features go to the trees as
sign*log1p values, missing = -1. Tree settings are fixed, not tuned.

    python compare_heads.py --data data/combined_v6/dataset_consistent.jsonl --paraphrases data/paraphrases_v6 \\
        --out models/compare_heads --mlp models/combined_v6          # B, D, E: train + score; A: read
    python compare_heads.py ... --summary-only                         # re-score from saved predictions
    python compare_heads.py ... --bench                                # size, load time, memory, CPU latency per turn
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

import numpy as np  # noqa: E402
from sklearn.model_selection import GroupKFold  # noqa: E402

ROUTER = Path(__file__).resolve().parent
sys.path.insert(0, str(ROUTER))
import train_fused as T  # noqa: E402
from featurize import columns, feature_row, text_input  # noqa: E402

THR = 1 / 3
TREE_VARIANTS = ["B", "D", "E"]
NAMES = {"A": "fused MLP (fine-tuned bge-small + features)", "B": "GBT on frozen bge-small + features",
         "D": "GBT on word n-grams + features", "E": "decision tree (depth 6) on word n-grams + features"}
DEPS = {"A": "torch, transformers", "B": "torch, transformers, scikit-learn", "D": "scikit-learn", "E": "scikit-learn"}
COLS = columns(2)


def raw_feats(rows: list) -> np.ndarray:
    V = np.array([[np.nan if r.get(f"f_{c}") is None else float(r[f"f_{c}"]) for c in COLS] for r in rows], dtype=np.float64)
    # every statistic is >= 0, so -1 marks "missing" (e.g. sheet rows on a PDF); one split separates it
    return np.nan_to_num(np.sign(V) * np.log1p(np.abs(V)), nan=-1.0).astype(np.float32)


class Embedder:
    """Frozen bge-small [CLS], L2-normalised, on CPU (the GPU is busy with the MLP)."""

    def __init__(self):
        import torch
        from transformers import AutoModel, AutoTokenizer
        self.torch = torch
        self.tok = AutoTokenizer.from_pretrained(T.BASE)
        self.enc = AutoModel.from_pretrained(T.BASE).eval()
        self.cache = {}

    def __call__(self, texts: list, bs: int = 64) -> np.ndarray:
        todo = [t for t in dict.fromkeys(texts) if t not in self.cache]
        with self.torch.no_grad():
            for i in range(0, len(todo), bs):
                b = todo[i:i + bs]
                t = self.tok(b, padding=True, truncation=True, max_length=128, return_tensors="pt")
                cls = self.enc(**t).last_hidden_state[:, 0]
                cls = self.torch.nn.functional.normalize(cls, dim=-1).numpy()
                self.cache.update(zip(b, cls))
        return np.stack([self.cache[t] for t in texts]).astype(np.float32) if texts else np.zeros((0, 384), np.float32)


def gbt():
    from sklearn.ensemble import HistGradientBoostingClassifier
    return HistGradientBoostingClassifier(max_iter=300, learning_rate=0.05, max_leaf_nodes=31, l2_regularization=1.0,
                                          early_stopping=False, random_state=0)


class Head:
    """One tree variant: text representation + file features -> sklearn classifier."""

    def __init__(self, kind: str, emb: Embedder = None):
        self.kind, self.emb, self.vec, self.clf = kind, emb, None, None

    def _X(self, texts, rows):
        F = raw_feats(rows)
        if self.kind == "B":
            return np.hstack([self.emb(texts), F])
        return np.hstack([self.vec.transform(texts).toarray().astype(np.float32), F])

    def fit(self, texts, rows):
        from sklearn.feature_extraction.text import CountVectorizer
        from sklearn.tree import DecisionTreeClassifier
        if self.kind != "B":
            self.vec = CountVectorizer(ngram_range=(1, 2), min_df=3, max_features=3000, binary=True,
                                       token_pattern=r"(?u)\b\w+\b").fit(texts)
        self.clf = DecisionTreeClassifier(max_depth=6, min_samples_leaf=5, random_state=0) if self.kind == "E" else gbt()
        y = np.array([r["route"] == "sandbox" for r in rows])
        self.clf.fit(self._X(texts, rows), y)
        return self

    def predict(self, texts, rows) -> np.ndarray:
        return self.clf.predict_proba(self._X(texts, rows))[:, 1] if texts else np.zeros(0)

    def save(self, path: Path):
        import joblib
        path.mkdir(parents=True, exist_ok=True)
        joblib.dump({"kind": self.kind, "vec": self.vec, "clf": self.clf, "cols": COLS, "threshold": THR,
                     "base": T.BASE if self.kind == "B" else None}, path / "model.joblib", compress=3)
        if self.kind == "E":
            from sklearn.tree import export_text
            names = list(self.vec.get_feature_names_out()) + [f"f_{c}" for c in COLS]
            (path / "rules.txt").write_text(export_text(self.clf, feature_names=[f"word:{n}" if i < len(self.vec.vocabulary_) else n
                                                                                 for i, n in enumerate(names)], show_weights=True))


# ---------------------------------------------------------------- data, exactly as train_fused.main

def load(a):
    rows = [r for r in T.jl(a.data) if r.get("route") in ("direct", "sandbox") and r.get("category") not in (None, "new")]
    src = T.sources()
    for r in rows:
        r["source"] = src.get(r["id"], "unknown")
        r["real"] = r["source"] not in T.GENERATED
    by_id = {r["id"]: i for i, r in enumerate(rows)}
    para_tr, para_te = defaultdict(list), defaultdict(list)
    for p in T.jl(a.paraphrases / "train.jsonl"):
        if p["id"] in by_id:
            para_tr[by_id[p["id"]]].append(p["question"])
    for p in T.jl(a.paraphrases / "test.jsonl"):
        if p["id"] in by_id:
            para_te[by_id[p["id"]]].append(p["question"])
    return rows, para_tr, para_te


def score(rows, y, P, PP, loso, sizes) -> dict:
    real = np.array([r["real"] for r in rows])
    gen_direct = np.array([(not r["real"]) and r["route"] == "direct" for r in rows])
    t_star = T.pick_threshold(y.astype(int), P)
    out = {"threshold_tuned": t_star, "cv": {}}
    for name, thr in (("1/3", THR), ("t*", t_star)):
        out["cv"][name] = {"all": T.metrics(y, P, thr), "real": T.metrics(y[real], P[real], thr),
                           "generated": T.metrics(y[~real], P[~real], thr),
                           "leak": T.metrics(y[gen_direct], P[gen_direct], thr)}
    para = {}
    for name, sel in (("real", lambda i: rows[i]["real"]), ("generated", lambda i: not rows[i]["real"]),
                      ("real sandbox", lambda i: rows[i]["real"] and y[i])):
        keys = [k for k in PP if sel(k[0])]
        po = np.array([P[i] for i, _ in keys]) > THR
        pp = np.array([PP[k] for k in keys]) > THR
        yy = np.array([y[i] for i, _ in keys])
        para[name] = {"n": len(keys), "flip_rate": round(float(np.mean(po != pp)), 4),
                      "accuracy_on_rewordings": round(float(np.mean(pp == yy)), 4),
                      "accuracy_on_originals": round(float(np.mean(po == yy)), 4)}
    out["paraphrase"] = para
    out["loso"] = loso
    tw = {}
    for s in ("small", "medium", "large", "all"):
        sel = np.array([r["id"] in sizes and (s == "all" or sizes[r["id"]] == s) for r in rows])
        tw[s] = T.metrics(y[sel], P[sel], THR)
    out["twins"] = tw
    return out


def run_trees(a, rows, para_tr, para_te):
    y = np.array([r["route"] == "sandbox" for r in rows])
    groups = np.array([r["group"] for r in rows], dtype=object)
    texts = [r["text_input"] for r in rows]
    emb = Embedder()
    t0 = time.time()
    emb(texts + [T.prefix(texts[i]) + q for i, qs in para_tr.items() for q in qs]
        + [T.prefix(texts[i]) + q for i, qs in para_te.items() for q in qs])
    print(f"embedded {len(emb.cache)} texts in {time.time() - t0:.0f}s", flush=True)

    def train_on(kind, idx):
        tt, tr = [], []
        for i in idx:
            tt.append(texts[i])
            tr.append(rows[i])
            for q in para_tr.get(i, []):
                tt.append(T.prefix(texts[i]) + q)
                tr.append(rows[i])
        return Head(kind, emb).fit(tt, tr)

    P = {v: np.zeros(len(rows)) for v in TREE_VARIANTS}
    PP = {v: {} for v in TREE_VARIANTS}
    for fold, (tr, te) in enumerate(GroupKFold(5).split(np.arange(len(rows)), groups=groups), 1):
        for v in TREE_VARIANTS:
            t1 = time.time()
            m = train_on(v, tr)
            P[v][te] = m.predict([texts[i] for i in te], [rows[i] for i in te])
            pi = [(i, k, q) for i in te for k, q in enumerate(para_te.get(i, []))]
            pp = m.predict([T.prefix(texts[i]) + q for i, _, q in pi], [rows[i] for i, _, _ in pi])
            PP[v].update({(i, k): float(p) for (i, k, _), p in zip(pi, pp)})
            print(f"  fold {fold} {v}: {time.time() - t1:.0f}s", flush=True)
    loso = {v: {} for v in TREE_VARIANTS}
    real_src = [s for s, n in Counter(r["source"] for r in rows if r["real"]).most_common() if n >= 50]
    for s in real_src:
        te = np.array([i for i, r in enumerate(rows) if r["source"] == s])
        held = set(groups[te])
        tr = np.array([i for i in range(len(rows)) if rows[i]["source"] != s and groups[i] not in held])
        for v in TREE_VARIANTS:
            m = train_on(v, tr)
            loso[v][f"{s} (train {len(tr)})"] = T.metrics(y[te], m.predict([texts[i] for i in te], [rows[i] for i in te]), THR)
        print(f"  loso {s} done", flush=True)
    for v in TREE_VARIANTS:
        train_on(v, np.arange(len(rows))).save(a.out / v)
    with (a.out / "oof.jsonl").open("w") as fh:
        for i, r in enumerate(rows):
            fh.write(json.dumps({"id": r["id"], **{f"p_{v}": round(float(P[v][i]), 5) for v in TREE_VARIANTS}}) + "\n")
    with (a.out / "paraphrase_oof.jsonl").open("w") as fh:
        for (i, k) in PP["B"]:
            fh.write(json.dumps({"id": rows[i]["id"], "k": k, **{f"p_{v}": round(PP[v][(i, k)], 5) for v in TREE_VARIANTS}}) + "\n")
    (a.out / "loso.json").write_text(json.dumps(loso, indent=1))


def load_preds(a, rows):
    idx = {r["id"]: i for i, r in enumerate(rows)}
    P, PP = {}, {}
    oof = {r["id"]: r for r in T.jl(a.out / "oof.jsonl")}
    for v in TREE_VARIANTS:
        P[v] = np.array([oof[r["id"]][f"p_{v}"] for r in rows])
        PP[v] = {(idx[r["id"]], r["k"]): r[f"p_{v}"] for r in T.jl(a.out / "paraphrase_oof.jsonl")}
    loso = json.loads((a.out / "loso.json").read_text())
    if a.mlp and (a.mlp / "oof_predictions.jsonl").exists():
        mo = {r["id"]: r["p_fused"] for r in T.jl(a.mlp / "oof_predictions.jsonl")}
        P["A"] = np.array([mo[r["id"]] for r in rows])
        PP["A"] = {(idx[r["id"]], r["k"]): r["p_rewording"] for r in T.jl(a.mlp / "paraphrase_predictions.jsonl") if r["id"] in idx}
        loso["A"] = json.loads((a.mlp / "metrics.json").read_text())["loso"]
    return P, PP, loso


def summary(a, rows):
    y = np.array([r["route"] == "sandbox" for r in rows])
    sizes = {c["id"]: c["source"]["size"] for c in json.loads((T.DOC_QNA / "cases_synth_swap.json").read_text())}
    P, PP, loso = load_preds(a, rows)
    res = {v: score(rows, y, P[v], PP[v], loso[v], sizes) for v in ["A", *TREE_VARIANTS] if v in P}
    bench = a.out / "bench.json"
    if bench.exists():
        for v, b in json.loads(bench.read_text()).items():
            if v in res:
                res[v]["hosting"] = b
    (a.out / "comparison.json").write_text(json.dumps({"names": NAMES, "deps": DEPS, "results": res}, indent=1))
    print(f"\nCOMPARISON (5 folds by file, out-of-fold, threshold 1/3; {len(rows)} rows)")
    print(f"  {'':3} {'real acc':>8} {'real sbx':>9} {'real dir kept':>14} {'gen acc':>8} {'leak':>6} {'flips real':>10} "
          f"{'flips real sbx':>14} {'twins small':>11} {'loso min':>8}  t*")
    for v, r in res.items():
        c = r["cv"]["1/3"]
        lmin = min((m["route_accuracy"] for m in (r.get("loso") or {}).values()), default=float("nan"))
        print(f"  {v:3} {c['real']['route_accuracy']:>8.1%} {c['real']['sandbox_caught']:>9} {c['real']['direct_kept']:>14} "
              f"{c['generated']['route_accuracy']:>8.1%} {c['leak']['wasted_sandbox_rate']:>6.1%} "
              f"{r['paraphrase']['real']['flip_rate']:>10.1%} {r['paraphrase']['real sandbox']['flip_rate']:>14.1%} "
              f"{(r.get('twins') or {}).get('small', {}).get('route_accuracy') or float('nan'):>11.1%} {lmin:>8.1%}  "
              f"{r['threshold_tuned']:.2f}")   # twins = spreadsheet size copies (none once spreadsheets go by rule)
    print("\nLOSO accuracy by source (t=1/3)")
    srcs = list(next(iter(res.values()))["loso"].keys())
    for s in srcs:
        key = s.split(" (")[0]
        print(f"  {key:16}" + "".join(f"  {v}: {next(m for k, m in r['loso'].items() if k.startswith(key + ' '))['route_accuracy']:.1%}"
                                       f" ({next(m for k, m in r['loso'].items() if k.startswith(key + ' '))['sandbox_caught']})"
                                       for v, r in res.items()))
    if bench.exists():
        print("\nHOSTING (CPU, one question; file statistics are the same code for every variant)")
        for v, r in res.items():
            h = r.get("hosting") or {}
            print(f"  {v}: disk {h.get('disk_mb')} MB, load {h.get('load_s')} s, RSS {h.get('rss_mb')} MB, "
                  f"model {h.get('model_ms')} ms per question, deps: {DEPS[v]}")


# ---------------------------------------------------------------- hosting benchmark

def dir_mb(p: Path) -> float:
    return round(sum(f.resolve().stat().st_size for f in p.rglob("*") if f.is_file()) / 1e6, 1)


def bench_one(a, v: str) -> None:
    """Run in a fresh process: load the final model, route one question on precomputed file statistics."""
    import resource
    sys.path.insert(0, str(ROUTER.parent))  # doc_features.py lives in doc_qna/
    from doc_features import features_from_path
    sample = sorted((ROUTER / "data/synth_office/docx").glob("*.docx"))[0]
    files = [features_from_path(str(sample))]
    q = "How many tables are in this document?"
    t0 = time.time()
    if v == "A":
        sys.path.insert(0, str(ROUTER))
        from predict_fused import FusedRouter
        r = FusedRouter(a.mlp / "router")
        fn = lambda: r.p_sandbox(q, files)  # noqa: E731
        disk = dir_mb(a.mlp / "router")
    else:
        import joblib
        m = joblib.load(a.out / v / "model.joblib")
        h = Head(v, Embedder() if v == "B" else None)
        h.vec, h.clf = m["vec"], m["clf"]
        row = {f"f_{k}": val for k, val in feature_row(files, level=2).items()}
        def fn():
            if h.emb:
                h.emb.cache.clear()  # time the encoder every call, not a cache hit
            return float(h.predict([text_input(q, files)], [row])[0])
        disk = dir_mb(a.out / v)
        if v == "B":
            from huggingface_hub import snapshot_download
            disk = round(disk + dir_mb(Path(snapshot_download(T.BASE, local_files_only=True))), 1)
    fn()
    load_s = round(time.time() - t0, 2)
    ts = []
    for _ in range(50):
        t1 = time.perf_counter()
        fn()
        ts.append((time.perf_counter() - t1) * 1000)
    t2 = time.perf_counter()
    for _ in range(5):
        features_from_path(str(sample))
    feat_ms = (time.perf_counter() - t2) * 200
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024 if sys.platform == "darwin" else 1024)
    print(json.dumps({"disk_mb": disk, "load_s": load_s, "rss_mb": round(rss), "model_ms": round(float(np.median(ts)), 2),
                      "file_stats_ms": round(feat_ms, 1), "sample": sample.name}))


LIGHT = r"""
import json, resource, sys, time
from pathlib import Path
import joblib, numpy as np
R = Path(sys.argv[1]); sys.path[:0] = [str(R), str(R.parent)]
from doc_features import features_from_path
from featurize import feature_row, text_input
t0 = time.time()
m = joblib.load(sys.argv[2])
sample = sorted((R / "data/synth_sheets/files").glob("*.xlsx"))[0]
files = [features_from_path(str(sample))]
row = feature_row(files, level=2)
q = "What is the total of the Amount column?"
def fn():
    v = np.array([[np.nan if row.get(c) is None else float(row[c]) for c in m["cols"]]])
    f = np.nan_to_num(np.sign(v) * np.log1p(np.abs(v)), nan=-1.0).astype(np.float32)
    x = np.hstack([m["vec"].transform([text_input(q, files)]).toarray().astype(np.float32), f])
    return float(m["clf"].predict_proba(x)[0, 1])
fn(); load_s = round(time.time() - t0, 2)
ts = []
for _ in range(50):
    t1 = time.perf_counter(); fn(); ts.append((time.perf_counter() - t1) * 1000)
rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024 if sys.platform == "darwin" else 1024)
print(json.dumps({"disk_mb": round(Path(sys.argv[2]).stat().st_size / 1e6, 2), "load_s": load_s, "rss_mb": round(rss),
                  "model_ms": round(float(np.median(ts)), 2), "torch_imported": "torch" in sys.modules}))
"""


def bench(a) -> None:
    out = {}
    for v in ["A", *TREE_VARIANTS]:
        if v == "A" and not (a.mlp and (a.mlp / "router").exists()):
            continue
        env = {**os.environ, "CUDA_VISIBLE_DEVICES": "", "PYTORCH_ENABLE_MPS_FALLBACK": "1"}
        if v in ("D", "E"):  # sklearn-only process: no torch, as it would be hosted
            r = subprocess.run([sys.executable, "-c", LIGHT, str(ROUTER), str(a.out / v / "model.joblib")],
                               capture_output=True, text=True, cwd=ROUTER, env=env)
        else:
            r = subprocess.run([sys.executable, __file__, "--data", str(a.data), "--paraphrases", str(a.paraphrases), "--out", str(a.out),
                                "--mlp", str(a.mlp), "--bench-one", v], capture_output=True, text=True, cwd=ROUTER, env=env)
        line = [l for l in r.stdout.splitlines() if l.startswith("{")]
        out[v] = json.loads(line[-1]) if line else {"error": r.stderr[-300:]}
        print(v, out[v], flush=True)
    (a.out / "bench.json").write_text(json.dumps(out, indent=1))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--paraphrases", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--mlp", type=Path, default=None, help="train_fused.py output folder (variant A)")
    ap.add_argument("--summary-only", action="store_true")
    ap.add_argument("--bench", action="store_true")
    ap.add_argument("--bench-one", default=None)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    if a.bench_one:
        return bench_one(a, a.bench_one)
    rows, para_tr, para_te = load(a)
    print(f"{len(rows)} rows; paraphrases {sum(map(len, para_tr.values()))} train, {sum(map(len, para_te.values()))} test", flush=True)
    if not a.summary_only and not a.bench:
        run_trees(a, rows, para_tr, para_te)
    if a.bench:
        bench(a)
    summary(a, rows)


if __name__ == "__main__":
    main()
