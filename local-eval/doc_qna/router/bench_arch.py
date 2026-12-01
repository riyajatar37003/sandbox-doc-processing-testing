"""CPU hosting cost of the router with each text encoder: latency, throughput, memory, size, load time.

Speed and size depend on the architecture, not on the trained weights, so each encoder is timed with its public
weights plus the router's own head (feature branch + mixer + route head) on the same 300 questions; the 24 file
features come from the training rows, so only the model is timed. Each encoder runs in a fresh process.
Also: the shipped bge-small model stored as 8-bit integers (dynamic quantisation of its Linear layers): speed, size,
and how often its decisions differ from the full-precision model on every training row and on ScopeTest.

    python bench_arch.py --data data/combined_v6o --model models/combined_v6o --out models/combined_v6o/encoders_cpu.json
"""

from __future__ import annotations

import argparse
import io
import json
import random
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROUTER = Path(__file__).resolve().parent
sys.path.insert(0, str(ROUTER))
N_Q, WARM, BATCH = 300, 20, 32
ENCODERS = [  # name, encoder, text prefix
    ("bge_small", "BAAI/bge-small-en-v1.5", ""), ("minilm_l6", "sentence-transformers/all-MiniLM-L6-v2", ""),
    ("minilm_l3", "sentence-transformers/paraphrase-MiniLM-L3-v2", ""), ("bge_micro", "TaylorAI/bge-micro-v2", ""),
    ("bert_mini", "google/bert_uncased_L-4_H-256_A-4", ""), ("bert_tiny", "google/bert_uncased_L-2_H-128_A-2", ""),
    ("e5_small", "intfloat/multilingual-e5-small", "query: "),
    ("granite_107m", "ibm-granite/granite-embedding-107m-multilingual", ""),
    ("bekko_a8m", "hotchpotch/bekko-embedding-v1-a8m", ""),
    ("potion_multi_128m", "static:minishlab/potion-multilingual-128M", ""),
    ("ssmrl_multi_64", "static:sentence-transformers/static-similarity-mrl-multilingual-v1@64", ""),
    ("bekko_static_64", "static:hotchpotch/bekko-static-embedding-v1@64", ""),
    ("potion_8m", "static:minishlab/potion-base-8M", ""), ("blink_8m", "static:minishlab/blink-8M", ""),
    ("potion_4m", "static:minishlab/potion-base-4M", ""), ("potion_2m", "static:minishlab/potion-base-2M", ""),
]


TEXT_FEATS = "--text-feats" in sys.argv   # design C: the file statistics written as words in front of the question


def txt(r: dict) -> str:
    if not TEXT_FEATS:
        return r["text_input"]
    from train_fused import feat_text, prefix
    t = r["text_input"]
    return prefix(t) + "(" + feat_text(r) + ") " + t[len(prefix(t)):]


def rows_of(data: Path, n=N_Q) -> list:
    rows = [json.loads(l) for l in (data / "dataset_nosheet.jsonl").read_text().splitlines() if l.strip()]
    return random.Random(0).sample(rows, min(n, len(rows)))


def state_mb(model) -> float:
    import torch
    buf = io.BytesIO()
    torch.save(model.state_dict(), buf)
    return round(buf.tell() / 1e6, 1)


