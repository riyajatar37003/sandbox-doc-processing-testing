"""New look-alike questions for the 997 Internal + benchmark questions, written on public files the 997 never use.

Each question was written after opening its file, in the styles the router missed on the 997 (formulas worded like
lookups, totals / averages / percentage changes, rankings by a computed value, whole-file counts, loose split
requests, documents named instead of "this document") plus reading look-alikes with the same words. No sentence was
copied from the 997: questions closer than SIM_MAX to any of the 997 are dropped here.

Labels come from the same three graders and the same written rule (grade_routes.RULE_V2) as every other question;
the graders see what they saw for the other written questions: the question, the file statistics and the note
"not run (a question written for this file; judge only what it needs)".

    python scripts/newstyle_build.py merge  --raw DIR     # DIR/batch_*.jsonl -> data/newstyle/questions.jsonl
    python scripts/newstyle_build.py grade                # three graders -> data/newstyle/graders/<grader>.jsonl
    python scripts/newstyle_build.py assemble             # vote + file statistics -> data/newstyle/rows.jsonl,
                                                          #   data/newstyle/dataset_plus_new.jsonl (v7 rows + new rows)
"""

import argparse
import difflib
import hashlib
import json
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROUTER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROUTER))
sys.path.insert(0, str(ROUTER.parent))
import grade_routes as GR  # noqa: E402
import labeler as L  # noqa: E402
from featurize import columns, feature_row, group_key, text_input  # noqa: E402

OUT = ROUTER / "data/newstyle"          # round 2: --out-dir data/newstyle_r2 --prefix NewStyle2 --base data/newstyle/dataset_plus_new.jsonl
V7 = ROUTER / "data/combined_v7/dataset_nosheet.jsonl"
BASE = V7                                # rows the new ones are appended to (and checked against for duplicates)
PREFIX = "NewStyle"
HOLD = ROUTER / "data/combined_v7/holdout_997_ids.txt"
GRADERS = (("claude", 3), ("gpt54", 4), ("gemini_flash", 4))
VOTE_NAME = {"claude": "claude", "gpt54": "human_grader_1", "gemini_flash": "human_grader_2"}
NOTE = "not run (a question written for this file; judge only what it needs)"
BANNED = re.compile(r"\b(python|script|sandbox|programmatic\w*|write (some )?code|run (some )?code|write a program)\b", re.I)
SIM_MAX = 0.8
RULE = "v2"                            # grading rule; v3 labels go to <out>/graders_v3
jl = lambda p: [json.loads(l) for l in Path(p).read_text(encoding="utf-8").splitlines() if l.strip()]  # noqa: E731
norm = lambda s: re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", s.lower())).strip()  # noqa: E731

CAT = {("sandbox", "produce_or_modify_file"): "produce_new_files", ("sandbox", "count_many"): "exact_count_over_many_items",
       ("sandbox", "distinct_values"): "distinct_values_across_long_document",
       ("sandbox", "aggregate_many"): "aggregate_many_values_across_document",
       ("direct", "lookup"): "lookup_stated_text_in_document", ("direct", "count_many"): "small_count_of_visible_items",
       ("direct", "distinct_values"): "collect_small_set_of_distinct_values",
       ("direct", "summarise_explain"): "explain_compare_or_synthesise_document_content"}


def files_of(path):
    return L.case_files({}, [path])


def merge(raw: Path):
    hold = {l.strip() for l in HOLD.read_text().splitlines() if l.strip()}
    ref = [norm(r["question"]) for r in jl(V7) if r["id"] in hold]
    seen, out, drop = {norm(r["question"]) for r in jl(BASE)}, [], Counter()
    for f in sorted(raw.glob("batch_*.jsonl")):
        for q in jl(f):
            text = re.sub(r"\s+", " ", (q.get("question") or "")).strip()
            n = norm(text)
            if not text or not Path(q.get("path", "")).exists() or q.get("intended") not in ("code", "reading"):
                drop["bad row"] += 1
                continue
            if BANNED.search(text):
                drop["banned word"] += 1
                continue
            if n in seen:
                drop["duplicate"] += 1
                continue
            sm = difflib.SequenceMatcher(a=n, autojunk=False)
            best = 0.0
            for r in ref:
                sm.set_seq2(r)
                if sm.real_quick_ratio() >= SIM_MAX and sm.quick_ratio() >= SIM_MAX:
                    best = max(best, sm.ratio())
            if best >= SIM_MAX:
                drop["too close to a 997 question"] += 1
                continue
            seen.add(n)
            stem = hashlib.md5(q["path"].encode()).hexdigest()[:8]
            k = sum(1 for x in out if x["path"] == q["path"]) + 1
            out.append({"id": f"{PREFIX}__{stem}_q{k}", "question": text, "path": q["path"], "intended": q["intended"],
                        "need_operation": q.get("need_operation"), "need_scope": q.get("need_scope"),
                        "answer_hint": q.get("answer_hint"), "kind": q.get("kind")})
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "questions.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in out), encoding="utf-8")
    print(f"{len(out)} questions kept ({Counter(x['intended'] for x in out)}), dropped {dict(drop)} -> {OUT / 'questions.jsonl'}")


