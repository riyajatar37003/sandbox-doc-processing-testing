"""Collect every number and example the router report shows -> report_data.json. Nothing is typed by hand.

    router/.venv/bin/python report_data.py          (re-run after v6 finishes; v6 parts are skipped until then)
"""

from __future__ import annotations

import glob
import json
import random
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

DOC_QNA = Path("/Users/riyaj.atar/Documents/offglide/sandbox-doc-processing-testing/local-eval/doc_qna")
ROUTER = DOC_QNA / "router"
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROUTER))
sys.path.insert(0, str(DOC_QNA))

GEN = ("SynthSandbox", "SynthDirect", "SynthSheets", "SynthSwap")
CASE_FILES = [("cases.json", "doc_qna_174"), ("cases_pdfbench_small.json", None), ("cases_synthdoc.json", "SynthDocBench"),
              ("cases_synth_sandbox.json", "SynthSandbox"), ("cases_synth_direct.json", "SynthDirect"),
              ("cases_synth_sheets.json", "SynthSheets"), ("cases_synth_swap.json", "SynthSwap")]
FILE_KEYS = ("pages", "text_layer_ratio", "image_page_ratio", "est_text_chars", "encrypted", "is_form",
             "sheet_count", "rows_total", "rows_max", "slides", "paragraphs", "tables", "text_chars_total",
             "cols", "width", "height", "megapixels", "parse_error")


def jl(p) -> list:
    p = Path(p)
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []


def file_line(f: dict) -> str:   # same text the labeller shows Fable (labeler.file_line)
    mb = (f.get("size_bytes") or 0) / 1e6
    bits = [f"{k}={f[k]}" for k in FILE_KEYS if f.get(k) not in (None, "")]
    if f.get("sheet_names"):
        bits.append(f"sheet_names={f['sheet_names'][:10]}")
    return f"- {f.get('name')} ({f.get('family')}, {mb:.2f} MB): " + ", ".join(bits)

_FEATS = {}


def feats_of(row: dict) -> list:
    from doc_features import features_from_path
    out = []
    for x in row.get("paths") or []:
        if x not in _FEATS:
            try:
                _FEATS[x] = features_from_path(x)
            except Exception:  # noqa: BLE001
                _FEATS[x] = {"name": Path(x).name, "family": "?"}
        out.append(_FEATS[x])
    return out


def cut(s, n):
    s = (s or "").strip()
    return s if len(s) <= n else s[:n].rstrip() + " …"


def source_map() -> dict:
    out = {}
    for f, name in CASE_FILES:
        p = DOC_QNA / f
        if p.exists():
            for c in json.loads(p.read_text(encoding="utf-8")):
                out[c["id"]] = name or (c.get("source") or {}).get("dataset") or "pdfbench"
    return out


SRC = source_map()


def group_of(src: str) -> str:
    return src if src in GEN else "real"


# ------------------------------------------------------------------ stage sizes

def stage_sizes() -> dict:
    rows = []
    for f, name in CASE_FILES:
        p = DOC_QNA / f
        if not p.exists():
            continue
        cs = json.loads(p.read_text(encoding="utf-8"))
        files = {c.get("file_path") or (c.get("files") or [""])[0] for c in cs}
        fams = Counter(Path(x).suffix.lower().lstrip(".") or "?" for x in files)
        rows.append({"file": f, "source": name or "10 public benchmarks", "questions": len(cs), "files": len(files),
                     "types": dict(fams.most_common())})
    bench = Counter((c.get("source") or {}).get("dataset") for c in json.loads((DOC_QNA / "cases_pdfbench_small.json").read_text()))
    return {"case_files": rows, "pdfbench_by_benchmark": dict(bench.most_common())}


