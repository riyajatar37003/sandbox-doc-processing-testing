"""Collect every number and example of the v7 report -> report_data_v7.json. Nothing is typed by hand.

    router/.venv/bin/python report_data_v7.py
"""

from __future__ import annotations

import json
import statistics as st
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import report_data as RD  # noqa: E402

DOC_QNA, ROUTER = RD.DOC_QNA, RD.ROUTER
WORK, MODEL = ROUTER / "data/combined_v7", ROUTER / "models/combined_v7"
RD.GEN = ("SynthSandbox", "SynthDirect", "SynthSheets", "SynthSwap", "SlidesBench", "SynthSlides", "DocxBench", "SynthDocx",
          "SynthScope", "ScopeTest")
RD.CASE_FILES = RD.CASE_FILES + [("cases_slides_bench.json", "SlidesBench"), ("cases_synth_slides.json", "SynthSlides"),
                                 ("cases_docx_bench.json", "DocxBench"), ("cases_synth_docx.json", "SynthDocx"),
                                 ("cases_synth_scope.json", "SynthScope"), ("cases_scope_test.json", "ScopeTest")]
RD.SRC = RD.source_map()
jl, SRC = RD.jl, RD.SRC
TRAINED_SETS = ["real", "SynthSandbox", "SynthDirect", "SlidesBench", "SynthSlides", "DocxBench", "SynthDocx", "SynthScope"]


def load(p):
    p = Path(p)
    return json.loads(p.read_text()) if p.exists() else None


def cases(f):
    p = DOC_QNA / f
    return {c["id"]: c for c in json.loads(p.read_text())} if p.exists() else {}


def label_table(ds) -> dict:
    out = defaultdict(Counter)
    for r in ds:
        if r.get("route") not in ("direct", "sandbox") or r.get("category") in (None, "new"):
            continue
        s = SRC.get(r["id"], "?")
        g = "spreadsheets (rule)" if r.get("f_has_sheet") else ("real" if s not in RD.GEN else s)
        out[g][r["route"]] += 1
    return {k: dict(v) for k, v in out.items()}


