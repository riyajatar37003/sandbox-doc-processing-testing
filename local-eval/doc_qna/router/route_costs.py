"""Per-case ESTIMATED tokens on each route, built from what AO-v2 actually sends and what each run actually did.

Fixed part of every AI call (measured from the AO-v2 repo, data/aov2_prompt_sizes.json): the DARE system prompt +
the core tool definitions, ~37.5k tokens with the sandbox on, ~32.7k with it off (chars / 4).

Sandbox path (real questions: from the case's AO-v2 trace, debug/<id>.trace):
    for every AI call k:  fixed + question + history before call k
    history = every earlier code run's code + stdout + stderr (as logged: command_length, stdout_len, stderr_len)
    output  = the code written + the final answer
    Also measured: AI calls, code runs, and the run's wall-clock latency.
Direct path (every question, one AI call): fixed (sandbox off) + question + the file (text chars / 4 + tokens per
    page image x pages: PDF pages, pptx slides, 1 per image; Word files are sent as text) + answer.
Questions without a trace (generated): the sandbox side uses the median AI calls and the average code / output tokens
    per code run of real runs with the same label (est basis "average of AO-v2 runs").
Not included: a loaded skill file (read-pdf SKILL.md is ~26k tokens and would be re-sent on every later call), the
    per-turn dynamic context, and prompt-cache discounts (all tokens are counted at full price).

    python route_costs.py --data data/combined_v6o      # -> data/combined_v6o/route_costs.jsonl + route_costs_summary.json
"""

from __future__ import annotations

import argparse
import glob
import json
import re
import statistics
from collections import defaultdict
from pathlib import Path

ROUTER = Path(__file__).resolve().parent
DOC_QNA = ROUTER.parent
CPT = 4
PAGE_IMG = (0, 800, 1500)
SKILL_NOTE_TOKENS = 26410


def jl(p):
    p = Path(p)
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []


def parse_trace(path: Path) -> dict:
    """Ordered AI calls and code runs from one trace file."""
    events, cur = [], None
    for line in open(path, errors="replace"):
        m = re.match(r"\s+(\d+)ms\s+\+\d+\s+\w+\s+\w+\s+(.*)", line)
        if m:
            cur = {"ms": int(m.group(1)), "msg": m.group(2).strip(), "kv": {}}
            events.append(cur)
        elif cur is not None:
            cur["kv"].update(dict(re.findall(r"(\w+)=(\S+)", line)))
    calls, steps, hist, inputs = 0, [], 0, []
    pending = None
    for e in events:
        if "LLM call - started" in e["msg"]:
            calls += 1
            inputs.append(hist)
        elif "Executing bash command" in e["msg"]:
            pending = int(e["kv"].get("command_length", 0) or 0)
        elif "Bash command completed" in e["msg"]:
            out = int(e["kv"].get("stdout_len", 0) or 0) + int(e["kv"].get("stderr_len", 0) or 0)
            code = pending or 0
            steps.append((code, out))
            hist += code + out
            pending = None
    return {"ai_calls": calls, "code_runs": len(steps), "code_chars": sum(c for c, _ in steps),
            "output_chars": sum(o for _, o in steps), "history_chars_per_call": inputs,
            "elapsed_ms": events[-1]["ms"] if events else None}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", type=Path, required=True)
    a = ap.parse_args()
    sizes = json.loads((ROUTER / "data/aov2_prompt_sizes.json").read_text())
    F_S, F_D = sizes["sandbox_path"]["fixed_tokens_per_call"], sizes["direct_path"]["fixed_tokens_per_call"]
    rows = jl(a.data / "dataset_final.jsonl") or jl(a.data / "dataset_consistent.jsonl")
    runs = {}
    for f in sorted(glob.glob(str(ROUTER / "runs/pdfbench_small/pdf/withskills/*/metadata_dump.json"))):
        for c in json.load(open(f))["cases"]:
            runs[c["id"]] = c
    traces = {Path(p).stem: Path(p) for p in glob.glob(str(DOC_QNA / "debug/*.trace"))}
    per = {}
    for r in rows:
        t = traces.get(r["id"])
        if t:
            per[r["id"]] = parse_trace(t)
    # averages of real runs, per label: for questions without a trace
    ref = defaultdict(list)
    for r in rows:
        x = per.get(r["id"])
        if x and x["ai_calls"]:
            ref[r["route"]].append(x)
    avg = {}
    for lab, xs in ref.items():
        runs_ = sum(x["code_runs"] for x in xs)
        avg[lab] = {"ai_calls": statistics.median(x["ai_calls"] for x in xs), "code_runs": statistics.median(x["code_runs"] for x in xs),
                    "code_tokens_per_run": round(sum(x["code_chars"] for x in xs) / max(1, runs_) / CPT),
                    "output_tokens_per_run": round(sum(x["output_chars"] for x in xs) / max(1, runs_) / CPT), "n_runs": len(xs)}
    out = []
    for r in rows:
        i = r["id"]
        q = len(r.get("question") or "") / CPT
        ans = len((runs.get(i) or {}).get("final_answer") or "") / CPT or 150
        pages = r.get("f_pdf_pages_max") or r.get("f_slides_total") or (1 if r.get("f_has_image") else 0) or 0
        text = (r.get("f_est_text_chars_total") or 0) / CPT
        direct = {f"p{P}": round(F_D + q + text + P * pages + ans) for P in PAGE_IMG}
        x = per.get(i)
        if x and x["ai_calls"]:
            s_in = sum(F_S + q + h / CPT for h in x["history_chars_per_call"])
            s_out = x["code_chars"] / CPT + ans
            basis, calls, code_runs = "AO-v2 run", x["ai_calls"], x["code_runs"]
            lat = (runs.get(i) or {}).get("latency_s") or (x["elapsed_ms"] / 1000 if x["elapsed_ms"] else None)
        else:
            g = avg.get(r.get("route")) or avg.get("direct")
            if not g:
                continue
            calls, code_runs = g["ai_calls"], g["code_runs"]
            per_run = g["code_tokens_per_run"] + g["output_tokens_per_run"]
            # call k sees the code runs done before it; spread the runs evenly over the calls after the first
            hist = sum(min(k, code_runs) * per_run for k in range(int(calls)))
            s_in = calls * (F_S + q) + hist
            s_out = code_runs * g["code_tokens_per_run"] + ans
            basis, lat = "average of AO-v2 runs", None
        out.append({"id": i, "route": r.get("route"), "est_cost_basis": basis,
                    "est_tokens_direct": direct["p800"], "est_tokens_direct_p0": direct["p0"], "est_tokens_direct_p1500": direct["p1500"],
                    "est_tokens_sandbox": round(s_in + s_out), "est_tokens_sandbox_input": round(s_in), "est_tokens_sandbox_output": round(s_out),
                    "sandbox_ai_calls": calls, "sandbox_code_runs": code_runs, "sandbox_latency_s": lat, "file_pages": pages})
    (a.data / "route_costs.jsonl").write_text("".join(json.dumps(o) + "\n" for o in out), encoding="utf-8")
    summ = {"aov2": sizes["source"], "fixed_tokens_per_call": {"sandbox": F_S, "direct": F_D},
            "skill_file_not_counted_tokens": SKILL_NOTE_TOKENS, "averages_of_real_runs": avg,
            "cases": len(out), "from_runs": sum(o["est_cost_basis"] == "AO-v2 run" for o in out)}
    (a.data / "route_costs_summary.json").write_text(json.dumps(summ, indent=1), encoding="utf-8")
    print(json.dumps(summ, indent=1))


if __name__ == "__main__":
    main()
