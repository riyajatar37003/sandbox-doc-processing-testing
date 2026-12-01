# Router input formats (v9 labels): what the model reads, what it costs, how it scores

The router is one small BERT model (bge-small). It reads the **user's question** plus a **description of the attached
file(s)** and outputs one score: above the threshold (1/3) → sandbox, otherwise → direct. The formats below differ
only in **how the file description is written** and joined to the question. Everything else is the same in every run:
the v9 labels (7,203 training questions), 12 layers trained, 4 epochs, threshold 1/3.

Last update: 2026-11-25 22:20 IST (C-raw variants and C-raw leave-one-set-out added).

---

**Final v9 model (chosen 2026-11-25): C-raw + soft labels** = `v9_C-raw-soft_with997` (raw format, `[CLS]`, 192 tokens, all
heads, trained on all 7,203 rows, threshold 1/3; held-out partner `v9_C-raw-soft_without997`: the 997 195/226 code caught,
714/771 reading kept, 91.2% right, ScopeTest 92.9%). Code: doc-router tag `v9-final-c-raw-soft`.

## 1. The same question in every format

The example: "What was the percentage increase in total revenues of the company from fiscal 2019 to fiscal 2020?"
on a 106-page annual report (text layer on 88% of pages, images on 12%, tables on 25%, 66 outline entries, 2.4 MB).

| Format | Runs | Exactly what the model reads | Tokens |
|---|---|---|---|
| **words** | C | `[pdf] (106 pages, images on 12% of pages, 508 thousand characters, 2.4 MB) What was the percentage increase ...?` | 44 |
| **words_plus** | C-words-plus | `[pdf] (106 pages, images on 12% of pages, 508 thousand characters, 2.4 MB, text layer on 88% of pages, large images on 12% of pages, tables on 25% of pages, captions on 0% of pages, 66 outline entries) What was the percentage increase ...?` | 79 |
| **levels** | C-pair, C-pair-mean | `What was the percentage increase ...? [SEP] <pdf> <pages:100-199> <text:part> <chars:200k-1m> <images:few> <bigimg:few> <tables:some> <captions:none> <outline:50+> <mb:1-5>` | 31 |
| **raw** | C-raw, C-raw-mean | `What was the percentage increase ...? [SEP] <pdf> [pages] 106 [text] 88% [kchars] 508 [images] 12% [bigimg] 12% [tables] 25% [captions] 0% [outline] 66 [mb] 2.4` | 48 |
| **content** | C-fill-192, C-fill-256, C-fill-512 | levels, then the file's own text: `... <mb:1-5> \| outline: <titles> \| captions: <caption lines> \| pages: <first line of sampled pages>` | up to the limit (192 / 256 / 512) |

A slide deck (20 slides, pictures on every slide), question "How many people live without electricity in sub-Saharan Africa?":

| Format | What the model reads |
|---|---|
| words | `[slides] (20 slides, 3.8 MB) How many people live without electricity ...?` |
| words_plus | `[slides] (20 slides, 3.8 MB, pictures on 100% of slides, charts on 0% of slides, tables on 0% of slides) How many people ...?` |
| levels | `How many people ...? [SEP] <pptx> <slides:20-49> <chars:0-10k> <images:most> <tables:none> <charts:none> <mb:1-5>` |
| raw | `How many people ...? [SEP] <pptx> [slides] 20 [kchars] 0 [images] 100% [tables] 0% [charts] 0% [mb] 3.8` |

---

## 2. How the formats differ

| | words (C) | words_plus | levels | raw | content |
|---|---|---|---|---|---|
| Old statistics (pages, image share, characters, MB; slides; Word paragraphs and tables) | yes | yes | yes | yes | yes |
| **New details** (text-layer share, large images, tables per page, captions, outline; slide picture / chart / table shares; Word headings, captions, images) | **no** | **yes** | yes | yes | yes |
| File's own text (outline titles, captions, first lines of pages) | no | no | no | no | **yes** |
| Order | file, then question | file, then question | question, then file | question, then file | question, then file |
| One text or two parts | one text | one text | two parts (`[SEP]`; BERT is told which tokens are question and which are file) | two parts | two parts |
| How a value is written | plain words: "106 pages" | plain words | one range token: `<pages:100-199>` (exact number lost, range kept) | marker + exact number: `[pages] 106` | range tokens + text |
| New vocabulary | none | none | 93 range tokens | 108 added tokens: 15 markers + the levels set (only the file-type and flag tokens of it appear in raw inputs) | 93 range tokens |

