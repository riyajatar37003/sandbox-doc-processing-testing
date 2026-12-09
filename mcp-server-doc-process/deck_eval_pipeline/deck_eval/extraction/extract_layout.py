#!/usr/bin/env python3
"""Layout-detection-driven PDF content extraction.

Per page:
  1. PP-DocLayout_plus-L detects region bboxes + labels.
  2. Text/title/header/caption regions  → PyMuPDF get_textbox() (deterministic, no VLM).
  3. Chart/table/figure regions         → crop that bbox → VLM for structured data extraction.
  4. Regions assembled in reading order (top→bottom y-coordinate).
  5. Result: same {page_num: {"page_text": str, "visuals": [...]}} dict that
     build_source_package() in generate_from_pdf.py already consumes -- so the
     rest of the pipeline (interleaved .md assembly) is unchanged.

Falls back to the original whole-page VLM approach (generate_from_pdf.extract_page_content)
if PaddleOCR layout detection is unavailable.

Usage (standalone, writes a source-package .md):
    PPTX_EVAL_BACKEND=gaic ... python extract_layout.py --source report.pdf --out package.md

Usage (as a library -- drop-in for generate_from_pdf.extract_page_content):
    from deck_eval.extraction.extract_layout import extract_page_content_layout
    pages = extract_page_content_layout(pdf_path, llm)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile

import fitz  # PyMuPDF


from deck_eval.extraction.generate_from_pdf import (
    VISUAL_EXTRACTION_PROMPT,
    _clean_pdf_text,
    _visual_as_markdown,
    extract_page_content,
)
from deck_eval.core.llm_client import LLMClient, extract_json
from deck_eval.core.render import render_pdf_to_images

# Labels the layout model returns that contain readable text → PyMuPDF
_TEXT_LABELS = {"text", "title", "header", "caption", "figure_title", "table_caption",
                "doc_title", "paragraph", "abstract", "reference", "footnote"}

# Labels that are non-text visual regions → VLM crop
_VISUAL_LABELS = {"chart", "table", "figure", "image", "equation", "formula"}

# Prompt for a cropped visual region — visuals only, no page_text needed
_CROP_VISUAL_PROMPT = """You are looking at a cropped region from a document page.
This region has been identified as a {region_type} by a layout detection model.

Extract ALL data from this {region_type} EXACTLY as shown. Rules:
- Read every axis label, category, series name, and numeric value you can see.
- Read each number twice and make sure what you record matches what is printed — do not estimate or round.
- The "title" must be the title AS PRINTED. If no title is visible in this crop, set "title" to null.
- visual_type: describe accurately (e.g. "bar_chart", "line_chart", "pie_chart", "table", "scatter_chart").
- A real table needs at least 2 columns and 2 rows of actual data.
- Leave "series" as [] for a table, and "table" as null for a chart.

