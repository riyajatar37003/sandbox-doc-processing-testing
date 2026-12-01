"""Routing features for an attachment, computable inside AO-v2 at decision time.

Uses only PyMuPDF (already an AO-v2 dependency, pinned to the same 1.24.14 in the
harness venv) and the standard library, and runs on Python 3.9+. So this exact
file builds the dataset in the eval harness and can be dropped into AO-v2
unchanged to compute the same features when routing: the classifier trains on
what production sees.

Two levels:
    level1(name, mime, size_bytes)  no bytes needed -- what AO-v2's attachment cache
                                    already holds before anything is loaded
    level2(data, name)              needs the file bytes -- pages, text and images
                                    per page, sheets x rows, slides, ...

PDF work is fixed-cost: at most PDF_SAMPLE_PAGES evenly spaced pages are read
(first and last included), whatever the page count, and the whole-document
figures are extrapolated from that sample.

Best-effort: a parse failure leaves the level-2 fields out and sets "parse_error";
nothing here raises.

    python3 doc_features.py <file> [<file> ...]     # print features as JSON
"""

from __future__ import annotations

import csv
import io
import json
import mimetypes
import re
import statistics
import struct
import sys
import time
import zipfile
from pathlib import Path

PDF_SAMPLE_PAGES = 8
TEXT_PAGE_MIN_CHARS = 100  # a PDF page with fewer extractable chars has no usable text layer
CSV_SNIFF_BYTES = 64 * 1024

FAMILY = {
    ".pdf": "pdf",
    ".png": "image", ".jpg": "image", ".jpeg": "image", ".gif": "image", ".webp": "image",
    ".bmp": "image", ".tif": "image", ".tiff": "image",
    ".xlsx": "sheet", ".xlsm": "sheet", ".xls": "sheet", ".csv": "sheet", ".tsv": "sheet",
    ".docx": "doc", ".doc": "doc", ".rtf": "doc", ".odt": "doc",
    ".pptx": "slides", ".ppt": "slides", ".odp": "slides",
    ".txt": "text", ".md": "text", ".json": "text", ".xml": "text", ".html": "text",
    ".htm": "text", ".log": "text", ".yaml": "text", ".yml": "text",
}


# ---------------------------------------------------------------- public API

def level1(name: str, mime: str = "", size_bytes=None) -> dict:
    ext = Path(name or "").suffix.lower()
    return {
        "name": name,
        "ext": ext,
        "family": FAMILY.get(ext, "other"),
        "mime": mime or mimetypes.guess_type(name or "")[0] or "",
        "size_bytes": size_bytes,
    }


def level2(data: bytes, name: str) -> dict:
    ext = Path(name or "").suffix.lower()
    parser = _PARSERS.get(ext)
    if parser is None:
        return {}
    t0 = time.perf_counter()
    try:
        out = parser(data, ext)
    except Exception as e:  # noqa: BLE001 -- features are best-effort
        out = {"parse_error": f"{type(e).__name__}: {e}"[:200]}
    out["parse_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return out


def features(data: bytes, name: str, mime: str = "") -> dict:
    return {**level1(name, mime, len(data)), **level2(data, name)}


def features_from_path(path, mime: str = "") -> dict:
    p = Path(path)
    try:
        data = p.read_bytes()
    except OSError as e:
        return {**level1(p.name, mime), "parse_error": f"read: {e}"}
    return features(data, p.name, mime)


# ---------------------------------------------------------------- pdf

def _sample_indices(n: int, k: int = PDF_SAMPLE_PAGES) -> list:
    """Evenly spaced pages, first and last included. Even spacing keeps the
    per-page ratios unbiased; forcing extra pages at the start over-weights the
    cover and front matter (3 text pages + 358 image pages read as 25% text)."""
    if n <= k:
        return list(range(n))
    return sorted({round(i * (n - 1) / (k - 1)) for i in range(k)})


def _p75(values: list) -> float:
    s = sorted(values)
    return float(s[int(0.75 * (len(s) - 1))]) if s else 0.0


def _pdf(data: bytes, ext: str) -> dict:
    import fitz  # PyMuPDF

    doc = fitz.open(stream=data, filetype="pdf")
    try:
        out = {"encrypted": bool(doc.needs_pass)}
        if doc.needs_pass:
            return out
        n = doc.page_count
        meta = doc.metadata or {}
        out.update({
            "pages": n,
            "is_form": bool(doc.is_form_pdf),
            "producer": meta.get("producer") or "",
            "creator": meta.get("creator") or "",
        })
        idx = _sample_indices(n)
        chars, images = [], []
        for i in idx:
            page = doc.load_page(i)
            chars.append(len(page.get_text("text").strip()))
            images.append(len(page.get_images(full=False)))
        if not idx:
            return out
        first = doc.load_page(0).rect
        mean = statistics.mean(chars)
        out.update({
            "pages_sampled": len(idx),
            "sampled_pages": idx,
            "text_chars_sampled": chars,
            "images_sampled": images,
            "text_layer_ratio": round(sum(c >= TEXT_PAGE_MIN_CHARS for c in chars) / len(chars), 3),
            "image_page_ratio": round(sum(m > 0 for m in images) / len(images), 3),
            # p75 rather than mean: a sparse cover plus a dense body would be
            # under-estimated by the mean, and under-estimating volume is the
            # costly direction (it routes a too-big file direct).
            "est_text_chars": int(_p75(chars) * n),
            "text_chars_cv": round(statistics.pstdev(chars) / mean, 3) if len(chars) > 1 and mean else 0.0,
            "page_size_pt": [round(first.width), round(first.height)],
        })
        return out
    finally:
        doc.close()


# ---------------------------------------------------------------- images

_JPEG_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


def _image_size(data: bytes):
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return struct.unpack(">II", data[16:24])
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return struct.unpack("<HH", data[6:10])
    if data[:2] == b"BM":
        w, h = struct.unpack("<ii", data[18:26])
        return w, abs(h)
    if data[:2] == b"\xff\xd8":  # JPEG: walk segments to the first start-of-frame
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in _JPEG_SOF:
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return w, h
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return None


def _image(data: bytes, ext: str) -> dict:
    size = _image_size(data)
    if size is None:  # webp, tiff, ...: let PyMuPDF decode it
        import fitz

        pix = fitz.Pixmap(data)
        size = (pix.width, pix.height)
    w, h = size
    return {"width": w, "height": h, "megapixels": round(w * h / 1e6, 2)}


# ---------------------------------------------------------------- office (zip of XML)

_SHEET_NAME_RE = re.compile(rb'<sheet\b[^>]*\bname="([^"]*)"')
_DIM_RE = re.compile(rb'<dimension\b[^>]*\bref="([A-Z]+)(\d+)(?::([A-Z]+)(\d+))?"')


def _col_index(letters: bytes) -> int:
    n = 0
    for ch in letters.decode():
        n = n * 26 + (ord(ch) - 64)
    return n


def _app_props(z: zipfile.ZipFile) -> dict:
    try:
        xml = z.read("docProps/app.xml")
    except KeyError:
        return {}
    out = {}
    for tag in ("Pages", "Words", "Slides"):
        m = re.search(rb"<%s>(\d+)</%s>" % (tag.encode(), tag.encode()), xml)
        if m:
            out[f"app_{tag.lower()}"] = int(m.group(1))
    return out


def _xlsx(data: bytes, ext: str) -> dict:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = z.namelist()
        sheet_names = [s.decode("utf-8", "replace") for s in _SHEET_NAME_RE.findall(z.read("xl/workbook.xml"))]
        sheets = []
        for part in sorted(n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n)):
            xml = z.read(part)
            m = _DIM_RE.search(xml[:4096])
            if m and m.group(3):
                rows = int(m.group(4)) - int(m.group(2)) + 1
                cols = _col_index(m.group(3)) - _col_index(m.group(1)) + 1
            else:  # no/single-cell dimension (write-only workbooks): count rows
                rows, cols = xml.count(b"<row ") + xml.count(b"<row>"), None
            sheets.append({"rows": rows, "cols": cols, "formula_cells": xml.count(b"<f>") + xml.count(b"<f ")})
    return {
        "sheet_count": len(sheets),
        "sheet_names": sheet_names,
        "sheets": sheets,
        "rows_total": sum(s["rows"] for s in sheets),
        "rows_max": max((s["rows"] for s in sheets), default=0),
        "has_charts": any(n.startswith("xl/charts/") for n in names),
        "has_pivot_tables": any(n.startswith("xl/pivotTables/") for n in names),
    }


