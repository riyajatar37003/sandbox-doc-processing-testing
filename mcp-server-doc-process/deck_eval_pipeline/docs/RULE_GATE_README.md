# Rule-based per-slide gate (`slide_gate.py`)

An alternative to the trained accept/reject classifier. Instead of a learned
probability, it judges a deck **slide-by-slide against absolute, grounded
thresholds** and returns a verdict **plus a human-readable reason per breach**
("slide 4: text overflows its box"). If ANY slide breaks ANY rule → **REJECT**.

## Why rules instead of the classifier

The real product need is *actionable per-slide feedback* — "slide X has issue Y" —
not a single opaque accept/reject probability. That is a **deterministic hard
gate**, not a learned trade-off. Advantages here:

- **Works on cold real traffic** — every threshold is absolute (geometry fact or
  published standard), so no clean-reference deck and no training data are needed.
- **Explainable** — the output IS the reason; a user can read it and verify it.
- **No label noise, no retraining** — when a metric is fixed (e.g. the
  `text_overflow` horizontal-overflow fix), the gate reflects it immediately; the
  classifier would need a full re-eval + retrain.

Keep the classifier only if you also want a learned *overall* quality score that
weighs many small issues together. For "is any slide broken, and which," the gate
is the direct answer.

## The rules (all thresholds grounded, not guessed)

| Metric (per slide) | Rule → flag when | Threshold source |
|---|---|---|

### Two tiers

The gate splits rules into **HARD** (any one → REJECT) and **WARN** (surfaced to
the user, never rejects). This is deliberate: some things a rule *can* measure are
normal generation output, not defects, so they shouldn't block a deck — but they're
still worth telling the user about.

**HARD — real visible breakage → REJECT:**

| Rule → flag when | Threshold source |
|---|---|
| `text_overflow > 0` — text doesn't fit its box, ANY direction (horizontal if wrap off, vertical if wrap on, or box grown off-slide by autofit) | geometry (`structural._text_overflows`) |
| `element_overflow > 0` — a shape extends past the slide edge | geometry |
| `overlap > 0` — content boxes collide (IoU > 0.05), full-slide backdrops excluded | `config.overlap_iou_threshold = 0.05` |
| `min_edge_in < 0.25` — body content jammed against a slide edge | `MARGIN_MIN_IN` (loosened from 0.5in — 0.25-0.5in is normal, not breakage) |
| `color_contrast < 1.0` — a text run fails WCAG AA 4.5:1 readability | `config.color_contrast_wcag_ratio = 4.5` (WCAG standard) |
| `text_density > 0.45` — slide over-crowded with text | `DENSITY_CROWDED` (loosened from 0.35) |
| chart `missing_legend` — **multi-series** chart with no legend | `chart_table_metrics` (single-series never flagged) |
| chart `undistinguished_colors` — **multi-series** chart, series nearly same colour | `chart_table_metrics` (single-series never flagged) |
| table `overflowing_cells` — table cell text clipped by its column | `chart_table_metrics` |

**WARN — cosmetic / normal output → shown, does NOT reject:**

| Rule → warn when | Why not a reject |
|---|---|
| `font_count > 2` on a slide | Too many fonts is a style nit, not breakage |
| chart `single_datapoint` | A one-point chart is odd but not broken |

