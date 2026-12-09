"""Batch content evaluation: loop over all extracted JSONs + generated PPTXs.

For each source JSON, finds the matching generated PPTX, extracts slide text,
runs the full content eval pipeline, and saves results.

Resumable: skips any source whose score.json already exists in the output dir.

CLI:
    .venv/bin/python -m content_eval.batch_content_eval \
        --source-dir extraction_layout_vlm \
        --pptx-dir generated_pptx_layout \
        --out-dir content_eval_results

    # Limit to first 3 for testing
    .venv/bin/python -m content_eval.batch_content_eval \
        --source-dir extraction_layout_vlm \
        --pptx-dir generated_pptx_layout \
        --out-dir content_eval_results \
        --limit 3
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from deck_eval.core.llm_client import LLMClient
from deck_eval.content_eval.extract_slide_text import extract_slide_text
from deck_eval.content_eval.run_content_eval import run_content_eval
from deck_eval.metrics.coherence import evaluate_coherence, evaluate_coherence_vlm


def _find_matching_pptx(source_json_path: str, pptx_dir: str) -> str | None:
    """Find the generated PPTX matching a source JSON.

    Naming convention from automate_ppt_generation.py:
      source: <slug>_source_package.json
      pptx:   <slug>_source_package__pptx.pptx  (multi-file output)
         or:  <slug>_source_package.pptx         (single-file output)
    """
    stem = os.path.splitext(os.path.basename(source_json_path))[0]  # <slug>_source_package

    candidates = [
        os.path.join(pptx_dir, f"{stem}__pptx.pptx"),
        os.path.join(pptx_dir, f"{stem}.pptx"),
    ]
    for c in candidates:
        if os.path.exists(c):
            return c

    # Fuzzy: look for any .pptx containing the slug (minus _source_package)
    slug = stem.replace("_source_package", "")
    for f in os.listdir(pptx_dir):
        if f.endswith(".pptx") and slug in f:
            return os.path.join(pptx_dir, f)

    return None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source-dir", default=None,
                        help="Directory with *_source_package.json files "
                             "(required for content eval; optional for coherence-only)")
    parser.add_argument("--pptx-dir", required=True, help="Directory with generated .pptx files")
    parser.add_argument("--out-dir", required=True, help="Base output directory for results")
    parser.add_argument("--limit", type=int, default=None, help="Process at most N files")
    parser.add_argument("--dpi", type=int, default=150, help="DPI for PPTX slide rendering")
    parser.add_argument("--coherence", action="store_true",
                        help="Also run coherence evaluation (text-based, fast)")
    parser.add_argument("--coherence-vlm", action="store_true",
                        help="Run coherence evaluation using VLM on slide images "
                             "(SlidesGen-Bench style, slower but more accurate)")
    args = parser.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)

    # ---- coherence-only mode: no --source-dir needed ----
    # Scans --pptx-dir directly for .pptx files. No prior content eval needed.
    coherence_only = (args.coherence or args.coherence_vlm) and args.source_dir is None
    if coherence_only:
        pptx_files = sorted(f for f in os.listdir(args.pptx_dir) if f.endswith(".pptx"))
        print(f"[batch_content_eval] coherence-only mode: {len(pptx_files)} pptx file(s) "
              f"in {args.pptx_dir}", file=sys.stderr)
        coh_done = coh_failed = coh_skipped = 0
        for pptx_name in pptx_files:
            if args.limit and coh_done >= args.limit:
                break
            pptx_path = os.path.join(args.pptx_dir, pptx_name)
            slug = os.path.splitext(pptx_name)[0]
            # Strip common suffixes to get a clean slug for the output dir
            for suffix in ("_source_package__otto_eval", "_source_package"):
                if slug.endswith(suffix):
                    slug = slug[:-len(suffix)]
                    break
            result_dir = os.path.join(args.out_dir, slug)
            os.makedirs(result_dir, exist_ok=True)
            coherence_path = os.path.join(result_dir, "coherence.json")
            if os.path.exists(coherence_path):
                coh_skipped += 1
                continue
            print(f"[batch_content_eval] coherence for {slug}...", file=sys.stderr)
            try:
                coh_llm = LLMClient()
                if args.coherence_vlm:
                    coh_result = evaluate_coherence_vlm(pptx_path, coh_llm, dpi=args.dpi)
                else:
                    coh_result = evaluate_coherence(pptx_path, coh_llm)
                with open(coherence_path, "w") as f:
                    json.dump(coh_result.to_dict(), f, ensure_ascii=False, indent=2)
                print(f"  logical_flow={coh_result.logical_flow}/10 "
                      f"cognitive_rhythm={coh_result.cognitive_rhythm}/10", file=sys.stderr)
                coh_done += 1
            except Exception as exc:
                print(f"  coherence FAILED: {exc}", file=sys.stderr)
                coh_failed += 1
        print(f"\n[batch_content_eval] coherence-only: done={coh_done} skipped={coh_skipped} "
              f"failed={coh_failed}", file=sys.stderr)
        # Fall through to summary aggregation below
        processed = skipped = failed = no_pptx = 0

    # ---- full content eval mode: --source-dir required ----
    if not coherence_only:
        if not args.source_dir:
            parser.error("--source-dir is required for content eval (omit it only with --coherence)")

    source_jsons = sorted(glob.glob(os.path.join(args.source_dir, "*_source_package.json"))) \
        if args.source_dir else []
    if not coherence_only:
        print(f"[batch_content_eval] {len(source_jsons)} source JSON(s) in {args.source_dir}",
              file=sys.stderr)

    processed = skipped = failed = no_pptx = 0
    all_scores = []

    for source_json_path in source_jsons:
        if args.limit and processed >= args.limit:
            print(f"[batch_content_eval] --limit {args.limit} reached", file=sys.stderr)
            break

        stem = os.path.splitext(os.path.basename(source_json_path))[0]
        slug = stem.replace("_source_package", "")
        result_dir = os.path.join(args.out_dir, slug)
        score_path = os.path.join(result_dir, "score.json")

        if os.path.exists(score_path):
            # If coherence was requested but not yet run for this file, run it now
            if (args.coherence or args.coherence_vlm):
                coherence_path = os.path.join(result_dir, "coherence.json")
                if not os.path.exists(coherence_path):
                    pptx_path = _find_matching_pptx(source_json_path, args.pptx_dir)
                    if pptx_path:
                        print(f"[batch_content_eval] coherence only for {slug}...", file=sys.stderr)
                        try:
                            coh_llm = LLMClient()
                            if args.coherence_vlm:
                                coh_result = evaluate_coherence_vlm(pptx_path, coh_llm, dpi=args.dpi)
                            else:
                                coh_result = evaluate_coherence(pptx_path, coh_llm)
                            with open(coherence_path, "w") as f:
                                json.dump(coh_result.to_dict(), f, ensure_ascii=False, indent=2)
                            print(f"  logical_flow={coh_result.logical_flow}/10 "
                                  f"cognitive_rhythm={coh_result.cognitive_rhythm}/10", file=sys.stderr)
                        except Exception as exc:
                            print(f"  coherence FAILED: {exc}", file=sys.stderr)
            skipped += 1
            continue

        pptx_path = _find_matching_pptx(source_json_path, args.pptx_dir)
        if not pptx_path:
            print(f"[batch_content_eval] no PPTX found for {slug}, skipping", file=sys.stderr)
            no_pptx += 1
            continue

        print(f"\n[batch_content_eval] === {slug} ===", file=sys.stderr)
        print(f"  source: {source_json_path}", file=sys.stderr)
        print(f"  pptx:   {pptx_path}", file=sys.stderr)

        os.makedirs(result_dir, exist_ok=True)
        t0 = time.time()

        try:
            # Stage 4: extract slide text
            slide_text_path = os.path.join(result_dir, "slide_text.json")
            if not os.path.exists(slide_text_path):
                llm = LLMClient()
                slide_result = extract_slide_text(pptx_path, llm, dpi=args.dpi)
                with open(slide_text_path, "w") as f:
                    json.dump(slide_result, f, ensure_ascii=False, indent=2)
                n_slides = len(slide_result["slides"])
                print(f"  slide text: {n_slides} slides extracted", file=sys.stderr)
            else:
                print(f"  slide text: using cached {slide_text_path}", file=sys.stderr)

            # Stages 1-6: content eval
            report = run_content_eval(source_json_path, result_dir, slide_text_path)

            # Optional: coherence evaluation
            if args.coherence or args.coherence_vlm:
                coherence_path = os.path.join(result_dir, "coherence.json")
                if not os.path.exists(coherence_path):
                    print(f"  coherence: evaluating ({'vlm' if args.coherence_vlm else 'text'})...", file=sys.stderr)
                    coh_llm = LLMClient()
                    if args.coherence_vlm:
                        coh_result = evaluate_coherence_vlm(pptx_path, coh_llm, dpi=args.dpi)
                    else:
                        coh_result = evaluate_coherence(pptx_path, coh_llm)
                    coh_dict = coh_result.to_dict()
                    with open(coherence_path, "w") as f:
                        json.dump(coh_dict, f, ensure_ascii=False, indent=2)
                    print(f"  coherence: logical_flow={coh_result.logical_flow}/10 "
                          f"cognitive_rhythm={coh_result.cognitive_rhythm}/10 "
                          f"score={coh_result.score}", file=sys.stderr)
                else:
                    with open(coherence_path) as f:
                        coh_dict = json.load(f)
                    print(f"  coherence: using cached {coherence_path}", file=sys.stderr)
                report["coherence"] = coh_dict
                # Update score.json with coherence
                score_path = os.path.join(result_dir, "score.json")
                with open(score_path, "w") as f:
                    json.dump(report, f, ensure_ascii=False, indent=2)

            all_scores.append({"slug": slug, **report})
            processed += 1
            print(f"  done in {time.time() - t0:.1f}s — accuracy: {report['accuracy']:.1%}", file=sys.stderr)

        except Exception as exc:
            print(f"  FAILED: {exc}", file=sys.stderr)
            failed += 1
            continue

    # Summary
    print(f"\n[batch_content_eval] this run: processed={processed} skipped={skipped} "
          f"no_pptx={no_pptx} failed={failed}", file=sys.stderr)

    # Aggregate summary.json from EVERY score.json on disk (this run + all prior
    # resumed runs), not just what this invocation processed -- otherwise resuming
    # after a partial run (VPN drop, etc.) overwrites summary.json with only the
    # fraction that happened to complete in the latest pass.
    all_scores = []
    for result_dir in sorted(glob.glob(os.path.join(args.out_dir, "*"))):
        score_path = os.path.join(result_dir, "score.json")
        if os.path.isfile(score_path):
            with open(score_path) as f:
                report = json.load(f)
            # Merge coherence.json if present but not already in score.json
            coh_path = os.path.join(result_dir, "coherence.json")
            if os.path.isfile(coh_path) and "coherence" not in report:
                with open(coh_path) as f:
                    report["coherence"] = json.load(f)
            all_scores.append({"slug": os.path.basename(result_dir), **report})

    # Also scan --source-dir's out-dir (content_eval) for score.json if it's
    # different from --out-dir (coherence may write to a separate dir).
    # This ensures the final report always covers ALL evaluated decks.
    scan_dirs = {args.out_dir}
    if hasattr(args, "source_dir") and args.source_dir:
        scan_dirs.add(args.out_dir)

    all_scores = []
    seen_slugs = set()
    for scan_dir in sorted(scan_dirs):
        for result_dir in sorted(glob.glob(os.path.join(scan_dir, "*"))):
            slug = os.path.basename(result_dir)
            if slug in seen_slugs:
                continue
            score_path = os.path.join(result_dir, "score.json")
            if os.path.isfile(score_path):
                with open(score_path) as f:
                    report = json.load(f)
                coh_path = os.path.join(result_dir, "coherence.json")
                if os.path.isfile(coh_path) and "coherence" not in report:
                    with open(coh_path) as f:
                        report["coherence"] = json.load(f)
                all_scores.append({"slug": slug, **report})
                seen_slugs.add(slug)

    if all_scores:
        # Only count decks that actually have scored questions — decks with
        # total_questions==0 had empty VLM extraction (DNS/timeout failure) and
        # should not drag down the average as "0% accuracy".
        scored = [s for s in all_scores if s.get("total_questions", 0) > 0]
        empty = len(all_scores) - len(scored)
        avg_acc = sum(s["accuracy"] for s in scored) / len(scored) if scored else 0.0

        print(f"\n{'=' * 60}", file=sys.stderr)
        print(f"[batch_content_eval] FINAL REPORT", file=sys.stderr)
        print(f"  Content accuracy: {avg_acc:.1%} ({len(scored)} decks scored)"
              + (f" ({empty} skipped — empty extraction)" if empty else ""),
              file=sys.stderr)

        # Coherence summary (if any files have it) — also scan coherence_results dir
        # for coherence.json files that live outside the content eval out-dir
        coh_by_slug = {}
        for scan_dir in sorted(scan_dirs | {args.out_dir}):
            for result_dir in sorted(glob.glob(os.path.join(scan_dir, "*"))):
                slug = os.path.basename(result_dir)
                if slug in coh_by_slug:
                    continue
                coh_path = os.path.join(result_dir, "coherence.json")
                if os.path.isfile(coh_path):
                    with open(coh_path) as f:
                        coh_by_slug[slug] = json.load(f)

        # Also check all_scores for inline coherence
        for s in all_scores:
            if "coherence" in s and s["slug"] not in coh_by_slug:
                coh_by_slug[s["slug"]] = s["coherence"]

        summary_extra = {}
        if coh_by_slug:
            coh_list = list(coh_by_slug.values())
            avg_lf = sum(c["logical_flow"] for c in coh_list) / len(coh_list)
            avg_cr = sum(c["cognitive_rhythm"] for c in coh_list) / len(coh_list)
            avg_coh = sum(c["score"] for c in coh_list) / len(coh_list)
            summary_extra["coherence"] = {
                "files_evaluated": len(coh_list),
                "avg_logical_flow": round(avg_lf, 2),
                "avg_cognitive_rhythm": round(avg_cr, 2),
                "avg_score": round(avg_coh, 4),
            }
            print(f"  Coherence (VLM):  logical_flow={avg_lf:.1f}/10  "
                  f"cognitive_rhythm={avg_cr:.1f}/10  "
                  f"combined={avg_coh:.2f} ({len(coh_list)} decks)", file=sys.stderr)

        print(f"{'=' * 60}", file=sys.stderr)

        summary_path = os.path.join(args.out_dir, "summary.json")
        with open(summary_path, "w") as f:
            json.dump({
                "total_evaluated": len(scored),
                "total_empty_extraction": empty,
                "average_accuracy": round(avg_acc, 4),
                **summary_extra,
                "per_file": all_scores,
            }, f, ensure_ascii=False, indent=2)
        print(f"[batch_content_eval] summary saved to {summary_path}", file=sys.stderr)


if __name__ == "__main__":
    main()
