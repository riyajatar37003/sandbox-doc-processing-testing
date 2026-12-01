"""Collect, verbatim, every prompt the v7 pipeline sent, from the code that sent it -> prompts.json + bundle/v7/prompts/*.txt.
The graders are named Claude, human-grader-1 and human-grader-2. Run with the router venv from router/.
"""

import json
import sys
from pathlib import Path

ROUTER = Path("/Users/riyaj.atar/Documents/offglide/sandbox-doc-processing-testing/local-eval/doc_qna/router")
DOC_QNA = ROUTER.parent
sys.path.insert(0, str(ROUTER))
sys.path.insert(0, str(DOC_QNA))
import labeler as L  # noqa: E402
import gen_sandbox_questions as GS  # noqa: E402
import gen_lookalike_direct as GD  # noqa: E402
import gen_office_questions as GO  # noqa: E402
import gen_paraphrases as GP  # noqa: E402
import make_scope_set as MS  # noqa: E402
import grade_routes as GR  # noqa: E402

OUT_JSON = Path(sys.argv[1])
OUT_DIR = ROUTER / "bundle/v7/prompts"


def example_case_prompt() -> str:
    """The user message of Claude's first pass for one public benchmark question (the run evidence is included)."""
    runs = sorted(str(d) for d in (ROUTER / "runs/pdfbench_small/pdf/withskills").iterdir() if (d / "metadata_dump.json").exists())
    cases, verdicts = L.load_runs(runs)
    cid = "DocBench__docbench_110_1"
    paths = L.case_paths(DOC_QNA / "cases_pdfbench_small.json")
    c = cases[cid]
    return L.case_prompt(c, L.case_files(c, paths.get(cid, [])), verdicts.get(cid))


GR.RULE = "v2"
grader_v2 = GR.system_prompt()
prompts = [
    {"key": "label_pass1", "task": "Labelling, first pass (one call per question)", "who": "Claude (Fable)",
     "where": "labeler.py: pass1_system(); user message: case_prompt()", "text": L.pass1_system(100, 30.0, size_rule=False, need_fields=True)},
    {"key": "label_pass1_user_example", "task": "Labelling, first pass: an example user message (question, file statistics, run evidence)",
     "who": "Claude (Fable)", "where": "labeler.py: case_prompt()", "text": example_case_prompt()},
    {"key": "taxonomy_build", "task": "Grouping the free reason tags into categories with one route each", "who": "Claude (Fable)",
     "where": "labeler.py: TAXONOMY_SYSTEM", "text": L.TAXONOMY_SYSTEM},
    {"key": "taxonomy_merge", "task": "Merging partial category lists built on chunks of the tags", "who": "Claude (Fable)",
     "where": "labeler.py: MERGE_SYSTEM", "text": L.MERGE_SYSTEM},
    {"key": "taxonomy_extend", "task": "Extending the categories with the tags of new questions", "who": "Claude (Fable)",
     "where": "labeler.py: EXTEND_SYSTEM", "text": L.EXTEND_SYSTEM},
    {"key": "recheck", "task": "Second look at flagged first-pass labels (low confidence, or route against category)", "who": "Claude (Fable)",
     "where": "labeler.py: RECHECK_SYSTEM", "text": L.RECHECK_SYSTEM},
    {"key": "graders_explicit_rule", "task": "Route of every question under the explicit rule (final labels; 10 questions per call)",
     "who": "Claude, human-grader-1, human-grader-2 (same prompt and input)", "where": "grade_routes.py", "text": grader_v2},
    {"key": "gen_synth_sandbox", "task": "Writing SynthSandbox questions (questions on benchmark PDFs that need code)", "who": "the question-writer model (one model for all question generation, every source)",
     "where": "gen_sandbox_questions.py: SYSTEM", "text": GS.SYSTEM},
    {"key": "gen_synth_direct", "task": "Writing SynthDirect questions (look-alikes that need only reading)", "who": "the question-writer model (one model for all question generation, every source)",
     "where": "gen_lookalike_direct.py: SYSTEM", "text": GD.SYSTEM},
    {"key": "gen_synth_slides", "task": "Writing SynthSlides questions on PowerPoint decks", "who": "the question-writer model (one model for all question generation, every source)",
     "where": "gen_office_questions.py synth_slides", "text": GO.system("synth_slides", 2)},
    {"key": "gen_synth_docx", "task": "Writing SynthDocx questions on Word files", "who": "the question-writer model (one model for all question generation, every source)",
     "where": "gen_office_questions.py synth_docx", "text": GO.system("synth_docx", 1)},
    {"key": "gen_synth_scope", "task": "Writing SynthScope and ScopeTest questions (whole file vs page range)", "who": "the question-writer model (one model for all question generation, every source)",
     "where": "make_scope_set.py: SYSTEM (k = pages of the short copy)", "text": MS.SYSTEM.format(k="<k>")},
    {"key": "rewordings", "task": "Rewording questions without changing what they ask", "who": "the question-writer model (one model for all question generation, every source)",
     "where": "gen_paraphrases.py: SYSTEM (k = 1 for training, 3 for the held-out test)", "text": GP.SYSTEM.format(k="<k>", and_each="")},
    {"key": "answer_judge", "task": "Judging each AO-v2 sandbox answer against the benchmark's gold answer (the run evidence)",
     "who": "Claude (Fable)", "where": "prompts/judge_prompt.md", "text": (DOC_QNA / "prompts/judge_prompt.md").read_text()},
]
for p in prompts:   # the graders are named human-grader-1 / -2 only
    p["text"] = p["text"].replace("gpt54", "human_grader_1").replace("gemini_flash", "human_grader_2")
OUT_JSON.write_text(json.dumps(prompts, indent=1, ensure_ascii=False))
OUT_DIR.mkdir(parents=True, exist_ok=True)
for i, p in enumerate(prompts, 1):
    (OUT_DIR / f"{i:02d}_{p['key']}.txt").write_text(f"TASK: {p['task']}\nUSED BY: {p['who']}\nSOURCE: {p['where']}\n\n{p['text']}\n",
                                                     encoding="utf-8")
print(len(prompts), "prompts ->", OUT_JSON, "and", OUT_DIR, {p["key"]: len(p["text"]) for p in prompts})
