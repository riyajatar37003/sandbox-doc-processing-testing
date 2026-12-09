"""Text-region layout detection via PaddleOCR's PP-DocLayout model.

Source: SlidesGen-Bench `eval/paddle_layout_detection.py`, trimmed to a single-image
API (dropped the batch directory-walking over `{product}/{difficulty}/{topic}/.../
slide_images` folders -- that part was purely benchmark-directory-specific).

Per the paper (Appendix K / Section 2.3, Cui et al. 2025, arXiv:2507.05595), this is
the layout model that locates text bounding boxes for the Usability metric's
figure-ground contrast check.

Model weights (124 MB) are VENDORED in this repo at `models/PP-DocLayout_plus-L/`, so no
download happens on first use. Resolution order:
  1. $PPTX_EVAL_LAYOUT_MODEL_DIR, if set
  2. <repo>/models/PP-DocLayout_plus-L
  3. model_name -> paddleocr downloads to ~/.paddlex (original behaviour, network needed)
"""

from __future__ import annotations

import os
import sys
from typing import Dict, List, Optional

_MODEL_NAME = "PP-DocLayout_plus-L"
# deck_eval/metrics/layout_detection.py -> up 3 levels = repo root
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_VENDORED_DIR = os.path.join(_REPO_ROOT, "models", _MODEL_NAME)
_model = None


def _resolve_model_dir() -> Optional[str]:
    """Local weights directory, or None to fall back to paddleocr's own download."""
    override = os.environ.get("PPTX_EVAL_LAYOUT_MODEL_DIR")
    for cand in (override, _VENDORED_DIR):
        # inference.json is the weights manifest -- a bare directory is not enough
        if cand and os.path.isfile(os.path.join(cand, "inference.json")):
            return cand
    return None


def _get_model():
    global _model
    if _model is None:
        from paddleocr import LayoutDetection
        model_dir = _resolve_model_dir()
        if model_dir:
            print(f"[layout_detection] using vendored weights: {model_dir}", file=sys.stderr)
            _model = LayoutDetection(model_dir=model_dir)
        else:
            print(f"[layout_detection] no local weights found at {_VENDORED_DIR}; "
                  f"paddleocr will download {_MODEL_NAME} to ~/.paddlex", file=sys.stderr)
            _model = LayoutDetection(model_name=_MODEL_NAME)
    return _model


def detect_layout_boxes(image_path: str) -> Optional[List[Dict]]:
    """Returns detection boxes as [{"label": str, "coordinate": [x1,y1,x2,y2], "score": float}, ...],
    or None if PaddleOCR isn't installed / the model can't be loaded (caller should
    fall back to the aesthetics module's grid-based contrast estimate).

    On failure, the real reason (e.g. "No module named 'paddleocr'" vs. some other
    load/predict error) is printed to stderr here rather than swallowed -- eval_ppt.py's
    "unavailable/failed" log line only says every slide failed, not why, which took
    manually reproducing the ImportError to diagnose once already."""

    try:
        model = _get_model()
    except ImportError as exc:
        print(f"[layout_detection] paddleocr not installed: {exc}", file=sys.stderr)
        return None
    except Exception as exc:
        print(f"[layout_detection] model load failed: {exc}", file=sys.stderr)
        return None

    try:
        results = model.predict(image_path)
    except Exception as exc:
        print(f"[layout_detection] predict() failed on {image_path}: {exc}", file=sys.stderr)
        return None

    boxes: List[Dict] = []
    for res in results:
        for box in res.get("boxes", []):
            boxes.append({
                "label": box.get("label"),
                "coordinate": box.get("coordinate"),
                "score": box.get("score"),
            })
    return boxes
