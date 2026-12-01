# Doc-QnA router: training plan on the v9 labels

Written 2026-11-25. The router sends each question about attached files to **direct** (the whole file goes to the model,
one answer) or **sandbox** (the model writes and runs code on the file). This plan lists every training experiment still
to run, in order, with the data, settings, commands and the numbers to report. History: `PROJECT_LOG.md` (same folder).

Code: the doc-router repo, `/Users/riyaj.atar/Documents/offglide/doc-router` (training = `src/docrouter/train/train_fused.py`,
CLI `docrouter train`). Data: `doc-router/workspace/router/data/`. GPU: one V100 through `scripts/gpu_submit.sh`
(which calls `my-paper/gpu/eai_gpu.sh`).

**Status 2026-11-25 22:18 IST:** formats compared (8 + C-words-plus, all heads and route only), design frozen on C-raw,
imbalance / soft-label variants run, **final model = C-raw + soft labels (`v9_C-raw-soft_with997`)**. LOSO of C-raw done; LOSO
of the final setup running (job c18beb2d). Results: `INPUT_FORMATS.md`. Still open: threshold (1/3 or t* 0.25), web app,
bundle/v9.

---

## 1. The labelled data to use

**Use only the v9 labels.** They are built by `docrouter label-v9 assemble` (the full run started 2026-11-25 ~13:00 IST;
log `workspace/router/data/labels_v9/full_run.log`). Do not start training before `assemble` has finished.

| File (under `doc-router/workspace/router/data/`) | What it is | Used for |
|---|---|---|
| `combined_v9/dataset_plus_new.jsonl` | the training rows: every non-spreadsheet question of v7 (minus ScopeTest) + new-question rounds 1-3, with the v9 route | training and 5-fold CV (staged as `data/dataset_v9.jsonl`) |
| `combined_v9/dataset_scopetest.jsonl` | ScopeTest: the same questions on copies of a file at different sizes; never trained on | extra evaluation (staged as `data/dataset_scopetest_v9.jsonl`) |
| `combined_v9/holdout_997_ids.txt` | the 997 held-out questions (doc_qna_174 "Internal" + benchmark questions) | the "without 997" runs |
| `combined_v9/profiles.jsonl` | file profiles for the levels / raw / content input formats (copied from v8: same files) | `--profiles` (staged as `data/profiles_v9.jsonl`) |
| `paraphrases_v6o/{train,test}.jsonl` | rewordings of the questions; each takes the label of its original row, so they follow v9 automatically | training (train) and rewording flips (test) |
| `labels_v9/final.jsonl` | per question: final route, how it was decided, category, every grader's pass-1 / pass-2 write-up | analysis, error look-ups |

What a v9 row carries: `route` (direct | sandbox), `category` (one of the 44 v9 categories, or `other_direct` /
`other_sandbox`), `label_source` (`v9 pass 1 (3-0)`, `v9 pass 2 (2-1)`, `... -> changed by consistency`), `votes`
(the deciding vote), `votes_v8` (the old vote, analysis only), `need_operation`, `need_scope`.

How the v9 labels were made (all three graders: claude, human-grader-1, human-grader-2; the same input for every question:
the question + the files' statistics and a little content, no earlier run or answer):
pass 1 (intent → needs → reason → tag → route → confidence) → taxonomy (15,582 tags → 44 categories) → pass 2 (1,662 of
7,443 questions: 2-1 splits or any confidence < 0.6; each grader decides again seeing the three write-ups) →
consistency (same wording, different files, different routes: justified?) → assemble. Spreadsheets are not labelled
and not trained on (sandbox by rule).

**Do not use:** `combined_v8/` or `combined_v7/` (older labelling rules), `labels_v9_pilot*` (pilot only).

**Status: labelling finished 2026-11-25 17:37 and step 0 passed.** 7,203 training rows (4,090 direct, 3,113 sandbox),
every row v9-labelled (5,610 from pass 1, 1,593 from pass 2), no row without a route; the 997 held-out ids in the data:
221 of 961 sandbox; ScopeTest 240 rows (150 sandbox); every row's files are in `profiles.jsonl`. Full numbers:
`PROJECT_LOG.md`, last v9 entry. Next: section 2, then E1.

### Step 0: checks before any training (local, no GPU)
1. `assemble` finished: `labels_v9/full_run.log` ends with `=== finished`.
2. Counts: rows in `combined_v9/dataset_plus_new.jsonl` (expected 7,203, the same rows as v8), direct / sandbox split,
   no row without a route; sandbox among the 997; rows by `label_source`.
3. Every row's files are in `combined_v9/profiles.jsonl` (key = the row's `paths` joined by "\n"), the ScopeTest rows
   too. If any are missing: `docrouter profiles --data combined_v9/dataset_plus_new.jsonl --data
   combined_v9/dataset_scopetest.jsonl --out combined_v9/profiles.jsonl`.
