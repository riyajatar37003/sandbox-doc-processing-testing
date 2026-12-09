#!/usr/bin/env python3
"""Generate a .pptx deck from a source PDF -- NOT part of SlidesGen-Bench (the
paper never publishes a generator; it only builds source documents and hands
them to third-party products). This is a stand-in so you have a real deck to
run through eval_ppt.py without needing Gamma/Kimi/Zhipu/etc.

Two-pass extraction, then one render pass:
  1. Text pass: extract_pdf_text_with_pages() -- unchanged, page-tagged text.
  2. Visual pass: render every PDF page to a PNG (render.render_pdf_to_images,
     same PyMuPDF/poppler path already used for slide rendering elsewhere in
     this repo) and send each page image through the VLM (llm_client.complete_vision,
     same call quizbank/evaluate.py already uses for slide extraction) asking it to
     read off any chart/graph/table on that page: type, axis/column labels,
     categories, and the actual data values. Pages with no visual just report that.
  3. Outline pass: one LLM call sees the page text AND the per-page visual JSON
     together, and decides per slide whether to render plain bullets, a native
     chart, or a native table -- carrying forward the *extracted* data values,
     not a screenshot of the original page.
  4. Render pass: python-pptx renders bullets as text, charts via CategoryChartData
     + add_chart, and tables via add_table -- all real, editable shapes (PEI L3+),
     not an image of the source page.

Usage (local Ollama, the default -- llama3.1 text / llava vision, no env vars needed):
    python generate_from_pdf.py --source report.pdf --out deck.pptx --slides 10
    python generate_from_pdf.py --source report.pdf --out deck.pptx --no-visuals   # text-only, old behavior

Usage (internal ServiceNow gpt-5.4 gateway instead of local Ollama -- faster and
reads chart/table values far more accurately; confirmed against a synthetic test
chart where llava invented numbers and gpt-5.4 read the real ones exactly):
    PPTX_EVAL_BACKEND=gaic \
    PPTX_EVAL_GAIC_VISION_URL="https://llmproxy-qe-gateway-carthagelab009.dva402.service-now.com/azure/openai/deployments/gpt-5.4/chat/completions?api-version=2023-05-15" \
    PPTX_EVAL_GAIC_VISION_CACERT="<path-to>/mosaic_certs_lab/server-trusted.pem" \
    python generate_from_pdf.py --source report.pdf --out deck.pptx --slides 10

Requires VPN/internal network (the gateway hostname won't resolve/verify off-VPN).
PPTX_EVAL_GAIC_VISION_CACERT must point at the internal CA bundle -- without it,
TLS verification fails with "unable to get local issuer certificate" even though
the request itself would succeed. `mosaic_certs_lab/server-trusted.pem` (shipped
alongside the AO repo's Mosaic lab certs) is confirmed to work for this gateway too.

PPTX_EVAL_BACKEND sets both text and vision at once; PPTX_EVAL_TEXT_BACKEND /
PPTX_EVAL_VISION_BACKEND override it per-modality for mixed setups (e.g. vision on
gaic, text still on local Ollama). See llm_client.py's module docstring for the
full env var list, and PROVENANCE.md for why text does NOT go through the Mosaic
capability API (`_complete_gaic_mosaic` in llm_client.py) despite that being the
first thing tried -- capability provisioning was missing on the lab instance used
to test it, not a code problem; that path is kept in the code, just unused by
default, in case a working capability ID turns up later.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from typing import Optional


from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches, Pt

from deck_eval.core.llm_client import LLMClient, extract_json
from deck_eval.core.render import render_pdf_to_images

import fitz  # PyMuPDF


def extract_pdf_text_with_pages(pdf_path: str, max_chars: int = 400_000) -> str:
    """Concatenate page text with "[=== PAGE X START ===]" markers."""
    doc = fitz.open(pdf_path)
    parts = []
    for i, page in enumerate(doc, start=1):
        parts.append(f"[=== PAGE {i} START ===]\n{page.get_text()}")
    doc.close()
    return "\n\n".join(parts)[:max_chars]

VISUAL_EXTRACTION_PROMPT = """You are looking at page {page_num} of a source document (image provided).

Return TWO things about this page:

