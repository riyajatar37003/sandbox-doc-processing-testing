# Commands — how to run each metric

Copy-paste reference. Run everything from the `deck_eval_pipeline/` directory.
Setup and what the metrics mean: see `README.md`.

```bash
cd deck_eval_pipeline
PY=.venv/bin/python
DECK=/path/to/deck.pptx
SRC=/path/to/source_report.pdf      # only needed for content fidelity
```

---

## Quick pick

| I want… | Command |
|---|---|
| structural metrics only | `$PY run_deck_eval.py --pptx $DECK --only structural -o out.json` |
| structural + ACCEPT/REJECT | `$PY run_deck_eval.py --pptx $DECK --only structural,gate -o out.json` |
| editability (PEI) only | `$PY run_deck_eval.py --pptx $DECK --only pei -o out.json` |
| aesthetics only | `$PY run_deck_eval.py --pptx $DECK --only aesthetics --paddleocr -o out.json` |
| coherence only | `$PY run_deck_eval.py --pptx $DECK --only coherence --provider claude -o out.json` |
| content fidelity only | `$PY run_deck_eval.py --pptx $DECK --only content --source-pdf $SRC --provider claude -o out.json` |
| **everything** | `$PY run_deck_eval.py --pptx $DECK --source-pdf $SRC --provider claude --paddleocr -o out.json` |

---

## 1. Structural metrics only

No LLM · no network · no LibreOffice · ~1 s (plus ~30 s process start)

```bash
$PY run_deck_eval.py \
  --pptx $DECK \
  --only structural \
  -o metrics_structural.json
```

Returns key `structural`:
`text_overflow, element_overflow, overlap, margin, text_density, alignment, editability,
color_contrast, font_consistency, empty_placeholder, word_count, success` plus the
chart/table checks (`chart_series_undistinguished, chart_missing_legend,
chart_single_datapoint, table_cell_overflow, table_row_height_imbalance`).
Per-slide arrays are under `structural.details.per_slide_*`.

---

## 2. Structural + ACCEPT/REJECT verdict

No LLM · no network · no LibreOffice · fastest useful check

```bash
$PY run_deck_eval.py \
  --pptx $DECK \
  --only structural,gate \
  -o metrics_gate.json
```

Returns `structural`, `gate`, `verdict`. `gate` implies `structural` (it reads those
numbers), so always ask for both.

Verdict only, printed to the terminal:

```bash
PYTHONPATH=. $PY -m deck_eval.inference.predict_quality $DECK
PYTHONPATH=. $PY -m deck_eval.inference.predict_quality $DECK --json -o verdict.json
```

---

## 3. Editability (PEI) only

No LLM · no network · no LibreOffice

```bash
$PY run_deck_eval.py --pptx $DECK --only pei -o metrics_pei.json
```

Returns `editability_pei` (level 1–5 + which gate failed).

---

## 4. Aesthetics only

Needs LibreOffice · PaddleOCR optional but recommended · ~40 s render + ~30 s

```bash
$PY run_deck_eval.py \
  --pptx $DECK \
  --only aesthetics \
  --paddleocr \
  -o metrics_aesthetics.json
```

Without PaddleOCR installed, drop `--paddleocr` — but `usability` then falls back to a
grid estimate (`1.22` vs `15.87` on the sample deck). Confirm which ran:

```bash
python3 -c "import json;print(json.load(open('metrics_aesthetics.json'))['aesthetics']['_paddleocr_used'])"
```

Returns `aesthetics` (harmony, engagement, usability, visual_rhythm, whitespace, total_score).

---

## 5. Coherence only

Needs VPN · ~5 s

```bash
$PY run_deck_eval.py \
  --pptx $DECK \
  --only coherence \
  --provider claude \
  -o metrics_coherence.json
```

Judge from slide **images** instead of the text outline (slower, renders slides):

```bash
$PY run_deck_eval.py --pptx $DECK --only coherence --coherence-vlm --provider claude -o out.json
```

Switch judge: `--provider claude | openai | gemini_flash`.
Returns `coherence` (logical_flow, cognitive_rhythm, score, reasoning).

---

## 6. Content fidelity only

Needs VPN + the source document · **slow: ~15 s per source page**

```bash
$PY run_deck_eval.py \
  --pptx $DECK \
  --only content \
  --source-pdf $SRC \
  --provider claude \
  --work-dir runs/deck1 \
  -o metrics_content.json
```

`--work-dir` keeps the intermediates so you can see which questions were missed:

