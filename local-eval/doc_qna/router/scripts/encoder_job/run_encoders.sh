#!/usr/bin/env bash
# Encoder study: the same router (train_fused.py) with 16 different text encoders, 3 at a time on one GPU.
# Same data, folds, rewordings and threshold for every encoder; fused network only, no leave-one-source-out.
# Large files (trained models) stay on the volume next to $OUT; $OUT gets only metrics and predictions.
set -uo pipefail
cd router
MODELS="$(dirname "$(dirname "$OUT")")/models"
mkdir -p "$MODELS"
nvidia-smi --query-gpu=name,memory.total --format=csv | tee "$OUT/gpu.txt"
python -c "import torch, transformers; print('torch', torch.__version__, 'transformers', transformers.__version__)" | tee -a "$OUT/gpu.txt"

# name | encoder | encoder learning rate | text prefix
cat > /tmp/encoders.txt <<'EOF'
e5_small|intfloat/multilingual-e5-small|3e-5|query:
granite_107m|ibm-granite/granite-embedding-107m-multilingual|3e-5|
bekko_a8m|hotchpotch/bekko-embedding-v1-a8m|3e-5|
bge_small|BAAI/bge-small-en-v1.5|3e-5|
minilm_l6|sentence-transformers/all-MiniLM-L6-v2|3e-5|
minilm_l3|sentence-transformers/paraphrase-MiniLM-L3-v2|3e-5|
bge_micro|TaylorAI/bge-micro-v2|3e-5|
bert_mini|google/bert_uncased_L-4_H-256_A-4|1e-4|
bert_tiny|google/bert_uncased_L-2_H-128_A-2|1e-4|
potion_multi_128m|static:minishlab/potion-multilingual-128M|1e-3|
ssmrl_multi_64|static:sentence-transformers/static-similarity-mrl-multilingual-v1@64|1e-3|
bekko_static_64|static:hotchpotch/bekko-static-embedding-v1@64|1e-3|
potion_8m|static:minishlab/potion-base-8M|1e-3|
blink_8m|static:minishlab/blink-8M|1e-3|
potion_4m|static:minishlab/potion-base-4M|1e-3|
potion_2m|static:minishlab/potion-base-2M|1e-3|
EOF

train_one() {
  IFS='|' read -r name base lr prefix <<< "$1"
  [[ "$prefix" == "query:" ]] && prefix="query: "   # E5 expects "query: " before the text
  [[ -f "$OUT/$name/metrics.json" ]] && { echo "$name: already done"; return 0; }
  echo "$(date +%T) start $name ($base)"
  if python -u train_fused.py --data data/dataset_nosheet.jsonl --paraphrases data/paraphrases_v6o \
      --out "$MODELS/$name" --threshold 0.3333333333 --no-loso --variants fused \
      --base "$base" --lr "$lr" --text-prefix "$prefix" --extra-eval data/dataset_scopetest.jsonl \
      > "$OUT/$name.log" 2>&1; then
    mkdir -p "$OUT/$name"
    for f in metrics.json meta.json oof_predictions.jsonl paraphrase_predictions.jsonl extra_predictions.jsonl; do
      cp "$MODELS/$name/$f" "$OUT/$name/" 2>/dev/null || true
    done
    du -sm "$MODELS/$name/router" | cut -f1 > "$OUT/$name/router_mb.txt"
    echo "$(date +%T) done $name"
  else
    echo "$(date +%T) FAILED $name (see $name.log)"
  fi
}
export -f train_one
export OUT MODELS
grep -v '^$' /tmp/encoders.txt | xargs -P 3 -I{} bash -c 'train_one "$@"' _ {}
echo "ALL ENCODERS DONE"
ls "$OUT"
