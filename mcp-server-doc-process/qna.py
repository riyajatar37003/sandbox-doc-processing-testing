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
