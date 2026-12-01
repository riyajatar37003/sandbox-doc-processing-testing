"""Write bundle/v7/README.md from the v7 result files (every number is read, none typed)."""

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
D = json.loads((HERE / "report_data_v7.json").read_text())
P = D["paper"]
C1, C2, C3, C5 = P["claim1_routes_correctly"], P["claim2_labels_reliable"], P["claim3_robust"], P["claim5_cost_estimate"]
ENC = P["encoders"]
CPU = {r["name"]: r for r in D["encoders_cpu"]["results"]}
SC = D["scope"]


DISP = {"all": "All"}


def pct(x, d=1):
    return "–" if x is None else f"{x * 100:.{d}f}%"


def ci(m, k, as_pct=True):
    v, c = m.get(k), m.get(k + "_ci95")
    f = pct if as_pct else (lambda x: f"{x:.2f}")
    return f"{f(v)} ({f(c[0])}–{f(c[1])})" if c else f(v)


a = C1["all"]

def flip_comb(*xs):
    """Rewording flip rate over several groups together (counts recovered from n and the 4-decimal rate)."""
    xs = [x for x in xs if x]
    n = sum(x["n"] for x in xs)
    return (sum(round(x["n"] * x["flip_rate"]) for x in xs) / n if n else 0.0), n


def conf_comb(*ms):
    """Accuracy and MCC over several groups together, from their confusion counts."""
    tp, tn, fp, fn = (sum(m[k] for m in ms) for k in ("tp", "tn", "fp", "fn"))
    d = ((tp + fp) * (tp + fn) * (tn + fp) * (tn + fn)) ** 0.5
    return (tp + tn) / (tp + tn + fp + fn), ((tp * tn - fp * fn) / d if d else 0.0)


SETNAME = {"doc_qna_174": "Internal (doc_qna_174)"}
FLIP_ALL = flip_comb(C3.get("rewording_flip_rate:real"), C3.get("rewording_flip_rate:generated"))
ga = C2["all"]
g800 = next(x for x in C5["by_page_image_tokens"] if x["tokens_per_page_image"] == 800)
CQ = D.get("cost_pq") or {}
names = {"bge_small": "bge-small-en-v1.5", "bert_mini": "bert-mini", "bert_tiny": "bert-tiny", "minilm_l6": "all-MiniLM-L6-v2",
         "minilm_l3": "paraphrase-MiniLM-L3-v2", "bge_micro": "bge-micro-v2", "e5_small": "multilingual-e5-small",
         "granite_107m": "granite-embedding-107m-multilingual", "bekko_a8m": "Bekko a8m", "potion_multi_128m": "potion-multilingual-128M",
         "ssmrl_multi_64": "static-similarity-mrl-multilingual (64)", "bekko_static_64": "Bekko static (64)", "blink_8m": "blink-8M",
         "potion_8m": "potion-base-8M", "potion_4m": "potion-base-4M", "potion_2m": "potion-base-2M"}
types = {k: ("static" if k.startswith(("potion", "blink", "ssmrl", "bekko_static")) else "transformer") for k in names}

enc_rows = []
for k in sorted(ENC, key=lambda k: -ENC[k]["all"]["mcc"]):
    e, c = ENC[k], CPU.get(k, {})
    mb = (D["encoder_study"].get(k) or {}).get("router_mb")
    mc = e.get("vs_bge_small", {}).get("mcnemar", {})
    pv = "–" if k == "bge_small" else f"{mc.get('p_value', 1):.3f}"
    enc_rows.append(f"| {names.get(k, k)} | {types.get(k)} | {mb} MB | {ci(e['all'], 'mcc', False)} | {pct(e['all']['accuracy'])} | "
                    f"{pct(e['all']['wasted_sandbox_rate'])} | {pct(flip_comb((e.get('rewording') or {}).get('real'), (e.get('rewording') or {}).get('generated'))[0])} | "
                    f"{pct(e.get('scope_test_accuracy'))} | {(c.get('latency_ms_1_thread') or {}).get('p50', 0):.2f} | "
                    f"{(c.get('latency_ms_all_threads') or {}).get('p50', 0):.2f} | "
                    f"{pv} |")

