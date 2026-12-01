#!/usr/bin/env python3
"""Doc-QnA router, design C: one self-contained inference script (no LLM call).

Decides for one question and its attached file(s) whether the turn goes DIRECT (the file goes to the AI, one call) or to
the SANDBOX (the AI writes and runs code on the file). Spreadsheets (.csv, .tsv, .xlsx, .xls, .xlsm, .xlsb, .ods, .numbers)
always go to the sandbox, by rule; everything else is scored by the model. Design C: the file's statistics are written as
words in front of the question, e.g. "[pdf] (352 pages, images on 80% of pages, 1.2 million characters, 12 MB) How many
figures are in the document?", and one fine-tuned BERT encoder (bge-small) reads it; above the threshold (1/3) -> sandbox.

Needs: python 3.10+, torch, numpy, transformers, PyMuPDF (for PDFs), and the model folder (encoder/, heads.pt, router.json).

    python route_question.py --question "How many figures are in the report?" --files report.pdf
    python route_question.py --model path/to/router --question "..." --files a.pdf b.docx --show-text

    from route_question import Router as _R, load_router          # in Python
    r = load_router("path/to/router")
    r.route("How many figures are in the report?", ["report.pdf"])  # {"route": "sandbox", "p_sandbox": 0.99, "threshold": 0.3333}
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import mimetypes
import re
import statistics
import struct
import sys
import time
import zipfile
from pathlib import Path

import numpy as np
import torch
from torch import nn

BASE = "BAAI/bge-small-en-v1.5"
OPS = ['lookup', 'few_values_arithmetic', 'aggregate_many', 'count_many', 'distinct_values', 'summarise_explain', 'produce_or_modify_file', 'other']
SCOPES = ['single_location', 'few_pages', 'whole_document']
SPREADSHEET = {".csv", ".tsv", ".xlsx", ".xls", ".xlsm", ".xlsb", ".ods", ".numbers"}   # always the sandbox


class StaticEncoder(nn.Module):   # only for static lookup-table encoders; design C uses a transformer
    def __init__(self, base):
        raise NotImplementedError("static encoders are not supported by this script")


# ---------------------------------------------------------------- file reading (doc_features.py)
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


# ---------------------------------------------------------------- file statistics (featurize.py)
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

# ---------------------------------------------------------------- the model (train_fused.py)
def prefix(text_input: str) -> str:
    return text_input.split("] ", 1)[0] + "] " if text_input.startswith("[") else ""


def _num(v: float) -> str:
    v = float(v)
    if v >= 1e6:
        return f"{v / 1e6:.1f} million"
    if v >= 1e4:
        return f"{v / 1e3:.0f} thousand"
    return f"{v:.0f}" if v >= 10 or v == int(v) else f"{v:.1f}"


def feat_text(r: dict) -> str:
    """The same file statistics the file branch gets, written as words (variant text_feats: no file branch)."""
    g = lambda k: r.get(f"f_{k}")  # noqa: E731
    out = []
    if (g("n_files") or 0) > 1:
        out.append(f"{_num(g('n_files'))} files")
    if g("pdf_pages_max"):
        out.append(f"{_num(g('pdf_pages_max'))} pages")
        if g("pdf_text_layer_min") == 0:
            out.append("no text layer")
        if g("pdf_image_page_ratio_max") is not None:
            out.append(f"images on {100 * float(g('pdf_image_page_ratio_max')):.0f}% of pages")
        if g("pdf_encrypted_any"):
            out.append("encrypted")
        if g("pdf_form_any"):
            out.append("form")
    if g("slides_total"):
        out.append(f"{_num(g('slides_total'))} slides")
    if g("doc_paragraphs_total"):
        out.append(f"{_num(g('doc_paragraphs_total'))} paragraphs")
    if g("doc_tables_total"):
        out.append(f"{_num(g('doc_tables_total'))} tables")
    if g("sheet_rows_max"):
        out.append(f"{_num(g('sheet_rows_max'))} rows")
    if g("image_megapixels_max"):
        out.append(f"image {_num(g('image_megapixels_max'))} megapixels")
    if g("est_text_chars_total"):
        out.append(f"{_num(g('est_text_chars_total'))} characters")
    if g("size_mb_total") is not None:
        out.append(f"{_num(g('size_mb_total'))} MB")
    return ", ".join(out)


class Scaler:
    """value -> [sign*log1p(|v|) standardised, missing flag]; missing -> 0."""

    def __init__(self, cols):
        self.cols, self.mu, self.sd = list(cols), None, None

    def _raw(self, rows):
        V = np.array([[np.nan if r.get(f"f_{c}") is None else float(r[f"f_{c}"]) for c in self.cols] for r in rows])
        return np.sign(V) * np.log1p(np.abs(V))

    def fit(self, rows):
        import warnings
        warnings.filterwarnings("ignore", category=RuntimeWarning)  # all-missing columns -> mu 0, sd 1
        L = self._raw(rows)
        self.mu = np.nan_to_num(np.nanmean(L, 0)).tolist()
        self.sd = np.nan_to_num(np.nanstd(L, 0), nan=1.0).tolist()
        self.sd = [s if s > 1e-6 else 1.0 for s in self.sd]
        return self

    def transform(self, rows) -> np.ndarray:
        L = self._raw(rows)
        miss = np.isnan(L)
        Z = np.where(miss, 0.0, (L - np.array(self.mu)) / np.array(self.sd))
        return np.hstack([Z, miss.astype(float)]).astype(np.float32)

    def to_json(self):
        return {"cols": self.cols, "mu": self.mu, "sd": self.sd}

    @classmethod
    def from_json(cls, d):
        s = cls(d["cols"])
        s.mu, s.sd = d["mu"], d["sd"]
        return s


class Router(nn.Module):
    def __init__(self, n_feat: int, n_cat: int, use_feats: bool = True, base: str = BASE):
        super().__init__()
        from transformers import AutoModel
        self.static = base.startswith("static:")
        self.enc = StaticEncoder(base) if self.static else AutoModel.from_pretrained(base)
        h = self.enc.config.hidden_size
        self.use_feats = use_feats
        self.feat = nn.Sequential(nn.Linear(n_feat, 64), nn.GELU(), nn.Linear(64, 64), nn.GELU())
        self.mix = nn.Sequential(nn.Dropout(0.1), nn.Linear(h + (64 if use_feats else 0), 256), nn.GELU(), nn.Dropout(0.1))
        self.route = nn.Linear(256, 1)
        self.cat, self.op, self.scope = nn.Linear(256, n_cat), nn.Linear(256, len(OPS)), nn.Linear(256, len(SCOPES))

    def forward(self, ids, mask, feats):
        cls = self.enc(ids, mask) if self.static else self.enc(input_ids=ids, attention_mask=mask).last_hidden_state[:, 0]
        z = torch.cat([cls, self.feat(feats)], -1) if self.use_feats else cls
        z = self.mix(z)
        return self.route(z).squeeze(-1), self.cat(z), self.op(z), self.scope(z)


# ---------------------------------------------------------------- routing
class FusedRouter:
    def __init__(self, path, device: str = "cpu"):
        from transformers import AutoTokenizer
        path = Path(path)
        self.cfg = json.loads((path / "router.json").read_text(encoding="utf-8"))
        self.scaler = Scaler.from_json(self.cfg["scaler"])
        self.tok = AutoTokenizer.from_pretrained(str(path / "encoder"))
        self.net = Router(2 * len(self.scaler.cols), len(self.cfg["categories"]), self.cfg["use_feats"], base=str(path / "encoder"))
        self.net.load_state_dict(torch.load(path / "heads.pt", map_location="cpu"), strict=False)
        self.net.to(device).eval()
        self.device, self.threshold = device, float(self.cfg["threshold"])

    def text(self, question: str, files: list) -> str:
        """The exact text the encoder reads."""
        row = {f"f_{k}": v for k, v in feature_row(files, level=2).items()}
        t0 = text_input(question, files)
        if self.cfg.get("variant") == "text_feats":   # design C: file statistics as words in front of the question
            t0 = prefix(t0) + "(" + feat_text(row) + ") " + t0[len(prefix(t0)):]
        return self.cfg.get("text_prefix", "") + t0

    @torch.no_grad()
    def p_sandbox(self, question: str, files: list) -> float:
        row = {f"f_{k}": v for k, v in feature_row(files, level=2).items()}
        t = self.tok([self.text(question, files)], truncation=True, max_length=self.cfg["max_len"], return_tensors="pt")
        x = torch.from_numpy(self.scaler.transform([row])).to(self.device)
        logit = self.net(t["input_ids"].to(self.device), t["attention_mask"].to(self.device), x)[0]
        return float(torch.sigmoid(logit)[0])

    def route(self, question: str, paths: list) -> dict:
        if any(Path(str(x)).suffix.lower() in SPREADSHEET for x in paths):
            return {"route": "sandbox", "p_sandbox": None, "rule": "spreadsheet"}
        p = self.p_sandbox(question, [features_from_path(str(x)) for x in paths])
        return {"route": "sandbox" if p > self.threshold else "direct", "p_sandbox": round(p, 4), "threshold": round(self.threshold, 4)}


def load_router(path=None, device: str = "cpu") -> FusedRouter:
    here = Path(__file__).resolve().parent
    for p in ([Path(path)] if path else [here / "models/combined_v7_C/router", here.parent / "models/router", here / "router"]):
        if (p / "router.json").exists():
            return FusedRouter(p, device)
    raise SystemExit("model folder not found: pass --model path/to/router (the folder with router.json)")


def main() -> None:
    ap = argparse.ArgumentParser(description="Route one doc-QnA turn: direct or sandbox")
    ap.add_argument("--model", default=None, help="model folder (router.json, heads.pt, encoder/)")
    ap.add_argument("--question", required=True)
    ap.add_argument("--files", nargs="*", default=[])
    ap.add_argument("--show-text", action="store_true", help="also print the text the encoder reads")
    a = ap.parse_args()
    r = load_router(a.model)
    out = r.route(a.question, a.files)
    if a.show_text and out.get("rule") != "spreadsheet":
        out["text"] = r.text(a.question, [features_from_path(str(x)) for x in a.files])
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()