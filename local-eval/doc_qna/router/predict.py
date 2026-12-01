"""Route one turn with a trained router: question + file(s) -> sandbox | direct. No LLM call.

    python predict.py --artifacts artifacts/<name> --question "..." FILE [FILE ...] [--variant gbt_l2]

Router(artifacts).route(question, files) is the same call AO-v2 would make, with
`files` = doc_features dicts (level 1 only is enough for *_l1 variants).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

# Routing must never reach the network: models load from the local cache only.
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

import joblib
import numpy as np

ROUTER = Path(__file__).resolve().parent
sys.path.insert(0, str(ROUTER.parent))
sys.path.insert(0, str(ROUTER))

from doc_features import features_from_path  # noqa: E402
from featurize import columns, feature_row, text_input  # noqa: E402
from train import TextModel, p_sandbox  # noqa: E402


class Router:
    def __init__(self, artifacts, variant: str = None):
        self.dir = Path(artifacts)
        self.meta = json.loads((self.dir / "meta.json").read_text(encoding="utf-8"))
        self.variant = variant or self.meta["chosen_variant"]
        self.cats = self.meta["categories"]
        self.cat_route = self.meta["category_route"]
        self.text = TextModel.load(self.dir / "text_model")
        self.level = 2 if self.variant.endswith("_l2") else 1
        self.tree = (joblib.load(self.dir / f"{self.variant}.joblib")
                     if self.variant.split("_")[0] in ("tree", "gbt") else None)

    def route(self, question: str, files: list) -> dict:
        t0 = time.perf_counter()
        scores = self.text.predict_proba([text_input(question, files)])[0]
        t1 = time.perf_counter()
        if self.variant == "always_sandbox":
            p = 1.0
        elif self.variant == "text_only":
            p = float(sum(s for s, c in zip(scores, self.cats) if self.cat_route[c] == "sandbox"))
        else:
            feats = feature_row(files, self.level)
            x = np.array([[*scores, *[np.nan if feats[c] is None else float(feats[c]) for c in columns(self.level)]]])
            p = float(p_sandbox(self.tree, x)[0])
        t2 = time.perf_counter()
        best = int(np.argmax(scores))
        return {
            "route": "sandbox" if p > self.meta["threshold"] else "direct",
            "p_sandbox": round(p, 4),
            "category": self.cats[best],
            "category_score": round(float(scores[best]), 4),
            "variant": self.variant,
            "text_ms": round((t1 - t0) * 1000, 1),
            "tree_ms": round((t2 - t1) * 1000, 2),
        }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--artifacts", type=Path, required=True)
    ap.add_argument("--question", required=True)
    ap.add_argument("--variant", default=None, help="default: the variant train.py chose")
    ap.add_argument("files", nargs="+")
    a = ap.parse_args()
    t0 = time.perf_counter()
    files = [features_from_path(p) for p in a.files]
    features_ms = round((time.perf_counter() - t0) * 1000, 1)
    router = Router(a.artifacts, a.variant)
    print(json.dumps({**router.route(a.question, files), "features_ms": features_ms}, indent=1))


if __name__ == "__main__":
    main()
