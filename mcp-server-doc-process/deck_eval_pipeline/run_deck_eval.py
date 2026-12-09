#!/usr/bin/env python3
"""One command -> every deck metric for a .pptx, merged into a single JSON.

    python run_deck_eval.py --pptx deck.pptx -o metrics.json
    python run_deck_eval.py --pptx deck.pptx --source-pdf report.pdf -o metrics.json   # + content fidelity
    python run_deck_eval.py --pptx decks/ --out-dir results/                            # batch

Metric branches (see docs/PIPELINE.md):
  structural       layout defects per slide (overflow/overlap/margin/contrast/density/alignment,
                   chart+table integrity) -- python-pptx only, no LLM
  gate             ACCEPT/REJECT verdict + per-slide reasons, from the structural numbers
  editability_pei  PEI level 1-5 (text editable -> native charts -> animation)
  aesthetics       harmony / engagement / usability / visual_rhythm / whitespace (needs LibreOffice)
  coherence        LLM judge: logical flow + cognitive rhythm (0-10)
  content_fidelity quiz built from the SOURCE pdf, answered from the slides only (needs --source-pdf)

LLM provider is chosen once with --provider (openai | gemini_flash | claude); see
deck_eval/core/llm_switch.py. Always report which judge produced a score -- judges differ
by ~0.2 on the same deck, so never mix them in a comparison.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import deck_eval.core.llm_switch as llm_switch
from deck_eval.core.background import detect_background_rgb
from deck_eval.core.llm_client import LLMClient
from deck_eval.core.render import render_pptx_to_images
from deck_eval.gate.slide_gate import gate_from_details
from deck_eval.metrics.aesthetics import evaluate_aesthetics, ALL_AESTHETICS_METRICS
from deck_eval.metrics.chart_table_metrics import evaluate_chart_table
from deck_eval.metrics.coherence import evaluate_coherence, evaluate_coherence_vlm
from deck_eval.metrics.pei import evaluate_pei
from deck_eval.metrics.scoring import ve_matrix_quadrant
from deck_eval.metrics.structural import evaluate_structural


def _log(msg: str) -> None:
    print(f"[run_deck_eval] {msg}", file=sys.stderr, flush=True)


def source_package_from_pdf(pdf_path: str, out_json: str) -> str:
    """Minimal source package for content fidelity: one entry per PDF page, text only.

    The full pipeline (deck_eval/extraction, not copied here) also sends each page to a VLM to
    describe charts/tables, which gives chart/table-modality quiz questions. This text-only
    version scores TEXT facts only -- chart/table fidelity is NOT measured.
    """
    import pymupdf

    doc = pymupdf.open(pdf_path)
    pages = {}
    for i, page in enumerate(doc, 1):
        text = page.get_text().strip()
        pages[str(i)] = {"page_text": text, "raw_text": text, "visuals": []}
    with open(out_json, "w") as fh:
        json.dump(pages, fh, ensure_ascii=False)
    _log(f"source package: {len(pages)} pages -> {out_json}")
    return out_json


BRANCHES = ("structural", "gate", "pei", "aesthetics", "coherence", "content")


def evaluate_deck(pptx_path: str, provider: str, source_pdf: str | None = None,
                  skip_aesthetics: bool = False, use_paddleocr: bool = False,
                  coherence_vlm: bool = False, work_dir: str | None = None,
                  only: set | None = None) -> dict:
    want = set(only) if only else set(BRANCHES)
    if "gate" in want:
        want.add("structural")          # the gate reads the structural numbers
    if skip_aesthetics:
        want.discard("aesthetics")
    if not source_pdf:
        want.discard("content")

    llm_switch.use(provider)
    report: dict = {"deck": os.path.basename(pptx_path), "judge_model": provider,
                    "branches_run": sorted(want)}

    # --- render once; aesthetics, background detection and VLM coherence all reuse it ---
    images: list[str] = []
    tmp = None
    if ("aesthetics" in want) or coherence_vlm:
        tmp = tempfile.TemporaryDirectory()
        _log("rendering slides (LibreOffice)...")
        images = render_pptx_to_images(pptx_path, work_dir or tmp.name, dpi=150)
        _log(f"rendered {len(images)} slides")

    # --- structural + chart/table (no LLM, no render needed) ---
    structural = None
    if "structural" in want:
        _log("structural...")
        bg = [detect_background_rgb(p) for p in images] if images else None
        structural = evaluate_structural(pptx_path, background_rgb_per_slide=bg).to_dict()
        ct = evaluate_chart_table(pptx_path).to_dict()
        structural.update({k: v for k, v in ct.items() if k != "details"})
        structural.setdefault("details", {})["chart_table"] = ct.get("details", {})
        report["structural"] = structural

    # --- gate verdict from those numbers (pure rules, no model) ---
    if "gate" in want and structural is not None:
        gate = gate_from_details(structural["details"])
        gate["verdict"] = gate["verdict"].upper()      # ACCEPT / REJECT
        gate["_rule_based"] = True
        report["gate"] = gate
        report["verdict"] = gate["verdict"]            # top-level, so it is never missed
        _log(f"gate: {gate['verdict']} ({gate['n_bad_slides']}/{gate['n_slides']} slide(s) with hard "
             f"defects, {len(gate['warnings'])} warning(s))")

    # --- PEI ---
    if "pei" in want:
        _log("editability (PEI)...")
        report["editability_pei"] = evaluate_pei(pptx_path).to_dict()

    # --- aesthetics ---
    if images and "aesthetics" in want:
        _log("aesthetics...")
        boxes = None
        if use_paddleocr:
            from deck_eval.metrics.layout_detection import detect_layout_boxes
            boxes = [detect_layout_boxes(p) for p in images]
        report["aesthetics"] = evaluate_aesthetics(images, boxes, compute=ALL_AESTHETICS_METRICS).to_dict()
        report["aesthetics"]["_paddleocr_used"] = bool(use_paddleocr)
        if "editability_pei" in report:
            report["ve_matrix_quadrant"] = ve_matrix_quadrant(
                report["aesthetics"].get("total_score"), report["editability_pei"].get("level", 0))

    # --- coherence (LLM) ---
    llm = LLMClient()
    if "coherence" in want:
        _log(f"coherence via {provider}...")
        report["coherence"] = (evaluate_coherence_vlm(pptx_path, llm) if coherence_vlm
                               else evaluate_coherence(pptx_path, llm)).to_dict()

    # --- content fidelity (LLM + source pdf) ---
    if "content" in want:
        from deck_eval.content_eval.extract_slide_text import extract_slide_text
        from deck_eval.content_eval.run_content_eval import run_content_eval

        work = work_dir or (tmp.name if tmp else tempfile.mkdtemp())
        cdir = os.path.join(work, "content_eval")
        os.makedirs(cdir, exist_ok=True)
        src_json = source_package_from_pdf(source_pdf, os.path.join(cdir, "source_package.json"))
        slide_text = os.path.join(cdir, "slide_text.json")
        if not os.path.exists(slide_text):
            _log("extracting slide text (VLM)...")
            with open(slide_text, "w") as fh:
                json.dump(extract_slide_text(pptx_path, llm, dpi=150), fh, ensure_ascii=False)
        _log("content fidelity (quiz build + answer; this is the slow stage)...")
        report["content_fidelity"] = run_content_eval(src_json, cdir, slide_text)
        report["content_fidelity"]["_modalities_measured"] = ["text"]

    if tmp:
        tmp.cleanup()
    return report


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pptx", required=True, help=".pptx file, or a directory of them")
    ap.add_argument("--provider", default=os.environ.get("LLM_PROVIDER", "claude"),
                    choices=sorted(llm_switch.PROVIDERS), help="LLM judge (default: claude)")
    ap.add_argument("--source-pdf", help="source document the deck was generated from; enables content fidelity")
    ap.add_argument("--skip-aesthetics", action="store_true", help="skip LibreOffice rendering + aesthetics")
    ap.add_argument("--paddleocr", action="store_true", help="use PP-DocLayout for usability (needs paddleocr, ~1GB)")
    ap.add_argument("--coherence-vlm", action="store_true", help="score coherence from slide images, not text")
    ap.add_argument("--only", help="run ONLY these branches (comma-separated): "
                                   "structural,gate,pei,aesthetics,coherence,content. "
                                   "Overrides --skip-aesthetics. 'gate' implies 'structural'.")
    ap.add_argument("--work-dir", help="keep rendered slides / intermediates here instead of a temp dir")
    ap.add_argument("-o", "--output", help="write JSON here (single deck; default stdout)")
    ap.add_argument("--out-dir", help="write one <deck>.json per deck here (batch)")
    a = ap.parse_args()

    only = None
    if a.only:
        only = {b.strip().lower() for b in a.only.split(",") if b.strip()}
        unknown = only - set(BRANCHES)
        if unknown:
            sys.exit(f"--only: unknown branch(es) {sorted(unknown)}; choose from {list(BRANCHES)}")
        if "content" in only and not a.source_pdf:
            sys.exit("--only content requires --source-pdf (the document the deck was generated from)")

    decks = ([os.path.join(a.pptx, f) for f in sorted(os.listdir(a.pptx)) if f.endswith(".pptx")]
             if os.path.isdir(a.pptx) else [a.pptx])
    if not decks:
        sys.exit(f"no .pptx found in {a.pptx}")
    if a.out_dir:
        os.makedirs(a.out_dir, exist_ok=True)

    for i, deck in enumerate(decks, 1):
        _log(f"===== {i}/{len(decks)}: {os.path.basename(deck)} =====")
        report = evaluate_deck(deck, a.provider, a.source_pdf, a.skip_aesthetics,
                               a.paddleocr, a.coherence_vlm, a.work_dir, only)
        text = json.dumps(report, indent=2, ensure_ascii=False)
        if a.out_dir:
            path = os.path.join(a.out_dir, os.path.splitext(os.path.basename(deck))[0] + ".json")
            with open(path, "w") as fh:
                fh.write(text)
            _log(f"saved {path}")
        elif a.output:
            with open(a.output, "w") as fh:
                fh.write(text)
            _log(f"saved {a.output}")
        else:
            print(text)


if __name__ == "__main__":
    main()