**Dropped entirely** (fire on normal generation output, so neither reject nor warn):
`table_row_height_imbalance` (uniform row heights are how tables are generated — not
a defect), and `text_density` "near-empty" (a sparse slide isn't broken).

Tunables are explicit constants at the top of `slide_gate.py`: `DENSITY_CROWDED = 0.45`,
`MARGIN_MIN_IN = 0.25`, `MAX_FONTS_PER_SLIDE = 2`. The overflow / overlap / contrast /
chart-legend rules aren't tunable — they're "any real defect," anchored to geometry
or the WCAG standard.

> `color_contrast` is computed against the **real rendered background** (LibreOffice
> render → per-slide bg RGB). Running the gate straight from a `.pptx` (`--pptx`)
> renders internally; running from an existing eval JSON (`--eval-json`) reuses the
> render-based values already stored there. `min_edge_in` (raw per-slide distance to
> the nearest edge, in inches) is stored by `structural.py` so the gate can apply any
> margin threshold without recomputing.

### Metric bugs fixed while building this (don't reintroduce)

1. **`text_overflow` missed horizontal overflow** — it only checked wrapped text
   height. A `word_wrap=False` title running off the right edge (real, seen in
   PowerPoint) scored 0. Fixed in `structural._text_overflows` to handle all
   directions + autofit.
2. **`overlap` counted empty decorative shapes** — decks use empty AUTO_SHAPEs
   both as full-slide backgrounds AND as smaller rounded "cards"/accent panels
   that text sits on top of by design. All were counted as collisions → false
   positives (e.g. two_turn overlap falsely 7.3%). Fixed: a shape only counts in
   the overlap check if it has text OR is real content (PICTURE/CHART/TABLE/GROUP);
   bare empty shapes never collide. Text-on-chart / text-on-table / chart-on-table
   still count (tables/charts kept via type even though they carry no text frame).
3. **chart color/legend flagged single-series charts** — a single-series bar chart
   (axis-labeled categories, all bars one colour) is correct design, not a defect.
   Fixed in `chart_table_metrics.py` to only flag when `n_series >= 2`.
4. **`element_overflow` over-fired on oversized-but-underfilled text boxes** — a
   text box sized taller/wider than its text hangs off the slide edge while the
   visible text fits fine. Fixed: a TEXT box is judged off-slide by its visible
   text extent, not the raw box. Tables/charts/pictures keep box-vs-edge (a table
   clipped off the right edge is real and still caught).
5. **`margin_jammed` (min_edge) had the same raw-box bug as #4** — an underfilled
   text box whose box sits near/past an edge while its text is well inside was
   flagged as jammed. Fixed: `per_slide_min_edge_in` uses the text extent for text
   boxes (raw box for tables/charts/pictures), consistent with #4.

General lesson (bugs 2/4/5): metrics that measured the raw SHAPE BOX over-fired on
empty decorative shapes and oversized-but-underfilled text boxes. Rule of thumb —
judge text boxes by their visible text extent; keep box-vs-edge only for
tables/charts/pictures, where the box IS the rendered content.

## Usage

```bash
cd pptx-eval  # repo root

# from a raw deck (renders internally for accurate color_contrast)
.venv/bin/python -m deck_eval.gate.slide_gate --pptx path/to/deck.pptx

# from an existing eval JSON (fast, no render — reuses stored per-slide arrays)
.venv/bin/python -m deck_eval.gate.slide_gate \
  --eval-json datasets/classifier_strong/eval/perturbed/<deck>.json
```

Output:
```
VERDICT: REJECT   (2/12 slides have blocking issues)
Reasons for REJECT:
  - slide 1: text overflows its box (doesn't fit)
  - slide 4: shapes overlap / collide
Warnings (not blocking, but worth a look):
  - slide 7: uses 3 different fonts — consider fewer for a consistent look
```

## Evaluating the gate (precision / recall / F1)

```bash
.venv/bin/python two_turn_classifier_dataset/gate_eval.py \
  --dataset two_turn_classifier_dataset_strong
```

Runs the gate over every deck in the dataset (reads the eval JSONs, no render),
scores it against the ground-truth labels, and prints accuracy / precision /
recall / F1 + confusion matrix + a detailed breakdown of every FP and FN with
the specific defects that caused them. The gate is scored over ALL decks (it
isn't trained, so there's no train/test split — every deck is a fair test).

### Latest results (strong dataset, 218 decks, two-tier gate)

| | Classifier | Rule gate |
|---|---|---|
| Accuracy | 1.000 held-out (44) / 0.989 CV | **0.890** (all 218) |
| Precision (reject) | 1.000 | 0.851 |
| Recall (reject) | 1.000 | 0.945 |
| F1 | ~1.00 | 0.896 |
| False positives (clean → reject) | 0 | 18 |
| False negatives (bad → accept) | 0 | 6 |

How to read the gap:
- The classifier is trained to fit these exact labels (incl. their noise) and is
  scored on a 44-deck held-out slice; the gate is untrained and scored on all 218.
- The gate's **18 false positives** are clean-labeled decks with genuine minor flaws
  (e.g. the AI-Driven Drug Discovery deck's slide-1 title overflow — which the
  classifier waved through). "Clean" = no perturbation injected, not "well-designed."
- The gate's **6 false negatives** are all decks perturbed ONLY on `margin` +
  `font_consistency` — precisely the two rules we loosened/demoted by design (margin
  → 0.25in, font → warning). Working as specified: tighten those back if you want
  them caught, at the cost of more false positives.
- Only the gate gives per-slide "reject because slide X has issue Y" — the product
  requirement the classifier's single probability can't satisfy.

## Comparing two skills' decks by defect class (`compare_defects.py`)

Answers "which skill produces more defective decks, broken down by defect type."
Gates every deck in two folders and reports the **fraction of decks with each
defect class**, side by side.

```bash
.venv/bin/python two_turn_classifier_dataset/compare_defects.py
```

- Compares `old_skill_eval/` (freshly eval'd) vs the two_turn decks (reused from
  `two_turn_classifier_dataset_strong/eval/clean/`).
- Joins on **topic** (filename minus the `__otto_evalN` suffix) — the two folders
  used different account suffixes, so only 26 filenames match exactly but **109
  topics** match. Same-topic comparison = fair.
- Writes `defect_comparison.png` (grouped bar chart, red=old_skill, blue=two_turn)
  and `defect_comparison.log` (table + reject rates), both in this folder.

To eval a raw folder (no labels.json needed — the gate needs no labels), see the
standalone eval pattern used for `old_skill_eval/`: render each deck, run
`structural.evaluate_structural(..., background_rgb_per_slide=<detected>)` +
`chart_table_metrics.evaluate_chart_table(...)`, save one JSON per deck.

### Result (109 matched topics, after all metric fixes)

Overall REJECT rate: **old_skill 41.3% vs two_turn 9.2%** (~4.5×). Per class:

| defect class | old_skill | two_turn |
|---|---|---|
| text_overflow | **30.3%** | 1.8% |
| chart_no_legend | 10.1% | 4.6% |
| table_cell_overflow | 3.7% | 0.0% |
| chart_single_point (warn) | 3.7% | 3.7% |
| overlap | 1.8% | 1.8% |
| element_off_slide | 0.9% | 0.9% |
| low_contrast | 0.9% | 0.9% |

Every class favors two_turn or ties EXACTLY — dominated by text_overflow (30% vs
2%). The three anomalies where two_turn initially looked worse (overlap,
element_off_slide, margin_jammed) were all metric false positives (bugs 2, 4, 5
above — raw-box vs visible-content), now fixed. margin_jammed dropped to 0% on
both sides after the fix so it no longer appears.

## Requires

`slide_gate.py --pptx` needs LibreOffice on PATH (for the color_contrast render).
`--eval-json` and `gate_vs_classifier.py` need only the eval JSONs (no LibreOffice).