def run_evidence() -> dict:
    dumps = sorted(glob.glob(str(ROUTER / "runs/pdfbench_small/pdf/withskills/*/metadata_dump.json")))
    ids, runs, with_runs = set(), 0, set()
    for p in dumps:
        for c in json.load(open(p))["cases"]:
            ids.add(c["id"])
            if c.get("sandbox_runs"):
                with_runs.add(c["id"])
                runs += len(c["sandbox_runs"])
    return {"batches": len(dumps), "questions_run": len(ids), "with_sandbox_runs": len(with_runs), "sandbox_runs": runs}


# ------------------------------------------------------------------ labels per version

def label_counts(path) -> dict:
    out = defaultdict(Counter)
    for r in jl(path):
        if r.get("route") not in ("direct", "sandbox") or r.get("category") in (None, "new"):
            continue
        out[group_of(SRC.get(r["id"], "?"))][r["route"]] += 1
    return {k: dict(v) for k, v in out.items()}


def excluded_from_csv(work: Path) -> dict:
    import csv
    p = work / "all_cases.csv"
    if not p.exists():
        return {"excluded": None, "excluded_reasons": {}}
    rows = [r for r in csv.DictReader(open(p, encoding="utf-8")) if r["status"] == "excluded"]
    norm = lambda s: "no answer produced: file over ~50 MB" if "over ~50 MB" in s else s
    return {"excluded": len(rows), "excluded_reasons": dict(Counter(norm(r.get("exclusion_reason") or "") for r in rows))}


def labelling_stats(work: Path, dataset: str) -> dict:
    p1 = jl(work / "pass1.jsonl")
    ds = jl(work / dataset)
    rc = jl(work / "recheck.jsonl")
    tax = sorted(glob.glob(str(work / "taxonomy_v*.json")), key=lambda s: int(s.rsplit("_v", 1)[1].split(".")[0]))
    taxes = [json.load(open(t)) for t in tax]
    last = taxes[-1]
    p1_by = {r["id"]: r for r in p1}
    final = {r["id"]: r for r in ds}
    rc_changed = sum(1 for r in rc if r["id"] in p1_by and r.get("route") and r["route"] != p1_by[r["id"]]["route"])
    cons = jl(work / "consistency.jsonl")
    return {
        "pass1": len(p1), "pass1_models": dict(Counter(r.get("model") for r in p1)),
        "pass1_low_conf": sum(r.get("confidence", 1) < 0.7 for r in p1),
        "distinct_tags": len({r["reason_tag"] for r in p1}),
        "taxonomy_versions": [{"version": t["version"], "categories": len(t["categories"]),
                               "tags": len(t.get("tag_to_category") or {})} for t in taxes],
        "categories": [{"name": c["name"], "route": c["route"], "definition": c["definition"], "count": c.get("count")}
                       for c in last["categories"]],
        "flags": dict(Counter(f for r in ds for f in (r.get("flags") or []))),
        "label_source": dict(Counter(r.get("label_source") for r in ds)),
        "recheck": len(rc), "recheck_changed_route": rc_changed,
        "pass1_vs_final_route_changed": sum(1 for i, r in final.items() if i in p1_by and r["route"] != p1_by[i]["route"]),
        **excluded_from_csv(work),
        "consistency_groups": len({r["group_key"] for r in cons}), "consistency_rows": len({r["id"] for r in cons}),
        "consistency_route_changed": (lambda pre: sum(1 for i, r in final.items() if r.get("label_source") == "consistency"
                                                      and i in pre and r["route"] != pre[i]))(
            {r["id"]: r["route"] for r in jl(work / "dataset.jsonl")}),
        "dataset_rows": len(ds), "new_category_rows": sum(r.get("category") == "new" for r in ds),
    }


# ------------------------------------------------------------------ Fable's size behaviour

def bucket(v, edges):
    for lo, hi, name in edges:
        if v is not None and lo <= v <= hi:
            return name
    return None


PAGE_B = [(1, 1, "1 page"), (2, 10, "2-10"), (11, 60, "11-60"), (61, 300, "61-300"), (301, 10 ** 9, "300+")]
ROW_B = [(1, 20, "≤20 rows"), (21, 80, "21-80"), (81, 600, "81-600"), (601, 5000, "601-5,000"), (5001, 10 ** 9, ">5,000")]