Page ranges used by levels / content: 1, 2-4, 5-9, 10-19, 20-49, 50-99, 100-199, 200-499, 500+. A 300-page and a
400-page PDF both get `<pages:200-499>`; on 200-499-page PDFs 380 of 387 questions are labelled sandbox anyway.

**CLS vs mean** (C-pair vs C-pair-mean, C-raw vs C-raw-mean): BERT turns every token into a vector. "CLS" decides from
the one summary token at the start (`[CLS]`); "mean" decides from the average of all token vectors. Same input.

---

## 3. What each format costs (all 7,203 training questions, real tokenizer; CPU = encoder, 1 thread)

The question alone: median 24 tokens, 90th percentile 42. Only the file part changes.

| Format | File part (median tokens) | Total median | Total 90th pct | CPU ms at median / 90th pct |
|---|---|---|---|---|
| levels | 11 | 34 | 52 | 10.2 / 11.3 |
| words | 23 | 45 | 64 | 10.9 / 13.0 |
| raw | 27 | 49 | 67 | 11.6 / 14.2 |
| words_plus | 55 | 77 | 97 | 13.7 / 16.9 |
| content | 93 | 118 | 325 | 19.4 / 30.4 (cut at 192), 40.2 (256), 56.8 (512) |

Measured CPU time by length: 34 tokens 10.2 ms, 64 13.0, 128 20.3, 192 30.4, 256 40.2, 512 98.7 (repeat measurements vary by
about 1 ms). The encoder costs about 10 ms even on a very short input: levels (34 tokens) is about 1 ms faster than words
(45 tokens) and about 3 ms faster than a 64-token input.
Content inputs over the limit are cut: 2,031 rows at 192, 1,178 at 256, 128 at 512.

---

## 4. Heads: two training plans

Every format is trained in two ways:

| Plan | Heads | Loss | Runs named |
|---|---|---|---|
| **All heads** (default) | route + category (46) + operation (8) + scope (3) | route + 0.5 x category + 0.2 x operation + 0.2 x scope | NAME (e.g. C-pair) |
| **Route only** | route only: no category / operation / scope heads at all | route | NAME-route (e.g. C-pair-route) |

Only the route head's score is used when routing. With all heads, a new category means retraining (the category head
changes size). The route-only model never sees categories.

Every run gives two saved models (cluster volume, each with MODEL.md): `v9_NAME_without997` (trained without the 997
questions, their files and rewordings; gives the held-out numbers) and `v9_NAME_with997` (trained on all 7,203 rows).

---

## 5. Results (v9 labels, threshold 1/3)

How to read: **code caught** = questions labelled sandbox that the model sends to sandbox; **reading kept** = questions
labelled direct that it keeps on direct. **CV** = 5-fold cross-validation, every question scored by a model that never
saw it (of 3,113 sandbox / 4,090 direct). **Held-out 997** = Internal + benchmark questions scored by the model trained
without them, their files and rewordings (of 226 sandbox / 771 direct). **ScopeTest** = 240 questions on long and short
copies of the same files. **Flips** = rewordings of the held-out questions that get a different route (of 2,986).

### All heads

