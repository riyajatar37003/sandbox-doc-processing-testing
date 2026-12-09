# Deck Eval

Scores a generated `.pptx` and writes every metric to one JSON: layout defects, an
ACCEPT/REJECT verdict, editability level, visual aesthetics, narrative coherence, and
(optionally) how much of the source document survived into the deck.

---

## 1. Setup

### 1.1 System dependency — LibreOffice

Needed to render slides to images (aesthetics + background detection). Check:

```bash
which soffice            # e.g. /usr/local/bin/soffice
```

If missing: `brew install --cask libreoffice`. Without it, run with `--skip-aesthetics`.

### 1.2 Python environment

Python 3.10+:

```bash
cd deck_eval_pipeline
python3.10 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### 1.3 Optional — PaddleOCR (for a real `usability` score)

`usability` (text/background contrast) needs PP-DocLayout to locate text regions.
**Without it the metric silently falls back to a coarse grid estimate** — on the sample
deck that was `1.22` vs `15.87` with real detection, so the two are not comparable.

```bash
.venv/bin/pip install paddlepaddle paddleocr      # ~1GB
```

The 124 MB weights are already vendored at `models/PP-DocLayout_plus-L/`, so nothing is
downloaded at runtime. Override with `PPTX_EVAL_LAYOUT_MODEL_DIR=/path/to/weights`.
Every run records which path was used in `aesthetics._paddleocr_used`.

### 1.4 LLM access (coherence + content fidelity only)

Both branches call an internal gateway, so **VPN / internal network is required**.
Providers are defined in `deck_eval/core/llm_switch.py`:

| `--provider` | Model |
|---|---|
| `claude` (default) | claude-fable-5-1 |
| `openai` | gpt-5.4 |
| `gemini_flash` | gemini-3.5-flash |

Smoke-test the gateway before a long run:

```bash
.venv/bin/python -c "
import deck_eval.core.llm_switch as sw
print(sw.complete('Reply with the single word OK.', provider='claude'))"
```

Skip this section entirely if you only need the layout metrics and the verdict — those
use no LLM.

---

## 2. Running it

**TL;DR — pick your command:**

| I want… | Command |
|---|---|
| **structural metrics only** | `--only structural` |
| structural + ACCEPT/REJECT verdict | `--only structural,gate` |
| editability level only | `--only pei` |
| aesthetics only | `--only aesthetics --paddleocr` |
| coherence only | `--only coherence` |
| content fidelity only | `--only content --source-pdf src.pdf` |
| **everything** | no `--only` + `--source-pdf src.pdf --paddleocr` |

Full form of each is below.

### 2.1 Structural metrics only

Layout defects per slide. No LLM, no network, no LibreOffice. ~1 s.

```bash
.venv/bin/python run_deck_eval.py \
  --pptx /path/to/deck.pptx \
  --only structural \
  -o metrics.json
```

Output key: `structural` (text_overflow, element_overflow, overlap, margin, text_density,
alignment, editability, color_contrast, font_consistency, empty_placeholder, word_count,
plus the chart/table integrity checks, each with a `details.per_slide_*` array).

### 2.2 Structural + the ACCEPT/REJECT verdict

The gate reads the structural numbers, so ask for both. Still no LLM, no rendering.

```bash
.venv/bin/python run_deck_eval.py \
  --pptx /path/to/deck.pptx \
  --only structural,gate \
  -o metrics.json
```

Output keys: `structural`, `gate`, `verdict`. This is the fastest useful check —
"is the layout broken, yes or no, and where".

### 2.3 Editability (PEI) only

```bash
.venv/bin/python run_deck_eval.py --pptx deck.pptx --only pei -o metrics.json
```

Output key: `editability_pei`.

### 2.4 Aesthetics only

Renders the slides with LibreOffice first (~40 s).

```bash
.venv/bin/python run_deck_eval.py \
  --pptx /path/to/deck.pptx \
  --only aesthetics --paddleocr \
  -o metrics.json