def size_tables(ds_path) -> dict:
    ds = jl(ds_path)
    out = {}
    by = defaultdict(Counter)
    for r in ds:
        if SRC.get(r["id"]) == "SynthSandbox":
            b = bucket(r.get("f_pdf_pages_max"), PAGE_B)
            if b:
                by[b][r["route"]] += 1
    out["synth_sandbox_by_pages"] = [{"bucket": n, **dict(by[n])} for _, _, n in PAGE_B if by[n]]
    need = {c["id"]: (c.get("source") or {}).get("need") for c in json.loads((DOC_QNA / "cases_synth_sandbox.json").read_text())}
    many = {"count_many", "aggregate_many", "sort_filter_many", "distinct_values", "exhaustive_search"}
    by_need, by_pages_many = defaultdict(Counter), defaultdict(Counter)
    for r in ds:
        if SRC.get(r["id"]) == "SynthSandbox":
            by_need[need.get(r["id"]) or "?"][r["route"]] += 1
            b = bucket(r.get("f_pdf_pages_max"), PAGE_B)
            if b and need.get(r["id"]) in many:
                by_pages_many[b][r["route"]] += 1
    out["synth_sandbox_by_need"] = {k: dict(v) for k, v in sorted(by_need.items(), key=lambda x: -sum(x[1].values()))}
    out["synth_sandbox_many_by_pages"] = [{"bucket": n, **dict(by_pages_many[n])} for _, _, n in PAGE_B if by_pages_many[n]]
    for src in ("SynthSheets", "SynthSwap"):
        by = defaultdict(lambda: defaultdict(Counter))
        cases = {c["id"]: c for c in json.loads((DOC_QNA / f"cases_{'synth_sheets' if src == 'SynthSheets' else 'synth_swap'}.json").read_text())} \
            if (DOC_QNA / f"cases_{'synth_sheets' if src == 'SynthSheets' else 'synth_swap'}.json").exists() else {}
        for r in ds:
            if SRC.get(r["id"]) == src and r["id"] in cases:
                b = bucket(r.get("f_sheet_rows_max"), ROW_B)
                if b:
                    by[cases[r["id"]]["query_type"]][b][r["route"]] += 1
        if by:
            out[f"{src}_by_rows"] = {k: [{"bucket": n, **dict(v[n])} for _, _, n in ROW_B if v[n]] for k, v in by.items()}
    return out


# ------------------------------------------------------------------ examples

