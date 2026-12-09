"""Central configuration and paper-sourced constants for the PPTX eval pipeline.

Every constant here is annotated with its source: either an equation/table number
from SlidesGen-Bench (arXiv:2601.09487v2) or a "released-code default" note when the
public `aesthetics_metrics.py` implementation uses a different parameterization than
the appendix table (the appendix's Table 10/13 sigma values are expressed on a
different distance scale than the actual HSV-degree distances the released code
computes; we keep the released code's working defaults since they are what actually
produced the paper's reported numbers).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

# Load .env from the same directory as this file (gitignored, never committed)
_env_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
if os.path.exists(_env_file):
    with open(_env_file) as _f:
        for _line in _f:
            _line = _line.strip()
            if _line and not _line.startswith("#") and "=" in _line:
                _k, _v = _line.split("=", 1)
                os.environ.setdefault(_k.strip(), _v.strip())


# ---------------------------------------------------------------------------
# Branch B: Computational Aesthetics (Eq 1-7, Tables 9-13)
# ---------------------------------------------------------------------------

@dataclass
class AestheticsParams:
    """Mirrors the released SlidesGen-Bench `aesthetics_metrics.py` ScoreParameters
    EXACTLY (field names and formula roles), with values from the released
    `aesthetics_config.json` -- the config that actually produced the paper's
    Table 3 numbers. Do NOT substitute the code's dataclass defaults: the JSON
    OVERRIDES them, and using the bare defaults yields scores far outside the
    paper's reported ranges (harmony went positive instead of negative, etc.).

    Every score = outer_weight * (inner combination). The outer weights
    (weight_contrast, weight_colorfulness, weight_harmony, weight_subband_entropy)
    are NOT optional scale factors -- they set each metric's contribution to the
    Eq-7 total, and the four metrics are deliberately on different scales."""

    # --- Figure-ground contrast / Usability (Eq 4) ---
    # score = weight_contrast * mean_contrast
    weight_contrast: float = 7.0            # JSON (code default 20.0 is NOT used)
    usability_max_contrast: float = 21.0    # WCAG max ratio -> ln(21) log-normalization
    usability_text_labels: tuple = (        # PP-DocLayout labels treated as text regions
        "text", "doc_title", "figure_title", "footer", "paragraph_title",
    )

    # --- Colorfulness / Engagement (Eq 2, Eq 3) ---
    # score = weight_colorfulness * (weight_colorfulness_score * mean_gaussian
    #                                + weight_colorfulness_pacing * pacing_gaussian)
    weight_colorfulness: float = 10.0       # JSON outer weight
    weight_colorfulness_score: float = 0.55 # JSON
    weight_colorfulness_pacing: float = 0.5 # JSON
    w_colorfulness_mean: float = 26.0       # JSON: Gaussian center for mean colorfulness
    w_colorfulness_std: float = 40.0        # JSON: Gaussian spread for mean
    w_colorfulness_target: float = 15.0     # JSON: Gaussian center for pacing (sigma of colorfulness)
    w_colorfulness_target_std: float = 6.0  # JSON: Gaussian spread for pacing
    engagement_colorfulness_alpha: float = 0.3  # Hasler & Suesstrunk alpha (hardcoded in released code)

    # --- Color harmony (Eq 1, Eq 13) ---
    # slide_score = exp(-D_bar^2 / (2*harmony_sigma^2))    [D_bar is a DEGREE-scale
    #   saturation-weighted hue distance, ~0-180; the tiny sigma makes mean_score
    #   ~0 for real slides, so harmony is dominated by the -deck*std penalty ->
    #   NEGATIVE values, matching Table 3's -0.35..-2.15]
    # score = weight_harmony * (weight_harmony_mean * mean_score
    #                           - weight_harmony_deck * deck_std)
    weight_harmony: float = 0.4             # JSON outer weight (was MISSING in my version)
    weight_harmony_mean: float = 5.0        # JSON
    weight_harmony_deck: float = 20.0       # JSON (code default 100.0 not used; my 30.0 was wrong)
    harmony_sigma: float = 0.0005           # JSON (my 12.0 was 24,000x too large)
    harmony_saturation_min: float = 0.1     # exclude achromatic pixels

    # --- Subband entropy / Visual Rhythm entropy component (Eq 10, Eq 19, Table 8) ---
    # entropy_score = weight_subband_entropy * weight_subband_entropy_score * gaussian
    weight_subband_entropy: float = 0.08    # JSON (also used as the RMSSD outer weight below)
    weight_subband_entropy_score: float = 100.0  # JSON
    w_subband_entropy_mean: float = 5.4     # JSON: Gaussian center
    w_subband_entropy_std: float = 1.6      # JSON: Gaussian spread
    rhythm_pyramid_levels: int = 3          # L (Rosenholtz)
    rhythm_orientations: int = 4            # K
    rhythm_weight_luminance: float = 0.84   # w_L
    rhythm_weight_chrominance: float = 0.08 # w_ab per channel
    rhythm_zero_threshold: float = 0.008    # tau_0

    # --- Visual HRV / RMSSD pacing (Eq 5, Eq 6, Table 11) ---
    # rmssd_score = weight_subband_entropy * 100 * (1 - min(1, |rmssd - target|/halfwidth))
    weight_target_rmssd: float = 0.03       # JSON: target RMSSD (tau)
    weight_target_halfwidth: float = 0.21   # JSON: tau_w
    se_k: float = 1.5                       # JSON: sigmoid slope for entropy->[0,1]
    se_mu: float = 2.1                      # JSON: sigmoid midpoint (my 5.5 was wrong)
    rhythm_min_slides_for_rmssd: int = 5    # N >= 5 (paper Sec 2.1 filter)
    rhythm_overload_window: int = 3         # w (Appendix F.5) -- used for the reported
    rhythm_overload_threshold: float = 0.75 # theta   overload_count diagnostic; the released
    rhythm_overload_penalty: float = 0.0    # p       compute_score does NOT subtract an overload
                                            #         penalty, so default 0.0 keeps parity.

    # --- Whitespace ("ours" *, NOT from the paper, NOT in the Eq-7 total) ---
    whitespace_ideal_low: float = 0.15
    whitespace_ideal_high: float = 0.30
    whitespace_high_degrade_span: float = 0.40
    whitespace_bg_luminance_tolerance: int = 45  # RGB distance from detected border bg

    @classmethod
    def from_json_file(cls, config_path: str) -> "AestheticsParams":
        """Load values from the released aesthetics_config.json ('parameters' key),
        keeping any field the JSON doesn't mention at the dataclass default."""
        import json as _json
        with open(config_path, "r", encoding="utf-8") as f:
            data = _json.load(f)
        params_data = data.get("parameters", data)
        known = {fld.name for fld in cls.__dataclass_fields__.values()}
        return cls(**{k: v for k, v in params_data.items() if k in known})


