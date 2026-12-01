"""ScopeTest (240 held-out questions) and the probe questions for the final design-C model, scored exactly like design A
in run_v7b.py scope_eval(): features read from the real files, the model's own threshold.

    python scripts/scope_eval_c.py      (writes models/combined_v7_C/scope_test.json and scope_test_predictions.jsonl)
"""

import copy
import json
import sys
from collections import Counter
from pathlib import Path

ROUTER = Path(__file__).resolve().parents[1]
DOC_QNA = ROUTER.parent
sys.path.insert(0, str(ROUTER))
sys.path.insert(0, str(DOC_QNA))
from doc_features import features_from_path  # noqa: E402
from predict_fused import FusedRouter  # noqa: E402

WORK, MODEL = ROUTER / "data/combined_v7", ROUTER / "models/combined_v7_C"
jl = lambda p: [json.loads(l) for l in Path(p).read_text().splitlines() if l.strip()]  # noqa: E731

lab = {r["id"]: r["route"] for r in jl(WORK / "dataset_scopetest.jsonl")}
cases = [c for c in json.loads((DOC_QNA / "cases_scope_test.json").read_text()) if c["id"] in lab]
feats = {c["file_path"]: features_from_path(str(DOC_QNA / c["file_path"])) for c in cases}
probe = next(iter(sorted((DOC_QNA / "dataset/pdfbench/unified/pdfs").rglob("PI_2017.10.04_Automation_FINAL.pdf"))))
base = features_from_path(str(probe))
probes = ["How many charts are in the first 10 pages of this report?", "How many charts are there in the whole report?",
          "How many charts are in the report?", "How many figures appear in the first 10 pages?", "How many figures appear in the report?",
          "List every figure caption in the report with its page number.", "List every chapter heading in this report."]
r = FusedRouter(MODEL / "router")
res, cnt, preds = {}, Counter(), []
for c in cases:
    p = r.p_sandbox(c["test_query"], [feats[c["file_path"]]])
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
out = {"n": len(cases), "new": {"threshold": r.threshold, "scope_test": res, "probes": pr}, "design": "C"}
(MODEL / "scope_test.json").write_text(json.dumps(out, indent=1))
(MODEL / "scope_test_predictions.jsonl").write_text("".join(json.dumps(p) + "\n" for p in preds))
print("ScopeTest C:", {k: v["acc"] for k, v in res.items()})
print("probes C (10 / 300 pages):", {q[:40]: (v["10"], v["300"]) for q, v in pr.items()})
