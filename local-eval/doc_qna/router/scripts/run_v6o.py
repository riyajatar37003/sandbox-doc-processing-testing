"""v6 with office files: spreadsheets leave the model (they go to the sandbox by rule), pptx and docx sets join.

New sets (files built by make_office_sets.py):
  SlidesBench  SlideVQA questions on SlideVQA decks rebuilt as pptx at 5 / 20 / 80 slides
  SynthSlides  GPT-5.4 questions on Zenodo10K decks (+ 5-slide copies)
  DocxBench    benchmark questions on unused PDFs converted to docx
  SynthDocx    GPT-5.4 questions on those docx files
Chain: GPT-5.4 questions -> Fable labels (sequential; everything else cached from v6) -> final label = vote of the
three graders (user labels override) -> rewordings -> drop spreadsheet rows -> training + evals -> MLP vs trees -> CSV.
"""

import json
import shutil
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

DOC_QNA = Path("/Users/riyaj.atar/Documents/offglide/sandbox-doc-processing-testing/local-eval/doc_qna")
ROUTER = DOC_QNA / "router"
PY = str(ROUTER / ".venv/bin/python")
RUNS = ROUTER / "runs/pdfbench_small/pdf/withskills"
V3, V4, V5, V6 = (ROUTER / f"data/combined_v{v}" for v in (3, 4, 5, 6))
WORK = ROUTER / "data/combined_v6o"
STUB = WORK / "office_stub"
MODEL = ROUTER / "models/combined_v6o"
PARA = ROUTER / "data/paraphrases_v6o"
NEW = {"cases_slides_bench.json": "SlidesBench", "cases_synth_slides.json": "SynthSlides",
       "cases_docx_bench.json": "DocxBench", "cases_synth_docx.json": "SynthDocx",
       "cases_synth_scope.json": "SynthScope", "cases_scope_test.json": "ScopeTest"}
OFFICE = ("SlidesBench", "SynthSlides", "DocxBench", "SynthDocx")
CASES = ["cases.json", "cases_pdfbench_small.json", "cases_synthdoc.json", "cases_synth_sandbox.json",
         "cases_synth_direct.json", "cases_synth_sheets.json", "cases_synth_swap.json", *NEW]
FILTER = ("'it/s|s/it|%\\||Loading weights|Writing model|fontTools|Ignoring wrong|invalid pdf|startxref|Object Streams'")


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def run(cmd: list, what: str, quiet=False):
    log(f"start: {what}")
    if quiet:
        cmd = ["bash", "-o", "pipefail", "-c", " ".join(f"'{c}'" if " " in c else c for c in cmd)
               + f" 2>&1 | grep --line-buffered -vE {FILTER}"]
    r = subprocess.run(cmd, cwd=ROUTER)
    if r.returncode:
        sys.exit(f"{what} failed (rc={r.returncode})")
    log(f"done: {what}")


def jl(p: Path) -> list:
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []


def new_cases() -> list:
    return [c for f in NEW for c in json.loads((DOC_QNA / f).read_text(encoding="utf-8"))]


def seed() -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    for f in ["pass1.jsonl", "recheck.jsonl", "excluded.jsonl", "consistency.jsonl", *[p.name for p in V6.glob("taxonomy_v*.json")]]:
        if (V6 / f).exists() and not (WORK / f).exists():
            shutil.copy2(V6 / f, WORK / f)
    STUB.mkdir(parents=True, exist_ok=True)
    out = []
    for c in new_cases():
        bench = c["source"]["dataset"] in ("SlidesBench", "DocxBench")
        note = ("not run (a benchmark question asked on a copy of its file converted to "
                + ("PowerPoint" if c["category"] == "pptx" else "Word") + "; judge only what it needs)") if bench \
            else "not run (a question written for this file; judge only what it needs)"
        out.append({"id": c["id"], "query": c["test_query"], "gold_answer": c.get("gold_standard") or "",
                    "run_lost": True, "run_note": note})
    (STUB / "metadata_dump.json").write_text(json.dumps({"cases": out}, ensure_ascii=False), encoding="utf-8")
    log(f"seeded {WORK.name} from {V6.name}; {len(out)} new questions {dict(Counter(c['source']['dataset'] for c in new_cases()))}")