def examples(work: Path, dataset: str) -> dict:
    ds = {r["id"]: r for r in jl(work / dataset)}
    p1 = {r["id"]: r for r in jl(work / "pass1.jsonl")}
    ex = {}
    # real benchmark turns with AO-v2 run evidence
    runs = {}
    for p in sorted(glob.glob(str(ROUTER / "runs/pdfbench_small/pdf/withskills/*/metadata_dump.json"))):
        for c in json.load(open(p))["cases"]:
            if c.get("sandbox_runs"):
                runs[c["id"]] = c

    def real(route, prefer):
        cands = [i for i in sorted(runs) if i in ds and ds[i]["route"] == route and SRC.get(i) not in GEN
                 and ds[i].get("sandbox_answer_correct") is True and ds[i].get("category") in prefer]
        cands = cands or [i for i in sorted(runs) if i in ds and ds[i]["route"] == route and SRC.get(i) not in GEN]
        i = cands[0]
        c, r = runs[i], ds[i]
        run1 = c["sandbox_runs"][0]
        return {"id": i, "benchmark": SRC.get(i), "question": c["query"], "files": [file_line(f) for f in feats_of(r)],
                "n_runs": len(c["sandbox_runs"]), "code": cut(run1.get("code"), 700), "output": cut(run1.get("stdout") or run1.get("stderr"), 350),
                "final_answer": cut(c.get("final_answer"), 300), "gold": cut(c.get("gold_answer"), 200),
                "judged_correct": r.get("sandbox_answer_correct"),
                "pass1": {k: p1[i].get(k) for k in ("route", "reason_tag", "reason", "confidence", "evidence", "operation", "scope", "target")},
                "category": r["category"], "route": r["route"], "label_source": r.get("label_source")}

    sbx_cats = [c for c in ("exact_count_over_many_items", "aggregate_many_values_across_document",
                            "term_frequency_across_long_document", "produce_new_files")]
    ex["real_sandbox"] = real("sandbox", sbx_cats)
    ex["real_direct"] = real("direct", ["lookup_stated_text_in_document", "small_table_lookup_or_filter", "read_chart_or_figure_values"])

    def gen_raw(path, key):
        recs = sorted(jl(path), key=lambda r: r.get("file_path", ""))
        return recs

    # SynthSandbox and its look-alike on the same PDF
    sb = {r["file_path"]: r for r in jl(ROUTER / "data/synth_sandbox/raw.jsonl")}
    sd = {r["file_path"]: r for r in jl(ROUTER / "data/synth_direct/raw.jsonl")}
    sbc = {c["test_query"]: c["id"] for c in json.loads((DOC_QNA / "cases_synth_sandbox.json").read_text())}
    sdc = {c["test_query"]: c["id"] for c in json.loads((DOC_QNA / "cases_synth_direct.json").read_text())}
    pick = None
    for fp in sorted(set(sb) & set(sd)):
        qs_b = [q for q in sb[fp]["questions"] if sbc.get(q["question"]) in ds]
        qs_d = [q for q in sd[fp]["questions"] if sdc.get(q["question"]) in ds]
        if len(qs_b) >= 2 and len(qs_d) >= 2 and any(ds[sbc[q["question"]]]["route"] == "sandbox" for q in qs_b) \
                and fp.count("/") > 2 and "DUDE" not in fp:
            pick = fp
            break
    pick = pick or sorted(set(sb) & set(sd))[0]
    feats = next((feats_of(r) for r in ds.values() if r.get("paths") and r["paths"][0].endswith(Path(pick).name)), None)
    ex["synth_pair"] = {
        "file": pick, "file_line": [file_line(f) for f in feats or []],
        "sandbox_qs": [{"question": q["question"], "need": q.get("need"), "why": q.get("why_code"),
                        "fable_route": ds[sbc[q["question"]]]["route"], "category": ds[sbc[q["question"]]]["category"]}
                       for q in sb[pick]["questions"] if sbc.get(q["question"]) in ds],
        "direct_qs": [{"question": q["question"], "kind": q.get("kind"), "why": q.get("why_reading"), "mirrors": q.get("mirrors"),
                       "fable_route": ds[sdc[q["question"]]]["route"], "category": ds[sdc[q["question"]]]["category"]}
                      for q in sd[pick]["questions"] if sdc.get(q["question"]) in ds]}

    # a SynthSheets workbook with its 4 questions
    raw = sorted(jl(ROUTER / "data/synth_sheets/raw.jsonl"), key=lambda r: r["idx"])
    w = next(r for r in raw if not r["csv"] and r["extras"] and 600 < r["rows"] < 6000 and len(r["questions"]) == 4)
    ex["sheet"] = {"name": w["name"], "domain": w["domain"], "rows": w["rows"], "extras": w["extras"], "chart": w["chart"],
                   "highlight": w["highlight"], "formula": w["formula"], "size_mb": w["size_mb"], "notes": w.get("info_notes"),
                   "questions": [{"question": q["question"], "kind": q["kind"], "why": q["why"],
                                  **({"fable_route": ds[f"SynthSheets__w{w['idx']:03d}_q{j}"]["route"],
                                      "category": ds[f"SynthSheets__w{w['idx']:03d}_q{j}"]["category"]}
                                     if f"SynthSheets__w{w['idx']:03d}_q{j}" in ds else {})}
                                 for j, q in enumerate(w["questions"], 1)]}

    # SynthSwap: one question at three sizes, where Fable's route changes with size
    swap_p = DOC_QNA / "cases_synth_swap.json"
    if swap_p.exists():
        swap = json.loads(swap_p.read_text())
        trip = defaultdict(list)
        for c in swap:
            trip[c["source"]["mirrors"]].append(c)
        best = []
        for m, cs in sorted(trip.items()):
            ids = [m] + [c["id"] for c in cs]
            if all(i in ds for i in ids):
                rows_ = [(ds[i].get("f_sheet_rows_max") or 0, i) for i in ids]
                rows_.sort()
                routes = [ds[i]["route"] for _, i in rows_]
                if routes[0] == "direct" and routes[-1] == "sandbox":
                    best.append((m, rows_))
        if best:
            ex["swap_examples"] = []
            for m, rows_ in best[:40:8]:
                ex["swap_examples"].append({"question": ds[m]["question"], "kind": next(c["query_type"] for c in swap if c["source"]["mirrors"] == m),
                                            "sizes": [{"rows": int(n), "route": ds[i]["route"], "category": ds[i]["category"],
                                                       "reason": cut(p1.get(i, {}).get("reason"), 220)} for n, i in rows_]})
        ex["swap_n_triples"] = len(trip)

    # paraphrases
    te = defaultdict(list)
    for p in jl(ROUTER / "data/paraphrases/test.jsonl"):
        te[p["id"]].append(p["question"])
    tr = {p["id"]: p["question"] for p in jl(ROUTER / "data/paraphrases/train.jsonl")}
    pid = next(i for i in sorted(te) if SRC.get(i) not in GEN and SRC.get(i) != "doc_qna_174" and i in ds
               and ds[i]["route"] == "sandbox" and len(te[i]) == 3 and i in tr)
    ex["paraphrase"] = {"id": pid, "original": ds[pid]["question"], "train": tr[pid], "test": te[pid], "route": ds[pid]["route"]}

    # pass-1 -> taxonomy -> recheck -> consistency
    rc = jl(work / "recheck.jsonl")
    rcx = next((r for r in rc if r["id"] in p1 and r.get("route") and r["route"] != p1[r["id"]]["route"]
                and SRC.get(r["id"]) not in ("doc_qna_174",)), None)
    if rcx:
        i = rcx["id"]
        ex["recheck"] = {"id": i, "source": SRC.get(i), "question": ds.get(i, {}).get("question") or "",
                         "pass1": {k: p1[i].get(k) for k in ("route", "reason_tag", "confidence", "reason")},
                         "recheck": {k: rcx.get(k) for k in ("category", "route", "confidence", "why")}}
    tax = json.load(open(sorted(glob.glob(str(work / "taxonomy_v*.json")), key=lambda s: int(s.rsplit("_v", 1)[1].split(".")[0]))[-1]))
    t2c = tax.get("tag_to_category") or {}
    cat = "exact_count_over_many_items" if any(c["name"] == "exact_count_over_many_items" for c in tax["categories"]) else tax["categories"][1]["name"]
    ex["taxonomy_tags"] = {"category": cat, "tags": sorted(t for t, c in t2c.items() if c == cat)[:14],
                           "n_tags": sum(1 for c in t2c.values() if c == cat)}
    cons = jl(work / "consistency.jsonl")
    groups = defaultdict(list)
    for r in cons:
        groups[r["group_key"]].append(r)
    gx = None
    for k, g in groups.items():
        if 3 <= len(g) <= 6 and any(r["old_route"] != r["route"] for r in g if r.get("route")) \
                and not any(SRC.get(r["id"]) == "doc_qna_174" for r in g):
            gx = g
            break
    if gx:
        ex["consistency"] = {"rule": gx[0]["rule"], "items": [
            {"id": r["id"], "source": SRC.get(r["id"]), "question": ds.get(r["id"], {}).get("question", ""),
             "files": [file_line(f) for f in feats_of(ds.get(r["id"], {}))][:1],
             "old": f"{r['old_route']} / {r['old_category']}", "new": f"{r['route']} / {r['category']}", "why": r["why"]}
            for r in gx]}
    exc = jl(work / "excluded.jsonl")
    ex["excluded"] = [{"why": r.get("why"), "question": cut(r.get("question"), 120)} for r in exc
                      if SRC.get(r["id"]) != "doc_qna_174"][:3]
    return ex


