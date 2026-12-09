#!/usr/bin/env python3
"""Ask doc-qna the test-suite questions, then grade the answers with the LLM judge.

Pipeline:
    test suite (test_query + gold_standard)
      -> qna.ask_one   : the agent reads the PDF in its sandbox and answers
      -> judge.judge_all : is the answer semantically equivalent to gold_standard?
      -> <out>/qna_eval_results.json + a printed accuracy summary

Usage:
    .venv/bin/python run_qna_eval.py --suite test-dataset/synthdocbench_test_suite_generated.json \\
        --limit 5 --out-dir output/qna_eval

    # only cases whose file lives in a given dataset folder, specific ids, or one query type
    .venv/bin/python run_qna_eval.py --suite <suite.json> --filter-path doc-qna-synthdocbench-dataset_v1 --limit 10
    .venv/bin/python run_qna_eval.py --suite <suite.json> --ids g0-1,g0-2
    .venv/bin/python run_qna_eval.py --suite <suite.json> --query-type A --limit 20

    # grade answers that were already produced (skip asking again)
    .venv/bin/python run_qna_eval.py --answers output/qna_eval/qna_answers.json

The judge is judge.py in this same folder. Both the agent and the judge need VPN.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load_cases(suite_path: Path, ids: set[str] | None, filter_path: str | None,
               query_type: str | None, limit: int | None,
               base_dir: Path | None = None) -> list[dict]:
    """Test-suite rows -> [{id, question, file, gold_standard}], skipping rows whose PDF is missing."""
    from qna import resolve_case_path
    rows = json.loads(suite_path.read_text())
    cases, missing = [], 0
    for i, r in enumerate(rows, 1):
        r.setdefault("id", f"case-{i}")
        # accept either the test-suite keys or plain ones, so a hand-written cases.json works
        q = r.get("test_query") or r.get("question") or ""
        gold = r.get("gold_standard") or r.get("answer") or r.get("ground_truth") or ""
        fp = r.get("file_path") or r.get("file") or ""
        if not (q and fp):
            continue
        if ids and r["id"] not in ids:
            continue
        if query_type and r.get("query_type") != query_type:
            continue
        if filter_path and filter_path not in (r.get("file_path") or ""):
            continue
        src = resolve_case_path(fp, suite_path, base_dir)
        if not src.is_file():
            missing += 1
            continue
        cases.append({"id": r["id"], "question": q, "file": str(src), "gold_standard": gold,
                      "query_type": r.get("query_type", ""), "category": r.get("category", "")})
        if limit and len(cases) >= limit:
            break
    if missing:
        log(f"skipped {missing} case(s) whose file_path does not exist on this machine")
    return cases


def ask_all(cases: list[dict], include_trace: bool, checkpoint: Path | None = None) -> list[dict]:
    """Run every case through the doc-qna agent. One failure does not stop the rest.

    checkpoint: a .jsonl file. Each finished case is appended as it completes, and cases
    already in it are not asked again -- so an interrupted multi-hour run resumes where it
    stopped. A case that ended in an error is NOT trusted from the checkpoint: it is asked
    again, since errors are usually transient."""
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env.instance")
    import server as S                      # noqa: E402 -- needs the env loaded first
    from qna import ask_one                 # noqa: E402

    done: dict[str, dict] = {}
    if checkpoint and checkpoint.exists():
        for line in checkpoint.read_text().splitlines():
            if line.strip():
                rec = json.loads(line)
                if rec.get("predicted") and not rec.get("error"):
                    done[rec["id"]] = rec
        if done:
            log(f"resuming: {len(done)}/{len(cases)} case(s) already answered in {checkpoint.name}")
    out = []
    for i, c in enumerate(cases, 1):
        if c["id"] in done:
            out.append(done[c["id"]])
            continue
        log(f"[{i}/{len(cases)}] {c['id']}: {c['question'][:70]}")
        # fetch_trace=True or runs/tool_calls come back empty -- that is how you confirm the
        # agent actually opened the PDF instead of answering from the filename.
        rec = S._with_account(lambda cl, c=c: ask_one(
            cl, {"id": c["id"], "file": c["file"], "question": c["question"]}, include_trace))
        out.append({**c, "predicted": rec.get("answer", ""), "error": rec.get("error", ""),
                    "elapsed_s": rec.get("elapsed_s"),
                    "sandbox_runs": len(rec.get("runs") or []),
                    "tool_calls": len(rec.get("tool_calls") or []),
                    "runs": rec.get("runs") or [] if include_trace else []})
        tail = out[-1]
        log(f"    {len(tail['predicted'])} chars | sandbox runs: {tail['sandbox_runs']}"
            + (f" | ERROR {tail['error']}" if tail["error"] else ""))
        if checkpoint:
            checkpoint.parent.mkdir(parents=True, exist_ok=True)
            with checkpoint.open("a") as fh:
                fh.write(json.dumps(tail, ensure_ascii=False) + "\n")
    return out


def judge(answers: list[dict], provider: str | None, chunk: int | None) -> list[dict]:
    """Grade predicted vs gold_standard with judge.py (this folder). Cases that errored are
    marked incorrect without being sent -- an empty answer is a pipeline failure, not a
    wrong answer."""
    import judge as J                       # noqa: E402 -- judge.py, next to this file

    if provider:
        J.PROVIDER = provider
    if chunk:
        J.CHUNK = chunk

    gradable = [a for a in answers if a["predicted"] and not a["error"]]
    skipped = [a for a in answers if not (a["predicted"] and not a["error"])]
    log(f"judging {len(gradable)} answer(s) with provider={J.PROVIDER}"
        + (f"; {len(skipped)} skipped (no answer / error)" if skipped else ""))

    graded = J.judge_all([{"id": a["id"], "question": a["question"],
                           "predicted": a["predicted"], "ground_truth": a["gold_standard"]}
                          for a in gradable]) if gradable else []
    by_id = {g["id"]: g for g in graded}

    results = []
    for a in answers:
        g = by_id.get(a["id"])
        if g is None:
            results.append({**a, "is_correct": False,
                            "explanation": a["error"] or "no answer produced",
                            "errors": [{"class": "pipeline_error",
                                        "explanation": a["error"] or "empty answer"}],
                            "warnings": []})
        else:
            results.append({**a, "is_correct": g["is_correct"], "explanation": g["explanation"],
                            "errors": g.get("errors") or [], "warnings": g.get("warnings") or []})
    return results


def summarise(results: list[dict]) -> dict:
    from collections import Counter
    n = len(results)
    correct = sum(1 for r in results if r["is_correct"])
    err_classes = Counter(e["class"] for r in results for e in (r.get("errors") or []))
    by_type: dict[str, dict] = {}
    for r in results:
        b = by_type.setdefault(r.get("query_type") or "?", {"total": 0, "correct": 0})
        b["total"] += 1
        b["correct"] += int(r["is_correct"])
    for b in by_type.values():
        b["accuracy"] = round(b["correct"] / b["total"], 4) if b["total"] else 0.0
    no_sandbox = [r["id"] for r in results if r.get("sandbox_runs") == 0 and not r.get("error")]
    return {"total": n, "correct": correct,
            "accuracy": round(correct / n, 4) if n else 0.0,
            "by_query_type": by_type, "error_classes": dict(err_classes),
            "answered_without_opening_the_file": no_sandbox}


def run_once(cases: list[dict], run_dir: Path, a) -> list[dict]:
    """One full ask + judge pass, saved under run_dir. Finished runs are reused, so re-running
    the same command after a crash continues instead of starting over."""
    run_dir.mkdir(parents=True, exist_ok=True)
    res_path = run_dir / "qna_eval_results.json"
    if res_path.exists():
        log(f"{run_dir.name}: already complete, reusing {res_path}")
        return json.loads(res_path.read_text())["results"]
    answers = ask_all(cases, include_trace=not a.no_trace,
                      checkpoint=run_dir / "qna_answers.partial.jsonl")
    (run_dir / "qna_answers.json").write_text(json.dumps(answers, indent=2, ensure_ascii=False))
    results = judge(answers, a.judge_provider, a.chunk)
    res_path.write_text(json.dumps({"summary": summarise(results), "results": results},
                                   indent=2, ensure_ascii=False))
    return results


def _stats(xs: list[float]) -> dict:
    import statistics
    return {"mean": round(statistics.mean(xs), 4),
            "std": round(statistics.stdev(xs), 4) if len(xs) > 1 else 0.0,
            "min": round(min(xs), 4), "max": round(max(xs), 4)}


def aggregate(all_results: list[list[dict]], out_dir: Path) -> dict:
    """Mean / std over runs: overall, per category, per query_type, and per case."""
    from collections import defaultdict
    n_runs = len(all_results)

    def is_err(r):
        return any(e.get("class") == "pipeline_error" for e in (r.get("errors") or []))

    per_run = []
    for k, res in enumerate(all_results, 1):
        n, c = len(res), sum(r["is_correct"] for r in res)
        perr = sum(1 for r in res if is_err(r))
        per_run.append({"run": k, "total": n, "correct": c, "pipeline_errors": perr,
                        "accuracy": round(c / n, 4) if n else 0.0,
                        # errors are crashes, not wrong answers -- this excludes them
                        "accuracy_excluding_errors": round(c / (n - perr), 4) if n - perr else None,
                        "answered_without_opening_the_file":
                            sum(1 for r in res if r.get("sandbox_runs") == 0 and not r.get("error"))})

    def grouped(key):
        out = {}
        groups = sorted({r.get(key) or "?" for res in all_results for r in res})
        for g in groups:
            accs = []
            for res in all_results:
                rs = [r for r in res if (r.get(key) or "?") == g]
                if rs:
                    accs.append(sum(r["is_correct"] for r in rs) / len(rs))
            out[g] = {"cases": sum(1 for r in all_results[0] if (r.get(key) or "?") == g), **_stats(accs)}
        return out

    verdicts = defaultdict(list)
    for res in all_results:
        for r in res:
            verdicts[r["id"]].append(bool(r["is_correct"]))
    rate = {i: sum(v) / len(v) for i, v in verdicts.items()}
    summary = {
        "runs": n_runs,
        "cases_per_run": len(all_results[0]),
        "accuracy": _stats([r["accuracy"] for r in per_run]),
        "accuracy_excluding_errors": _stats([r["accuracy_excluding_errors"] for r in per_run
                                             if r["accuracy_excluding_errors"] is not None] or [0.0]),
        "per_run": per_run,
        "by_category": grouped("category"),
        "by_query_type": grouped("query_type"),
        "case_stability": {
            "always_correct": sum(1 for x in rate.values() if x == 1.0),
            "always_wrong": sum(1 for x in rate.values() if x == 0.0),
            "flaky": sum(1 for x in rate.values() if 0.0 < x < 1.0),
            "flaky_ids": sorted((i for i, x in rate.items() if 0.0 < x < 1.0),
                                key=lambda i: rate[i]),
            "always_wrong_ids": sorted(i for i, x in rate.items() if x == 0.0),
        },
        "pass_rate_by_case": {i: round(x, 3) for i, x in sorted(rate.items())},
    }
    (out_dir / "summary_over_runs.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))

    acc = summary["accuracy"]
    print("\n" + "=" * 70)
    print(f"{n_runs} runs x {summary['cases_per_run']} cases")
    print(f"ACCURACY  mean {acc['mean']:.4f}  std {acc['std']:.4f}  (min {acc['min']:.4f}, max {acc['max']:.4f})")
    for r in per_run:
        print(f"  run {r['run']}: {r['correct']}/{r['total']} = {r['accuracy']:.4f}"
              f"   pipeline_errors={r['pipeline_errors']}  no_sandbox={r['answered_without_opening_the_file']}")
    for title, key in (("category", "by_category"), ("query_type", "by_query_type")):
        print(f"by {title}:")
        for g, v in summary[key].items():
            print(f"  {g:28s} n={v['cases']:3d}  mean {v['mean']:.4f}  std {v['std']:.4f}")
    st = summary["case_stability"]
    print(f"case stability: always-correct {st['always_correct']} | always-wrong {st['always_wrong']}"
          f" | flaky {st['flaky']}")
    print(f"\nsummary -> {out_dir / 'summary_over_runs.json'}")
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--suite", "--cases", dest="suite",
                    help="JSON list of cases. Keys: file|file_path, question|test_query, "
                         "gold_standard|answer|ground_truth (optional id, query_type)")
    ap.add_argument("--file", help="single case: the document")
    ap.add_argument("--question", help="single case: the question")
    ap.add_argument("--gold", help="single case: the expected answer (ground truth)")
    ap.add_argument("--answers", help="skip asking; grade this qna_answers.json instead")
    ap.add_argument("--ids", help="comma-separated case ids to run")
    ap.add_argument("--filter-path", help="only cases whose file_path contains this substring")
    ap.add_argument("--query-type", help="only cases with this query_type")
    ap.add_argument("--limit", type=int, help="stop after N cases (always use this first)")
    ap.add_argument("--base-dir", help="resolve relative file_path values against this directory "
                                       "(default: the cases file's dir, then its parent, then cwd)")
    ap.add_argument("--out-dir", default="output/qna_eval", help="default: output/qna_eval")
    ap.add_argument("--judge-provider", choices=["claude", "gpt4.1"],
                    help="judge gateway (default: judge.py's own PROVIDER)")
    ap.add_argument("--chunk", type=int, help="cases per judge call")
    ap.add_argument("--runs", type=int, default=1,
                    help="repeat the whole ask+judge pass N times and report mean/std (default 1). "
                         "Each run is saved in <out-dir>/run_K/ and re-running resumes.")
    ap.add_argument("--no-trace", action="store_true",
                    help="do not fetch the agent trace (faster, but sandbox_runs is then always 0)")
    a = ap.parse_args()

    single = bool(a.file or a.question or a.gold)
    if single and not (a.file and a.question and a.gold):
        ap.error("--file, --question and --gold must be given together")
    if not (a.suite or a.answers or single):
        ap.error("need --suite, or --file/--question/--gold, or --answers")

    out_dir = Path(a.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if a.answers:
        answers = json.loads(Path(a.answers).read_text())
        log(f"loaded {len(answers)} previously-produced answer(s)")
    elif single:
        src = Path(a.file).expanduser()
        if not src.is_file():
            sys.exit(f"file not found: {src}")
        answers = ask_all([{"id": "case-1", "question": a.question, "file": str(src),
                            "gold_standard": a.gold, "query_type": "", "category": ""}],
                          include_trace=not a.no_trace)
        (out_dir / "qna_answers.json").write_text(json.dumps(answers, indent=2, ensure_ascii=False))
    else:
        cases = load_cases(Path(a.suite), set(a.ids.split(",")) if a.ids else None,
                           a.filter_path, a.query_type, a.limit,
                           Path(a.base_dir).expanduser() if a.base_dir else None)
        if not cases:
            sys.exit("no cases matched (check --filter-path / --ids / that the PDFs exist)")
        log(f"{len(cases)} case(s) to ask")
        if a.runs > 1:
            all_results = []
            for k in range(1, a.runs + 1):
                log(f"===== run {k}/{a.runs} =====")
                all_results.append(run_once(cases, out_dir / f"run_{k}", a))
                aggregate(all_results, out_dir)        # running summary: usable after every run
            return
        answers = ask_all(cases, include_trace=not a.no_trace)
        (out_dir / "qna_answers.json").write_text(json.dumps(answers, indent=2, ensure_ascii=False))
        log(f"saved {out_dir / 'qna_answers.json'}")

    results = judge(answers, a.judge_provider, a.chunk)
    summary = summarise(results)
    (out_dir / "qna_eval_results.json").write_text(
        json.dumps({"summary": summary, "results": results}, indent=2, ensure_ascii=False))

    print("\n" + "=" * 70)
    print(f"accuracy: {summary['correct']}/{summary['total']} = {summary['accuracy']}")
    for qt, b in sorted(summary["by_query_type"].items()):
        print(f"  query_type {qt}: {b['correct']}/{b['total']} = {b['accuracy']}")
    if summary["error_classes"]:
        print("  error classes:", summary["error_classes"])
    if summary["answered_without_opening_the_file"]:
        print("  WARNING answered without opening the file:",
              summary["answered_without_opening_the_file"])
    print("=" * 70)
    for r in results:
        if not r["is_correct"]:
            print(f"\nINCORRECT {r['id']}: {r['question'][:70]}")
            print(f"  predicted: {str(r['predicted'])[:200]}")
            print(f"  expected : {str(r['gold_standard'])[:200]}")
            print(f"  why      : {r['explanation'][:300]}")
    print(f"\nfull results -> {out_dir / 'qna_eval_results.json'}")


if __name__ == "__main__":
    main()