def _reword(items: list, k: int, cache: Path) -> dict:
    sys.path.insert(0, str(ROUTER))
    from gen_paraphrases import one
    have = {p["id"] for p in jl(cache)}
    todo = [it for it in items if it["id"] not in have]
    batches = [todo[i:i + 10] for i in range(0, len(todo), 10)]
    log(f"rewordings -> {cache.name}: {len(have)} cached, {len(todo)} to write ({k} each) in {len(batches)} calls")
    with ThreadPoolExecutor(max_workers=4) as ex:
        for fut in as_completed([ex.submit(one, b, k) for b in batches]):
            try:
                recs = fut.result()
            except Exception as e:  # noqa: BLE001
                log(f"  rewording batch failed: {type(e).__name__}: {str(e)[:120]}")
                continue
            with cache.open("a", encoding="utf-8") as fh:
                for r in recs:
                    fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    out = {}
    for p in jl(cache):
        out.setdefault(p["id"], []).append(p)
    return out


def paraphrases() -> None:
    """Training rewordings: 1 per office question, 2 per SynthScope question; copies of one question share them.
    Test rewordings (never trained on): 3 each for 150 office questions, added to v6's test set."""
    import random
    PARA.mkdir(parents=True, exist_ok=True)
    cases = [c for c in new_cases() if c["source"]["dataset"] != "ScopeTest"]
    base = {}
    for c in cases:
        base.setdefault(c["source"].get("mirrors") or c["id"], (c["source"]["dataset"], c["test_query"]))
    tr = {**_reword([{"id": k, "q": q} for k, (ds, q) in base.items() if ds in OFFICE], 1, PARA / "office_train.jsonl"),
          **_reword([{"id": k, "q": q} for k, (ds, q) in base.items() if ds == "SynthScope"], 2, PARA / "scope_train.jsonl")}
    extra = [{**p, "id": c["id"]} for c in cases for p in tr.get(c["source"].get("mirrors") or c["id"], [])]
    office = sorted((c for c in cases if c["source"]["dataset"] in OFFICE), key=lambda c: c["id"])
    pick = []
    for ds in OFFICE:
        g = [c for c in office if c["source"]["dataset"] == ds]
        pick += random.Random(0).sample(g, min(38, len(g)))
    te = _reword([{"id": c["id"], "q": c["test_query"]} for c in pick], 3, PARA / "office_test.jsonl")
    old = jl(ROUTER / "data/paraphrases_v6/train.jsonl")
    (PARA / "train.jsonl").write_text("".join(json.dumps(p, ensure_ascii=False) + "\n" for p in old + extra), encoding="utf-8")
    old_te = jl(ROUTER / "data/paraphrases_v6/test.jsonl")
    new_te = [p for v in te.values() for p in v]
    (PARA / "test.jsonl").write_text("".join(json.dumps(p, ensure_ascii=False) + "\n" for p in old_te + new_te), encoding="utf-8")
    log(f"paraphrases_v6o: train {len(old)} + {len(extra)} new; test {len(old_te)} + {len(new_te)} office")