1. PAGE TEXT -- the readable prose on this page (paragraphs, headings, body text),
   transcribed cleanly. Rules:
   - Reflow text into complete sentences and paragraphs. Do NOT preserve the visual
     line-wrapping of the PDF -- join lines that continue a sentence, and rejoin words
     that were split with a hyphen across a line break ("dif-\\nferent" -> "different").
   - EXCLUDE anything that belongs to a chart, graph, or table: axis labels, tick
     values (like "0% 5% 10%"), data point numbers floating near a chart, legend
     entries, and the chart's own title/caption. Those are captured separately in
     part 2 -- they must NOT appear in page_text.
   - EXCLUDE page furniture: page numbers, footers, running headers, markers like
     "1. / 10" or "01".
   - If the page is only a chart/table with no real prose, return page_text as "".

2. VISUALS -- EVERY chart, graph, or table on this page with real data (not a
   decorative image, logo, or plain-text paragraph). Pages routinely have 2-4
   distinct charts/stat-tables on them (e.g. several "Figure N" charts stacked, or
   a row of stat callouts plus a chart below) -- extract ALL of them, not just the
   most prominent one. A real table needs at least 2 columns and 2 rows of actual
   data, not just a caption or heading.
   - For each one, extract it EXACTLY as shown: every axis label, category, series
     name, and numeric value you can read. Read each number twice and make sure the
     value you record matches what is printed -- do not re-estimate, round, or infer.
   - The "title" must be the title AS PRINTED on that chart/table. If no title is
     printed, set "title" to null (do NOT invent one).
   - If a chart's series are labelled by year or period, use the EXACT labels shown
     on its legend/axis -- do not substitute a different year.
   - visual_type is free text describing what it actually is (e.g. "bar_chart",
     "line_chart", "pie_chart", "table", "scatter_chart", "flow_diagram", "treemap")
     -- describe it accurately rather than forcing it into a category that doesn't fit.

OUTPUT (JSON only, no prose outside the JSON):
{{
  "page_text": "clean reflowed prose with all chart/table/footer text removed, or \\"\\"",
  "visuals": [
    {{
      "visual_type": "...",
      "title": "exact printed title, or null if none shown",
      "title_verbatim": true/false,
      "categories": ["category1", "category2", ...],
      "series": [{{"name": "exact label as printed", "values": [numbers...]}}],
      "table": {{"headers": ["col1", "..."], "rows": [["cell", "..."], ...]}}
    }}
  ]
}}

Leave "series" as [] for a table entry, and "table" as null for a chart entry.
If the page has no chart/graph/table at all, return "visuals": []."""

OUTLINE_PROMPT = """You are turning a source document into a slide deck outline.

Source document text:
{document_text}

Extracted charts/tables found on specific pages (use these EXACT values when a slide
should present one of them -- do not invent numbers):
{visuals_json}

Task: produce exactly {n_slides} slides that summarize this document for an audience.
Slide 1 must be a title slide. The rest should cover the document's key points in a
logical order, each with a short title. For a slide whose content matches one of the
extracted charts/tables above, set "visual" to that chart/table's data (reusing the
page's extracted categories/series/table verbatim) instead of writing bullets for it.
Otherwise use 3-5 concise bullet points (each bullet under 15 words, no walls of text)
and leave "visual" as null.

