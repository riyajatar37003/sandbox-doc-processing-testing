"""Make labels consistent: near-identical questions that got opposite routes are re-labelled together.

Pass-1 labels are one call per case, so "How many pages does the report have in total?" can come back
sandbox and "How many pages does the report consist of?" direct. This finds such groups (bge-small
cosine >= --threshold between questions, routes differ), sends each group to Fable in ONE call with every
item's file stats, and asks for one rule applied to all of them. The route may still differ inside a group
when the questions or the files really need different things (12 rows vs 30,000 rows).

    python consistency.py --work data/combined_v5      # -> consistency.jsonl, dataset_consistent.jsonl

Offline label cleaning only: nothing here runs at routing time.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))   # doc_features.py lives in doc_qna/
from doc_features import features_from_path  # noqa: E402
from labeler import SIZE_NOTE, append_jsonl, ask_json, file_line, last_model, latest_taxonomy, load_jsonl, norm_tag, write_jsonl

MAX_GROUP = 12

SYSTEM = """You check the labels of a router that sends each turn of a document question-answering assistant
one of two ways:
- direct: the user's file(s) are given to the model as-is (PDF pages including images and scans, images,
  office files) and the model answers in one response. No code runs. The model can read, extract,
  summarise, explain and compare content, read tables and charts, and do arithmetic on a handful of
  numbers it can see.
- sandbox: the model writes and runs code against the file(s). Needed only for exact computation over
  more values than can be done reliably by reading (counting, summing, averaging, sorting, filtering,
  grouping or deduplicating many rows or items), or for producing a new file or changing the file.

""" + SIZE_NOTE + """

The turns below have near-identical questions, but separate labelling calls gave them different routes.
Label them together so that one rule decides all of them:
- give near-identical questions the same category, unless they really need different things: a different
  scope (one table or page vs the whole file), a different number of items, a file to produce or change,
  or files whose content makes the same question need exact work over many items (counting the rows of a
  12-row sheet can be done by reading; counting the rows of a 30,000-row sheet cannot);
- pick each turn's category from the taxonomy; the turn's route is that category's route.

Reply with JSON only:
{"rule": "one sentence: the rule you applied", "labels": [{"id": "...", "category": "<taxonomy category>", "why": "short"}]}"""


def embed(texts: list) -> np.ndarray:
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer("BAAI/bge-small-en-v1.5").encode(texts, normalize_embeddings=True, batch_size=128,
                                                                 show_progress_bar=False)


def groups_from(rows: list, thr: float) -> tuple:
    E = embed([r["question"] or "" for r in rows])
    S = E @ E.T
    route = np.array([r["route"] == "sandbox" for r in rows])
    iu = np.triu_indices(len(rows), 1)
    sims = S[iu]
    hit = (sims >= thr) & (route[iu[0]] != route[iu[1]])
    edges = sorted(zip(sims[hit], iu[0][hit], iu[1][hit]), reverse=True)
    taken, groups = set(), []
    for _, i, j in edges:
        if i in taken or j in taken:
            continue
        near = np.where((np.maximum(S[i], S[j]) >= thr))[0]
        near = [k for k in sorted(near, key=lambda k: -max(S[i, k], S[j, k])) if k not in taken and k not in (i, j)]
        g = [int(i), int(j)] + [int(k) for k in near[:MAX_GROUP - 2]]
        taken.update(g)
        groups.append(g)
    return groups, len(edges)


_FEATS = {}


def files_text(row: dict) -> str:
    lines = []
    for p in row.get("paths") or []:
        if p not in _FEATS:
            try:
                _FEATS[p] = file_line(features_from_path(p))
            except Exception as e:  # noqa: BLE001
                _FEATS[p] = f"- {Path(p).name}: unreadable ({type(e).__name__})"
        lines.append(_FEATS[p])
    return "\n".join(lines) or "- (no file)"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--threshold", type=float, default=0.80)
    ap.add_argument("--max-groups", type=int, default=450)
    a = ap.parse_args()
    rows = load_jsonl(a.work / "dataset.jsonl")
    tax = latest_taxonomy(a.work)
    cats = {c["name"]: c for c in tax["categories"]}
    tax_text = "\n".join(f"- {c['name']} [{c['route']}]: {c['definition']}" for c in tax["categories"])
    groups, n_edges = groups_from(rows, a.threshold)
    print(f"{len(rows)} rows, {n_edges} conflicting near-identical pairs, {len(groups)} groups "
          f"(sizes {dict(sorted(Counter(len(g) for g in groups).items()))}); labelling {min(len(groups), a.max_groups)}", flush=True)

    out = a.work / "consistency.jsonl"
    done = {r["group_key"] for r in load_jsonl(out)}
    for n, g in enumerate(groups[: a.max_groups], 1):
        key = "|".join(sorted(rows[i]["id"] for i in g))
        if key in done:
            continue
        turns = "\n\n".join(f"id: {rows[i]['id']}\nQUESTION: {rows[i]['question']}\nATTACHED FILES:\n{files_text(rows[i])}"
                            for i in g)
        try:
            obj = ask_json(SYSTEM, f"TAXONOMY:\n{tax_text}\n\nTURNS:\n{turns}", max_tokens=8000)
        except Exception as e:  # noqa: BLE001
            print(f"  group {n} failed: {type(e).__name__}: {str(e)[:160]}", flush=True)
            continue
        got = {str(l.get("id")): l for l in obj.get("labels", [])}
        for i in g:
            r, l = rows[i], got.get(rows[i]["id"], {})
            cat = norm_tag(l.get("category"))
            append_jsonl(out, {"group_key": key, "id": r["id"], "old_category": r["category"], "old_route": r["route"],
                               "category": cat if cat in cats else None,
                               "route": cats[cat]["route"] if cat in cats else None,
                               "why": str(l.get("why", ""))[:300], "rule": str(obj.get("rule", ""))[:300],
                               "model": last_model(), "ts": time.time()})
        if n % 10 == 0:
            print(f"  consistency: {n}/{min(len(groups), a.max_groups)} groups", flush=True)

    fix = {}
    for r in load_jsonl(out):
        if r.get("category"):
            fix[r["id"]] = r
    changed = Counter()
    for r in rows:
        f = fix.get(r["id"])
        if not f:
            continue
        if f["category"] != r["category"] or f["route"] != r["route"]:
            changed[f"{r['route']} -> {f['route']}"] += 1
            r.update({"category": f["category"], "route": f["route"], "label_source": "consistency",
                      "flags": list(r.get("flags") or []) + ["consistency"]})
    write_jsonl(a.work / "dataset_consistent.jsonl", rows)
    print(f"-> {a.work / 'dataset_consistent.jsonl'}  ({len(fix)} rows re-labelled in groups; changed: {dict(changed)})")
    print("consistency done", flush=True)


if __name__ == "__main__":
    main()
