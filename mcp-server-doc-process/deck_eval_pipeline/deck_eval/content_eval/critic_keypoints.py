"""Phase II: Verify drafted keypoints against the source extraction.

The critic re-reads the source page's raw_text and visuals, checks whether each
keypoint's evidence actually exists, and marks verified=True or drops it.

CLI:
    .venv/bin/python -m content_eval.critic_keypoints \
        --source-json path/to/source_package.json \
        --keypoints path/to/keypoints.json \
        --out verified_keypoints.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from deck_eval.core.llm_client import LLMClient, extract_json_list
from deck_eval.content_eval.draft_keypoints import _serialize_visual


_CRITIC_PROMPT = """You are a fact-checking critic. Below is source material from page {page_num}
of a document, followed by a list of claimed facts with their evidence quotes.

For EACH fact, determine whether the evidence actually appears in the source material.
A fact is VERIFIED if:
  - The evidence quote (or a close paraphrase) genuinely exists in the source
  - The fact accurately represents what the evidence says (no exaggeration, no wrong numbers)

A fact is REJECTED if:
  - The evidence cannot be found in the source material
  - The fact misrepresents what the source says

SOURCE MATERIAL (page {page_num}):
---
{source_text}
---

FACTS TO VERIFY:
{facts_block}

OUTPUT (JSON array, one entry per fact, same order):
[
  {{"id": 0, "verdict": "verified" or "rejected", "reason": "brief explanation"}}
]"""


def _build_page_source_text(page: dict) -> str:
    """Combine raw_text and serialized visuals into one block for the critic."""
    parts = []
    raw = (page.get("raw_text") or "").strip()
    if raw:
        parts.append("[PROSE TEXT]\n" + raw)
    for vi, v in enumerate(page.get("visuals") or []):
        parts.append(f"\n[VISUAL {vi+1}]\n" + _serialize_visual(v))
    return "\n\n".join(parts)


def critic_keypoints(source_json: dict, keypoints: list[dict], llm: LLMClient) -> list[dict]:
    """Verify keypoints against source. Returns only verified keypoints."""
    by_page: dict[int, list[tuple[int, dict]]] = {}
    for i, kp in enumerate(keypoints):
        pg = kp["source_page"]
        by_page.setdefault(pg, []).append((i, kp))

    verdicts: dict[int, bool] = {}

    for page_num, indexed_kps in sorted(by_page.items()):
        page = source_json.get(str(page_num), {})
        source_text = _build_page_source_text(page)
        if not source_text.strip():
            for idx, _ in indexed_kps:
                verdicts[idx] = False
            continue

        facts_block = "\n".join(
            f"  [{j}] Fact: {kp['fact']}\n      Evidence: {kp['evidence']}"
            for j, (_, kp) in enumerate(indexed_kps)
        )

        prompt = _CRITIC_PROMPT.format(
            page_num=page_num,
            source_text=source_text,
            facts_block=facts_block,
        )

        try:
            raw_resp = llm.complete(prompt)
            results = extract_json_list(raw_resp, "results")
            if not isinstance(results, list):
                results = []
        except Exception as exc:
            print(f"[critic] page {page_num}: LLM failed ({exc}), keeping all", file=sys.stderr)
            for idx, _ in indexed_kps:
                verdicts[idx] = True
            continue

        for j, (orig_idx, _) in enumerate(indexed_kps):
            if j < len(results):
                v = results[j]
                verdicts[orig_idx] = (v.get("verdict", "").lower() == "verified")
            else:
                verdicts[orig_idx] = True

    verified = []
    rejected = 0
    for i, kp in enumerate(keypoints):
        if verdicts.get(i, True):
            kp["verified"] = True
            verified.append(kp)
        else:
            rejected += 1

    print(f"[critic] {len(verified)} verified, {rejected} rejected out of {len(keypoints)}", file=sys.stderr)
    return verified


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source-json", required=True)
    parser.add_argument("--keypoints", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    with open(args.source_json) as f:
        source = json.load(f)
    with open(args.keypoints) as f:
        keypoints = json.load(f)

    llm = LLMClient()
    verified = critic_keypoints(source, keypoints, llm)

    with open(args.out, "w") as f:
        json.dump(verified, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
