"""Fixed router feature columns from doc_features output (one dict per attached file).

The single place that turns file features into model inputs. Used to build the
training set and at prediction time (and, later, inside AO-v2), so the columns
always match. Standard library only; Python 3.9+.

    feature_row(files, level)   -> {column: float | None}   None = not applicable / unknown
    text_input(question, files) -> "[pdf] <question>"       input to the text model
"""

from __future__ import annotations

FAMILIES = ("pdf", "sheet", "doc", "slides", "image", "text", "other")

# Level 1: known before any file is loaded (AO-v2's attachment cache).
LEVEL1 = ["n_files", "size_mb_total", "size_mb_max", *[f"has_{f}" for f in FAMILIES]]

# Level 2: needs the file bytes (doc_features.level2).
LEVEL2 = [
    "content_units_total",       # pdf pages + sheet rows + slides + doc paragraphs + text lines
    "est_text_chars_total",      # pdf (extrapolated) + docx/pptx/text chars
    "pdf_pages_max", "pdf_text_layer_min", "pdf_image_page_ratio_max", "pdf_encrypted_any", "pdf_form_any",
    "sheet_rows_max", "sheet_count_total", "sheet_formula_cells_total",
    "slides_total", "doc_paragraphs_total", "doc_tables_total", "image_megapixels_max",
]


def columns(level: int) -> list:
    return LEVEL1 + (LEVEL2 if level >= 2 else [])


def _vals(files: list, family: str, key: str) -> list:
    return [f[key] for f in files if f.get("family") == family and isinstance(f.get(key), (int, float))]


def _max(v):
    return float(max(v)) if v else None


def _min(v):
    return float(min(v)) if v else None


def _sum(v):
    return float(sum(v)) if v else None


def feature_row(files: list, level: int = 2) -> dict:
    files = files or []
    sizes = [f["size_bytes"] for f in files if isinstance(f.get("size_bytes"), (int, float))]
    fams = {f.get("family") or "other" for f in files}
    row = {
        "n_files": float(len(files)),
        "size_mb_total": round(sum(sizes) / 1e6, 3) if sizes else None,
        "size_mb_max": round(max(sizes) / 1e6, 3) if sizes else None,
        **{f"has_{fam}": float(fam in fams) for fam in FAMILIES},
    }
    if level < 2:
        return row

    sheet_formulas = [sum(s.get("formula_cells") or 0 for s in f.get("sheets") or [])
                      for f in files if f.get("family") == "sheet" and f.get("sheets")]
    units = (_vals(files, "pdf", "pages") + _vals(files, "sheet", "rows_total") + _vals(files, "slides", "slides")
             + _vals(files, "doc", "paragraphs") + _vals(files, "text", "lines"))
    chars = (_vals(files, "pdf", "est_text_chars") + _vals(files, "doc", "text_chars_total")
             + _vals(files, "slides", "text_chars_total") + _vals(files, "text", "text_chars_total"))
    row.update({
        "content_units_total": _sum(units),
        "est_text_chars_total": _sum(chars),
        "pdf_pages_max": _max(_vals(files, "pdf", "pages")),
        "pdf_text_layer_min": _min(_vals(files, "pdf", "text_layer_ratio")),
        "pdf_image_page_ratio_max": _max(_vals(files, "pdf", "image_page_ratio")),
        "pdf_encrypted_any": _max([float(bool(f.get("encrypted"))) for f in files if f.get("family") == "pdf"]),
        "pdf_form_any": _max([float(bool(f.get("is_form"))) for f in files if f.get("family") == "pdf"]),
        "sheet_rows_max": _max(_vals(files, "sheet", "rows_max") or _vals(files, "sheet", "rows_total")),
        "sheet_count_total": _sum(_vals(files, "sheet", "sheet_count")),
        "sheet_formula_cells_total": _sum(sheet_formulas),
        "slides_total": _sum(_vals(files, "slides", "slides")),
        "doc_paragraphs_total": _sum(_vals(files, "doc", "paragraphs")),
        "doc_tables_total": _sum(_vals(files, "doc", "tables")),
        "image_megapixels_max": _max(_vals(files, "image", "megapixels")),
    })
    return row


def text_input(question: str, files: list) -> str:
    fams = sorted({f.get("family") or "other" for f in files or []}) or ["none"]
    return f"[{','.join(fams)}] {(question or '').strip()}"


def group_key(files: list) -> str:
    """Cases on the same file(s) share a group, so a train/test split never puts one
    file on both sides."""
    return "|".join(sorted(f.get("name") or "?" for f in files or [])) or "no-file"