OUTPUT (JSON only):
{{
  "deck_title": "...",
  "deck_subtitle": "...",
  "slides": [
    {{
      "title": "...",
      "bullets": ["...", "..."],
      "visual": null
    }},
    {{
      "title": "...",
      "bullets": [],
      "visual": {{"visual_type": "bar_chart", "categories": [...], "series": [{{"name": "...", "values": [...]}}], "table": null}}
    }}
  ]
}}
The "slides" list must have exactly {n_slides_body} entries (slide 1's title/subtitle
go in deck_title/deck_subtitle instead, not in this list)."""


def extract_page_content(pdf_path: str, llm: LLMClient, max_retries: int = 2) -> dict:
    """Renders each PDF page to an image and asks the VLM for BOTH its clean prose
    text (chart/table/footer numbers excluded -- those leak into raw PyMuPDF text
    because the PDF's reading order interleaves floating stat-tile/axis numbers with
    real paragraphs) AND any chart/graph/table on it, in one call. Returns
    {page_num: extraction_dict} for EVERY page (unlike the old extract_visuals(),
    which only kept pages with a visual) -- callers that only want visual pages
    should filter on extraction["visuals"] (a list, possibly empty -- pages can
    and often do have more than one chart/table).

    A single page's VLM call failing (a transient 500 from a hosted gateway, a
    connection blip) must not lose the other pages' worth of extraction -- so each
    page gets a couple of retries, and if it still fails, that page is skipped
    (logged) rather than aborting the whole batch. As a cheap safety net against
    the VLM quietly under-transcribing a dense page (unlike PyMuPDF's raw text,
    vision transcription of 500+ words is not guaranteed complete), each page's
    returned page_text word count is cross-checked against PyMuPDF's own raw
    extraction and a mismatch is logged as a warning, not silently trusted."""
    raw_page_texts = dict(extract_page_texts(pdf_path))
    with tempfile.TemporaryDirectory() as tmp:
        page_images = render_pdf_to_images(pdf_path, tmp, dpi=150)
        pages: dict = {}
        for i, image_path in enumerate(page_images, start=1):
            raw = None
            for attempt in range(max_retries + 1):
                try:
                    raw = llm.complete_vision(VISUAL_EXTRACTION_PROMPT.format(page_num=i), image_path)
                    break
                except Exception as exc:
                    if attempt < max_retries:
                        print(f"[generate] page {i}: VLM call failed ({exc}), retrying...", file=sys.stderr)
                    else:
                        print(f"[generate] page {i}: VLM call failed after {max_retries + 1} "
                              f"attempts ({exc}), skipping this page", file=sys.stderr)
            if raw is None:
                # Fall back to raw (cleaned) PyMuPDF text so the page isn't lost
                # entirely -- just without VLM-filtered chart-number exclusion.
                pages[i] = {"page_text": raw_page_texts.get(i, ""), "visuals": []}
                continue
            try:
                extraction = extract_json(raw)
            except ValueError:
                print(f"[generate] page {i}: VLM extraction returned no JSON, "
                      f"falling back to raw page text", file=sys.stderr)
                extraction = {"page_text": raw_page_texts.get(i, ""), "visuals": []}

            extraction.setdefault("visuals", [])

            raw_word_count = len(raw_page_texts.get(i, "").split())
            vlm_word_count = len((extraction.get("page_text") or "").split())
            if raw_word_count >= 30 and vlm_word_count < raw_word_count * 0.5:
                print(f"[generate] page {i}: WARNING VLM page_text has {vlm_word_count} words "
                      f"vs {raw_word_count} in raw PDF text -- possible under-transcription, "
                      f"review this page", file=sys.stderr)

            pages[i] = extraction
            for v in extraction.get("visuals") or []:
                print(f"[generate] page {i}: found {v.get('visual_type')} '{v.get('title')}'",
                      file=sys.stderr)
        return pages


def extract_visuals(pdf_path: str, llm: LLMClient, max_retries: int = 2) -> dict:
    """Backward-compatible wrapper over extract_page_content() for callers that
    only want pages with real charts/tables (the --source direct-generation path's
    outline prompt) -- drops page_text and pages with an empty visuals list. Where
    a page has MULTIPLE visuals, only the first is kept here (that path's outline
    prompt was built around one-visual-per-page); build_source_package() below uses
    extract_page_content() directly and keeps all of them."""
    pages = extract_page_content(pdf_path, llm, max_retries)
    return {i: p["visuals"][0] for i, p in pages.items() if p.get("visuals")}


def _clean_pdf_text(text: str) -> str:
    """PyMuPDF's get_text() preserves justified-text line wrapping literally,
    including hyphenation: "en‐\nsured" for a word broken as "en-/sured" across
    a line. Left as-is, that produces real garbage downstream -- a naive line/char
    splitter fed this text will cut mid-word ("ferent" from "different") because the
    hyphen+newline artifact is invisible to it. Fix here once: de-hyphenate wrapped
    words, then join remaining single line-wraps into real paragraphs (collapsing
    to a space) while preserving actual paragraph breaks (blank lines)."""
    text = re.sub(r"(\w)[‐‑‒–-]\n(\w)", r"\1\2", text)
    text = re.sub(r"(?<!\n)\n(?!\n)", " ", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def extract_page_texts(pdf_path: str) -> list:
    """Per-page text as a list of (page_num, text) -- unlike
    extract_pdf_text_with_pages() (one page-tagged blob, capped/truncated for a
    prompt budget), this keeps every page separate and uncapped so build_source_package
    can splice each page's visual data in at the exact right spot, and nothing gets
    silently dropped for a downstream consumer that just wants the full document."""
    doc = fitz.open(pdf_path)
    pages = [(i, _clean_pdf_text(page.get_text())) for i, page in enumerate(doc, start=1)]
    doc.close()
    return pages


def _visual_as_markdown(visual: dict) -> str:
    """Renders one page's extracted chart/table as both a human-readable markdown
    table (so a person or LLM can read it at a glance) and the raw JSON (so nothing
    is lossy/paraphrased -- a downstream generation step should reuse these exact
    values, not re-derive them from prose)."""
    title = visual.get("title") or "(untitled, no printed title on the page)"
    lines = [f"**[EXTRACTED {str(visual.get('visual_type')).upper()}: {title}]**", ""]
    table = visual.get("table")
    if table and table.get("headers"):
        headers = table["headers"]
        lines.append("| " + " | ".join(headers) + " |")
        lines.append("|" + "|".join(["---"] * len(headers)) + "|")
        for row in table.get("rows", []):
            lines.append("| " + " | ".join(str(c) for c in row) + " |")
    else:
        categories = visual.get("categories") or []
        lines.append("| Category | " + " | ".join(s.get("name") or "" for s in visual.get("series", [])) + " |")
        lines.append("|---|" + "|".join(["---"] * len(visual.get("series", []))) + "|")
        for idx, cat in enumerate(categories):
            row = [cat] + [str((s.get("values") or [])[idx]) if idx < len(s.get("values") or []) else ""
                            for s in visual.get("series", [])]
            lines.append("| " + " | ".join(row) + " |")
    lines.append("")
    lines.append("Raw extracted data (use these exact values, do not re-read off the prose above):")
    lines.append("```json")
    lines.append(json.dumps(visual, ensure_ascii=False, indent=2))
    lines.append("```")
    return "\n".join(lines)


def build_source_package(pdf_path: str, llm: LLMClient) -> str:
    """One linear Markdown document: every page's text, with that page's extracted
    chart/table (if any) injected immediately after it -- so a downstream LLM
    generating slides reads the document once, top to bottom, and hits the real
    numbers exactly where the narrative refers to them, instead of having to
    cross-reference a separate text blob against a separate visuals-by-page-number
    JSON. Nothing is truncated/capped here (unlike the 60k-char cap used for the
    outline prompt elsewhere) -- this is meant to be the complete, lossless record."""
    print(f"[extract] scanning all pages of {pdf_path} via VLM "
          f"(clean text + chart/table extraction, one pass)...", file=sys.stderr)
    pages = extract_page_content(pdf_path, llm)
    n_visuals = sum(len(p.get("visuals") or []) for p in pages.values())
    n_visual_pages = sum(1 for p in pages.values() if p.get("visuals"))
    print(f"[extract] found {n_visuals} chart/table(s) across {n_visual_pages} page(s)", file=sys.stderr)

    parts = [
        f"# Source Package: {os.path.basename(pdf_path)}",
        "",
        f"*{len(pages)} pages, {n_visuals} chart(s)/table(s) extracted across {n_visual_pages} page(s).*",
        f"*Generated for downstream slide-deck generation -- every chart/table below carries the*",
        f"*VLM-read exact values; do not invent or approximate numbers already given here.*",
        "",
    ]
    for page_num in sorted(pages):
        page = pages[page_num]
        text = (page.get("page_text") or "").strip()
        parts.append(f"## Page {page_num}")
        parts.append("")
        parts.append(text or "*(no extractable text on this page)*")
        for visual in page.get("visuals") or []:
            parts.append("")
            parts.append(_visual_as_markdown(visual))
        parts.append("")
    return "\n".join(parts)


PACKAGE_OUTLINE_PROMPT = """You are given the full extracted content of a source document below: every
page's text, with any chart/table on that page already read off and inserted right
after it (as a markdown table + raw JSON, marked "[EXTRACTED <TYPE>: <title>]").

