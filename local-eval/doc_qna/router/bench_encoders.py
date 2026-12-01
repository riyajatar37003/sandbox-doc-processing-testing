"""Side by side: the router with different text encoders (e.g. bge-small-en-v1.5 vs multilingual-e5-small).

Hosting, on CPU, each model in its own fresh process: disk size, parameters, load time, peak memory, latency per
request (batch 1; p50 / p95 / mean, all threads and 1 thread) and throughput (one at a time, and batches of 32).
The same 300 questions for every model; file statistics are computed once beforehand, so only the model is timed.
Quality: cross-validation from each model's metrics.json, and ScopeTest (labelled, never trained on).

    python bench_encoders.py --models models/combined_v6o models/combined_v6o_e5 --data data/combined_v6o \
        --out models/combined_v6o/encoders.json
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROUTER = Path(__file__).resolve().parent
DOC_QNA = ROUTER.parent
N_Q, WARM, BATCH = 300, 20, 32


def dir_mb(p: Path) -> float:
    return round(sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) / 1e6, 1)


def sample(data: Path) -> list:
    rows = [json.loads(l) for l in (data / "dataset_nosheet.jsonl").read_text().splitlines() if l.strip()]
    rows = [r for r in rows if r.get("paths") and all(Path(p).exists() for p in r["paths"])]
    return random.Random(0).sample(rows, min(N_Q, len(rows)))


def one(model: Path, data: Path) -> dict:
    """Runs in a fresh process."""
    import resource
    import torch
    sys.path.insert(0, str(ROUTER))
    sys.path.insert(0, str(DOC_QNA))
    from doc_features import features_from_path
    from featurize import feature_row, text_input
    rows = sample(data)
    feats = {}
    for r in rows:
        for p in r["paths"]:
            if p not in feats:
                feats[p] = features_from_path(p)
    t0 = time.perf_counter()
    from predict_fused import FusedRouter
    fr = FusedRouter(model / "router")
    load_s = time.perf_counter() - t0
    qs = [(r["question"], [feats[p] for p in r["paths"]]) for r in rows]
    out = {"model": str(model), "base": fr.cfg.get("base"), "text_prefix": fr.cfg.get("text_prefix", ""),
           "disk_mb": dir_mb(model / "router"), "params_m": round(sum(p.numel() for p in fr.net.parameters()) / 1e6, 1),
           "encoder_params_m": round(sum(p.numel() for p in fr.net.enc.parameters()) / 1e6, 1),
           "load_s": round(load_s, 2), "n_questions": len(qs)}
    for threads in (torch.get_num_threads(), 1):
        torch.set_num_threads(threads)
        for q, f in qs[:WARM]:
            fr.p_sandbox(q, f)
        ms = []
        for q, f in qs:
            t = time.perf_counter()
            fr.p_sandbox(q, f)
            ms.append((time.perf_counter() - t) * 1000)
        ms.sort()
        key = "all_threads" if threads != 1 else "1_thread"
        out[f"latency_ms_{key}"] = {"threads": threads, "p50": round(statistics.median(ms), 2),
                                   "p95": round(ms[int(0.95 * len(ms)) - 1], 2), "mean": round(statistics.mean(ms), 2)}
        out[f"throughput_qps_{key}_batch1"] = round(1000 / statistics.mean(ms), 1)
        # batched: the same forward pass on 32 questions at once
        texts = [fr.cfg.get("text_prefix", "") + text_input(q, f) for q, f in qs]
        X = fr.scaler.transform([{f"f_{k}": v for k, v in feature_row(f, level=2).items()} for _, f in qs])
        with torch.no_grad():
            for _ in range(2):
                t = fr.tok(texts[:BATCH], padding=True, truncation=True, max_length=fr.cfg["max_len"], return_tensors="pt")
                fr.net(t["input_ids"], t["attention_mask"], torch.from_numpy(X[:BATCH]))
            t1 = time.perf_counter()
            for i in range(0, len(texts), BATCH):
                t = fr.tok(texts[i:i + BATCH], padding=True, truncation=True, max_length=fr.cfg["max_len"], return_tensors="pt")
                fr.net(t["input_ids"], t["attention_mask"], torch.from_numpy(X[i:i + BATCH]))
            out[f"throughput_qps_{key}_batch{BATCH}"] = round(len(texts) / (time.perf_counter() - t1), 1)
    out["peak_rss_mb"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1e6 if sys.platform == "darwin" else 1e3), 1)
    return out


def quality(model: Path, data: Path) -> dict:
    m = json.loads((model / "metrics.json").read_text())
    cv = m["cv"].get("t=1/3", {})
    q = {k: cv[k] for k in ("fused | real", "fused | generated", "fused | gen. direct (leak)") if k in cv}
    q["paraphrase"] = m.get("paraphrase", {}).get("fused", {})
    q["train_seconds"] = m.get("train_seconds")
    test = data / "dataset_scopetest.jsonl"
    if test.exists():
        sys.path.insert(0, str(ROUTER))
        sys.path.insert(0, str(DOC_QNA))
        from doc_features import features_from_path
        from predict_fused import FusedRouter
        fr = FusedRouter(model / "router")
        rows = [json.loads(l) for l in test.read_text().splitlines() if l.strip()]
        feats, ok = {}, 0
        for r in rows:
            key = tuple(r["paths"])
            if key not in feats:
                feats[key] = [features_from_path(p) for p in r["paths"]]
            ok += (fr.p_sandbox(r["question"], feats[key]) > fr.threshold) == (r["route"] == "sandbox")
        q["scope_test_accuracy"] = round(ok / max(1, len(rows)), 4)
        q["scope_test_n"] = len(rows)
    return q


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", type=Path, required=True)
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--one", type=Path, default=None)
    a = ap.parse_args()
    if a.one:
        print(json.dumps(one(a.one, a.data)))
        return
    res = []
    for m in a.models:
        r = subprocess.run([sys.executable, "-W", "ignore", __file__, "--models", str(m), "--data", str(a.data), "--out", str(a.out),
                            "--one", str(m)], capture_output=True, text=True, cwd=ROUTER)
        line = [l for l in r.stdout.splitlines() if l.startswith("{")]
        if not line:
            sys.exit(f"bench failed for {m}: {r.stderr[-800:]}")
        h = json.loads(line[-1])
        h["quality"] = quality(m, a.data) if (m / "metrics.json").exists() else {}
        res.append(h)
        lt = h["latency_ms_all_threads"]
        print(f"{h['base']:34} disk {h['disk_mb']:6.0f} MB  params {h['params_m']:6.1f}M  load {h['load_s']:5.2f}s  "
              f"RSS {h['peak_rss_mb']:6.0f} MB  p50 {lt['p50']:6.2f} ms  p95 {lt['p95']:6.2f} ms  "
              f"{h['throughput_qps_all_threads_batch1']:6.1f} q/s (batch 1)  {h[f'throughput_qps_all_threads_batch{BATCH}']:6.1f} q/s "
              f"(batch {BATCH})  1-thread p50 {h['latency_ms_1_thread']['p50']:6.2f} ms", flush=True)
    a.out.write_text(json.dumps({"n_questions": N_Q, "batch": BATCH, "device": "cpu", "results": res}, indent=1))
    print(f"-> {a.out}")


if __name__ == "__main__":
    main()
