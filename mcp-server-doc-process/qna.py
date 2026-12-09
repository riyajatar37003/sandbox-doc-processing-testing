"""Upload a document to the NextWave instance, ask a question, capture the answer and the sandbox trace."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from nextwave import NextWaveClient


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def extract_tool_runs(trace_dict: dict) -> list[dict]:
    """Bash/sandbox tool executions from an AIA trace: the code the agent ran against the uploaded file."""
    def _val(obj, field_name):
        v = obj.get(field_name, "")
        if isinstance(v, dict):
            return v.get("display_value") or v.get("value") or ""
        return str(v) if v else ""

    runs = []
    for task in trace_dict.get("tasks", []):
        if _val(task, "type").lower() != "tool":
            continue
        meta = task.get("metadata", {})
        meta_val = meta.get("value", meta.get("display_value", {}))
        if not isinstance(meta_val, dict) or meta_val.get("tool_name", "") != "bash":
            continue
        command = meta_val.get("inputs", {}).get("command", [])
        code = "\n".join(command) if isinstance(command, list) else str(command)
        out_fields = task.get("output", {}).get("value", {}).get("result", {}).get("Output Fields", {})
        stdout_raw = out_fields.get("output", "")
        stdout = "\n".join(stdout_raw) if isinstance(stdout_raw, list) else str(stdout_raw or "")
        runs.append({
            "run_index": len(runs) + 1,
            "status": _val(task, "status"),
            "duration_ms": _val(task, "execution_time_ms"),
            "code": code,
            "stdout": stdout,
            "stderr": str(out_fields.get("error", "") or ""),
            "exit_code": str(out_fields.get("exit_code", "")) or ("0" if out_fields.get("success") else ""),
        })
    return runs


def extract_all_tool_calls(trace_dict: dict) -> list[dict]:
    """Every tool task in the trace (bash and others): name, status, duration, raw inputs and outputs."""
    calls = []
    for task in trace_dict.get("tasks", []):
        t = task.get("type", "")
        if (t.get("display_value") or t.get("value") or "" if isinstance(t, dict) else str(t)).lower() != "tool":
            continue
        meta = task.get("metadata", {})
        meta_val = meta.get("value", meta.get("display_value", {}))
        calls.append({
            "tool_name": meta_val.get("tool_name", "") if isinstance(meta_val, dict) else "",
            "status": task.get("status"),
            "duration_ms": task.get("execution_time_ms"),
            "inputs": meta_val.get("inputs", {}) if isinstance(meta_val, dict) else {},
            "output": task.get("output"),
        })
    return calls


def ask_one(client: NextWaveClient, case: dict, fetch_trace: bool) -> dict:
    file_path = Path(case["file"])
    question = case["question"]
    cid = case["id"]
    log(f"[{cid}] uploading {file_path.name} and asking: {question[:80]}...")
    t0 = time.time()
    record: dict[str, Any] = {"id": cid, "answer": "", "error": "", "runs": [], "tool_calls": [], "trace": {}, "thread_id": "", "response_time_ms": 0, "elapsed_s": 0}
    try:
        thread_id = client.create_thread()
        record["thread_id"] = thread_id
        result = client.send_message(question, thread_id=thread_id, attachment_files=[str(file_path)])
        record["answer"] = result.response_text
        record["response_time_ms"] = result.response_time_ms
        if result.error:
            record["error"] = result.error
        if fetch_trace:
            trace = client.fetch_trace(thread_id).to_dict()
            record["trace"] = trace
            record["runs"] = extract_tool_runs(trace)
            record["tool_calls"] = extract_all_tool_calls(trace)
        log(f"[{cid}] answer: {len(record['answer'])} chars | sandbox runs: {len(record['runs'])}")
    except Exception as e:  # noqa: BLE001
        record["error"] = f"{type(e).__name__}: {e}"
        log(f"[{cid}] ERROR: {record['error']}")
    record["elapsed_s"] = round(time.time() - t0, 1)
    return record


def resolve_case_path(fp: str, cases_path: Path | None = None, base_dir: Path | None = None) -> Path:
    """A case's file may be absolute, or relative. Relative paths are resolved against
    --base-dir if given, else the cases file's own directory, then its parent (a
    scripts/cases.json usually points at dataset/... one level up), then the cwd."""
    p = Path(fp).expanduser()
    if p.is_absolute():
        return p
    roots = [base_dir] if base_dir else (
        [cases_path.parent, cases_path.parent.parent, Path.cwd()] if cases_path else [Path.cwd()])
    for root in roots:
        if root and (root / fp).is_file():
            return root / fp
    return (roots[0] / fp) if roots and roots[0] else p


def main() -> None:
    """CLI: ask one question about one file, or run a batch from a JSON file.

        python qna.py --file report.pdf --question "What is this about?"
        python qna.py --cases cases.json --out answers.json

    --cases takes a JSON list of {file, question} (optional: id, gold_standard). Keys
    test_query / gold_standard / file_path are also accepted, so a test-suite file works
    as-is. Answers are written to --out (default: output/qna_answers.json).
    """
    import argparse
    import json
    import os
    import sys

    here = Path(__file__).resolve().parent
    sys.path.insert(0, str(here))
    from dotenv import load_dotenv
    load_dotenv(here / ".env.instance")

    ap = argparse.ArgumentParser(description="Ask doc-qna about a document.")
    ap.add_argument("--file", help="document to ask about (pdf/docx/pptx/xlsx/image)")
    ap.add_argument("--question", help="the question to ask")
    ap.add_argument("--cases", help="JSON list of {file, question} to run as a batch")
    ap.add_argument("--out", help="write answers here (default: output/qna_answers.json for --cases)")
    ap.add_argument("--base-dir", help="resolve relative file paths in --cases against this directory "
                                       "(default: the cases file's dir, then its parent, then cwd)")
    ap.add_argument("--limit", type=int, help="with --cases: stop after N cases")
    ap.add_argument("--no-trace", action="store_true",
                    help="skip the agent trace (faster, but sandbox_runs is then always 0)")
    a = ap.parse_args()

    if a.cases:
        rows = json.loads(Path(a.cases).read_text())
        cases = []
        for i, r in enumerate(rows, 1):
            f = r.get("file") or r.get("file_path") or ""
            q = r.get("question") or r.get("test_query") or ""
            if not (f and q):
                continue
            f = str(resolve_case_path(f, Path(a.cases), Path(a.base_dir).expanduser() if a.base_dir else None))
            cases.append({"id": r.get("id") or f"case-{i}", "file": f, "question": q,
                          "gold_standard": r.get("gold_standard", "")})
            if a.limit and len(cases) >= a.limit:
                break
    elif a.file and a.question:
        cases = [{"id": "case-1", "file": a.file, "question": a.question, "gold_standard": ""}]
    else:
        ap.error("need --file and --question, or --cases")

    missing = [c["file"] for c in cases if not Path(c["file"]).expanduser().is_file()]
    if missing:
        sys.exit(f"file not found: {missing[0]}")

    import server as S  # noqa: E402 -- needs the env loaded first

    out = []
    for i, c in enumerate(cases, 1):
        if len(cases) > 1:
            log(f"[{i}/{len(cases)}] {c['id']}")
        rec = S._with_account(lambda cl, c=c: ask_one(
            cl, {"id": c["id"], "file": str(Path(c["file"]).expanduser()), "question": c["question"]},
            not a.no_trace))
        out.append({**c, "predicted": rec.get("answer", ""), "error": rec.get("error", ""),
                    "elapsed_s": rec.get("elapsed_s"), "sandbox_runs": len(rec.get("runs") or []),
                    "tool_calls": len(rec.get("tool_calls") or []), "runs": rec.get("runs") or []})
        if len(cases) == 1:
            print(f"\nERROR : {rec.get('error') or 'none'}")
            print(f"ANSWER: {rec.get('answer')}")
            print(f"elapsed_s: {rec.get('elapsed_s')} | sandbox runs: {len(rec.get('runs') or [])}"
                  f" | tool calls: {len(rec.get('tool_calls') or [])}")
            for r in rec.get("runs") or []:
                print(f"--- sandbox run {r['run_index']} ({r['status']}, {r['duration_ms']}ms) ---")
                print(r["code"])
                print("stdout:", r["stdout"][:400])

    dest = Path(a.out) if a.out else (Path("output/qna_answers.json") if len(cases) > 1 else None)
    if dest:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps(out, indent=2, ensure_ascii=False))
        ok = sum(1 for r in out if r["predicted"] and not r["error"])
        print(f"\n{ok}/{len(out)} answered -> {dest}")


if __name__ == "__main__":
    main()
