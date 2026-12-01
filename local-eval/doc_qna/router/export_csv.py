"""One CSV per case: question, files, file metadata, file features, LLM labels, route, preds."""

import csv
import json
from collections import defaultdict
import statistics
import os
import sys
from pathlib import Path

DOC_QNA = Path("/Users/riyaj.atar/Documents/offglide/sandbox-doc-processing-testing/local-eval/doc_qna")
R = DOC_QNA / "router"
WORK = sys.argv[1] if len(sys.argv) > 1 else "combined"
MODEL = sys.argv[2] if len(sys.argv) > 2 else "combined"
PREDS = (sys.argv[3] if len(sys.argv) > 3 else "gbt_l2").split(",")  # first = the one pred_correct/pred_error use
PRED = PREDS[0]
OUT = Path(os.environ["EXPORT_OUT"]) if os.environ.get("EXPORT_OUT") else R / f"data/{WORK}/all_cases.csv"
_meta = R / f"models/{MODEL}/meta.json"
THRESH = (json.loads(_meta.read_text()).get("threshold") if PRED == "fused" and _meta.exists() else None) or 1 / 3
GEN = {"SynthSandbox", "SynthDirect", "SynthSheets", "SynthSwap", "SlidesBench", "SynthSlides", "DocxBench", "SynthDocx", "SynthScope", "ScopeTest"}


def jl(p):
    p = Path(p)
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []


def short(p):
    return str(p).replace(str(DOC_QNA) + "/", "")


cases = {}
for f in ["cases.json", "cases_pdfbench_small.json", "cases_synthdoc.json", "cases_synth_sandbox.json",
          "cases_synth_direct.json", "cases_synth_sheets.json", "cases_synth_swap.json",
          "cases_slides_bench.json", "cases_synth_slides.json", "cases_docx_bench.json", "cases_synth_docx.json",
          "cases_synth_scope.json", "cases_scope_test.json"]:
    if not (DOC_QNA / f).exists():
        continue
    for c in json.loads((DOC_QNA / f).read_text(encoding="utf-8")):
        c["_case_file"] = f
        cases[c["id"]] = c

_final, _dc = R / f"data/{WORK}/dataset_final.jsonl", R / f"data/{WORK}/dataset_consistent.jsonl"
ds = {r["id"]: r for r in jl(_final if _final.exists() else _dc if _dc.exists() else R / f"data/{WORK}/dataset.jsonl")}
pass1 = {r["id"]: r for r in jl(R / "data/doc_qna_174/pass1.jsonl")}
pass1.update({r["id"]: r for r in jl(R / f"data/{WORK}/pass1.jsonl")})
recheck = {r["id"]: r for r in jl(R / "data/doc_qna_174/recheck.jsonl")}
recheck.update({r["id"]: r for r in jl(R / f"data/{WORK}/recheck.jsonl")})
excl = {r["id"]: r for r in jl(R / "data/doc_qna_174/excluded.jsonl")}
excl.update({r["id"]: r for r in jl(R / f"data/{WORK}/excluded.jsonl")})
oof = {r["id"]: r for r in jl(R / f"models/{MODEL}/oof_predictions.jsonl")}
# independent route graders (grade_routes.py): route only, same inputs and rule as Fable's pass 1
graders = {}
GDIR = R / os.environ.get("ROUTER_GRADERS", "data/graders")   # data/graders_v2 = labels under the explicit rule v2
for g in ("gpt54", "gemini_flash", "claude"):
    graders[g] = {}
    for r in jl(GDIR / f"{g}.jsonl"):
        if r.get("route"):
            graders[g][r["id"]] = r["route"]

# sandbox-path run of each case (later run folders win, like the labeler); the 174-case run is gone
runs = {}
for dump in sorted((R / "runs/pdfbench_small/pdf/withskills").glob("*/metadata_dump.json")):
    for c in json.loads(dump.read_text(encoding="utf-8"))["cases"]:
        runs[c["id"]] = c

# Token estimates (floors). chars/4 ~ tokens.
#   direct  = (question + file text layer + answer) / 4         page images not counted
#   sandbox = (T*question + sum_i (T-i)*(code_i+out_i) + sum_i code_i + answer) / 4
#             T = sandbox runs + 1 LLM turns; turn k re-sends the question and every earlier run's
#             code + output; the agent's fixed prompt (S tokens per turn) is not counted: add T*S.
CPT = 4


def est_tokens(c, d, run):
    q = len(c.get("test_query") or "")
    text = d.get("f_est_text_chars_total") or 0
    out = {}
    ans = len((run or {}).get("final_answer") or "")
    if d:
        out["est_direct_tokens"] = round((q + text + ans) / CPT)
    if run and run.get("sandbox_runs"):
        rs = run["sandbox_runs"]
        t = len(rs) + 1
        resent = sum((t - i) * (len(r.get("code") or "") + len(r.get("stdout") or "") + len(r.get("stderr") or ""))
                     for i, r in enumerate(rs, 1))
        out["sandbox_llm_turns"] = t
        out["est_sandbox_tokens_floor"] = round((t * q + resent + sum(len(r.get("code") or "") for r in rs) + ans) / CPT)
    return out
