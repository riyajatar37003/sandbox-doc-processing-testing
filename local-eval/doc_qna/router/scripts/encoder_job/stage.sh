#!/usr/bin/env bash
# Build the code dir pushed to the cluster: training code, case files (for source names), and the training rows.
set -euo pipefail
J=/private/tmp/claude-502/-Users-riyaj-atar-Documents-offglide-my-paper/46eda273-68d0-49e2-be93-563778bef4e1/scratchpad/encoder_job
D=/Users/riyaj.atar/Documents/offglide/sandbox-doc-processing-testing/local-eval/doc_qna
R=$D/router
S=$J/stage
rm -rf "$S"; mkdir -p "$S/router/data/paraphrases_v6o"
cp "$J/run_encoders.sh" "$J/requirements.txt" "$D/doc_features.py" "$S/"
cp "$D"/cases*.json "$S/"
cp "$R/train_fused.py" "$R/featurize.py" "$S/router/"
cp "$R/data/combined_v6o/dataset_nosheet.jsonl" "$R/data/combined_v6o/dataset_scopetest.jsonl" "$S/router/data/"
cp "$R/data/paraphrases_v6o/train.jsonl" "$R/data/paraphrases_v6o/test.jsonl" "$S/router/data/paraphrases_v6o/"
du -sh "$S"; find "$S" -type f | wc -l
