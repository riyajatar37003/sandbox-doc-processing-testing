"""Branch B: Computational Aesthetics -- thin wrapper around the RELEASED
SlidesGen-Bench `aesthetics_metrics.py`.

WHY A WRAPPER, NOT A REIMPLEMENTATION:
An earlier version of this file hand-reimplemented the paper's four aesthetics
metrics. That reimplementation diverged from the released code in ~12 parameter
values, 3 missing outer weights, and subtle formula scales -- producing numbers
that did not match the paper. The only reliable way to reproduce the paper's
Table 3 methodology is to CALL the released code directly, driven by the released
`aesthetics_config.json`. This module does exactly that, then reshapes the output
into the report format the rest of the pipeline expects.

The one genuinely-additional, non-paper metric ("ours" *) -- whitespace -- is kept
here as a thin extra pass over the same rendered images. It is reported but NOT
folded into the paper's Eq-7 total.

Requires the released `aesthetics_metrics.py` and `aesthetics_config.json` to sit
alongside this file. Visual Rhythm's subband entropy needs `pyrtools`; contrast/
usability uses PP-DocLayout (PaddleOCR) when available and the released code's own
grid fallback otherwise.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import numpy as np
from PIL import Image

import deck_eval.metrics.aesthetics_metrics as _am
from deck_eval.core.config import DEFAULT_AESTHETICS_PARAMS, AestheticsParams

_HERE = os.path.dirname(os.path.abspath(__file__))
_JSON = os.path.join(_HERE, "aesthetics_config.json")

# Metrics the released calculator runs per slide (contrast needs PP-DocLayout if
# present; the released code falls back to its own grid estimate otherwise).
_RELEASED_METRICS = "figure_ground_contrast,color_harmony,colorfulness,subband_entropy"


def _load_released_params():
    """Load the paper's JSON params into the released module's global ScoreParameters
    (this is what makes the released code reproduce Table 3's methodology)."""
    if os.path.exists(_JSON):
        return _am.load_parameters_from_config(_JSON)
    return _am.get_default_parameters()


# ---------------------------------------------------------------------------
# Whitespace ("ours" *, NOT from the paper, NOT in the Eq-7 total)
# ---------------------------------------------------------------------------

def compute_whitespace(img: Image.Image, params: AestheticsParams) -> float:
    """Fraction of the slide that is background ("empty"). Detects the real
    background color from the slide's border frame (robust to solid/gradient/
    picture backgrounds) and counts pixels within an RGB-distance tolerance of
    it as empty. Scored 1.0 in the ideal band, degrading outside it."""
    arr = np.array(img.convert("RGB"))
    h, w = arr.shape[:2]
    bh, bw = max(1, int(h * 0.06)), max(1, int(w * 0.06))
    border = np.concatenate([
        arr[:bh].reshape(-1, 3), arr[-bh:].reshape(-1, 3),
        arr[:, :bw].reshape(-1, 3), arr[:, -bw:].reshape(-1, 3),
    ], axis=0)
    bg = np.median(border, axis=0)
    dist = np.sqrt(np.sum((arr.astype(np.float64) - bg) ** 2, axis=-1))
    ratio = float(np.mean(dist < params.whitespace_bg_luminance_tolerance))

    if params.whitespace_ideal_low <= ratio <= params.whitespace_ideal_high:
        return 1.0
    if ratio < params.whitespace_ideal_low:
        return ratio / params.whitespace_ideal_low
    return max(0.0, 1.0 - (ratio - params.whitespace_ideal_high) / params.whitespace_high_degrade_span)


# ---------------------------------------------------------------------------
# Result container (same shape the rest of the pipeline already consumes)
# ---------------------------------------------------------------------------

@dataclass
class AestheticsResult:
    harmony: Dict[str, Any]
    engagement: Dict[str, Any]
    usability: Dict[str, Any]
    visual_rhythm: Dict[str, Any]
    whitespace: Dict[str, Any]
    total_score: Optional[float]
    released_components: Optional[Dict[str, float]] = None

    def to_dict(self) -> Dict[str, Any]:
        from deck_eval.core.config import rate_against_paper
        out = {
            "harmony": self.harmony, "engagement": self.engagement,
            "usability": self.usability, "visual_rhythm": self.visual_rhythm,
            "whitespace": self.whitespace,
            "total_score": self.total_score,
            "released_components": self.released_components,
        }
        # Paper Table 3 bands are PER-SYSTEM AVERAGES over the 189-doc benchmark,
        # NOT per-deck bounds -- a single deck can legitimately fall outside them.
        # Reported as orientation only, clearly labelled.
        bands = {}
        for m, score in (("harmony", self.harmony.get("score")),
                         ("engagement", self.engagement.get("score")),
                         ("usability", self.usability.get("score")),
                         ("visual_rhythm", self.visual_rhythm.get("score")),
                         ("total_score", self.total_score)):
            b = rate_against_paper(m, score)
            if b is not None:
                b["caveat"] = "paper band = per-system average over 189 docs, not a per-deck bound"
                bands[m] = b
        out["paper_reference"] = bands
        return out


ALL_AESTHETICS_METRICS = frozenset({"harmony", "engagement", "usability", "visual_rhythm", "whitespace"})


def _stage_detection_boxes(image_paths: List[str], layout_boxes, tmp_dir: str) -> List[str]:
    """Lay out <tmp>/slide_images/<stem>.png + <tmp>/detection/<stem>.json so the released
    FigureGroundContrast metric can find the PP-DocLayout boxes (it derives the detection
    path as image.parent.parent/'detection'/stem.json). Returns the staged image paths.
    Images are symlinked, not copied, so this stays cheap for large decks."""
    img_dir = os.path.join(tmp_dir, "slide_images")
    det_dir = os.path.join(tmp_dir, "detection")
    os.makedirs(img_dir, exist_ok=True)
    os.makedirs(det_dir, exist_ok=True)
    staged = []
    for src, boxes in zip(image_paths, layout_boxes or []):
        stem = os.path.splitext(os.path.basename(src))[0]
        dst = os.path.join(img_dir, stem + os.path.splitext(src)[1])
        try:
            os.symlink(os.path.abspath(src), dst)
        except (OSError, NotImplementedError):
            shutil.copy2(src, dst)
        if boxes:
            # PP-DocLayout returns numpy float32 coordinates/scores, which json.dump
            # rejects ("Object of type float32 is not JSON serializable").
            with open(os.path.join(det_dir, stem + ".json"), "w") as fh:
                json.dump({"boxes": boxes}, fh, default=float)
        staged.append(dst)
    return staged


def evaluate_aesthetics(image_paths: List[str],
                         layout_boxes: Optional[List[Optional[List[Dict]]]] = None,
                         params: AestheticsParams = DEFAULT_AESTHETICS_PARAMS,
                         compute: frozenset = ALL_AESTHETICS_METRICS) -> AestheticsResult:
    """Run the RELEASED aesthetics calculator on the slide images, driven by the
    paper's JSON params, and reshape into AestheticsResult.

    `layout_boxes` (PP-DocLayout regions, one list per image) feeds the Usability /
    figure-ground-contrast metric. The released calculator does NOT run PP-DocLayout
    itself -- `FigureGroundContrast._load_detection_boxes()` reads them from a sibling
    `../detection/<stem>.json` beside each image, and falls back to a grid-based
    contrast estimate when that file is absent. The previous docstring claimed the
    calculator detected regions internally, so the boxes were accepted and silently
    dropped: passing --paddleocr produced a usability score bit-identical to the
    fallback. We now write the detection JSONs the calculator looks for.

    `compute` currently gates only whitespace; the released code computes its four
    metrics together in one pass."""

    released_params = _load_released_params()
    calc = _am.SlideAestheticsCalculator()

    with tempfile.TemporaryDirectory() as _det_tmp:
        # Staged paths live only inside this block -- do NOT rebind image_paths, the
        # whitespace pass below reopens the originals after the temp dir is gone.
        calc_paths = (_stage_detection_boxes(list(image_paths), layout_boxes, _det_tmp)
                      if layout_boxes and any(b for b in layout_boxes) else list(image_paths))
        metrics = calc.calculate_presentation_metrics(
            calc_paths, parallel=False, metrics_to_compute=_RELEASED_METRICS,
        )
    agg = metrics.get("aggregated", {})
    total, components = _am.calculate_total_aesthetics_score(agg, params=released_params)

    # Reshape released component scores into the pipeline's per-metric fields.
    # "visual_rhythm" in the paper = entropy component + rmssd component.
    harmony = {"score": components.get("harmony"),
               "raw": agg.get("color_harmony", {}).get("deck_metrics", {})}
    engagement = {"score": components.get("colorfulness"),
                  "raw": {k: agg.get("colorfulness", {}).get(k)
                          for k in ("mean", "std", "pacing_score")}}
    usability = {"score": components.get("contrast"),
                 "raw": agg.get("figure_ground_contrast", {})}
    visual_rhythm = {"score": (components.get("entropy", 0.0) + components.get("rmssd", 0.0)),
                     "entropy_component": components.get("entropy"),
                     "rmssd_component": components.get("rmssd"),
                     "raw": agg.get("visual_hrv", {})}

    # whitespace ("ours" *) -- extra pass, not part of released total
    whitespace = {"score": None}
    if "whitespace" in compute:
        ws = [compute_whitespace(Image.open(p), params) for p in image_paths]
        whitespace = {"mean": float(np.mean(ws)) if ws else 1.0,
                      "per_slide": ws,
                      "score": float(np.mean(ws)) if ws else 1.0}

    return AestheticsResult(
        harmony=harmony, engagement=engagement, usability=usability,
        visual_rhythm=visual_rhythm, whitespace=whitespace,
        total_score=total, released_components=components,
    )
