"""Render a PPTX (or a source PDF) to per-slide/per-page images.

Adapted from SlidesGen-Bench's `eval/pre_process.py` `PPTXProcessor` /
`PDFProcessor` -- kept only the generic LibreOffice + PDF->image conversion,
dropped everything product-directory-specific (PRODUCT_PATHS, ProductPreprocessor,
process_all/process_product, URLProcessor/process_zhipu).
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import List


def _find_soffice() -> str:
    for candidate in ("soffice", "libreoffice"):
        path = shutil.which(candidate)
        if path:
            return path
    raise RuntimeError(
        "LibreOffice ('soffice'/'libreoffice') not found on PATH. "
        "Install it (e.g. `brew install --cask libreoffice`) or pass --skip-aesthetics."
    )


def render_pptx_to_images(pptx_path: str, out_dir: str, dpi: int = 150) -> List[str]:
    """soffice --headless pptx -> pdf -> per-page PNGs (pdftoppm/poppler if available,
    else PyMuPDF as fallback), matching the paper's LibreOffice-based rendering path."""

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    soffice = _find_soffice()

    with tempfile.TemporaryDirectory() as tmp:
        profile_dir = Path(tmp) / "lo_profile"
        subprocess.run(
            [soffice, f"-env:UserInstallation=file://{profile_dir}",
             "--headless", "--norestore", "--convert-to", "pdf", "--outdir", tmp, pptx_path],
            check=True, capture_output=True, timeout=300,
        )
        pdf_candidates = list(Path(tmp).glob("*.pdf"))
        if not pdf_candidates:
            raise RuntimeError("LibreOffice did not produce a PDF from the pptx")
        return render_pdf_to_images(str(pdf_candidates[0]), out_dir, dpi=dpi)


def render_pdf_to_images(pdf_path: str, out_dir: str, dpi: int = 150) -> List[str]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    prefix = out / "slide"

    pdftoppm = shutil.which("pdftoppm")
    if pdftoppm:
        subprocess.run(
            [pdftoppm, "-png", "-r", str(dpi), pdf_path, str(prefix)],
            check=True, capture_output=True, timeout=300,
        )
        images = sorted(out.glob("slide-*.png"))
        if images:
            return [str(p) for p in images]

    try:
        import fitz  # PyMuPDF
    except ImportError as exc:
        raise RuntimeError(
            "Neither `pdftoppm` (poppler-utils) nor PyMuPDF (`pip install pymupdf`) is available for PDF->image rendering."
        ) from exc

    doc = fitz.open(pdf_path)
    zoom = dpi / 72.0
    matrix = fitz.Matrix(zoom, zoom)
    images = []
    for i, page in enumerate(doc, start=1):
        pix = page.get_pixmap(matrix=matrix)
        img_path = out / f"slide-{i:03d}.png"
        pix.save(str(img_path))
        images.append(str(img_path))
    doc.close()
    return images