feat_cols = sorted({k for r in ds.values() for k in r if k.startswith("f_")},
                   key=lambda k: list(next(iter(ds.values()))).index(k) if k in next(iter(ds.values())) else 99)

rows = []
for cid, c in cases.items():
    d, p1, rc, ex, o = ds.get(cid, {}), pass1.get(cid, {}), recheck.get(cid, {}), excl.get(cid), oof.get(cid)
    if not d and not ex:
        continue  # not in any run that was labelled
    src = c.get("source") or {}
    files = d.get("files") or ex.get("files") if (d or ex) else None
    paths = d.get("paths") or c.get("files") or [c.get("file_path")]
    if d and o:
        status = "train"
    elif d and d.get("f_has_sheet"):
        status = "spreadsheet: routed to the sandbox by rule, not trained"
    elif d and (c.get("source") or {}).get("dataset") == "ScopeTest":
        status = "held-out test (ScopeTest): labelled, never trained on"
    elif d:
        status = "labelled, not trained (category 'new')"
    else:
        status = "excluded"
    row = {
        "id": cid,
        "status": status,
        "exclusion_reason": ex.get("why", "") if ex else "",
        "benchmark": src.get("dataset") or ("doc_qna_174/" + str(c.get("sheet", ""))),
        "domain": src.get("domain", ""),
        "question": c.get("test_query", ""),
        "gold_answer": c.get("gold_standard", ""),
        "query_type": c.get("query_type", ""),
        "answer_type": src.get("answer_type", ""),
        "unanswerable": src.get("unanswerable", ""),
        "answer_pages": json.dumps(src.get("answer_pages")) if src.get("answer_pages") else "",
        "answer_source_types": "|".join(src.get("answer_source_types") or []),
        "file_names": "|".join(files or [c.get("file_name", "")]),
        "file_paths": "|".join(short(p) for p in paths if p),
        "file_group": d.get("group", ""),
        "src_size_tier": src.get("size_tier", ""),
        "src_document_type": src.get("document_type", ""),
        "src_num_pages": src.get("num_pages", ""),
        "src_size_mb": src.get("size_mb", ""),
        "generated": src.get("dataset") in GEN,
        "gen_set": src.get("dataset") if src.get("dataset") in GEN else "",
        "gen_need": src.get("need", "") if src.get("dataset") in GEN else "",
        "gen_why": (src.get("why_code") or src.get("why_reading") or src.get("why") or "") if src.get("dataset") in GEN else "",
        "gen_mirrors": src.get("mirrors", ""),
        "sheet_rows_generated": src.get("rows", "") if src.get("dataset") in ("SynthSheets", "SynthSwap") else "",
    }
    for k in feat_cols:
        v = d.get(k)
        row[k] = "" if v is None else v
    row.update({
        "llm_route": p1.get("route", d.get("pass1_route", "")),
        "llm_reason_tag": p1.get("reason_tag", d.get("reason_tag", "")),
        "llm_reason": p1.get("reason", d.get("reason", "")),
        "llm_confidence": p1.get("confidence", d.get("confidence", "")),
        "llm_model": p1.get("model", ""),
        "need_evidence": "|".join(p1.get("evidence") or []),
        "need_operation": p1.get("operation", ""),
        "need_scope": p1.get("scope", ""),
        "need_target": p1.get("target", ""),
        "taxonomy_version": d.get("taxonomy_version", ""),
        "category": d.get("category", ""),
        "route": d.get("route", ""),
        "label_source": d.get("label_source", ""),
        "flags": "|".join(d.get("flags") or []),
        "recheck_category": rc.get("category", ""),
        "recheck_route": rc.get("route", ""),
        "recheck_why": rc.get("why", ""),
        "recheck_model": rc.get("model", ""),
        "sandbox_answer_correct": d.get("sandbox_answer_correct", ""),
    })
    row.update(est_tokens(c, d, runs.get(cid)))
    if o:
        row["pred_category_textmodel"] = o.get("predicted_category", "")
        for v in PREDS:
            pv = o.get(f"p_{v}")
            if pv is not None:
                row[f"pred_p_sandbox_{v}"] = pv
                row[f"pred_route_{v}"] = "sandbox" if pv > (0.5 if v == "gate" else THRESH) else "direct"
        p = o[f"p_{PRED}"]
        pred = "sandbox" if p > THRESH else "direct"
        row.update({
            "pred_threshold": round(THRESH, 3),
            "pred_correct": pred == d.get("route"),
            "pred_error": "" if pred == d.get("route") else ("wrong_direct" if pred == "direct" else "wasted_sandbox"),
        })
    row["claude_pass1_route"] = (pass1.get(row["id"]) or {}).get("route", "")   # Fable pass 1: one look, same inputs
    row["fable_final_route"] = d.get("fable_route", "") if d else ""                 # Fable after taxonomy + re-check
    for g, lab in graders.items():
        if lab:
            row[{"gpt54": "human_grader_1_route", "gemini_flash": "human_grader_2_route", "claude": "claude_route"}[g]] = lab.get(row["id"], "")
    rows.append(row)