def time_model(net, tok, scaler, rows, prefix, max_len=128) -> dict:
    import torch
    texts = [prefix + txt(r) for r in rows]
    max_len = 192 if TEXT_FEATS else max_len
    X = torch.from_numpy(scaler.transform(rows))
    out = {}
    net.eval()
    full = torch.get_num_threads()
    for threads in (full, 1):
        torch.set_num_threads(threads)
        key = "all_threads" if threads != 1 else "1_thread"
        with torch.no_grad():
            def one(i):
                t = tok([texts[i]], truncation=True, max_length=max_len, return_tensors="pt")
                return net(t["input_ids"], t["attention_mask"], X[i:i + 1])[0]
            for i in range(WARM):
                one(i)
            ms = []
            for i in range(len(texts)):
                t0 = time.perf_counter()
                one(i)
                ms.append((time.perf_counter() - t0) * 1000)
            ms.sort()
            out[f"latency_ms_{key}"] = {"threads": threads, "p50": round(statistics.median(ms), 3),
                                       "p95": round(ms[int(0.95 * len(ms)) - 1], 3), "mean": round(statistics.mean(ms), 3)}
            out[f"qps_{key}_batch1"] = round(1000 / statistics.mean(ms), 1)
            t0 = time.perf_counter()
            for i in range(0, len(texts), BATCH):
                t = tok(texts[i:i + BATCH], padding=True, truncation=True, max_length=max_len, return_tensors="pt")
                net(t["input_ids"], t["attention_mask"], X[i:i + BATCH])
            out[f"qps_{key}_batch{BATCH}"] = round(len(texts) / (time.perf_counter() - t0), 1)
    torch.set_num_threads(full)
    return out


def one_encoder(name: str, base: str, prefix: str, data: Path) -> dict:
    import resource
    import torch
    import train_fused as T
    from featurize import columns
    rows = rows_of(data)
    t0 = time.perf_counter()
    tok = T.load_tokenizer(base)
    scaler = T.Scaler(columns(2)).fit(rows)
    net = T.Router(2 * len(scaler.cols), 50, True, base=base)
    load_s = time.perf_counter() - t0
    res = {"name": name, "base": base, "static": net.static, "load_s": round(load_s, 2),
           "params_m": round(sum(p.numel() for p in net.parameters()) / 1e6, 2),
           "encoder_params_m": round(sum(p.numel() for p in net.enc.parameters()) / 1e6, 2),
           "weights_mb_fp32": state_mb(net), **time_model(net, tok, scaler, rows, prefix)}
    res["peak_rss_mb"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1e6 if sys.platform == "darwin" else 1e3), 1)
    return res


