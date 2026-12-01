# Router plan: match what the question needs to what the file contains

Goal: decide per doc-QnA turn whether it goes **direct** (raw file to the model, no code) or to the
**sandbox** (the model runs code), from what the question asks for and what the file holds. File size is
not a label any more: it becomes a separate rule in tokens (section 4).

Why: the first router (`models/combined/`) learned the placeholder size rule from the labelling prompt.
169 of its 190 sandbox labels were "file over 100 pages or 30 MB", and its top splits were
`pdf_pages_max <= 105.5` and `size_mb_total <= 28.24`.

## 1. What the question needs (question -> need)

A small text model (SetFit on `BAAI/bge-small-en-v1.5`, one head per field) reads the question alone at
runtime and predicts:

| Field | Values |
|---|---|
| evidence | one or more of text, table, chart, figure, image, form (checkboxes, handwriting, filled fields), layout (structure, headings, order), metadata (file properties, formatting, embedded objects), none |
| operation | lookup, few_values_arithmetic, aggregate_many, count_many, distinct_values, summarise_explain, produce_or_modify_file, other |
| scope | single_location (one page, table, figure or passage), few_pages, whole_document |
| target | the place the question names, copied from it ("Figure 18", "page 5", "Table 3", a sheet or section name), or empty |

**Labels.** Fable's pass-1 call returns these four fields together with route and reason, one call per
case: `labeler.py all --no-size-rule --need-fields`. The cases of the 174-case run are labelled from the
question, files and gold answer, because that run's outputs were lost.

**Check.** The pdfbench cases carry the source benchmark's `answer_source_types` and `answer_pages`, which
are independent of the LLM. Fable's evidence labels are measured against them.

## 2. What the file contains (file -> content profile)

Computed by code from the file, with no LLM.

**Already extracted** (`doc_features.py`, `featurize.py`): pages, MB, text-layer ratio, image-only page
ratio, estimated text characters, sheet count, sheet rows and formula cells, slides, paragraphs, docx
tables, image megapixels.

**To add:**

- PDF, per page:
  - text characters;
  - image-only flag;
  - embedded image count;
  - vector drawing count (a proxy for charts);
  - detected tables;
  - caption counts ("Figure N", "Fig. N", "Table N", "Chart").
- PDF, per file: totals, the per-page average, and the share of pages with each item above.
- Office:
  - xlsx: charts and images per sheet;
  - pptx: charts, pictures and tables per slide;
  - docx: charts, pictures and tables.

## 3. Match the question to the file

- Search the question against each page's text (BM25) and keep the top pages.
- **Best-page features:** text characters, image-only or not, and whether the page has a table or a
  figure or chart caption.
- **Explicit target:** whether the target named in the question (for example "Figure 18") exists in the
  file, and on which page.
- **Spread:** how many pages match above a threshold. A wide spread signals that the question needs the
  whole document.
- **Need x content interactions**, for example:
  - needs a chart, and the matched page is image-only;
  - count_many, and the sheet has 30,000 rows;
  - whole_document, and the file has 400 pages;
  - evidence is a table, and the matched page has a table.

**Check.** The page match is scored against the benchmark's `answer_pages` (hit@1, hit@3).

## 4. Router

1. **Size rule first (code, no model):** if the estimated direct tokens exceed the direct path's token
   budget, route to the sandbox. The budget comes from the direct model's context window, which is not
   given yet.
2. **Otherwise** a GBT or tree takes the need scores, the content profile and the match features, and
   outputs `p_sandbox`. The route is sandbox when `p_sandbox > 1/3`.

There is no LLM at runtime.

## 5. Token estimates

The run outputs do not record token usage on either path, so both numbers are estimates and both are
**floors**. They use chars / 4 ≈ tokens.

Symbols:

| Symbol | Meaning |
|---|---|
| q | question characters |
| F | file text-layer characters (`f_est_text_chars_total`) |
| a | final answer characters (the sandbox answer, used as a stand-in for direct) |
| n | sandbox runs in the case |
| c_i, o_i | code and output (stdout + stderr) of run i |
| T | LLM turns = n + 1 |
| S | the agent's fixed prompt per turn (system prompt, skills, tool definitions); unknown, not counted |
| P | tokens per page image on the direct path; depends on the model, not counted |

```
direct  ≈ (q + F + a) / 4                                    + P x pages
sandbox ≈ (T*q + Σ_i (T - i)(c_i + o_i) + Σ_i c_i + a) / 4   + T x S
```

- **Why (T - i):** every turn re-sends the conversation so far. Run i's code and output are therefore
  sent again in turns i+1 to T, which is T - i times.
- **Limits:**
  - The sandbox floor leaves out the agent's fixed prompt, which is paid on every turn.
  - The direct floor leaves out page images. For scanned pages F is about 0, so the direct floor misses
    almost all of the real cost.
- **In the CSV:** `all_cases.csv` has the columns `est_direct_tokens`, `est_sandbox_tokens_floor` and
  `sandbox_llm_turns`.

Current estimates over 864 pdfbench cases with a sandbox run:

| Pages | Cases | Direct, median | Sandbox floor, median | Cases where sandbox floor < direct |
|---|---|---|---|---|
| 1-10 | 255 | 1.1k | 3.1k | 81 |
| 11-60 | 326 | 15k | 7.4k | 234 |
| 61-300 | 214 | 73k | 12k | 167 |
| 301+ | 69 | 326k | 25k | 66 |

**For real numbers we need either:**

- S (the size of the AO-v2 agent's fixed prompt) and P (the direct model's cost per page image); or
- per-call usage from the gateway or AO logs, or the harness recording usage on the next runs.

## 6. Evaluation

- **Route:** 5-fold GroupKFold by file. Measures are accuracy, share sent direct, wrong-direct (target
  ≤ 2%) and wasted sandbox. Baselines are always-sandbox and `sandbox_gate.py`.
- **Need heads:** evidence against the benchmark's `answer_source_types`; operation and scope against
  the LLM labels.
- **Page match:** hit@1 and hit@3 against `answer_pages`.
- **Ablation:** question only, file only, both, and both plus match features.
- **Tokens:** estimated tokens saved compared with always-sandbox, for given values of S and P.

## 7. Steps

| Step | Status |
|---|---|
| Relabel all 1,021 cases with no size rule and with need fields -> `data/combined_v3/` | running (started 2026-11-20 23:41, about 80 min), then training -> `models/combined_v3/` (about 70 min) |
| Token estimates in the CSV | done (formulas above) |
| Content profile features (section 2) | next |
| Question-to-page matching (section 3) | after the features |
| Need heads, router training and ablation (sections 1, 4, 6) | after the matching |
| Size rule in tokens | waits for the direct model's limits |

## Open inputs

- **Direct path:** the model it uses, that model's context window, and its cost per page image (P).
- **Sandbox path:** the size of the AO-v2 agent's fixed prompt (S), or per-call usage logs.