4. Write the counts into `PROJECT_LOG.md` (they replace the v8 counts as the base of every result).

---

## 2. Code to add before the first job (doc-router; commit before submitting, the job records the commit)

1. `scripts/gpu_submit.sh`, in the recipe staging block, next to the v8 lines:
   ```
   put data/combined_v9/dataset_plus_new.jsonl  data/dataset_v9.jsonl
   put data/combined_v9/dataset_scopetest.jsonl data/dataset_scopetest_v9.jsonl
   put data/combined_v9/profiles.jsonl          data/profiles_v9.jsonl
   put data/combined_v9/holdout_997_ids.txt     data/holdout_997_ids_v9.txt
   ```
2. `scripts/jobs/run_formats_v9.sh` and `scripts/jobs/run_imbalance_v9.sh`: copies of the v8 scripts with
   `dataset_v9.jsonl`, `dataset_scopetest_v9.jsonl`, `profiles_v9.jsonl`, `holdout_997_ids_v9.txt`, and saved-model names
   `v9_NAME_without997`. Keep the v8 scripts as they are.
3. `scripts/jobs/run_loso_v9.sh` (E5) and `scripts/jobs/run_final_v9.sh` (E6), commands below.
4. Every new kind of job: `EAI_DRY_RUN=1` first and read the spec.

---

## 3. The experiments, in order

