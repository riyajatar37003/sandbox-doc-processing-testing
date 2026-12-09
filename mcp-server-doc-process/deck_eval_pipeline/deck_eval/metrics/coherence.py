"""Coherence evaluation using SlidesGen-Bench methodology.

Two modes:
  - text-only (default): extracts outline from PPTX XML, sends to LLM.
    Fast, no rendering needed.
  - VLM mode (--coherence-vlm): renders slides to images, sends to VLM.
    Matches SlidesGen-Bench's exact evaluation — VLM sees the actual slides.

SlidesGen-Bench evaluates Content coherence via three sub-scores (0-10 each):
  - Logical_Flow: Is the content organized in a logical sequence?
  - Cognitive_Rhythm: Does density oscillate between high and low?
  - Accuracy_and_Completeness: Does the deck cover the source accurately?

We use the first two (Logical_Flow + Cognitive_Rhythm) since
Accuracy_and_Completeness is already covered by the quiz-based content eval.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from typing import Any, Dict, Optional

from pptx import Presentation

from deck_eval.core.llm_client import LLMClient, extract_json


# ── SlidesGen-Bench rubrics (verbatim from eval_config.py CRITERIA) ──────────

_LOGICAL_FLOW_RUBRIC = """**Logical_Flow** (Weight: 50%): Is the content organized in a logical sequence? Do slides build upon each other coherently to support a narrative?
  Scoring guide:
    0-2: Chaotic organization, no discernible logic or narrative structure.
    3-4: Poor flow, frequent jumps between unrelated topics or confusing ordering.
    5-6: Acceptable flow with some awkward transitions or ordering issues.
    7-8: Good logical progression with smooth transitions between concepts.
    9-10: Excellent narrative flow; a perfectly structured argument that guides the audience effortlessly."""

_COGNITIVE_RHYTHM_RUBRIC = """**Cognitive_Rhythm** (Weight: 50%): Evaluates the oscillation of information density (The 'Heartbeat'). Does the presentation vary between High Density (Complexity/New Info) and Low Density (Recovery/Status Quo) to manage Cognitive Load?
  Scoring guide:
    0-2: Flatline (Dead): Monotonous intensity. Either a 'flat high line' causing Cognitive Overload (every slide is dense/complex) or a 'flat low line' (no substance).
    3-4: Arrhythmic: Little variation in density; fails to provide necessary 'recovery periods' after complex data.
    5-6: Weak Pulse: Some variation in slide density, but the transition between complex and simple concepts feels accidental rather than strategic.
    7-8: Healthy Pulse: Good 'Sawtooth' pattern; introduces complex information (Intrinsic Load) followed by simpler slides to aid memory transfer.
    9-10: Resonant Sparkline: Perfect oscillation between 'What is' and 'What could be.' Strategic manipulation of information density prevents habituation and optimizes working memory capacity."""


# ── Text-only prompt (fast, no rendering) ────────────────────────────────────

_TEXT_COHERENCE_PROMPT = """You are an expert presentation reviewer evaluating the narrative coherence of a slide deck.

Deck outline (title + bullet points per slide, in order):
{outline}

Evaluate the deck on these two criteria. For each, provide an INTEGER score from 0-10.

{logical_flow_rubric}

{cognitive_rhythm_rubric}

OUTPUT (JSON only):
{{
  "Logical_Flow": <integer 0-10>,
  "Cognitive_Rhythm": <integer 0-10>,
  "reasoning": "<3-5 sentences explaining the scores>"
}}"""


# ── VLM prompt (renders slides to images, matches SlidesGen-Bench) ───────────

_VLM_COHERENCE_PROMPT = """You are an expert presentation designer evaluating the narrative coherence of a slide deck.
You are attached {n_slides} slide images, in order.

Evaluate the deck on these two criteria. For each, provide an INTEGER score from 0-10.

{logical_flow_rubric}

{cognitive_rhythm_rubric}

CRITICAL: All scores MUST be EXACT INTEGERS (whole numbers like 0, 1, 2, ..., 10). NEVER use decimals.