# ---- estimated cost of each route, and of going the other way (ESTIMATES, chars / 4 ~ tokens)
#   direct  = est_direct_tokens + PAGE_IMG x pages (PDF pages, pptx slides, 1 per image; Word files send no page images)
#   sandbox = est_sandbox_tokens_floor + AGENT_PROMPT x turns   (run evidence); questions without a run get the
#             median floor and turns of real runs with the same label and file-size band ("estimated")
#   extra if wrong: wrong direct = the wasted direct read (the sandbox redo is what it should have cost anyway);
#                   wasted sandbox = sandbox - direct (negative = fewer tokens, but more steps and slower)
PAGE_IMG, AGENT_PROMPT = 800, 5000


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _band(r):
    for k, edges in (("f_pdf_pages_max", (10, 60, 300)), ("f_slides_total", (10, 40)), ("f_doc_paragraphs_total", (300, 2000))):
        v = _f(r.get(k))
        if v:
            return k + ":" + str(sum(v > e for e in edges))
    return "other"


_ref = defaultdict(list)
for r in rows:
    if _f(r.get("est_sandbox_tokens_floor")) is not None and r.get("route") in ("direct", "sandbox"):
        _ref[(r["route"], _band(r))].append((_f(r["est_sandbox_tokens_floor"]), _f(r.get("sandbox_llm_turns")) or 2))
        _ref[(r["route"], "*")].append(_ref[(r["route"], _band(r))][-1])
_rc = {x["id"]: x for x in jl(R / f"data/{WORK}/route_costs.jsonl")}   # route_costs.py: AO-v2 prompt sizes + traces
for r in rows:
    d0 = _f(r.get("est_direct_tokens"))
    if r["id"] in _rc:
        x = _rc[r["id"]]
        D, S, turns, basis = x["est_tokens_direct"], x["est_tokens_sandbox"], x["sandbox_ai_calls"], x["est_cost_basis"]
        r.update({"sandbox_latency_s": x.get("sandbox_latency_s") or "", "est_tokens_direct_p0": x["est_tokens_direct_p0"],
                  "est_tokens_direct_p1500": x["est_tokens_direct_p1500"]})
    elif d0 is None:
        continue
    if r["id"] in _rc:
        pass
    elif _f(r.get("est_sandbox_tokens_floor")) is not None:
        fl, turns, basis = _f(r["est_sandbox_tokens_floor"]), _f(r.get("sandbox_llm_turns")) or 2, "run"
        pages = _f(r.get("f_pdf_pages_max")) or _f(r.get("f_slides_total")) or (1.0 if _f(r.get("f_has_image")) else 0.0)
        D, S = d0 + PAGE_IMG * pages, fl + AGENT_PROMPT * turns
    else:
        ref = _ref.get((r.get("route"), _band(r))) or _ref.get((r.get("route"), "*")) or []
        if not ref:
            continue
        fl, turns, basis = statistics.median(x for x, _ in ref), statistics.median(t for _, t in ref), "estimated"
        pages = _f(r.get("f_pdf_pages_max")) or _f(r.get("f_slides_total")) or (1.0 if _f(r.get("f_has_image")) else 0.0)
        D, S = d0 + PAGE_IMG * pages, fl + AGENT_PROMPT * turns
    rule = bool(_f(r.get("f_has_sheet")))
    routed = "sandbox" if rule else r.get("pred_route_fused")
    r.update({"est_tokens_direct": round(D), "est_tokens_sandbox": round(S), "est_cost_basis": basis,
              "est_steps_direct": 1, "est_steps_sandbox": round(turns, 1)})
    if routed in ("direct", "sandbox"):
        other = "direct" if routed == "sandbox" else "sandbox"
        cost = {"direct": D, "sandbox": S}
        steps = {"direct": 1, "sandbox": turns}
        err = "" if rule else r.get("pred_error", "")
        r.update({"routed_by": "spreadsheet rule" if rule else "model",
                  "est_tokens_routed": round(cost[routed]), "est_tokens_other_way": round(cost[other]),
                  "est_steps_routed": round(steps[routed], 1), "est_steps_other_way": round(steps[other], 1),
                  "est_extra_tokens_if_wrong": round(D) if err == "wrong_direct" else round(S - D) if err == "wasted_sandbox" else 0})

cols = list(dict.fromkeys(k for r in rows for k in r))
with OUT.open("w", newline="", encoding="utf-8") as f:
    w = csv.DictWriter(f, fieldnames=cols)
    w.writeheader()
    w.writerows(rows)

from collections import Counter
print(OUT, len(rows), "rows,", len(cols), "cols")
print(Counter(r["status"] for r in rows))
print(Counter(r.get("pred_error", "") for r in rows if r["status"] == "train"))
