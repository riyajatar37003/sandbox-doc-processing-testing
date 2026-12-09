#!/usr/bin/env python3
"""CLI: evaluate a single agent-generated PPTX against every SlidesGen-Bench
metric (arXiv:2601.09487v2) plus the zero-dep structural checks from
pptx_eval_metrics_reference1.md.

Examples:
    # Structural + PEI only (no deps beyond python-pptx, instant)
    python eval_ppt.py --pptx deck.pptx --skip-aesthetics --skip-content

    # + Aesthetics (needs LibreOffice; PaddleOCR optional, falls back to grid contrast)
    python eval_ppt.py --pptx deck.pptx --skip-content

    # Full pipeline including QuizBank content fidelity against a source PDF
    python eval_ppt.py --pptx deck.pptx --source report.pdf --topic "Q3 Business Review"

    # Run ONLY specific metrics (any name from --metrics-list), ignoring --skip-*.
    # Only renders/runs whatever those metrics actually need.
    python eval_ppt.py --pptx deck.pptx --metrics text_density,alignment,pei
    python eval_ppt.py --pptx deck.pptx --metrics harmony,visual_rhythm   # aesthetics only, skips PaddleOCR
    python eval_ppt.py --metrics-list   # print every valid --metrics name and exit
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional


import deck_eval.metrics.pei as pei_module
import deck_eval.metrics.structural as structural_module
from deck_eval.metrics.chart_table_metrics import evaluate_chart_table
from deck_eval.metrics.aesthetics import evaluate_aesthetics
from deck_eval.core.llm_client import LLMClient
from deck_eval.core.render import render_pptx_to_images
from deck_eval.metrics.scoring import assemble_report

# Every individually-selectable metric, grouped by which branch computes it.
# --metrics <comma-list> picks exactly these, regardless of --skip-* flags, and
# only does the work each one actually needs (e.g. --metrics text_density never
# touches LibreOffice; --metrics harmony never calls PaddleOCR).
METRIC_GROUPS: Dict[str, set] = {
    "structural": {
        "success", "element_overflow", "text_overflow", "overlap", "margin", "word_count",
        "font_consistency", "color_contrast", "editability",
        "text_density", "alignment", "empty_placeholder",
        # chart & table integrity checks (chart_table_metrics.py) -- folded into
        # the structural group so they share the same zero-render, XML-only path,
        # the --skip-structural flag, and --metrics selection. Each is a raw
        # defect rate in [0,1], None when the deck has no applicable element.
        "chart_series_undistinguished", "chart_missing_legend",
        "chart_single_datapoint", "table_cell_overflow", "table_row_height_imbalance",
    },
    "pei": {"pei"},
    "aesthetics": {"harmony", "engagement", "usability", "visual_rhythm", "whitespace"},
    "content": {"content"},
    "coherence": {"coherence"},
}
ALL_METRICS = sorted(m for group in METRIC_GROUPS.values() for m in group)


def _log(msg: str) -> None:
    """Timestamped, immediately-flushed stderr line -- so a long batch run
    (piped to a file, or watched live) always shows real-time progress rather
    than buffering silently until the process exits."""
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


class _Stopwatch:
    """`with _Stopwatch("structural") as sw: ...` -- logs a start line, then an
    elapsed-time line on exit, success or failure, so you always know how long
    each stage actually took (LLM/rendering stages especially)."""

    def __init__(self, label: str):
        self.label = label

    def __enter__(self):
        _log(f"[{self.label}] starting...")
        self._t0 = time.perf_counter()
        return self

    def __exit__(self, exc_type, exc, tb):
        elapsed = time.perf_counter() - self._t0
        status = "failed" if exc_type else "done"
        _log(f"[{self.label}] {status} ({elapsed:.1f}s)")
        return False


def _run_structural(pptx_path: str, background_rgb_per_slide=None) -> Dict[str, Any]:
    with _Stopwatch("structural"):
        result = structural_module.evaluate_structural(
            pptx_path, background_rgb_per_slide=background_rgb_per_slide
        ).to_dict()
        _log(f"[structural] success={result['success']} element_overflow={result['element_overflow']} "
             f"text_overflow={result['text_overflow']} "
             f"overlap={result['overlap']} color_contrast={result['color_contrast']} "
             f"editability={result['editability']} margin={result['margin']} "
             f"word_count={result['word_count']} font_consistency={result['font_consistency']} "
             f"text_density={result['text_density']} alignment={result['alignment']}")

        # Chart & table integrity checks: same XML-only, zero-render path, so
        # they run in the structural stage. Their top-level rates sit alongside
        # the other structural fields; their per-chart/table evidence is nested
        # under details["chart_table"] so it can't collide with structural's
        # own details keys.
        ct = evaluate_chart_table(pptx_path).to_dict()
        ct_details = ct.pop("details", {})
        result.update(ct)
        result.setdefault("details", {})["chart_table"] = ct_details
        _log(f"[structural] chart_series_undistinguished={result['chart_series_undistinguished']} "
             f"chart_missing_legend={result['chart_missing_legend']} "
             f"chart_single_datapoint={result['chart_single_datapoint']} "
             f"table_cell_overflow={result['table_cell_overflow']} "
             f"table_row_height_imbalance={result['table_row_height_imbalance']}")
    return result


def _run_pei(pptx_path: str) -> Dict[str, Any]:
    with _Stopwatch("pei"):
        result = pei_module.evaluate_pei(pptx_path).to_dict()
        _log(f"[pei] level={result['level']} ({result['level_name']}) stop_reason={result['stop_reason']}")
    return result


def _run_aesthetics(image_paths: List[str], use_paddleocr: bool, compute: frozenset) -> Dict[str, Any]:
    layout_boxes: Optional[List[Optional[List[Dict]]]] = None
    with _Stopwatch("aesthetics"):
        if use_paddleocr and "usability" in compute:
            from deck_eval.metrics.layout_detection import detect_layout_boxes
            _log("[aesthetics] running PP-DocLayout text detection (Usability metric)...")
            layout_boxes = [detect_layout_boxes(p) for p in image_paths]
            if all(b is None for b in layout_boxes):
                _log("[aesthetics] PaddleOCR unavailable/failed on every slide -- "
                     "falling back to grid-based contrast estimate")

        result = evaluate_aesthetics(image_paths, layout_boxes, compute=compute).to_dict()
        _log(f"[aesthetics] computed={sorted(compute)} total_score={result['total_score']}")
    return result


def _run_coherence(pptx_path: str) -> Dict[str, Any]:
    from deck_eval.metrics.coherence import evaluate_coherence

    with _Stopwatch("coherence"):
        _log("[coherence] rating deck narrative flow via LLM (first call may be slow -- cold model load)...")
        result = evaluate_coherence(pptx_path, LLMClient()).to_dict()
        _log(f"[coherence] logical_flow={result['logical_flow']}/10 "
             f"cognitive_rhythm={result['cognitive_rhythm']}/10 score={result['score']}")
    return result



# Content evaluation has moved to content_eval/ (QuizBank pipeline with modality
# breakdown). Use: python -m content_eval.run_content_eval --help


def evaluate_one(pptx_path: str, args: argparse.Namespace, wanted: set) -> Dict[str, Any]:
    file_t0 = time.perf_counter()
    _log(f"=== {os.path.basename(pptx_path)} -- metrics: {sorted(wanted) or '(none)'} ===")

    work_dir = args.work_dir or tempfile.mkdtemp(prefix="pptx_eval_")
    os.makedirs(work_dir, exist_ok=True)

    want_structural = bool(wanted & METRIC_GROUPS["structural"])
    want_pei = "pei" in wanted
    want_aesthetics = frozenset(wanted & METRIC_GROUPS["aesthetics"])
    # content eval removed — use content_eval/ pipeline instead
    want_coherence = "coherence" in wanted

    # Render up front if aesthetics is wanted, OR if structural color_contrast is
    # wanted (contrast needs the real background, which only the rendered image has
    # for gradient/picture/theme backgrounds). Detect per-slide background colors
    # and feed them to structural so contrast isn't computed against a wrongly-
    # assumed white canvas.
    image_paths: Optional[List[str]] = None
    background_rgb_per_slide = None
    want_contrast = "color_contrast" in (wanted & METRIC_GROUPS["structural"])
    need_render = bool(want_aesthetics) or (want_structural and want_contrast and not args.no_bg_detect)

    if need_render:
        with _Stopwatch("render"):
            images_dir = os.path.join(work_dir, "slide_images")
            image_paths = render_pptx_to_images(pptx_path, images_dir, dpi=args.render_dpi)
            _log(f"[render] {len(image_paths)} slide image(s) at {args.render_dpi} DPI -> {images_dir}")
        if want_structural and want_contrast and not args.no_bg_detect:
            from deck_eval.core.background import detect_background_rgb
            background_rgb_per_slide = [detect_background_rgb(p) for p in image_paths]

    structural = _run_structural(pptx_path, background_rgb_per_slide) if want_structural else None
    if structural is not None and wanted != set(ALL_METRICS):
        # --metrics restricted the request -- report only what was asked for
        # (always keep "success" as the gate metric, and "details" for context).
        keep = {"success", "details"} | (wanted & METRIC_GROUPS["structural"])
        structural = {k: v for k, v in structural.items() if k in keep}

    pei = _run_pei(pptx_path) if want_pei else None

    aesthetics = None
    if want_aesthetics:
        aesthetics = _run_aesthetics(image_paths, use_paddleocr=not args.no_paddleocr, compute=want_aesthetics)
        # whitespace stays reported in the aesthetics block, but is NOT merged into
        # the structural dict -- it's excluded from the DQS composite for now.

    content = None

    coherence = _run_coherence(pptx_path) if want_coherence else None

    report = assemble_report(pptx_path, structural=structural, pei=pei, aesthetics=aesthetics, content=content)
    if coherence is not None:
        report["coherence"] = coherence

    elapsed = time.perf_counter() - file_t0
    pei_bit = f" pei=L{pei['level']}" if pei else ""
    _log(f"=== {os.path.basename(pptx_path)} finished in {elapsed:.1f}s{pei_bit} ===")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pptx", help="Path to a .pptx file, or a directory to score every .pptx in it")
    parser.add_argument("--metrics", help=f"Comma-separated list of metrics to run, ignoring --skip-*. "
                                           f"Only does the work those specific metrics need. Choices: {', '.join(ALL_METRICS)}")
    parser.add_argument("--metrics-list", action="store_true", help="Print every valid --metrics name, grouped by branch, and exit")
    parser.add_argument("--skip-structural", action="store_true")
    parser.add_argument("--skip-pei", action="store_true")
    parser.add_argument("--skip-aesthetics", action="store_true")
    parser.add_argument("--coherence", action="store_true", help="Also run the 'coherence' metric (LLM call, off by default)")
    parser.add_argument("--no-paddleocr", action="store_true", help="Use grid-based contrast instead of PP-DocLayout")
    parser.add_argument("--no-bg-detect", action="store_true", help="Skip rendering-based background detection for "
                                                                     "color_contrast (use XML/white assumption -- faster "
                                                                     "but wrong on gradient/image backgrounds)")
    parser.add_argument("--render-dpi", type=int, default=150)
    parser.add_argument("--work-dir", help="Directory for rendered slide images (default: temp dir per file)")
    parser.add_argument("--workers", "-w", type=int, default=1, help="Number of parallel workers for batch eval (default: 1)")
    parser.add_argument("--output", "-o", help="Write the full JSON report here (default: stdout). "
                                                "For a --pptx directory, this is the combined "
                                                "summary+per_file report -- use --output-dir for one "
                                                "JSON per deck instead/as well.")
    parser.add_argument("--output-dir", help="Save one JSON file per .pptx (named <deck-stem>.json) into "
                                              "this directory, written as each file finishes rather than "
                                              "only at the end -- so a long batch's completed results are "
                                              "on disk even if a later file fails or the run is interrupted.")
    parser.add_argument("--csv-out", help="Also write a per-slide CSV here: one row per slide, one column per "
                                           "metric (deck-level metrics repeated on every row for that file)")
    parser.add_argument("--limit", type=int, help="For a --pptx directory, process at most N files (smoke test) -- ignored for a single file")
    args = parser.parse_args()

    if args.metrics_list:
        for group, names in METRIC_GROUPS.items():
            print(f"{group}: {', '.join(sorted(names))}")
        return

    if not args.pptx:
        parser.error("--pptx is required (unless --metrics-list)")
    # expanduser: `~` only auto-expands in bash when UNQUOTED -- a quoted path
    # like --pptx "~/Desktop/My Deck.pptx" (common when the filename has spaces)
    # arrives here as a literal "~" character, not the home directory.
    args.pptx = os.path.expanduser(args.pptx)
    for attr in ("output", "csv_out", "work_dir"):
        val = getattr(args, attr)
        if val:
            setattr(args, attr, os.path.expanduser(val))
    if not os.path.exists(args.pptx):
        parser.error(f"--pptx not found: {args.pptx}")

    if args.metrics:
        requested = {m.strip() for m in args.metrics.split(",") if m.strip()}
        unknown = requested - set(ALL_METRICS)
        if unknown:
            parser.error(f"unknown --metrics: {', '.join(sorted(unknown))}. Run --metrics-list to see valid names.")
        wanted = requested
    else:
        wanted = set()
        if not args.skip_structural:
            wanted |= METRIC_GROUPS["structural"]
        if not args.skip_pei:
            wanted |= METRIC_GROUPS["pei"]
        if not args.skip_aesthetics:
            wanted |= METRIC_GROUPS["aesthetics"]
        if args.coherence:
            wanted |= METRIC_GROUPS["coherence"]

    # Content eval removed from eval_ppt.py — use content_eval/ pipeline instead.
    wanted.discard("content")

    if os.path.isdir(args.pptx) and not args.output_dir:
        run_stamp = time.strftime("%Y%m%d_%H%M%S")
        args.output_dir = os.path.join(
            os.getcwd(), "eval_out", run_stamp,
        )
    if args.output_dir:
        os.makedirs(args.output_dir, exist_ok=True)

    def _save_per_file(pptx_path: str, one_report: Dict[str, Any]) -> None:
        if not args.output_dir:
            return
        out_path = os.path.join(args.output_dir, f"{Path(pptx_path).stem}.json")
        with open(out_path, "w") as f:
            json.dump(one_report, f, indent=2, default=str)
        _log(f"  saved {out_path}")

    if os.path.isdir(args.pptx):
        pptx_files = sorted(str(p) for p in Path(args.pptx).rglob("*.pptx"))
        if not pptx_files:
            parser.error(f"no .pptx files found under {args.pptx}")
        total_found = len(pptx_files)
        if args.limit:
            pptx_files = pptx_files[:args.limit]
        _log(f"batch: {len(pptx_files)} file(s) found under {args.pptx}" +
             (f" ({total_found} total, --limit {args.limit})" if args.limit else "") +
             f", metrics={sorted(wanted)}")
        batch_t0 = time.perf_counter()
        reports = []
        n_workers = args.workers if args.workers > 1 else 1

        if n_workers > 1:
            from concurrent.futures import ThreadPoolExecutor
            def _run(idx_path):
                i, path = idx_path
                _log(f"----- file {i}/{len(pptx_files)}: {path} -----")
                t0 = time.perf_counter()
                r = evaluate_one(path, args, wanted)
                _save_per_file(path, r)
                _log(f"----- {i}/{len(pptx_files)} done in {time.perf_counter()-t0:.1f}s -----")
                return r
            with ThreadPoolExecutor(max_workers=n_workers) as pool:
                reports = list(pool.map(_run, enumerate(pptx_files, 1)))
        else:
            for i, path in enumerate(pptx_files, 1):
                _log(f"----- file {i}/{len(pptx_files)}: {path} -----")
                t0 = time.perf_counter()
                one_report = evaluate_one(path, args, wanted)
                reports.append(one_report)
                _save_per_file(path, one_report)
                elapsed = time.perf_counter() - t0
                batch_elapsed = time.perf_counter() - batch_t0
                eta = (batch_elapsed / i) * (len(pptx_files) - i)
                _log(f"----- {i}/{len(pptx_files)} done in {elapsed:.1f}s | ETA: {eta:.0f}s -----")

        batch_elapsed = time.perf_counter() - batch_t0
        _log(f"batch elapsed: {batch_elapsed:.0f}s")
        _log(f"batch complete: {len(pptx_files)} file(s) in {time.perf_counter() - batch_t0:.0f}s")
        if args.output_dir:
            from deck_eval.metrics.json_to_excel import build_workbook_from_json_dir
            xlsx_path = os.path.join(args.output_dir, "ppt_eval_metrics.xlsx")
            n = build_workbook_from_json_dir(args.output_dir, xlsx_path)
            _log(f"wrote {n}-row Excel summary to {xlsx_path}")
        report: Any = {
            "summary": {
                "files": len(reports),
            },
            "per_file": reports,
        }
    else:
        reports = [evaluate_one(args.pptx, args, wanted)]
        report = reports[0]
        _save_per_file(args.pptx, report)

    output_json = json.dumps(report, indent=2, default=str)
    if args.output:
        with open(args.output, "w") as f:
            f.write(output_json)
        print(f"Report written to {args.output}", file=sys.stderr)
    else:
        print(output_json)

    if args.csv_out:
        from deck_eval.metrics.csv_export import export_csv
        export_csv(reports, args.csv_out)
        _log(f"CSV written to {args.csv_out}")


if __name__ == "__main__":
    main()
