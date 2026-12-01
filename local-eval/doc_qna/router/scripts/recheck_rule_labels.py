"""Focused re-check of labels against the written rule (rule v2).

For the given question ids, each of the three graders gets the same input as in grade_routes.py --rule v2 (question,
file statistics, run evidence) and the same rule, plus one extra instruction: name which numbered item of the rule
applies (or "direct") and the file's page/slide count, then the route. The new label is the majority of the three.

    python scripts/recheck_rule_labels.py IDS_FILE OUT_JSONL
"""

import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROUTER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROUTER))
sys.path.insert(0, str(ROUTER.parent))
import grade_routes as G  # noqa: E402

GR = {"claude": "claude", "human_grader_1": "gpt54", "human_grader_2": "gemini_flash"}
EXTRA = """

For each turn, apply the rule above step by step:
- pages: the number of pages (or slides) of the attached file, from the file statistics;
- clause: which numbered item of the rule makes it SANDBOX ("1", "2", "3" or "4"), or "direct" if none applies. Item 1
  needs 10 or more pages or slides; counting or listing a few items within fewer than 10 pages is direct.
- route: "sandbox" if a numbered item applies, else "direct".

You get several turns, each starting with a line "=== TURN <id> ===". Judge each turn on its own.
Reply with JSON only:
{"labels": [{"id": "<id>", "pages": <number>, "clause": "1" | "2" | "3" | "4" | "direct", "route": "direct" | "sandbox"}]}"""
G.SCHEMA = {"type": "OBJECT", "properties": {"labels": {"type": "ARRAY", "items": {
    "type": "OBJECT", "properties": {"id": {"type": "STRING"}, "pages": {"type": "NUMBER"},
                                     "clause": {"type": "STRING", "enum": ["1", "2", "3", "4", "direct"]},
                                     "route": {"type": "STRING", "enum": ["direct", "sandbox"]}},
    "required": ["id", "clause", "route"]}}}, "required": ["labels"]}


def ask(grader: str, turns: list) -> dict:
    provider, _ = G.GRADERS[grader]
    system = G.RULE_V2 + EXTRA
    user = "\n\n".join(f"=== TURN {t['id']} ===\n{t['prompt']}" for t in turns)
    for _ in range(G.RETRIES):
        try:
            text = (G.call_openai(system, user) if provider == "openai" else G.call_claude(system, user, 8000) if provider == "claude"
                    else G.call_gemini(provider, system, user))
            obj = G.parse_json(text)
            return {str(x.get("id")): x for x in (obj.get("labels") or [])}
        except Exception as e:  # noqa: BLE001
            err = str(e)[:200]
    return {"_error": err}


def main() -> None:
    ids = [l.strip() for l in Path(sys.argv[1]).read_text().splitlines() if l.strip()]
    out = Path(sys.argv[2])
    turns = [t for t in G.load_turns() if t["id"] in set(ids)]
    print(f"{len(turns)} of {len(ids)} turns found", flush=True)
    batches = [turns[i:i + 8] for i in range(0, len(turns), 8)]
    res = {g: {} for g in GR}
    with ThreadPoolExecutor(6) as ex:
        futs = {(g, i): ex.submit(ask, GR[g], b) for g in GR for i, b in enumerate(batches)}
        for (g, _), f in futs.items():
            res[g].update(f.result())
    rows = []
    for t in turns:
        votes = {g: (res[g].get(t["id"]) or {}).get("route") for g in GR}
        got = [v for v in votes.values() if v in ("direct", "sandbox")]
        top = Counter(got).most_common(1)[0] if got else (None, 0)
        rows.append({"id": t["id"], "votes": votes, "clauses": {g: (res[g].get(t["id"]) or {}).get("clause") for g in GR},
                     "pages": {g: (res[g].get(t["id"]) or {}).get("pages") for g in GR},
                     "route": top[0] if top[1] * 2 > len(got) else None})
    out.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    print(json.dumps({g: ("_error" in res[g]) for g in GR}), "->", out)


if __name__ == "__main__":
    main()
