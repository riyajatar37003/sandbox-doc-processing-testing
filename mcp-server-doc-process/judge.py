"""LLM judge: grades (question, predicted answer, ground truth) for semantic correctness, one case or a batch.
Self-contained -- every gateway's URL, headers and the judge prompt are literal values in this file, nothing
imported from another project. Two gateways: --provider gpt4.1 (default) or --provider claude.

    one case, printed and saved to judge_result.txt:
        .venv/bin/python judge.py --question "..." --predicted "..." --ground-truth "..." [--txt out.txt]

    a batch from a JSON file (default --out: <in file>.results.json):
        .venv/bin/python judge.py --in cases.json [--out results.json] [--chunk 8] [--provider claude]

cases.json: a list of {"id": ..., "question": ..., "predicted": ..., "ground_truth": ...}
results.json / judge_result.txt: the case(s) with "is_correct", "explanation", "errors", "warnings" added,
plus a printed summary (passed/total for a batch, a line per failure).

Needs: pip install requests
"""

import argparse
import json
import sys
import time

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# -- the gateways (hardcoded on purpose: no importing a URL/headers dict from another repo) --
# Two different request/response shapes: "claude" is Bedrock Converse (payload {"system":[...],"messages":[...],
# "inferenceConfig":{...}}, reply output.message.content); "gpt4.1" is Azure OpenAI chat-completions (payload
# {"messages":[...]}, reply choices[0].message.content, no auth headers needed). --provider picks one; gpt4.1
# is the default.
GATEWAYS = {
    "gpt4.1": {
        "format": "openai",
        "url": ("https://llmproxy-subprod2-gateway-skuld005.ycg3.service-now.com"
               "/azure/openai/deployments/gpt-4.1/chat/completions?api-version=2024-12-01-preview"),
        "headers": {"Content-Type": "application/json", "Accept": "application/json"},
    },
    "gpt5.4": {
        "format": "openai",
        "url": ("https://llmproxy-qe-gateway-carthagelab009.dva402.service-now.com"
               "/azure/openai/deployments/gpt-5.4/chat/completions?api-version=2023-05-15"),
        "headers": {"Content-Type": "application/json", "Accept": "application/json",
                    "x-now-transaction-id": "dummy-transaction-id"},
        "token_param": "max_completion_tokens",   # gpt-5.x rejects max_tokens
        "fixed_temperature": True,                # gpt-5.x only accepts its default temperature
    },
    "claude": {
        "format": "bedrock",
        "url": ("https://llmproxy-qe-gateway-carthagelab007.dvb402.service-now.com"
               "/aws/claude/model/claude-fable-5-1"),
        "headers": {
            "Content-Type": "application/json", "Accept": "application/json",
            "x-now-transaction-id": "dummy-transaction-id",
            "Auth-Sub-Identities": "scope=sn_amz_bedrock_spk,user=system,source=javascript,client=InternalRESTClient",
            "X-SN-META": "smoke-test",
            "X-SNC-INTEGRATION-SOURCE": "dummy-integration-source",
            "X-Allow-Routing": "global",
        },
    },
}
PROVIDER = "gpt4.1"   # changed by --provider in main()
TIMEOUT = 300
MAX_TOKENS = 8000
RETRIES = 4
CHUNK = 1   # cases per gateway call. 1 on purpose: in batches of 8 the judge mixed up cases that share a file
            # (pdf-Larg-20 got pdf-Larg-19's verdict in all 5 runs). Slower, but each verdict sees only its own case.

