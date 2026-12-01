"""v7 with the explicit labelling rule (counting / listing over 10+ pages, calculations over 3+ values, file facts,
file changes -> sandbox). All three graders re-label every non-spreadsheet question with the rule; the final label is
their majority; the model is retrained and every result rebuilt. One chain, no pauses.
Work dir data/combined_v7 (a copy of combined_v6o with the new labels), model models/combined_v7.
"""

import json
import shutil
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

DOC_QNA = Path("/Users/riyaj.atar/Documents/offglide/sandbox-doc-processing-testing/local-eval/doc_qna")
ROUTER = DOC_QNA / "router"
PY = str(ROUTER / ".venv/bin/python")
OLD, WORK, MODEL = ROUTER / "data/combined_v6o", ROUTER / "data/combined_v7", ROUTER / "models/combined_v7"
G2 = ROUTER / "data/graders_v2"
FILTER = "'it/s|s/it|%\\||Loading weights|Writing model|fontTools|Ignoring wrong|invalid pdf|startxref|Object Streams|NOTE: Redirects'"


def log(m):
    print(time.strftime("%H:%M:%S"), m, flush=True)


def sh(cmd, what, check=True):
    log(f"start: {what}")
    r = subprocess.run(["bash", "-c", cmd + f" 2>&1 | grep --line-buffered -vE {FILTER}; exit ${{PIPESTATUS[0]}}"], cwd=ROUTER)
    if check and r.returncode:
        sys.exit(f"{what} failed (rc={r.returncode})")
    log(f"done: {what}")


def jl(p):
    p = Path(p)
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []


def graders():
    log("start: three graders with the explicit rule")
    procs = [subprocess.Popen(["bash", "-c", f"{PY} -W ignore -u grade_routes.py {g} --rule v2 --workers {w} 2>&1 | "
                               f"grep --line-buffered -v -i -E 'warn|MuPDF|https?://' > runs/grade_v2_{g}.log"], cwd=ROUTER)
             for g, w in (("claude", 3), ("gpt54", 4), ("gemini_flash", 4))]
    for p in procs:
        p.wait()
    for _ in range(2):  # retry questions a grader left out of its reply
        for g in ("claude", "gpt54", "gemini_flash"):
            subprocess.run(["bash", "-c", f"{PY} -W ignore -u grade_routes.py {g} --rule v2 --workers 2 2>&1 | tail -1"], cwd=ROUTER)
    for g in ("claude", "gpt54", "gemini_flash"):
        log(f"  {g}: {len({r['id'] for r in jl(G2 / f'{g}.jsonl') if r.get('route')})} labels")
    log("done: three graders")