```

Drop `--paddleocr` if you skipped §1.3 — but then `usability` is a grid estimate, not a
real measurement. Output key: `aesthetics`.

### 2.5 Coherence only (needs VPN)

```bash
.venv/bin/python run_deck_eval.py \
  --pptx /path/to/deck.pptx \
  --only coherence --provider claude \
  -o metrics.json
```

Add `--coherence-vlm` to judge from the rendered slide images instead of the text outline
(slower, closer to the paper's method). Output key: `coherence`.

### 2.6 Content fidelity only (needs VPN + the source document)

`--source-pdf` is the document the deck was generated **from**:

```bash
.venv/bin/python run_deck_eval.py \
  --pptx /path/to/deck.pptx \
  --only content \
  --source-pdf /path/to/source_report.pdf \
  --provider claude \
  --work-dir runs/deck1 \
  -o metrics.json
```

**This is the slow stage** — it drafts facts from *every* source page, verifies them,
builds a 10-question quiz, answers it from the slides alone, then scores. Budget ~15 s per
source page: ~3 min for 10 pages, ~50 min for 200. Trim the source for a quick check.
`--work-dir` keeps `keypoints.json`, `quiz_bank.json`, `answers.json`, `score.json` so you
can see which questions were missed. Output key: `content_fidelity`.

### 2.7 Everything (all six branches)

```bash
.venv/bin/python run_deck_eval.py \
  --pptx /path/to/deck.pptx \
  --source-pdf /path/to/source_report.pdf \
  --provider claude \
  --paddleocr \
  --work-dir runs/deck1 \
  -o runs/deck1/metrics.json
```

Omit `--source-pdf` and you get all branches except `content_fidelity`.

### 2.8 Combining branches

`--only` takes a comma-separated list. Branch names: `structural`, `gate`, `pei`,
`aesthetics`, `coherence`, `content`.

```bash
--only structural,gate,pei      # everything needing no LLM and no rendering
--only aesthetics,coherence     # the two "how does it look/read" branches
```

`gate` implies `structural`. An unknown name, or `--only content` without `--source-pdf`,
fails immediately with a clear message. Every output records what actually ran in
`branches_run`.

`--skip-aesthetics` still works as shorthand for "all branches except aesthetics".

### 2.9 Batch

```bash
.venv/bin/python run_deck_eval.py --pptx /path/to/decks/ --out-dir results/
```

One `<deck>.json` per deck. `--only` applies to the whole batch.

---

## 2b. Which branch needs what

| Branch | LibreOffice | PaddleOCR | LLM + VPN | `--source-pdf` | Time | Output key |
|---|---|---|---|---|---|---|
| `structural` | – | – | – | – | ~1 s | `structural` |
| `gate` | – | – | – | – | instant | `gate`, `verdict` |
| `pei` | – | – | – | – | ~1 s | `editability_pei` |
| `aesthetics` | **yes** | optional¹ | – | – | ~40 s + ~30 s | `aesthetics` |
| `coherence` | only with `--coherence-vlm` | – | **yes** | – | ~5 s | `coherence` |
| `content` | – | – | **yes** | **yes** | ~15 s/source page | `content_fidelity` |

¹ Without PaddleOCR, `usability` silently degrades to a grid estimate (`1.22` vs `15.87`
on the sample deck). Check `aesthetics._paddleocr_used` in the output.

## 2c. Selecting one individual metric (advanced)

`--only` works at branch level. For a single metric (e.g. just `text_overflow`), use the
underlying CLI, which takes `--metrics`:

```bash
PYTHONPATH=. .venv/bin/python -m deck_eval.metrics.eval_ppt --metrics-list
PYTHONPATH=. .venv/bin/python -m deck_eval.metrics.eval_ppt \
  --pptx deck.pptx --metrics text_overflow,overlap,margin
