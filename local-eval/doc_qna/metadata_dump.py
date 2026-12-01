"""One simple JSON with everything captured per question.

run_full_stack_eval.py rewrites ``<run folder>/metadata_dump.json`` after every
case. To build it from an existing results JSONL instead:

    python3 metadata_dump.py results/.../responses.xlsx.jsonl [out.json]

Shape:
    {"generated_at": "...", "count": N, "cases": [
        {"id", "conversation_id", "category", "query_type", "query",
         "gold_answer", "final_answer", "error",
         "files":            [file metadata: size, pages, text per page, ...],
         "sandbox_used", "sandbox_run_count", "sandbox_all_passed",
         "sandbox_runs":     [{code, description, stdout, stderr, exit_code, ...}],
         "classifier_decision",  (AO-v2 classifier's shadow verdict, for reference)
         "load_attachment_calls", "files_seen_by_service", "direct_calls",
         "skills_used", "provider", "latency_s", "elapsed_s", "run_number"}]}
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path


def dump_entry(r: dict) -> dict:
    events = r.get("gate_events") or []
    runs = r.get("runs") or []
    decisions = [e for e in events if e.get("event") == "classifier_decision"]
    return {
        "id": r.get("id"),
        "path": r.get("path", "sandbox"),
        "conversation_id": r.get("conversation_id", ""),
        "category": r.get("category"),
        "query_type": r.get("query_type"),
        "query": r.get("test_query"),
        "gold_answer": r.get("gold_standard"),
        "final_answer": r.get("final_answer"),
        "error": r.get("error"),
        "files": r.get("file_meta") or [],
        "sandbox_used": bool(runs),
        "sandbox_run_count": len(runs),
        "sandbox_all_passed": r.get("all_runs_passed"),
        "sandbox_runs": runs,
        "direct_calls": [e for e in events if e.get("event") == "direct_call"],
        "classifier_decision": decisions[-1] if decisions else None,
        "load_attachment_calls": [e for e in events if e.get("event") == "load_attachment"],
        "files_seen_by_service": [e for e in events if e.get("event") == "attachment_fetched"],
        "skills_used": r.get("skills_used"),
        "provider": r.get("provider"),
        "latency_s": r.get("qa_latency_s"),
        "elapsed_s": r.get("elapsed_s"),
        "run_number": r.get("run_number"),
    }


def write_dump(path: Path, records: list) -> None:
    """Atomic: write a temp file, then rename, so a crash never leaves half a JSON."""
    path = Path(path)
    doc = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "count": len(records),
        "cases": [dump_entry(r) for r in records],
    }
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    os.replace(tmp, path)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    src = Path(sys.argv[1])
    dst = Path(sys.argv[2]) if len(sys.argv) > 2 else src.parent / "metadata_dump.json"
    recs = [json.loads(line) for line in src.read_text(encoding="utf-8").splitlines() if line.strip()]
    write_dump(dst, recs)
    print(f"{len(recs)} cases -> {dst}")