Settings shared by every run (design C's, unchanged): encoder bge-small, all 12 layers trained, 4 epochs, batch 32,
lr 3e-5 (head 1e-3), threshold 1/3, `--ship text_feats --variants text_feats --paraphrases data/paraphrases_v6o
--profiles data/profiles_v9.jsonl`. No seed repeats.

Every run has two parts:
- **cv5** (`--cv-only`): 5-fold cross-validation grouped by file (a file's questions are all in one fold), all 7,203
  rows, the 997 included. Gives out-of-fold scores for every row.
- **without997** (`--holdout-ids data/holdout_997_ids_v9.txt --extra-eval data/dataset_scopetest_v9.jsonl`): trains on
  everything except the 997, their files and their rewordings; scores the 997 and ScopeTest. Saves the model
  (`--save-model`) on the cluster volume, outside `$OUT`, so it is never fetched.

### E1. Input formats (8 runs, one job, 1 V100, about 2-3 h)
Question: how should the question and the file details go into BERT?

| Run | `--input-format` | `--pool` | `--max-len` | What it is |
|---|---|---|---|---|
| C | words | cls | 192 | design C as shipped today: file statistics as words in front of the question |
| C-pair | levels | cls | 192 | question and file profile as BERT's two segments; each statistic one added level token (e.g. `<pages:200-499>`) |
| C-pair-mean | levels | mean | 192 | C-pair, output = mean of all tokens instead of the [CLS] token |
| C-raw | raw | cls | 192 | profile as marker tokens with the raw numbers (`[pages] 305 [text] ...`) |
| C-raw-mean | raw | mean | 192 | C-raw with mean pooling |
| C-fill-192 | content | cls | 192 | levels + the file's outline / captions / first line of sampled pages, cut at the limit |
| C-fill-256 | content | cls | 256 | the same, cut at 256 tokens |
| C-fill-512 | content | cls | 512 | the same, cut at 512 tokens |

`--max-len` is only a cut-off (padding is dynamic): CPU time depends on the real token count (median tokens: words 45,
levels 34, raw 49, content 131). Measured CPU (1 thread, bge-small): 53 tokens 10.9 ms, 128 19.6 ms, 192 28.7 ms,
256 36.8 ms, 512 93.7 ms.
```
cd /Users/riyaj.atar/Documents/offglide/doc-router
EAI_DRY_RUN=1 scripts/gpu_submit.sh --recipe run_formats_v9.sh      # read the spec
scripts/gpu_submit.sh --recipe run_formats_v9.sh                    # experiment router_formats_v9, PAR=4 runs at a time
"$EAI_GPU_SH" fetch router_formats_v9                               # small records only -> my-paper/results/router_formats_v9/
```

### E2. Pick the winner (no GPU)
Compare the eight on the numbers of section 4, on cv5 and on the 997. Order of importance:
1. sandbox questions caught (fewest wrong-direct), cv5 and the 997;
2. reading questions kept on direct (fewest wasted sandbox runs);
3. ScopeTest and rewording flips;
4. CPU ms at the run's median and 90th-percentile token count: the whole route decision must stay within about 20 ms
   on CPU (production has no GPU); a run over that cannot ship however good it is.
Write the table and the choice into `PROJECT_LOG.md`.

### E3. Class imbalance on the winner (one job, 1 V100, about 1 h)
The data has more direct than sandbox questions, and the 997 even fewer sandbox. Training so far used no weighting,
only the 1/3 threshold. Three variants (the plain run is E1's own result, not rerun):

| Run | Option | What it does |
|---|---|---|
| WIN-weighted | `--pos-weight auto` | a sandbox mistake costs (direct count / sandbox count) times a direct one |
| WIN-focal | `--focal-gamma 2` | training concentrates on the hard questions |
| WIN-balanced | `--balanced-batches` | every training batch half sandbox, half direct |
```
scripts/gpu_submit.sh --recipe run_imbalance_v9.sh WIN FORMAT POOL MAXLEN     # e.g. C-pair levels cls 192
```
Score each at the threshold 1/3 and at t* (the highest threshold with out-of-fold wrong-direct ≤ 2% of all rows).
Keep an option only if it catches more sandbox questions without a larger loss of reading questions; otherwise the
plain winner stays.

### E4. Soft labels from the vote (optional: proposed, not yet agreed; needs code)
Idea: a 2-1 question is less certain than a 3-0 one, so train on the share of sandbox votes (3-0 → 0 or 1, 2-1 → 0.33
or 0.67) instead of a hard 0/1. Needs a new `--soft-labels` option in `train_fused.py` (not written). Ask the user
before doing it; if agreed, one run on the E3 winner, scored like the others.

### E5. Leave one set out for the final setup (1 V100, about 1-1.5 h)
Question: does the router work on a question set it never saw? Each of the 8 sets with 50+ questions is held out in
turn (its files removed from training too).
```
docrouter train --data data/dataset_v9.jsonl --paraphrases data/paraphrases_v6o --out @OUT/loso_v9 \
  --threshold 0.3333333333 --ship text_feats --variants text_feats --input-format FMT --pool POOL --max-len LEN \
  --profiles data/profiles_v9.jsonl [imbalance option] --loso-only
```

### E6. Both models for every run (already part of E1 and E3)
Every format of E1 and every variant of E3 gets TWO saved models, each with a `MODEL.md` (data hash, code commit,
settings, results), on the cluster volume (never fetched):
- **`v9_NAME_without997`**: trained without the 997, their files and rewordings (from `run_formats_v9.sh` /
  `run_imbalance_v9.sh`); gives the held-out numbers.
- **`v9_NAME_with997`**: trained on all 7,203 rows + rewordings, the 997 included (`run_with997_v9.sh` for the 8 formats,
  job router_with997_v9; `run_imbalance_v9.sh` trains it for each imbalance variant).
The threshold is stored in each model's `router.json` (1/3); t* from E3 can be set there without retraining.

### E7. Ship (no GPU training)
1. Web app: the predict path for the winning input format (build the file profile with `docrouter.features.profile`,
   the added tokens come with the saved tokenizer). Check that it gives the same scores as training on a few files, and
   measure CPU ms end to end (file details + model).
2. Update the hosted app (toolkit job `aris_router_webapp`; open with `webapp/toolkit/tunnel.sh`).
3. `bundle/v9/`: self-contained (data, labels, results, code, report), as for v7.

Open choice (ask the user, not decided): fp16 (mixed precision) training on the V100: faster, numbers move slightly.

---

## 4. The numbers to report for every run

Counts as "X of N (Y%)". Sandbox = positive class.

| Number | Plain meaning |
|---|---|
| sandbox caught | of the questions labelled sandbox, how many the router sends to sandbox |
| reading kept | of the questions labelled direct, how many the router keeps on direct |
| wrong-direct | sandbox questions sent direct: the costly mistake (the answer comes from one read where code was needed) |
| wasted sandbox | direct questions sent to sandbox: slower and dearer, usually still answered |
| rewording flips | of the rewordings of the test questions, how many get a different route from their original |
| ScopeTest | accuracy on the same questions over different-size copies of a file |
| by agreement | accuracy on 3-0 questions vs 2-1 / pass-2 questions |
| input tokens | median and 90th percentile tokens per question |
| CPU ms | one thread, at the median and 90th-percentile token count |

Each at the threshold 1/3 and at t*, for cv5 (out-of-fold) and for the 997 held out.
Reports: v9 numbers only (no comparison with earlier label versions); graders named only claude, human-grader-1,
human-grader-2.

---

## 5. Rules for the jobs

- One V100 per job (`EAI_GPU_MODEL=V100`, the gpu_submit default). Ask the user before more than 1 GPU, more than 4 h for
  one job, or more than 8 GPU-hours in total (this plan: about 5-6).
- `EAI_DRY_RUN=1` first for every new kind of job. Only `gpu/eai_gpu.sh` (through `gpu_submit.sh`); touch only `aris_*`
  jobs.
- Trained models stay on the cluster volume; fetch only the small records. Never commit router data, runs or models.
- Never write tokens or passwords into files, commands or logs (`EAI_FORWARD_HF=1` forwards the HF token).
- After every job: fetch, write the results into `PROJECT_LOG.md`, then report. Reuse finished results; never retrain
  just to report numbers that already exist.
