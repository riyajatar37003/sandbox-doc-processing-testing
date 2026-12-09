"""Tier D: lightweight PPTX XML structural checks.

Source: pptx_eval_metrics_reference1.md, Section D. Zero rendering, zero model
calls, < 1 second. Operates directly on python-pptx shape geometry and XML.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from pptx import Presentation
from pptx.util import Emu

from deck_eval.core.config import DEFAULT_STRUCTURAL_PARAMS, StructuralParams

INCH_EMU = 914400


@dataclass
class StructuralResult:
    """Every field is the RAW measured value matching its own name -- not a
    0-1 'goodness' score. Rates (element_overflow, text_overflow, overlap,
    margin) are defect fractions: 0.0 = no defect, 1.0 = all elements
    affected. word_count/font_consistency are plain counts. color_contrast,
    editability, alignment are pass-rate/coverage ratios (never inverted).
    text_density is the raw glyph-area / slide-area coverage ratio."""
    success: float
    element_overflow: Optional[float] = None
    text_overflow: Optional[float] = None
    overlap: Optional[float] = None
    margin: Optional[float] = None
    word_count: Optional[float] = None
    font_consistency: Optional[int] = None
    color_contrast: Optional[float] = None
    editability: Optional[float] = None
    text_density: Optional[float] = None
    alignment: Optional[float] = None
    empty_placeholder: Optional[float] = None
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "success": self.success,
            "element_overflow": self.element_overflow,
            "text_overflow": self.text_overflow,
            "overlap": self.overlap,
            "margin": self.margin,
            "word_count": self.word_count,
            "font_consistency": self.font_consistency,
            "color_contrast": self.color_contrast,
            "editability": self.editability,
            "text_density": self.text_density,
            "alignment": self.alignment,
            "empty_placeholder": self.empty_placeholder,
            "details": self.details,
        }


def _iou(box_a: Tuple[float, float, float, float], box_b: Tuple[float, float, float, float]) -> float:
    ax1, ay1, ax2, ay2 = box_a
    bx1, by1, bx2, by2 = box_b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def _shape_boxes(slide, slide_w: int, slide_h: int) -> List[Tuple[float, float, float, float]]:
    boxes = []
    for shape in slide.shapes:
        try:
            left, top = int(shape.left), int(shape.top)
            width, height = int(shape.width), int(shape.height)
        except TypeError:
            continue
        boxes.append((left, top, left + width, top + height))
    return boxes


def _estimate_text_width(shape) -> int:
    """Estimate EMU width the text actually occupies (longest line)."""
    try:
        box_width = int(shape.width)
    except (TypeError, AttributeError):
        return 0
    if box_width <= 0:
        return 0
    max_line_w = 0
    for para in shape.text_frame.paragraphs:
        para_chars = sum(len(r.text) for r in para.runs)
        fs = 0
        for r in para.runs:
            if r.font.size:
                fs = max(fs, int(r.font.size))
        if fs == 0:
            fs = Emu(int(DEFAULT_FONT_PT * 12700))
        char_w = fs * AVG_CHAR_WIDTH_EM
        chars_per_line = max(1, int(box_width / char_w)) if char_w else 1
        if para_chars <= chars_per_line:
            line_w = int(para_chars * char_w)
        else:
            line_w = int(chars_per_line * char_w)
        max_line_w = max(max_line_w, line_w)
    return max_line_w


def _content_box(shape) -> Optional[Tuple[float, float, float, float]]:
    """Return the tight bbox of the actual visible content inside a shape.
    For text shapes: shrink both vertically and horizontally to estimated
    text extent. For images: full bbox. For empty shapes: None."""
    try:
        left, top = int(shape.left), int(shape.top)
        w, h = int(shape.width), int(shape.height)
    except (TypeError, AttributeError):
        return None
    if w <= 0 or h <= 0:
        return None

    has_text = getattr(shape, "has_text_frame", False) and shape.text.strip()

    if not has_text:
        if shape.is_placeholder:
            return (left, top, left, top)
        return (left, top, left + w, top + h)

    tf = shape.text_frame
    ml = int(tf.margin_left or 0)
    mr = int(tf.margin_right or 0)
    mt = int(tf.margin_top or 0)
    mb = int(tf.margin_bottom or 0)

    text_h = _estimate_text_height(shape)
    text_w = _estimate_text_width(shape)
    inner_h = h - mt - mb
    if inner_h <= 0:
        return (left, top, left + w, top + h)

    anchor = tf.vertical_anchor
    if anchor is not None and str(anchor) == "MIDDLE (3)":
        v_offset = mt + max(0, (inner_h - text_h)) // 2
    elif anchor is not None and str(anchor) == "BOTTOM (4)":
        v_offset = mt + max(0, inner_h - text_h)
    else:
        v_offset = mt

    content_top = top + v_offset
    content_bottom = min(top + h, content_top + text_h)
    content_left = left + ml
    content_right = min(left + w - mr, content_left + text_w)

    if content_right <= content_left or content_bottom <= content_top:
        return (left, top, left, top)

    return (content_left, content_top, content_right, content_bottom)


def _slide_title_texts(slide):
    """Best-effort set of title/subtitle strings on a slide, for matching plain
    text boxes that carry the title but aren't marked as placeholders."""
    out = set()
    try:
        for ph in slide.placeholders:
            pt = str(ph.placeholder_format.type)
            if "TITLE" in pt or "SUBTITLE" in pt:
                if ph.has_text_frame and ph.text.strip():
                    out.add(ph.text.strip())
    except Exception:
        pass
    return out


