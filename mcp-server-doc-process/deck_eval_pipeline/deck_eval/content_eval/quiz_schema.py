"""Shared data shapes for the QuizBank content-evaluation pipeline.

Every component imports these TypedDicts so the schema is defined once.
JSON serialization is just json.dumps() on the dicts -- no ORM, no pydantic.
"""

from __future__ import annotations

from typing import TypedDict


class KeyPoint(TypedDict):
    """A single factual claim extracted from the source document."""
    fact: str                # one-sentence factual claim
    source_page: int         # page number in the source PDF
    modality: str            # "text" | "chart" | "table" | "figure"
    evidence: str            # verbatim quote or data point from source backing this fact
    verified: bool           # True after critic confirms evidence exists in source


class Question(TypedDict):
    """One multiple-choice question in the quiz bank."""
    id: int
    question: str
    options: list[str]       # exactly 4 options, A-D
    correct_answer: str      # "A" | "B" | "C" | "D"
    explanation: str         # why the correct answer is correct
    question_type: str       # "concept" | "data"
    modality: str            # inherited from the KeyPoint it was built from
    source_page: int         # inherited from the KeyPoint


class QuizBank(TypedDict):
    """The full quiz bank for one source document."""
    source_file: str         # e.g. "report_source_package.json"
    questions: list[Question]


class Answer(TypedDict):
    """One answer from the LLM examiner."""
    question_id: int
    chosen_answer: str       # "A" | "B" | "C" | "D"
    reasoning: str           # LLM's chain-of-thought before answering


class ScoreReport(TypedDict):
    """Aggregated accuracy breakdown."""
    source_file: str
    generated_pptx: str
    total_questions: int
    correct: int
    accuracy: float          # correct / total_questions
    by_type: dict[str, dict]    # {"concept": {"total": N, "correct": N, "accuracy": float}, ...}
    by_modality: dict[str, dict]  # {"text": {...}, "chart": {...}, ...}
