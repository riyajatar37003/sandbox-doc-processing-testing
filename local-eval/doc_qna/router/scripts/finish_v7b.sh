#!/usr/bin/env bash
# Final steps of v7 (rule-v2 labels): 8-bit check, CSV, grader agreement, paper metrics, report, README, bundle/v7.
set -euo pipefail
R=/Users/riyaj.atar/Documents/offglide/sandbox-doc-processing-testing/local-eval/doc_qna/router
S=/private/tmp/claude-502/-Users-riyaj-atar-Documents-offglide-my-paper/46eda273-68d0-49e2-be93-563778bef4e1/scratchpad
cd "$R"
PY=.venv/bin/python
F='it/s|s/it|%\||Loading weights|Writing model|fontTools|NOTE: Redirects'
log() { echo "$(date +%H:%M:%S) $*"; }

log "8-bit check of the v7 model"
$PY -W ignore bench_arch.py --data data/combined_v7 --model models/combined_v7 --only none --out models/combined_v7/encoders_cpu_int8.json 2>&1 | grep -vE "$F" | tail -2
$PY - <<'PYEOF'
import json
a = json.load(open("models/combined_v6o/encoders_cpu.json"))          # architecture timings (do not depend on labels)
b = json.load(open("models/combined_v7/encoders_cpu_int8.json"))
a["results"] = [r for r in a["results"] if r["name"] != "bge_small_int8"] + b["results"]
json.dump(a, open("models/combined_v7/encoders_cpu.json", "w"), indent=1)
print("CPU benchmark merged:", len(a["results"]), "entries")
PYEOF
log "CSV";              ROUTER_GRADERS=data/graders_v2 $PY -W ignore export_csv.py combined_v7 combined_v7 fused 2>&1 | tail -3
log "grader agreement"; $PY -W ignore grader_agreement.py --work data/combined_v7 --model models/combined_v7 --graders-dir data/graders_v2 2>&1 | grep -vE "$F" | tail -16
log "paper metrics"
$PY -W ignore score_router.py --data data/combined_v7 --model models/combined_v7 --encoders models/encoder_study_v7 \
    --cpu-bench models/combined_v7/encoders_cpu.json --csv data/combined_v7/all_cases.csv \
    --scope-preds models/combined_v7/scope_test_predictions.jsonl --graders-dir data/graders_v2 --out models/combined_v7/paper 2>&1 | grep -vE "$F"
log "report"
cp scripts/report/report_data_v7.py scripts/report/make_report_v7.py scripts/report/make_readme_v7.py "$S/report/"
( cd "$S/report" && "$R/.venv/bin/python" -W ignore report_data_v7.py 2>&1 | tail -1 && ../rptenv/bin/python make_report_v7.py router_report_v7.pdf 2>&1 | tail -1 \
  && "$R/.venv/bin/python" make_readme_v7.py )
log "bundle"
$PY build_bundle_v7.py --report "$S/report/router_report_v7.pdf" --readme bundle/README_v7.md 2>&1 | tail -1
cp ../claude_judge.py bundle/v7/code/pipeline/ && rm -f bundle/README_v7.md
cp "$S/report/router_report_v7.pdf" scripts/report/ 2>/dev/null || true
log "FINISH V7B DONE"
