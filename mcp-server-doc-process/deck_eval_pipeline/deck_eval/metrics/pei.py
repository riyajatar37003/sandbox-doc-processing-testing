"""Branch C: Presentation Editability Intelligence (PEI), L0-L5.

Source: SlidesGen-Bench paper Section 2.4 + Appendix K (K.1-K.6).

This is NOT present as runnable code in the public SlidesGen-Bench release --
`docs/pei.md` there is a human-facing manual protocol, and the README's claim of a
"fully automatic python-pptx parser" has no matching script in `eval/`. This module
implements it from scratch directly against Appendix K's automated-pipeline
description (K.5: "programmatically unzips the archive and scans the underlying
Office Open XML tree") and the sequential knockout protocol in K.4.3 ("Protocol C:
The PPTx Flow" -- stop immediately at the first failed gate).

Limitation, disclosed same as the paper's own Sec 6 Limitations: several of the
paper's *human* checks are literally "zoom the browser to 400% and look" (L2) or
"open Slide Show and watch it" (L5). Those visual/behavioral checks are approximated
here with static XML-structure proxies (vector geometry presence, animation timing
nodes, valid chart/data links) since this module never renders the deck. Each
approximation is called out at its check site.
"""

from __future__ import annotations

import os
import zipfile
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from xml.etree import ElementTree as ET

from deck_eval.core.config import FORMAT_MAX_LEVEL, PEI_LEVEL_NAMES

NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "c": "http://schemas.openxmlformats.org/drawingml/2006/chart",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "ct": "http://schemas.openxmlformats.org/package/2006/content-types",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
}


@dataclass
class PEIResult:
    level: int
    level_name: str
    max_attainable_level: int
    gates: Dict[str, bool] = field(default_factory=dict)  # T1..T5 -> pass/fail
    stop_reason: Optional[str] = None
    subcriteria: Dict[str, bool] = field(default_factory=dict)  # Appendix L, Table 17
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "level": self.level,
            "level_name": self.level_name,
            "max_attainable_level": self.max_attainable_level,
            "gates": self.gates,
            "stop_reason": self.stop_reason,
            "subcriteria": self.subcriteria,
            "details": self.details,
        }


def _read_xml(zf: zipfile.ZipFile, name: str) -> Optional[ET.Element]:
    try:
        with zf.open(name) as f:
            return ET.parse(f).getroot()
    except KeyError:
        return None
    except ET.ParseError:
        return None