# ------------------------------------------------------------------ model metrics and size behaviour

def metrics() -> dict:
    out = {}
    for v in ("combined_v4", "combined_v5", "combined_v6"):
        p = ROUTER / f"models/{v}/metrics.json"
        if p.exists():
            m = json.load(open(p))
            if v == "combined_v4":
                m = {"variants": {k: x for k, x in m["variants"].items() if k != "gate"}, "per_family": m.get("per_family")}
            else:
                m["cv"] = {t: {k: x for k, x in tab.items() if not k.startswith("gate")} for t, tab in m["cv"].items()}
            meta = json.load(open(ROUTER / f"models/{v}/meta.json"))
            out[v] = {"metrics": m, "threshold": meta.get("threshold"), "threshold_tuned": meta.get("threshold_tuned"),
                      "n_rows": meta.get("n_rows"), "categories": len(meta.get("categories") or [])}
    return out


def oof_threshold_curve(model: str) -> list:
    rows = jl(ROUTER / f"models/{model}/oof_predictions.jsonl")
    out = []
    for t in [0.05, 0.1, 0.15, 0.2, 0.25, 1 / 3, 0.4, 0.5, 0.6, 0.72, 0.8, 0.9]:
        real = [r for r in rows if r["real"]]
        sb = [r for r in real if r["route"] == "sandbox"]
        di = [r for r in real if r["route"] == "direct"]
        gd = [r for r in rows if not r["real"] and r["route"] == "direct"]
        gs = [r for r in rows if not r["real"] and r["route"] == "sandbox"]
        out.append({"t": round(t, 3), "real_sbx_caught": sum(r["p_fused"] > t for r in sb), "real_sbx": len(sb),
                    "real_dir_kept": sum(r["p_fused"] <= t for r in di), "real_dir": len(di),
                    "gen_sbx_caught": sum(r["p_fused"] > t for r in gs), "gen_sbx": len(gs),
                    "gen_dir_kept": sum(r["p_fused"] <= t for r in gd), "gen_dir": len(gd)})
    return out