def _docx(data: bytes, ext: str) -> dict:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = z.namelist()
        xml = z.read("word/document.xml")
        out = {
            "paragraphs": len(re.findall(rb"<w:p[ >]", xml)),
            "tables": len(re.findall(rb"<w:tbl[ >]", xml)),
            "text_chars_total": sum(len(t) for t in re.findall(rb"<w:t(?:\s[^>]*)?>([^<]*)</w:t>", xml)),
            "media_files": sum(1 for n in names if n.startswith("word/media/")),
            "has_charts": any(n.startswith("word/charts/") for n in names),
        }
        out.update(_app_props(z))
    return out


def _pptx(data: bytes, ext: str) -> dict:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = z.namelist()
        slides = sorted(n for n in names if re.match(r"ppt/slides/slide\d+\.xml$", n))
        chars, tables = [], 0
        for s in slides:
            xml = z.read(s)
            chars.append(sum(len(t) for t in re.findall(rb"<a:t>([^<]*)</a:t>", xml)))
            tables += len(re.findall(rb"<a:tbl[ >]", xml))
        out = {
            "slides": len(slides),
            "text_chars_total": sum(chars),
            "tables": tables,
            "charts": sum(1 for n in names if re.match(r"ppt/charts/chart\d+\.xml$", n)),
            "media_files": sum(1 for n in names if n.startswith("ppt/media/")),
        }
        out.update(_app_props(z))
    return out


# ---------------------------------------------------------------- csv / text

def _csv(data: bytes, ext: str) -> dict:
    head = data[:CSV_SNIFF_BYTES].decode("utf-8", "replace")
    delim = "\t" if ext == ".tsv" else ","
    try:
        delim = csv.Sniffer().sniff(head, delimiters=",;\t|").delimiter
    except csv.Error:
        pass
    first = next(csv.reader(io.StringIO(head), delimiter=delim), [])
    lines = data.count(b"\n") + (0 if data.endswith(b"\n") or not data else 1)
    return {"delimiter": delim, "rows_total": lines, "cols": len(first), "header": first[:50]}


def _text(data: bytes, ext: str) -> dict:
    return {"text_chars_total": len(data.decode("utf-8", "replace")), "lines": data.count(b"\n") + 1}


_PARSERS = {
    ".pdf": _pdf,
    ".xlsx": _xlsx, ".xlsm": _xlsx,
    ".docx": _docx,
    ".pptx": _pptx,
    ".csv": _csv, ".tsv": _csv,
    **{e: _image for e, f in FAMILY.items() if f == "image"},
    **{e: _text for e, f in FAMILY.items() if f == "text"},
}


if __name__ == "__main__":
    for arg in sys.argv[1:]:
        print(json.dumps(features_from_path(arg), indent=1, default=str))