JUDGE_PROMPT = """You are an expert evaluator assessing answers to questions in a Question and Answer system. Your task is to assess whether each predicted answer correctly matches the ground truth answer semantically, even if the wording differs, and to classify all applicable error types for incorrect predictions.

You will be given a set of question-answer pairs, each containing:
A unique question ID
The question text
The predicted answer from the model
The ground truth (correct) answer

For each question, determine:
Whether the predicted answer is semantically equivalent to the ground truth answer.
Identify all applicable error or warning categories. Only incorrect answers should have error classifications, while correct answers may include warnings if there is uncertainty.

Focus on the meaning rather than exact wording. Even if the predicted answer uses different phrasing, terminology, or format, it should be considered correct if it conveys the same factual meaning as the ground truth.

Evaluation Instructions:
Evaluate answers based on semantic meaning, not exact wording.
Be flexible with differences in wording, phrasing, terminology, units, abbreviations, and formatting.
Mark as incorrect only if: (1) core meaning differs, (2) contains factually incorrect information, (3) contradicts the ground truth, or (4) omits key information present in the ground truth.

Detailed Instructions:
Do not penalize missing units in either ground truth or prediction if the question already specifies the unit.
For multiple-choice questions, accept the correct option letter, the correct answer text, or both together.
Example: For a question where "C" is correct, the following are all equivalent: "C," "The Answer Text," or "C. The Answer Text."
Additional numbers that are not the core evaluated information should not be penalized (e.g., figure numbers in figure titles).
When the primary information being evaluated is a numeric value:
Do not penalize when the ground truth is rounded but the prediction provides a more precise or expanded numeric form representing the same value. (e.g., Ground truth = 12.3, Prediction = 12.32 -> Correct)
Penalize when the prediction is rounded and the ground truth is more precise, as that loses numeric accuracy.
Treat numerically equivalent values such as 12.340 and 12.34, or 0.50 and .5, as equivalent.
Mark as incorrect any other numeric deviation that changes the represented value.
Do not penalize when the ground truth itself is misspelled or has minor typographical errors.
If the ground truth or prediction is a list, every item must semantically match. Missing, extra, or mismatched items must be marked incorrect.
Allow equivalent items that differ only by formatting, capitalization, punctuation, singular/plural, spacing, or acronyms (e.g., "ACHPR" vs. "African Charter on Human and Peoples' Rights").
Item order does not matter.
Concatenated or reordered phrases (e.g., "My text 2007-2014" vs "2007-2014 My text") are considered equivalent.

Correct/Incorrect Behavior:
If the answer is correct (is_correct: true) and there are no concerns, leave both "errors" and "warnings" as empty lists ([]).
If the answer is correct (is_correct: true) but uncertain or potentially flawed, leave "errors" empty and include one or more "warnings."
If the answer is incorrect (is_correct: false), leave "warnings" empty and provide one or more "errors."

Error Categories:
partial_correctness -- The prediction contains some correct elements but is incomplete or missing key components. Example: Ground truth: "John Smith and Sarah Lee founded the company in 1985." Prediction: "The company was founded in 1985."
extra_incorrect_information -- The prediction contains additional information that is factually incorrect or contradicts known facts. Example: Ground truth: "The product costs $50." Prediction: "The product costs $50 and was discontinued in 2020."
contradiction -- The prediction directly conflicts with information in the ground truth. Example: Ground truth: "The event happened in 1992." Prediction: "The event happened in 1995."
overly_vague -- The prediction is significantly less specific than the ground truth. Example: Ground truth: "The process takes 3-5 business days." Prediction: "The process takes some time."
incorrect_yes_no -- For binary/multiple-choice questions, choosing the wrong option. Example: Question: "Is the product available in blue?" Ground truth: "Yes" Prediction: "No"
answered_when_unanswerable -- Providing an answer when the ground truth indicates no answer is possible. Example: Ground truth: "Not answerable from the provided information." Prediction: "The company was founded in 2010."
numerical_imprecision -- The predicted answer contains a number that is numerically incorrect. Example: Ground truth: "The required flow rate is 1.234 L/s." Prediction: "The required flow rate is 1.2 L/s." Note: Do NOT trigger for differently formatted but equivalent numbers.
minor_spelling_error -- The prediction contains minor spelling or typographical mistakes that do not alter meaning. Example: Ground truth: "Rivadh" Prediction: "Riyadh"

Warning Categories (only applicable when is_correct: true):
ground_truth_rounding -- The ground truth number appears rounded, but the prediction provides a more precise value.
ground_truth_spelling_error -- The ground truth includes a misspelling, but the prediction provides the correct form.
redundant_information -- The prediction or ground truth contains extra redundant value.
extra_information -- The prediction contains additional information not in the ground truth.
missing_information -- The prediction is missing information that is in the ground truth.
other -- Any other minor warning not covered by the above.

Output Format:
Return your evaluation as a list of objects in the following JSON format:
{
  "evaluations": [
    {
      "question_id": "<question_id>",
      "is_correct": true/false,
      "explanation": "<predicted-answer> vs <ground truth>",
      "errors": [
        {"class": "<category_name>", "explanation": "<1-2 sentence reason>"},
        ...
      ],
      "warnings": [
        {"class": "<category_name>", "explanation": "<1-2 sentence reason>"},
        ...
      ]
    },
    ...
  ]
}

Semantic Equivalence Guidelines:
Accept synonyms, paraphrases, and different but equivalent expressions.
Accept different units if mathematically equivalent (e.g., "1 hour" = "60 minutes").
Accept abbreviations and full forms as equivalent (e.g., "USA" = "United States").
Accept different date formats if they represent the same date.
Accept joined/split or reordered segments when meaning is preserved.
Accept items that are in different orders."""