def new_examples(ds: dict) -> dict:
    ex = {}
    lab = lambda i: ds[i]["route"] if i in ds else None  # noqa: E731
    votes = lambda i: ds[i].get("votes", {}) if i in ds else {}  # noqa: E731
    sb = cases("cases_slides_bench.json")
    for c in sorted(sb.values(), key=lambda c: c["id"]):
        m = c["source"]["mirrors"]
        ids = [m + s for s in ("_s5", "_s20", "_s80")]
        if all(i in ds for i in ids):
            ex["slides_bench"] = {"question": c["test_query"], "gold": c.get("gold_standard"),
                                  "sizes": [{"slides": sb[i]["source"]["slides"], "route": lab(i)} for i in ids]}
            break
    ss = cases("cases_synth_slides.json")
    decks = defaultdict(list)
    for c in ss.values():
        decks[c["source"]["deck"]].append(c)
    for d, cs in sorted(decks.items()):
        if {c["source"]["size"] for c in cs} == {"full", "s5"} and len(cs) == 8 and all(c["id"] in ds for c in cs):
            q = defaultdict(dict)
            for c in cs:
                q[c["source"]["mirrors"]].update({"question": c["test_query"], "group": c["source"]["group"], "kind": c["source"]["kind"],
                                                  c["source"]["size"]: lab(c["id"]), f"slides_{c['source']['size']}": c["source"]["slides"]})
            routes = [v.get(k) for v in q.values() for k in ("full", "s5")]
            if "sandbox" in routes and "direct" in routes:
                ex["synth_slides"] = {"deck": d, "questions": list(q.values())}
                break
    db = cases("cases_docx_bench.json")
    files = {f["file"]: f for f in json.loads((ROUTER / "data/synth_office/docx_files.json").read_text())}
    for c in sorted(db.values(), key=lambda c: c["id"]):
        if c["id"] in ds and c["source"]["tier"] == "medium":
            ex["docx_bench"] = {"question": c["test_query"], "gold": str(c.get("gold_standard"))[:160], "from": c["source"]["from"],
                                "pdf_pages": c["source"]["pdf_pages"], "route": lab(c["id"]),
                                "paragraphs": ds[c["id"]].get("f_doc_paragraphs_total"), "tables": ds[c["id"]].get("f_doc_tables_total")}
            break
    sd = cases("cases_synth_docx.json")
    byf = defaultdict(list)
    for c in sd.values():
        byf[c["source"]["file"]].append(c)
    for f, cs in sorted(byf.items()):
        if len(cs) == 2 and all(c["id"] in ds for c in cs) and {lab(c["id"]) for c in cs} == {"direct", "sandbox"}:
            ex["synth_docx"] = {"tier": cs[0]["source"]["tier"], "paragraphs": ds[cs[0]["id"]].get("f_doc_paragraphs_total"),
                                "questions": [{"question": c["test_query"], "group": c["source"]["group"], "kind": c["source"]["kind"],
                                               "route": lab(c["id"])} for c in cs]}
            break
    sc = cases("cases_synth_scope.json")
    byp = defaultdict(list)
    for c in sc.values():
        byp[c["id"].split("_q")[0]].append(c)
    for k, cs in sorted(byp.items()):
        qs = defaultdict(dict)
        for c in cs:
            qs[c["source"]["mirrors"]].update({"question": c["test_query"], "scope": c["source"]["scope"], "object": c["source"]["object"],
                                               c["source"]["size"]: lab(c["id"]), f"pages_{c['source']['size']}": c["source"]["pages"]})
        good = [v for v in qs.values() if v.get("long") and v.get("short")]
        if any(v["scope"] == "whole" and v["long"] == "sandbox" and v["short"] == "direct" for v in good) and len(good) >= 4:
            ex["synth_scope"] = {"questions": good[:6]}
            break
    # a few example questions for the label table: 3 with split votes, 2 all-direct, 3 all-sandbox, each from a different set
    voted = sorted((r for r in ds.values() if len(r.get("votes") or {}) == 3 and r.get("route") in ("direct", "sandbox")),
                   key=lambda r: r["id"])
    rows = []
    for kind, k in (("split", 3), ("direct", 2), ("sandbox", 3)):
        used = set()
        for r in voted:
            same = len(set(r["votes"].values())) == 1
            fits = not same if kind == "split" else same and r["route"] == kind
            s_ = SRC.get(r["id"], "?")
            if fits and s_ not in used and len(used) < k:
                used.add(s_)
                rows.append({"n": len(rows) + 1, "source": s_, "votes": r["votes"], "final": r["route"],
                             "question": "(internal question, text withheld)" if s_ == "doc_qna_174" else r.get("question", "")})
    ex["label_examples"] = rows
    return ex


def costs() -> dict:
    rows = [r for r in jl(WORK / "route_costs.jsonl") if r["est_cost_basis"] == "AO-v2 run"]
    bands = []
    for lo, hi, name in ((1, 10, "1–10 pages"), (11, 60, "11–60"), (61, 300, "61–300"), (301, 10 ** 9, "300+")):
        x = [r for r in rows if lo <= (r["file_pages"] or 0) <= hi]
        if x:
            bands.append({"band": name, "n": len(x), "direct": st.median(r["est_tokens_direct"] for r in x),
                          "sandbox": st.median(r["est_tokens_sandbox"] for r in x),
                          "calls": st.median(r["sandbox_ai_calls"] for r in x),
                          "latency": st.median([r["sandbox_latency_s"] for r in x if r["sandbox_latency_s"]] or [0])})
    ex = next((r for r in rows if r["route"] == "direct" and 15 <= (r["file_pages"] or 0) <= 30 and r["sandbox_ai_calls"] >= 4), None)
    return {"bands": bands, "example": ex, "n": len(rows), "summary": load(WORK / "route_costs_summary.json"),
            "share_direct_cheaper": sum(r["est_tokens_direct"] < r["est_tokens_sandbox"] for r in rows) / max(1, len(rows))}