def _slide_part_names(zf: zipfile.ZipFile) -> List[str]:
    names = [n for n in zf.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml")]

    def idx(name: str) -> int:
        stem = os.path.basename(name).replace("slide", "").replace(".xml", "")
        try:
            return int(stem)
        except ValueError:
            return 0

    return sorted(names, key=idx)


def evaluate_pei(pptx_path: str) -> PEIResult:
    ext = os.path.splitext(pptx_path)[1].lower()
    max_level = FORMAT_MAX_LEVEL.get(ext, 5)

    if ext not in (".pptx", ".potx"):
        # K.2.1 / K.2.2: static/web inputs never get the full XML deep-scan.
        level = 0 if max_level == 0 else min(2, max_level)
        return PEIResult(
            level=level,
            level_name=PEI_LEVEL_NAMES[level],
            max_attainable_level=max_level,
            stop_reason=f"format-conditional cap for {ext} (Appendix K.2)",
        )

    try:
        zf = zipfile.ZipFile(pptx_path)
    except (zipfile.BadZipFile, FileNotFoundError) as exc:
        return PEIResult(level=0, level_name=PEI_LEVEL_NAMES[0], max_attainable_level=0,
                          stop_reason=f"unreadable pptx: {exc}")

    with zf:
        slide_names = _slide_part_names(zf)
        if not slide_names:
            return PEIResult(level=0, level_name=PEI_LEVEL_NAMES[0], max_attainable_level=max_level,
                              stop_reason="no slide parts found")

        slides_xml = [(_read_xml(zf, n), n) for n in slide_names]
        slides_xml = [(root, n) for root, n in slides_xml if root is not None]

        gates: Dict[str, bool] = {}
        details: Dict[str, Any] = {}

        # ---- Step 1 / T1 (L1 gate): Text Integrity -----------------------------
        step1_ok, step1_level_on_fail, step1_details = _check_text_integrity(slides_xml)
        gates["T1"] = step1_ok
        details["text_integrity"] = step1_details
        if not step1_ok:
            return _finish(step1_level_on_fail, max_level, gates, details,
                            "Step 1 (L1 gate) failed: " + step1_details.get("reason", ""))

        # ---- Step 2 / T2 (L2 gate): Vector Fidelity ----------------------------
        step2_ok, step2_details = _check_vector_fidelity(slides_xml)
        gates["T2"] = step2_ok
        details["vector_fidelity"] = step2_details
        if not step2_ok:
            return _finish(1, max_level, gates, details, "Step 2 (L2 gate) failed: " + step2_details.get("reason", ""))

        # ---- Step 3 / T3 (L3 gate): Structural Logic ---------------------------
        step3_ok, step3_details = _check_structural_logic(zf, slides_xml)
        gates["T3"] = step3_ok
        details["structural_logic"] = step3_details
        if not step3_ok:
            return _finish(2, max_level, gates, details, "Step 3 (L3 gate) failed: " + step3_details.get("reason", ""))

        # ---- Step 4 / T4 (L4 gate): Data Native --------------------------------
        step4_ok, step4_details = _check_data_native(zf)
        gates["T4"] = step4_ok
        details["data_native"] = step4_details
        if not step4_ok:
            return _finish(3, max_level, gates, details, "Step 4 (L4 gate) failed: " + step4_details.get("reason", ""))

        # ---- Step 5 / T5 (L5 gate): Cinematic ----------------------------------
        step5_ok, step5_details = _check_cinematic(zf, slides_xml)
        gates["T5"] = step5_ok
        details["cinematic"] = step5_details
        if not step5_ok:
            return _finish(4, max_level, gates, details, "Step 5 (L5 gate) failed: " + step5_details.get("reason", ""))

        return _finish(5, max_level, gates, details, None)


def _finish(level: int, max_level: int, gates: Dict[str, bool], details: Dict[str, Any],
            stop_reason: Optional[str]) -> PEIResult:
    level = min(level, max_level)
    subcriteria = {
        "text_object_editability": gates.get("T1", False),
        "object_separability": details.get("structural_logic", {}).get("grouping_ok", False),
        "grouping": details.get("structural_logic", {}).get("grouping_ok", False),
        "native_chart_table_editability": gates.get("T4", False),
        "narrative_structure": details.get("structural_logic", {}).get("master_inheritance_ok", False),
        "animation_multimedia_support": gates.get("T5", False),
    }
    return PEIResult(level=level, level_name=PEI_LEVEL_NAMES[level], max_attainable_level=max_level,
                      gates=gates, stop_reason=stop_reason, subcriteria=subcriteria, details=details)


# ---------------------------------------------------------------------------
# Step 1 (L1 gate): Text Integrity Check
# ---------------------------------------------------------------------------

def _check_text_integrity(slides_xml):
    total_chars = 0
    n_text_boxes = 0
    n_fragmented_like = 0
    n_pictures = 0

    for root, _ in slides_xml:
        for pic in root.iter(f"{{{NS['p']}}}pic"):
            n_pictures += 1

        for tx in root.iter(f"{{{NS['p']}}}txBody"):
            paragraphs = tx.findall(f"{{{NS['a']}}}p")
            if not paragraphs:
                continue
            n_text_boxes += 1
            box_text_len = 0
            for para in paragraphs:
                for t in para.iter(f"{{{NS['a']}}}t"):
                    box_text_len += len((t.text or "").strip())
            total_chars += box_text_len
            # Heuristic proxy for "paragraphs split into multiple single-line boxes":
            # a real text box holding a short single word/line, repeated widely, reads
            # as OCR-style reconstruction rather than authored prose.
            if 0 < box_text_len <= 12 and len(paragraphs) <= 1:
                n_fragmented_like += 1

    if total_chars == 0:
        reason = f"zero editable <a:t> text content found across {len(slides_xml)} slide(s) ({n_pictures} picture(s) present) -- content is rasterized pixels"
        return False, 0, {"reason": reason, "total_chars": total_chars, "n_pictures": n_pictures}

    if n_text_boxes >= 8 and n_fragmented_like / n_text_boxes > 0.5:
        reason = (f"{n_fragmented_like}/{n_text_boxes} text boxes look OCR-fragmented "
                   "(short single-line boxes) -- approximation of the paper's 'edit-to-double-length "
                   "reflow' check, since that requires an interactive edit we cannot perform statically")
        return False, 1, {"reason": reason, "n_text_boxes": n_text_boxes, "n_fragmented_like": n_fragmented_like}

    return True, None, {"total_chars": total_chars, "n_text_boxes": n_text_boxes, "n_pictures": n_pictures}


# ---------------------------------------------------------------------------
# Step 2 (L2 gate): Vector Fidelity Check
# ---------------------------------------------------------------------------

_ICON_SIZE_EMU = 1_143_000  # ~1.25in; small raster images in this range are icon-shaped

def _check_vector_fidelity(slides_xml):
    n_vector_shapes = 0
    n_small_pictures = 0
    n_pictures = 0

    for root, _ in slides_xml:
        for sp in root.iter(f"{{{NS['p']}}}sp"):
            geom = sp.find(f".//{{{NS['a']}}}custGeom")
            prst = sp.find(f".//{{{NS['a']}}}prstGeom")
            if geom is not None or prst is not None:
                n_vector_shapes += 1
        for _ in root.iter(f"{{{NS['p']}}}cxnSp"):
            n_vector_shapes += 1

        for pic in root.iter(f"{{{NS['p']}}}pic"):
            n_pictures += 1
            xfrm = pic.find(f".//{{{NS['a']}}}xfrm")
            if xfrm is not None:
                ext = xfrm.find(f"{{{NS['a']}}}ext")
                if ext is not None:
                    try:
                        cx, cy = int(ext.get("cx", 0)), int(ext.get("cy", 0))
                        if 0 < cx <= _ICON_SIZE_EMU and 0 < cy <= _ICON_SIZE_EMU:
                            n_small_pictures += 1
                    except (TypeError, ValueError):
                        pass

    # NOTE: we cannot actually zoom to 400% and inspect for pixelation (K.4.2
    # Step 2 is a rendered-visual check). Proxy: flag only when the deck relies
    # entirely on small raster images for icon-scale content with zero vector
    # shapes anywhere -- i.e. every icon/diagram-like element is a bitmap.
    if n_vector_shapes == 0 and n_small_pictures >= 3:
        reason = (f"{n_small_pictures} icon-sized raster image(s) and zero vector shapes "
                   "(<a:custGeom>/<a:prstGeom>/<p:cxnSp>) -- icons/diagrams appear to be "
                   "flattened screenshots rather than scalable primitives")
        return False, {"reason": reason, "n_vector_shapes": n_vector_shapes, "n_small_pictures": n_small_pictures}

    return True, {"n_vector_shapes": n_vector_shapes, "n_small_pictures": n_small_pictures, "n_pictures": n_pictures}


# ---------------------------------------------------------------------------
# Step 3 (L3 gate): Structural Logic Check (grouping + master inheritance)
# ---------------------------------------------------------------------------

_GROUPING_SHAPE_THRESHOLD = 8   # "complex" slide: enough shapes that grouping should matter
_BACKGROUND_AREA_FRACTION = 0.85

def _shape_area_and_count(root) -> int:
    n = 0
    for tag in (f"{{{NS['p']}}}sp", f"{{{NS['p']}}}pic", f"{{{NS['p']}}}graphicFrame", f"{{{NS['p']}}}cxnSp"):
        n += len(root.findall(f".//{tag}"))
    return n


def _slide_dimensions(zf: zipfile.ZipFile):
    root = _read_xml(zf, "ppt/presentation.xml")
    if root is None:
        return None
    sz = root.find(f"{{{NS['p']}}}sldSz")
    if sz is None:
        return None
    try:
        return int(sz.get("cx")), int(sz.get("cy"))
    except (TypeError, ValueError):
        return None


def _background_like_signature(sp, slide_w, slide_h):
    """Returns a signature tuple if this shape covers most of the slide (background-like)."""
    xfrm = sp.find(f".//{{{NS['a']}}}xfrm")
    if xfrm is None or slide_w is None:
        return None
    ext = xfrm.find(f"{{{NS['a']}}}ext")
    off = xfrm.find(f"{{{NS['a']}}}off")
    if ext is None or off is None:
        return None
    try:
        cx, cy = int(ext.get("cx", 0)), int(ext.get("cy", 0))
        x, y = int(off.get("x", 0)), int(off.get("y", 0))
    except (TypeError, ValueError):
        return None
    if cx * cy >= _BACKGROUND_AREA_FRACTION * slide_w * slide_h:
        fill = sp.find(f".//{{{NS['a']}}}solidFill/{{{NS['a']}}}srgbClr")
        color = fill.get("val") if fill is not None else None
        return (round(x / 10000), round(y / 10000), round(cx / 10000), round(cy / 10000), color)
    return None


def _check_structural_logic(zf: zipfile.ZipFile, slides_xml):
    n_groups = 0
    max_shapes_on_a_slide = 0
    slide_w, slide_h = (_slide_dimensions(zf) or (None, None))

    bg_signatures: Dict[tuple, int] = {}

    for root, _ in slides_xml:
        n_groups += len(root.findall(f".//{{{NS['p']}}}grpSp"))
        n_shapes = _shape_area_and_count(root)
        max_shapes_on_a_slide = max(max_shapes_on_a_slide, n_shapes)

        for sp in root.findall(f".//{{{NS['p']}}}sp"):
            sig = _background_like_signature(sp, slide_w, slide_h)
            if sig is not None:
                bg_signatures[sig] = bg_signatures.get(sig, 0) + 1

    grouping_ok = not (n_groups == 0 and max_shapes_on_a_slide > _GROUPING_SHAPE_THRESHOLD)

    n_slides = len(slides_xml)
    hardcoded_bg = any(count >= max(2, n_slides // 2) for count in bg_signatures.values()) if n_slides > 1 else False
    master_inheritance_ok = not hardcoded_bg

    if not grouping_ok:
        reason = (f"a slide has {max_shapes_on_a_slide} loose shapes with zero <p:grpSp> "
                   "groups anywhere in the deck (Atomic Isolation)")
        return False, {"reason": reason, "grouping_ok": False, "master_inheritance_ok": master_inheritance_ok,
                        "n_groups": n_groups, "max_shapes_on_a_slide": max_shapes_on_a_slide}

    if not master_inheritance_ok:
        reason = "an identical full-slide background shape is redefined per-slide rather than inherited from the Master (Hardcoded Backgrounds)"
        return False, {"reason": reason, "grouping_ok": grouping_ok, "master_inheritance_ok": False,
                        "n_groups": n_groups, "repeated_background_signature_count": max(bg_signatures.values()) if bg_signatures else 0}

    return True, {"grouping_ok": True, "master_inheritance_ok": True, "n_groups": n_groups,
                   "max_shapes_on_a_slide": max_shapes_on_a_slide}


# ---------------------------------------------------------------------------
# Step 4 (L4 gate): Data Native Check
# ---------------------------------------------------------------------------

def _check_data_native(zf: zipfile.ZipFile):
    chart_names = [n for n in zf.namelist() if n.startswith("ppt/charts/chart") and n.endswith(".xml")]
    if not chart_names:
        return False, {"reason": "no <c:chart> parts found in ppt/charts/ -- nothing to grant native-data credit for",
                        "n_charts": 0}

    n_valid = 0
    n_broken = 0
    for chart_name in chart_names:
        root = _read_xml(zf, chart_name)
        if root is None:
            n_broken += 1
            continue
        ext_data = root.find(f".//{{{NS['c']}}}externalData")
        if ext_data is None:
            n_broken += 1
            continue
        rid = ext_data.get(f"{{{NS['r']}}}id")
        rels_name = chart_name.replace("charts/chart", "charts/_rels/chart") + ".rels"
        rels_root = _read_xml(zf, rels_name)
        target = None
        if rels_root is not None and rid is not None:
            for rel in rels_root.iter(f"{{{NS['rel']}}}Relationship"):
                if rel.get("Id") == rid:
                    target = rel.get("Target")
                    break
        if not target:
            n_broken += 1
            continue
        embed_path = os.path.normpath(os.path.join(os.path.dirname(chart_name), target)).replace(os.sep, "/")
        if embed_path not in zf.namelist():
            n_broken += 1
            continue
        n_valid += 1

    if n_valid == 0:
        return False, {"reason": f"{len(chart_names)} chart part(s) found but none have a valid embedded-xlsx <c:externalData> link",
                        "n_charts": len(chart_names), "n_valid": 0, "n_broken": n_broken}

    return True, {"n_charts": len(chart_names), "n_valid": n_valid, "n_broken": n_broken}


# ---------------------------------------------------------------------------
# Step 5 (L5 gate): Cinematic Check
# ---------------------------------------------------------------------------

def _check_cinematic(zf: zipfile.ZipFile, slides_xml):
    n_bld = 0
    n_transitions = 0
    for root, _ in slides_xml:
        timing = root.find(f".//{{{NS['p']}}}timing")
        if timing is not None and timing.find(f".//{{{NS['p']}}}bldLst") is not None:
            n_bld += 1
        if root.find(f".//{{{NS['p']}}}transition") is not None:
            n_transitions += 1

    media_names = [n for n in zf.namelist() if n.startswith("ppt/media/") and
                   n.lower().endswith((".mp4", ".mov", ".wmv", ".avi", ".mp3", ".wav", ".m4a"))]
    n_native_media_refs = 0
    for root, _ in slides_xml:
        for tag in ("videoFile", "audioFile", "audioCd"):
            n_native_media_refs += len(root.findall(f".//{{{NS['a']}}}{tag}"))

    if n_bld == 0 and n_transitions == 0 and n_native_media_refs == 0:
        return False, {"reason": "no <p:timing>/<p:bldLst> build animations, <p:transition> nodes, or natively embedded media playback found -- static slides only",
                        "n_bld": 0, "n_transitions": 0, "n_native_media_refs": 0, "n_media_files": len(media_names)}

    return True, {"n_bld": n_bld, "n_transitions": n_transitions, "n_native_media_refs": n_native_media_refs,
                   "n_media_files": len(media_names)}