def int8_check(model_dir: Path, data: Path) -> dict:
    """The shipped bge-small model, dynamic int8 (Linear layers): size, speed, and decision changes."""
    import resource
    import numpy as np
    import torch
    sys.path.insert(0, str(ROUTER))
    from predict_fused import FusedRouter
    fr = FusedRouter(model_dir / "router")
    eng = torch.backends.quantized.supported_engines
    torch.backends.quantized.engine = "qnnpack" if "qnnpack" in eng else ("fbgemm" if "fbgemm" in eng else eng[0])  # ARM / x86
    q8 = torch.quantization.quantize_dynamic(fr.net, {torch.nn.Linear}, dtype=torch.qint8)
    pre = fr.cfg.get("text_prefix", "")
    res = {"name": "bge_small_int8", "base": fr.cfg.get("base"), "quant_engine": torch.backends.quantized.engine,
           "weights_mb_fp32": state_mb(fr.net), "weights_mb_int8": state_mb(q8)}
    emb = sum(p.numel() for n, p in fr.net.named_parameters() if "embeddings" in n)
    res["weights_mb_int8_fp16_embeddings"] = round(res["weights_mb_int8"] - emb * 2 / 1e6, 1)  # table stored as 16-bit
    rows = rows_of(data)
    res["fp32"] = time_model(fr.net, fr.tok, fr.scaler, rows, pre, fr.cfg["max_len"])
    res["int8"] = time_model(q8, fr.tok, fr.scaler, rows, pre, fr.cfg["max_len"])
    every = [json.loads(l) for l in (data / "dataset_nosheet.jsonl").read_text().splitlines() if l.strip()]
    test = [json.loads(l) for l in (data / "dataset_scopetest.jsonl").read_text().splitlines() if l.strip()] \
        if (data / "dataset_scopetest.jsonl").exists() else []

    def probs(net, rs):
        out = []
        with torch.no_grad():
            for i in range(0, len(rs), 64):
                b = rs[i:i + 64]
                t = fr.tok([pre + txt(r) for r in b], padding=True, truncation=True, max_length=fr.cfg["max_len"],
                           return_tensors="pt")
                out.append(torch.sigmoid(net(t["input_ids"], t["attention_mask"], torch.from_numpy(fr.scaler.transform(b)))[0]).numpy())
        return np.concatenate(out) if out else np.zeros(0)
    th = fr.threshold
    a32, a8 = probs(fr.net, every), probs(q8, every)
    res["route_changes_all_rows"] = {"n": len(every), "changed": int(((a32 > th) != (a8 > th)).sum()),
                                     "max_abs_p_diff": round(float(np.abs(a32 - a8).max()), 4)}
    # per question (same rows, same order, same batches), and the count on the scored questions only (the out-of-fold set)
    (model_dir / "int8_per_question.jsonl").write_text("".join(json.dumps(
        {"id": r["id"], "p_fp32": round(float(x), 6), "p_int8": round(float(z), 6), "changed": bool((x > th) != (z > th))}) + "\n"
        for r, x, z in zip(every, a32, a8)))
    oof = model_dir / "oof_predictions.jsonl"
    if oof.exists():
        ids = {json.loads(l)["id"] for l in oof.read_text().splitlines() if l.strip()}
        keep = np.array([r["id"] in ids for r in every])
        res["route_changes_scored_rows"] = {"n": int(keep.sum()), "changed": int(((a32 > th) != (a8 > th))[keep].sum())}
    if test:
        y = np.array([r["route"] == "sandbox" for r in test])
        t32, t8 = probs(fr.net, test), probs(q8, test)
        res["scope_test"] = {"n": len(test), "acc_fp32": round(float(((t32 > th) == y).mean()), 4),
                             "acc_int8": round(float(((t8 > th) == y).mean()), 4)}
    res["peak_rss_mb"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1e6 if sys.platform == "darwin" else 1e3), 1)
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--model", type=Path, default=None, help="shipped bge-small model folder, for the int8 check")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--one", default=None)
    ap.add_argument("--only", default="", help="comma-separated encoder names (default: all)")
    ap.add_argument("--text-feats", action="store_true", help="design C input: file statistics as words in front of the question")
    a = ap.parse_args()
    if a.one:
        res = int8_check(a.model, a.data) if a.one == "bge_small_int8" else \
            one_encoder(*next(e for e in ENCODERS if e[0] == a.one), a.data)
        print("RESULT " + json.dumps(res))
        return
    names = [e[0] for e in ENCODERS if not a.only or e[0] in a.only.split(",")] + (["bge_small_int8"] if a.model else [])
    results = []
    for n in names:
        r = subprocess.run([sys.executable, "-W", "ignore", __file__, "--data", str(a.data), "--out", str(a.out), "--one", n]
                           + (["--model", str(a.model)] if a.model else []) + (["--text-feats"] if TEXT_FEATS else []),
                           capture_output=True, text=True, cwd=ROUTER)
        line = [l for l in r.stdout.splitlines() if l.startswith("RESULT ")]
        if not line:
            print(f"{n}: FAILED {r.stderr[-400:]}", flush=True)
            continue
        res = json.loads(line[-1][7:])
        results.append(res)
        lt = res.get("latency_ms_all_threads") or res["int8"]["latency_ms_all_threads"]
        print(f"{n:18} p50 {lt['p50']:7.2f} ms  p95 {lt['p95']:7.2f} ms  "
              f"weights {res.get('weights_mb_int8', res['weights_mb_fp32']):7.1f} MB  RSS {res['peak_rss_mb']:6.0f} MB", flush=True)
    a.out.write_text(json.dumps({"n_questions": N_Q, "batch": BATCH, "device": "cpu", "results": results}, indent=1))
    print(f"-> {a.out}")


if __name__ == "__main__":
    main()
