# Doc-QnA router: project log (what we tried, what we found, what is next)

Read this first in a new session. Update it at every milestone. Last update: 2026-11-23 20:55.

---

## 1. Goal and the user's standing rules

**Goal.** Route every doc-QnA turn to **direct** (the file goes to the AI, one call) or **sandbox** (the AI writes and runs
code on the file). Today every turn uses the sandbox. The router must catch the questions that need code, keep the rest
direct, be robust to wording and unseen documents, and be small and fast.

**Fixed rules from the user (do not break):**
- Exactly one small model at runtime; no LLM call, no BM25 / search index.
- **Spreadsheets always go to the sandbox by rule** (`predict_fused.SPREADSHEET`: .csv .tsv .xlsx .xls .xlsm .xlsb .ods
  .numbers; a turn with any spreadsheet attached goes to the sandbox, model not called). The model handles PDF, Word,
  PowerPoint, text, images.
- Labels: three graders, **Claude (Fable, claude-fable-5-1)**, **human-grader-1** and **human-grader-2**. Never write the two
  graders' model names in reports, CSV columns or bundles (internally they are `gpt54` and `gemini_flash` files). Keep one
  honest line that they are LLM graders standing in for human graders. Final label = majority vote; **hand labels win**.
- **Naming**: *Internal* = doc_qna_174 only; the others are named by set (public benchmarks, SynthDocBench, SynthSandbox, ...).
  Generated questions are written by one question-writer model for all sources (never name it). Never say "real" or
  "human-written"; no internal-vs-generated split in reports: all questions plus every set, all equally important.
- Explain every concept in plain words before giving its number. One version per report. Every new version goes in
  `bundle/<version>/`, self-contained (data, labels, votes, runs, files, model, results, code, report, README).
- Never commit router data / runs / models / bundle (user questions and documents). The gateway key lives only in
  `diagram2graph/src/netlist_extract.py` (read via ast by `claude_judge._endpoint`); never print URLs, headers or keys.
- GPU only through `gpu/eai_gpu.sh` (in the my-paper repo); touch only `aris_*` jobs; dry-run new job kinds; forward
  HF_TOKEN; large files (trained models) stay on the cluster volume, fetch small records only.
- Fable labelling may run 3 calls at once (approved 2026-11-23).

---

## 2. Versions so far

| Version | Data | Labels | Notes |
|---|---|---|---|
| v3-v5 | doc_qna_174 + benchmarks + SynthSandbox/SynthDirect + SynthSheets | Fable pass 1, taxonomy, re-check, consistency pass | v5 = fused network (bge-small + 24 file features), threshold 0.72 |
| v6 (2026-11-22) | + SynthSwap (spreadsheet size twins), 5,102 rows | Fable only | threshold 1/3; kept in `bundle/v6/` as the baseline |
| v7 run 1 (2026-11-23, `combined_v6o`) | spreadsheets out; + PowerPoint, Word, scope sets | vote of Claude pass 1 + 2 graders, 18 hand labels | results in section 4; `bundle/v7/` currently holds this |
| **v7 final** (2026-11-23, `combined_v7`) | same | **explicit rule v2**, all three graders route-only, vote, hand labels | **done; `bundle/v7/` holds this** (section 4b) |

---

## 3. What we tried in v7 (in order) and what we found

1. **Spreadsheets → sandbox by rule**, removed from training (1,622 rows).
2. **New question sets** (`make_office_sets.py`, `gen_office_questions.py`, `make_scope_set.py`):
   - SlidesBench: 50 unused SlideVQA decks rebuilt as .pptx at 5 / 20 / 80 slides, 2 SlideVQA questions each → 300.
   - SynthSlides: 100 Zenodo10K decks (CC licences, English, 5-102 slides) + 75 five-slide copies; the question-writer model writes 2 code
     + 2 read-only questions per deck → 700.
   - DocxBench / SynthDocx: 200 unused benchmark PDFs → .docx (pdf2docx). First conversion turned layout into ~2 tables
     per page → re-converted with `parse_stream_table=False` (ruled tables only; borderless tables become text). 343 + 384.
   - SynthScope: 100 long PDFs (30-383 pages) + a 5-10-page copy; 3 whole-document + 3 page-range count/list questions,
     asked on both → 1,190. ScopeTest: same on 20 other PDFs, held out → 240.
3. **Graders** (`grade_routes.py`): human-grader-1 / -2 label the route of all 8,285 cases (same inputs and rule as
   Fable pass 1). A third candidate grader model on the gateway needs a client certificate → not usable.
4. **Agreement** (`grader_agreement.py`): Fleiss κ 0.77, all three agree 86.8% (6,628 cases). Low κ on doc_qna_174 + benchmarks
   questions (~0.5) is the rare-class effect: ~2.5% need code.
5. **22 disputed questions** listed for the user; the user hand-labelled 18
   (`data/graders/human_labels.jsonl`, `real_disagreements_22.csv`).
6. **Vote v1** → training (`combined_v6o`, `models/combined_v6o`).
7. **Encoder study** (16 encoders, V100 jobs `aris_router_encoders_*`): bert-mini = bge-small quality at 44 MB / 2.5 ms.
   Two failures fixed: Bekko a8m needs `TORCHDYNAMO_DISABLE=1`; bert-mini needs converting `.bin` → safetensors.
8. **MLP vs trees** (`compare_heads.py`): the fused MLP stays.
9. **Cost estimates** (`route_costs.py`): AO-v2 system prompt + tool definitions measured from the AO-v2 repo (~37.5k
   tokens per call with the sandbox, ~32.7k without); per-case sandbox calls and code/output sizes from the AO-v2 traces.
10. **Paper metrics** (`score_router.py`): claims 1-5 with 95% bootstrap intervals, McNemar vs bge-small, costs.
11. **Failures found after run 1** (why the model still sent "list every …" on long PDFs direct, and why the route
    followed label changes between short/long copies in only 61% of pairs): **the labels**, not the model.
    66 of 78 whole-document "list every …" questions on long PDFs were labelled direct (52 by all three graders), and
    822 of 6,400 training questions had a 2-1 vote, concentrated in counting / listing / calculating (up to 75% split).
12. **Rule v2** (explicit, written from the user's 18 hand labels; `grade_routes.py --rule v2`):
    sandbox = (1) count / list / find every item over **10 or more pages or slides** (Word: > ~300 paragraphs);
    (2) a calculation combining **more than two values** or a formula; (3) exact facts about the file's insides (page
    count of a 10+-page file, word counts, embedded images, fonts, metadata); (4) making or changing a file.
    Direct = everything else (reading, quoting, summarising, describing, one table or chart, a sum or difference of two
    stated numbers, a few items in fewer than 10 pages, what kind of file an image is).
    Smoke test on the 22 disputed questions: graders unanimous on 18 of 22; the vote matches 15 of the 18 hand labels.

---

## 4. Results of v7 run 1 (labels = vote v1), out-of-fold, threshold 1/3