def grade():
    qs = jl(OUT / "questions.jsonl")
    F = {}
    for q in qs:
        if q["path"] not in F:
            F[q["path"]] = files_of(q["path"])
    turns = [{"id": q["id"], "prompt": L.case_prompt({"query": q["question"], "run_lost": True, "run_note": NOTE, "gold_answer": ""},
                                                    F[q["path"]], None)} for q in qs]
    GR.RULE = RULE
    system = GR.system_prompt()
    GDIR.mkdir(parents=True, exist_ok=True)

    def run(g, workers):
        out = GDIR / f"{g}.jsonl"
        for _ in range(3):   # retry questions a grader left out of its reply
            done = {r["id"] for r in jl(out) if r.get("route")} if out.exists() else set()
            todo = [t for t in turns if t["id"] not in done]
            if not todo:
                break
            batches = [todo[i:i + GR.BATCH] for i in range(0, len(todo), GR.BATCH)]
            with ThreadPoolExecutor(workers) as ex:
                for fut in as_completed([ex.submit(GR.one, g, b, system) for b in batches]):
                    try:
                        recs = fut.result()
                    except Exception as e:  # noqa: BLE001
                        print(f"  {g}: call failed: {type(e).__name__}: {str(e)[:120]}", flush=True)
                        continue
                    with out.open("a", encoding="utf-8") as fh:
                        fh.write("".join(json.dumps(r) + "\n" for r in recs))
        n = len({r["id"] for r in jl(out) if r.get("route")}) if out.exists() else 0
        print(f"  {VOTE_NAME[g]}: {n}/{len(turns)} labelled", flush=True)

    with ThreadPoolExecutor(len(GRADERS)) as ex:
        list(ex.map(lambda gw: run(*gw), GRADERS))


def assemble():
    qs = jl(OUT / "questions.jsonl")
    lab = {g: {r["id"]: r["route"] for r in jl(GDIR / f"{g}.jsonl") if r.get("route")} for g, _ in GRADERS}
    rows, skip, agree = [], Counter(), Counter()
    F = {}
    for q in qs:
        votes = {VOTE_NAME[g]: lab[g].get(q["id"]) for g, _ in GRADERS}
        got = [v for v in votes.values() if v]
        if len(got) < 2:
            skip["fewer than 2 labels"] += 1
            continue
        top, n = Counter(got).most_common(1)[0]
        if n * 2 <= len(got):
            skip["no majority"] += 1
            continue
        route = top
        agree["intended " + q["intended"] + " -> " + route] += 1
        if q["path"] not in F:
            F[q["path"]] = files_of(q["path"])
        files = F[q["path"]]
        feats = feature_row(files, level=2)
        op = q.get("need_operation")
        rows.append({"id": q["id"], "question": q["question"], "text_input": text_input(q["question"], files),
                     "group": group_key(files), "paths": [q["path"]], "files": [f.get("name") for f in files],
                     "category": CAT.get((route, op), f"other_{route}"), "route": route, "source": PREFIX,
                     "label_source": "vote", "votes": votes, "need_operation": op, "need_scope": q.get("need_scope"),
                     "intended": q["intended"], **{f"f_{k}": feats.get(k) for k in columns(2)}})
    (OUT / ("rows_v3.jsonl" if RULE == "v3" else "rows.jsonl")).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    base = BASE.read_text(encoding="utf-8")
    (OUT / DATASET_OUT).write_text(base + "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    hold = {l.strip() for l in HOLD.read_text().splitlines() if l.strip()}
    g997 = {r["group"] for r in jl(V7) if r["id"] in hold}
    clash = sum(r["group"] in g997 for r in rows)
    print(f"{len(rows)} rows ({Counter(r['route'] for r in rows)}), skipped {dict(skip)}; written vs label {dict(agree)}; "
          f"rows on a 997 file: {clash}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["merge", "grade", "assemble"])
    ap.add_argument("--raw", type=Path)
    ap.add_argument("--out-dir", type=Path, default=OUT)
    ap.add_argument("--prefix", default=PREFIX)
    ap.add_argument("--base", type=Path, default=BASE)
    ap.add_argument("--rule", choices=["v2", "v3"], default="v2")
    ap.add_argument("--dataset-out", default="dataset_plus_new.jsonl")
    a = ap.parse_args()
    OUT, PREFIX, BASE = (ROUTER / a.out_dir if not a.out_dir.is_absolute() else a.out_dir), a.prefix, \
        (ROUTER / a.base if not a.base.is_absolute() else a.base)
    RULE, DATASET_OUT = a.rule, a.dataset_out
    GDIR = OUT / ("graders_v3" if RULE == "v3" else "graders")
    merge(a.raw) if a.step == "merge" else grade() if a.step == "grade" else assemble()
