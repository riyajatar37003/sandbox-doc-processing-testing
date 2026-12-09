#!/usr/bin/env python3
"""Batch-run PDF content extraction over every source PDF in a directory.
Resumable: a PDF whose output .md already exists is skipped, so killing/
re-running this picks up where it left off rather than re-paying for pages
already done.

Two extraction backends, selected with --extract-backend:

  gaic (default) -- build_source_package() (see generate_from_pdf.py), a
  vision-LLM pipeline. Only runs on PDFs with at least one embedded image
  (chart/figure/plot -- a pure-text PDF has nothing for this pipeline to
  extract); PDFs with no embedded images are skipped.

      PPTX_EVAL_BACKEND=gaic \\
      PPTX_EVAL_GAIC_VISION_URL="https://llmproxy-qe-gateway-carthagelab009.dva402.service-now.com/azure/openai/deployments/gpt-5.4/chat/completions?api-version=2023-05-15" \\
      PPTX_EVAL_GAIC_VISION_CACERT="<path-to>/mosaic_certs_lab/server-trusted.pem" \\
      python batch_extract.py --source-dir /path/to/pdfs --out-dir extracted_sources

  mms -- POST each PDF to the MMS /process endpoint and write back its
  parsed_text as-is. Runs on every PDF regardless of embedded images (MMS
  handles pure-text PDFs fine). Needs the repo's python3.10 (not the system
  python3 -- see llm_client.py's dataclass import failing under 3.13).

      /usr/local/bin/python3.10 batch_extract.py \\
          --source-dir datasets/sources/pdfs \\
          --out-dir extracted_sources \\
          --extract-backend mms

Requires VPN/internal network for either backend. One PDF failing outright
(VPN drop, repeated 500s) is logged and skipped -- it does not abort the
rest of the batch.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
import time

import requests


import fitz  # PyMuPDF

from deck_eval.extraction.generate_from_pdf import build_source_package
from deck_eval.extraction.extract_layout import build_source_package_layout
from deck_eval.core.llm_client import LLMClient

MMS_PROCESS_URL = "https://mms-test-sync-carthagelab007.dvb402.service-now.com/process"
MMS_TEMPERATURE = "0.1"
MMS_CAPTIONING_TIMEOUT = "6000.0"
MMS_MAX_TOKENS = "65536"
MMS_MIN_IMAGE_AREA_RATIO = "0.01"


def extract_via_mms(pdf_path: str) -> str:
    """POST pdf_path to the MMS /process endpoint and return its parsed_text
    (all pages already concatenated by MMS, each preceded by a `page: N`
    frontmatter block). Raises RuntimeError on a non-200 response, a
    status != "success" body, or a response with no parsed_text."""
    with open(pdf_path, "rb") as f:
        resp = requests.post(
            MMS_PROCESS_URL,
            files={"document": (os.path.basename(pdf_path), f, "application/pdf")},
            data={
                "temperature": MMS_TEMPERATURE,
                "captioning_timeout": MMS_CAPTIONING_TIMEOUT,
                "max_tokens": MMS_MAX_TOKENS,
                "min_image_area_ratio": MMS_MIN_IMAGE_AREA_RATIO,
            },
            verify=False,
            timeout=(10, 600),
        )
    if resp.status_code != 200:
        raise RuntimeError(f"MMS /process HTTP {resp.status_code}: {resp.text[:300]}")

    body = resp.json()
    if body.get("status") != "success":
        raise RuntimeError(f"MMS /process returned status={body.get('status')!r} error={body.get('error')!r}")

    docs = body.get("response") or {}
    if not docs:
        raise RuntimeError("MMS /process returned no documents in 'response'")
    # One PDF upload -> exactly one doc_id entry.
    doc = next(iter(docs.values()))
    parsed_text = doc.get("parsed_text")
    if not parsed_text:
        raise RuntimeError("MMS /process response missing 'parsed_text'")
    return parsed_text


def has_embedded_images(pdf_path: str) -> bool:
    doc = fitz.open(pdf_path)
    result = any(page.get_images() for page in doc)
    doc.close()
    return result


def slugify(name: str) -> str:
    name = os.path.splitext(name)[0]
    return re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_")[:120]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source-dir", required=True, help="Directory of source PDFs")
    parser.add_argument("--out-dir", required=True, help="Directory to write <slug>_source_package.md files into")
    parser.add_argument("--limit", type=int, default=None, help="Stop after this many PDFs (for a test run)")
    parser.add_argument("--skip-image-check", action="store_true",
                         help="Process every PDF regardless of embedded-image count "
                              "(use if you suspect vector-only charts/tables with no raster images). "
                              "Ignored (always on) for --extract-backend mms.")
    parser.add_argument("--extract-backend", choices=["gaic", "mms", "layout"], default="gaic",
                         help="gaic: vision-LLM pipeline (build_source_package), skips PDFs with no "
                              "embedded images. mms: MMS /process endpoint, runs on every PDF. "
                              "layout: PP-DocLayout_plus-L detection + selective VLM on visual regions, "
                              "PyMuPDF for text regions. Default: gaic")
    args = parser.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)
    llm = LLMClient() if args.extract_backend in ("gaic", "layout") else None

    pdfs = sorted(glob.glob(os.path.join(args.source_dir, "*.pdf")))
    print(f"[batch] {len(pdfs)} PDF(s) in {args.source_dir}, backend={args.extract_backend}", file=sys.stderr)

    processed = skipped_no_images = skipped_done = failed = 0
    for pdf_path in pdfs:
        if args.limit and processed >= args.limit:
            print(f"[batch] --limit {args.limit} reached, stopping", file=sys.stderr)
            break

        slug = slugify(os.path.basename(pdf_path))
        out_path = os.path.join(args.out_dir, f"{slug}_source_package.md")
        json_path = os.path.join(args.out_dir, f"{slug}_source_package.json")

        # layout backend also needs the structured .json (content_eval reads it
        # directly) -- an .md from before that file existed must be redone once to
        # backfill it, not skipped forever just because the .md is already there.
        already_done = os.path.exists(out_path) and (
            args.extract_backend != "layout" or os.path.exists(json_path))
        if already_done:
            skipped_done += 1
            continue

        if args.extract_backend == "gaic" and not args.skip_image_check and not has_embedded_images(pdf_path):
            skipped_no_images += 1
            continue
        # layout backend runs on every PDF (text-only pages handled by PyMuPDF fallback)

        print(f"[batch] === {os.path.basename(pdf_path)} ===", file=sys.stderr)
        t0 = time.time()
        pages = None
        try:
            if args.extract_backend == "mms":
                package = extract_via_mms(pdf_path)
            elif args.extract_backend == "layout":
                package, pages = build_source_package_layout(pdf_path, llm)
            else:
                package = build_source_package(pdf_path, llm)
        except Exception as exc:
            print(f"[batch] FAILED on {os.path.basename(pdf_path)}: {exc} -- skipping, continuing batch",
                  file=sys.stderr)
            failed += 1
            continue

        with open(out_path, "w") as f:
            f.write(package)
        if pages is not None:
            # Structured per-page dict (page_text/raw_text/visuals, each visual's
            # modality already tagged) -- content_eval reads this directly instead
            # of re-parsing the rendered .md.
            with open(json_path, "w") as f:
                json.dump(pages, f, ensure_ascii=False, indent=2)
        processed += 1
        print(f"[batch] saved {out_path} ({len(package)} chars, {time.time() - t0:.1f}s)", file=sys.stderr)

    print(f"[batch] done. processed={processed} skipped_no_images={skipped_no_images} "
          f"skipped_already_done={skipped_done} failed={failed}", file=sys.stderr)


if __name__ == "__main__":
    main()
