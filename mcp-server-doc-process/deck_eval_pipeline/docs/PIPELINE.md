# PPTX Evaluation Pipeline

End-to-end pipeline: source extraction → deck generation → structural eval → gate metrics → inference.

## Pipeline Stages

```
PDF sources
    │
    ▼
[1] Source Content Extraction
    │   Extract text + visual data (charts, tables) from source PDFs
    │   Output: extracted_sources/*.md (one source_package per PDF)
    │
    ▼
[2] PPTX Generation (from source)
    │   Feed source package to skill (old_skill or new_skill / two_turn)
    │   Output: generated_pptx_*/<deck>.pptx
    │
    ▼
[3] Structural Eval
    │   Per-slide layout metrics: overflow, overlap, margin, contrast,
    │   density, alignment, chart/table integrity
    │   Output: eval JSONs (one per deck)
    │
    ▼
[4] Gate Metrics
    │   Rule-based per-slide gate: any hard defect → REJECT
    │   Reports: verdict, per-slide issues, defect classes
    │
    ▼
[5] Inference
        predict_quality.py — run gate on any .pptx, get ACCEPT/REJECT
        with per-slide breakdown
```

## Stage 1: Source Content Extraction

Extract text + visual content from source PDFs into structured `.md` source packages.

```bash
# GAIC backend (vision-LLM, only PDFs with embedded images)
PPTX_EVAL_BACKEND=gaic \
PPTX_EVAL_GAIC_VISION_URL="<vision-url>" \
PPTX_EVAL_GAIC_VISION_CACERT="<cert-path>" \
python -m deck_eval.extraction.batch_extract --source-dir synthbench/pdfs --out-dir extracted_sources

# MMS backend (MMS /process endpoint, works on all PDFs)
python -m deck_eval.extraction.batch_extract --source-dir synthbench/pdfs --out-dir extracted_sources --extract-backend mms
```

**Files:**
- `deck_eval/extraction/batch_extract.py` — batch runner, resumable (skips PDFs with existing output)
- `deck_eval/extraction/generate_from_pdf.py` — single-PDF extraction (called by batch_extract internally)
- `deck_eval/extraction/extract_layout.py` — layout extraction helpers
- `deck_eval/core/background.py` — background color detection
- `deck_eval/core/render.py` — PDF/PPTX → images (PyMuPDF + LibreOffice)

**Input:** `synthbench/pdfs/` — source PDFs  
**Output:** `extracted_sources/` or `extracted_source-synthbench-mm-pdf-mms/` — one `.md` per PDF

## Stage 2: PPTX Generation

Generate decks from source packages using a skill (old_skill or new_skill).

```bash
# Old skill
python <skill_path>/generate_ppt.py --source extracted_sources/<deck>.md --output generated_pptx_layout_old_skill/

# New skill (two-turn)
python <skill_path>/generate_ppt.py --source extracted_sources/<deck>.md --output generated_pptx_layout_two_turn/
```

**Generated output directories:**

| Directory | Skill | Decks |
|---|---|---|
| `generated_pptx_layout_old_skill_nwdemo_instance/` | old_skill | 128 pptx |
| `generated_pptx_layout_two_turn/` | new_skill | 109 pptx |
| `generated_pptx_layout_lab_instance/` | lab variant | — |

Each deck gets a `debug/` subfolder with generation traces.

## Stage 3: Structural Eval

Compute per-slide layout metrics on each generated `.pptx`. This is the
"eval JSON" step — one JSON per deck with all per-slide metric arrays.

```bash
# Single deck
python -m deck_eval.metrics.eval_ppt --pptx deck.pptx --skip-aesthetics --skip-pei \
  --output-dir <eval_output_dir>

# Batch (all pptx in a directory)
python -m deck_eval.metrics.eval_ppt --pptx generated_pptx_layout_two_turn/ \
  --skip-aesthetics --skip-pei \
  --output-dir two_turn_classifier_dataset_strong/eval/clean/
```

**Core metric files:**

| File | What it computes |
|---|---|
| `deck_eval/metrics/structural.py` | text_overflow, element_overflow, overlap, margin, text_density, alignment, color_contrast, editability, font_consistency, empty_placeholder |
| `deck_eval/metrics/chart_table_metrics.py` | chart_missing_legend, chart_undistinguished_colors, chart_same_color_categories, chart_single_datapoint, table_cell_overflow |
| `deck_eval/core/background.py` | per-slide background RGB detection |
| `deck_eval/core/render.py` | pptx → slide images via LibreOffice |
| `deck_eval/core/config.py` | thresholds (overlap_iou=0.08, margin_min=0.25in, wcag_ratio=4.5, etc.) |