| Run | CV code caught | CV reading kept | CV right | Held-out code caught | Held-out reading kept | Held-out right | ScopeTest | Flips |
|---|---|---|---|---|---|---|---|---|
| C | 2,923 (93.9%) | 3,714 (90.8%) | 92.1% | 177 (78.3%) | 720 (93.4%) | 90.0% | 92.5% | 92 |
| C-words-plus | 2,933 (94.2%) | 3,720 (91.0%) | 92.4% | 186 (82.3%) | 715 (92.7%) | 90.4% | **93.8%** | 115 |
| C-pair | 2,917 (93.7%) | 3,743 (91.5%) | 92.5% | 182 (80.5%) | **726 (94.2%)** | **91.1%** | 90.8% | **69** |
| C-pair-mean | 2,911 (93.5%) | 3,753 (91.8%) | 92.5% | 179 (79.2%) | 725 (94.0%) | 90.7% | 91.7% | 71 |
| C-raw | 2,914 (93.6%) | 3,731 (91.2%) | 92.2% | **193 (85.4%)** | 715 (92.7%) | **91.1%** | 92.1% | 87 |
| C-raw-mean | **2,939 (94.4%)** | 3,736 (91.3%) | **92.7%** | 190 (84.1%) | 714 (92.6%) | 90.7% | 91.2% | 95 |
| C-fill-192 | 2,899 (93.1%) | 3,762 (92.0%) | 92.5% | 173 (76.5%) | 723 (93.8%) | 89.9% | 91.2% | 108 |
| C-fill-256 | 2,880 (92.5%) | **3,781 (92.4%)** | 92.5% | 162 (71.7%) | 720 (93.4%) | 88.5% | 90.8% | 127 |
| C-fill-512 | running | | | | | | | |

### Route only (no category / operation / scope heads)

| Run | CV code caught | CV reading kept | CV right | Held-out code caught | Held-out reading kept | Held-out right | ScopeTest | Flips |
|---|---|---|---|---|---|---|---|---|
| C-route | 2,905 (93.3%) | 3,716 (90.9%) | 91.9% | 168 (74.3%) | 716 (92.9%) | 88.7% | 91.2% | 136 |
| C-words-plus-route | 2,907 (93.4%) | 3,716 (90.9%) | 92.0% | 188 (83.2%) | 706 (91.6%) | 89.7% | 92.9% | 122 |
| C-pair-route | 2,890 (92.8%) | 3,728 (91.1%) | 91.9% | 175 (77.4%) | 719 (93.3%) | 89.7% | 92.1% | 93 |
| C-pair-mean-route | 2,882 (92.6%) | 3,715 (90.8%) | 91.6% | 176 (77.9%) | 717 (93.0%) | 89.6% | 92.1% | 99 |
| C-raw-route | 2,880 (92.5%) | 3,739 (91.4%) | 91.9% | 184 (81.4%) | 706 (91.6%) | 89.3% | 91.2% | 133 |
| C-raw-mean-route | 2,896 (93.0%) | 3,729 (91.2%) | 92.0% | 187 (82.7%) | 706 (91.6%) | 89.6% | 91.7% | 119 |
| C-fill-192-route | 2,878 (92.5%) | 3,733 (91.3%) | 91.8% | 173 (76.5%) | 707 (91.7%) | 88.3% | 89.6% | 132 |

Route only vs all heads, same format: held-out right is lower for all 7 (by 0.4 to 1.6 points), held-out reading kept is
lower for all 7, flips are higher for all 7, and held-out code caught is lower for 5 (equal for C-fill-192, +2 for
C-words-plus). Route-only scores sit near 0: its t* is 0.04-0.08 (all heads: 0.13-0.22). For C-raw-route and
C-fill-192-route the training script's t* search (0.05 and up) found no threshold with wrong-direct <= 2%; their t* is
0.039 (caught 2,970 / kept 3,566) and 0.041 (2,969 / 3,579), computed from the saved CV scores.

### C-raw variants (design frozen on C-raw; all heads; threshold 1/3)

