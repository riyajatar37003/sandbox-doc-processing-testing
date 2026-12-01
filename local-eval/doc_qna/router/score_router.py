"""Paper metrics for the router: one script, every number the paper reports, from outputs that already exist.

Claim 1  routes correctly    sandbox recall, wasted-sandbox rate, MCC, PR-AUC, cost per 1,000 turns (wrong direct = 2,
                             wasted sandbox = 1), all with 95% bootstrap intervals; real / generated / all.
                             Appendix: accuracy, F1, balanced accuracy, ROC-AUC, Brier, ECE, log loss, recall at a fixed
                             wasted-sandbox rate (2%, 5%), threshold sweep, per-slice tables.
Claim 2  labels are reliable  Fleiss' kappa (3 graders), pairwise Cohen's kappa, % agreement, positive / negative agreement;
                             the model as a 4th annotator (its mean kappa with each grader vs the graders' mean kappa).
Claim 3  robust              rewording flip rate, leave-one-benchmark-out, ScopeTest by scope x size, size consistency.
Claim 4  cheap to run        from the CPU benchmark (bench_arch.py): latency, throughput, memory, size.
Claim 5  saves cost          ESTIMATED tokens, model calls and answers at risk per 1,000 real turns for four policies
                             (all sandbox = today, all direct, the router, perfect labels), with a sensitivity grid over the
                             two unknowns (tokens per page image, the agent's fixed prompt per turn).
Encoders                     McNemar's test and paired bootstrap (MCC, PR-AUC) of every encoder against bge-small.

    python score_router.py --data data/combined_v6o --model models/combined_v6o --encoders <dir of per-encoder outputs> \
        --cpu-bench models/combined_v6o/encoders_cpu.json --csv data/combined_v6o/all_cases.csv --out models/combined_v6o/paper
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

ROUTER = Path(__file__).resolve().parent
DOC_QNA = ROUTER.parent
sys.path.insert(0, str(ROUTER))
import train_fused as T  # noqa: E402

THR = 1 / 3
B = 1000                       # bootstrap resamples
COST_WRONG_DIRECT, COST_WASTED = 2.0, 1.0
PAGE_IMG = (0, 800, 1500)      # tokens per page image (unknown; sensitivity)
AGENT_PROMPT = (2000, 5000, 10000)  # agent's fixed prompt per sandbox turn (unknown; sensitivity)
GENERATED = T.GENERATED
jl = lambda p: T.jl(Path(p))  # noqa: E731


# ---------------------------------------------------------------- basic metrics

def confusion(y, p, thr=THR):
    pred = p > thr
    return int((y & pred).sum()), int((~y & ~pred).sum()), int((~y & pred).sum()), int((y & ~pred).sum())  # tp tn fp fn


def point(y, p, thr=THR) -> dict:
    from sklearn.metrics import average_precision_score, roc_auc_score, brier_score_loss, log_loss
    y = np.asarray(y, bool)
    p = np.clip(np.asarray(p, float), 1e-6, 1 - 1e-6)
    tp, tn, fp, fn = confusion(y, p, thr)
    n = len(y)
    rec = tp / (tp + fn) if tp + fn else float("nan")
    waste = fp / (fp + tn) if fp + tn else float("nan")
    prec = tp / (tp + fp) if tp + fp else float("nan")
    den = math.sqrt((tp + fp) * (tp + fn) * (tn + fp) * (tn + fn))
    out = {"n": n, "sandbox": int(y.sum()), "tp": tp, "tn": tn, "fp": fp, "fn": fn,
           "sandbox_recall": rec, "wasted_sandbox_rate": waste, "precision": prec,
           "mcc": (tp * tn - fp * fn) / den if den else 0.0,
           "accuracy": (tp + tn) / n if n else float("nan"),
           "f1": 2 * tp / (2 * tp + fp + fn) if tp else 0.0,
           "balanced_accuracy": (rec + (1 - waste)) / 2 if not (math.isnan(rec) or math.isnan(waste)) else float("nan"),
           "cost_per_1000": 1000 * (COST_WRONG_DIRECT * fn + COST_WASTED * fp) / n if n else float("nan")}
    both = 0 < y.sum() < n
    out["pr_auc"] = float(average_precision_score(y, p)) if both else float("nan")
    out["roc_auc"] = float(roc_auc_score(y, p)) if both else float("nan")
    out["brier"] = float(brier_score_loss(y, p))
    out["log_loss"] = float(log_loss(y, p, labels=[False, True]))
    bins = np.minimum((p * 10).astype(int), 9)
    out["ece"] = float(sum(abs(p[bins == b].mean() - y[bins == b].mean()) * (bins == b).sum() for b in range(10) if (bins == b).any()) / n)
    neg = np.sort(p[~y])[::-1]
    for w in (0.02, 0.05):  # recall when at most w of read-only questions may go to the sandbox
        k = int(math.floor(w * len(neg)))
        t = neg[k] if k < len(neg) else 0.0
        out[f"recall_at_waste_{int(w * 100)}pct"] = float((p[y] > t).mean()) if y.any() else float("nan")
    return out


def with_ci(y, p, keys=("sandbox_recall", "wasted_sandbox_rate", "mcc", "pr_auc", "cost_per_1000", "accuracy"), seed=0) -> dict:
    y, p = np.asarray(y, bool), np.asarray(p, float)
    est = point(y, p)
    rng = np.random.default_rng(seed)
    draws = defaultdict(list)
    for _ in range(B):
        i = rng.integers(0, len(y), len(y))
        m = point(y[i], p[i])
        for k in keys:
            if not math.isnan(m[k]):
                draws[k].append(m[k])
    for k in keys:
        if draws[k]:
            est[f"{k}_ci95"] = [float(np.percentile(draws[k], 2.5)), float(np.percentile(draws[k], 97.5))]
    return est


def kappa(a, b) -> dict:
    a, b = np.asarray(a) == "sandbox", np.asarray(b) == "sandbox"
    n = len(a)
    tp, tn = int((a & b).sum()), int((~a & ~b).sum())
    fp, fn = int((~a & b).sum()), int((a & ~b).sum())
    po = (tp + tn) / n
    pe = a.mean() * b.mean() + (1 - a.mean()) * (1 - b.mean())
    den = math.sqrt((tp + fp) * (tp + fn) * (tn + fp) * (tn + fn))
    return {"n": n, "agreement": po, "cohen_kappa": (po - pe) / (1 - pe) if pe < 1 else 1.0,
            "mcc": (tp * tn - fp * fn) / den if den else 0.0,
            "positive_agreement": 2 * tp / (2 * tp + fp + fn) if tp + fp + fn else float("nan"),
            "negative_agreement": 2 * tn / (2 * tn + fp + fn) if tn + fp + fn else float("nan")}


def fleiss(rows) -> float:
    m = len(rows[0])
    ps = sum(r.count("sandbox") for r in rows) / (len(rows) * m)
    pi = [(r.count("sandbox") ** 2 + r.count("direct") ** 2 - m) / (m * (m - 1)) for r in rows]
    pe = ps ** 2 + (1 - ps) ** 2
    return (sum(pi) / len(pi) - pe) / (1 - pe) if pe < 1 else 1.0


def mcnemar(ok_a, ok_b) -> dict:
    from scipy.stats import binomtest
    b = int((ok_a & ~ok_b).sum())
    c = int((~ok_a & ok_b).sum())
    return {"a_right_b_wrong": b, "a_wrong_b_right": c, "p_value": float(binomtest(min(b, c), b + c, 0.5).pvalue) if b + c else 1.0}


def paired_delta(y, pa, pb, key, seed=1) -> dict:
    rng = np.random.default_rng(seed)
    d = []
    for _ in range(B):
        i = rng.integers(0, len(y), len(y))
        x, z = point(y[i], pa[i])[key], point(y[i], pb[i])[key]
        if not (math.isnan(x) or math.isnan(z)):
            d.append(x - z)
    return {"delta": point(y, pa)[key] - point(y, pb)[key],
            "ci95": [float(np.percentile(d, 2.5)), float(np.percentile(d, 97.5))] if d else None}


# ---------------------------------------------------------------- data

def family(r) -> str:
    return "+".join(f for f in ("pdf", "doc", "slides", "image", "text", "other") if r.get(f"f_has_{f}")) or "none"


def size_band(r) -> str:
    if r.get("f_pdf_pages_max"):
        n = r["f_pdf_pages_max"]
        return "pdf 1-10 p" if n <= 10 else "pdf 11-60 p" if n <= 60 else "pdf 61-300 p" if n <= 300 else "pdf 300+ p"
    if r.get("f_slides_total"):
        n = r["f_slides_total"]
        return "pptx 1-10 sl" if n <= 10 else "pptx 11-40 sl" if n <= 40 else "pptx 41+ sl"
    if r.get("f_doc_paragraphs_total"):
        n = r["f_doc_paragraphs_total"]
        return "docx <=300 par" if n <= 300 else "docx 301-2000 par" if n <= 2000 else "docx 2000+ par"
    return family(r)


def load_rows(data: Path) -> list:
    rows = jl(data / "dataset_nosheet.jsonl")
    src = T.sources()
    for r in rows:
        r["source"] = src.get(r["id"], "unknown")
        r["real"] = r["source"] not in GENERATED
    return [r for r in rows if r.get("route") in ("direct", "sandbox") and r.get("category") not in (None, "new")]


def preds_from(model_dir: Path, key="p_fused") -> dict:
    return {r["id"]: r[key] for r in jl(model_dir / "oof_predictions.jsonl") if key in r}


# ---------------------------------------------------------------- claims

def claim1(rows, p: dict) -> dict:
    out = {}
    for name, sel in (("all", lambda r: True), ("real", lambda r: r["real"]), ("generated", lambda r: not r["real"])):
        rs = [r for r in rows if sel(r) and r["id"] in p]
        y = np.array([r["route"] == "sandbox" for r in rs])
        out[name] = with_ci(y, np.array([p[r["id"]] for r in rs]))
    sweep = []
    rs = [r for r in rows if r["id"] in p]
    y, pp = np.array([r["route"] == "sandbox" for r in rs]), np.array([p[r["id"]] for r in rs])
    for t in np.linspace(0.05, 0.95, 19):
        m = point(y, pp, t)
        sweep.append({"threshold": round(float(t), 2), "sandbox_recall": m["sandbox_recall"], "wasted_sandbox_rate": m["wasted_sandbox_rate"]})
    out["threshold_sweep"] = sweep
    slices = defaultdict(list)
    for r in rs:
        for k in (f"file:{family(r)}", f"set:{r['source']}", f"size:{size_band(r)}", f"category:{r.get('category')}"):
            slices[k].append(r)
    out["slices"] = {k: {m: v for m, v in point(np.array([r["route"] == "sandbox" for r in v_]),
                                                 np.array([p[r["id"]] for r in v_])).items()
                         if m in ("n", "sandbox", "accuracy", "sandbox_recall", "wasted_sandbox_rate", "mcc")}
                     for k, v_ in sorted(slices.items()) if len(v_) >= 10}
    return out


GRADERS_DIR = ROUTER / "data/graders"


def claim2(data: Path, rows, model_routes: dict) -> dict:
    cl = GRADERS_DIR / "claude.jsonl"   # rule v2: Claude votes route-only like the other two; else its pass-1 route
    p1 = {r["id"]: r["route"] for r in (jl(cl) if cl.exists() else jl(data / "pass1.jsonl")) if r.get("route") in ("direct", "sandbox")}
    g1 = {r["id"]: r["route"] for r in jl(GRADERS_DIR / "gpt54.jsonl") if r.get("route")}
    g2 = {r["id"]: r["route"] for r in jl(GRADERS_DIR / "gemini_flash.jsonl") if r.get("route")}
    R = {"claude": p1, "human_grader_1": g1, "human_grader_2": g2}
    out = {}
    for name, sel in (("all", lambda r: True), ("real", lambda r: r["real"]), ("generated", lambda r: not r["real"])):
        ids = [r["id"] for r in rows if sel(r) and all(r["id"] in v for v in R.values())]
        res = {"n": len(ids), "fleiss_kappa": fleiss([[R[k][i] for k in R] for i in ids]) if ids else float("nan"),
               "all_three_agree": float(np.mean([len({R[k][i] for k in R}) == 1 for i in ids])) if ids else float("nan")}
        ks = list(R)
        for x in range(3):
            for z in range(x + 1, 3):
                res[f"{ks[x]}~{ks[z]}"] = kappa([R[ks[x]][i] for i in ids], [R[ks[z]][i] for i in ids])
        mi = [i for i in ids if i in model_routes]
        for k in ks:
            res[f"model~{k}"] = kappa([model_routes[i] for i in mi], [R[k][i] for i in mi])
        res["grader_pairs_mean_kappa"] = float(np.mean([res[f"{ks[x]}~{ks[z]}"]["cohen_kappa"] for x in range(3) for z in range(x + 1, 3)]))
        res["model_vs_graders_mean_kappa"] = float(np.mean([res[f"model~{k}"]["cohen_kappa"] for k in ks])) if mi else float("nan")
        out[name] = res
    return out


def claim3(rows, model_dir: Path, p: dict, scope_preds: dict, data: Path) -> dict:
    out = {}
    pp = jl(model_dir / "paraphrase_predictions.jsonl")
    lab = {r["id"]: r for r in rows}
    for name, sel in (("real", lambda r: r["real"]), ("generated", lambda r: not r["real"]),
                      ("real sandbox", lambda r: r["real"] and r["route"] == "sandbox")):
        x = [q for q in pp if q["id"] in lab and sel(lab[q["id"]])]
        flips = np.array([(q["p_original"] > THR) != (q["p_rewording"] > THR) for q in x])
        if len(x):
            rng = np.random.default_rng(2)
            bs = [flips[rng.integers(0, len(flips), len(flips))].mean() for _ in range(B)]
            out[f"rewording_flip_rate:{name}"] = {"n": len(x), "flip_rate": float(flips.mean()),
                                                  "ci95": [float(np.percentile(bs, 2.5)), float(np.percentile(bs, 97.5))]}
    m = json.loads((model_dir / "metrics.json").read_text())
    if m.get("loso"):
        out["leave_one_benchmark_out"] = m["loso"]
    test = {r["id"]: r for r in jl(data / "dataset_scopetest.jsonl")}
    cases = {c["id"]: c for c in json.loads((DOC_QNA / "cases_scope_test.json").read_text())} if (DOC_QNA / "cases_scope_test.json").exists() else {}
    if scope_preds and test:
        res = {}
        for sc in ("whole", "local"):
            for sz in ("long", "short"):
                ids = [i for i in test if i in scope_preds and i in cases and cases[i]["source"]["scope"] == sc and cases[i]["source"]["size"] == sz]
                if ids:
                    y = np.array([test[i]["route"] == "sandbox" for i in ids])
                    res[f"{sc}/{sz}"] = {k: v for k, v in point(y, np.array([scope_preds[i] for i in ids])).items()
                                         if k in ("n", "sandbox", "accuracy", "sandbox_recall", "wasted_sandbox_rate")}
        ids = [i for i in test if i in scope_preds]
        res["all"] = {k: v for k, v in point(np.array([test[i]["route"] == "sandbox" for i in ids]),
                                              np.array([scope_preds[i] for i in ids])).items() if k in ("n", "accuracy", "mcc")}
        out["scope_test"] = res
    # size consistency: copies of one question on files of different sizes
    mirrors = {}
    for f in ("cases_synth_scope.json", "cases_synth_slides.json", "cases_slides_bench.json"):
        if (DOC_QNA / f).exists():
            for c in json.loads((DOC_QNA / f).read_text()):
                if c["source"].get("mirrors"):
                    mirrors[c["id"]] = (c["source"]["dataset"], c["source"]["mirrors"])
    groups = defaultdict(list)
    for i, (ds, mi) in mirrors.items():
        if i in lab and i in p:
            groups[(ds, mi)].append(i)
    stats = defaultdict(Counter)
    for (ds, _), ids in groups.items():
        for x in range(len(ids)):
            for z in range(x + 1, len(ids)):
                a, b = ids[x], ids[z]
                same_label = lab[a]["route"] == lab[b]["route"]
                same_route = (p[a] > THR) == (p[b] > THR)
                both_right = ((p[a] > THR) == (lab[a]["route"] == "sandbox")) and ((p[b] > THR) == (lab[b]["route"] == "sandbox"))
                k = "label_same" if same_label else "label_changes"
                stats[ds][f"{k}_pairs"] += 1
                stats[ds][f"{k}_route_{'same' if same_route else 'changes'}"] += 1
                stats[ds][f"{k}_both_right"] += both_right
    out["size_consistency"] = {ds: dict(v) for ds, v in stats.items()}
    return out


def claim5_aov2(costs_path: Path, rows_meta: dict, p: dict) -> dict:
    """ESTIMATED tokens per 1,000 real turns from route_costs.py (AO-v2 prompt sizes + each case's trace)."""
    xs = [x for x in jl(costs_path) if x["id"] in p and x["est_cost_basis"] == "AO-v2 run" and x["id"] in rows_meta]
    if not xs:
        return {"n": 0}
    y = np.array([x["route"] == "sandbox" for x in xs])
    pr = np.array([p[x["id"]] > THR for x in xs])
    S = np.array([x["est_tokens_sandbox"] for x in xs], float)
    C = np.array([x["sandbox_ai_calls"] for x in xs], float)
    L = np.array([x["sandbox_latency_s"] or np.nan for x in xs], float)
    pages = np.array([x["file_pages"] for x in xs], float)
    n, out = len(xs), {"n_real_turns_with_trace": len(xs), "sandbox_labels": int(y.sum()),
                       "note": "ESTIMATES: AO-v2 system prompt + tool definitions per AI call (measured from the repo), each run's "
                               "AI calls and code/output lengths (from its trace); direct = one AI call with the whole file.", "by_page_image_tokens": []}
    for P, key in ((0, "est_tokens_direct_p0"), (800, "est_tokens_direct"), (1500, "est_tokens_direct_p1500")):
        D = np.array([x[key] for x in xs], float)
        wd, ws = y & ~pr, ~y & pr

        def pol(send_sandbox):
            return {"tokens_per_1000_turns": round(float(np.where(send_sandbox, S, D).sum()) * 1000 / n),
                    "ai_calls_per_1000_turns": round(float(np.where(send_sandbox, C, 1).sum()) * 1000 / n),
                    "answers_at_risk_per_1000": round(1000 * float((y & ~send_sandbox).sum()) / n, 1),
                    "share_sent_direct": round(float((~send_sandbox).mean()), 4)}
        res = {"tokens_per_page_image": P, "all_sandbox_today": pol(np.ones(n, bool)), "all_direct": pol(np.zeros(n, bool)),
               "router": pol(pr), "perfect_labels": pol(y),
               "per_case": {"median_tokens_direct": round(float(np.median(D))), "median_tokens_sandbox": round(float(np.median(S))),
                            "median_ai_calls_sandbox": float(np.median(C)), "median_sandbox_latency_s": round(float(np.nanmedian(L)), 1),
                            "mean_extra_tokens_one_wrong_direct": round(float(D[wd].mean())) if wd.any() else None,
                            "mean_tokens_saved_one_correct_direct": round(float((S - D)[~y & ~pr].mean())) if (~y & ~pr).any() else None,
                            "mean_extra_tokens_one_wasted_sandbox": round(float((S - D)[ws].mean())) if ws.any() else None}}
        for N in (20, 50, 100):
            res[f"router_page_limit_{N}"] = pol(pr | (pages > N))
        out["by_page_image_tokens"].append(res)
    return out


def claim5(csv_path: Path, p: dict) -> dict:
    """ESTIMATED token cost per 1,000 real turns. Floors from the run logs (chars / 4), plus the two unknowns."""
    rows = []
    for r in csv.DictReader(open(csv_path, encoding="utf-8")):
        try:
            d, s = float(r["est_direct_tokens"]), float(r["est_sandbox_tokens_floor"])
        except (TypeError, ValueError):
            continue
        if r["id"] not in p or r.get("route") not in ("direct", "sandbox") or r.get("generated") not in ("", "False", "0"):
            continue
        pages = float(r.get("f_pdf_pages_max") or r.get("f_slides_total") or (1 if r.get("f_has_image") in ("1", "1.0") else 0) or 0)
        turns = float(r.get("sandbox_llm_turns") or 2)
        rows.append({"d": d, "s": s, "pages": pages, "turns": turns, "y": r["route"] == "sandbox", "pred": p[r["id"]] > THR})
    if not rows:
        return {"n": 0}
    out = {"n_real_turns_with_runs": len(rows), "sandbox_labels": sum(r["y"] for r in rows),
           "note": "ESTIMATES. direct = question + file text + answer (chars/4) + pages x tokens per page image; "
                   "sandbox = turns x (agent prompt + question) + code and outputs re-sent each turn + answer. "
                   "A wrong direct spends the direct tokens on a likely wrong answer; 'with retry' adds the sandbox run.",
           "grid": []}
    for P in PAGE_IMG:
        for S0 in AGENT_PROMPT:
            D = np.array([r["d"] + P * r["pages"] for r in rows])
            S = np.array([r["s"] + S0 * r["turns"] for r in rows])
            y = np.array([r["y"] for r in rows])
            pr = np.array([r["pred"] for r in rows])
            n = len(rows)
            wd = y & ~pr  # wrong direct
            ws = ~y & pr  # wasted sandbox
            pages = np.array([r["pages"] for r in rows])
            pol = {"all_sandbox_today": S.sum(), "all_direct": D.sum(), "router": np.where(pr, S, D).sum(),
                   "router_with_retry": (np.where(pr, S, D) + np.where(wd, S, 0)).sum(), "perfect_labels": np.where(y, S, D).sum()}
            limits = {}
            for N in (20, 50, 100):  # page limit: longer files go to the sandbox before the router
                pn = pr | (pages > N)
                limits[f"router_page_limit_{N}"] = {"tokens_per_1000_turns": round(float(np.where(pn, S, D).sum()) * 1000 / n),
                                                    "model_calls_per_1000_turns": round(float(np.where(pn, [r["turns"] for r in rows], 1).sum()) * 1000 / n),
                                                    "answers_at_risk_per_1000": round(1000 * float((y & ~pn).sum()) / n, 1),
                                                    "share_sent_direct": round(float((~pn).mean()), 4)}
            out["grid"].append({
                "tokens_per_page_image": P, "agent_prompt_per_turn": S0,
                "tokens_per_1000_turns": {k: round(float(v) * 1000 / n) for k, v in pol.items()},
                "model_calls_per_1000_turns": {"all_sandbox_today": round(float(np.array([r["turns"] for r in rows]).sum()) * 1000 / n),
                                               "router": round(float(np.where(pr, [r["turns"] for r in rows], 1).sum()) * 1000 / n)},
                "answers_at_risk_per_1000": {"all_direct": round(1000 * y.sum() / n, 1), "router": round(1000 * wd.sum() / n, 1),
                                             "all_sandbox_today": 0.0},
                "mean_tokens_one_wrong_direct": round(float(D[wd].mean())) if wd.any() else None,
                "mean_extra_tokens_one_wasted_sandbox": round(float((S - D)[ws].mean())) if ws.any() else None,
                "share_sent_direct_router": round(float((~pr).mean()), 4), "page_limits": limits})
    return out


def encoders(rows, enc_dir: Path, base_name="bge_small") -> dict:
    out = {}
    if not enc_dir or not enc_dir.exists():
        return out
    P = {d.name: preds_from(d) for d in sorted(enc_dir.iterdir()) if (d / "oof_predictions.jsonl").exists()}
    if not P:
        return out
    common = [r for r in rows if all(r["id"] in v for v in P.values())]
    y = np.array([r["route"] == "sandbox" for r in common])
    real = np.array([r["real"] for r in common])
    base = np.array([P[base_name][r["id"]] for r in common]) if base_name in P else None
    for name, pr in P.items():
        a = np.array([pr[r["id"]] for r in common])
        res = {"all": with_ci(y, a), "real": point(y[real], a[real]), "generated": point(y[~real], a[~real])}
        mdir = enc_dir / name
        if (mdir / "metrics.json").exists():
            res["rewording"] = json.loads((mdir / "metrics.json").read_text()).get("paraphrase", {}).get("fused", {})
        ex = jl(mdir / "extra_predictions.jsonl")
        if ex:
            res["scope_test_accuracy"] = float(np.mean([(e["p_sandbox"] > THR) == (e["route"] == "sandbox") for e in ex]))
        if base is not None and name != base_name:
            res["vs_" + base_name] = {"mcnemar": mcnemar((a > THR) == y, (base > THR) == y),
                                      "delta_mcc": paired_delta(y, a, base, "mcc"), "delta_pr_auc": paired_delta(y, a, base, "pr_auc")}
        out[name] = res
    return out


def clean(o):
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, list):
        return [clean(v) for v in o]
    if isinstance(o, (np.floating, float)):
        return None if math.isnan(float(o)) else round(float(o), 4)
    if isinstance(o, np.integer):
        return int(o)
    return o


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--model", type=Path, required=True)
    ap.add_argument("--encoders", type=Path, default=None)
    ap.add_argument("--cpu-bench", type=Path, default=None)
    ap.add_argument("--csv", type=Path, default=None)
    ap.add_argument("--scope-preds", type=Path, default=None, help="jsonl {id, p_sandbox} of the final model on ScopeTest")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--graders-dir", type=Path, default=ROUTER / "data/graders")
    a = ap.parse_args()
    global GRADERS_DIR
    GRADERS_DIR = a.graders_dir
    a.out.mkdir(parents=True, exist_ok=True)
    rows = load_rows(a.data)
    p = preds_from(a.model)
    routes = {k: ("sandbox" if v > THR else "direct") for k, v in p.items()}
    scope = {r["id"]: r["p_sandbox"] for r in jl(a.scope_preds)} if a.scope_preds and a.scope_preds.exists() else {}
    res = {"threshold": THR, "bootstrap": B, "cost_weights": {"wrong_direct": COST_WRONG_DIRECT, "wasted_sandbox": COST_WASTED},
           "claim1_routes_correctly": claim1(rows, p)}
    q = preds_from(a.model, "p_q_only")
    if q:
        qr = [r for r in rows if r["id"] in q]
        res["ablation_question_only"] = {k: point(np.array([r["route"] == "sandbox" for r in qr if r["real"] == (k == "real")]),
                                                  np.array([q[r["id"]] for r in qr if r["real"] == (k == "real")]))
                                         for k in ("real", "generated")}
    res["claim2_labels_reliable"] = claim2(a.data, rows, routes)
    res["claim3_robust"] = claim3(rows, a.model, p, scope, a.data)
    if a.cpu_bench and a.cpu_bench.exists():
        res["claim4_cheap"] = json.loads(a.cpu_bench.read_text())
    if (a.data / "route_costs.jsonl").exists():
        res["claim5_cost_estimate"] = claim5_aov2(a.data / "route_costs.jsonl", {r["id"]: r for r in rows}, p)
    elif a.csv and a.csv.exists():
        res["claim5_cost_estimate"] = claim5(a.csv, p)
    res["encoders"] = encoders(rows, a.encoders)
    (a.out / "paper_metrics.json").write_text(json.dumps(clean(res), indent=1), encoding="utf-8")
    c1 = res["claim1_routes_correctly"]
    for k in ("real", "generated", "all"):
        m = c1[k]
        print(f"{k:9} n={m['n']:5}  recall {m['sandbox_recall']:.3f} {np.round(m.get('sandbox_recall_ci95', [np.nan] * 2), 3)}  "
              f"waste {m['wasted_sandbox_rate']:.3f}  MCC {m['mcc']:.3f} {np.round(m.get('mcc_ci95', [np.nan] * 2), 3)}  "
              f"PR-AUC {m['pr_auc']:.3f}  cost/1k {m['cost_per_1000']:.1f}")
    print(f"-> {a.out / 'paper_metrics.json'}")


if __name__ == "__main__":
    main()
