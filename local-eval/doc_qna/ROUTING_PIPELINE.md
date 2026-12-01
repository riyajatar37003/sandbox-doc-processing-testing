# Sandbox vs Direct Routing Classifier: Plan

## Goal

For each doc-QnA turn with an attachment, decide from the user's question and the file(s) whether the turn needs the **sandbox** or can go **direct**.

- **Sandbox:** the agent writes and runs code against the file.
- **Direct:** the raw file goes to the model, which answers without code.

The classifier must be:

- small and fast: CPU, about 15 ms, under 50 MB;

## Pipeline

```mermaid
flowchart LR
    A[Cases<br/>file + question + gold] --> B[Run each case<br/>sandbox path and direct path]
    B --> C[Capture<br/>query, sandbox code/output,<br/>direct-call answer, file metadata]
    C --> D[Claude judge<br/>answer vs gold]
    C --> E[Claude labeller<br/>route + reason]
    E --> F[Reason taxonomy<br/>versioned]
    D --> G[Train classifier<br/>SetFit + small tree]
    F --> G
    G --> H[Evaluate vs baselines]
```

## 1. Data capture

Every case is run through the local stack. Each case is recorded in the run's `metadata_dump.json`:

| Captured | Details |
|---|---|
| Question, gold answer, final answer, latency | per case |
| Sandbox runs | code, description, stdout, stderr, exit code, duration |
| Direct call | files sent, answer or error, latency |
| Attachment events | name, type, size, how the file was loaded |
| File features | from `doc_features.py`; see the table below |
| AO-v2 attachment classifier verdict | logged for reference only |

 **Local eval only:** it logs user questions and sandbox code.

### File features (same code in the harness and in AO-v2)

`doc_features.py` uses only PyMuPDF 1.24.14 (already an AO-v2 dependency) and the Python standard library, and runs on Python 3.9+. The harness uses it to build the dataset, and AO-v2 can import the same file to compute identical features at routing time.

| Level | Needs | Features |
|---|---|---|
| **1** | nothing: AO-v2's attachment cache has it before any load | name, extension, file family, mime type, size in bytes, number of files |
| **2** | the file bytes | **PDF:** pages, text chars and images on 8 evenly spaced pages, text-layer ratio, image-page ratio, estimated total text, encrypted, form. **xlsx:** sheets, rows × cols per sheet, formula cells, charts, pivots. **docx:** paragraphs, tables, text chars, media, charts. **pptx:** slides, text chars, tables, charts, media. **csv/tsv:** rows, cols, header. **images:** width, height, megapixels. **Legacy .doc/.xls/.ppt:** level 1 only |

The classifier is trained twice: with level 1 only, and with levels 1 + 2. If level 2 adds little, production uses level 1 only, with no file fetch. If it adds a lot, AO-v2 fetches the file before routing; PDF cost is fixed at about 10 ms whatever the page count.


## 3. Judge

Every answer is scored against the gold answer by **Claude Fable (`claude-fable-5-1`)**  using the existing judge prompt `prompts/judge_prompt.md`.

## 4. Labelling

The label is the **reason** a case needs the sandbox or not. Reasons are not fixed in advance: the categories come from the data and grow with it.

1. **Open labels**, one Claude call per case. Claude gets the question, the file metadata, the sandbox code and output, the direct answer, and the judge verdicts. It returns a route (direct/sandbox), a `reason_tag` it chooses itself (for example `count_rows_large_csv`, `single_fact_lookup`), a one-line reason and a confidence.
2. **Taxonomy**, one Claude call over all cases. Claude merges similar tags into categories and decides how many there are, each with a definition, a route and examples. The team reviews the result, and it becomes `taxonomy_v1.json`.
3. **Final labels**, one call per case against the fixed `v1` categories. A case that fits none is marked `new`.
4. **New data** goes through pass 1, then pass 2 on the `new` cases. New categories become `v2`, and only the affected cases are relabelled. Free-text reasons are kept so the taxonomy can always be rebuilt.

**Outputs:** `labels.jsonl` (question, file features, route, category, reason) and `taxonomy_vN.json`.

**Checks:**
- Labels are cross-checked against what the sandbox code did and against the direct-path results.

## 5. Classifier

- **Question model:** a SetFit fine-tune of `bge-small-en-v1.5` (33M parameters; 135 MB as full-precision weights, so it gets a quantised ONNX export before shipping to meet the size budget). Use `multilingual-e5-small` if non-English questions matter. Input is the file type plus the question. Output is the reason category, which maps to a route.
- **Combiner:** a small gradient-boosted tree on the category scores plus file features (size, pages, rows, text-layer ratio, image pages). It captures size-dependent cases, for example "list everything" being fine on 2 pages but not on 300.
- **Decision threshold:** set from the error-cost ratio. A wrong direct costs about 2× a wasted sandbox run.
- **Train/test split:** by file, so no file appears in both.
- **Metrics:**
  - route accuracy;
  - share of turns sent direct;
  - wrong-direct rate (target ≤ 2%);
  - per-category accuracy, latency and model size.
- **Baselines:** always-sandbox (today) and the rule-based `sandbox_gate.py`.
- Categories with fewer than about 8 cases are merged or held as "other" until more data arrives.

## 6. Next steps

1. Finish the sandbox-path capture for all 750+ cases.
2. Run the same  cases on the direct path.
3. Judge both paths with Claude and compare accuracy.
4. Claude labelling, passes 1–3, then team review of `taxonomy_v1`.
5. Train the classifier and evaluate it against the baselines.