| Run | Option | CV code caught | CV reading kept | CV right | Held-out code caught | Held-out reading kept | Held-out right | ScopeTest | Flips |
|---|---|---|---|---|---|---|---|---|---|
| C-raw (plain) | none | 2,914 (93.6%) | 3,731 (91.2%) | 92.2% | 193 (85.4%) | 715 (92.7%) | 91.1% | 92.1% | 87 |
| C-raw-weighted | `--pos-weight auto` | 2,929 (94.1%) | 3,727 (91.1%) | 92.4% | 193 (85.4%) | 710 (92.1%) | 90.6% | 91.2% | 89 |
| C-raw-focal | `--focal-gamma 2` | 2,991 (96.1%) | 3,599 (88.0%) | 91.5% | 199 (88.1%) | 697 (90.4%) | 89.9% | 92.1% | 96 |
| C-raw-balanced | `--balanced-batches` | 2,941 (94.5%) | 3,732 (91.2%) | 92.6% | 189 (83.6%) | 715 (92.7%) | 90.7% | 92.1% | 99 |
| C-raw-soft | `--soft-labels` | 2,941 (94.5%) | 3,722 (91.0%) | 92.5% | 195 (86.3%) | 714 (92.6%) | 91.2% | 92.9% | 89 |

At each run's own CV t* (CV caught / kept; held-out caught / kept): plain 0.20: 2,969 / 3,673; 196 / 703. weighted 0.22:
2,972 / 3,675; 196 / 699. focal 0.37: 2,970 / 3,647; 195 / 705. balanced 0.22: 2,969 / 3,685; 194 / 710. soft 0.25:
2,974 / 3,666; 197 / 707.

### Leave one set out, C-raw (each set and its files removed from training; threshold 1/3)

| Set held out | Questions | Labelled sandbox | Right | Code caught | Reading kept |
|---|---|---|---|---|---|
| ViDoRe-V3 | 188 | 62 | 91.5% | 54 / 62 | 118 / 126 |
| UniDoc-Bench | 149 | 1 | 99.3% | 0 / 1 | 148 / 148 |
| Internal (doc_qna_174) | 148 | 19 | 95.3% | 15 / 19 | 126 / 129 |
| DocBench | 111 | 71 | 94.6% | 71 / 71 | 34 / 40 |
| SynthDocBench | 101 | 3 | 97.0% | 0 / 3 | 98 / 98 |
| MMLongBench-Doc | 77 | 23 | 72.7% | 15 / 23 | 41 / 54 |
| RealDoc-Bench | 69 | 0 | 100% | - | 69 / 69 |
| FinanceBench | 65 | 38 | 86.2% | 38 / 38 | 18 / 27 |

### Leave one set out, final setup C-raw-soft (job c18beb2d; threshold 1/3)

| Set held out | Questions | Labelled sandbox | Right | Code caught | Reading kept |
|---|---|---|---|---|---|
| ViDoRe-V3 | 188 | 62 | 91.0% | 54 / 62 | 117 / 126 |
| UniDoc-Bench | 149 | 1 | 99.3% | 0 / 1 | 148 / 148 |
| Internal (doc_qna_174) | 148 | 19 | 95.3% | 15 / 19 | 126 / 129 |
| DocBench | 111 | 71 | 94.6% | 71 / 71 | 34 / 40 |
| SynthDocBench | 101 | 3 | 97.0% | 0 / 3 | 98 / 98 |
| MMLongBench-Doc | 77 | 23 | 74.0% | 16 / 23 | 41 / 54 |
| RealDoc-Bench | 69 | 0 | 100% | - | 69 / 69 |
| FinanceBench | 65 | 38 | 86.2% | 38 / 38 | 18 / 27 |
| All 8 sets | 908 | 217 | 93.1% | 194 / 217 | 651 / 691 |

Against plain C-raw: one more code question caught on MMLongBench-Doc, one fewer reading question kept on ViDoRe-V3, the
rest identical (both 93.1% over the 8 sets).

---

## 6. Where everything is

- Code: doc-router `src/docrouter/features/profile.py` (levels, raw, content, words_plus), `src/docrouter/train/train_fused.py`
  (`--input-format`, `--pool`, `--route-only`), job scripts `scripts/jobs/run_formats_v9.sh`, `run_with997_v9.sh`, `run_full_v9.sh`.
- Results (small files): `my-paper/results/router_formats_v9/`, `router_with997_v9/`, `router_words_plus_v9/`, `router_routeonly_v9/`.
- Models: cluster volume `aris/<experiment>/models/<run id>/v9_NAME_{without997,with997}/` (not downloaded).