```

Valid names: `success, element_overflow, text_overflow, overlap, margin, word_count,
font_consistency, color_contrast, editability, text_density, alignment, empty_placeholder,
chart_series_undistinguished, chart_missing_legend, chart_single_datapoint,
table_cell_overflow, table_row_height_imbalance, pei, harmony, engagement, usability,
visual_rhythm, whitespace, coherence`.

Caveat: `eval_ppt.py` does **not** write the ACCEPT/REJECT verdict — only
`run_deck_eval.py` does. For a verdict use `--only structural,gate`.

---

## 3. What each stage measures

| # | Stage | Measures | Needs | JSON key |
|---|---|---|---|---|
| 1 | **Structural** | Per-slide layout defects: text overflow, element past slide edge, shape overlap (IoU), margin/safe-zone, WCAG contrast, text density, alignment, editability, font count, empty placeholders, chart integrity (legend, colours, single datapoint), table cell clipping | python-pptx only | `structural` |
| 2 | **Gate** | **ACCEPT / REJECT + per-slide reason.** Any HARD rule broken → REJECT | nothing (reads stage 1) | `gate`, `verdict` |
| 3 | **Editability (PEI)** | Level 1–5: text editable → shapes separable → grouped/structured → native charts → animation | python-pptx | `editability_pei` |
| 4 | **Aesthetics** | On rendered images, no LLM: harmony (do colours agree), engagement (colourful vs drab), usability (text/background contrast), visual_rhythm (does density vary slide to slide), whitespace (% empty, ideal 15–30%) | LibreOffice (+PaddleOCR) | `aesthetics` |
| 5 | **Coherence** | LLM judge, 0–10 each: logical_flow (does the narrative build) + cognitive_rhythm (does density rise and fall, giving the audience recovery) | LLM | `coherence` |
| 6 | **Content fidelity** | Quiz built from the **source PDF**, answered from the **slides only**. accuracy = fraction of source facts recoverable from the deck | LLM + `--source-pdf` | `content_fidelity` |

---

## 4. Reading the output

```json
{
  "verdict": "ACCEPT",
  "gate": { "verdict": "ACCEPT", "n_slides": 8, "n_bad_slides": 0,
            "reasons": [], "warnings": [], "_rule_based": true },
  "structural": { "text_overflow": 0.0, "overlap": 0.0, "...": "...",
                  "details": { "per_slide_text_overflow": [...] } },
  "editability_pei": { "level": 3, "level_name": "Structural" },
  "aesthetics": { "usability": {"score": 15.87}, "whitespace": {"score": 0.0},
                  "_paddleocr_used": true },
  "coherence": { "logical_flow": 7, "cognitive_rhythm": 5, "score": 0.6 },
  "content_fidelity": { "accuracy": 0.8, "not_in_slides": 1, "wrong": 0 }
}
```

- **Defect rates** (`text_overflow`, `overlap`, `margin`, …): **0.0 is good**.
- **Pass rates** (`alignment`, `color_contrast`, `editability`): **1.0 is good**.
- `null` chart/table metrics = the deck has no charts/tables; the check did not apply.
- `contrast_runs_checked: 0` means contrast was **never actually tested** (theme-level
  colours), so `color_contrast: 1.0` is an empty pass, not evidence.
- **Content fidelity**: `accuracy` + `not_in_slides` (fact absent from the deck) + `wrong`
  (present but misread). A low score on a short deck summarising a long report is
  expected — the quiz is drawn from the whole source.
- **Aesthetics saturate on uniform decks.** Identical background on every slide pushes
  harmony and visual_rhythm to their ceilings, so a high `total_score` can mean
  "monotonous", not "beautiful". `whitespace` stays meaningful.
- **Coherence judges disagree** by ~0.2 on the same deck (claude 0.60, gpt-5.4 0.70,
  gemini_flash 0.80), and vary slightly between runs. Fix one judge per comparison and
  record which — `judge_model` is in every output.

---

## 5. The verdict is rule-based — no model

`deck_eval/gate/slide_gate.py` → `gate_from_details()` imports no LLM client, no
`requests`, no `joblib`. It compares measured geometry against absolute thresholds in
`deck_eval/core/config.py` and ends with
`verdict = "reject" if all_reasons else "accept"`. Same deck in → same verdict out.

**HARD (→ REJECT):** text overflow · element past edge · overlap IoU > 0.08 ·
margin < 0.25 in · contrast < 4.5:1 · density > 45% · multi-series chart without legend ·
undistinguished chart colours · table cell clipped.

**WARN (never rejects):** > 2 font families · single-datapoint chart · same-colour categories.

Only **coherence** and **content fidelity** use an LLM.

---

## 6. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `ModuleNotFoundError: openpyxl` | Pre-fix repos miss it; it is in this `requirements.txt` |
| `usability` identical with and without `--paddleocr` | The boxes-dropped bug (fixed here, §7.4). Confirm `aesthetics._paddleocr_used: true` |
| `[layout_detection] no local weights found` | `models/PP-DocLayout_plus-L/` missing → it will download instead; set `PPTX_EVAL_LAYOUT_MODEL_DIR` |
| LLM call fails / SSL error | VPN down. These gateways are internal and TLS verification is off by design |
| Content fidelity runs forever | Normal on a large source — ~15 s per source page. Trim the PDF |
| `rendered 0 slides` | `soffice` not on PATH |

---

## 7. Fixes vs upstream `EvalPPTXGeneration`

All back-ported upstream (commit `a07ed5f`).

1. **`core/llm_client.py`** — added `extract_json_list()`. Four content-eval sites tested
   `raw.strip().startswith("[")`, which misses Claude's ```` ```json ```` fence → stage 3
   crashed with `Extra data`.
