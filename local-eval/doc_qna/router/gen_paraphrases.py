"""Rewordings of the router questions (GPT-5.4, same gateway endpoint), same meaning and same request.

    train: 1 rewording of every question -> training augmentation (it follows its original's fold)
    test:  3 rewordings of every real question + 300 generated ones -> robustness test (route flips),
           a separate generation, never trained on

    python gen_paraphrases.py --set train --workers 4     # -> data/paraphrases/train.jsonl
    python gen_paraphrases.py --set test --workers 4      # -> data/paraphrases/test.jsonl
"""

from __future__ import annotations

import argparse
import json
import random
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

from gen_sandbox_questions import BANNED, DOC_QNA, OPENAI_MODEL, ROUTER, ContentFiltered, call_openai, parse_json

OUT = ROUTER / "data/paraphrases"
REAL = ["cases.json", "cases_pdfbench_small.json", "cases_synthdoc.json"]
GENERATED = ["cases_synth_sandbox.json", "cases_synth_direct.json", "cases_synth_sheets.json"]
BATCH = 10

SYSTEM = """You reword questions that users asked a document question-answering assistant about their
attached file(s). For each question write {k} rewording(s), as different users might ask it.

Keep exactly the same meaning and the same request: the same items, pages, sheets, sections, scope,
numbers, names and requested output or answer format. Do not add, drop, narrow or widen any part of the
request, and do not answer it. Change the wording: vocabulary, sentence order, length and tone (terse,
casual, formal, polite, a question or an instruction). Each rewording must read clearly differently from
the original{and_each}. Never mention code, Python, scripts, a sandbox or tools.

Reply with JSON only:
{{"items": [{{"id": "<id>", "rewordings": ["...", ...]}}]}}"""

_lock = threading.Lock()


def foreign(s: str) -> bool:
    """Letters outside Latin (GPT-5.4 sometimes drifts into another script mid-sentence)."""
    return any(ord(ch) > 0x24F and not (0x2000 <= ord(ch) <= 0x20CF) and ch.isalpha() for ch in s)


def load(files: list) -> list:
    out = []
    for f in files:
        p = DOC_QNA / f
        if p.exists():
            out += [{"id": c["id"], "q": c["test_query"]} for c in json.loads(p.read_text(encoding="utf-8"))]
    return out


def select(which: str) -> list:
    if which == "train":
        return load(REAL) + load(GENERATED)
    gen = load(GENERATED)
    rng = random.Random(0)
    pick = []
    for prefix in ("SynthSandbox__", "SynthDirect__", "SynthSheets__"):
        g = [c for c in gen if c["id"].startswith(prefix)]
        pick += rng.sample(g, min(100, len(g)))
    return load(REAL) + pick


def one(batch: list, k: int) -> list:
    system = SYSTEM.format(k=k, and_each=" and from the other rewordings" if k > 1 else "")
    user = json.dumps([{"id": c["id"], "question": c["q"]} for c in batch], ensure_ascii=False, indent=1)
    obj = parse_json(call_openai(system, user))
    want = {c["id"]: c["q"] for c in batch}
    out = []
    for it in obj.get("items", []):
        cid = it.get("id")
        if cid not in want:
            continue
        seen = {want[cid].strip().lower()}
        for j, q in enumerate(it.get("rewordings") or []):
            q = str(q).strip()
            if (q and q.lower() not in seen and not (BANNED.search(q) and not BANNED.search(want[cid]))
                    and not (foreign(q) and not foreign(want[cid]))):
                seen.add(q.lower())
                out.append({"id": cid, "k": j, "question": q, "model": OPENAI_MODEL})
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", choices=["train", "test"], required=True)
    ap.add_argument("--workers", type=int, default=4)
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{a.set}.jsonl"
    k = 1 if a.set == "train" else 3
    done = {json.loads(l)["id"] for l in path.read_text(encoding="utf-8").splitlines() if l.strip()} if path.exists() else set()
    todo = [c for c in select(a.set) if c["id"] not in done]
    batches = [todo[i:i + BATCH] for i in range(0, len(todo), BATCH)]
    print(f"{a.set}: {len(done)} questions done, {len(todo)} to do in {len(batches)} calls, {k} rewording(s) each", flush=True)
    n = fail = 0
    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        futs = [ex.submit(one, b, k) for b in batches]
        for i, fut in enumerate(as_completed(futs), 1):
            try:
                recs = fut.result()
            except (ContentFiltered, Exception) as e:  # noqa: BLE001
                fail += 1
                print(f"  batch failed: {type(e).__name__}: {str(e)[:160]}", flush=True)
                continue
            with _lock, path.open("a", encoding="utf-8") as fh:
                for r in recs:
                    fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            n += len(recs)
            if i % 20 == 0 or i == len(batches):
                print(f"  {i}/{len(batches)} calls, {n} rewordings, {fail} failed", flush=True)
    print(f"-> {path}  {a.set} paraphrases done", flush=True)


if __name__ == "__main__":
    main()