def drop_sheets() -> None:
    rows = jl(WORK / "dataset_final.jsonl")
    test_ids = {c["id"] for c in new_cases() if c["source"]["dataset"] == "ScopeTest"}
    (WORK / "dataset_scopetest.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows if r["id"] in test_ids),
                                                 encoding="utf-8")
    keep = [r for r in rows if not r.get("f_has_sheet") and r["id"] not in test_ids]
    (WORK / "dataset_nosheet.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in keep), encoding="utf-8")
    log(f"dataset_nosheet: {len(keep)} of {len(rows)} rows (spreadsheet turns go to the sandbox by rule)")


def vote() -> None:
    """Final label = majority of the three graders (Claude pass 1, human-grader-1, human-grader-2); the user's own
    labels override. Fable's taxonomy category stays as the auxiliary target; where the vote goes against the
    category's fixed route the category becomes other_<route>."""
    rows = jl(WORK / "dataset.jsonl")
    p1 = {r["id"]: r["route"] for r in jl(WORK / "pass1.jsonl") if r.get("route") in ("direct", "sandbox")}
    g1 = {r["id"]: r["route"] for r in jl(ROUTER / "data/graders/gpt54.jsonl") if r.get("route")}
    g2 = {r["id"]: r["route"] for r in jl(ROUTER / "data/graders/gemini_flash.jsonl") if r.get("route")}
    human = {r["id"]: r["route"] for r in jl(ROUTER / "data/graders/human_labels.jsonl")}
    tax = sorted(WORK.glob("taxonomy_v*.json"), key=lambda q: int(q.stem.rsplit("_v", 1)[1]))[-1]
    route_of = {c["name"]: c["route"] for c in json.loads(tax.read_text())["categories"]}
    src_cnt, changed = Counter(), Counter()
    for r in rows:
        i = r["id"]
        r["fable_route"], r["fable_category"] = r["route"], r.get("category")
        votes = {"claude": p1.get(i), "human_grader_1": g1.get(i), "human_grader_2": g2.get(i)}
        got = [v for v in votes.values() if v]
        top = Counter(got).most_common(1)[0] if got else (None, 0)
        if i in human:
            route, src = human[i], "human"
        elif top[1] * 2 > len(got):
            route, src = top[0], "vote"
        else:
            route, src = r["route"], "fable (no majority)"
        r["votes"], r["route"], r["label_source"] = votes, route, src
        cat = r.get("category")
        if cat not in (None, "new") and route_of.get(cat) and route_of[cat] != route:
            r["category"] = f"other_{route}"
        src_cnt[src] += 1
        if route != r["fable_route"]:
            changed[f"{r['fable_route']} -> {route}"] += 1
    (WORK / "dataset_final.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    log(f"dataset_final: {len(rows)} rows; label source {dict(src_cnt)}; route changed vs Fable's label {dict(changed)}")


def label_stats() -> None:
    src = {c["id"]: c["source"] for c in new_cases()}
    rows = {r["id"]: r for r in jl(WORK / "dataset_final.jsonl")}
    cnt = Counter()
    for k, s in src.items():
        if k in rows:
            cnt[(s["dataset"], s.get("size") or s.get("tier") or "", rows[k]["route"])] += 1
    for ds, size in sorted({(a, b) for a, b, _ in cnt}):
        sb, d = cnt[(ds, size, "sandbox")], cnt[(ds, size, "direct")]
        log(f"  {ds} {size}: sandbox {sb}/{sb + d}")


PROBES = ["How many charts are in the first 10 pages of this report?", "How many charts are there in the whole report?",
          "How many charts are in the report?", "How many figures appear in the first 10 pages?",
          "How many figures appear in the report?", "List every figure caption in the report with its page number."]


def scope_eval() -> None:
    """ScopeTest (labelled by Fable, never trained on) and the chart/figure probes, for v6 and the new model."""
    import copy
    sys.path.insert(0, str(ROUTER))
    sys.path.insert(0, str(DOC_QNA))
    from doc_features import features_from_path
    from predict_fused import FusedRouter
    lab = {r["id"]: r["route"] for r in jl(WORK / "dataset_scopetest.jsonl")}
    cases = [c for c in new_cases() if c["source"]["dataset"] == "ScopeTest" and c["id"] in lab]
    feats = {}
    for c in cases:
        if c["file_path"] not in feats:
            feats[c["file_path"]] = features_from_path(str(DOC_QNA / c["file_path"]))
    probe_file = next(iter(sorted((DOC_QNA / "dataset/pdfbench/unified/pdfs").rglob("PI_2017.10.04_Automation_FINAL.pdf"))))
    base = features_from_path(str(probe_file))
    out = {"n": len(cases), "labels": dict(Counter(lab[c["id"]] for c in cases))}
    for name, path in (("v6", ROUTER / "bundle/models/v6/router"), ("new", MODEL / "router")):
        r = FusedRouter(path)
        cnt = Counter()
        for c in cases:
            p = r.p_sandbox(c["test_query"], [feats[c["file_path"]]])
            y, pred = lab[c["id"]], "sandbox" if p > r.threshold else "direct"
            k = (c["source"]["scope"], c["source"]["size"])
            cnt[k + ("n",)] += 1
            cnt[k + ("ok",)] += y == pred
            cnt[k + (y,)] += 1
            cnt[k + (y, "ok")] += y == pred
        res = {}
        for sc in ("whole", "local"):
            for sz in ("short", "long"):
                k = (sc, sz)
                res[f"{sc}/{sz}"] = {"n": cnt[k + ("n",)], "acc": round(cnt[k + ("ok",)] / max(1, cnt[k + ("n",)]), 3),
                                     "sandbox_caught": f"{cnt[k + ('sandbox', 'ok')]}/{cnt[k + ('sandbox',)]}",
                                     "direct_kept": f"{cnt[k + ('direct', 'ok')]}/{cnt[k + ('direct',)]}"}
        n_all, ok_all = sum(v["n"] for v in res.values()), sum(round(v["acc"] * v["n"]) for v in res.values())
        res["all"] = {"n": n_all, "acc": round(ok_all / max(1, n_all), 3)}
        probes = {}
        for q in PROBES:
            row = {}
            for n in (10, 61, 100, 300):
                f = copy.deepcopy(base)
                f["pages"] = n
                for key in ("est_text_chars", "size_bytes"):
                    if f.get(key):
                        f[key] = int(f[key] * n / base["pages"])
                row[str(n)] = round(r.p_sandbox(q, [f]), 4)
            probes[q] = row
        out[name] = {"threshold": r.threshold, "scope_test": res, "probes": probes}
        log(f"  ScopeTest {name}: " + ", ".join(f"{k} {v['acc']:.1%}" for k, v in res.items()))
    (MODEL / "scope_test.json").write_text(json.dumps(out, indent=1), encoding="utf-8")


def main() -> None:
    for which in ("synth_slides", "synth_docx"):
        run([PY, "-u", "gen_office_questions.py", which, "--workers", "4"], f"GPT-5.4 questions: {which}")
    seed()
    runs = ([str(V3 / "run174_stub")] + sorted(str(d) for d in RUNS.iterdir() if (d / "metadata_dump.json").exists())
            + [str(V4 / "synth_stub"), str(V5 / "synth5_stub"), str(V6 / "swap_stub"), str(STUB)])
    run([PY, "-u", "labeler.py", "all", "--no-size-rule", "--need-fields", "--runs", *runs,
         "--cases", *[f"../{c}" for c in CASES], "--work", str(WORK.relative_to(ROUTER)), "--workers", "3"],
        "Fable labelling of the office questions")
    vote()
    label_stats()
    paraphrases()
    drop_sheets()
    run([PY, "-u", "train_fused.py", "--data", str((WORK / "dataset_nosheet.jsonl").relative_to(ROUTER)),
         "--out", str(MODEL.relative_to(ROUTER)), "--paraphrases", str(PARA.relative_to(ROUTER)),
         "--threshold", "0.3333333333"], "one-model training + robustness evals", quiet=True)
    scope_eval()
    ch = ["compare_heads.py", "--data", str((WORK / "dataset_nosheet.jsonl").relative_to(ROUTER)),
          "--paraphrases", str(PARA.relative_to(ROUTER)), "--out", "models/compare_heads_v6o", "--mlp", str(MODEL.relative_to(ROUTER))]
    run([PY, "-u", *ch], "MLP vs trees", quiet=True)
    run([PY, "-u", *ch, "--bench"], "MLP vs trees: hosting benchmark", quiet=True)
    run([PY, "export_csv.py", WORK.name, MODEL.name, "fused"], "CSV")
    log("ALL DONE")


if __name__ == "__main__":
    main()