import os as _os
_AESTHETICS_JSON = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "aesthetics_config.json")
if _os.path.exists(_AESTHETICS_JSON):
    DEFAULT_AESTHETICS_PARAMS = AestheticsParams.from_json_file(_AESTHETICS_JSON)
else:
    DEFAULT_AESTHETICS_PARAMS = AestheticsParams()


# ---------------------------------------------------------------------------
# Paper reference ranges (SlidesGen-Bench Table 3, 11 evaluated systems).
# Observed min/median/max of each aesthetics component. The metrics are NOT 0-1;
# each has its own paper scale, so a bare score is meaningless without this. Use
# these to judge a deck: >= median = competitive, < min = poor. For harmony,
# values are negative and LESS-negative is better (so "max" -0.35 is the best).
# ---------------------------------------------------------------------------

PAPER_AESTHETICS_REFERENCE: Dict[str, Dict[str, Any]] = {
    "usability":     {"min": 4.13, "median": 4.87, "max": 5.72, "higher_is_better": True},
    "engagement":    {"min": 5.93, "median": 7.32, "max": 8.30, "higher_is_better": True},
    "harmony":       {"min": -2.15, "median": -1.51, "max": -0.35, "higher_is_better": True},
    "visual_rhythm": {"min": 4.57, "median": 9.44, "max": 15.01, "higher_is_better": True},
    "total_score":   {"min": 12.63, "median": 19.25, "max": 27.28, "higher_is_better": True},
}


def rate_against_paper(metric: str, value: Optional[float]) -> Optional[Dict[str, Any]]:
    """Where a deck's score sits vs the paper's 11 benchmarked systems."""
    ref = PAPER_AESTHETICS_REFERENCE.get(metric)
    if ref is None or value is None:
        return None
    lo, med, hi = ref["min"], ref["median"], ref["max"]
    if value >= hi:
        band = "top (>= best paper system)"
    elif value >= med:
        band = "above paper median (competitive)"
    elif value >= lo:
        band = "below paper median (weak but in range)"
    else:
        band = "below paper minimum (poor)"
    return {"value": value, "paper_min": lo, "paper_median": med, "paper_max": hi, "band": band}


# ---------------------------------------------------------------------------
# Branch D: Lightweight structural checks (from pptx_eval_metrics_reference1.md, Section D)
# ---------------------------------------------------------------------------

@dataclass
class StructuralParams:
    overlap_iou_threshold: float = 0.08
    margin_min_inches: float = 0.5
    color_contrast_wcag_ratio: float = 4.5
    alignment_tolerance_inches: float = 0.1
    alignment_min_elements: int = 4        # below this, alignment is meaningless -> ratio 1.0


DEFAULT_STRUCTURAL_PARAMS = StructuralParams()


# ---------------------------------------------------------------------------
# Branch C: PEI editability (Table 16, Appendix K)
# ---------------------------------------------------------------------------

PEI_LEVEL_NAMES = {
    0: "Static",
    1: "Patchwork",
    2: "Vector",
    3: "Structural",
    4: "Parametric",
    5: "Cinematic",
}