def _is_body_content(shape, slide_w: int, slide_h: int, title_texts=None) -> bool:
    """True if a shape should be judged/perturbed as body content.

    Titles, subtitles, footers, and decorative/bleed elements are EXEMPT. Title
    detection is authoritative from placeholder type when present, and falls back
    to (a) matching the slide's known title text and (b) large-font text in the
    upper area -- so a title emitted as a plain TEXT_BOX (common with LLM
    generators) is still excluded. This fixes filler being dumped into the title.
    """
    try:
        left, top = int(shape.left), int(shape.top)
        width, height = int(shape.width), int(shape.height)
    except (TypeError, AttributeError):
        return False

    right, bottom = left + width, top + height
    has_text = bool(getattr(shape, "has_text_frame", False) and shape.text.strip())

    # 1. Decorative / bleed: no text AND (very thin OR touches an edge).
    thin = min(width, height) < int(0.35 * INCH_EMU)
    touches_edge = (left <= int(0.05 * INCH_EMU) or top <= int(0.05 * INCH_EMU)
                    or right >= slide_w - int(0.05 * INCH_EMU)
                    or bottom >= slide_h - int(0.05 * INCH_EMU))
    if not has_text and (thin or touches_edge):
        return False

    # 2a. Title/subtitle by PLACEHOLDER TYPE (authoritative).
    try:
        if shape.is_placeholder:
            pt = str(shape.placeholder_format.type)
            if "TITLE" in pt or "CENTER_TITLE" in pt or "SUBTITLE" in pt:
                return False
    except Exception:
        pass

    if has_text:
        txt = shape.text.strip()
        # 2b. Matches the slide's known title/subtitle text.
        if title_texts and txt in title_texts:
            return False
        # 2c. Large font in the upper half = a title, regardless of box size.
        try:
            max_pt = 0.0
            for para in shape.text_frame.paragraphs:
                for r in para.runs:
                    if r.font.size is not None:
                        max_pt = max(max_pt, r.font.size.pt)
            if max_pt >= 28 and top < slide_h * 0.45:
                return False
        except Exception:
            pass
        # 2d. Short text high on the slide = title band.
        if top < int(0.6 * INCH_EMU) and height < int(1.5 * INCH_EMU):
            return False

    # 3. Footer / page number: near bottom + short.
    if has_text and bottom > slide_h - int(0.6 * INCH_EMU) and height < int(1.5 * INCH_EMU):
        return False

    return True




def _relative_luminance(r: int, g: int, b: int) -> float:
    def lin(c: float) -> float:
        c = c / 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)


DEFAULT_FONT_PT = 18  # PowerPoint's fallback when a run has no explicit size
AVG_CHAR_WIDTH_EM = 0.52   # average glyph advance width, as a fraction of font size (proportional sans)
LINE_HEIGHT_EM = 1.2       # typical single-spaced line height, as a fraction of font size
TEXT_OVERFLOW_TOLERANCE = 1.15  # text must exceed box height by >15% to count as overflow (avoids flagging near-fits)
ELEMENT_OFF_SLIDE_TOLERANCE_EMU = int(0.1 * INCH_EMU)  # ignore overshoot < 0.1 inches (~2.5mm) -- invisible to human eye