Your job: produce a complete slide deck outline covering EVERY major point in the
document -- do not summarize away specific facts, and do not skip any of the
extracted charts/tables. Every chart/table block below MUST become its own slide,
using its exact values (never re-estimate or round numbers yourself -- copy the
"Raw extracted data" JSON values verbatim). Cover the surrounding narrative in
additional bullet slides so no section of the document is left out.{slide_count_instruction}

OUTPUT (JSON only, no prose):
{{
  "deck_title": "...",
  "deck_subtitle": "...",
  "slides": [
    {{
      "title": "...",
      "bullets": ["...", "..."],
      "visual": null
    }},
    {{
      "title": "...",
      "bullets": [],
      "visual": {{
        "visual_type": "bar_chart" | "line_chart" | "pie_chart" | "table",
        "categories": [...], "series": [{{"name": "...", "values": [...]}}],
        "table": {{"headers": [...], "rows": [[...]]}}
      }}
    }}
  ]
}}
Leave "series"/"categories" empty and use "table" for table-type visuals, and vice
versa for chart types. Each bullet under 15 words.

--- SOURCE PACKAGE BELOW ---
{package_text}"""


def generate_outline_from_package(package_text: str, llm: LLMClient, n_slides: Optional[int] = None) -> dict:
    """Skips PDF re-extraction entirely -- takes an already-saved build_source_package()
    Markdown file (text + extracted charts/tables, interleaved) and asks the LLM for
    a full slide outline directly from it in one call. Use this once a source
    package has already been built and reviewed, instead of re-running the VLM scan."""
    slide_count_instruction = (
        f" Produce exactly {n_slides} slides total (including the title slide)."
        if n_slides else
        " Do not cap the slide count artificially -- use as many slides as the "
        "document's content and extracted visuals require to lose nothing."
    )
    raw = llm.complete(PACKAGE_OUTLINE_PROMPT.format(
        slide_count_instruction=slide_count_instruction, package_text=package_text,
    ))
    return extract_json(raw)


def generate_outline(pdf_path: str, llm: LLMClient, n_slides: int, visuals: dict) -> dict:
    document_text = extract_pdf_text_with_pages(pdf_path, max_chars=60_000)
    n_slides_body = n_slides - 1
    visuals_json = json.dumps(
        {f"page_{p}": v for p, v in visuals.items()}, ensure_ascii=False
    ) if visuals else "(none found)"
    raw = llm.complete(OUTLINE_PROMPT.format(
        document_text=document_text, visuals_json=visuals_json,
        n_slides=n_slides, n_slides_body=n_slides_body,
    ))
    return extract_json(raw)


def classify_visual_type(visual_type) -> Optional[str]:
    """Maps a VLM-reported visual_type to one of "table" / "chart" / None (not
    chartable, e.g. a process/flow diagram -- falls back to bullets).

    The prompt asks for an exact 4-value enum (bar_chart/line_chart/pie_chart/table)
    but the VLM does not reliably stick to it -- across otherwise-identical runs on
    the same document it has returned "dot_plot", "dot_chart", and "scatter_chart"
    for the same 2-point comparison chart, plus "treemap" and "flow_chart" for
    types never listed in the prompt at all. An exact-string dict lookup against
    that enum is fragile by construction -- it silently drops any label the model
    didn't use verbatim, which is exactly the bug that showed up switching from
    "dot_plot" to "dot_chart" between two runs. Keyword matching is not fooled by
    that instability. Returns None for a type we can't sensibly draw as a chart
    (e.g. "flow_chart", a process diagram, not category+series data) -- correct
    to fall back to bullets in that case, not a gap to fix."""
    if not visual_type:
        return None
    vt = str(visual_type).lower()
    if "table" in vt:
        return "table"
    if "flow" in vt or "diagram" in vt or "process" in vt:
        return None
    if "pie" in vt or "tree" in vt or "donut" in vt:
        return "pie"
    if "bar" in vt or "column" in vt:
        return "bar"
    if "line" in vt or "dot" in vt or "scatter" in vt or "area" in vt or "radar" in vt:
        return "line"
    return None


_CHART_KIND_TO_XL_TYPE = {
    "bar": XL_CHART_TYPE.COLUMN_CLUSTERED,
    "line": XL_CHART_TYPE.LINE,
    "pie": XL_CHART_TYPE.PIE,
}


def _add_chart(slide, visual: dict) -> None:
    chart_data = CategoryChartData()
    chart_data.categories = visual.get("categories") or ["N/A"]
    for series in visual.get("series") or []:
        chart_data.add_series(series.get("name") or "", series.get("values") or [0])

    kind = classify_visual_type(visual.get("visual_type"))
    chart_type = _CHART_KIND_TO_XL_TYPE.get(kind, XL_CHART_TYPE.COLUMN_CLUSTERED)
    slide.shapes.add_chart(chart_type, Inches(1.0), Inches(1.8), Inches(11.3), Inches(5.2), chart_data)


def _add_table(slide, visual: dict) -> None:
    table_spec = visual.get("table") or {}
    headers = table_spec.get("headers") or []
    rows = table_spec.get("rows") or []
    n_rows = len(rows) + 1
    n_cols = max(len(headers), 1)
    graphic_frame = slide.shapes.add_table(n_rows, n_cols, Inches(1.0), Inches(1.8), Inches(11.3), Inches(5.2))
    table = graphic_frame.table
    for col, header in enumerate(headers):
        table.cell(0, col).text = str(header)
    for r, row in enumerate(rows, start=1):
        for c, cell_value in enumerate(row):
            if c < n_cols:
                table.cell(r, c).text = str(cell_value)


def render_pptx(outline: dict, out_path: str) -> None:
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)

    title_slide = prs.slides.add_slide(prs.slide_layouts[0])
    title_slide.shapes.title.text = outline.get("deck_title", "Untitled")
    if len(title_slide.placeholders) > 1:
        title_slide.placeholders[1].text = outline.get("deck_subtitle", "")

    for slide_data in outline.get("slides", []):
        visual = slide_data.get("visual")
        layout = prs.slide_layouts[5] if visual else prs.slide_layouts[1]
        slide = prs.slides.add_slide(layout)
        slide.shapes.title.text = slide_data.get("title", "")

        kind = classify_visual_type(visual.get("visual_type")) if visual else None
        if kind == "table":
            _add_table(slide, visual)
        elif kind in ("bar", "line", "pie"):
            _add_chart(slide, visual)
        else:
            body = slide.placeholders[1].text_frame
            body.word_wrap = True
            bullets = slide_data.get("bullets", [])
            for i, bullet in enumerate(bullets):
                p = body.paragraphs[0] if i == 0 else body.add_paragraph()
                p.text = bullet
                p.level = 0
                for run in p.runs:
                    run.font.size = Pt(18)

    prs.save(out_path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", help="Source PDF to generate a deck from (not used with --from-package)")
    parser.add_argument("--out", help="Output .pptx path (required unless --extract-only is used)")
    parser.add_argument("--slides", type=int, default=None,
                         help="Total slide count including the title slide. Default: 10 for --source; "
                              "uncapped (LLM decides, covering every extracted fact/visual) for --from-package")
    parser.add_argument("--no-visuals", action="store_true",
                         help="Skip the VLM chart/table extraction pass (old text-only behavior)")
    parser.add_argument("--extract-only", metavar="PACKAGE.md",
                         help="Just build+save the source package (text + extracted charts/tables, "
                              "interleaved) to this path -- skip outline/render, no --out needed")
    parser.add_argument("--from-package", metavar="PACKAGE.md",
                         help="Generate the deck directly from an already-saved build_source_package() "
                              "Markdown file (e.g. one made with --extract-only) -- skips PDF/VLM "
                              "re-extraction entirely, one LLM call straight to the outline + render")
    args = parser.parse_args()

    llm = LLMClient()

    if args.extract_only:
        if not args.source:
            parser.error("--source is required with --extract-only")
        package = build_source_package(args.source, llm)
        with open(args.extract_only, "w") as f:
            f.write(package)
        print(f"[extract] saved {args.extract_only} ({len(package)} chars)", file=sys.stderr)
        return

    if not args.out:
        parser.error("--out is required unless --extract-only is used")

    if args.from_package:
        with open(args.from_package) as f:
            package_text = f.read()
        print(f"[generate] outlining directly from {args.from_package} "
              f"({len(package_text)} chars) via LLM...", file=sys.stderr)
        outline = generate_outline_from_package(package_text, llm, args.slides)
        print(f"[generate] deck_title={outline.get('deck_title')!r}, {len(outline.get('slides', []))} content slide(s)",
              file=sys.stderr)
        render_pptx(outline, args.out)
        print(f"[generate] saved {args.out}", file=sys.stderr)
        return

    if not args.source:
        parser.error("--source is required unless --from-package is used")

    n_slides = args.slides or 10
    visuals = {}
    if not args.no_visuals:
        print(f"[generate] rendering + VLM-scanning pages of {args.source} for charts/tables...", file=sys.stderr)
        visuals = extract_visuals(args.source, llm)
        print(f"[generate] found {len(visuals)} page(s) with a chart/table", file=sys.stderr)

    print(f"[generate] extracting + outlining {args.source} into {n_slides} slides via LLM...", file=sys.stderr)
    outline = generate_outline(args.source, llm, n_slides, visuals)
    print(f"[generate] deck_title={outline.get('deck_title')!r}, {len(outline.get('slides', []))} content slide(s)",
          file=sys.stderr)
    render_pptx(outline, args.out)
    print(f"[generate] saved {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