def misses(model: str, thr: float) -> list:
    rows = jl(ROUTER / f"models/{model}/oof_predictions.jsonl")
    out = []
    for r in rows:
        if r["real"] and SRC.get(r["id"]) != "doc_qna_174" and (r["p_fused"] > thr) != (r["route"] == "sandbox"):
            out.append({"source": r["source"], "question": cut(r["question"], 160), "route": r["route"], "p": r["p_fused"]})
    return sorted(out, key=lambda r: r["route"], reverse=True)[:8]


def size_demo(models: list) -> dict:
    """Fresh workbooks (seeds never used for training): the same 3 questions at 7 sizes."""
    import make_synth_sheets as mss
    from doc_features import features_from_path
    from predict_fused import FusedRouter
    demo = HERE / "demo_sheets"
    demo.mkdir(exist_ok=True)
    mss.FILES = demo
    sizes = [8, 40, 200, 1000, 5000, 15000, 40000]
    files = []
    for k, n in enumerate(sizes):
        p = {"idx": 7000 + k, "domain": "claims", "rows": n, "csv": False, "extras": [], "chart": False,
             "highlight": False, "formula": False, "name": f"expense_claims_demo_{n}.xlsx"}
        if not (demo / p["name"]).exists():
            mss.build(p)
        files.append(features_from_path(str(demo / p["name"])))
    qs = ["What is the total of the Amount column?", "List the distinct values in the Category column.",
          "How many rows of data are in this sheet?", "What is the Amount of claim EXP-90003?"]
    out = {"sizes": sizes, "questions": qs}
    for m in models:
        r = FusedRouter(ROUTER / f"models/{m}/router")
        out[m] = {"threshold": r.threshold, "p": [[round(r.p_sandbox(q, [f]), 4) for f in files] for q in qs]}
    return out


