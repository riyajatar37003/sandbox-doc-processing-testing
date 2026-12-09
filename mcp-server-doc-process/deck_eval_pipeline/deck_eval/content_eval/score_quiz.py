"""Stage 6: Score quiz answers — overall + by modality + by question type.

CLI:
    .venv/bin/python -m content_eval.score_quiz \
        --quiz quiz_bank.json \
        --answers answers.json \
        --out score.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys


def score_quiz(quiz: dict, answers: list[dict]) -> dict:
    """Compare answers to correct answers. Returns a ScoreReport dict."""
    questions = {q["id"]: q for q in quiz.get("questions", [])}
    answer_map = {a["question_id"]: a["chosen_answer"] for a in answers}

    total = 0
    correct = 0
    not_in_slides = 0      # answered "N": the fact did not survive into the deck
    wrong = 0              # answered A-D but picked the wrong option
    by_type: dict[str, dict] = {}
    by_modality: dict[str, dict] = {}

    for qid, q in sorted(questions.items()):
        total += 1
        chosen = answer_map.get(qid, "N").upper().strip()
        is_correct = chosen == q["correct_answer"].upper().strip()
        if is_correct:
            correct += 1
        elif chosen == "N":
            not_in_slides += 1
        else:
            wrong += 1

        for bucket_name, bucket_key in [("by_type", q["question_type"]), ("by_modality", q["modality"])]:
            bucket = by_type if bucket_name == "by_type" else by_modality
            if bucket_key not in bucket:
                bucket[bucket_key] = {"total": 0, "correct": 0}
            bucket[bucket_key]["total"] += 1
            if is_correct:
                bucket[bucket_key]["correct"] += 1

    for bucket in [by_type, by_modality]:
        for v in bucket.values():
            v["accuracy"] = round(v["correct"] / v["total"], 4) if v["total"] > 0 else 0.0

    return {
        "source_file": quiz.get("source_file", ""),
        "generated_pptx": "",
        "total_questions": total,
        "correct": correct,
        "not_in_slides": not_in_slides,
        "wrong": wrong,
        "accuracy": round(correct / total, 4) if total > 0 else 0.0,
        "by_type": by_type,
        "by_modality": by_modality,
        "_accuracy_means": "fraction of source facts recoverable from the slides alone; "
                           "'not_in_slides' = fact absent from the deck, 'wrong' = present but misread",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--quiz", required=True)
    parser.add_argument("--answers", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    with open(args.quiz) as f:
        quiz = json.load(f)
    with open(args.answers) as f:
        answers = json.load(f)

    report = score_quiz(quiz, answers)

    with open(args.out, "w") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print(f"[score] accuracy={report['accuracy']:.1%} ({report['correct']}/{report['total_questions']})",
          file=sys.stderr)
    for label, bucket in [("type", report["by_type"]), ("modality", report["by_modality"])]:
        for k, v in bucket.items():
            print(f"  {label}/{k}: {v['accuracy']:.1%} ({v['correct']}/{v['total']})", file=sys.stderr)


if __name__ == "__main__":
    main()
