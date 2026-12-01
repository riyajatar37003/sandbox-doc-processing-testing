#!/usr/bin/env bash
# Stage the v7 training rows (new labels) with all 16 encoders and submit to one V100.
set -euo pipefail
J=/private/tmp/claude-502/-Users-riyaj-atar-Documents-offglide-my-paper/46eda273-68d0-49e2-be93-563778bef4e1/scratchpad/encoder_job
R=/Users/riyaj.atar/Documents/offglide/sandbox-doc-processing-testing/local-eval/doc_qna/router
S=$J/stage3
rm -rf "$S"; cp -R "$J/stage" "$S"; cp -R "$J/stage2/router/bert_mini_st" "$S/router/"
cp "$R/train_fused.py" "$R/featurize.py" "$S/router/"
cp "$R/data/combined_v7/dataset_nosheet.jsonl" "$R/data/combined_v7/dataset_scopetest.jsonl" "$S/router/data/"
python3 - "$S/run_encoders.sh" <<'PY'
import sys
from pathlib import Path
p = Path(sys.argv[1]); s = p.read_text()
s = s.replace("bert_mini|google/bert_uncased_L-4_H-256_A-4|1e-4|", "bert_mini|./bert_mini_st|1e-4|")
s = s.replace("train_one() {", "export TORCHDYNAMO_DISABLE=1   # ModernBERT tries torch.compile; the image has no C compiler\n\ntrain_one() {", 1)
p.write_text(s)
PY
grep -c "bert_mini_st\|TORCHDYNAMO_DISABLE" "$S/run_encoders.sh"
cd /Users/riyaj.atar/Documents/offglide/my-paper
EAI_FORWARD_HF=1 EAI_GPU_MODEL=V100 EAI_GPU_MEM=32 gpu/eai_gpu.sh submit router_encoders_v7 "$S" -- bash run_encoders.sh 2>&1 | tr '\r' '\n' | grep -E "^[0-9a-f-]{36}$|name=" | tail -2