OUTPUT (JSON only, no prose):
{{
  "visual_type": "...",
  "title": "exact printed title, or null",
  "title_verbatim": true/false,
  "categories": ["cat1", "cat2", ...],
  "series": [{{"name": "label as printed", "values": [numbers...]}}],
  "table": {{"headers": ["col1", ...], "rows": [["cell", ...], ...]}}
}}"""


def _get_layout_model():
    """Lazy-load PP-DocLayout_plus-L. Returns None if paddleocr not available."""
    try:
        from paddleocr import LayoutDetection
        return LayoutDetection(model_name="PP-DocLayout_plus-L")
    except ImportError as exc:
        print(f"[extract_layout] paddleocr not installed: {exc}", file=sys.stderr)
        return None
    except Exception as exc:
        print(f"[extract_layout] layout model load failed: {exc}", file=sys.stderr)
        return None


_layout_model = None


def _layout_model_singleton():
    global _layout_model
    if _layout_model is None:
        _layout_model = _get_layout_model()
    return _layout_model


def _crop_image(image_path: str, bbox: list, out_path: str, padding: int = 8) -> bool:
    """Crop a raster image (PNG) to the given [x1,y1,x2,y2] bbox (with padding).
    Returns True on success."""
    try:
        from PIL import Image
        img = Image.open(image_path)
        iw, ih = img.size
        x1, y1, x2, y2 = [float(v) for v in bbox]
        box = (
            max(0, int(x1) - padding),
            max(0, int(y1) - padding),
            min(iw, int(x2) + padding),
            min(ih, int(y2) + padding),
        )
        img.crop(box).save(out_path)
        return True
    except Exception as exc:
        print(f"[extract_layout] crop failed: {exc}", file=sys.stderr)
        return False


def _pymupdf_textbox(fitz_page, bbox: list, page_w: float, page_h: float,
                     img_w: float, img_h: float) -> str:
    """Extract text from a fitz page within the given image-coordinate bbox,
    scaled to PDF page coordinates."""
    x1, y1, x2, y2 = [float(v) for v in bbox]
    # Scale from image pixels to PDF points
    sx = page_w / img_w
    sy = page_h / img_h
    rect = fitz.Rect(x1 * sx, y1 * sy, x2 * sx, y2 * sy)
    return _clean_pdf_text(fitz_page.get_textbox(rect))


class VisualExtractionFailed(RuntimeError):
    """Raised when a detected chart/table/figure region could not be extracted
    (crop failed, or the VLM call failed after all retries -- e.g. a VPN/DNS drop
    mid-batch). Callers must NOT save a source package built on a result that hit
    this -- a silently-incomplete page (missing a chart the page actually has) is
    worse than no output at all, since batch_extract.py's resume logic would treat
    a saved-but-incomplete file as permanently done."""


def extract_page_content_layout(
    pdf_path: str,
    llm: LLMClient,
    dpi: int = 150,
    max_retries: int = 2,
) -> dict:
    """Layout-detection-driven extraction. Returns {page_num: {"page_text": str, "visuals": []}}.

    For each page:
      - Runs PP-DocLayout_plus-L to get region bboxes + labels.
      - Text regions  → PyMuPDF get_textbox() (no VLM).
      - Visual regions → crop image to bbox → VLM (structured data extraction).
      - Regions sorted by y-coordinate (reading order), text joined into page_text.

    Raises VisualExtractionFailed if any detected visual region's crop or VLM call
    fails after all retries -- the caller should treat the whole PDF as failed, not
    save a partial result missing that chart/table.

    Falls back to whole-page VLM (extract_page_content) if layout model unavailable."""
    model = _layout_model_singleton()
    if model is None:
        print("[extract_layout] layout model unavailable, falling back to whole-page VLM extraction",
              file=sys.stderr)
        pages = extract_page_content(pdf_path, llm, max_retries)
        # extract_page_content() (generate_from_pdf.py) has no raw_text key -- it's a
        # single blended VLM call per page, so there's no clean prose-only text to
        # give content_eval; mirror page_text so the key always exists downstream.
        for p in pages.values():
            p.setdefault("raw_text", p.get("page_text", ""))
        return pages

    pdf_doc = fitz.open(pdf_path)
    pages: dict = {}

    with tempfile.TemporaryDirectory() as tmp:
        page_images = render_pdf_to_images(pdf_path, tmp, dpi=dpi)

        for i, image_path in enumerate(page_images, start=1):
            fitz_page = pdf_doc[i - 1]
            page_w = fitz_page.rect.width
            page_h = fitz_page.rect.height

            # Get image dimensions for coordinate scaling
            from PIL import Image as _PILImage
            with _PILImage.open(image_path) as _im:
                img_w, img_h = float(_im.width), float(_im.height)

            # Run layout detection
            try:
                det_results = model.predict(image_path)
            except Exception as exc:
                print(f"[extract_layout] page {i}: layout detect failed ({exc}), "
                      f"falling back to whole-page VLM", file=sys.stderr)
                raw = None
                for attempt in range(max_retries + 1):
                    try:
                        raw = llm.complete_vision(
                            VISUAL_EXTRACTION_PROMPT.format(page_num=i), image_path)
                        break
                    except Exception:
                        pass
                if raw:
                    try:
                        pages[i] = extract_json(raw)
                        pages[i].setdefault("visuals", [])
                    except ValueError:
                        pages[i] = {"page_text": "", "visuals": []}
                else:
                    pages[i] = {"page_text": "", "visuals": []}
                # Whole-page VLM fallback can't cleanly separate prose from visuals
                # (one blended call) -- raw_text just mirrors page_text here, so
                # content_eval's modality split degrades to "text" for this page
                # rather than crashing on a missing key.
                pages[i].setdefault("raw_text", pages[i].get("page_text", ""))
                continue

            # Collect all boxes
            boxes = []
            for res in det_results:
                for box in res.get("boxes", []):
                    label = (box.get("label") or "").lower()
                    coord = box.get("coordinate") or []
                    score = box.get("score") or 0.0
                    if len(coord) == 4 and score >= 0.5:
                        boxes.append({"label": label, "coord": [float(c) for c in coord]})

            # Reading order: top-to-bottom in row bands, left-to-right within a band.
            # A pure y1 sort scrambles side-by-side boxes (e.g. stat callouts sitting
            # next to each other at the same height) -- row-banding groups boxes whose
            # y-ranges overlap into the same "row" before sorting each row by x1, which
            # is how a person actually reads a page with a multi-column/infographic layout.
            boxes.sort(key=lambda b: b["coord"][1])
            rows: list = []
            for box in boxes:
                y1, y2 = box["coord"][1], box["coord"][3]
                placed = False
                for row in rows:
                    row_y1 = min(b["coord"][1] for b in row)
                    row_y2 = max(b["coord"][3] for b in row)
                    overlap = min(y2, row_y2) - max(y1, row_y1)
                    band_height = min(y2 - y1, row_y2 - row_y1)
                    if band_height > 0 and overlap / band_height > 0.5:
                        row.append(box)
                        placed = True
                        break
                if not placed:
                    rows.append([box])
            ordered_boxes = []
            for row in rows:
                row.sort(key=lambda b: b["coord"][0])  # left-to-right by x1
                ordered_boxes.extend(row)

            text_parts = []       # inline rendering (prose + visual markdown), for the .md
            raw_text_parts = []   # prose ONLY, for content_eval (modality must stay clean)
            visuals = []
            visual_idx = 0

            for box in ordered_boxes:
                label = box["label"]
                coord = box["coord"]

                if label in _TEXT_LABELS:
                    txt = _pymupdf_textbox(fitz_page, coord, page_w, page_h, img_w, img_h)
                    if txt.strip():
                        text_parts.append(txt.strip())
                        raw_text_parts.append(txt.strip())

                elif label in _VISUAL_LABELS:
                    crop_path = os.path.join(tmp, f"page{i}_crop_{visual_idx}.png")
                    visual_idx += 1
                    if not _crop_image(image_path, coord, crop_path):
                        raise VisualExtractionFailed(
                            f"page {i}: failed to crop detected {label} region")

                    visual = None
                    last_exc = None
                    for attempt in range(max_retries + 1):
                        try:
                            raw = llm.complete_vision(
                                _CROP_VISUAL_PROMPT.format(region_type=label),
                                crop_path,
                            )
                            visual = extract_json(raw)
                            break
                        except Exception as exc:
                            last_exc = exc
                            if attempt < max_retries:
                                print(f"[extract_layout] page {i} {label} crop: VLM failed "
                                      f"({exc}), retrying...", file=sys.stderr)
                            else:
                                print(f"[extract_layout] page {i} {label} crop: VLM failed "
                                      f"after {max_retries + 1} attempts", file=sys.stderr)

                    if visual is None:
                        raise VisualExtractionFailed(
                            f"page {i}: VLM extraction failed for {label} region "
                            f"after {max_retries + 1} attempts: {last_exc}")

                    if visual:
                        visual.setdefault("visuals", [])
                        # Inline the visual's markdown right where it occurs in reading
                        # order, not appended in a batch at the end of the page.
                        text_parts.append(_visual_as_markdown(visual))
                        visuals.append(visual)
                        print(f"[extract_layout] page {i}: extracted {label} "
                              f"'{visual.get('title')}'", file=sys.stderr)

            pages[i] = {
                "page_text": "\n\n".join(text_parts),      # prose + inlined visual markdown (for .md rendering)
                "raw_text": "\n\n".join(raw_text_parts),    # prose ONLY (for content_eval keypoint drafting)
                "visuals": visuals,                         # each visual dict, in reading order (for content_eval)
            }

    pdf_doc.close()
    return pages


def build_source_package_layout(pdf_path: str, llm: LLMClient) -> tuple:
    """Same as generate_from_pdf.build_source_package() but uses layout-detection-driven
    extraction instead of whole-page VLM for text. Drop-in replacement for batch_extract.py.

    Returns (markdown, pages) -- the markdown is the human-readable .md (same as
    before); pages is the structured {page_num: {"page_text", "raw_text", "visuals"}}
    dict, needed as-is (not re-parsed out of the .md) by content_eval's keypoint
    drafting so each fact's modality (text vs chart/table/figure) is known exactly,
    not guessed by re-splitting rendered markdown."""
    print(f"[extract_layout] scanning {pdf_path} via layout detection + selective VLM...",
          file=sys.stderr)
    pages = extract_page_content_layout(pdf_path, llm)
    n_visuals = sum(len(p.get("visuals") or []) for p in pages.values())
    n_visual_pages = sum(1 for p in pages.values() if p.get("visuals"))
    print(f"[extract_layout] found {n_visuals} visual(s) across {n_visual_pages} page(s)",
          file=sys.stderr)

    parts = [
        f"# Source Package: {os.path.basename(pdf_path)}",
        "",
        f"*{len(pages)} pages, {n_visuals} chart(s)/table(s) extracted across {n_visual_pages} page(s).*",
        f"*Text extracted via PyMuPDF (deterministic). Charts/tables extracted via VLM on cropped regions.*",
        f"*Generated for downstream slide-deck generation — every chart/table carries VLM-read exact values.*",
        "",
    ]
    for page_num in sorted(pages):
        page = pages[page_num]
        # page_text already has each visual's markdown inlined at its reading-order
        # position (extract_page_content_layout appends it there directly) -- do not
        # append visuals again here or they'd be duplicated.
        text = (page.get("page_text") or "").strip()
        parts.append(f"## Page {page_num}")
        parts.append("")
        parts.append(text or "*(no extractable text on this page)*")
        parts.append("")
    return "\n".join(parts), pages


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", required=True, help="Source PDF")
    parser.add_argument("--out", required=True, help="Output .md path")
    parser.add_argument("--dpi", type=int, default=150, help="Render DPI (default 150)")
    args = parser.parse_args()

    llm = LLMClient()
    package, pages = build_source_package_layout(args.source, llm)
    with open(args.out, "w") as f:
        f.write(package)
    json_out = os.path.splitext(args.out)[0] + ".json"
    with open(json_out, "w") as f:
        json.dump(pages, f, ensure_ascii=False, indent=2)
    print(f"[extract_layout] saved {args.out} ({len(package)} chars) and {json_out}",
          file=sys.stderr)


if __name__ == "__main__":
    main()