# Format-conditional Maximum Attainable Level (Appendix K.2)
FORMAT_MAX_LEVEL = {
    ".pdf": 0, ".png": 0, ".jpg": 0, ".jpeg": 0,
    ".html": 2, ".htm": 2,
    ".pptx": 5, ".potx": 5,
}


# ---------------------------------------------------------------------------
# Branch A: Content Fidelity / QuizBank (Appendix D, T, U)
# ---------------------------------------------------------------------------

QUIZBANK_TARGET_QUESTIONS = 10   # exactly 10 MCQs per document
QUIZBANK_DATA_QUESTIONS = 5      # 5 "Data" (quantitative)
QUIZBANK_CONCEPT_QUESTIONS = 5   # 5 "Concept" (qualitative)
QUIZBANK_QUANT_ANCHORS_RANGE = (4, 6)   # Phase I: 4-6 quantitative anchor points
QUIZBANK_QUAL_ANCHORS_RANGE = (6, 8)    # Phase I: 6-8 qualitative anchor points


# ---------------------------------------------------------------------------
# LLM/VLM client configuration - open-source now, swap via env vars later
# ---------------------------------------------------------------------------

@dataclass
class LLMSettings:
    """OpenAI-chat-completions-compatible endpoint config.

    Defaults to a local Ollama server so the QuizBank pipeline runs out of the box
    against an open-source model. To point at a different backend (vLLM, LM Studio,
    OpenRouter, or your own GAIC-routed model), only these env vars need to change --
    no code changes ("plug and play").
    """

    base_url: str = field(default_factory=lambda: os.getenv("PPTX_EVAL_LLM_BASE_URL", "http://localhost:11434/v1"))
    api_key: str = field(default_factory=lambda: os.getenv("PPTX_EVAL_LLM_API_KEY", "ollama"))
    text_model: str = field(default_factory=lambda: os.getenv("PPTX_EVAL_LLM_MODEL", "llama3.1"))
    vision_model: str = field(default_factory=lambda: os.getenv("PPTX_EVAL_VLM_MODEL", "llava"))
    # 300s not 120s: a local CPU-only Ollama model's first cold-start call (model
    # load into RAM + generation) can comfortably exceed 120s on a laptop. A
    # GPU-backed or hosted API backend will return in seconds regardless.
    request_timeout_s: float = field(default_factory=lambda: float(os.getenv("PPTX_EVAL_LLM_TIMEOUT", "3000")))
    temperature: float = 0.1  # paper's VLM_TEMPERATURE default (eval_config.py)
    max_tokens: int = 4096

    # --- Internal ServiceNow GAIC backend (opt-in via PPTX_EVAL_BACKEND=gaic) ---
    # Text goes through the Mosaic capability API (mTLS client cert + Glide-JWT,
    # same request shape as evals/sandbox_doc_qa_ship/scripts/refresh_jwt.py's
    # test_mosaic_curl). Vision goes through the internal Azure OpenAI-compatible
    # gpt-5.4 QE gateway (evals/pptx_eval/image_vlm_request_lab.sh), no auth needed.
    # No lab hostnames/instance names/credentials are hardcoded here -- all supplied
    # via env vars so nothing internal-specific ends up committed to this repo's
    # GitHub remote.
    # PPTX_EVAL_BACKEND sets both text and vision at once ("ollama" or "gaic").
    # PPTX_EVAL_TEXT_BACKEND / PPTX_EVAL_VISION_BACKEND override it per-modality,
    # for mixed setups (e.g. text still on local Ollama while vision runs on the
    # gaic gateway, until Mosaic capability provisioning is sorted for text).
    backend: str = field(default_factory=lambda: os.getenv("PPTX_EVAL_BACKEND", "ollama"))
    text_backend: str = field(default_factory=lambda: os.getenv("PPTX_EVAL_TEXT_BACKEND", ""))
    vision_backend: str = field(default_factory=lambda: os.getenv("PPTX_EVAL_VISION_BACKEND", ""))
    gaic_mosaic_url: str = field(default_factory=lambda: os.getenv("PPTX_EVAL_MOSAIC_URL", ""))
    gaic_mosaic_certs_dir: str = field(default_factory=lambda: os.getenv("PPTX_EVAL_MOSAIC_CERTS_DIR", ""))
    gaic_mosaic_jwt: str = field(default_factory=lambda: os.getenv("PPTX_EVAL_MOSAIC_JWT", ""))
    gaic_capability_id: str = field(default_factory=lambda: os.getenv("PPTX_EVAL_GAIC_CAPABILITY_ID", ""))
    gaic_vision_url: str = field(default_factory=lambda: os.getenv("PPTX_EVAL_GAIC_VISION_URL", ""))
    gaic_vision_cacert: str = field(default_factory=lambda: os.getenv("PPTX_EVAL_GAIC_VISION_CACERT", ""))


DEFAULT_LLM_SETTINGS = LLMSettings()