def vote():
    if WORK.exists():
        shutil.rmtree(WORK)
    shutil.copytree(OLD, WORK, ignore=shutil.ignore_patterns("office_stub", "*.csv"))
    rows = jl(OLD / "dataset_final.jsonl")
    lab = {g: {r["id"]: r["route"] for r in jl(G2 / f"{g}.jsonl") if r.get("route")} for g in ("claude", "gpt54", "gemini_flash")}
    tax = sorted(WORK.glob("taxonomy_v*.json"), key=lambda q: int(q.stem.rsplit("_v", 1)[1]))[-1]
    route_of = {c["name"]: c["route"] for c in json.loads(tax.read_text())["categories"]}
    src, chg = Counter(), Counter()
    for r in rows:
        i = r["id"]
        r["votes_v1"] = r.get("votes")
        votes = {"claude": lab["claude"].get(i), "human_grader_1": lab["gpt54"].get(i), "human_grader_2": lab["gemini_flash"].get(i)}
        got = [v for v in votes.values() if v]
        old = r["route"]
        if r.get("f_has_sheet") or len(got) < 2:
            route, s = old, r.get("label_source", "vote")   # spreadsheets keep their earlier vote (routed by rule)
        else:
            top = Counter(got).most_common(1)[0]
            route, s = (top[0], "vote") if top[1] * 2 > len(got) else (old, "earlier vote (no majority)")
        r["votes"], r["route"], r["label_source"] = votes if got else r.get("votes"), route, s
        cat = r.get("fable_category") or r.get("category")
        r["category"] = cat if cat in (None, "new") or route_of.get(cat) == route else f"other_{route}"
        src[s] += 1
        if route != old:
            chg[f"{old} -> {route}"] += 1
    (WORK / "dataset_final.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    test = {c["id"] for c in json.loads((DOC_QNA / "cases_scope_test.json").read_text())}
    (WORK / "dataset_scopetest.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows if r["id"] in test), encoding="utf-8")
    (WORK / "dataset_nosheet.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows
                                                        if not r.get("f_has_sheet") and r["id"] not in test), encoding="utf-8")
    log(f"vote: label source {dict(src)}; changed against the earlier labels {dict(chg)}")


def scope_eval():
    import copy
    sys.path.insert(0, str(ROUTER))
    sys.path.insert(0, str(DOC_QNA))
    from doc_features import features_from_path
    from predict_fused import FusedRouter
    lab = {r["id"]: r["route"] for r in jl(WORK / "dataset_scopetest.jsonl")}
    cases = [c for c in json.loads((DOC_QNA / "cases_scope_test.json").read_text()) if c["id"] in lab]
    feats = {c["file_path"]: features_from_path(str(DOC_QNA / c["file_path"])) for c in cases}
    probe = next(iter(sorted((DOC_QNA / "dataset/pdfbench/unified/pdfs").rglob("PI_2017.10.04_Automation_FINAL.pdf"))))
    base = features_from_path(str(probe))
    probes = ["How many charts are in the first 10 pages of this report?", "How many charts are there in the whole report?",
              "How many charts are in the report?", "How many figures appear in the first 10 pages?", "How many figures appear in the report?",
              "List every figure caption in the report with its page number.", "List every chapter heading in this report."]
    out, preds = {"n": len(cases)}, []
    for name, path in (("v6", ROUTER / "bundle/v6/models/v6/router"), ("new", MODEL / "router")):
        r = FusedRouter(path)
        res, cnt = {}, Counter()
        for c in cases:
            p = r.p_sandbox(c["test_query"], [feats[c["file_path"]]])
            if name == "new":
                preds.append({"id": c["id"], "route": lab[c["id"]], "p_sandbox": round(p, 4)})
            k = f"{c['source']['scope']}/{c['source']['size']}"
            cnt[(k, "n")] += 1
            cnt[(k, "ok")] += (p > r.threshold) == (lab[c["id"]] == "sandbox")
        for k in ("whole/short", "whole/long", "local/short", "local/long"):
            res[k] = {"n": cnt[(k, "n")], "acc": round(cnt[(k, "ok")] / max(1, cnt[(k, "n")]), 3)}
        res["all"] = {"n": len(cases), "acc": round(sum(cnt[(k, "ok")] for k in res) / max(1, len(cases)), 3)}
        pr = {}
        for q in probes:
            row = {}
            for n_ in (10, 61, 100, 300):
                f = copy.deepcopy(base)
                f["pages"] = n_
                for key in ("est_text_chars", "size_bytes"):
                    if f.get(key):
                        f[key] = int(f[key] * n_ / base["pages"])
                row[str(n_)] = round(r.p_sandbox(q, [f]), 4)
            pr[q] = row
        out[name] = {"threshold": r.threshold, "scope_test": res, "probes": pr}
        log(f"  ScopeTest {name}: " + ", ".join(f"{k} {v['acc']:.1%}" for k, v in res.items()))
    (MODEL / "scope_test.json").write_text(json.dumps(out, indent=1))
    (MODEL / "scope_test_predictions.jsonl").write_text("".join(json.dumps(p) + "\n" for p in preds))


def main():
    if "--from-scope" in sys.argv:   # training already done
        scope_eval()
        ch = "compare_heads.py --data data/combined_v7/dataset_nosheet.jsonl --paraphrases data/paraphrases_v6o --out models/compare_heads_v7 --mlp models/combined_v7"
        sh(f"{PY} -W ignore -u {ch}", "MLP vs trees")
        sh(f"{PY} -W ignore -u {ch} --bench", "MLP vs trees: hosting")
        log("ALL DONE (chain)")
        return
    resume = "--from-costs" in sys.argv   # graders and vote already done
    if not resume:
        graders()
        vote()
    sh(f"{PY} -W ignore -u route_costs.py --data data/combined_v7 > /dev/null", "route costs")
    sh(f"bash /private/tmp/claude-502/-Users-riyaj-atar-Documents-offglide-my-paper/46eda273-68d0-49e2-be93-563778bef4e1/scratchpad/encoder_job/submit_v7.sh",
       "encoder study on the V100 (submitted; runs alongside)", check=False)
    sh(f"{PY} -u train_fused.py --data data/combined_v7/dataset_nosheet.jsonl --out models/combined_v7 --paraphrases data/paraphrases_v6o "
       f"--threshold 0.3333333333", "training + robustness evals")
    scope_eval()
    ch = "compare_heads.py --data data/combined_v7/dataset_nosheet.jsonl --paraphrases data/paraphrases_v6o --out models/compare_heads_v7 --mlp models/combined_v7"
    sh(f"{PY} -W ignore -u {ch}", "MLP vs trees")
    sh(f"{PY} -W ignore -u {ch} --bench", "MLP vs trees: hosting")
    log("ALL DONE (chain); next: encoder results, CSV, agreement, paper metrics, report, bundle")


if __name__ == "__main__":
    main()
