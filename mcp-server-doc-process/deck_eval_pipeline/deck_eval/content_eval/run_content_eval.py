"""End-to-end content evaluation: source JSON → quiz → answer → score.

Runs all stages in sequence, saving intermediates to --out-dir.

For now, Stage 4 (extract_slide_text from PPTX) is skipped — instead, the
source .md itself is used as the "slide text". This lets us test the full
pipeline without needing a generated PPTX. When --slide-text is provided
(a .md or .json file), it's used instead.

CLI:
    .venv/bin/python -m content_eval.run_content_eval \
        --source-json path/to/source_package.json \
        --out-dir content_eval_results/test/

    # With real slide text:
    .venv/bin/python -m content_eval.run_content_eval \
        --source-json path/to/source_package.json \
        --slide-text path/to/slide_text.md \
        --out-dir content_eval_results/test/
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from deck_eval.core.llm_client import LLMClient
from deck_eval.content_eval.draft_keypoints import draft_keypoints_from_json
from deck_eval.content_eval.critic_keypoints import critic_keypoints
from deck_eval.content_eval.build_quiz import build_quiz
from deck_eval.content_eval.answer_quiz import answer_quiz
from deck_eval.content_eval.score_quiz import score_quiz


def run_content_eval(
    source_json_path: str,
    out_dir: str,
    slide_text_path: str | None = None,
) -> dict:
    """Run the full content eval pipeline. Returns the ScoreReport dict."""
    os.makedirs(out_dir, exist_ok=True)
    llm = LLMClient()

    with open(source_json_path) as f:
        source_json = json.load(f)

    source_file = os.path.basename(source_json_path)
    t0 = time.time()

    # Stage 1: draft keypoints
    print(f"\n=== Stage 1: Draft Keypoints ===", file=sys.stderr)
    keypoints = draft_keypoints_from_json(source_json, llm)
    kp_path = os.path.join(out_dir, "keypoints.json")
    with open(kp_path, "w") as f:
        json.dump(keypoints, f, ensure_ascii=False, indent=2)
    print(f"  saved {kp_path} ({len(keypoints)} keypoints)", file=sys.stderr)

    # Stage 2: critic verification
    print(f"\n=== Stage 2: Critic Verification ===", file=sys.stderr)
    verified = critic_keypoints(source_json, keypoints, llm)
    vkp_path = os.path.join(out_dir, "verified_keypoints.json")
    with open(vkp_path, "w") as f:
        json.dump(verified, f, ensure_ascii=False, indent=2)
    print(f"  saved {vkp_path} ({len(verified)} verified)", file=sys.stderr)

    if len(verified) < 2:
        print(f"  WARNING: only {len(verified)} verified keypoints, quiz may be poor", file=sys.stderr)

    # Stage 3: build quiz
    print(f"\n=== Stage 3: Build Quiz ===", file=sys.stderr)
    n_concept = min(5, max(1, len(verified) // 2))
    n_data = min(5, max(1, len(verified) - n_concept))
    quiz = build_quiz(verified, llm, source_file=source_file, n_concept=n_concept, n_data=n_data)
    quiz_path = os.path.join(out_dir, "quiz_bank.json")
    with open(quiz_path, "w") as f:
        json.dump(quiz, f, ensure_ascii=False, indent=2)
    print(f"  saved {quiz_path} ({len(quiz['questions'])} questions)", file=sys.stderr)

    # Stage 4: get slide text
    print(f"\n=== Stage 4: Load Slide Text ===", file=sys.stderr)
    if slide_text_path:
        if slide_text_path.endswith(".json"):
            with open(slide_text_path) as f:
                st = json.load(f)
            slide_text = "\n\n".join(s.get("text", "") for s in st.get("slides", []))
        else:
            with open(slide_text_path) as f:
                slide_text = f.read()
        print(f"  using provided slide text: {slide_text_path} ({len(slide_text)} chars)", file=sys.stderr)
    else:
        # Fallback: use the source .md (same dir, .md extension)
        md_path = source_json_path.replace(".json", ".md")
        if os.path.exists(md_path):
            with open(md_path) as f:
                slide_text = f.read()
            print(f"  using source .md as slide text (no PPTX): {md_path} ({len(slide_text)} chars)", file=sys.stderr)
        else:
            # Build from page_text fields
            slide_text = "\n\n".join(
                page.get("page_text", "")
                for _, page in sorted(source_json.items(), key=lambda x: int(x[0]))
            )
            print(f"  using page_text from JSON as slide text ({len(slide_text)} chars)", file=sys.stderr)

    # Stage 5: answer quiz
    print(f"\n=== Stage 5: Answer Quiz ===", file=sys.stderr)
    answers = answer_quiz(quiz, slide_text, llm)
    ans_path = os.path.join(out_dir, "answers.json")
    with open(ans_path, "w") as f:
        json.dump(answers, f, ensure_ascii=False, indent=2)
    print(f"  saved {ans_path} ({len(answers)} answers)", file=sys.stderr)

    # Stage 6: score
    print(f"\n=== Stage 6: Score ===", file=sys.stderr)
    report = score_quiz(quiz, answers)
    report["generated_pptx"] = slide_text_path or "(source .md used as proxy)"
    score_path = os.path.join(out_dir, "score.json")
    with open(score_path, "w") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    elapsed = time.time() - t0
    print(f"\n=== Done ({elapsed:.1f}s) ===", file=sys.stderr)
    print(f"  accuracy: {report['accuracy']:.1%} ({report['correct']}/{report['total_questions']})", file=sys.stderr)
    for label, bucket in [("type", report["by_type"]), ("modality", report["by_modality"])]:
        for k, v in bucket.items():
            print(f"    {label}/{k}: {v['accuracy']:.1%} ({v['correct']}/{v['total']})", file=sys.stderr)

    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source-json", required=True, help="Path to *_source_package.json")
    parser.add_argument("--slide-text", default=None, help="Slide text .md or .json (optional)")
    parser.add_argument("--out-dir", required=True, help="Directory for intermediate + final outputs")
    args = parser.parse_args()

    run_content_eval(args.source_json, args.out_dir, args.slide_text)


if __name__ == "__main__":
    main()
