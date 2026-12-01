"""Cost view of the held-out-997 routers (reviewer backup, not in the paper).

For design C and the five non-neural routers trained without the 997 Internal + benchmark questions
(models/holdout997/c_base, classic_base), count code questions sent direct, unneeded sandbox runs, AI calls and tokens
on the 997, with the paper's cost model (scripts/report/cost_per_question.py: 35k fixed tokens per call, per-question
estimates from route_costs.jsonl). Two operating points: each model's threshold 1/3, and each non-neural threshold
moved until it catches as many code questions as C. The paper's out-of-fold router is included as a check against
Table 5 (138k average, 72k typical, 1.27 calls, 17 code questions direct).

    python3 scripts/report/cost_by_model_holdout997.py   -> models/holdout997/cost_by_model.json
"""

import json
import statistics as st
from pathlib import Path

ROUTER = Path(__file__).resolve().parents[2]
FIXED = 35_000
T = 1 / 3
jl = lambda p: [json.loads(l) for l in Path(p).read_text().splitlines() if l.strip()]  # noqa: E731

sizes = json.loads((ROUTER / "data/aov2_prompt_sizes.json").read_text())
F_S, F_D = sizes["sandbox_path"]["fixed_tokens_per_call"], sizes["direct_path"]["fixed_tokens_per_call"]
oof = {r["id"]: r for r in jl(ROUTER / "models/combined_v7_C/oof_predictions.jsonl")}
rows = []
for r in jl(ROUTER / "data/combined_v7/route_costs.jsonl"):
    if r["est_cost_basis"] != "AO-v2 run" or r["id"] not in oof or not r.get("sandbox_ai_calls"):
        continue
    calls = r["sandbox_ai_calls"]
    rows.append({"id": r["id"], "label": oof[r["id"]]["route"], "p_oof": oof[r["id"]]["p_fused"],
                 "direct": r["est_tokens_direct"] - F_D + FIXED, "sandbox": r["est_tokens_sandbox"] - calls * F_S + calls * FIXED,
                 "calls": calls})

H = ROUTER / "models/holdout997"
preds = {"design C": {r["id"]: r["p_sandbox"] for r in jl(H / "c_base/holdout_predictions.jsonl")}}
for k, name in [("gbt", "gradient-boosted trees"), ("nb", "naive Bayes"), ("rf", "random forest"),
                ("lr", "logistic regression"), ("svm", "linear SVM")]:
    preds[name] = {r["id"]: r["p_sandbox"] for r in jl(H / f"classic_base/{k}_holdout_predictions.jsonl")}
for name, p in preds.items():
    assert all(x["id"] in p for x in rows), name


def policy(choose):
    tok = calls = risk = unneeded = 0
    each = []
    for x in rows:
        path = choose(x)
        tok += x[path]
        each.append(x[path])
        calls += 1 if path == "direct" else x["calls"]
        risk += path == "direct" and x["label"] == "sandbox"
        unneeded += path == "sandbox" and x["label"] == "direct"
    n = len(rows)
    return {"code_sent_direct": risk, "unneeded_sandbox_runs": unneeded, "calls_per_question": round(calls / n, 2),
            "typical_tokens": round(st.median(each)), "average_tokens": round(tok / n)}


paper = policy(lambda x: "sandbox" if x["p_oof"] > T else "direct")
assert (paper["code_sent_direct"], round(paper["average_tokens"] / 1000)) == (17, 138), paper   # Table 5
out = {"questions": len(rows), "code_questions": sum(x["label"] == "sandbox" for x in rows), "reading_questions": sum(x["label"] == "direct" for x in rows),
       "reference": {"everything to the sandbox": policy(lambda x: "sandbox"), "perfect (labels)": policy(lambda x: x["label"]),
                     "paper router, out-of-fold": paper},
       "threshold_1_3": {n: policy(lambda x, p=p: "sandbox" if p[x["id"]] > T else "direct") for n, p in preds.items()}}
caught = out["code_questions"] - out["threshold_1_3"]["design C"]["code_sent_direct"]
same = {}
for n, p in preds.items():
    if n == "design C":
        continue
    t = sorted((p[x["id"]] for x in rows if x["label"] == "sandbox"), reverse=True)[caught - 1] - 1e-9
    same[n] = {"threshold": round(t, 4), **policy(lambda x, p=p, t=t: "sandbox" if p[x["id"]] > t else "direct")}
out["same_code_caught_as_C"] = {"code_caught": caught, "models": same}
(H / "cost_by_model.json").write_text(json.dumps(out, indent=1))
print(json.dumps(out, indent=1))