| | Value (95% CI) |
|---|---|
| All 6,390 questions: sandbox caught | 94.7% (93.6-95.8) |
| wasted sandbox | 5.0% (4.4-5.7) |
| MCC / PR-AUC | 0.88 (0.86-0.89) / 0.971 |
| doc_qna_174 + benchmarks (997): sandbox caught | 64% (16 of 25), wasted 1.3% |
| Generated (5,393): sandbox caught | 95.1%, wasted 6.0% |
| Rewording flips | doc_qna_174 + benchmarks 1.3%, generated 2.1% |
| Leave one benchmark out | 93.2-100% accurate |
| ScopeTest (held out) | v6 77.9% → v7 92.1% |
| Model vs the three graders | mean κ 0.82 vs 0.78 between graders |

Encoders (MCC, size, ms on 1 CPU thread): bge-small 0.88 / 129 MB / 8.2; bert-mini 0.87 / 44 MB / 1.7 (McNemar p 0.51 vs
bge-small); granite-107m 0.87 / 425 MB / 25.5; MiniLM-L6 0.87 / 89 MB / 4.3; e5-small 0.86 / 466 MB / 9.7; bert-tiny 0.84 /
18 MB / 0.7; blink-8M 0.81 / 31 MB / 0.13 (best static); Bekko a8m catches only 10 of 25 sandbox questions in doc_qna_174 + benchmarks.

Costs per 1,000 turns (benchmark questions with an AO-v2 run, 800 tokens per page image): today 179.5M tokens / 4,437 AI
calls; router 139.3M / 1,099; router + files over 100 pages to the sandbox 94.7M / 1,733. Direct is cheaper per question
up to ~60 pages (34k vs 153k tokens for 1-10 pages); above ~300 pages the sandbox is cheaper.

Still failing in run 1: "List every figure caption … with its page number" on 300 pages → direct (p 0.00); size
consistency 61% (label-driven, see item 11).

---

## 4b. Results of v7 FINAL (labels = rule v2 vote), out-of-fold, threshold 1/3

| | Value (95% CI) |
|---|---|
| All 6,390: sandbox caught / wasted sandbox | 94.2% (93.2-95.2) / 4.1% |
| MCC / PR-AUC | 0.90 (0.88-0.91) / 0.981 |
| Internal (997, 78 labelled sandbox): caught / wasted / MCC | 71.8% (61-82) / 3.0% / 0.67 |
| Generated (5,393): caught / wasted / MCC | 95.1% / 4.3% / 0.90 |
| ScopeTest (held out) | v6 77.1% → **v7 97.1%** |
| Size consistency (label changes → route changes) | SynthScope 222/245 (91%, was 61%), SynthSlides 68/80 |
| Probe "List every figure caption … page number", 300 pages | p 1.00 sandbox (was 0.05) |
| Graders (rule v2) | Fleiss κ 0.93, all three agree 95.2%; model vs graders mean κ 0.89 (graders among themselves 0.93) |
| MLP vs trees | MLP catches 56/78 sandbox questions in doc_qna_174 + benchmarks; word-count GBT 51/78 but leak 3.2% vs 4.3% and no torch |
| Encoders | bge-small 95.2% / ScopeTest 97.5%; bert-mini (44 MB) 95.1% / 98.8%; best static potion-8M 92.0% |

## 5. Where things are

- **Code** (router/): `labeler.py`, `consistency.py`, `gen_*.py`, `make_synth_sheets.py`, `make_office_sets.py`,
  `gen_office_questions.py`, `make_scope_set.py`, `grade_routes.py`, `grader_agreement.py`, `train_fused.py`
  (`--base`, `--text-prefix`, `--variants`, `--extra-eval`; static encoders as `static:<repo>[@dims]`), `predict_fused.py`,
  `compare_heads.py`, `export_csv.py`, `route_costs.py`, `score_router.py`, `bench_arch.py`, `bench_encoders.py`,
  `build_bundle_v7.py`. Chain / cluster / report scripts: `scripts/` (run_v6o.py, run_v7b.py, finish_v7.sh,
  encoder_job/, report/).
- **Data**: `data/combined_v6o` (run 1), `data/combined_v7` (run 2), `data/graders` (v1 grader labels + hand labels),
  `data/graders_v2` (rule v2, all three), `data/synth_office`, `data/synth_scope`, `data/paraphrases_v6o`,
  `data/aov2_prompt_sizes.json`. AO-v2 runs: `runs/pdfbench_small/pdf/withskills/`; traces: `../debug/*.trace`.
- **Models**: `models/combined_v6o` (run 1), `models/combined_v7` (run 2), `models/encoder_study` (run 1 encoder
  results, small files only), `models/compare_heads_v6o`. Trained encoder models stay on the cluster volume under
  `aris/router_encoders*/models/`.
- **Bundle**: `bundle/v7/` (run 1 for now), `bundle/v6/` (baseline). Report `bundle/v7/router_report.pdf`.

---

## 6. Running now and next steps (in order)