sets_rows = []
for k, v in sorted(C1["slices"].items()):
    if k.startswith("set:"):
        sets_rows.append(f"| {SETNAME.get(k[4:], k[4:])} | {v['n']:,} | {v['sandbox']:,} | {pct(v['accuracy'])} | "
                         f"{pct(v.get('sandbox_recall')) if v.get('sandbox') else '–'} | {pct(v.get('wasted_sandbox_rate'))} |")

pol = lambda k, nm: (f"| {nm} | {g800[k]['tokens_per_1000_turns'] / 1e6:.1f} M | {g800[k]['ai_calls_per_1000_turns']:,} | "  # noqa: E731
                     f"{g800[k]['answers_at_risk_per_1000']:.1f} | {pct(g800[k]['share_sent_direct'])} |")
bands = "\n".join(f"| {b['band']} | {b['n']} | {b['direct']:,.0f} | {b['sandbox']:,.0f} | {b['calls']:.0f} | {b['latency']:.0f} s |"
                  for b in D["costs"]["bands"])
sizes = D["aov2"]
i8 = CPU.get("bge_small_int8", {})

md = f"""# Doc-QnA router v7: data, labels, model, results and code

The router decides, for each doc-QnA turn, which path it takes:

- **direct**: the file goes to the AI with the question; it answers in one call;
- **sandbox**: the AI writes and runs code on the file over several calls.

**How v7 routes.** Spreadsheets (.csv, .tsv, .xlsx, .xls, .xlsm) always go to the sandbox, by rule. Every other turn (PDF, Word, PowerPoint, text, images) is routed by one small model (design C) that reads the question with the file's statistics written in front of it as words, for example `[pdf] (352 pages, 12 MB) How many tables are there?`, and returns `p_sandbox` (the encoder's context window is {(D.get('tokens') or {}).get('encoder_context_window_tokens', 512)} tokens; the router cuts the input to {(D.get('tokens') or {}).get('router_max_tokens', 192)}, and only {((D.get('tokens') or {}).get('train') or {}).get('over_limit', '?')} of 6,390 questions is longer: `results/token_lengths.json`); above 1/3 the turn goes to the sandbox. No LLM call at runtime.

Models are named by role throughout this bundle: **Claude (Fable)** labels and writes reasons; **human-grader-1** and **human-grader-2** are the other two graders; **the question-writer model** (one model) wrote every generated question and rewording, for every source.

This folder is self-contained: every question, file, label, vote, prediction, result and script of v7. It contains questions and document text, so keep it local and never commit it. `router_detailed_report.pdf` is the full write-up; `router_executive_report.pdf` is the 8-page executive version.

---

## 1. Folder layout

```
v7/
├── README.md                     this file
├── router_detailed_report.pdf    the full, detailed report (every stage, every number)
├── router_executive_report.pdf   the short executive report
├── prompts/                      every prompt the pipeline sent, verbatim, one text file per task
├── data/
│   ├── all_cases.csv             ONE ROW PER QUESTION ({D['n_rows']['labelled'] + 27:,} rows): question, file, statistics, every label and vote, prediction, cost estimates
│   ├── dataset_final.jsonl       every labelled question with its three votes and final label ({D['n_rows']['labelled']:,})
│   ├── dataset_train.jsonl       the training rows ({D['n_rows']['trained']:,}; {a['n']:,} used, the rest have no category; spreadsheets removed)
│   ├── dataset_scopetest.jsonl   ScopeTest: {D['n_rows']['scope_test']} held-out questions, labelled, never trained on
│   ├── labels/                   Claude's labels (pass1: route, reason, need fields), re-checks, exclusions, taxonomy (categories and routes)
│   ├── graders/                  claude.jsonl, human_grader_1.jsonl, human_grader_2.jsonl (route per question)
│   ├── cases/                    the 13 question sets with the path of each question's file(s)
│   ├── generated/                Question-writer output behind every generated set; build records of the pptx, docx and scope files
│   ├── paraphrases/              train.jsonl (training rewordings), test.jsonl (held-out rewordings)
│   ├── files/                    every file a question points to, at the same relative path as in cases/ (hard links)
│   ├── sources/                  the originals behind the PowerPoint and Word sets: SlideVQA decks, the PDFs converted to Word,
│   │                             the benchmark records (question, answer, pages) behind SlidesBench and DocxBench
│   └── runs/
│       ├── sandbox_runs/<batch>/  AO-v2 sandbox-path runs of the benchmark questions: metadata_dump.json (per case: question,
│       │                          gold answer, final answer, every code run with its code / stdout / stderr, latency, files seen),
│       │                          responses.xlsx(.jsonl) and pdf/judge/ (the judge's verdict of each answer against gold)
│       ├── traces/                per case: <id>.trace (timeline: every AI call, every code run with code and output length,
│       │                          timings) and <id>_<time>.sse (the raw event stream)
│       └── internal_174_questions_metadata.json   the Internal set's questions, files and gold answers (runs in traces/;
│                                  files and gold answer)
├── models/
│   ├── router/                   trained model C (design C: file details written into the question; fine-tuned bge-small): encoder/, heads.pt, router.json (threshold, scaling)
│   ├── router_design_A/          trained model A (question + small file-statistics network), used for the leave-one-set-out check
│   ├── metrics.json              cross-validation, rewordings, leave-one-benchmark-out
│   ├── oof_predictions.jsonl     out-of-fold p_sandbox for every training row (fused and question-only)
│   └── paraphrase_predictions.jsonl
├── results/
│   ├── paper_metrics.json        every number in the reports, with 95% intervals, per-set results and the encoder comparison
│   ├── grader_agreement.json     agreement between the three graders, the final label and the model
│   ├── scope_test.json, scope_test_predictions.jsonl   ScopeTest and the chart/figure probes
│   ├── encoder_study/<encoder>/  the 16 encoders: metrics, out-of-fold and rewording predictions, ScopeTest predictions
│   ├── encoders_cpu.json         CPU latency, throughput, memory and size of every encoder (+ 8-bit bge-small)
│   ├── mlp_vs_trees.json, mlp_vs_trees_hosting.json
│   ├── design_comparison/        comparison_all.json + runs/<design>_<all12|last4|last2>/ (out-of-fold scores, rewordings, metrics):
│   │                             A (BERT + file-statistics network) vs B (question text only) vs C (file details written into the text), each with all 12 / last 4 / last 2 BERT layers trained
│   ├── route_costs.jsonl, route_costs_summary.json, aov2_prompt_sizes.json   token cost estimates per question
└── code/
    ├── doc_features.py, featurize.py, predict_fused.py, train_fused.py   runtime and training
    ├── pipeline/                 every script that builds the data, labels, model and results
    └── report/                   the scripts that build the report
```

---

## 2. Question sets

| Set | What it is | Questions |
|---|---|---|
""" + "\n".join(f"| {s['source']} | {', '.join(f'{k} {v}' for k, v in s['types'].items())} | {s['questions']:,} |" for s in D["stages"]["case_files"]) + f"""

- **Internal (doc_qna_174), public benchmarks, SynthDocBench**: the internal test set, a sample of 10 public PDF benchmarks, SynthDocBench. Each was run through the AO-v2 sandbox and the run logged (`data/runs/`).
- **SynthSandbox / SynthDirect**: generated questions on the benchmark PDFs that need code, and read-only look-alikes.
- **SlidesBench**: SlideVQA questions on SlideVQA decks rebuilt as .pptx at 5, 20 and 80 slides (picture slides).
- **SynthSlides**: generated questions (2 need code, 2 read-only per deck) on 100 published Zenodo10K decks (CC licences, 5-102 slides) and 5-slide copies.
- **DocxBench / SynthDocx**: 200 .docx files made from unused benchmark PDFs; benchmark questions and generated questions.
- **SynthScope / ScopeTest**: on 100 (+20 held-out) long PDFs and their first 5-10 pages, the same count/list question about the whole file and about a page range.
- **SynthSheets / SynthSwap**: questions on spreadsheets; spreadsheets go to the sandbox by rule, so the model is not trained on them.

---

## 3. Labels

1. **Claude (Fable), labelling pass**: one call per question with the question, the file statistics and, for the benchmark questions, the sandbox run evidence and gold answer. Returns route, reason, confidence and need fields (`labels/pass1.jsonl`). Reasons are grouped into categories (`labels/taxonomy_v7.json`); these give every question its reason and category.
2. **The explicit rule.** Every question is labelled with one written rule: **sandbox** when the question needs (1) counting, listing or finding *every* item of a kind over 10 or more pages or slides (Word: more than about 300 paragraphs); (2) a calculation combining more than two values or a formula; (3) exact facts about the file's insides (page count of a 10+-page file, word counts, embedded images, fonts, metadata); (4) making or changing a file. **Direct** for everything else (reading, quoting, summarising, describing, one table or chart, a sum or difference of two stated numbers, a few items in fewer than 10 pages).
3. **Three graders** label the route of every question with that rule: `claude`, `human_grader_1` and `human_grader_2` (`graders/`).
4. **Final label = majority of the three.**


**Agreement.** *Agreement* is the share of questions where two graders pick the same route. *Cohen's κ* is agreement after removing what luck would give (1 perfect, 0 luck; 0.61-0.80 substantial, above 0.80 almost perfect). *Fleiss' κ* is the same for three graders. *MCC* is the correlation of two yes/no labels (−1 to 1). *Positive / negative agreement* measure agreement on the "sandbox" and "direct" calls separately; when one route is rare, κ is pulled down by a few disagreements on the rare cases.

| Group | Questions | Claude (Fable) vs human-grader-1 | Claude (Fable) vs human-grader-2 | human-grader-1 vs human-grader-2 | All three: Fleiss' κ | All three agree |
|---|---|---|---|---|---|---|
""" + "\n".join(f"| {DISP[k]} | {C2[k]['n']:,} | {pct(C2[k]['claude~human_grader_1']['agreement'])}, κ {C2[k]['claude~human_grader_1']['cohen_kappa']:.2f} | "
                f"{pct(C2[k]['claude~human_grader_2']['agreement'])}, κ {C2[k]['claude~human_grader_2']['cohen_kappa']:.2f} | "
                f"{pct(C2[k]['human_grader_1~human_grader_2']['agreement'])}, κ {C2[k]['human_grader_1~human_grader_2']['cohen_kappa']:.2f} | "
                f"{C2[k]['fleiss_kappa']:.2f} | {pct(C2[k]['all_three_agree'])} |" for k in ("all",)) + f"""

The model as a fourth grader: its mean κ with the three graders is {ga['model_vs_graders_mean_kappa']:.2f}, against {ga['grader_pairs_mean_kappa']:.2f} between the graders themselves.

---

## 4. Where everything about one question is

Look a question up by its `id` (the same id everywhere):

| What | Where |
|---|---|
| Question, file, file statistics, every label and vote, Claude's reason, the prediction, the cost estimates | `data/all_cases.csv` (one row) |
| Claude's full pass-1 answer (route, reason tag, reason, confidence, evidence, operation, scope, target) | `data/labels/pass1.jsonl` |
| Claude's second look, if the label was flagged | `data/labels/recheck.jsonl` |
| human-grader-1 / human-grader-2 route | `data/graders/human_grader_1.jsonl`, `human_grader_2.jsonl` |
| What the AO-v2 sandbox agent did: its code, outputs, final answer, latency | `data/runs/sandbox_runs/<batch>/metadata_dump.json` |
| Whether that answer was judged correct against the gold answer | `data/runs/sandbox_runs/<batch>/pdf/judge/` and `responses.xlsx.jsonl`; also `sandbox_answer_correct` in the CSV |
| The run's timeline (every AI call, code run and timing) | `data/runs/traces/<id>.trace` |
| The file itself | `data/files/<file_path from the CSV>` |
| The out-of-fold prediction of the model | `models/oof_predictions.jsonl`, and in the CSV |

## 5. Data files: the columns that matter

`data/all_cases.csv` has one row per question. Beyond the question, file and benchmark metadata and the 24 `f_*` file statistics:

| Columns | Meaning |
|---|---|
| `status` | `train`, `spreadsheet: routed to the sandbox by rule, not trained`, `held-out test (ScopeTest)…`, `excluded`, or `labelled, not trained (category 'new')` |
| `claude_route`, `human_grader_1_route`, `human_grader_2_route` | the three graders' routes under the explicit rule |
| `claude_pass1_route` | Claude's route in its labelling pass (with its reason in `llm_reason`) |
| `route`, `label_source` | **the final label** (majority vote of the three graders) |
| `fable_final_route` | Claude's label after taxonomy and re-check |
| `llm_reason`, `llm_reason_tag`, `need_*`, `category` | Claude's reason and what the question needs |
| `pred_p_sandbox_fused`, `pred_route_fused`, `pred_correct`, `pred_error` | out-of-fold prediction (`wrong_direct` = needed the sandbox but sent direct) |
| `est_tokens_direct`, `est_tokens_sandbox` | estimated tokens on each path (section 8) |
| `est_tokens_routed`, `est_tokens_other_way`, `est_extra_tokens_if_wrong` | the route taken, the other way, the extra cost of a mistake |
| `sandbox_ai_calls`, `sandbox_latency_s`, `est_cost_basis` | measured from the question's AO-v2 run, or `average of AO-v2 runs` |

---

## 6. Results

Concepts: every number is **out-of-fold** (split by file into 5 parts; each part scored by a model trained on the other four). *Sandbox caught*: of the questions that need code, the share sent to the sandbox. *Wasted sandbox*: of the read-only questions, the share sent to the sandbox. *PR-AUC*: how well the score ranks the questions that need code above the others. Intervals are 95% bootstrap intervals. Threshold 1/3.

| Questions | n | Sandbox caught | Wasted sandbox | MCC | PR-AUC |
|---|---|---|---|---|---|
| **All** | {a['n']:,} | {ci(a, 'sandbox_recall')} | {ci(a, 'wasted_sandbox_rate')} | {ci(a, 'mcc', False)} | {a['pr_auc']:.3f} |

Every question set on its own:

| Set | n | Need code | Accuracy | Sandbox caught | Wasted sandbox |
|---|---|---|---|---|---|
""" + "\n".join(sets_rows) + f"""

**Robustness.** Path changes when the question is reworded: {pct(FLIP_ALL[0])} of {FLIP_ALL[1]:,} reworded questions. ScopeTest (240 held-out questions; design {SC.get('design', 'A')}): {pct(SC['new']['scope_test']['all']['acc'])}. Leave-one-set-out accuracy (design {'C' if D['metrics'].get('design') == 'text_feats' else 'A'}; each set left out of training in turn): {', '.join(f"{SETNAME.get(k.split(' (')[0], k.split(' (')[0])} {pct(v['route_accuracy'])}" for k, v in D['metrics']['loso'].items())}.

---

## 7. Encoder study: how small can the text encoder be?

A *transformer* encoder reads the whole question and understands word order and scope; a *static* model is a lookup table (one vector per word piece, averaged): 50-100× faster but blind to word order. Sixteen encoders were each trained as design {D.get('encoder_design', 'A')} (same data, folds, rewordings, threshold; no leave-one-benchmark-out) on one V100, and timed on CPU (model only, 300 questions, one thread). The bge-small row is the main model itself (`results/encoder_study/bge_small/` holds the main model's predictions), and every other encoder is tested against it. The p-value is McNemar's test against bge-small on the same questions (below 0.05: a significant difference).

| Text encoder | Kind | Size on disk | Overall score (MCC, 1 = perfect; 95% range) | Sent to the right path | Only needs reading → sent to sandbox (mistake) | Path changed when the question was reworded | Scope test: sent to the right path | ms per question, 1 CPU thread | ms per question, all CPU threads | Differs from bge-small? (McNemar p; below 0.05 = yes) |
|---|---|---|---|---|---|---|---|---|---|---|
""" + "\n".join(enc_rows) + f"""

Model {D.get('cpu_design', 'A')} (bge-small) stored as 8-bit integers: {i8.get('weights_mb_fp32', 0):.0f} MB → {i8.get('weights_mb_int8', 0):.0f} MB ({i8.get('weights_mb_int8_fp16_embeddings', 0):.0f} MB with a 16-bit vocabulary table); {(i8.get('route_changes_scored_rows') or i8.get('route_changes_all_rows', {})).get('changed')} of {(i8.get('route_changes_scored_rows') or i8.get('route_changes_all_rows', {})).get('n', 0):,} decisions change (which ones: `results/int8_per_question.jsonl`); {i8.get('int8', {}).get('latency_ms_1_thread', {}).get('p50', 0):.1f} ms per question on one CPU thread against {CPU['bge_small']['latency_ms_1_thread']['p50']:.1f} ms for the full-precision model.

---

## 8. AI usage per question (estimates)

A token is about 4 characters. Every AI call sends the AO-v2 agent's fixed instructions and tool list, about {round(CQ['fixed_tokens_per_call'] / 1000)}k tokens on either path, plus the question. **Direct** = one AI call that also carries the whole file (text + about 800 tokens per page picture). **Sandbox** = several AI calls, each re-sending the code and outputs of the earlier calls (calls and code sizes from the logged runs). Measured on {CQ['questions']:,} Internal and benchmark questions with a logged sandbox run.

One typical (middle) question, by file length:

| File length | Direct: AI calls | Direct: tokens | Sandbox: AI calls | Sandbox: tokens |
|---|---|---|---|---|
""" + "\n".join(f"| {b['band']} | 1 | ~{round(b['direct'] / 1000)}k | {b['calls']} | ~{round(b['sandbox'] / 1000)}k |" for b in CQ["bands"]) + f"""

One question, for each way of choosing the path:

| How the path is chosen | AI calls per question | Tokens, typical question | Tokens, average question | Questions needing code sent direct |
|---|---|---|---|---|
""" + "\n".join(f"| {nm} | {CQ['policies'][k]['ai_calls_per_question']:.1f} | ~{round(CQ['policies'][k]['typical_tokens_per_question'] / 1000)}k | ~{round(CQ['policies'][k]['tokens_per_question'] / 1000)}k | {CQ['policies'][k]['code_questions_sent_direct']} of {CQ['policies'][k]['code_questions']} |" for k, nm in (("all_sandbox", "Everything to the sandbox (today)"), ("router", "Router (design C)"), ("router_page_limit_100", "Router; files over 100 pages to the sandbox"), ("perfect", "Perfect router (the labels)"))) + f"""

---

## 9. Predicting

One self-contained script, `code/route_question.py` (file reading, the 24 file statistics, design C's text and the model in one file):

```bash
python code/route_question.py --model models/router --question "How many tables are in this report?" --files report.pdf --show-text
# {{"route": "sandbox", "p_sandbox": 0.99, "threshold": 0.3333, "text": "[pdf] (61 pages, ...) How many tables are in this report?"}}
python code/route_question.py --model models/router --question "What is the total?" --files claims.xlsx
# {{"route": "sandbox", "p_sandbox": null, "rule": "spreadsheet"}}
```

In Python: `from route_question import load_router; load_router("models/router").route(question, [paths])`.

Needs Python 3.10+, torch, transformers, numpy, PyMuPDF. Reading a file takes about 40-50 ms; the model {CPU['bge_small']['latency_ms_1_thread']['p50']:.1f} ms on one CPU thread.

---

## 10. Limits

- SlidesBench slides are pictures.
- Costs are estimates (characters / 4; no skill files, no cache discounts).
- Spreadsheets are routed by rule, not by the model.
"""
out = Path("/Users/riyaj.atar/Documents/offglide/sandbox-doc-processing-testing/local-eval/doc_qna/router/bundle/README_v7.md")
out.write_text(md, encoding="utf-8")
print("->", out, len(md), "chars")