def twin_eval(models: list) -> dict:
    """How each model routes the SynthSwap twin questions, against Fable's labels."""
    p = ROUTER / "data/combined_v6/dataset_consistent.jsonl"
    if not p.exists():
        return {}
    from predict_fused import FusedRouter
    ds = {r["id"]: r for r in jl(p)}
    swap = json.loads((DOC_QNA / "cases_synth_swap.json").read_text())
    ids = [c["id"] for c in swap if c["id"] in ds]
    size = {c["id"]: c["source"]["size"] for c in swap}
    out = {}
    for m in models:
        if m == "combined_v6":
            oof = {r["id"]: r["p_fused"] for r in jl(ROUTER / "models/combined_v6/oof_predictions.jsonl")}
            P = {i: oof[i] for i in ids if i in oof}
            how = "out-of-fold (the fold model never saw that twin file)"
        else:
            r = FusedRouter(ROUTER / f"models/{m}/router")
            P = {i: r.p_sandbox(ds[i]["question"], feats_of(ds[i])) for i in ids}
            how = "final model (never trained on twins)"
        for thr in sorted({1 / 3, json.load(open(ROUTER / f"models/{m}/meta.json"))["threshold"]}):
            res = {}
            for s in ("small", "medium", "large", "all"):
                sel = [i for i in P if s == "all" or size[i] == s]
                y = [ds[i]["route"] == "sandbox" for i in sel]
                pr = [P[i] > thr for i in sel]
                res[s] = {"n": len(sel), "acc": round(sum(a == b for a, b in zip(y, pr)) / max(1, len(sel)), 4),
                          "sandbox": sum(y), "caught": sum(a and b for a, b in zip(y, pr)),
                          "direct": len(y) - sum(y), "kept": sum((not a) and (not b) for a, b in zip(y, pr))}
            out[f"{m}@{thr:.2f}"] = {"how": how, **res}
    return out


def latency() -> dict:
    p = ROUTER / "models/combined_v6/router"
    if not p.exists():
        p = ROUTER / "models/combined_v5/router"
    from doc_features import features_from_path
    from predict_fused import FusedRouter
    r = FusedRouter(p)
    pdf = sorted(glob.glob(str(DOC_QNA / "dataset/pdfbench/unified/pdfs/MMLongBench-Doc/**/*.pdf"), recursive=True))[:1] \
        or sorted(glob.glob(str(DOC_QNA / "dataset/**/*.pdf"), recursive=True))[:1]
    xlsx = sorted((HERE / "demo_sheets").glob("*40000.xlsx"))
    out = {"model": p.parent.name}
    for name, f in (("pdf", pdf[0] if pdf else None), ("xlsx_40000_rows", str(xlsx[0]) if xlsx else None)):
        if not f:
            continue
        ts = []
        for _ in range(5):
            t = time.perf_counter(); feats = features_from_path(f); ts.append(time.perf_counter() - t)
        out[f"features_ms_{name}"] = round(statistics.median(ts) * 1000, 1)
        if name == "pdf":
            out["pdf_pages"] = feats.get("pages")
        ts = []
        for _ in range(20):
            t = time.perf_counter(); r.p_sandbox("How many rows of data are in this sheet?", [feats]); ts.append(time.perf_counter() - t)
        out[f"forward_ms_cpu_{name}"] = round(statistics.median(ts) * 1000, 1)
    out["model_mb"] = round(sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) / 1e6, 1)
    return out