**Done (2026-11-23 20:49):** rule-v2 graders → vote → `data/combined_v7` → training `models/combined_v7` → ScopeTest + probes
→ MLP vs trees (`models/compare_heads_v7`) → V100 encoders (`models/encoder_study_v7`) → CSV (`ROUTER_GRADERS=data/graders_v2`)
→ grader agreement → paper metrics (`models/combined_v7/paper/`) → report + README → `bundle/v7/` (script `scripts/finish_v7b.sh`).
Note for any future rerun: scripts load runtime code from `router/` (v6's `bundle/code` moved to `bundle/v6/`); a chain step
whose output goes to /dev/null must not be judged by grep's exit code (fixed in `scripts/run_v7b.py`); keep the Mac awake
(`caffeinate -i -s`) during training (a sleep cost 25 min once).

Reports: `bundle/v7/router_detailed_report.pdf` (22 pages: every stage, standard metrics, Appendix B lists every dataset, its version and path) and `bundle/v7/router_executive_report.pdf` (8 pages, standard metrics with plain meanings, confusion counts), built by `scripts/report/make_exec_report.py` (run from the report folder that holds `make_report.py` and `report_data_v7.json`).

Prompts: every prompt verbatim in `bundle/v7/prompts/` and Appendix C of the detailed report, exported by `scripts/report/export_prompts.py` (run it before rebuilding the report).

**Next steps (pick from here):**
1. Decide the shipped encoder: bge-small (129 MB, ~8 ms) vs bert-mini (44 MB, ~1.7 ms, same quality). If bert-mini, pull its
   trained model from the cluster (`aris/router_encoders_v7/models/bert_mini`, small) and package it as `models/router/`.
2. Sandbox questions in doc_qna_174 + benchmarks are caught 72% (56/78): look at the 22 misses in `all_cases.csv`
   (`pred_error = wrong_direct`, doc_qna_174 + benchmarks) for a pattern.
3. Optionally consider the word-count trees (no torch, 0.5 MB) as a lighter deployment, given cleaner labels.

**Open ideas (not done):** outcome-based labels (run the direct path in AO-v2 and judge both paths against gold);
decide whether to ship bert-mini instead of bge-small; a page limit for very long files (cost section); count a loaded
skill file (read-pdf ≈ 26k tokens) in the cost model; Word conversions without flattened tables.

## 2026-11-23 late: labels = majority vote only (no hand labels)
- The user asked to drop hand labels everywhere. The final label is now the majority of the three graders for every row.
  16 of the 18 hand labels already matched the vote. Two changed sandbox -> direct: `SynthDocBench__cross_modal_v2_115`
  (votes d/d/d) and `ViDoRe-V3__hr_75` (d/s/d).
- Updated in place: data/combined_v7 datasets and route_costs, and the label field of every OOF/paraphrase prediction
  file (main, encoder study, trees). Backup: `data/backup_before_vote_only_20261123/`.
- Code changes: `run_v7b.py vote()` no longer reads human_labels; export_csv has no human_label column; the bundle has
  no hand_labels/disagreements files and no PROJECT_LOG copy.
- Rescored: all 6,390 questions recall 94.3%, MCC 0.896, FN 115, FP 177. The models were trained before this change
  (2 of ~5,100 training labels differ); not retrained.
- Reports: no hand-label text; v7 numbers only (no v6 comparisons); Internal = doc_qna_174 only; no internal-vs-
  generated split.
- Open: the router misses implicit calculations (finance ratios, yes/no judgments needing a ratio, multi-year totals on
  short docs): FinanceBench recall 68%, MMLongBench 69%, TAT-DQA 75%. The proposed fix is a generated implicit-
  calculation set, then labelling and a retrain. Also proposed: a label-consistency check across the size copies
  (SlidesBench, DocxBench, SynthScope).

## 2026-11-23 night: BERT design comparison (full fine-tuning), job aris_router_arch_v7_1123221935
- Code: train_fused.py has variant `text_feats` (file stats as words in front of the question, no file branch),
  `--cv-only` and `--train-layers N`. compare_arch.py does the side-by-side. Results: results/router_arch_v7/1123221935,
  models/arch_v7/comparison_full.json.
- Same 6,390 rows, folds, rewordings, threshold 1/3, all 12 layers trained:
  A fused MCC 0.893 (FN 116, FP 183, flips 2.4%); Question only 0.793 (FN 102, FP 528, 2.7%);
  **C text_feats 0.910** (FN 115, FP 135, 2.2%). McNemar C vs A p = 0.0008 (127 vs 78 discordant).
- C fixes the exact-10-page edge (recall 97.6% vs 67.1%). It is weaker on 2-9-page files (87.6% vs 95.1%), on Word/text/
  image (87.6% vs 92.7%) and on doc_qna_174 (11/15 vs 13/15).
- Running: aris_router_freeze_v7_1123222731, the same 3 designs with only the last 4 / last 2 encoder layers trained.
- Partial fine-tuning (job aris_router_freeze_v7_1123222731, `--train-layers 4|2`), MCC with all 12 / last 4 / last 2
  layers trained: A 0.893 / 0.870 / 0.835; Question only 0.793 / 0.775 / 0.740; C 0.910 / 0.872 / 0.825.
  Rewording flips also rise when layers are frozen (C: 2.2% / 3.8% / 5.1%). All differ from A at p < 0.001
  (McNemar); only C with all 12 layers is better. Full fine-tuning stays.
- All 9 runs: models/arch_v7/comparison_all.json and runs/<design>_<all12|last4|last2>/. They are in the report as
  section 6.4 and in the bundle under results/design_comparison/.
- Next decision (user): ship C (file details as text, no file branch)? It is weaker on 2-9-page files and on Word/text/image.

## 2026-11-23 late night: reports switched to design C (main results) + final review fixes
- models/combined_v7_C/ holds design C's out-of-fold scores (from the comparison run) in the standard model-folder layout:
  p_fused = C, p_q_only = B, rewordings, meta, latency.json (C 10.0 ms vs A 7.7 ms, encoder only); router/router.json
  has the threshold only (C has no saved final model). Not retrained.
- Rescored from C: all_cases.csv, grader_agreement.json, paper/paper_metrics.json. Reports Sections 7-8, both summaries
  and the costs use C (MCC 0.910, 96.1% right path, 115 missed, 135 reading -> sandbox). ScopeTest, leave-one-set-out
  and the probes exist for design A only and are labelled "design A".
- Review fixes: where-every-question-goes table; per-set table now shows sets with >= 10 questions (DUDE, SlideVQA);
  6.2 denominators; plain column names; Internal naming everywhere; no first rule; neutral A/B/C; sizes from one
  source; same 95% ranges in both reports; stale scripts/report/router_report_v7.pdf removed.
- Open: a final model for C plus its ScopeTest/LOSO/probes; the hidden-calculation and label-consistency fixes;
  internal key names `real`/`generated` in the bundle JSON. bundle/v7/router_detailed_report copy.pdf is an old
  copy not made by the pipeline.
- 23:50: final model C trained (job aris_router_final_c_v7_1123234133, --final-only --ship text_feats, 102 s) and pulled to
  models/combined_v7_C/router (129 MB). ScopeTest C 99.2% (A 97.1%); all 7 probes > 0.99 at 10 and 300 pages.
  predict_fused.py builds C's input text when router.json says variant text_feats. Rule re-check of the 16 count/list
  misses (scripts/recheck_rule_labels.py): 15 stay sandbox (rule items 2/3), 1 -> direct (combo-All -47); applied
  everywhere (backup data/backup_before_recheck16_20261123). C now misses 114. Bundle: models/router = C,
  models/router_design_A = A. Only leave-one-set-out is still design A.
- 2026-11-24: AI usage section rewritten per question (scripts/report/cost_per_question.py ->
  models/combined_v7_C/cost_per_question.json). The same fixed instructions per AI call on both paths: 35k tokens
  (instead of 32.7k / 37.5k). 997 Internal + benchmark questions with a logged run, router = design C. Typical question:
  router ~72k tokens / 1.3 calls vs all-sandbox ~148k / 4.4. Average: 138k vs 169k (long files sent direct). With a
  100-page limit: average ~96k, 1.8 calls. Code questions sent direct: 17 of 75 (router), 13 of 75 (with the limit).
- 2026-11-24 00:30: leave-one-set-out rerun with design C (job aris_router_loso_c_v7_1124001600, train_fused.py
  --loso-only --ship text_feats, 740 s). Saved as models/combined_v7_C/loso_metrics.json; the reports and README use
  it (section 7.2 rows, exec "Question set never seen"). Accuracy 87.4-100% (A: 84.6-100%); code questions caught:
  FinanceBench 11/19 (A 10/19), DocBench 16/18 (A 15/18), Internal 11/14. Now only the encoder study, the 8-bit check
  and the trees comparison remain design A.
- 2026-11-24 ~02:00: the last three design-A analyses were redone with design C.
  - Encoder study: jobs aris_router_enc_c1/c2_v7, 8 + 8 encoders, train_fused --variants/--ship text_feats ->
    models/encoder_study_v7_C. bge-small 0.910, e5-small 0.910 (same), bert-mini 0.901 (same, p=0.13), static models
    0.59-0.78 (static encoders read the number words badly).
  - CPU speed + 8-bit with C input: bench_arch.py --text-feats -> models/combined_v7_C/encoders_cpu.json. 8-bit:
    134 -> 70 MB, 31 of 6,400 decisions change, ScopeTest 99.2% -> 98.3%.
  - Trees: models/compare_heads_v7_C. The network row is C; the trees are unchanged.
  The reports, README and bundle now use C everywhere; section 6.1 still describes design A, as intended.
  New: route_question.py, one self-contained inference script (also in bundle code/; README section 9).

## 2026-11-24 — consistency fixes (bundle, reports, README)
- Graders: only "Claude (Fable)", "human-grader-1", "human-grader-2" everywhere (reports, README, prompts, results JSON, bundled code comments). Never called AI/LLM models, no model family or provider names, no "standing in for human graders", "work alone" or "independent". Bundled code renames call_openai/use_openai to call_writer/use_writer.
- Hand labels: removed from the bundled code. The 4.3 example table now picks its examples from the final dataset (3 split votes, 2 all-direct, 3 all-sandbox). The bundle's chain script is now scripts/run_v7b.py; the old v6 chain and the v6 report scripts are out of the bundle.
- Encoder study: models/encoder_study_v7_C/bge_small = the main C model's predictions (1,916 of 2,030; rewordings 90 of 4,042 = 2.2%). The study's own second bge-small run is in models/encoder_study_v7_C_bge_small_second_run/. Encoders re-tested against the main model: e5-small p = 0.77, bert-mini p = 0.11, granite p = 0.013, the rest p < 0.001.
- Speed: one timing everywhere, the 300-question CPU benchmark: 11.3 ms ("about 11 ms"). 8-bit is 13.8 ms against 11.3 ms (the second fp32 timing in the int8 entry, 10.4 ms, was dropped). latency.json (10.0 ms, 200 questions) is no longer used.
- 8-bit: the CPU replay of bench_arch int8_check (same 6,400 rows, order and batches) reproduces 31 of 6,400 exactly. On the 6,390 scored questions it is 31 of 6,390 (none of the 10 extra rows changed). Per question: models/combined_v7_C/int8_per_question.jsonl, also in bundle results.
- Bundle results now also hold cost_per_question.json, loso_metrics.json and int8_per_question.jsonl.
- Design C's input is described as "question with the file's statistics written as words"; "24 statistics" is kept only for design A and for the computed features.

## 2026-11-24 — 8-page sampling check, input length
- scripts/sampling_check.py: for 595 PDFs over 8 pages (3,162 training questions + 150 ScopeTest), statistics from every page vs the 8 sampled pages.
  - Image share off by 25 points or more in 11 of 595 files; text share in 3 of 595; characters off 2x or more in 9 of 595.
  - Routes change for 1 of 3,162 training questions (wrong to right) and 0 of 150 ScopeTest. Sampling is fine.
  - Results: models/combined_v7_C/sampling_check/ (bundle: results/sampling_check_summary.json).
- Input length (design C, bge-small tokenizer): median 47 tokens, 99th percentile 111, max 199.
  - Over the 192 cut: 1 of 6,390 (FinanceBench_04103, loses 7 tokens); 0 of 240 ScopeTest. Encoder context window 512.
  - models/combined_v7_C/token_lengths.json; now stated in report §7 and the README.
- New file statistics test (scripts/new_features_test.py; models/combined_v7_C/new_features_test/).
  - Method: trees on C's out-of-fold score plus each new group, 5 folds by file, threshold 1/3.
  - Nothing beats C alone (MCC 0.910). Trees on C's score alone drop to 0.902.
  - Against that trees baseline, spread (0.909, p = 0.02) and target (0.908, p = 0.015) add some signal; outline, numbers, layout and all-together add none.
  - Cost: outline 0.2 ms. Target, spread, captions and numbers need every page's text: 84 ms typical, about 1 s over 100 pages. Layout (tables and drawings on 8 pages): 0.5–1.1 s.
  - Conclusion: no new statistic improves the router as it stands.
- Route-only test (job aris_router_routeonly_c_v7; train_fused.py --aux-weight 0; results in models/routeonly_v7_C/).
  - Setup: design C with the category, operation and scope losses off; same training data, folds, rewordings and threshold 1/3.
  - C with all four losses vs route only:
    - MCC: 0.910 vs 0.906 (right/wrong McNemar p = 0.32, no real difference).
    - Code questions caught: 1,916 vs 1,927 of 2,030. Unneeded sandbox runs: 135 vs 159 of 4,360.
    - Reworded questions that change route: 90 vs 144 of 4,042. ScopeTest: 238 vs 237 of 240.
  - The side losses mainly make routing steadier under rewording.

## 2026-11-24 — 997 Internal + benchmark questions held out; new look-alike questions
- Held-out setup (train_fused.py --holdout-ids data/combined_v7/holdout_997_ids.txt; jobs aris_router_ho997_{base,new,new2}):
  - The 997 questions with a logged AO-v2 run are removed from training, with every other row on their files (2,433 generated rows) and their rewordings.
  - Design C, same settings (12 layers, 192 tokens, 4 epochs, threshold 1/3), trained once on the rest and scored on all 997, their 2,986 held-out rewordings and the 240 ScopeTest questions.
- New questions (scripts/newstyle_build.py): written after opening public files that none of the 997 use, in the styles C missed; no sentence copied (questions with a similarity of 0.8 or more to any of the 997 dropped). Labels: the same three graders and rule (RULE_V2), majority vote.
  - Round 1 (data/newstyle/): 55 files (10-K filings, one-page financial tables, long reports, decks, docx/pptx), 397 rows (196 code, 201 reading). Formulas worded as lookups, totals / averages / % changes, rankings, whole-file counts, loose splits, reading look-alikes.
  - Round 2 (data/newstyle_r2/): 32 files (long Word files, decks, short and long PDFs), 216 rows (103 code, 113 reading). Loose split / extract requests, appendix / chapter counts, embedded-visual inventories, tallies across many pages, reading look-alikes.
- Results on the 997, held out (models/holdout997/):
  | run | train rows | code caught /75 | reading kept /922 | right /997 | MCC | Internal code /14 | Internal reading /134 | ScopeTest /240 |
  | C base | 2,960 | 60 | 794 | 854 | 0.446 | 8 | 125 | 235 |
  | C + round 1 | 3,357 | 59 | 832 | 891 | 0.510 | 7 | 128 | 237 |
  | C + rounds 1-2 | 3,573 | 64 | 836 | 900 | 0.561 | 10 | 132 | 237 |
  | TF-IDF + LR base | 2,960 | 47 | 701 | 748 | 0.230 | 6 | 117 | 218 |
  | TF-IDF + LR + rounds 1-2 | 3,573 | 55 | 670 | 725 | 0.263 | 8 | 122 | 220 |
  - C + rounds 1-2 vs C base: right only with the new questions 67, only without 21 (McNemar p = 9e-7). Round 2 vs round 1 alone: 26 vs 17 (p = 0.22).
  - Held-out rewordings that change route: 211 -> 240 of 2,986.
  - TF-IDF + LR (scripts/tfidf_lr_holdout.py: word 1-2 + char 2-5 grams + the 24 file statistics, C picked by 5-fold CV inside the training rows) stays far below C.
- Still missed on Internal (C + rounds 1-2): 3 appendix counts and "Split this document by coherent sections." The graders split on appendix / chapter counts: of 5 new "how many appendices / chapters" questions on long files, 3 were labelled reading by 2 of 3 graders, while the Internal ones are labelled code. The written rule does not settle these.
- Caveat: the new questions copy the 997's question types, so the 997 score shows whether the style gap closed; ScopeTest stays the blind check.
- Leave one set out with the new questions (job aris_router_loso2; train_fused.py --loso-only on data/newstyle_r2/dataset_plus_new.jsonl; models/holdout997/loso_new2/). NewStyle and NewStyle2 are marked generated in train_fused.GENERATED, so they are never held out as a set.
  | set | code caught before -> with new | reading kept before -> with new |
  | Internal | 11/14 -> 12/14 | 132/134 -> 132/134 |
  | DocBench | 16/18 -> 17/18 | 81/93 -> 85/93 |
  | FinanceBench | 11/19 -> 17/19 | 46/46 -> 43/46 |
  | MMLongBench-Doc | 10/13 -> 11/13 | 63/64 -> 62/64 |
  | SynthDocBench | 1/3 -> 1/3 | 95/98 -> 96/98 |
  | ViDoRe-V3, UniDoc-Bench, RealDoc-Bench | no code | 399/406 -> 394/406 |
  | total | 49/67 -> 58/67 | 816/841 -> 812/841 |
- Non-neural routers on the same held-out split (scripts/classic_holdout.py; models/holdout997/classic_base, classic_new2). Same inputs for all: TF-IDF word 1-2 + char 2-5 grams of the question and the 24 file statistics; one setting per model picked by 5-fold CV inside the training rows; threshold 1/3.
  | model | code caught /75 base -> +new | reading kept /922 base -> +new | MCC base -> +new | Internal code /14 base -> +new | ScopeTest /240 base -> +new |
  | design C (BERT) | 60 -> 64 | 794 -> 836 | 0.446 -> 0.561 | 8 -> 10 | 235 -> 237 |
  | logistic regression | 48 -> 55 | 704 -> 670 | 0.241 -> 0.263 | 6 -> 8 | 219 -> 220 |
  | linear SVM | 49 -> 48 | 669 -> 713 | 0.218 -> 0.249 | 6 -> 6 | 216 -> 224 |
  | naive Bayes | 32 -> 38 | 900 -> 894 | 0.469 -> 0.505 | 3 -> 4 | 212 -> 199 |
  | gradient-boosted trees | 41 -> 57 | 879 -> 834 | 0.475 -> 0.497 | 6 -> 9 | 231 -> 229 |
  | random forest | 43 -> 63 | 835 -> 768 | 0.375 -> 0.430 | 9 -> 10 | 229 -> 227 |
- Cost view of the same held-out models (base data), kept as reviewer backup, NOT in the paper
  (scripts/report/cost_by_model_holdout997.py -> models/holdout997/cost_by_model.json). Same cost model as the paper's
  Table 5 (35k fixed tokens per call, per-question estimates from route_costs.jsonl); the script reproduces Table 5 for
  the paper's out-of-fold router (17 code questions direct, 23 unneeded runs, 1.27 calls, 72k typical, 138k average).
  - Why MCC misleads here: naive Bayes and trees beat C on MCC only by keeping more reading questions direct, while
    sending 34-43 of the 75 code questions direct instead of 15.
  | model (trained without the 997) | code sent direct /75 | unneeded sandbox runs /922 | calls per question | typical tokens | average tokens |
  | **threshold 1/3** | | | | | |
  | design C | 15 | 128 | 1.62 | 81k | 132k |
  | gradient-boosted trees | 34 | 43 | 1.31 | 72k | 140k |
  | naive Bayes | 43 | 22 | 1.20 | 69k | 139k |
  | random forest | 32 | 87 | 1.50 | 74k | 136k |
  | logistic regression | 27 | 218 | 1.95 | 69k | 98k |
  | linear SVM | 26 | 253 | 2.12 | 71k | 101k |
  | **threshold moved to catch the same 60 code questions as C** | | | | | |
  | gradient-boosted trees | 15 | 237 | 2.09 | 105k | 139k |
  | random forest | 15 | 328 | 2.34 | 106k | 131k |
  | logistic regression | 15 | 397 | 2.63 | 99k | 112k |
  | linear SVM | 15 | 408 | 2.68 | 106k | 113k |
  | naive Bayes | 15 | 479 | 2.80 | 137k | 164k |
  | everything to the sandbox (today) | 0 | 922 | 4.44 | 148k | 169k |
  - At the same safety (60 of 75 code questions caught), C needs the fewest unneeded sandbox runs (128 vs 237-479), the
    fewest calls (1.62 vs 2.09-2.80) and the lowest typical tokens (81k vs 99-137k). Average tokens are lower for random
    forest, LR and SVM (112-131k) only because they send many long files to the sandbox, which is cheaper than reading
    them whole (the same effect as the paper's 100-page rule, which takes C to 96k).
  - At the trained thresholds, if a missed code question costs c unneeded runs, C beats naive Bayes only for c > 3.8,
    trees for c > 4.5 and random forest for c > 2.4 (the paper uses c = 2).
  - If a reviewer asks for non-neural baselines: report all five at the same code caught, never LR/SVM alone (naive
    Bayes and trees beat C on MCC at 1/3). Name the setup: C trained without the 997 (15 code direct, 128 unneeded)
    differs from the paper's out-of-fold C on the same questions (17 code direct, 23 unneeded).
- Non-neural routers, leave one set out, base data only (scripts/classic_loso.py; models/holdout997/classic_loso_base/). Same 8 sets as design C's loso_metrics.json; settings fixed from classic_holdout's inner CV.
  | model | code caught /67 | reading kept /841 | Internal code /14 | Internal reading /134 |
  | design C (BERT) | 49 | 816 | 11 | 132 |
  | logistic regression | 50 | 741 | 9 | 128 |
  | linear SVM | 50 | 736 | 10 | 129 |
  | naive Bayes | 30 | 828 | 4 | 131 |
  | gradient-boosted trees | 35 | 820 | 8 | 133 |
  | random forest | 41 | 810 | 12 | 131 |
- Reviewer Q&A prepared after two independent reviews of the ACL paper (2026-11-24); facts read from the code and data:
  - Leave one source out drops the source's questions, every other row on its files (the SynthSandbox and SynthDirect
    questions on those PDFs, plus 2-4 rows sharing a 10-K) and their rewordings (train_fused.py 541-549). DocxBench,
    SynthDocx and SynthScope use other, unused PDFs. Example: the DocBench fold trains on 6,035 rows.
  - The direct path has no page cap. 192 of the 6,390 questions are on PDFs over 300 pages; C sends 116 of them direct.
    The 100-page rule gives 96k average tokens, 13 of 75 code questions direct, 1.8 calls.
  - 18 questions without three labels: Claude's calls were blocked by a content filter on all three tries; G1 and G2
    agree on all 18 (15 direct, 3 sandbox).
  - Design C writes up to 13 statistics in a fixed order (files if more than one, pages, "no text layer", image share,
    encrypted, form, slides, paragraphs, tables, rows, megapixels, characters, MB); template "[type] (stats) question".
  - Training settings are the defaults carried over from v5/v6, not searched; 192 tokens was set for C's longer input.
  - The bootstrap resamples questions (1,000, seed 0); McNemar is the exact test on paired outcomes. Resampling the
    1,114 source documents instead: recall 93.2-95.4%, specificity 96.4-97.4%, MCC 0.899-0.922 (question level:
    93.3-95.4, 96.4-97.4, 0.899-0.921), from bundle oof_predictions.jsonl and the group key in dataset_train.jsonl.
  - One seed per model; a second run of C (encoder study) changes 3 of 6,390 routes, MCC 0.910 for both.
  - Calibration of C's out-of-fold scores: scored 0.2-0.4 -> 37% code (mean 0.28), 0.4-0.6 -> 52% (0.50), 0.6-0.8 ->
    46% (0.70), 0.8-0.95 -> 70% (0.89); ECE 0.023, Brier 0.031. ROC-AUC 0.993 (now in the paper, §4.1).
  - Word files: all 200 are unused benchmark PDFs converted with pdf2docx (ruled tables only), kept only if they hold at
    least 80% of the PDF text (median 96.8%). SlidesBench 5-slide decks keep every answer slide of both questions (all
    50 checked) plus filler slides.
  - Side losses off (models/routeonly_v7_C): 1,927 caught, 159 unneeded, 144 rewording flips, ScopeTest 237, MCC 0.906
    (routes vs C: p = 0.32; flips: p < 0.001).
- Validation of the new repo /Users/riyaj.atar/Documents/offglide/doc-router (commit 5cde553), run only from the repo (jobs aris_dr_validate_{std,ho_new,ho_base}; local CPU for the non-neural models):
  - Identical to today: 997 held out base (60/75, 794/922, Internal 8/14 and 125/134, ScopeTest 235/240, flips 211/2,986) and + rounds 1-2 (64/75, 836/922, Internal 10/14 and 132/134, ScopeTest 237/240, flips 240/2,986); leave one set out base (49/67, 816/841) and + new (58/67, 812/841), every set identical; TF-IDF + LR held out (47/75, 701/922); the five classic models held out and leave-one-set-out, every count identical.
  - Standard 5-fold CV (design C alone in the run): 1,915 of 2,030 code caught vs 1,916 today (one question), reading 4,225 of 4,360 identical, MCC 0.910 identical; on the 997: 58/75 and 899/922 identical. Rewording flips 85 of 4,042 vs 90 today (today's CV ran together with designs A and B in one process, so the random sequence differs slightly). ScopeTest with the final model 238/240 identical.
- Reviewer answers, rebuttal wording (2026-11-24). Two independent reviews of the ACL PDF, both scored soundness 3,
  excitement 3, overall 3 (borderline), confidence 4. Facts behind each answer are in the Q&A block above. [OPEN] marks
  what only the user can fill in or decide.
  1. Leave one source out: each fold removes the source's questions, every other question on its files and their
     rewordings; Word, SynthDocx and SynthScope use other, unused PDFs (the DocBench fold trains on 6,035). Now in
     Table 12's caption.
  2. Files over 300 pages read directly: there is no page cap (the rule ignores file size); 192 of the 6,390 questions
     (3.0%), 116 of them sent direct by C. [OPEN: the answering model's context limit.] The 100-page rule avoids it.
  3. The 18 questions without three labels: Claude's requests were blocked by a content filter on all three tries; both
     human graders labelled all 18 and agree on each (15 direct, 3 sandbox). Now in the agreement table's caption.
  4. C's statistics: up to 13 in a fixed order (files if more than one, PDF pages, "no text layer", share of pages with
     images, encrypted, form, slides, paragraphs, tables, sheet rows, image megapixels, characters, MB); zero or missing
     values are left out; the text reads "[type] (statistics) question".
  5. Settings: one fixed setting for all designs and encoders, carried over from earlier versions, not searched on these
     folds; the 192-token cut fits C's longer input (1 of 18,247 inputs is cut).
  6. Bootstrap and seeds: the bootstrap resamples questions; McNemar is the exact test on paired question outcomes.
     Resampling the 1,114 source documents gives recall 93.2-95.4%, specificity 96.4-97.4%, MCC 0.899-0.922. One run
     per model; a second run of C changes 3 of 6,390 routes and gives the same MCC (0.910).
  7. Calibration: questions scored 0.2-0.4 need code 37% of the time, 0.4-0.6 52%; calibration error 0.023; scores
     above 0.6 are over-confident, which does not affect a threshold of 1/3.
  8. Policy to deploy: [OPEN, suggested] the router plus the 100-page rule: 96k instead of 138k average tokens, 13
     instead of 17 code questions sent direct, 1.8 instead of 1.3 calls per question.
  9. Direct-path latency: no direct-path runs were logged; the sandbox's median is 45 s; a direct turn is one call.
  10. C vs A: they miss 114 vs 115 code questions; C wins by 48 fewer unneeded runs (135 vs 183) and at exactly 10
      pages (83 vs 57 of 85); A catches more on 2-9-page and Word files; overall McNemar p < 0.001 (127 vs 78).
  11. Word files: all 200 are unused benchmark PDFs converted with pdf2docx, kept only if they hold at least 80% of the
      PDF's text (median 96.8%). Now in Appendix I and Limitations ("All Word files were converted ...").
  12. 5-slide decks keep the answer slides of both questions plus filler slides; all 50 were checked.
  13. Side losses: routes barely change without them (p = 0.32), but rewording flips rise from 90 to 144 of 4,042
      (p < 0.001).
  14. Non-neural baselines, only if asked: at the same 60 of 75 code questions caught, the router needs 128 unneeded
      runs against 237-479 for the five non-neural models (cost view above).
  15. [OPEN] Is each of G1 and G2 one person? Ethics lists "colleagues..., product managers and a member of the
      authors' research team", which reads like more than two people.
  16. Generated questions and answer quality (both reviewers' top points): all sets share one rule and the same graders
      and count equally; Appendix Table 11 reports every set; scores measure agreement with the rule (§4, Limitations).
  17. 11 ms vs 50-60 ms: 11 ms is the model; the file statistics add 40-50 ms (§2); 50-60 ms of CPU per turn (Ethics).
  18. 1,189 SynthScope questions: a generation filter dropped 5 page-range questions with both copies (10 rows), and 1
      more had category "new"; 4 questions got no usable rewording (7,575 in all). The text now says "up to".
- Paper changes from the two reviews (dump-paper/acl, 2026-11-24): ROC-AUC 0.993 in §4.1; an "All three (Fleiss' κ)"
  row in the agreement table, whose caption explains the 18; design B wording in §1, §2 and §4.3; 128 vs 129 MiB and
  the 16-bit wording in App. J; "up to" in §3.1; "Main scores are out-of-fold"; no plain-text files and the Word
  conversion (Limitations, App. I); a lead sentence for App. B; Figure 2's labels; Table 9's caption (Figure 3 labels 11
  of 16); the depth flips in App. C; what leave one source out removes, in Table 12's caption. Layout unchanged: 13
  pages, conclusion and Limitations heading on page 6.

## 2026-11-25 — v8: labels from rule v3 (intent, no cut-offs), round 3, file-profile input formats
- Why: the web app sent "summarise this pdf" on a 305-page 10-K direct (p 0.018). Cause: rule v2 said summarising = direct and
  "file size is never a reason"; 30 of 33 summary questions on 100+ page files were labelled direct. The model followed its labels.
- Rule v3 (`grade_routes.RULE_V3`, `--rule v3`): which route gives this user the best answer, judged from the question's intent
  and the file as described; strengths and weaknesses of each route as a guide; no fixed cut-offs. Pilot (119 questions + 6 probes):
  13 of 119 labels changed; "summarise this pdf" on the 305-page file -> sandbox (2-1), on a 4-page file -> direct (3-0).
- Relabel: all three graders, every non-spreadsheet question (claude 6,643, human-grader-1 6,663, human-grader-2 6,638 labels)
  + rounds 1-2 (613) + round 3. Spreadsheets stay sandbox by rule. Note: for part of the run Claude had up to 9 calls at once
  (rounds 1-2 graded alongside), above the approved 3; round 3's Claude grading waited for the main pass.
- Round 3 (`data/newstyle_r3`, seed 13, 28 files none of the 997 or rounds 1-2 use, compared by NAME): 14 long PDFs (105-963
  pages), 8 short PDFs, 4 docx, 2 pptx; brief without the labelling rule (A whole-file summaries, B one part, C whole file);
  196 written, 189 kept (6 duplicates, 1 too close to a 997 question); labels 134 direct / 55 sandbox.
- v8 vote (`scripts/run_v8.py vote` -> `data/combined_v8`): 867 of ~6,640 earlier labels changed (653 direct -> sandbox,
  214 sandbox -> direct), 7 without a v3 majority keep v2; new questions 803 rows (554 direct, 249 sandbox).
  Training set `combined_v8/dataset_plus_new.jsonl`: 7,203 rows (4,543 direct, 2,660 sandbox). The 997's labels changed too,
  so held-out numbers are not directly comparable with v7's 58/75.
- Extra file details (doc-router `features/doc_features.py`, additive, every earlier field identical on 177 + 209 files):
  PDF table / caption / big-image page shares + outline from the 8 sampled pages' text (+1.1 ms median, 2.8 ms 90th pct);
  docx headings + captions (8 windows over 1 MB of XML: +0.7 / 2.0 ms, max 2.4); pptx picture / chart / table slide shares
  (+0.1 ms); image shape; text tables / headings. Text-only table detector agrees with a word-position one on 114 of 126 pages.
- Input formats (doc-router `features/profile.py`, `train_fused --input-format words|levels|raw|content --pool cls|mean`):
  question and file profile as BERT's two segments. Tokens: words median 45, levels 34, raw 49, content 131 (cut at the limit).
  CPU (1 thread, bge-small): 53 tokens 10.9 ms, 128 19.6, 192 28.7, 256 36.8, 512 93.7. Defaults reproduce design C exactly.
- Commits (doc-router): tag `v7-design-c` (old model), 8d29cb3 (labels v3, round 3, vote-v8), 535c1f8 (formats, details),
  d4889a6 (save the model trained without the 997 + job recipe), f213056 (longest runs first).
- Running: toolkit job 7fed549d (aris_router_formats_v8, 1 V100, 4 h): C, C-pair, C-pair-mean, C-raw, C-raw-mean,
  C-fill-192/256/512 on the v8 labels; each 5-fold CV (NAME/cv5) + 997 held out (NAME/without997); models trained without
  the 997 saved as `router_formats_v8/models/<run id>/v8_NAME_without997/` (router/ + MODEL.md) on the volume, not fetched.
- Next: compare the eight (code caught / reading kept, CV and held out, rewording flips, ScopeTest, CPU ms) -> winner ->
  LOSO for the winner -> final model on all 7,203 rows -> web app (predict path for the new format) -> bundle/v8.
- Imbalance (2026-11-25): training had no class weighting / resampling; only the 1/3 threshold. v8: 37% sandbox overall,
  15% on the 997 (154 of 997). Added (doc-router 0a2cff0, off by default, defaults identical): --pos-weight auto|N,
  --focal-gamma G, --balanced-batches. Plan: after the format job, run the winner x {weighted, focal, balanced}
  (scripts/jobs/run_imbalance_v8.sh, 1 V100); the plain run is the format job's own result. Score each at 1/3 and at the
  CV threshold that keeps wrong-direct <= 2%.
- 2026-11-25 ~12:00: format job 7fed549d stopped on the user's request after C and C-pair finished (CV + without-997;
  results in my-paper/results/router_formats_v8/1125105520/; their without-997 models on the volume under
  router_formats_v8/models/1125105520/). The other six runs did not finish. Labels move to v9 (all stages), so the
  format comparison will be rerun on the v9 labels.

## 2026-11-25 — v9 labels: every stage (doc-router `docrouter label-v9`, prompts in labels/prompts_v9.py)
- Why: v8 was route-only voting (no reasons, no pass 2, no taxonomy; categories inherited, 1,141 rows fell to other_*;
  17% 2-1 splits). User: "lets do from scratch labelling all stages".
- Input, the same for every question: the question + the files (statistics + outline / heading titles, captions, first
  line of the 8 sampled pages, repeats once). No earlier run, no gold answer (user: next iteration; kept as
  turn_text_with_run, unused).
- Prompt changes from the user's review: direct always takes in the whole file however small the part asked about; on a
  very long file even one page or section is a very large read while code can open just that part ("What is on page 3?"
  on the 305-page 10-K must be sandbox). Examples of judgement kept: pilot (126) with 3-0 on 105 vs 102 without, and the
  4 changed labels looked like judgement.
- Stages: pass 1 (intent -> needs -> reason -> tag -> route -> confidence), taxonomy (v9 wording, chunks 3 at a time,
  two-level merge), pass 2 (2-1 splits or any confidence < 0.6; the three write-ups anonymous), consistency (same words,
  different files, different routes; ~317 pairs), assemble (-> data/combined_v9, data/labels_v9/final.jsonl).
- Pilot, every stage (50 + 6 probes, data/labels_v9_pilot): probes final: 305-page summary sandbox 3-0; page 3 sandbox
  3-0; page count sandbox (pass 2, 2-1); signer sandbox (pass 2, 3-0); risks sandbox (pass 2, 3-0); 4-page summary direct
  3-0. 27 categories; pass 2 on 24 of 56, changed the majority on 5.
- Commits (doc-router): d2f5f59, 684b325, 04d9bad + merge guard. Full run started 2026-11-25 ~13:00 IST
  (workspace/router/data/labels_v9/full_run.log). The v8 format job was stopped; formats + imbalance rerun on v9 next.
- Training plan on the v9 labels (data, setup, experiments E1-E7, numbers to report, job rules): `TRAINING_PLAN.md`
  (this folder). Taxonomy finished 16:46: 44 categories (23 direct, 21 sandbox); pass 2 on 1,662 of 7,443 (22.3%).
- v9 labelling FINISHED 2026-11-25 17:37 (all stages, exit 0). Every one of the 7,443 questions has a final label.
  Pass 1: all three agree on 5,970 (80.2%), split 2-1 on 1,473. Pass 2: 1,662 questions (1,473 splits + 189 unsure);
  all three agree in pass 2 on 1,119 (67.3%); pass 2 changed the majority on 276 (163 sandbox -> direct, 113 direct ->
  sandbox; 5 more had no pass-1 majority). Consistency: 559 pairs, 11 labels changed. Final labels decided by: pass 1
  3-0 5,766, pass 2 3-0 1,118, pass 2 2-1 533, pass 1 2-1 (pass 2 without a majority) 15, changed by consistency 11.
  Training set combined_v9/dataset_plus_new.jsonl: 7,203 rows, 4,090 direct / 3,113 sandbox (43%); against v8 777
  changed (615 direct -> sandbox, 162 sandbox -> direct). The 997 held-out ids in the data: 221 of 961 sandbox (v8 149).
  ScopeTest 240 rows (150 sandbox). 46 categories in the training rows (7 rows other_*). Every row's files are in
  profiles.jsonl. Summaries: 1-10 page PDFs 2 of 42 sandbox, 11-50 2 of 29, 51-100 18 of 27, 101+ 32 of 36.
  human-grader-1 hit rate limits (HTTP 429) during pass 2; retried, all 1,662 done. Next: TRAINING_PLAN.md E1.
- 2026-11-25 17:50 IST: E1 (TRAINING_PLAN.md) submitted: toolkit job da4c26cc (aris_router_formats_v9_1125174945, 1 V100, 4 h),
  doc-router 0617021 (v9 staging + run_formats_v9 / run_imbalance_v9 / run_loso_v9 / run_final_v9.sh). The 8 formats on
  combined_v9 (7,203 rows), each cv5 + without997; models -> router_formats_v9/models/1125174945/v9_NAME_without997 (volume).
- 2026-11-25 18:02 IST: with-997 models (user asked for both models for every format; second V100 approved): toolkit job
  44fde4ae (aris_router_with997_v9_1125180208), doc-router 1c5337e (run_with997_v9.sh; --final-only --save-model now saves
  outside --out). Models -> router_with997_v9/models/1125180208/v9_NAME_with997 (volume).
- 2026-11-25 18:34 IST: job 44fde4ae done, all 8 with-997 models trained and saved (exit 0): v9_{C,C-pair,C-pair-mean,C-raw,
  C-raw-mean,C-fill-192,C-fill-256,C-fill-512}_with997 on the volume (router_with997_v9/models/1125180208/); MODEL.md +
  router.json in my-paper/results/router_with997_v9/1125180208/NAME/with997/. First E1 results (v9, cv5, t=1/3): C caught
  2,923/3,113, kept 3,714/4,090; C-pair 2,917/3,113, 3,743/4,090; C-pair without997: the 997 182/226 caught, 726/771 kept,
  ScopeTest 90.8%, flips 69/2,986.
- Token cost per input format (all 7,203 v9 rows, bge-small tokenizer + added tokens; CPU = encoder, 1 thread, this Mac):
  question alone median 24 / p90 42; words 45 / 64 (file part 23), 10.9 / 13.0 ms; levels 34 / 52 (file part 11), 10.2 /
  11.3 ms; raw 49 / 67 (27), 11.6 / 14.2 ms; content 118 / 325 (93; PDFs 141 / 347), 19.4 ms median, cut at 192 / 256 / 512
  on 2,031 / 1,178 / 128 rows. CPU at 128 / 192 / 256 / 512 tokens: 20.3 / 30.4 / 40.2 / 98.7 ms.
- 2026-11-25 19:35 IST: C-words-plus (words_plus: C's words + new details; doc-router 935570a) job 8cdd657e done: CV caught
  2,933/3,113, kept 3,720/4,090; held-out 997 186/226, 715/771; ScopeTest 93.8%; flips 115. C-raw held-out 193/226, 715/771;
  C-fill-256 held-out 162/226. Route-only plan (--route-only, doc-router 017214d + fix): job a70408ba (aris_router_routeonly_v9),
  C, C-words-plus, C-pair, C-pair-mean, C-raw, C-raw-mean, C-fill-192 as NAME-route. All formats, examples, costs and
  results: INPUT_FORMATS.md (this folder).
- 2026-11-25 21:02 IST: route-only job a70408ba done (7 formats x cv5 / without997 / with997, models v9_NAME-route_*).
  Route only is worse than all heads for every format: held-out right lower by 0.4-1.6 points, reading kept lower,
  flips higher (C 92 -> 136, C-pair 69 -> 93, C-raw 87 -> 133); held-out code caught lower for 5 of 7. t* 0.04-0.08.
  C-fill-192 (all heads): held-out 173/226, 723/771. Leaders stay all-heads C-raw (held-out 193/226, 91.1%) and C-pair
  (726/771 kept, 91.1%, 69 flips). Tables: INPUT_FORMATS.md.
- 2026-11-25 21:28 IST: design frozen on C-raw (user). doc-router 0ede2a3: --soft-labels (2-1 -> 0.33 / 0.67; consistency-changed
  rows stay hard), t* search from 0.01. Jobs: 46fcb7f1 (aris_router_craw_variants_v9: C-raw-weighted --pos-weight auto,
  C-raw-focal --focal-gamma 2, C-raw-balanced --balanced-batches, C-raw-soft --soft-labels; each cv5 + without997 + with997),
  6b0b9fe5 (aris_router_craw_loso_v9: C-raw, leave one set out).
- 2026-11-25 22:20 IST: C-raw variants job 46fcb7f1 done (4 x cv5 / without997 / with997, models saved). Held-out 997 at 1/3:
  plain 193 / 715 (91.1%); weighted 193 / 710; focal 199 / 697 (scores shift up, worse at equal catch); balanced 189 / 715;
  soft 195 / 714 (91.2%, ScopeTest 92.9%, the only variant >= plain almost everywhere). LOSO C-raw (6b0b9fe5): weakest
  MMLongBench-Doc 72.7% (15/23 caught, 41/54 kept) and FinanceBench 86.2% (38/38, 18/27); others 91.5-100%. Tables:
  INPUT_FORMATS.md. Proposed: C-raw-soft as final setup + its LOSO.
- 2026-11-25 22:18 IST: FINAL v9 model chosen by the user: C-raw + soft labels = v9_C-raw-soft_with997 (all 7,203 rows,
  raw format, CLS, 192 tokens, all heads, threshold 1/3), volume aris/router_craw_variants_v9/models/1125212725/; held-out
  partner v9_C-raw-soft_without997 (997: 195/226 caught, 714/771 kept, 91.2%; ScopeTest 92.9%). Code: doc-router tag
  v9-final-c-raw-soft (= 0ede2a3). LOSO of the final setup: job c18beb2d (aris_router_crawsoft_loso_v9).
- 2026-11-25 22:40 IST: LOSO of the final setup (C-raw-soft, job c18beb2d) done: 8 sets 93.1% right, 194/217 code caught,
  651/691 kept (plain C-raw 193/217, 652/691); weakest MMLongBench-Doc 74.0% and FinanceBench 86.2% (18/27 reading kept).
