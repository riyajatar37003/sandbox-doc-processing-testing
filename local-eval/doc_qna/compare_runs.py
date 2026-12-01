"""Compare a sandbox run and a direct run of the same cases, and label each case.

    python3 compare_runs.py --sandbox S_DIR [S_DIR ...] --direct D_DIR [D_DIR ...] [--out DIR] [--no-judge]

Each dir is a run folder written by run_full_stack_eval.py (plain runs for
--sandbox, --direct runs for --direct); several folders per side are merged. Both answers of every case are scored against the gold answer by
the Claude judge (claude_judge.call_judge, the endpoint from
diagram2graph/src/netlist_extract.py). Run under Python 3.10+ (the macOS system
Python 3.9 is built on LibreSSL, which some gateways reject):

    uv run --no-project --python 3.13 --with requests python compare_runs.py --sandbox S_DIR --direct D_DIR

Label per case:
    direct call failed (infra error, no answer) -> direct_error  (excluded: says nothing about the model)
    direct answer correct                       -> direct
    direct wrong, sandbox right                 -> sandbox
    both wrong                                  -> drop    (routing cannot fix it)
    not judged                                  -> unjudged

Writes to --out (default: the first direct run dir):
    comparison.json  per case: both answers, both verdicts, label, latency, file info
    labels.jsonl     one line per case: query + file features + label (training data)
and prints accuracy for both paths, overall and per category.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
JUDGE_CHUNK = 8

FILE_FEATURES = ("name", "ext", "family", "mime", "size_bytes", "pages", "text_layer_ratio", "image_page_ratio",
                 "est_text_chars", "encrypted", "is_form", "sheet_count", "rows_total", "rows_max", "slides",
                 "paragraphs", "tables", "text_chars_total", "cols", "width", "height")


def load_cases(run_dirs: list) -> dict:
    cases = {}
    for run_dir in run_dirs:
        dump = Path(run_dir) / "metadata_dump.json"
        if not dump.exists():
            sys.exit(f"no metadata_dump.json in {run_dir}")
        cases.update({c["id"]: c for c in json.loads(dump.read_text(encoding="utf-8"))["cases"]})
    return cases


def judge(items: list) -> dict:
    """items: [(key, question, answer, gold)] -> {key: True | False | None}."""
    sys.path.insert(0, str(HERE))
    from claude_judge import call_judge

    verdicts = {}
    todo = [i for i in items if (i[2] or "").strip()]
    for key, *_ in items:
        verdicts[key] = None if key in {t[0] for t in todo} else False  # empty answer = wrong
    for start in range(0, len(todo), JUDGE_CHUNK):
        chunk = todo[start:start + JUDGE_CHUNK]
        try:
            evals = call_judge([{"case_id": k, "question": q, "bot_response": a, "gold_standard": g}
                                for k, q, a, g in chunk])
        except Exception as e:  # noqa: BLE001
            print(f"  judge chunk failed ({len(chunk)} answers left unjudged): {type(e).__name__}: {str(e)[:160]}")
            continue
        for ev in evals:
            key = str(ev.get("question_id"))
            if key in verdicts:
                verdicts[key] = bool(ev.get("is_correct"))
    return verdicts


def label_of(s_ok, d_ok) -> str:
    if d_ok is None or (s_ok is None and d_ok is False):
        return "unjudged"
    if d_ok:
        return "direct"
    return "sandbox" if s_ok else "drop"


def pct(n, d):
    return f"{n}/{d} ({100 * n / d:.0f}%)" if d else "-"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sandbox", nargs="+", type=Path, required=True, help="plain (sandbox) run folder(s)")
    ap.add_argument("--direct", nargs="+", type=Path, required=True, help="--direct run folder(s)")
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--no-judge", action="store_true", help="skip judging; every label becomes 'unjudged'")
    a = ap.parse_args()

    S, D = load_cases(a.sandbox), load_cases(a.direct)
    ids = sorted(set(S) & set(D))
    for name, only in (("sandbox", set(S) - set(D)), ("direct", set(D) - set(S))):
        if only:
            print(f"  {len(only)} case(s) only in the {name} run, skipped: {sorted(only)[:5]}")
    if not ids:
        sys.exit("no case ids in common")

    items = []
    for cid in ids:
        for tag, c in (("S", S[cid]), ("D", D[cid])):
            items.append((f"{cid}::{tag}", c.get("query") or "", c.get("final_answer") or "", c.get("gold_answer") or ""))
    verdicts = {} if a.no_judge else judge(items)

    rows = []
    for cid in ids:
        s, d = S[cid], D[cid]
        s_ok, d_ok = verdicts.get(f"{cid}::S"), verdicts.get(f"{cid}::D")
        f = (s.get("files") or d.get("files") or [{}])[0]
        dc = (d.get("direct_calls") or [{}])[-1]
        # An infra failure on the direct path (e.g. MOSAIC 4xx/5xx) is not evidence
        # that the model needed the sandbox, so it must never become a "sandbox" label.
        direct_failed = bool(dc.get("error")) or not (d.get("final_answer") or "").strip()
        rows.append({
            "id": cid,
            "category": s.get("category"),
            "query_type": s.get("query_type"),
            "query": s.get("query"),
            "gold_answer": s.get("gold_answer"),
            "label": "direct_error" if direct_failed else label_of(s_ok, d_ok),
            "sandbox": {"answer": s.get("final_answer"), "correct": s_ok, "latency_s": s.get("latency_s"),
                        "sandbox_runs": s.get("sandbox_run_count"), "error": s.get("error")},
            "direct": {"answer": d.get("final_answer"), "correct": d_ok, "latency_s": d.get("latency_s"),
                       "direct_call_made": bool(d.get("direct_calls")), "direct_call_error": dc.get("error"),
                       "sandbox_runs": d.get("sandbox_run_count"), "error": d.get("error")},
            "file": {k: f.get(k) for k in FILE_FEATURES if f.get(k) is not None},
            "n_files": len(s.get("files") or []),
        })

    out = a.out or a.direct[0]
    out.mkdir(parents=True, exist_ok=True)
    (out / "comparison.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    with (out / "labels.jsonl").open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps({"id": r["id"], "query": r["query"], "category": r["category"],
                                 "n_files": r["n_files"], **r["file"], "label": r["label"]},
                                ensure_ascii=False, default=str) + "\n")

    # ---- report
    def acc(rs, side):
        # Failed direct calls never produced an answer, so they are reported as a
        # separate error count instead of being scored as wrong answers.
        failed = sum(1 for r in rs if side == "direct" and r["label"] == "direct_error")
        scored = [r for r in rs if r[side]["correct"] is not None
                  and not (side == "direct" and r["label"] == "direct_error")]
        score = pct(sum(r[side]["correct"] for r in scored), len(scored))
        return f"{score} +{failed} err" if failed else score

    def avg(rs, side):
        v = [r[side]["latency_s"] for r in rs if r[side]["latency_s"] is not None]
        return f"{sum(v) / len(v):.1f}s" if v else "-"

    groups = defaultdict(list)
    for r in rows:
        groups[r["category"]].append(r)
    print(f"\n{'':18} {'sandbox ON':>16} {'direct (OFF)':>16} {'avg latency S / D':>20}")
    print(f"{'ALL (' + str(len(rows)) + ')':18} {acc(rows, 'sandbox'):>16} {acc(rows, 'direct'):>16} "
          f"{avg(rows, 'sandbox') + ' / ' + avg(rows, 'direct'):>20}")
    for cat, rs in sorted(groups.items()):
        print(f"{cat + ' (' + str(len(rs)) + ')':18} {acc(rs, 'sandbox'):>16} {acc(rs, 'direct'):>16} "
              f"{avg(rs, 'sandbox') + ' / ' + avg(rs, 'direct'):>20}")
    counts = defaultdict(int)
    for r in rows:
        counts[r["label"]] += 1
    print("\nlabels: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    leaked = [r["id"] for r in rows if r["direct"]["sandbox_runs"]]
    if leaked:
        print(f"WARNING: direct run used the sandbox for {leaked} -- the direct switch did not apply")
    print(f"\n-> {out / 'comparison.json'}\n-> {out / 'labels.jsonl'}")


if __name__ == "__main__":
    main()
