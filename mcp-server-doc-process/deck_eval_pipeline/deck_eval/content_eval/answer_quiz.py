"""Stage 5: LLM answers the quiz from slide-extracted text only (open-book exam).

The LLM sees ONLY the slide markdown — never the source document. This simulates
a reader who only has the generated PPTX.

CLI:
    .venv/bin/python -m content_eval.answer_quiz \
        --quiz quiz_bank.json \
        --slide-text slide_text.json \
        --out answers.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from deck_eval.core.llm_client import LLMClient, extract_json


# Prompt from SlidesGen-Bench (QUIZ_EVALUATION_PROMPT in SlidesGen-Bench/eval/eval_config.py),
# with ONE deliberate change: the original instruction 3 said "make your best inference or
# select 'insufficient information'", but offered no way to express the latter -- so the model
# answered every question from its own world knowledge and scored ~100% on decks that never
# mentioned the facts (observed: 9/10 answers whose own reasoning said "Not in slides" were
# still counted correct). Content fidelity must measure what survived INTO THE DECK, so
# abstention is now an explicit, required option ("N") and is scored as not-recovered.
_ANSWER_PROMPT = """
You are an expert quiz evaluator. Answer the following multiple-choice questions based ONLY on the information presented in the extracted slide contents.

**Extracted Slide Contents:**
{slide_text}

**Quiz Questions:**
{questions_block}

---

## INSTRUCTIONS

1. Read all extracted slide contents carefully.
2. For each question, select the answer that is SUPPORTED BY THE SLIDE CONTENTS ABOVE.
3. You are being tested on what the SLIDES contain, not on what you know. If the slides do
   not contain the information needed to answer, you MUST answer "N" (not in slides).
   Do NOT use outside knowledge. Do NOT guess. Answering "N" is the correct and expected
   response whenever the slides are silent on the question -- it is not a failure.
4. Provide brief reasoning for each answer, quoting the slide wording you relied on when
   you answered A-D.

---

## OUTPUT FORMAT (JSON)

Return ONLY the JSON in the following format:
{{
    "answers": [
        {{
            "question_id": <number>,
            "selected_answer": "<A|B|C|D|N>",
            "reasoning": "<brief explanation; quote the slide text if you answered A-D>"
        }},
        ...
    ]
}}
"""


def answer_quiz(quiz: dict, slide_text: str, llm: LLMClient) -> list[dict]:
    """LLM answers quiz questions using only slide_text."""
    questions = quiz.get("questions", [])
    if not questions:
        return []

    questions_block = "\n".join(
        f"  Q{q['id']}. {q['question']}\n"
        f"    A) {q['options'][0]}  B) {q['options'][1]}  C) {q['options'][2]}  D) {q['options'][3]}"
        f"  N) not in slides"
        for q in questions
    )

    prompt = _ANSWER_PROMPT.format(
        slide_text=slide_text,
        questions_block=questions_block,
    )

    raw_resp = llm.complete(prompt)
    answers_raw = extract_json(raw_resp).get("answers", [])

    answers = []
    for i, a in enumerate(answers_raw):
        # No silent default to "A": a missing/garbled answer used to have a 1-in-4 chance of
        # being scored correct. An unparseable answer is an abstention ("N"), never a guess.
        raw_choice = str(a.get("selected_answer") or "N").upper().strip()
        choice = raw_choice[:1] if raw_choice[:1] in {"A", "B", "C", "D", "N"} else "N"
        answers.append({
            "question_id": a.get("question_id", i + 1),
            "chosen_answer": choice,
            "reasoning": a.get("reasoning", ""),
        })

    return answers


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--quiz", required=True)
    parser.add_argument("--slide-text", required=True, help="JSON with 'slides' list or plain .md text")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    with open(args.quiz) as f:
        quiz = json.load(f)

    if args.slide_text.endswith(".json"):
        with open(args.slide_text) as f:
            st = json.load(f)
        slide_text = "\n\n".join(s.get("text", "") for s in st.get("slides", []))
    else:
        with open(args.slide_text) as f:
            slide_text = f.read()

    llm = LLMClient()
    answers = answer_quiz(quiz, slide_text, llm)

    with open(args.out, "w") as f:
        json.dump(answers, f, ensure_ascii=False, indent=2)

    print(f"[answer_quiz] {len(answers)} answers recorded", file=sys.stderr)


if __name__ == "__main__":
    main()
