"""Build bundle/v7/: one self-contained folder with everything about router v7 (data, labels, votes, model, results,
code, report). Source files are hard-linked (no extra disk space). The graders appear only as
claude / human_grader_1 / human_grader_2. No gateway key, endpoint file or grader-calling script is copied.

    python build_bundle_v7.py [--report path/to/router_report.pdf] [--readme path/to/README.md]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
from pathlib import Path

ROUTER = Path(__file__).resolve().parent
DOC_QNA = ROUTER.parent
OUT = ROUTER / "bundle/v7"
WORK, MODEL = ROUTER / "data/combined_v7", ROUTER / "models/combined_v7"
CASES = ["cases.json", "cases_pdfbench_small.json", "cases_synthdoc.json", "cases_synth_sandbox.json", "cases_synth_direct.json",
         "cases_synth_sheets.json", "cases_synth_swap.json", "cases_slides_bench.json", "cases_synth_slides.json",
         "cases_docx_bench.json", "cases_synth_docx.json", "cases_synth_scope.json", "cases_scope_test.json"]
RENAME = (("gemini_flash", "human_grader_2"), ("gpt54", "human_grader_1"), ("gpt-5.4", "question-writer"), ("GPT-5.4", "question-writer"),
          ("OPENAI_MODEL", "WRITER_MODEL"), ("call_openai", "call_writer"), ("use_openai", "use_writer"),
          ('_endpoint("openai")', '_endpoint("writer")'), ('PROVIDERS["openai"]', 'PROVIDERS["writer"]'),
          ("Azure chat-completions shape", "chat-completions shape"))   # models are named by role in the bundle
RUNTIME = ["route_question.py", "predict_fused.py", "train_fused.py", "featurize.py"]   # route_question.py: one self-contained inference script
PIPELINE = ["labeler.py", "consistency.py", "gen_sandbox_questions.py", "gen_lookalike_direct.py", "gen_paraphrases.py",
            "make_synth_sheets.py", "gen_file_swap.py", "make_office_sets.py", "gen_office_questions.py", "make_scope_set.py",
            "export_csv.py", "compare_heads.py", "compare_arch.py", "score_router.py", "grader_agreement.py", "route_costs.py", "bench_arch.py",
            "bench_encoders.py", "build_bundle_v7.py"]
SCRATCH = Path("/private/tmp/claude-502/-Users-riyaj-atar-Documents-offglide-my-paper/46eda273-68d0-49e2-be93-563778bef4e1/scratchpad")
EXTRA_CODE = {ROUTER / "scripts/run_v7b.py": "pipeline/run_chain.py", SCRATCH / "encoder_job/run_encoders.sh": "pipeline/run_encoders.sh",
              **{ROUTER / "scripts/report" / f: "report/" + f for f in ("report_data_v7.py", "make_report_v7.py", "make_exec_report.py",
                                                         "make_readme_v7.py", "cost_per_question.py")}}


def link(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        if src.exists() and src.resolve() == dst.resolve():
            return
        dst.unlink()
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def renamed(text: str) -> str:
    for a, b in RENAME:
        text = text.replace(a, b)
    return text


def copy_text(src: Path, dst: Path, rename: bool = True) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    t = src.read_text(encoding="utf-8")
    dst.write_text(renamed(t) if rename else t, encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", type=Path, default=None)
    ap.add_argument("--readme", type=Path, default=None)
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    d = OUT / "data"
    # labelled data
    for f in ("all_cases.csv", "dataset_final.jsonl", "dataset_scopetest.jsonl"):
        copy_text(WORK / f, d / f)
    copy_text(WORK / "dataset_nosheet.jsonl", d / "dataset_train.jsonl")
    for f in ("pass1.jsonl", "recheck.jsonl", "excluded.jsonl"):
        copy_text(WORK / f, d / "labels" / f)
    tax = sorted(WORK.glob("taxonomy_v*.json"), key=lambda p: int(p.stem.rsplit("_v", 1)[1]))[-1]
    copy_text(tax, d / "labels" / tax.name)
    # graders: renamed, without the model field
    for gdir, sub in ((ROUTER / "data/graders_v2", ""),):
      for src, name in (("claude", "claude"), ("gpt54", "human_grader_1"), ("gemini_flash", "human_grader_2")):
        if not (gdir / f"{src}.jsonl").exists():
            continue
        rows = [json.loads(l) for l in (gdir / f"{src}.jsonl").read_text().splitlines() if l.strip()]
        best = {}
        for r in rows:
            if r.get("route"):
                best[r["id"]] = {"id": r["id"], "route": r["route"]}
        (d / "graders" / sub).mkdir(parents=True, exist_ok=True)
        (d / "graders" / sub / f"{name}.jsonl").write_text("".join(json.dumps(v) + "\n" for v in best.values()), encoding="utf-8")
    # cases, generated sources, rewordings
    for f in CASES:
        copy_text(DOC_QNA / f, d / "cases" / f)
    gen = {ROUTER / "data/synth_sandbox/raw.jsonl": "synth_sandbox_raw.jsonl", ROUTER / "data/synth_direct/raw.jsonl": "synth_direct_raw.jsonl",
           ROUTER / "data/synth_sheets/raw.jsonl": "synth_sheets_raw.jsonl", ROUTER / "data/synth_sheets/swap.jsonl": "synth_swap_raw.jsonl",
           ROUTER / "data/synth_office/synth_slides_raw.jsonl": "synth_slides_raw.jsonl",
           ROUTER / "data/synth_office/synth_docx_raw.jsonl": "synth_docx_raw.jsonl",
           ROUTER / "data/synth_office/synth_slides_decks.json": "synth_slides_decks.json",
           ROUTER / "data/synth_office/slides_bench_meta.json": "slides_bench_meta.json",
           ROUTER / "data/synth_office/docx_files.json": "docx_files.json", ROUTER / "data/synth_office/docx_conversions.jsonl": "docx_conversions.jsonl",
           ROUTER / "data/synth_office/zenodo_profile.jsonl": "zenodo_profile.jsonl",
           ROUTER / "data/synth_scope/raw.jsonl": "synth_scope_raw.jsonl", ROUTER / "data/synth_scope/files.json": "synth_scope_files.json"}
    for s, n in gen.items():
        if s.exists():
            copy_text(s, d / "generated" / n)
    for f in ("train.jsonl", "test.jsonl"):
        copy_text(ROUTER / "data/paraphrases_v6o" / f, d / "paraphrases" / f)
    # every file a question points to (hard links; same relative path as in the case files, under data/files/)
    seen = 0
    for f in CASES:
        for c in json.loads((DOC_QNA / f).read_text()):
            for p in (c.get("files") or [c.get("file_path")]):
                p = p.get("path") if isinstance(p, dict) else p
                if not p:
                    continue
                src = Path(p) if Path(p).is_absolute() else DOC_QNA / p
                if src.exists():
                    rel = src.resolve().relative_to(DOC_QNA.resolve()) if str(src.resolve()).startswith(str(DOC_QNA.resolve())) else Path(src.name)
                    dst = d / "files" / rel
                    if not dst.exists():
                        link(src, dst)
                        seen += 1
    # sources of the pptx / docx sets: the original files and the original benchmark records
    pdfbench = DOC_QNA / "dataset/pdfbench/unified"
    office = ROUTER / "data/synth_office"
    used_qa = set()
    for m in json.loads((office / "slides_bench_meta.json").read_text()):
        link(pdfbench / m["pdf"], d / "sources/slidevqa_decks_original" / Path(m["pdf"]).name)
    for f in json.loads((office / "docx_files.json").read_text()):
        link(pdfbench / f["pdf"], d / "sources/pdfs_converted_to_docx" / f["docx"].replace(".docx", ".pdf"))
    for f in ("cases_slides_bench.json", "cases_docx_bench.json"):
        used_qa |= {c["source"]["qa_id"] for c in json.loads((DOC_QNA / f).read_text())}
    recs = [r for r in json.loads((pdfbench / "full.json").read_text()) if r["qa_id"] in used_qa]
    (d / "sources").mkdir(parents=True, exist_ok=True)
    (d / "sources/benchmark_records_used.json").write_text(json.dumps(recs, indent=1, ensure_ascii=False), encoding="utf-8")
    (d / "sources/README.md").write_text(
        "# Sources of the PowerPoint and Word sets\n\n"
        "- `slidevqa_decks_original/`: the 50 SlideVQA decks (PDF, 20 slide images each) that SlidesBench rebuilt as .pptx at 5, 20 and "
        "80 slides (`../generated/slides_bench_meta.json` lists, per deck, the source PDF and the slides kept in the 5-slide copy; the "
        "80-slide copy appends 3 other SlideVQA decks).\n"
        "- Zenodo10K decks (SynthSlides) are used unchanged: `../files/router/data/synth_office/synth_slides/full/`; their title, licence "
        "and DOI are in `../generated/synth_slides_decks.json` and `../generated/zenodo_profile.jsonl` (Hugging Face dataset "
        "Forceless/Zenodo10K).\n"
        "- `pdfs_converted_to_docx/`: the 200 benchmark PDFs that DocxBench converted to .docx with pdf2docx (ruled tables only); "
        "`../generated/docx_conversions.jsonl` has the text kept per conversion.\n"
        "- `benchmark_records_used.json`: the original benchmark records (question, answer, answer pages) behind every SlidesBench and "
        "DocxBench question, from the unified PDF benchmark file.\n", encoding="utf-8")
    # AO-v2 run records: every sandbox-path run (answer, code, output, judge verdict) and every per-case trace
    runs_src = ROUTER / "runs/pdfbench_small/pdf/withskills"
    for f in runs_src.rglob("*"):
        if f.is_file():
            link(f, d / "runs/sandbox_runs" / f.relative_to(runs_src))
    for f in (DOC_QNA / "debug").iterdir():
        if f.is_file() and f.suffix in (".trace", ".sse"):
            link(f, d / "runs/traces" / f.name)
    stub = ROUTER / "data/combined_v3/run174_stub/metadata_dump.json"
    if stub.exists():
        copy_text(stub, d / "runs/internal_174_questions_metadata.json", rename=False)
    # model
    m = OUT / "models"
    if (m / "router").exists():
        shutil.rmtree(m / "router")
    MCR = ROUTER / "models/combined_v7_C/router"   # design C, the main model; design A kept next to it
    if (MCR / "heads.pt").exists():
        shutil.copytree(MCR, m / "router", copy_function=os.link, dirs_exist_ok=True)
        if (m / "router_design_A").exists():
            shutil.rmtree(m / "router_design_A")
        shutil.copytree(MODEL / "router", m / "router_design_A", copy_function=os.link)
    else:
        shutil.copytree(MODEL / "router", m / "router", copy_function=os.link)
    for f in ("meta.json", "metrics.json", "oof_predictions.jsonl", "paraphrase_predictions.jsonl"):   # design C's scores
        copy_text((MCR.parent if (MCR / "heads.pt").exists() else MODEL) / f, m / f, rename=False)
    # results
    r = OUT / "results"
    MC = ROUTER / "models/combined_v7_C"   # design C: the main results of the reports
    HC = ROUTER / ("models/compare_heads_v7_C" if (ROUTER / "models/compare_heads_v7_C/comparison.json").exists() else "models/compare_heads_v7")
    EC = ROUTER / ("models/encoder_study_v7_C" if (ROUTER / "models/encoder_study_v7_C").exists() else "models/encoder_study_v7")
    for s, n in ((MC / "paper/paper_metrics.json", "paper_metrics.json"), (MC / "grader_agreement.json", "grader_agreement.json"),
                 ((MC if (MC / "scope_test.json").exists() else MODEL) / "scope_test.json", "scope_test.json"),
                 ((MC if (MC / "scope_test.json").exists() else MODEL) / "scope_test_predictions.jsonl", "scope_test_predictions.jsonl"),
                 ((MC if (MC / "encoders_cpu.json").exists() else MODEL) / "encoders_cpu.json", "encoders_cpu.json"), (WORK / "route_costs.jsonl", "route_costs.jsonl"),
                 (WORK / "route_costs_summary.json", "route_costs_summary.json"), (ROUTER / "data/aov2_prompt_sizes.json", "aov2_prompt_sizes.json"),
                 (HC / "comparison.json", "mlp_vs_trees.json"), (HC / "bench.json", "mlp_vs_trees_hosting.json"),
                 (MC / "int8_per_question.jsonl", "int8_per_question.jsonl"), (MC / "cost_per_question.json", "cost_per_question.json"),
                 (MC / "loso_metrics.json", "loso_metrics.json"), (MC / "token_lengths.json", "token_lengths.json"), (MC / "token_lengths.png", "token_lengths.png"),
                 (MC / "sampling_check/summary.json", "sampling_check_summary.json")):
        if s.exists():
            copy_text(s, r / n)
    arch = ROUTER / "models/arch_v7"   # BERT setups compared: 3 designs x (all 12 / last 4 / last 2 layers trained)
    if (arch / "comparison_all.json").exists():
        copy_text(arch / "comparison_all.json", r / "design_comparison/comparison_all.json", rename=False)
        for f in sorted((arch / "runs").rglob("*")):
            if f.is_file():
                copy_text(f, r / "design_comparison/runs" / f.relative_to(arch / "runs"), rename=False)
    for e in sorted(EC.iterdir()):
        if e.is_dir():
            for f in e.iterdir():
                copy_text(f, r / "encoder_study" / e.name / f.name, rename=False)
    # code
    c = OUT / "code"
    copy_text(DOC_QNA / "doc_features.py", c / "doc_features.py")
    for f in RUNTIME:
        copy_text(ROUTER / f, c / f)
    for f in PIPELINE:
        copy_text(ROUTER / f, c / "pipeline" / f)
    for s, n in EXTRA_CODE.items():
        if s.exists():
            copy_text(s, c / n)
    if a.report and a.report.exists():
        link(a.report, OUT / "router_detailed_report.pdf")
        if (OUT / "router_report.pdf").exists():
            (OUT / "router_report.pdf").unlink()
    copy_text(DOC_QNA / "claude_judge.py", c / "pipeline/claude_judge.py")
    ex = SCRATCH / "report/router_executive_report.pdf"
    if ex.exists():
        link(ex, OUT / "router_executive_report.pdf")
    if a.readme and a.readme.exists():
        copy_text(a.readme, OUT / "README.md", rename=False)
    total = sum(f.stat().st_size for f in OUT.rglob("*") if f.is_file())
    print(f"-> {OUT}  ({seen} source files linked; {total / 1e9:.2f} GB apparent size, hard links take no extra space)")


if __name__ == "__main__":
    main()