2. **`content_eval/answer_quiz.py`** — added an explicit **"N) not in slides"** option.
   The upstream prompt said "make your best inference" with no way to abstain, so the
   model answered from world knowledge: a deck mentioning none of the quiz facts scored
   **10/10**, with 9 answers whose own reasoning read "Not in slides". Also removed the
   silent `selected_answer` default of `"A"` (a garbled answer had a 1-in-4 chance of
   scoring correct).
3. **`content_eval/score_quiz.py`** — reports `not_in_slides` and `wrong` separately.
4. **`metrics/aesthetics.py`** — `layout_boxes` was accepted and **silently dropped**. The
   docstring claimed the released calculator runs PP-DocLayout itself; it does not.
   `FigureGroundContrast._load_detection_boxes()` reads a sibling
   `../detection/<stem>.json`, else falls back to a grid estimate — so `--paddleocr` paid
   the ~1 GB install and detection cost, then threw the boxes away.
   **Effect: usability `1.22` → `15.87`.**
5. **`metrics/layout_detection.py`** — vendored weights, resolved from
   `PPTX_EVAL_LAYOUT_MODEL_DIR` → `models/PP-DocLayout_plus-L` → paddleocr download.
   Verified by moving `~/.paddlex` aside: identical boxes, no network.
6. **`requirements.txt` / `pyproject.toml`** — added `openpyxl`.
7. **`core/llm_switch.py`** (new) — switch judge with one call.

---

## 8. Not included

`generation/`, `perturbation/`, dataset tooling, and the optional trained classifier
(`inference/predict.py` + `accept_reject_model.joblib`, which outputs a probability
instead of the rule verdict).

`extraction/` **is** included — `python -m deck_eval.extraction.batch_extract
--source-dir <pdfs>/ --out-dir <out>/ --extract-backend layout` builds proper source
packages (layout model finds regions → PyMuPDF reads text, VLM reads cropped
charts/tables). `run_deck_eval.py --source-pdf` uses a simpler **text-only** path, so
chart/table-modality questions are not generated and chart fidelity is not measured. Use
`batch_extract` + `deck_eval.content_eval.batch_content_eval` for that.
