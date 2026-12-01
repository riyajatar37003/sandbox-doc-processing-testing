"""Recompute every case's file features with doc_features.py for an existing run.

For runs made before the harness switched to doc_features (the production-safe
feature code). Rewrites the run's responses.xlsx.jsonl files in place (the main
one and the per-category copies) and rebuilds metadata_dump.json.

    python3 refresh_features.py results/<label>/<withskills>/<timestamp>/ [--cases cases.json]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from doc_features import features_from_path  # noqa: E402
from metadata_dump import write_dump  # noqa: E402


def case_paths(cases_file: Path) -> dict:
    """case id -> file paths, resolved the same way run_full_stack_eval.py does."""
    out = {}
    for c in json.loads(cases_file.read_text(encoding="utf-8")):
        out[c["id"]] = [(HERE / p) if not Path(p).is_absolute() else Path(p) for p in (c.get("files") or [c["file_path"]])]
    return out


def refresh(records: list, paths: dict) -> int:
    changed = 0
    for r in records:
        files = paths.get(r.get("id"))
        if not files:
            continue
        seen = {e.get("name"): e.get("mimetype") or ""
                for e in r.get("gate_events") or [] if e.get("event") == "attachment_fetched"}
        r["file_meta"] = [features_from_path(p, mime=seen.get(p.name, "")) for p in files]
        changed += 1
    return changed


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir", type=Path)
    ap.add_argument("--cases", type=Path, default=HERE / "cases.json")
    a = ap.parse_args()

    paths = case_paths(a.cases)
    main_jsonl = a.run_dir / "responses.xlsx.jsonl"
    for jsonl in [main_jsonl, *sorted(a.run_dir.glob("*/responses.xlsx.jsonl"))]:
        if not jsonl.exists():
            continue
        records = [json.loads(line) for line in jsonl.read_text(encoding="utf-8").splitlines() if line.strip()]
        n = refresh(records, paths)
        jsonl.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8")
        print(f"{n}/{len(records)} cases refreshed -> {jsonl}")
        if jsonl == main_jsonl:
            # the JSONL is append-only per case; keep the last record per id, as the harness does
            latest = {r["id"]: r for r in records}
            write_dump(a.run_dir / "metadata_dump.json", list(latest.values()))
            print(f"rebuilt -> {a.run_dir / 'metadata_dump.json'}")


if __name__ == "__main__":
    main()