def _estimate_text_glyph_area(shape) -> int:
    """Estimate the EMU^2 area actually covered by rendered glyphs inside a
    text-bearing shape, using each run's character count and font size --
    NOT the shape's full bounding-box area.

    Rationale: a shape's bounding box (title placeholder, content box, etc.)
    is very often sized much larger than the text it holds (template
    defaults, a short bullet in a tall placeholder). Treating the whole box
    as "text area" made text_density conflate box size with actual text
    coverage -- a big, mostly-empty box scored as "dense" as a box that's
    genuinely packed with text. This estimates the real glyph footprint
    instead: each run's width (char_count * font_size * AVG_CHAR_WIDTH_EM),
    wrapped across the box's usable width to get a line count, times
    per-line height (font_size * LINE_HEIGHT_EM). No rendering/layout engine
    involved -- just arithmetic from character counts and font metrics, so
    this stays in the "zero rendering, < 1 second" budget of this module.

    Each WRAPPED line's width is chars_per_line * char_width (how many
    characters actually sit on that line), not box_width. Using box_width
    (as an earlier version did) makes wrapped text in a wide box measure as
    "denser" than the identical text in a narrow box, purely because the box
    is wider -- exactly the box-size-vs-content-coverage conflation this
    function exists to avoid. Only the LAST line of a run may be partially
    filled, so it's capped at that line's own remaining-character width.
    """
    try:
        box_width = int(shape.width)
    except (TypeError, AttributeError):
        return 0
    if box_width <= 0:
        return 0

    total_area = 0
    for para in shape.text_frame.paragraphs:
        for run in para.runs:
            text = run.text
            if not text.strip():
                continue
            font_size_emu = int(run.font.size) if run.font.size else Emu(int(DEFAULT_FONT_PT * 12700))
            char_width_emu = font_size_emu * AVG_CHAR_WIDTH_EM
            line_height_emu = font_size_emu * LINE_HEIGHT_EM

            n_chars = len(text)
            chars_per_line = max(1, int(box_width / char_width_emu)) if char_width_emu else 1
            n_lines = max(1, -(-n_chars // chars_per_line))  # ceil div
            n_full_lines = n_lines - 1
            n_chars_last_line = n_chars - n_full_lines * chars_per_line

            full_lines_area = n_full_lines * chars_per_line * char_width_emu * line_height_emu
            last_line_area = n_chars_last_line * char_width_emu * line_height_emu
            total_area += int(full_lines_area + last_line_area)

    return total_area


def _estimate_text_height(shape) -> int:
    """Estimate the EMU height the text inside a shape actually needs, from
    character counts + font size + wrapping across the box width. Compared
    against the box's own height, this detects TEXT OVERFLOW: text that needs
    more vertical space than the box provides (the box stays put; the text
    spills past its bottom). Pure arithmetic -- no rendering -- so it stays in
    this module's zero-render budget. Generalisable: works from font metrics,
    independent of provider/theme.
    """
    try:
        box_width = int(shape.width)
    except (TypeError, AttributeError):
        return 0
    if box_width <= 0:
        return 0

    total_h = 0
    for para in shape.text_frame.paragraphs:
        # per-paragraph line count from its runs
        para_chars = sum(len(r.text) for r in para.runs)
        # font size = largest run in the paragraph (fallback default)
        fs = 0
        for r in para.runs:
            if r.font.size:
                fs = max(fs, int(r.font.size))
        if fs == 0:
            fs = Emu(int(DEFAULT_FONT_PT * 12700))
        char_width_emu = fs * AVG_CHAR_WIDTH_EM
        line_height_emu = fs * LINE_HEIGHT_EM
        chars_per_line = max(1, int(box_width / char_width_emu)) if char_width_emu else 1
        n_lines = max(1, -(-max(para_chars, 1) // chars_per_line))  # ceil div
        total_h += int(n_lines * line_height_emu)
    return total_h


def _text_overflows(shape, slide_w: int, slide_h: int) -> bool:
    """True if a text shape's text does not fit -- in ANY direction. Overflow
    mode depends on the text frame's wrap/autofit settings, which is exactly
    what the old vertical-only check missed (it always assumed wrapping, so a
    wrap=OFF title running off the right edge scored as clean):

      - auto_size = TEXT_TO_FIT_SHAPE  -> text is shrunk to fit, never overflows.
      - word_wrap = False              -> text does NOT wrap; each paragraph is
                                          one line, so overflow is HORIZONTAL:
                                          longest single-line width > box width.
                                          If auto_size = SHAPE_TO_FIT_TEXT the box
                                          also grows, so also flag when that grown
                                          width pushes the box past the slide edge.
      - word_wrap = True (or None)     -> text wraps; overflow is VERTICAL: wrapped
                                          text height > box height (the old check),
                                          and if SHAPE_TO_FIT_TEXT, when the grown
                                          height pushes the box past the slide bottom.

    Pure arithmetic from font metrics -- no rendering. A small tolerance avoids
    flagging near-fits.
    """
    try:
        box_w = int(shape.width); box_h = int(shape.height)
        left = int(shape.left); top = int(shape.top)
    except (TypeError, AttributeError):
        return False
    if box_w <= 0 or box_h <= 0:
        return False

    tf = shape.text_frame
    # text shrinks to fit the box -> can't overflow
    try:
        from pptx.enum.text import MSO_AUTO_SIZE
        if tf.auto_size == MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE:
            return False
        grows = tf.auto_size == MSO_AUTO_SIZE.SHAPE_TO_FIT_TEXT
    except Exception:
        grows = False

    word_wrap = tf.word_wrap  # True / False / None (None ~ inherit; treat as wrap on)

    # KEY DISTINCTION:
    #   grows == True (SHAPE_TO_FIT_TEXT): the box is SUPPOSED to grow to fit its
    #     text, so text-bigger-than-box is NOT overflow -- that's the box doing
    #     its job (e.g. a title/eyebrow that wraps to 2 lines and the box grows
    #     down, with room below by design). It's only a real defect if the GROWN
    #     box runs off the SLIDE edge. (This was the false-positive source: every
    #     auto-growing eyebrow got flagged.)
    #   grows == False (fixed box): text bigger than the box IS overflow -- the
    #     text gets clipped / spills past the fixed box edge.
    if word_wrap is False:
        # HORIZONTAL: widest single-line paragraph
        widest = 0
        for para in tf.paragraphs:
            chars = sum(len(r.text) for r in para.runs)
            fs = max([int(r.font.size) for r in para.runs if r.font.size]
                     or [Emu(int(DEFAULT_FONT_PT * 12700))])
            widest = max(widest, int(chars * fs * AVG_CHAR_WIDTH_EM))
        if grows:
            # box grows to the text -> overflow only if the grown box runs off-slide
            return left + widest > slide_w
        # fixed box -> text wider than the box is clipped = overflow
        return widest > box_w * TEXT_OVERFLOW_TOLERANCE

    # VERTICAL (wrap on): wrapped text height
    needed_h = _estimate_text_height(shape)
    if grows:
        # box grows to fit -> overflow only if the grown box runs off the slide bottom
        return top + needed_h > slide_h
    # fixed box -> text taller than the box is clipped = overflow
    return needed_h > box_h * TEXT_OVERFLOW_TOLERANCE


def _slide_background_rgb(slide) -> Tuple[int, int, int]:
    try:
        fill = slide.background.fill
        if fill.type is not None and hasattr(fill.fore_color, "rgb") and fill.fore_color.rgb is not None:
            rgb = fill.fore_color.rgb
            return (rgb[0], rgb[1], rgb[2])
    except Exception:
        pass
    return (255, 255, 255)


def _render_background_rgb_per_slide(pptx_path: str) -> Optional[List[Tuple[int, int, int]]]:
    """Renders via headless LibreOffice. Two back-to-back calls in the same
    process (e.g. evaluating two decks right after each other) can race on
    soffice's user-profile lock -- one call silently fails and this used to
    return None on the first exception, which made color_contrast flip
    between 'white background assumed' and the real rendered background on
    otherwise-identical runs. Each call now gets its own isolated profile dir
    (-env:UserInstallation) so concurrent/rapid calls can't collide on one
    lock, and one retry absorbs any other transient failure instead of
    silently downgrading to the wrong default."""
    import tempfile, subprocess, shutil
    from pathlib import Path
    try:
        from deck_eval.core.background import detect_background_rgb
    except ImportError:
        return None
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        return None

    last_exc = None
    for attempt in range(2):
        try:
            with tempfile.TemporaryDirectory() as td:
                profile_dir = Path(td) / "profile"
                subprocess.run(
                    [soffice, "--headless", f"-env:UserInstallation=file://{profile_dir}",
                     "--convert-to", "pdf", "--outdir", td, pptx_path],
                    check=True, capture_output=True, timeout=120,
                )
                pdf = next(Path(td).glob("*.pdf"))
                subprocess.run(["pdftoppm", "-jpeg", "-r", "60", str(pdf),
                                str(Path(td) / "s")],
                               check=True, capture_output=True, timeout=120)
                imgs = sorted(Path(td).glob("s-*.jpg"))
                return [detect_background_rgb(str(im)) for im in imgs]
        except Exception as exc:
            last_exc = exc
            continue
    return None


def evaluate_structural(pptx_path: str, params: StructuralParams = DEFAULT_STRUCTURAL_PARAMS,
                        background_rgb_per_slide: Optional[List[Tuple[int, int, int]]] = None) -> StructuralResult:
    """D.1-D.8: success, element_overflow, overlap, margin, word_count, font_consistency,
    color_contrast (XML-simplified), editability (simplified text_shapes ratio).

    background_rgb_per_slide: optional per-slide (R,G,B) backgrounds detected from
    the RENDERED images. Pass this for gradient/picture/theme backgrounds, which
    python-pptx can't read from XML (it would wrongly assume white and break
    color_contrast). When None, auto-renders via LibreOffice to detect real bg."""

    try:
        prs = Presentation(pptx_path)
    except Exception as exc:  # corrupt zip, missing XML, etc.
        return StructuralResult(success=0.0, details={"error": f"could not open pptx: {exc}"})

    if background_rgb_per_slide is None:
        background_rgb_per_slide = _render_background_rgb_per_slide(pptx_path)

    if len(prs.slides) == 0:
        return StructuralResult(success=0.0, details={"error": "zero slides"})

    slide_w, slide_h = int(prs.slide_width), int(prs.slide_height)
    margin_emu = int(params.margin_min_inches * INCH_EMU)

    total_elements = 0
    overflow_count = 0
    text_overflow_count = 0
    text_box_total = 0
    margin_violations = 0
    margin_body_total = 0
    overlap_pairs = 0
    total_pairs = 0
    per_slide_word_counts: List[int] = []
    fonts_seen: set = set()
    passing_contrast_runs = 0
    total_runs = 0
    text_shape_count = 0
    image_shape_count = 0
    per_slide_text_density: List[float] = []
    per_slide_overlap: List[float] = []
    per_slide_alignment: List[float] = []
    empty_placeholder_count = 0
    placeholder_total = 0
    per_slide_empty_placeholders: List[int] = []
    alignment_tol_emu = int(params.alignment_tolerance_inches * INCH_EMU)
    # Per-slide breakdowns for the remaining deck-level rates below -- each is
    # a rate WITHIN that slide (defects on that slide / applicable elements on
    # that slide), so a per-slide classifier can attribute a deck-level defect
    # to the slide(s) that actually caused it, not just the deck average.
    per_slide_element_overflow: List[float] = []
    per_slide_text_overflow: List[float] = []
    per_slide_margin: List[float] = []
    per_slide_color_contrast: List[float] = []
    per_slide_font_count: List[int] = []
    # raw min distance (in inches) from ANY body shape to the nearest slide edge,
    # per slide. Threshold-free: lets a consumer apply any margin cutoff without
    # recomputing (per_slide_margin above is baked at params.margin_min_inches).
    per_slide_min_edge_in: List[float] = []

    for slide_idx, slide in enumerate(prs.slides):
        boxes = _shape_boxes(slide, slide_w, slide_h)
        total_elements += len(boxes)
        slide_empty_ph = 0

        # D.9 Text density: fraction of slide area covered by actual rendered
        # glyphs in text-bearing shapes (estimated from character count + font
        # size, NOT the shapes' full bounding-box area -- see
        # _estimate_text_glyph_area's docstring for why box area alone
        # over-counts a large, sparsely-filled placeholder as "dense").
        slide_area = slide_w * slide_h
        text_area = sum(
            _estimate_text_glyph_area(sh)
            for sh in slide.shapes
            if sh.has_text_frame and sh.text.strip() and sh.width and sh.height
        )
        density = text_area / slide_area if slide_area else 0.0
        per_slide_text_density.append(density)

        # D.10 Alignment: does each element share an alignment EDGE with a
        # neighbor? Well-designed slides align to a visual grid, but different
        # element types sit at different indents by design (an accent bar, a
        # title, and body text are NOT at identical left coords). The old check
        # demanded pixel-identical left/top values and wrongly scored clean
        # stepped-indent layouts as 0.0. Instead we check SIX candidate edges
        # per element -- left / horizontal-center / right, and top / vertical-
        # middle / bottom -- and count an element as aligned if ANY of its edges
        # matches ANY edge of another element within tolerance. This rewards
        # "shares a column / row / centerline" instead of identical coordinates.
        # Sparse slides (< alignment_min_elements) skip the check (score 1.0).
        if len(boxes) < params.alignment_min_elements:
            per_slide_alignment.append(1.0)
        else:
            v_edges = []  # (box_index, x_edge): left, center-x, right
            h_edges = []  # (box_index, y_edge): top, center-y, bottom
            for bi, (x1, y1, x2, y2) in enumerate(boxes):
                cx = (x1 + x2) / 2
                cy = (y1 + y2) / 2
                v_edges += [(bi, x1), (bi, cx), (bi, x2)]
                h_edges += [(bi, y1), (bi, cy), (bi, y2)]

            aligned_boxes = set()
            for edges in (v_edges, h_edges):
                for bi, e in edges:
                    if bi in aligned_boxes:
                        continue
                    if any(bj != bi and abs(e - e2) <= alignment_tol_emu
                           for bj, e2 in edges):
                        aligned_boxes.add(bi)
            per_slide_alignment.append(len(aligned_boxes) / len(boxes))

        # Overflow applies to ALL elements (anything off-slide is bad). Margin
        # applies only to BODY content -- titles, footers, and decorative/bleed
        # elements are exempt (they sit near the edge by design).
        slide_overflow_count = 0
        slide_total_elements = 0
        slide_text_overflow_count = 0
        slide_text_box_total = 0
        slide_margin_violations = 0
        slide_margin_body_total = 0
        slide_min_edge_emu = None   # smallest body-shape-to-edge distance this slide
        for shape in slide.shapes:
            try:
                x1, y1 = int(shape.left), int(shape.top)
                x2, y2 = x1 + int(shape.width), y1 + int(shape.height)
            except (TypeError, AttributeError):
                continue
            slide_total_elements += 1
            # element_overflow: a shape extends past the slide edge. For a TEXT
            # BOX, judge by the VISIBLE TEXT extent, not the raw box -- generators
            # often size a text box taller/wider than its text, so the empty box
            # hangs off-slide while the text itself fits fine on screen (false
            # positive). For tables/charts/pictures/empty shapes the box IS the
            # rendered content, so the plain box-vs-edge check is correct and
            # unchanged (e.g. a table clipped off the right edge is real).
            is_texty = getattr(shape, "has_text_frame", False) and shape.text.strip()
            if is_texty:
                try:
                    tx2 = x1 + min(int(shape.width), _estimate_text_width(shape))
                    ty2 = y1 + min(int(shape.height), _estimate_text_height(shape))
                except Exception:
                    tx2, ty2 = x2, y2
                tol = ELEMENT_OFF_SLIDE_TOLERANCE_EMU
                off_slide = x1 < -tol or y1 < -tol or tx2 > slide_w + tol or ty2 > slide_h + tol
            else:
                tol = ELEMENT_OFF_SLIDE_TOLERANCE_EMU
                off_slide = x1 < -tol or y1 < -tol or x2 > slide_w + tol or y2 > slide_h + tol
            if off_slide:
                overflow_count += 1
                slide_overflow_count += 1
            # text_overflow: text doesn't fit its box, in ANY direction --
            # horizontal (wrap=off, one-line width > box), vertical (wrap=on,
            # wrapped height > box), or box grown off-slide by autofit. See
            # _text_overflows for the per-wrap/autofit branching.
            if getattr(shape, "has_text_frame", False) and shape.text.strip():
                text_box_total += 1
                slide_text_box_total += 1
                try:
                    if _text_overflows(shape, slide_w, slide_h):
                        text_overflow_count += 1
                        slide_text_overflow_count += 1
                except Exception:
                    pass
            if _is_body_content(shape, slide_w, slide_h):
                margin_body_total += 1
                slide_margin_body_total += 1
                # for a text box use the VISIBLE TEXT extent (tx2/ty2 computed
                # above), not the raw box -- an oversized-but-underfilled box
                # hangs off/near the edge while its text sits comfortably inside.
                # tables/charts/pictures use the raw box (the box IS the content).
                mx2, my2 = (tx2, ty2) if is_texty else (x2, y2)
                min_edge_dist = min(x1, y1, slide_w - mx2, slide_h - my2)
                if slide_min_edge_emu is None or min_edge_dist < slide_min_edge_emu:
                    slide_min_edge_emu = min_edge_dist
                if min_edge_dist < margin_emu:
                    margin_violations += 1
                    slide_margin_violations += 1
            if shape.is_placeholder:
                placeholder_total += 1
                has_text = getattr(shape, "has_text_frame", False) and shape.text.strip()
                is_pic = shape.shape_type == 13
                if not has_text and not is_pic:
                    slide_empty_ph += 1
                    empty_placeholder_count += 1

        per_slide_empty_placeholders.append(slide_empty_ph)
        per_slide_element_overflow.append(
            slide_overflow_count / slide_total_elements if slide_total_elements else 0.0
        )
        per_slide_text_overflow.append(
            slide_text_overflow_count / slide_text_box_total if slide_text_box_total else 0.0
        )
        per_slide_margin.append(
            slide_margin_violations / slide_margin_body_total if slide_margin_body_total else 0.0
        )
        per_slide_min_edge_in.append(
            round(slide_min_edge_emu / INCH_EMU, 3) if slide_min_edge_emu is not None else None
        )

        # Overlap = CONTENT colliding with CONTENT. Decorative shapes with no
        # text -- full-slide background rectangles AND smaller rounded "cards" /
        # accent panels that sit BEHIND text by design -- must not count: text
        # sitting on top of its own background card is intended layout, not a
        # collision. So a shape only participates in the overlap check if it
        # actually carries content: it has non-empty text, OR it's a picture /
        # chart / table / group. A bare empty AUTO_SHAPE / rectangle is dropped.
        # (This replaces an earlier size-only hack that excluded only shapes
        # covering >=90% of the slide, which missed the smaller cards.)
        content_boxes = []
        for sh in slide.shapes:
            cb = _content_box(sh)
            if cb is None:
                continue
            has_text = getattr(sh, "has_text_frame", False) and sh.text.strip()
            st = getattr(sh, "shape_type", None)
            # 13=PICTURE, 3=CHART, 19=TABLE, 6=GROUP -- real content even without text
            is_real_content = st in (13, 3, 19, 6)
            if not has_text and not is_real_content:
                continue  # decorative/empty shape -> not a collision participant
            content_boxes.append(cb)
        slide_overlap_pairs = 0
        slide_total_pairs = 0
        for i in range(len(content_boxes)):
            for j in range(i + 1, len(content_boxes)):
                slide_total_pairs += 1
                total_pairs += 1
                if _iou(content_boxes[i], content_boxes[j]) > params.overlap_iou_threshold:
                    slide_overlap_pairs += 1
                    overlap_pairs += 1
        per_slide_overlap.append(
            slide_overlap_pairs / slide_total_pairs if slide_total_pairs else 0.0
        )

        slide_word_count = 0
        slide_fonts_seen: set = set()
        slide_passing_contrast_runs = 0
        slide_total_runs = 0
        if background_rgb_per_slide is not None and slide_idx < len(background_rgb_per_slide):
            bg_rgb = background_rgb_per_slide[slide_idx]
        else:
            bg_rgb = _slide_background_rgb(slide)
        bg_lum = _relative_luminance(*bg_rgb)

        for shape in slide.shapes:
            if shape.shape_type == 13:  # MSO_SHAPE_TYPE.PICTURE
                image_shape_count += 1

            if not shape.has_text_frame:
                continue
            text_shape_count += 1

            for paragraph in shape.text_frame.paragraphs:
                for run in paragraph.runs:
                    text = run.text or ""
                    slide_word_count += len(text.split())

                    try:
                        font = run.font
                        if font.name:
                            fonts_seen.add(font.name)
                            slide_fonts_seen.add(font.name)
                        if text.strip() and font.color and font.color.type is not None and font.color.rgb is not None:
                            rgb = font.color.rgb
                            text_lum = _relative_luminance(rgb[0], rgb[1], rgb[2])
                            lighter, darker = max(text_lum, bg_lum), min(text_lum, bg_lum)
                            ratio = (lighter + 0.05) / (darker + 0.05)
                            total_runs += 1
                            slide_total_runs += 1
                            if ratio >= params.color_contrast_wcag_ratio:
                                passing_contrast_runs += 1
                                slide_passing_contrast_runs += 1
                    except Exception:
                        pass

        per_slide_word_counts.append(slide_word_count)
        per_slide_font_count.append(len(slide_fonts_seen))
        per_slide_color_contrast.append(
            slide_passing_contrast_runs / slide_total_runs if slide_total_runs else 1.0
        )

    # Every metric below is the RAW measured value -- no soft/hard-cap
    # inversion, no "1.0 = good" rescaling. The number means exactly what its
    # name says.

    # D.2 Overflow: fraction of elements affected (0.0 = none off-slide)
    element_overflow_rate = (overflow_count / total_elements) if total_elements else 0.0
    text_overflow_rate = (text_overflow_count / text_box_total) if text_box_total else 0.0

    # D.3 Overlap: fraction of element pairs that collide
    overlap_rate = (overlap_pairs / total_pairs) if total_pairs else 0.0

    # D.4 Margin: fraction of body-content elements violating the safe zone
    margin_violation_rate = (margin_violations / margin_body_total) if margin_body_total else 0.0

    # D.5 Word count: average words per slide (plain count, no cap/inversion)
    avg_word_count = (
        sum(per_slide_word_counts) / len(per_slide_word_counts)
        if per_slide_word_counts else 0.0
    )

    # D.6 Font consistency: number of distinct fonts used (plain count)
    n_fonts = len(fonts_seen)

    # D.7 Color contrast: pass rate (already a raw ratio, not inverted)
    contrast_pass_rate = passing_contrast_runs / total_runs if total_runs else 1.0

    # D.8 Editability: text-shape ratio (already a raw ratio, not inverted)
    editability_ratio = (
        text_shape_count / (text_shape_count + image_shape_count)
        if (text_shape_count + image_shape_count) else 1.0
    )

    # D.9 Text density: average glyph-area / slide-area coverage ratio
    avg_text_density = (
        sum(per_slide_text_density) / len(per_slide_text_density)
        if per_slide_text_density else 0.0
    )

    # D.10 Alignment: fraction of elements sharing an edge with a neighbor
    # (already a raw ratio, not inverted)
    alignment_ratio = (
        sum(per_slide_alignment) / len(per_slide_alignment) if per_slide_alignment else 1.0
    )

    # D.11 Empty placeholders: fraction of placeholders with no content
    empty_placeholder_rate = (
        empty_placeholder_count / placeholder_total if placeholder_total else 0.0
    )

    return StructuralResult(
        success=1.0,
        element_overflow=element_overflow_rate,
        text_overflow=text_overflow_rate,
        overlap=overlap_rate,
        margin=margin_violation_rate,
        word_count=avg_word_count,
        font_consistency=n_fonts,
        color_contrast=contrast_pass_rate,
        editability=editability_ratio,
        text_density=avg_text_density,
        alignment=alignment_ratio,
        empty_placeholder=empty_placeholder_rate,
        details={
            "n_slides": len(prs.slides),
            "total_elements": total_elements,
            "overflow_count": overflow_count,
            "text_overflow_count": text_overflow_count,
            "text_box_total": text_box_total,
            "overlap_pairs": overlap_pairs,
            "total_pairs": total_pairs,
            "margin_violations": margin_violations,
            "margin_body_total": margin_body_total,
            "empty_placeholder_count": empty_placeholder_count,
            "placeholder_total": placeholder_total,
            "per_slide_word_counts": per_slide_word_counts,
            "distinct_fonts": sorted(fonts_seen),
            "n_fonts": n_fonts,
            "contrast_runs_checked": total_runs,
            "contrast_runs_passing": passing_contrast_runs,
            "text_shape_count": text_shape_count,
            "image_shape_count": image_shape_count,
            "per_slide_text_density": per_slide_text_density,
            "per_slide_overlap": per_slide_overlap,
            "per_slide_alignment": per_slide_alignment,
            "per_slide_empty_placeholders": per_slide_empty_placeholders,
            "per_slide_element_overflow": per_slide_element_overflow,
            "per_slide_text_overflow": per_slide_text_overflow,
            "per_slide_margin": per_slide_margin,
            "per_slide_min_edge_in": per_slide_min_edge_in,
            "per_slide_color_contrast": per_slide_color_contrast,
            "per_slide_font_count": per_slide_font_count,
        },
    )