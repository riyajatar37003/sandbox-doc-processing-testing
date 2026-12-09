"""Phase III: Convert verified keypoints into a 10-question MCQ quiz bank.

5 Concept questions (test understanding of what happened and why) +
5 Data questions (test recall of specific numbers, dates, thresholds).

Each question inherits modality and source_page from its keypoint.

CLI:
    .venv/bin/python -m content_eval.build_quiz \
        --keypoints verified_keypoints.json \
        --source-file report_source_package.json \
        --out quiz_bank.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from deck_eval.core.llm_client import LLMClient, extract_json_list


_BUILD_QUIZ_PROMPT = """You are an exam setter creating multiple-choice questions from verified facts.

RULES:
- Create exactly {n_concept} Concept questions and {n_data} Data questions.
- Concept questions test understanding (cause-effect, roles, processes).
- Data questions test exact recall (numbers, dates, dollar amounts, thresholds, names).
- Each question has exactly 4 options labeled A, B, C, D.
- Exactly one option is correct. The other 3 must be plausible but wrong.
- Do NOT make the correct answer always the same letter.
- Each question must map to exactly one fact by its index in the list below.

VERIFIED FACTS:
{facts_block}

OUTPUT (JSON array, {total} questions):
[
  {{
    "question": "...",
    "options": ["A) ...", "B) ...", "C) ...", "D) ..."],
    "correct_answer": "A" or "B" or "C" or "D",
    "explanation": "why the correct answer is correct",
    "question_type": "concept" or "data",
    "fact_index": <index into the facts list above>
  }}
]"""


def _build_quiz_batch(keypoints: list[dict], llm: LLMClient, n_concept: int, n_data: int) -> list[dict]:
    """Ask the LLM for n_concept + n_data questions drawn ONLY from this keypoints
    subset. Returns raw question dicts (no id/renumbering yet). Shared helper so
    build_quiz() can call it once for visual-modality facts and once for the rest,
    to enforce a modality quota instead of leaving it to chance."""
    total = n_concept + n_data
    if total <= 0 or not keypoints:
        return []

    facts_block = "\n".join(
        f"  [{i}] (modality={kp['modality']}, page={kp['source_page']}) {kp['fact']}"
        for i, kp in enumerate(keypoints)
    )
    prompt = _BUILD_QUIZ_PROMPT.format(
        n_concept=n_concept,
        n_data=n_data,
        total=total,
        facts_block=facts_block,
    )

    raw_resp = llm.complete(prompt)
    questions_raw = extract_json_list(raw_resp, "questions")

    out = []
    for qi, q in enumerate(questions_raw):
        fi = q.get("fact_index", 0)
        if fi < 0 or fi >= len(keypoints):
            fi = min(qi, len(keypoints) - 1)
        kp = keypoints[fi]

        options = q.get("options", [])
        clean_options = []
        for opt in options:
            s = str(opt)
            if len(s) >= 3 and s[0] in "ABCD" and s[1] == ")":
                s = s[2:].strip()
            clean_options.append(s)

        out.append({
            "question": q["question"],
            "options": clean_options,
            "correct_answer": q.get("correct_answer", "A"),
            "explanation": q.get("explanation", ""),
            "question_type": q.get("question_type", "concept"),
            "modality": kp["modality"],
            "source_page": kp["source_page"],
        })
    return out


def build_quiz(keypoints: list[dict], llm: LLMClient, source_file: str = "",
               n_concept: int = 5, n_data: int = 5, min_visual_questions: int = 3) -> dict:
    """Build a QuizBank from verified keypoints.

    Enforces a modality quota: if the deck has ANY chart/table/figure keypoints,
    at least `min_visual_questions` (capped by how many visual facts actually
    exist) of the 10 questions are drawn specifically from that pool, instead of
    leaving modality distribution to chance -- text facts vastly outnumber
    visual facts per source doc (one text fact per page vs. one visual fact per
    chart/table), so an unconstrained draw almost always picks all-text
    questions and by_modality never shows chart/table/figure at all.
    """
    total = n_concept + n_data
    visual_kps = [kp for kp in keypoints if kp["modality"] != "text"]
    text_kps = [kp for kp in keypoints if kp["modality"] == "text"]

    n_visual = min(min_visual_questions, len(visual_kps), total) if visual_kps else 0
    n_visual_concept = n_visual // 2
    n_visual_data = n_visual - n_visual_concept

    visual_questions = _build_quiz_batch(visual_kps, llm, n_visual_concept, n_visual_data) if n_visual else []

    remaining_concept = n_concept - sum(1 for q in visual_questions if q["question_type"] == "concept")
    remaining_data = n_data - sum(1 for q in visual_questions if q["question_type"] == "data")
    # Prefer text-only facts for the rest so the same visual facts aren't reused;
    # fall back to the full pool if there aren't enough text facts to fill it.
    rest_pool = text_kps if len(text_kps) >= (remaining_concept + remaining_data) else keypoints
    rest_questions = _build_quiz_batch(rest_pool, llm, remaining_concept, remaining_data)

    questions = []
    for qi, q in enumerate(visual_questions + rest_questions):
        q["id"] = qi + 1
        questions.append(q)

    return {"source_file": source_file, "questions": questions}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--keypoints", required=True)
    parser.add_argument("--source-file", default="")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    with open(args.keypoints) as f:
        keypoints = json.load(f)

    llm = LLMClient()
    quiz = build_quiz(keypoints, llm, source_file=args.source_file)

    with open(args.out, "w") as f:
        json.dump(quiz, f, ensure_ascii=False, indent=2)

    by_type = {}
    for q in quiz["questions"]:
        t = q["question_type"]
        by_type[t] = by_type.get(t, 0) + 1
    by_mod = {}
    for q in quiz["questions"]:
        m = q["modality"]
        by_mod[m] = by_mod.get(m, 0) + 1
    print(f"[build_quiz] {len(quiz['questions'])} questions: by_type={by_type} by_modality={by_mod}", file=sys.stderr)


if __name__ == "__main__":
    main()
