"""v8 labels: grading rule v3 (grade_routes.RULE_V3) asks the three graders which route gives this user the best answer,
judged from the question's intent and the file as described, with no fixed cut-offs (v2 was a checklist with page and
value counts and "file size is never a reason"). Every non-spreadsheet question is re-labelled, including the round 1
and round 2 new questions; spreadsheets stay on the sandbox by the user's rule. Final label = majority of the three.

    python scripts/run_v8.py graders     # data/graders_v3/<grader>.jsonl, data/newstyle*/graders_v3/
    python scripts/run_v8.py vote        # data/combined_v8/ (copy of combined_v7 with the v3 votes) + dataset_plus_new.jsonl
    python scripts/run_v8.py all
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
OLD, WORK = ROUTER / "data/combined_v7", ROUTER / "data/combined_v8"
G3 = ROUTER / "data/graders_v3"
ROUNDS = (("data/newstyle", "NewStyle", "data/combined_v7/dataset_nosheet.jsonl"),
          ("data/newstyle_r2", "NewStyle2", "data/newstyle/dataset_plus_new.jsonl"),
          ("data/newstyle_r3", "NewStyle3", "data/newstyle_r2/dataset_plus_new.jsonl"))
GRADERS = (("claude", 3), ("gpt54", 4), ("gemini_flash", 4))
NAME = {"claude": "claude", "gpt54": "human_grader_1", "gemini_flash": "human_grader_2"}
NOISE = "grep --line-buffered -v -i -E 'warn|MuPDF|https?://|invalid pdf|startxref|Object Streams'"


def log(m):
    print(time.strftime("%H:%M:%S"), m, flush=True)


def jl(p):
    p = Path(p)
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []


def graders():
    log("start: three graders, rule v3, every non-spreadsheet question")
    (ROUTER / "runs").mkdir(exist_ok=True)
    procs = [subprocess.Popen(["bash", "-c", f"{PY} -W ignore -u grade_routes.py {g} --rule v3 --workers {w} 2>&1 | {NOISE} "
                               f"> runs/grade_v3_{g}.log"], cwd=ROUTER) for g, w in GRADERS]
    procs += [subprocess.Popen(["bash", "-c", f"{PY} -W ignore -u scripts/newstyle_build.py grade --rule v3 --out-dir {d} "
                                f"--prefix {p} --base {b} 2>&1 | {NOISE} > runs/grade_v3_{p}.log"], cwd=ROUTER) for d, p, b in ROUNDS]
    for p in procs:
        p.wait()
    for _ in range(2):  # questions a grader left out of its reply
        for g, _w in GRADERS:
            subprocess.run(["bash", "-c", f"{PY} -W ignore -u grade_routes.py {g} --rule v3 --workers 2 2>&1 | tail -1"], cwd=ROUTER)
    for g, _w in GRADERS:
        log(f"  {NAME[g]}: {len({r['id'] for r in jl(G3 / f'{g}.jsonl') if r.get('route')})} labels")
    log("done: graders")


def vote():
    if WORK.exists():
        shutil.rmtree(WORK)
    shutil.copytree(OLD, WORK, ignore=shutil.ignore_patterns("*.csv"))
    rows = jl(OLD / "dataset_final.jsonl")
    lab = {g: {r["id"]: r["route"] for r in jl(G3 / f"{g}.jsonl") if r.get("route")} for g, _ in GRADERS}
    tax = sorted(WORK.glob("taxonomy_v*.json"), key=lambda q: int(q.stem.rsplit("_v", 1)[1]))[-1]
    route_of = {c["name"]: c["route"] for c in json.loads(tax.read_text())["categories"]}
    src, chg = Counter(), Counter()
    for r in rows:
        i = r["id"]
        r["votes_v2"] = r.get("votes")
        votes = {NAME[g]: lab[g].get(i) for g, _ in GRADERS}
        got = [v for v in votes.values() if v]
        old = r["route"]
        if r.get("f_has_sheet"):
            route, s = old, r.get("label_source", "vote")      # spreadsheets: sandbox by the user's rule
        elif len(got) < 2:
            route, s = old, "v2 vote (fewer than 2 v3 labels)"
        else:
            top = Counter(got).most_common(1)[0]
            route, s = (top[0], "vote") if top[1] * 2 > len(got) else (old, "v2 vote (no v3 majority)")
        r["votes"], r["route"], r["label_source"] = votes if got else r.get("votes"), route, s
        cat = r.get("fable_category") or r.get("category")
        r["category"] = cat if cat in (None, "new") or route_of.get(cat) == route else f"other_{route}"
        src[s] += 1
        if route != old:
            chg[f"{old} -> {route}"] += 1
    (WORK / "dataset_final.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    test = {c["id"] for c in json.loads((DOC_QNA / "cases_scope_test.json").read_text())}
    (WORK / "dataset_scopetest.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows if r["id"] in test),
                                                  encoding="utf-8")
    nosheet = [r for r in rows if not r.get("f_has_sheet") and r["id"] not in test]
    (WORK / "dataset_nosheet.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in nosheet), encoding="utf-8")
    log(f"v7 rows: label source {dict(src)}; changed {dict(chg)}")
    extra, nchg = [], Counter()
    for d, p, b in ROUNDS:
        subprocess.run(["bash", "-c", f"{PY} -W ignore scripts/newstyle_build.py assemble --rule v3 --out-dir {d} --prefix {p} "
                       f"--base {b} --dataset-out dataset_v3_scratch.jsonl 2>&1 | {NOISE} | tail -1"], cwd=ROUTER, check=True)
        old = {r["id"]: r["route"] for r in jl(ROUTER / d / "rows.jsonl")}
        new = jl(ROUTER / d / "rows_v3.jsonl")
        for r in new:
            if r["id"] in old and old[r["id"]] != r["route"]:
                nchg[f"{old[r['id']]} -> {r['route']}"] += 1
        extra += new
        (ROUTER / d / "dataset_v3_scratch.jsonl").unlink(missing_ok=True)
    (WORK / "dataset_plus_new.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in nosheet + extra),
                                                 encoding="utf-8")
    log(f"new questions: {len(extra)} rows ({Counter(r['route'] for r in extra)}), changed {dict(nchg)}; "
        f"dataset_plus_new: {len(nosheet) + len(extra)} rows ({Counter(r['route'] for r in nosheet + extra)})")


if __name__ == "__main__":
    step = sys.argv[1] if len(sys.argv) > 1 else "all"
    if step in ("graders", "all"):
        graders()
    if step in ("vote", "all"):
        vote()