OUTPUT (JSON only):
{{
  "Logical_Flow": <integer 0-10>,
  "Cognitive_Rhythm": <integer 0-10>,
  "reasoning": "<3-5 sentences explaining the scores>"
}}"""


# ── Helpers ──────────────────────────────────────────────────────────────────

def _extract_outline(pptx_path: str, max_bullets_per_slide: int = 6) -> str:
    prs = Presentation(pptx_path)
    lines = []
    for i, slide in enumerate(prs.slides, start=1):
        texts = []
        for shape in slide.shapes:
            if shape.has_text_frame and shape.text.strip():
                texts.append(shape.text.strip().replace("\n", " / "))
        lines.append(f"Slide {i}: " + " | ".join(texts[:max_bullets_per_slide]))
    return "\n".join(lines)


# ── Result ───────────────────────────────────────────────────────────────────

@dataclass
class CoherenceResult:
    logical_flow: int          # 0-10
    cognitive_rhythm: int      # 0-10
    raw_score: int             # average of the two (0-10), for backward compat
    score: float               # normalized 0-1
    reasoning: str
    mode: str                  # "text" or "vlm"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "logical_flow": self.logical_flow,
            "cognitive_rhythm": self.cognitive_rhythm,
            "raw_score": self.raw_score,
            "score": self.score,
            "reasoning": self.reasoning,
            "mode": self.mode,
        }


# ── Evaluators ───────────────────────────────────────────────────────────────

def evaluate_coherence(pptx_path: str, llm: LLMClient) -> CoherenceResult:
    """Text-only coherence evaluation (fast, no rendering). Backward compatible."""
    outline = _extract_outline(pptx_path)
    prompt = _TEXT_COHERENCE_PROMPT.format(
        outline=outline,
        logical_flow_rubric=_LOGICAL_FLOW_RUBRIC,
        cognitive_rhythm_rubric=_COGNITIVE_RHYTHM_RUBRIC,
    )
    raw = llm.complete(prompt)
    parsed = extract_json(raw)
    lf = max(0, min(10, int(parsed.get("Logical_Flow", 5))))
    cr = max(0, min(10, int(parsed.get("Cognitive_Rhythm", 5))))
    avg = round((lf + cr) / 2)
    return CoherenceResult(
        logical_flow=lf,
        cognitive_rhythm=cr,
        raw_score=avg,
        score=round(avg / 10.0, 2),
        reasoning=parsed.get("reasoning", ""),
        mode="text",
    )


_VLM_BATCH_SIZE = 4  # same as extract_slide_text — GAIC chokes on all slides at once


def evaluate_coherence_vlm(pptx_path: str, llm: LLMClient, dpi: int = 150,
                           batch_size: int = _VLM_BATCH_SIZE) -> CoherenceResult:
    """VLM-based coherence evaluation (SlidesGen-Bench style).

    Renders slides to images and sends them to VLM in batches (same pattern as
    extract_slide_text), so the model sees actual slide visuals — layout, density
    changes, visual transitions — not just text.

    Each batch gets a per-batch description prompt; the final scoring prompt
    aggregates the batch descriptions into one coherence judgment.
    """
    import sys
    from deck_eval.core.render import render_pptx_to_images

    with tempfile.TemporaryDirectory() as tmp:
        slide_images = render_pptx_to_images(pptx_path, tmp, dpi=dpi)
        n_total = len(slide_images)

        # Phase 1: describe each batch of slides
        batch_descriptions = []
        n_batches = (n_total + batch_size - 1) // batch_size
        for b in range(n_batches):
            batch = slide_images[b * batch_size:(b + 1) * batch_size]
            start = b * batch_size + 1
            end = start + len(batch) - 1
            print(f"  [coherence-vlm] batch {b + 1}/{n_batches} "
                  f"(slides {start}-{end})...", file=sys.stderr)
            desc_prompt = (
                f"You are attached slides {start}-{end} of a {n_total}-slide presentation. "
                f"For EACH slide, briefly describe: (1) the topic/title, "
                f"(2) the information density (high/medium/low), "
                f"(3) whether it introduces new complex info or is a summary/transition. "
                f"Label each as 'Slide N:'. Be concise — one line per slide."
            )
            try:
                raw = llm.complete_vision_multi(desc_prompt, batch)
                batch_descriptions.append(raw.strip())
            except Exception as exc:
                print(f"  [coherence-vlm] batch {b + 1} FAILED: {exc}", file=sys.stderr)
                for i in range(len(batch)):
                    batch_descriptions.append(f"Slide {start + i}: [description unavailable]")

        # Phase 2: score coherence from the aggregated descriptions
        all_descriptions = "\n\n".join(batch_descriptions)
        scoring_prompt = _TEXT_COHERENCE_PROMPT.format(
            outline=all_descriptions,
            logical_flow_rubric=_LOGICAL_FLOW_RUBRIC,
            cognitive_rhythm_rubric=_COGNITIVE_RHYTHM_RUBRIC,
        )
        raw = llm.complete(scoring_prompt)

    parsed = extract_json(raw)
    lf = max(0, min(10, int(parsed.get("Logical_Flow", 5))))
    cr = max(0, min(10, int(parsed.get("Cognitive_Rhythm", 5))))
    avg = round((lf + cr) / 2)
    return CoherenceResult(
        logical_flow=lf,
        cognitive_rhythm=cr,
        raw_score=avg,
        score=round(avg / 10.0, 2),
        reasoning=parsed.get("reasoning", ""),
        mode="vlm",
    )
