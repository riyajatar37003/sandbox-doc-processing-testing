"""After the main (bge-small) training: train the same router with multilingual-e5-small, then benchmark both.

1. wait until models/combined_v6o/metrics.json exists (bge-small training finished; data and rewordings ready)
2. train_fused.py with --base intfloat/multilingual-e5-small --text-prefix "query: " (fused only, no LOSO)
3. wait until the main chain is done (so nothing else runs during timing), then bench_encoders.py on both
"""

import subprocess
import sys
import time
from pathlib import Path

ROUTER = Path("/Users/riyaj.atar/Documents/offglide/sandbox-doc-processing-testing/local-eval/doc_qna/router")
PY = str(ROUTER / ".venv/bin/python")
MAIN, E5, DATA = ROUTER / "models/combined_v6o", ROUTER / "models/combined_v6o_e5", ROUTER / "data/combined_v6o"
FILTER = "'it/s|s/it|%\\||Loading weights|Writing model|fontTools|Ignoring wrong|invalid pdf|startxref|Object Streams'"


def log(m):
    print(time.strftime("%H:%M:%S"), m, flush=True)


def run(cmd, what):
    log(f"start: {what}")
    r = subprocess.run(["bash", "-o", "pipefail", "-c", cmd + f" 2>&1 | grep --line-buffered -vE {FILTER}"], cwd=ROUTER)
    if r.returncode:
        sys.exit(f"{what} failed (rc={r.returncode})")
    log(f"done: {what}")


log("waiting for the bge-small training to finish")
while not (MAIN / "metrics.json").exists():
    time.sleep(60)
if not (E5 / "metrics.json").exists():
    run(f"{PY} -u train_fused.py --data data/combined_v6o/dataset_nosheet.jsonl --paraphrases data/paraphrases_v6o "
        f"--out models/combined_v6o_e5 --threshold 0.3333333333 --no-loso --variants fused "
        f"--base intfloat/multilingual-e5-small --text-prefix 'query: '", "e5-small training")
log("waiting for the main chain to finish before timing")
while "ALL DONE" not in (ROUTER / "runs/run_v6o.log").read_text(errors="replace"):
    time.sleep(60)
run(f"{PY} -W ignore bench_encoders.py --models models/combined_v6o models/combined_v6o_e5 --data data/combined_v6o "
    f"--out models/combined_v6o/encoders.json", "bge-small vs e5-small benchmark")
log("E5 DONE")