def inventory() -> dict:
    """Counts of every dataset in bundle/v7 (the self-contained copy), read from the files themselves."""
    import csv
    B = ROUTER / "bundle/v7"
    if not B.exists():
        return {}
    cnt = lambda p: sum(1 for l in open(p, encoding="utf-8", errors="replace") if l.strip())  # noqa: E731
    size = lambda p: round((sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.is_dir() else p.stat().st_size) / 1e6, 1)  # noqa: E731
    out = {"csv_rows": sum(1 for _ in csv.DictReader(open(B / "data/all_cases.csv", encoding="utf-8"))),
           "csv_cols": len(next(csv.reader(open(B / "data/all_cases.csv", encoding="utf-8")))), "jsonl": {}, "cases": {}, "sizes": {}}
    for f in [*(B / "data").glob("*.jsonl"), *(B / "data/labels").glob("*.jsonl"), *(B / "data/graders").rglob("*.jsonl"),
              *(B / "data/paraphrases").glob("*.jsonl")]:
        out["jsonl"][str(f.relative_to(B))] = cnt(f)
    for f in sorted((B / "data/cases").glob("*.json")):
        out["cases"][f.name] = len(json.loads(f.read_text()))
    ft = Counter(f.suffix.lower() or "other" for f in (B / "data/files").rglob("*") if f.is_file())
    out["files_by_type"] = dict(ft.most_common())
    out["runs"] = {"batches": len([d for d in (B / "data/runs/sandbox_runs").iterdir() if d.is_dir()]),
                   "traces": len(list((B / "data/runs/traces").glob("*.trace"))), "streams": len(list((B / "data/runs/traces").glob("*.sse")))}
    out["sources"] = {"slidevqa": len(list((B / "data/sources/slidevqa_decks_original").iterdir())),
                      "pdfs_to_docx": len(list((B / "data/sources/pdfs_converted_to_docx").iterdir())),
                      "benchmark_records": len(json.loads((B / "data/sources/benchmark_records_used.json").read_text()))}
    for k in ("data/files", "data/runs", "data/sources", "data/generated", "models/router", "results", "code"):
        out["sizes"][k] = size(B / k)
    out["taxonomy"] = sorted(f.name for f in (B / "data/labels").glob("taxonomy_v*.json"))
    office = ROUTER / "data/synth_office"
    out["docx_from"] = dict(Counter(f["dataset"] for f in json.loads((office / "docx_files.json").read_text())))
    out["scope_from"] = dict(Counter(f["dataset"] for f in json.loads((ROUTER / "data/synth_scope/files.json").read_text())))
    out["zenodo_licences"] = dict(Counter(d["license"] for d in json.loads((office / "synth_slides_decks.json").read_text())))
    out["model_created"] = json.loads((MODEL / "meta.json").read_text()).get("created")
    out["unified_benchmark"] = {"questions": len(json.loads((DOC_QNA / "dataset/pdfbench/unified/full.json").read_text()))}
    return out


