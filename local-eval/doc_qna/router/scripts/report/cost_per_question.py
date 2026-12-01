"""Approximate AI usage per question, with the same fixed instructions per AI call on both paths.

Each AI call carries the agent's fixed instructions and tool list: about FIXED tokens on either path.
  direct  = 1 call: FIXED + question + the whole file (text chars / 4 + 800 tokens per page image) + answer
  sandbox = n calls: n x FIXED + question + the code and outputs of the earlier calls (from the logged run) + answers
Per-question estimates come from route_costs.py (which used 32,655 / 37,486 fixed tokens); here both are replaced by FIXED.
Population: the trained Internal and benchmark questions that have a logged sandbox run. Router = design C (threshold 1/3).

    python scripts/report/cost_per_question.py   -> models/combined_v7_C/cost_per_question.json
"""

import json
import statistics as st
from pathlib import Path

ROUTER = Path(__file__).resolve().parents[2]
FIXED = 35_000
jl = lambda p: [json.loads(l) for l in Path(p).read_text().splitlines() if l.strip()]  # noqa: E731

sizes = json.loads((ROUTER / "data/aov2_prompt_sizes.json").read_text())
F_S, F_D = sizes["sandbox_path"]["fixed_tokens_per_call"], sizes["direct_path"]["fixed_tokens_per_call"]
oof = {r["id"]: r for r in jl(ROUTER / "models/combined_v7_C/oof_predictions.jsonl")}
rows = []
for r in jl(ROUTER / "data/combined_v7/route_costs.jsonl"):
    if r["est_cost_basis"] != "AO-v2 run" or r["id"] not in oof or not r.get("sandbox_ai_calls"):
        continue
    calls = r["sandbox_ai_calls"]
    rows.append({"id": r["id"], "label": oof[r["id"]]["route"], "router": "sandbox" if oof[r["id"]]["p_fused"] > 1 / 3 else "direct",
                 "pages": r.get("file_pages") or 0, "direct": r["est_tokens_direct"] - F_D + FIXED,
                 "sandbox": r["est_tokens_sandbox"] - calls * F_S + calls * FIXED, "calls": calls,
                 "seconds": r.get("sandbox_latency_s")})


def band(p):
    return "1-10 pages" if p <= 10 else "11-60 pages" if p <= 60 else "61-300 pages" if p <= 300 else "over 300 pages"


bands = []
for b in ("1-10 pages", "11-60 pages", "61-300 pages", "over 300 pages"):
    xs = [x for x in rows if x["pages"] and band(x["pages"]) == b]
    if xs:
        bands.append({"band": b, "n": len(xs), "direct": round(st.median(x["direct"] for x in xs)),
                      "sandbox": round(st.median(x["sandbox"] for x in xs)), "calls": round(st.median(x["calls"] for x in xs)),
                      "seconds": round(st.median(x["seconds"] for x in xs if x["seconds"]))})


def policy(choose):
    tok, calls, risk, each = 0, 0, 0, []
    for x in rows:
        path = choose(x)
        tok += x[path]
        each.append(x[path])
        calls += 1 if path == "direct" else x["calls"]
        risk += path == "direct" and x["label"] == "sandbox"
    n = len(rows)
    return {"tokens_per_question": round(tok / n), "typical_tokens_per_question": round(st.median(each)), "ai_calls_per_question": round(calls / n, 2), "code_questions_sent_direct": risk,
            "code_questions": sum(x["label"] == "sandbox" for x in rows), "questions": n,
            "share_direct": round(sum(choose(x) == "direct" for x in rows) / n, 3)}


pol = {"all_sandbox": policy(lambda x: "sandbox"), "router": policy(lambda x: x["router"]),
       "router_page_limit_100": policy(lambda x: "sandbox" if x["pages"] > 100 else x["router"]),
       "perfect": policy(lambda x: x["label"])}
ex = min((x for x in rows if x["label"] == "direct" and 15 <= x["pages"] <= 25),
         key=lambda x: abs(x["sandbox"] - st.median(y["sandbox"] for y in rows)), default=None)
out = {"fixed_tokens_per_call": FIXED, "questions": len(rows), "bands": bands, "policies": pol, "example": ex}
(ROUTER / "models/combined_v7_C/cost_per_question.json").write_text(json.dumps(out, indent=1))
print(json.dumps({"questions": len(rows), "bands": bands, "policies": pol, "example": ex}, indent=1))
