#!/usr/bin/env bash
# Finish the v7 chain after training: tree comparison, CSV, ScopeTest predictions, grader agreement,
# CPU benchmark of all encoders (+ int8), paper metrics. Nothing else heavy runs meanwhile (clean timings).
set -euo pipefail
cd /Users/riyaj.atar/Documents/offglide/sandbox-doc-processing-testing/local-eval/doc_qna/router
PY=.venv/bin/python
F='it/s|s/it|%\||Loading weights|Writing model|fontTools|NOTE: Redirects'
log() { echo "$(date +%H:%M:%S) $*"; }
CH="compare_heads.py --data data/combined_v6o/dataset_nosheet.jsonl --paraphrases data/paraphrases_v6o --out models/compare_heads_v6o --mlp models/combined_v6o"
log "MLP vs trees: summary";  $PY -W ignore -u $CH --summary-only 2>&1 | grep -vE "$F" | tail -25
log "MLP vs trees: hosting";  $PY -W ignore -u $CH --bench 2>&1 | grep -vE "$F" | tail -8
log "route costs";            $PY -W ignore route_costs.py --data data/combined_v6o > /dev/null
log "CSV";                    $PY -W ignore export_csv.py combined_v6o combined_v6o fused 2>&1 | tail -3
log "ScopeTest predictions of the final model"
$PY -W ignore - <<'PYEOF'
import json, sys
from pathlib import Path
sys.path.insert(0, "bundle/code"); sys.path.insert(0, "..")
from doc_features import features_from_path
from predict_fused import FusedRouter
fr = FusedRouter("models/combined_v6o/router")
rows = [json.loads(l) for l in open("data/combined_v6o/dataset_scopetest.jsonl") if l.strip()]
feats, out = {}, []
for r in rows:
    k = tuple(r["paths"])
    if k not in feats:
        feats[k] = [features_from_path(p) for p in r["paths"]]
    out.append({"id": r["id"], "route": r["route"], "p_sandbox": round(fr.p_sandbox(r["question"], feats[k]), 4)})
Path("models/combined_v6o/scope_test_predictions.jsonl").write_text("".join(json.dumps(o) + "\n" for o in out))
print(len(out), "ScopeTest predictions")
PYEOF
log "grader agreement";      $PY -W ignore grader_agreement.py --work data/combined_v6o --model models/combined_v6o 2>&1 | grep -vE "$F" | tail -16
log "CPU benchmark (16 encoders + int8)"
$PY -W ignore bench_arch.py --data data/combined_v6o --model models/combined_v6o --out models/combined_v6o/encoders_cpu.json 2>&1 | grep -vE "$F"
log "paper metrics"
$PY -W ignore score_router.py --data data/combined_v6o --model models/combined_v6o --encoders models/encoder_study \
    --cpu-bench models/combined_v6o/encoders_cpu.json --csv data/combined_v6o/all_cases.csv \
    --scope-preds models/combined_v6o/scope_test_predictions.jsonl --out models/combined_v6o/paper 2>&1 | grep -vE "$F"
log "FINISH DONE"