def main() -> None:
    ds_rows = jl(WORK / "dataset_final.jsonl")
    ds = {r["id"]: r for r in ds_rows}
    work_csv = WORK / "all_cases.csv"
    data = {
        "generated": time.strftime("%Y-%m-%d %H:%M"),
        "stages": RD.stage_sizes(), "runs": RD.run_evidence(),
        "labels": label_table(ds_rows),
        "label_source": dict(Counter(r.get("label_source") for r in ds_rows)),
        "changed_vs_fable": dict(Counter(f"{r['fable_route']} -> {r['route']}" for r in ds_rows if r.get("fable_route") != r["route"])),
        "labelling": RD.labelling_stats(WORK, "dataset_final.jsonl"),
        "n_rows": {"labelled": len(ds_rows), "trained": sum(1 for _ in jl(WORK / "dataset_nosheet.jsonl")),
                   "scope_test": sum(1 for _ in jl(WORK / "dataset_scopetest.jsonl"))},
        "examples": RD.examples(WORK, "dataset_final.jsonl"),
        "new_examples": new_examples(ds),
        "metrics": load(ROUTER / "models/combined_v7_C/loso_metrics.json") if (ROUTER / "models/combined_v7_C/loso_metrics.json").exists() else load(MODEL / "metrics.json"), "paper": load(ROUTER / "models/combined_v7_C/paper/paper_metrics.json"),
        "graders": load(ROUTER / "models/combined_v7_C/grader_agreement.json"), "scope": load(ROUTER / "models/combined_v7_C/scope_test.json") if (ROUTER / "models/combined_v7_C/scope_test.json").exists() else load(MODEL / "scope_test.json"),
        "latency_C": load(ROUTER / "models/combined_v7_C/latency.json"),
        "tokens": load(ROUTER / "models/combined_v7_C/token_lengths.json") if (ROUTER / "models/combined_v7_C/token_lengths.json").exists() else None,
        "cost_pq": load(ROUTER / "models/combined_v7_C/cost_per_question.json"),
        "encoders_cpu": load(ROUTER / "models/combined_v7_C/encoders_cpu.json") if (ROUTER / "models/combined_v7_C/encoders_cpu.json").exists() else load(MODEL / "encoders_cpu.json"),
        "cpu_design": "C" if (ROUTER / "models/combined_v7_C/encoders_cpu.json").exists() else "A",
        "heads_design": "C" if (ROUTER / "models/compare_heads_v7_C" / "comparison.json").exists() else "A",
        "encoder_design": "C" if (ROUTER / "models/encoder_study_v7_C").exists() and len([m for m in (ROUTER / "models/encoder_study_v7_C").iterdir() if (m / "metrics.json").exists()]) >= 16 else "A",
        "arch": load(ROUTER / "models/arch_v7/comparison_all.json"),
        "flow": __import__("collections").Counter(r["status"] for r in __import__("csv").DictReader(open(ROUTER / "data/combined_v7/all_cases.csv"))),
        "heads": load((ROUTER / "models/compare_heads_v7_C" if (ROUTER / "models/compare_heads_v7_C" / "comparison.json").exists() else ROUTER / "models/compare_heads_v7") / "comparison.json"), "heads_bench": load((ROUTER / "models/compare_heads_v7_C" if (ROUTER / "models/compare_heads_v7_C" / "bench.json").exists() else ROUTER / "models/compare_heads_v7") / "bench.json"),
        "graders_rule_v1": load(ROUTER / "models/combined_v6o/paper/paper_metrics.json"),
        "costs": costs(), "aov2": load(ROUTER / "data/aov2_prompt_sizes.json"),
        "encoder_study": {n.name: {"metrics": load(n / "metrics.json"), "router_mb": (n / "router_mb.txt").read_text().strip()
                                   if (n / "router_mb.txt").exists() else None}
                          for n in sorted(((ROUTER / "models/encoder_study_v7_C") if (ROUTER / "models/encoder_study_v7_C").exists() and len([m for m in (ROUTER / "models/encoder_study_v7_C").iterdir() if (m / "metrics.json").exists()]) >= 16
                                           else ROUTER / "models/encoder_study_v7").iterdir()) if n.is_dir()},
        "csv": str(work_csv), "inventory": inventory(),
    }
    (HERE / "report_data_v7.json").write_text(json.dumps(data, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print("-> report_data_v7.json", {k: (v is not None) for k, v in data.items() if k in ("paper", "graders", "scope", "encoders_cpu", "heads")})


if __name__ == "__main__":
    main()