def v4_split() -> dict:
    """v4 text_only out-of-fold, split like v5/v6 (real / generated / generated-direct leak), threshold 1/3."""
    rows = jl(ROUTER / "models/combined_v4/oof_predictions.jsonl")
    out = {}
    for name, sel in (("real", lambda r: SRC.get(r["id"]) not in GEN), ("generated", lambda r: SRC.get(r["id"]) in GEN)):
        rs = [r for r in rows if sel(r)]
        sb = [r for r in rs if r["route"] == "sandbox"]
        di = [r for r in rs if r["route"] == "direct"]
        out[name] = {"n": len(rs), "acc": round(sum((r["p_text_only"] > 1 / 3) == (r["route"] == "sandbox") for r in rs) / len(rs), 4),
                     "caught": sum(r["p_text_only"] > 1 / 3 for r in sb), "sandbox": len(sb),
                     "kept": sum(r["p_text_only"] <= 1 / 3 for r in di), "direct": len(di)}
    return out


def size_bands(model: str = "combined_v6", thr: float = 1 / 3) -> list:
    """Spreadsheet aggregate / count / distinct questions in training, by sheet rows: labels and out-of-fold wrong directs."""
    ds = jl(ROUTER / "data/combined_v6/dataset_consistent.jsonl")
    oof = {r["id"]: r["p_fused"] for r in jl(ROUTER / f"models/{model}/oof_predictions.jsonl")}
    bands = [("1–20", 0, 20), ("21–80", 21, 80), ("81–600", 81, 600), ("601–5,000", 601, 5000), ("5,001+", 5001, 10 ** 9)]
    rows = [r for r in ds if r["id"].startswith(("SynthSheets", "SynthSwap")) and r.get("f_sheet_rows_max")
            and r.get("need_operation") in ("aggregate_many", "count_many", "distinct_values")]
    out = []
    for name, lo, hi in bands:
        b = [r for r in rows if lo <= r["f_sheet_rows_max"] <= hi]
        out.append({"band": name, "n": len(b), "sandbox": sum(r["route"] == "sandbox" for r in b),
                    "wrong_direct": sum(r["route"] == "sandbox" and oof.get(r["id"], 1) <= thr for r in b)})
    return out


def main() -> None:
    v6 = (ROUTER / "models/combined_v6/metrics.json").exists()
    have = ["combined_v6"]  # the report covers v6 only
    data = {
        "generated": time.strftime("%Y-%m-%d %H:%M"), "has_v6": v6,
        "stages": stage_sizes(), "runs": run_evidence(),
        "labels": {"v4": label_counts(ROUTER / "data/combined_v4/dataset.jsonl"),
                   "v5": label_counts(ROUTER / "data/combined_v5/dataset_consistent.jsonl")},
        "labelling": {"v5": labelling_stats(ROUTER / "data/combined_v5", "dataset_consistent.jsonl")},
        "fable_size": size_tables(ROUTER / f"data/{'combined_v6' if v6 else 'combined_v5'}/dataset_consistent.jsonl"),
        "metrics": metrics(), "v4_split": v4_split(),
        "curve": {m: oof_threshold_curve(m) for m in have},
        "misses": {m: misses(m, 1 / 3 if m == "combined_v6" else 0.72) for m in have},
    }
    work = ROUTER / ("data/combined_v6" if v6 else "data/combined_v5")
    data["examples"] = examples(work, "dataset_consistent.jsonl")
    if v6:
        data["labels"]["v6"] = label_counts(ROUTER / "data/combined_v6/dataset_consistent.jsonl")
        data["labelling"]["v6"] = labelling_stats(ROUTER / "data/combined_v6", "dataset_consistent.jsonl")
    data["size_demo"] = size_demo(have)
    data["twins"] = twin_eval(have)
    data["latency"] = latency()
    data["size_bands"] = size_bands()
    ch = ROUTER / "models/compare_heads/comparison.json"
    data["heads"] = json.loads(ch.read_text()) if ch.exists() else None
    (HERE / "report_data.json").write_text(json.dumps(data, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    print("-> report_data.json", "(with v6)" if v6 else "(v6 not ready)")


if __name__ == "__main__":
    main()
