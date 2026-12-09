"""Stage 4: Extract text from a generated PPTX by rendering slides to images + VLM.

Renders each slide to a PNG via LibreOffice, then sends batches of slide images
(BATCH_SIZE per call) to the VLM in one call each, asking for per-slide-numbered
markdown so the batched response can be split back into individual slides.

CLI:
    .venv/bin/python -m content_eval.extract_slide_text \
        --pptx path/to/generated.pptx \
        --out slide_text.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from deck_eval.core.llm_client import LLMClient
from deck_eval.core.render import render_pptx_to_images


# How many slide images to send per VLM call. GAIC's gateway (and OpenAI-compatible
# chat/completions generally) accepts multiple image_url content parts in one
# message, so batching cuts the number of VLM round-trips roughly by this factor
# instead of doing one call per slide.
BATCH_SIZE = 4

# Prompt adapted from SlidesGen-Bench's SINGLE_SLIDE_EXTRACTION_PROMPT (in
# SlidesGen-Bench/eval/eval_config.py), extended to cover multiple images per
# call: each image is a separate slide, labeled by its position in the batch,
# and the output must repeat that "### Slide N" heading so the response can be
# split back into per-slide text.
_SLIDE_EXTRACTION_PROMPT = """
You are attached {n_slides} presentation slide images, in order. Analyze EACH slide image for the specific purpose of a Content Quality & Accuracy Audit. I need to compare these slides against source documentation, so precision is paramount.

For EACH slide, extract the content into the following structured concise Markdown, under its own heading "### Slide {{i}}" (i = the slide's position among the attached images, starting at 1):

1. Textual Claims (Verbatim):
Headlines: Extract the exact Title and Subtitle.
Core Statements: List every distinct claim or bullet point found in the body text exactly as written. Do not summarize.
Callouts: Extract text from any bubbles, arrows, or highlight boxes.

2. Quantitative Data Extraction:
Chart/Table Data: For every chart or table, list the specific data points visible. (e.g., 'Q1 Revenue: $10m', 'Year-over-Year growth: 15%').
In-Text metrics: List any standalone numbers found in the text (e.g., '300+ employees', '50% reduction').

3. Visual Interpretation:

Describe important images or icons that contain information and explain if they convey a specific sentiment or data point (e.g., 'A green up-arrow indicating positive trend'). Ignore all decorative elements or irrelevant information.

Return ONE "### Slide N" section per attached image, in the same order as the images, each with its own structured Markdown as described above. Do not merge slides together or skip any.
"""


def _split_batch_response(text: str, n_slides: int) -> list[str]:
    """Split a "### Slide N" - headed batch response back into per-slide text.

    Falls back to putting the whole response under slide 1 if the model didn't
    follow the heading convention (better than silently dropping content).
    """
    markers = list(re.finditer(r"^###\s*Slide\s*(\d+)\b", text, re.MULTILINE | re.IGNORECASE))
    if not markers:
        return [text.strip()] + [""] * (n_slides - 1)

    parts = [""] * n_slides
    for idx, m in enumerate(markers):
        slide_num = int(m.group(1))
        start = m.end()
        end = markers[idx + 1].start() if idx + 1 < len(markers) else len(text)
        if 1 <= slide_num <= n_slides:
            parts[slide_num - 1] = text[start:end].strip()
    return parts


def extract_slide_text(pptx_path: str, llm: LLMClient, dpi: int = 150, batch_size: int = BATCH_SIZE) -> dict:
    """Render PPTX slides to images, VLM-extract text in batches of `batch_size`.

    Returns {"slides": [{"slide_num": int, "text": str}, ...]}
    """
    with tempfile.TemporaryDirectory() as tmp:
        slide_images = render_pptx_to_images(pptx_path, tmp, dpi=dpi)

        slides: list[dict] = []
        n_batches = (len(slide_images) + batch_size - 1) // batch_size
        for b in range(n_batches):
            batch = slide_images[b * batch_size:(b + 1) * batch_size]
            start_num = b * batch_size + 1
            print(f"[extract_slide_text] batch {b + 1}/{n_batches} "
                  f"(slides {start_num}-{start_num + len(batch) - 1})...", file=sys.stderr)

            prompt = _SLIDE_EXTRACTION_PROMPT.format(n_slides=len(batch))
            try:
                raw = llm.complete_vision_multi(prompt, batch)
                texts = _split_batch_response(raw, len(batch))
            except Exception as exc:
                print(f"[extract_slide_text] batch {b + 1}: VLM failed ({exc})", file=sys.stderr)
                texts = [""] * len(batch)

            for offset, text in enumerate(texts):
                slides.append({"slide_num": start_num + offset, "text": text.strip()})

    return {"slides": slides}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pptx", required=True, help="Path to generated .pptx")
    parser.add_argument("--out", required=True, help="Output slide_text.json path")
    parser.add_argument("--dpi", type=int, default=150)
    args = parser.parse_args()

    llm = LLMClient()
    result = extract_slide_text(args.pptx, llm, dpi=args.dpi)

    with open(args.out, "w") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    total_chars = sum(len(s["text"]) for s in result["slides"])
    print(f"[extract_slide_text] {len(result['slides'])} slides, {total_chars} total chars", file=sys.stderr)


if __name__ == "__main__":
    main()