```bash
ls runs/deck1/content_eval/
#   source_package.json  keypoints.json  verified_keypoints.json
#   quiz_bank.json  slide_text.json  answers.json  score.json

# which questions were found vs missing
python3 -c "
import json
q=json.load(open('runs/deck1/content_eval/quiz_bank.json'))['questions']
a={x['question_id']:x for x in json.load(open('runs/deck1/content_eval/answers.json'))}
for x in q:
    r=a.get(x['id'],{}); c=r.get('chosen_answer')
    mark='OK ' if c==x['correct_answer'] else ('N  ' if c=='N' else 'WRG')
    print(mark, x['question'][:90])"
```

Returns `content_fidelity`: `accuracy`, `correct`, `not_in_slides` (fact absent from the
deck), `wrong` (present but misread), plus `by_type` and `by_modality`.

Trim a large source first (200 pages ≈ 50 min):

```bash
$PY -c "
import pymupdf
d=pymupdf.open('$SRC'); o=pymupdf.open()
o.insert_pdf(d, from_page=0, to_page=9)   # first 10 pages
o.save('source_subset.pdf')"
```

---

## 7. Everything (all six branches)

```bash
$PY run_deck_eval.py \
  --pptx $DECK \
  --source-pdf $SRC \
  --provider claude \
  --paddleocr \
  --work-dir runs/deck1 \
  -o runs/deck1/metrics.json
```

Omit `--source-pdf` for all branches except content fidelity.
Omit `--paddleocr` if it is not installed.

---

## 8. Combining branches

```bash
--only structural,gate,pei      # everything needing no LLM and no rendering
--only aesthetics,coherence     # the two "how does it look / read" branches
--only structural,gate,aesthetics
```

Names: `structural`, `gate`, `pei`, `aesthetics`, `coherence`, `content`.
Unknown names, or `--only content` without `--source-pdf`, fail immediately.
Check what ran: `branches_run` in the output JSON.

`--skip-aesthetics` = all branches except aesthetics (shorthand, still supported).

---

## 9. Batch — a folder of decks

```bash
$PY run_deck_eval.py --pptx /path/to/decks/ --out-dir results/
$PY run_deck_eval.py --pptx /path/to/decks/ --only structural,gate --out-dir results/
```

One `<deck>.json` per deck. `--only` applies to the whole batch.

---

## 10. One individual metric (not a whole branch)

```bash
PYTHONPATH=. $PY -m deck_eval.metrics.eval_ppt --metrics-list
PYTHONPATH=. $PY -m deck_eval.metrics.eval_ppt --pptx $DECK --metrics text_overflow,overlap,margin
PYTHONPATH=. $PY -m deck_eval.metrics.eval_ppt --pptx $DECK --metrics harmony,visual_rhythm
```

Valid names: `success, element_overflow, text_overflow, overlap, margin, word_count,
font_consistency, color_contrast, editability, text_density, alignment, empty_placeholder,
chart_series_undistinguished, chart_missing_legend, chart_single_datapoint,
table_cell_overflow, table_row_height_imbalance, pei, harmony, engagement, usability,
visual_rhythm, whitespace, coherence`.

**Caveat:** `eval_ppt.py` does **not** write the ACCEPT/REJECT verdict. For a verdict use
`--only structural,gate` (§2).

---

## 11. Supporting commands

Check the LLM gateway before a long run (needs VPN):

```bash
PYTHONPATH=. $PY -c "
import deck_eval.core.llm_switch as sw
print(sw.complete('Reply with the single word OK.', provider='claude'))"
```

Compare two generation skills:

```bash
$PY run_deck_eval.py --pptx old_decks/ --only structural,gate --out-dir eval_old/
$PY run_deck_eval.py --pptx new_decks/ --only structural,gate --out-dir eval_new/
PYTHONPATH=. $PY -m deck_eval.gate.compare_defects --old eval_old/ --new eval_new/
```

Build proper source packages (layout model + VLM, gives chart/table-modality questions
that `--source-pdf` alone does not — needs PaddleOCR + VPN):

```bash
PYTHONPATH=. $PY -m deck_eval.extraction.batch_extract \
  --source-dir /path/to/pdfs/ \
  --out-dir extraction_out/ \
  --extract-backend layout

PYTHONPATH=. $PY -m deck_eval.content_eval.batch_content_eval \
  --source-dir extraction_out/ \
  --pptx-dir /path/to/decks/ \
  --out-dir content_eval_results/ \
  --coherence
```

Render slides to PNG only:

```bash
PYTHONPATH=. $PY -c "
from deck_eval.core.render import render_pptx_to_images
print(render_pptx_to_images('$DECK', 'slides_out', dpi=150))"
```