class ContentFiltered(RuntimeError):
    """The gateway's content filter blocked the request: the model produced no output."""


class TruncatedReply(RuntimeError):
    """The reply hit maxTokens before the model finished (its reasoning counts against maxTokens)."""


def call_gateway(system: str, user: str, max_tokens: int = MAX_TOKENS) -> str:
    """One call to the configured gateway (PROVIDER / --provider). Retries on timeout/429/5xx; raises on
    anything else. Builds and parses the request in whichever shape that provider's gateway speaks."""
    cfg = GATEWAYS[PROVIDER]
    if cfg["format"] == "openai":
        payload = {"messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                  cfg.get("token_param", "max_tokens"): max_tokens}
        if not cfg.get("fixed_temperature"):   # same answer -> same verdict on every call
            payload.update(temperature=0, seed=0)
    else:  # bedrock
        payload = {"system": [{"text": system}], "messages": [{"role": "user", "content": [{"text": user}]}],
                  "inferenceConfig": {"maxTokens": max_tokens}}
    last = None
    for attempt in range(1, RETRIES + 1):
        try:
            r = requests.post(cfg["url"], headers=cfg["headers"], json=payload, timeout=TIMEOUT, verify=False)
            if r.status_code == 429 or r.status_code >= 500:
                last = RuntimeError(f"HTTP {r.status_code}: {r.text[:200]}")
            elif r.status_code >= 400:
                raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
            else:
                data = r.json()
                if cfg["format"] == "openai":
                    choice = data["choices"][0]
                    if choice.get("finish_reason") == "content_filter":
                        raise ContentFiltered("blocked by the gateway content filter")
                    if choice.get("finish_reason") == "length":
                        raise TruncatedReply(f"reply cut off at max_tokens={max_tokens}")
                    return choice["message"].get("content") or ""
                else:  # bedrock
                    if data.get("stopReason") == "content_filtered":
                        raise ContentFiltered("blocked by the gateway content filter")
                    if data.get("stopReason") == "max_tokens":
                        raise TruncatedReply(f"reply cut off at maxTokens={max_tokens}")
                    blocks = data["output"]["message"]["content"]
                    return "".join(b.get("text", "") for b in blocks)
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
            last = e
        if attempt < RETRIES:
            time.sleep(10 * attempt)
    raise last


def parse_json(text: str):
    """First JSON object or array in a model reply (tolerates code fences and prose around it)."""
    text = text.strip()
    starts = [i for i in (text.find("{"), text.find("[")) if i >= 0]
    if not starts:
        raise ValueError(f"reply has no JSON: {text[:200]!r}")
    start = min(starts)
    end = text.rfind("}" if text[start] == "{" else "]")
    return json.loads(text[start:end + 1])


def judge_batch(cases: list) -> list:
    """One gateway call for up to CHUNK cases. Returns the "evaluations" list (question_id, is_correct, ...)."""
    user = json.dumps([
        {"question_id": c["id"], "question": c["question"],
         "predicted_answer": c["predicted"], "ground_truth": c["ground_truth"]}
        for c in cases
    ], indent=2)
    return parse_json(call_gateway(JUDGE_PROMPT, user))["evaluations"]


def judge_all(cases: list) -> list:
    """Judges every case, chunked. A failed chunk marks only its own cases as judge_error (others are unaffected)."""
    by_id = {}
    for start in range(0, len(cases), CHUNK):
        batch = cases[start:start + CHUNK]
        try:
            for ev in judge_batch(batch):
                by_id[str(ev["question_id"])] = ev
        except Exception as e:  # noqa: BLE001 -- one bad chunk should not stop the whole run
            print(f"chunk {start // CHUNK + 1} failed: {e}")
            for c in batch:
                by_id[c["id"]] = {"question_id": c["id"], "is_correct": False,
                                  "explanation": f"judge error: {e}",
                                  "errors": [{"class": "judge_error", "explanation": str(e)}], "warnings": []}

    results = []
    for c in cases:
        ev = by_id.get(c["id"], {})
        results.append({**c, "is_correct": ev.get("is_correct", False), "explanation": ev.get("explanation", ""),
                        "errors": ev.get("errors", []), "warnings": ev.get("warnings", [])})
    return results


def format_result(r: dict) -> str:
    """One case's verdict as readable text (used for both the terminal and the .txt file)."""
    lines = [f"id:        {r['id']}", f"question:  {r['question']}", f"predicted: {r['predicted']}",
             f"expected:  {r['ground_truth']}", f"verdict:   {'CORRECT' if r['is_correct'] else 'INCORRECT'}",
             f"why:       {r['explanation']}"]
    for err in r.get("errors") or []:
        lines.append(f"error:     [{err['class']}] {err['explanation']}")
    for warn in r.get("warnings") or []:
        lines.append(f"warning:   [{warn['class']}] {warn['explanation']}")
    return "\n".join(lines)


def main() -> None:
    global CHUNK, PROVIDER
    ap = argparse.ArgumentParser(description="Batch or single-case LLM judge for (question, predicted, ground_truth).")
    ap.add_argument("--in", dest="inp", help="a JSON file: a list of {id, question, predicted, ground_truth}")
    ap.add_argument("--out", help="where to write the batch results (JSON). Default for --in: <in file>.results.json")
    ap.add_argument("--question", help="single-case mode: the question text (needs --predicted and --ground-truth too)")
    ap.add_argument("--predicted", help="single-case mode: the answer being graded")
    ap.add_argument("--ground-truth", help="single-case mode: the correct answer to grade it against")
    ap.add_argument("--txt", help="single-case mode: also write the verdict here (default: output/judge_result.txt)")
    ap.add_argument("--chunk", type=int, default=CHUNK, help=f"cases per gateway call (default {CHUNK})")
    ap.add_argument("--provider", choices=sorted(GATEWAYS), default=PROVIDER,
                    help=f"which gateway to judge with (default {PROVIDER})")
    a = ap.parse_args()
    CHUNK = a.chunk
    PROVIDER = a.provider

    if a.question or a.predicted or a.ground_truth:
        missing = [n for n, v in (("--question", a.question), ("--predicted", a.predicted),
                                  ("--ground-truth", a.ground_truth)) if not v]
        if missing:
            ap.error(f"single-case mode needs {', '.join(missing)} too")
        if a.inp:
            ap.error("--in and --question are two different modes; use one or the other")
        case = {"id": "case-1", "question": a.question, "predicted": a.predicted, "ground_truth": a.ground_truth}
        result = judge_all([case])[0]
        text = format_result(result)
        print(text)
        txt_path = a.txt or "output/judge_result.txt"
        import os
        os.makedirs(os.path.dirname(txt_path) or ".", exist_ok=True)
        with open(txt_path, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        print(f"\nwrote {txt_path}")
        return

    if not a.inp:
        ap.error("give --in <cases.json> for batch mode, or --question/--predicted/--ground-truth for one case")
    out_path = a.out or a.inp.rsplit(".", 1)[0] + ".results.json"

    rows = json.loads(open(a.inp, encoding="utf-8").read())
    if not isinstance(rows, list):
        sys.exit(f"{a.inp}: expected a JSON list of cases, got {type(rows).__name__}")

    # Accept the common key spellings so an answers file from run_qna_eval.py, or a suite
    # written for another harness, can be judged without being reshaped first.
    cases, no_pred = [], []
    for i, r in enumerate(rows, 1):
        cid = str(r.get("id") or f"case-{i}")
        question = r.get("question") or r.get("test_query") or ""
        # NOTE: "answer" is deliberately NOT an alias for predicted -- in a questions file
        # (run_qna_eval.py --cases) "answer" means the EXPECTED answer, so accepting it here
        # would silently grade the ground truth against an empty ground truth.
        predicted = r.get("predicted") or r.get("prediction") or ""
        gold = (r.get("ground_truth") or r.get("gold_standard")
                or r.get("answer") or r.get("expected") or "")
        if not predicted:
            no_pred.append(cid)
            continue
        cases.append({"id": cid, "question": question, "predicted": predicted,
                      "ground_truth": gold})
    if no_pred:
        print(f"skipped {len(no_pred)} row(s) with no predicted answer: {no_pred[:5]}")
    if not cases:
        sys.exit(f"{a.inp}: no case has a predicted answer. This file looks like QUESTIONS, "
                 f"not graded answers -- judge.py grades answers that already exist. "
                 f"To ask the questions first, use: run_qna_eval.py --cases {a.inp}")
    print(f"judging {len(cases)} cases, {CHUNK} per call...")
    results = judge_all(cases)

    passed = sum(1 for r in results if r["is_correct"])
    print(f"\n{passed}/{len(results)} correct ({100 * passed / len(results):.1f}%)\n")
    for r in results:
        if not r["is_correct"]:
            print(f"[{r['id']}] FAIL  {r['question'][:70]}")
            print(f"  predicted: {str(r.get('predicted'))[:100]}")
            print(f"  expected:  {str(r.get('ground_truth'))[:100]}")
            print(f"  why:       {r['explanation'][:150]}")

    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
    print(f"\nwrote {out_path}")


if __name__ == "__main__":
    main()