**Eval JSON output format:**
```json
{
  "structural": {
    "text_overflow": 0.15,
    "overlap": 0.0,
    ...,
    "details": {
      "n_slides": 18,
      "per_slide_text_overflow": [...],
      "per_slide_overlap": [...],
      "per_slide_min_edge_in": [...],
      "per_slide_color_contrast": [...],
      "per_slide_text_density": [...],
      "per_slide_alignment": [...],
      "per_slide_font_count": [...],
      "chart_table": {
        "flagged_charts": [...],
        "flagged_tables": [...]
      }
    }
  }
}
```

## Stage 4: Gate Metrics

Rule-based per-slide gate. Reads eval JSONs, applies absolute thresholds,
produces ACCEPT/REJECT + per-slide reasons.

```bash
# Gate a single deck from pptx (renders internally)
python -m deck_eval.gate.slide_gate --pptx deck.pptx

# Gate from pre-computed eval JSON (fast, no render)
python -m deck_eval.gate.slide_gate --eval-json deck.json

# Evaluate gate accuracy on labeled dataset
python -m deck_eval.gate.gate_eval --dataset two_turn_classifier_dataset_strong

# Compare defect rates between two skills
python -m deck_eval.gate.compare_defects --old <eval_dir> --new <eval_dir>  #
```

**Gate rules (HARD = reject, WARN = advisory):**

| Rule | Severity | Threshold |
|---|---|---|
| text overflows box | HARD | any overflow |
| element past slide edge | HARD | any |
| shapes overlap (IoU) | HARD | > 0.08 |
| content near slide edge | HARD | < 0.25in |
| WCAG contrast fail | HARD | < 4.5:1 |
| over-crowded slide | HARD | > 45% text density |
| chart multi-series no legend | HARD | any |
| chart undistinguished colors | HARD | color distance < threshold |
| table cell overflow | HARD | any |
| too many fonts | WARN | > 2 families |
| chart single datapoint | WARN | 1 point |
| chart same-color categories | WARN | all bars identical color |

**Files:**
- `deck_eval/gate/slide_gate.py` — gate logic + single-deck CLI
- `deck_eval/gate/gate_eval.py` — precision/recall/F1 vs labels
- `deck_eval/gate/compare_defects.py` — old vs new skill defect rates
- `docs/RULE_GATE_README.md` — detailed gate docs

## Stage 5: Inference

```bash
# Human-readable
python -m deck_eval.inference.predict_quality deck.pptx

# JSON output
python -m deck_eval.inference.predict_quality deck.pptx --json
python -m deck_eval.inference.predict_quality deck.pptx -o result.json

# Batch (folder)
python -m deck_eval.inference.predict_quality path/to/folder/
```

**File:** `deck_eval/inference/predict_quality.py` — runs full pipeline (render + structural + chart/table + gate) on any .pptx.

## Stage 6: Datasets

```
two_turn_classifier_dataset/          # dataset 1 (109 clean + perturbed)
    labels.json                       # ground truth labels
    clean/                            # clean deck .pptx files
    perturbed/                        # perturbed deck .pptx files
    eval/clean/                       # eval JSONs for clean decks
    eval/perturbed/                   # eval JSONs for perturbed decks
    old_skill_eval/                   # eval JSONs for old_skill decks
    slide_gate.py                     # gate logic
    gate_eval.py                      # accuracy evaluation
    compare_defects.py                # skill comparison
    predict.py                        # ML classifier inference
    README.md                         # script docs
    RULE_GATE_README.md               # gate rules docs

two_turn_classifier_dataset_strong/   # dataset 2 (larger, better labels)
    labels.json                       # 218 labeled decks
    clean/                            # clean deck .pptx files
    perturbed/                        # perturbed deck .pptx files
    eval/clean/                       # eval JSONs
    eval/perturbed/                   # eval JSONs

generated_pptx_layout_old_skill*/     # old skill generated decks
generated_pptx_layout_two_turn/       # new skill generated decks
extracted_sources*/                   # extracted .md source packages
synthbench/                           # source PDFs + samples
```

**Dataset labels format (`labels.json`):**
```json
{
  "decks": {
    "clean/<deck>.pptx": {
      "label": 0,
      "source": "<deck>.pptx"
    },
    "perturbed/<deck>.pptx": {
      "label": 1,
      "source": "<deck>.pptx",
      "defects": [
        {"metric": "overlap", "f": 0.6},
        {"metric": "margin", "f": 0.6}
      ]
    }
  }
}
```

## Perturbation (creating labeled datasets)

```bash
# Build perturbed dataset (inject defects into clean decks)
python -m deck_eval.perturbation.build_perturbed_dataset --src <clean_pptx_dir> --out <out_dir>

# Or use the perturbation scripts
python -m deck_eval.perturbation.perturb_all
python -m deck_eval.perturbation.perturb_and_eval
```

**Files:**
- `deck_eval/perturbation/build_perturbed_dataset.py` — creates perturbed variants + labels.json
- `deck_eval/perturbation/perturb_visual.py` — visual perturbation utilities
- `deck_eval/perturbation/perturb_and_eval.py` — perturb + eval in one pass
