"""Label captured doc-QnA cases with Claude: route (direct | sandbox) + reason category.

Input: harness run folders (each has metadata_dump.json; judge verdicts are read from
<run>/*/judge/judge_results.json when present). All state lives in --work, so every
step is resumable and new data only costs Claude calls for cases not labelled yet.

    python labeler.py --runs RUN [RUN ...] --work data/<name> pass1     # open labels, 1 call per new case
    python labeler.py --work data/<name> taxonomy [--rebuild]            # reason tags -> taxonomy_vN.json
    python labeler.py --runs RUN [RUN ...] --work data/<name> assign    # final labels + features -> dataset.jsonl
    python labeler.py --runs RUN [RUN ...] --work data/<name> all       # the three in order

    --direct-runs RUN ...   direct-path runs of the same cases; their answers are shown to Claude too

Files in --work:
    pass1.jsonl       per case: route, reason_tag (free-form, Claude's own name), reason, confidence
    taxonomy_vN.json  categories (name, route, definition, tags, counts, examples). The first build
                      is v1; later builds only map NEW tags (existing categories kept) unless --rebuild
    recheck.jsonl     Claude re-check of flagged cases against the taxonomy
    dataset.jsonl     training rows: question, text_input, group, paths, category, route, f_* features
    review.jsonl      cases for a human spot-check (all flagged + a random sample)
    excluded.jsonl    cases with no answer at all (e.g. file refused as too large) -- not labelled
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROUTER = Path(__file__).resolve().parent
DOC_QNA = ROUTER.parent
sys.path.insert(0, str(DOC_QNA))
sys.path.insert(0, str(ROUTER))

from claude_judge import OPENAI_MODEL, ContentFiltered, TruncatedReply, call_claude, call_openai, model_name, parse_json  # noqa: E402
from doc_features import features_from_path  # noqa: E402
from featurize import columns, feature_row, group_key, text_input  # noqa: E402

CODE_CHARS, OUT_CHARS, ANSWER_CHARS, GOLD_CHARS = 1500, 700, 800, 500
EXTEND_BATCH = 100            # new tags per call when extending an existing taxonomy
TAGS_PER_CALL = 200          # taxonomy is built in chunks beyond this many distinct tags
RECHECK_BELOW = 0.7          # pass-1 confidence below this -> Claude re-checks against the taxonomy
REVIEW_RANDOM = 15
UPLOAD_LIMIT_HINT_MB = 50    # files above this were refused by the platform in the 174-case run
_lock = threading.Lock()


# ---------------------------------------------------------------- io helpers

def load_jsonl(path: Path) -> list:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def append_jsonl(path: Path, rec: dict) -> None:
    with _lock, path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")


def write_jsonl(path: Path, recs: list) -> None:
    path.write_text("".join(json.dumps(r, ensure_ascii=False, default=str) + "\n" for r in recs), encoding="utf-8")


def latest_taxonomy(work: Path):
    found = sorted(work.glob("taxonomy_v*.json"), key=lambda p: int(re.search(r"_v(\d+)", p.name).group(1)))
    return json.loads(found[-1].read_text(encoding="utf-8")) if found else None


# ---------------------------------------------------------------- inputs

def load_runs(run_dirs: list) -> tuple:
    """-> ({case_id: case}, {case_id: judge verdict}) ; later runs override earlier ones."""
    cases, verdicts = {}, {}
    for d in run_dirs or []:
        d = Path(d)
        dump = d / "metadata_dump.json"
        if not dump.exists():
            sys.exit(f"no metadata_dump.json in {d}")
        for c in json.loads(dump.read_text(encoding="utf-8"))["cases"]:
            cases[c["id"]] = c
        for jr in d.glob("*/judge/judge_results.json"):
            for r in json.loads(jr.read_text(encoding="utf-8")):
                if r.get("is_correct") is not None:
                    verdicts[r["case_id"]] = bool(r["is_correct"])
    return cases, verdicts


def case_paths(cases_file: Path) -> dict:
    out = {}
    if cases_file.exists():
        for c in json.loads(cases_file.read_text(encoding="utf-8")):
            out[c["id"]] = [str((DOC_QNA / p) if not Path(p).is_absolute() else Path(p))
                            for p in (c.get("files") or [c["file_path"]])]
    return out


def case_files(case: dict, paths: list) -> list:
    """doc_features for every file of the case, recomputed from the local file so labels and
    training always use the production feature code. Falls back to what the run recorded."""
    seen = {e.get("name"): e.get("mimetype") or ""
            for e in case.get("files_seen_by_service") or [] if e.get("event") == "attachment_fetched"}
    if paths and all(Path(p).exists() for p in paths):
        return [features_from_path(p, mime=seen.get(Path(p).name, "")) for p in paths]
    return case.get("files") or []


AGENT_ERROR_REPLY = "I'm sorry, something went wrong"  # AO fallback when the LLM call fails


def excluded_reason(case: dict, files: list):
    if case.get("run_lost"):  # labelled from question + files + gold only (its run outputs are gone)
        return None
    answer = (case.get("final_answer") or "").strip()
    if answer.startswith(AGENT_ERROR_REPLY):
        return "agent error reply (LLM gateway failure), not a real answer"
    # On the sandbox path the agent can only read a PDF/office file by running code:
    # an answer with 0 sandbox runs means the file was never read.
    if (answer and case.get("path") == "sandbox" and not case.get("sandbox_run_count")
            and any(f.get("family") not in ("image", None) for f in files)):
        return "sandbox path answered with 0 sandbox runs (file not read)"
    if answer:
        return None
    big = [f.get("name") for f in files if (f.get("size_bytes") or 0) > UPLOAD_LIMIT_HINT_MB * 1e6]
    return f"no answer produced; file(s) over ~{UPLOAD_LIMIT_HINT_MB} MB: {big}" if big else "no answer produced"


# ---------------------------------------------------------------- prompts

FILE_KEYS = ("pages", "text_layer_ratio", "image_page_ratio", "est_text_chars", "encrypted", "is_form",
             "sheet_count", "rows_total", "rows_max", "slides", "paragraphs", "tables", "text_chars_total",
             "cols", "width", "height", "megapixels", "parse_error")


def file_line(f: dict) -> str:
    mb = (f.get("size_bytes") or 0) / 1e6
    bits = [f"{k}={f[k]}" for k in FILE_KEYS if f.get(k) not in (None, "")]
    if f.get("sheet_names"):
        bits.append(f"sheet_names={f['sheet_names'][:10]}")
    return f"- {f.get('name')} ({f.get('family')}, {mb:.2f} MB): " + ", ".join(bits)


def cut(text, n: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= n else text[:n] + f" …[{len(text) - n} more chars]"


def verdict_word(v) -> str:
    return {True: "CORRECT", False: "INCORRECT"}.get(v, "not judged")


def case_prompt(case: dict, files: list, verdict, direct_case: dict = None, direct_verdict=None) -> str:
    parts = [f"QUESTION:\n{(case.get('query') or '').strip()}", "ATTACHED FILES:\n" + "\n".join(file_line(f) for f in files)]
    runs = case.get("sandbox_runs") or []
    if case.get("run_lost"):
        parts.append("WHAT THE SANDBOX AGENT DID: " + (case.get("run_note") or "not available (this run's outputs were lost)"))
        if (case.get("gold_answer") or "").strip():
            parts.append(f"GOLD ANSWER:\n{cut(case.get('gold_answer'), GOLD_CHARS)}")
        return "\n\n".join(parts)
    if runs:
        lines = ["WHAT THE SANDBOX AGENT DID (today every turn uses the sandbox, even plain reading):"]
        for r in runs:
            lines.append(f"run {r.get('run_index')} — exit {r.get('exit_code')} — {r.get('description') or ''}")
            lines.append("code:\n" + cut(r.get("code"), CODE_CHARS))
            lines.append("output:\n" + cut(r.get("stdout") or r.get("stderr"), OUT_CHARS))
        parts.append("\n".join(lines))
    else:
        parts.append("WHAT THE SANDBOX AGENT DID: no sandbox runs")
    parts.append(f"FINAL ANSWER (sandbox path), judged {verdict_word(verdict)}:\n{cut(case.get('final_answer'), ANSWER_CHARS)}")
    if direct_case and (direct_case.get("final_answer") or "").strip():
        parts.append(f"DIRECT-PATH ANSWER (sandbox off, model given the raw file), judged {verdict_word(direct_verdict)}:\n"
                     f"{cut(direct_case.get('final_answer'), ANSWER_CHARS)}")
    parts.append(f"GOLD ANSWER:\n{cut(case.get('gold_answer'), GOLD_CHARS)}")
    return "\n\n".join(parts)


SIZE_NOTE = """File size and length are handled by a separate rule, not by you: files over the direct-path
limits are sent to the sandbox before the router runs. Assume the file(s) fit the direct path, however
many pages or MB they have, and judge only what the question needs. Never choose sandbox because a file
is long or large; length matters only when the question itself needs exact work over many items."""


def size_note(a) -> str:
    return "\n\n" + SIZE_NOTE if getattr(a, "no_size_rule", False) else ""


NEED_FIELDS = """
Also say what the question needs from the file, whatever the route:
evidence: where the answer lies in the file, one or more of "text", "table", "chart", "figure", "image",
  "form" (checkboxes, handwriting, filled fields), "layout" (page structure, headings, ordering),
  "metadata" (file properties, formatting, embedded objects), "none" (not answerable from the file).
operation: one of "lookup" (find a stated value or passage), "few_values_arithmetic" (compare or compute
  on a handful of values), "aggregate_many" (sum, average, sort, filter or group many rows or items),
  "count_many" (exact count of many items), "distinct_values", "summarise_explain" (summarise, explain,
  compare or synthesise content), "produce_or_modify_file", "other".
scope: "single_location" (one page, table, figure or passage), "few_pages", or "whole_document".
target: the place the question names explicitly (e.g. "Figure 18", "page 5", "Table 3", a sheet or
  section name), copied from the question; "" if none.
"""
NEED_JSON = ', "evidence": ["..."], "operation": "...", "scope": "...", "target": "..."'
NEED_KEYS = ("evidence", "operation", "scope", "target")


def pass1_system(max_pages: int, max_mb: float, size_rule: bool = True, need_fields: bool = False) -> str:
    limit = (f"- a file over the direct-path limits: more than {max_pages} pages or more than {max_mb:g} MB.\n"
             if size_rule else "")
    note = "" if size_rule else "\n" + SIZE_NOTE + "\n"
    need, need_json = (NEED_FIELDS, NEED_JSON) if need_fields else ("", "")
    return f"""You label turns of a document question-answering assistant, to train a router.
For each turn the router must choose one route:
- direct: the user's file(s) are given to the model as-is (PDF pages including images and scans, images,
  office files) and the model answers in one response. No code runs. The model can read, extract,
  summarise, explain and compare content, read tables and charts, and do arithmetic on a handful of
  numbers it can see.
- sandbox: the model writes and runs code against the file(s).

Choose sandbox only when the question needs something the model cannot do reliably by reading the file:
- exact computation over more values than can be done reliably by reading: counting, summing, averaging,
  sorting, filtering, grouping or deduplicating many rows or items;
- producing a new file (chart image, spreadsheet, CSV, document) or changing the file (split, merge,
  redact, convert, crop, fill a form);
{limit}Otherwise choose direct.
{note}
Judge what the QUESTION NEEDS, not what the agent did: the agent used the sandbox for every turn,
including turns where its code only printed the file's text. Use its code and output as evidence of what
the task involved. If an answer was wrong, still judge what the question needs.

reason_tag: a short snake_case name (2-5 words) for the kind of need. Make it general enough to apply to
other files and questions: say what was needed, never file names, entities or numbers from this case.
There is no fixed list; use the name that fits best.
reason: one sentence, specific to this case.
confidence: 0.0-1.0, how sure you are of the route.
{need}
Reply with JSON only:
{{"route": "direct" | "sandbox", "reason_tag": "...", "reason": "...", "confidence": 0.0{need_json}}}"""


TAXONOMY_SYSTEM = """You build the reason taxonomy for a router that sends document-QnA turns either
"direct" (the model answers from the raw file, no code) or to a "sandbox" (the model runs code).
You get reason tags that were written freely, one per turn, with how often each occurred, which route
the turns took and example reasons.

Group the tags into categories:
- merge tags that describe the same need, whatever the wording;
- keep needs apart when they route differently or would be handled differently;
- decide the number of categories yourself: as many as the data supports, no more;
- each category: snake_case name, route ("direct" or "sandbox", the route its turns should take),
  one-line definition;
- every input tag must appear in exactly one category's "tags".

Reply with JSON only:
{"categories": [{"name": "...", "route": "direct" | "sandbox", "definition": "...", "tags": ["...", ...]}]}"""

MERGE_SYSTEM = """You merge partial reason taxonomies (built on chunks of the same data) into one, for a
router that sends document-QnA turns "direct" (no code) or to a "sandbox" (code). Merge categories that
describe the same need; keep needs apart when they route differently or would be handled differently.
Every input category must appear in exactly one merged category's "members".

Reply with JSON only:
{"categories": [{"name": "...", "route": "direct" | "sandbox", "definition": "...", "members": ["<input category name>", ...]}]}"""

EXTEND_SYSTEM = """You extend an existing reason taxonomy for a router that sends document-QnA turns
"direct" (no code) or to a "sandbox" (code). Map each new tag to the existing category that describes the
same need. Only when none fits, add a new category (snake_case name, route, one-line definition) and map
the tag to it. Every new tag must be mapped.

Reply with JSON only:
{"assignments": {"<new tag>": "<category name>", ...},
 "new_categories": [{"name": "...", "route": "direct" | "sandbox", "definition": "..."}]}"""

RECHECK_SYSTEM = """You assign one document-QnA turn to a category of a router's reason taxonomy. The
router sends a turn "direct" (the model answers from the raw file, no code) or to a "sandbox" (the model
runs code). Judge what the question needs, not what the agent did (the agent used the sandbox for every
turn). If no category fits, answer "new" and propose a snake_case tag.

Reply with JSON only:
{"category": "<category name or new>", "new_tag": "<only when category is new>",
 "route": "direct" | "sandbox", "confidence": 0.0, "why": "one sentence"}"""


# ---------------------------------------------------------------- claude helpers

_LAST = threading.local()


def last_model() -> str:
    """Model that answered this thread's latest ask_json call."""
    return getattr(_LAST, "model", model_name())


def ask_json(system: str, user: str, max_tokens: int = 2000, attempts: int = 5):
    """Claude first. A request the gateway's content filter blocks for Claude (stopReason
    content_filtered, no output) goes to GPT-5.4 on the same gateway instead."""
    last, use_openai = None, False
    for i in range(attempts):
        try:
            if use_openai:
                _LAST.model = OPENAI_MODEL
                return parse_json(call_openai(system, user))
            _LAST.model = model_name()
            return parse_json(call_claude(system, user, max_tokens=max_tokens))
        except ContentFiltered as e:
            last = e
            if use_openai:
                raise  # blocked for both models
            use_openai = True
        except TruncatedReply as e:  # Fable's reasoning counts against max_tokens: give it more room
            last = e
            max_tokens *= 2
        except Exception as e:  # noqa: BLE001 -- retried, then reported by the caller
            last = e
            time.sleep(5 * (i + 1))
    raise last


def norm_tag(tag) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(tag or "").strip().lower()).strip("_")


def run_parallel(items: list, fn, workers: int, label: str) -> None:
    done = failed = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(fn, it): it for it in items}
        for fut in as_completed(futures):
            try:
                fut.result()
                done += 1
            except Exception as e:  # noqa: BLE001
                failed += 1
                print(f"  {label} failed for {futures[fut]}: {type(e).__name__}: {str(e)[:160]}")
            if (done + failed) % 10 == 0 or done + failed == len(items):
                print(f"  {label}: {done + failed}/{len(items)} ({failed} failed)")


# ---------------------------------------------------------------- pass 1

def do_pass1(a, cases, verdicts, dcases, dverdicts, paths) -> None:
    out = a.work / "pass1.jsonl"
    have = {r["id"] for r in load_jsonl(out)}
    excluded = {r["id"] for r in load_jsonl(a.work / "excluded.jsonl")}
    system = pass1_system(a.direct_max_pages, a.direct_max_mb, size_rule=not a.no_size_rule,
                          need_fields=a.need_fields)
    todo = []
    for cid, c in sorted(cases.items()):
        if cid in have or cid in excluded:
            continue
        files = case_files(c, paths.get(cid, []))
        why = excluded_reason(c, files)
        if why:
            append_jsonl(a.work / "excluded.jsonl", {"id": cid, "question": c.get("query"), "why": why,
                                                     "files": [f.get("name") for f in files]})
            continue
        todo.append((cid, case_prompt(c, files, verdicts.get(cid), dcases.get(cid), dverdicts.get(cid))))
    print(f"pass1: {len(have)} cached, {len(todo)} to label, model {model_name()}")

    def one(item):
        cid, user = item
        obj = ask_json(system, user, max_tokens=4000)
        route, tag = str(obj.get("route", "")).strip().lower(), norm_tag(obj.get("reason_tag"))
        if route not in ("direct", "sandbox") or not tag:
            raise ValueError(f"bad label {obj}")
        rec = {"id": cid, "route": route, "reason_tag": tag, "reason": str(obj.get("reason", ""))[:400],
               "confidence": float(obj.get("confidence", 0.5)), "model": last_model(), "ts": time.time()}
        if a.need_fields:
            ev = obj.get("evidence")
            rec["evidence"] = sorted({str(e).strip().lower() for e in (ev if isinstance(ev, list) else [ev]) if e})
            rec.update({k: str(obj.get(k) or "").strip() for k in ("operation", "scope", "target")})
        append_jsonl(out, rec)

    run_parallel([t[0] for t in todo], lambda cid: one(next(t for t in todo if t[0] == cid)), a.workers, "pass1")


# ---------------------------------------------------------------- taxonomy

def tag_stats(p1: list) -> dict:
    stats = defaultdict(lambda: {"count": 0, "routes": Counter(), "examples": []})
    for r in p1:
        s = stats[r["reason_tag"]]
        s["count"] += 1
        s["routes"][r["route"]] += 1
        if len(s["examples"]) < 3:
            s["examples"].append(r["reason"])
    return stats


def tag_payload(tags: list, stats: dict) -> str:
    return json.dumps([{"tag": t, "count": stats[t]["count"], "routes": dict(stats[t]["routes"]),
                        "examples": stats[t]["examples"]} for t in tags], ensure_ascii=False, indent=1)


def categories_for(tags: list, stats: dict) -> list:
    """One call per chunk of tags; chunks are merged in a final call. Missing tags get one retry."""
    chunks = [tags[i:i + TAGS_PER_CALL] for i in range(0, len(tags), TAGS_PER_CALL)]
    partial = []
    for chunk in chunks:
        cats = ask_json(TAXONOMY_SYSTEM, tag_payload(chunk, stats), max_tokens=32000)["categories"]
        missing = set(chunk) - {t for c in cats for t in c.get("tags", [])}
        if missing:
            cats += ask_json(TAXONOMY_SYSTEM, "These tags were left out; categorise them. You may reuse these "
                             f"category names: {[c['name'] for c in cats]}\n" + tag_payload(sorted(missing), stats),
                             max_tokens=16000)["categories"]
        partial.append(cats)
    if len(partial) == 1:
        return partial[0]
    flat = {f"{i}:{c['name']}": c for i, cats in enumerate(partial) for c in cats}
    merged = ask_json(MERGE_SYSTEM, json.dumps([{"name": k, "route": c["route"], "definition": c["definition"],
                                                  "example_tags": c.get("tags", [])[:8]} for k, c in flat.items()],
                                                ensure_ascii=False, indent=1), max_tokens=32000)["categories"]
    out = []
    for m in merged:
        tags_ = [t for k in m.get("members", []) if k in flat for t in flat[k].get("tags", [])]
        out.append({"name": m["name"], "route": m["route"], "definition": m["definition"], "tags": tags_})
    return out


def finalize_taxonomy(cats: list, stats: dict, p1: list, version: int, base_version) -> dict:
    tag_to_cat = {}
    for c in cats:
        c["name"] = norm_tag(c["name"])
        for t in c.get("tags", []):
            tag_to_cat.setdefault(norm_tag(t), c["name"])
    for t in stats:  # anything still unmapped lands in an explicit bucket instead of disappearing
        if t not in tag_to_cat:
            route = stats[t]["routes"].most_common(1)[0][0]
            name = f"unassigned_{route}"
            tag_to_cat[t] = name
            if name not in {c["name"] for c in cats}:
                cats.append({"name": name, "route": route, "definition": "tags the taxonomy step left unmapped", "tags": []})
    by_cat = defaultdict(list)
    for r in p1:
        by_cat[tag_to_cat[r["reason_tag"]]].append(r)
    categories = []
    for c in cats:
        rs = by_cat.get(c["name"], [])
        agree = sum(r["route"] == c["route"] for r in rs)
        categories.append({
            "name": c["name"], "route": c["route"], "definition": c["definition"],
            "tags": sorted({t for t, n in tag_to_cat.items() if n == c["name"]}),
            "count": len(rs), "route_agreement": round(agree / len(rs), 3) if rs else None,
            "examples": [r["reason"] for r in rs[:3]],
        })
    categories.sort(key=lambda c: (-c["count"], c["name"]))
    return {"version": version, "based_on": base_version, "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "model": model_name(), "n_cases": len(p1), "categories": categories, "tag_to_category": tag_to_cat}


def do_taxonomy(a) -> dict:
    p1 = load_jsonl(a.work / "pass1.jsonl")
    if not p1:
        sys.exit("no pass1 labels yet")
    stats = tag_stats(p1)
    base = latest_taxonomy(a.work)
    if base and not a.rebuild:
        new_tags = sorted(t for t in stats if t not in base["tag_to_category"])
        if not new_tags:
            print(f"taxonomy v{base['version']} already covers all {len(stats)} tags")
            return base
        print(f"extending taxonomy v{base['version']} with {len(new_tags)} new tags")
        cats = [{**c, "tags": list(c["tags"])} for c in base["categories"]]
        names = {c["name"]: c for c in cats}
        # one call per batch of tags: a single call with hundreds of tags comes back empty
        for i in range(0, len(new_tags), EXTEND_BATCH):
            batch = new_tags[i:i + EXTEND_BATCH]
            res = ask_json(EXTEND_SYSTEM + size_note(a), json.dumps({
                "existing_categories": [{"name": c["name"], "route": c["route"], "definition": c["definition"]}
                                        for c in names.values()],
                "new_tags": json.loads(tag_payload(batch, stats))}, ensure_ascii=False, indent=1), max_tokens=32000)
            for nc in res.get("new_categories", []):
                names.setdefault(norm_tag(nc["name"]), {"name": norm_tag(nc["name"]), "route": nc["route"],
                                                        "definition": nc["definition"], "tags": []})
            for t, cat in (res.get("assignments") or {}).items():
                if norm_tag(cat) in names:
                    names[norm_tag(cat)]["tags"].append(norm_tag(t))
            print(f"  taxonomy extend: {min(i + EXTEND_BATCH, len(new_tags))}/{len(new_tags)} tags", flush=True)
        cats = list(names.values())
        version, based_on = base["version"] + 1, base["version"]
    else:
        print(f"building taxonomy from {len(stats)} distinct tags over {len(p1)} cases")
        cats = categories_for(sorted(stats), stats)
        version, based_on = (base["version"] + 1 if base else 1), None
    tax = finalize_taxonomy(cats, stats, p1, version, based_on)
    path = a.work / f"taxonomy_v{version}.json"
    path.write_text(json.dumps(tax, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"-> {path}  ({len(tax['categories'])} categories)")
    for c in tax["categories"]:
        print(f"  {c['count']:4}  {c['route']:7}  {c['name']:38} {c['definition'][:80]}")
    return tax


# ---------------------------------------------------------------- assign

def do_assign(a, cases, verdicts, dcases, dverdicts, paths) -> None:
    tax = latest_taxonomy(a.work)
    if not tax:
        sys.exit("no taxonomy yet: run the taxonomy step first")
    cats = {c["name"]: c for c in tax["categories"]}
    p1 = {r["id"]: r for r in load_jsonl(a.work / "pass1.jsonl")}
    rc_path = a.work / "recheck.jsonl"
    recheck = {r["id"]: r for r in load_jsonl(rc_path) if r.get("taxonomy_version") == tax["version"]}
    tax_text = "\n".join(f"- {c['name']} [{c['route']}]: {c['definition']}" for c in tax["categories"])

    plan = {}
    for cid, c in sorted(cases.items()):
        r = p1.get(cid)
        if not r:
            continue
        cat = tax["tag_to_category"].get(r["reason_tag"])
        flags = []
        if cat is None:
            flags.append("tag_not_in_taxonomy")
        elif cats[cat]["route"] != r["route"]:
            flags.append("route_disagrees_with_category")
        if r["confidence"] < RECHECK_BELOW:
            flags.append("low_confidence")
        plan[cid] = (cat, flags)

    todo = [cid for cid, (_, flags) in plan.items() if flags and cid not in recheck]
    print(f"assign: taxonomy v{tax['version']}, {len(plan)} labelled cases, {len(todo)} to re-check")

    def one(cid):
        c = cases[cid]
        files = case_files(c, paths.get(cid, []))
        obj = ask_json(RECHECK_SYSTEM + size_note(a), f"TAXONOMY:\n{tax_text}\n\nTURN:\n"
                       + case_prompt(c, files, verdicts.get(cid), dcases.get(cid), dverdicts.get(cid)), max_tokens=4000)
        cat = norm_tag(obj.get("category"))
        rec = {"id": cid, "taxonomy_version": tax["version"], "category": cat if cat in cats else "new",
               "new_tag": norm_tag(obj.get("new_tag")), "route": str(obj.get("route", "")).lower(),
               "confidence": float(obj.get("confidence", 0.5)), "why": str(obj.get("why", ""))[:300],
               "model": last_model()}
        append_jsonl(rc_path, rec)
        recheck[cid] = rec

    run_parallel(todo, one, a.workers, "recheck")

    rows, review = [], []
    for cid, (cat, flags) in plan.items():
        c, r = cases[cid], p1[cid]
        files = case_files(c, paths.get(cid, []))
        source = "map"
        if flags and cid in recheck:
            cat, source = recheck[cid]["category"], "recheck"
        route = cats[cat]["route"] if cat in cats else (recheck.get(cid, {}).get("route") or r["route"])
        feats = feature_row(files, level=2)
        row = {
            "id": cid, "question": c.get("query"), "text_input": text_input(c.get("query"), files),
            "group": group_key(files), "paths": paths.get(cid, []), "files": [f.get("name") for f in files],
            "category": cat or "new", "route": route, "reason_tag": r["reason_tag"], "reason": r["reason"],
            "pass1_route": r["route"], "confidence": r["confidence"], "label_source": source, "flags": flags,
            "taxonomy_version": tax["version"], "sandbox_answer_correct": verdicts.get(cid),
            **{f"need_{k}": r[k] for k in NEED_KEYS if k in r},
            **{f"f_{k}": feats.get(k) for k in columns(2)},
        }
        rows.append(row)
        if flags:
            review.append(row)
    rest = [x for x in rows if not x["flags"]]
    review += random.Random(0).sample(rest, min(REVIEW_RANDOM, len(rest)))

    write_jsonl(a.work / "dataset.jsonl", rows)
    write_jsonl(a.work / "review.jsonl", [{k: x[k] for k in ("id", "question", "files", "category", "route", "reason",
                                                             "pass1_route", "confidence", "label_source", "flags")}
                                          for x in review])
    by_cat = Counter((x["category"], x["route"]) for x in rows)
    print(f"-> {a.work / 'dataset.jsonl'}  ({len(rows)} rows: "
          f"{sum(x['route'] == 'direct' for x in rows)} direct, {sum(x['route'] == 'sandbox' for x in rows)} sandbox)")
    for (cat, route), n in by_cat.most_common():
        print(f"  {n:4}  {route:7}  {cat}")
    print(f"-> {a.work / 'review.jsonl'}  ({len(review)} cases to spot-check)")


# ---------------------------------------------------------------- main

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["pass1", "taxonomy", "assign", "all"])
    ap.add_argument("--runs", nargs="*", default=[], help="sandbox-path run folders")
    ap.add_argument("--direct-runs", nargs="*", default=[], help="direct-path run folders of the same cases")
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--cases", type=Path, nargs="+", default=[DOC_QNA / "cases.json"],
                    help="case files mapping case ids to local files (several allowed)")
    ap.add_argument("--workers", type=int, default=1, help="parallel Claude calls (default: sequential)")
    ap.add_argument("--direct-max-pages", type=int, default=100)
    ap.add_argument("--direct-max-mb", type=float, default=30.0)
    ap.add_argument("--no-size-rule", action="store_true",
                    help="labels judge only what the question needs; file size is left to a separate rule")
    ap.add_argument("--need-fields", action="store_true",
                    help="pass 1 also labels evidence type, operation, scope and explicit target")
    ap.add_argument("--rebuild", action="store_true", help="taxonomy from scratch instead of extending the latest")
    a = ap.parse_args()
    a.work.mkdir(parents=True, exist_ok=True)

    cases, verdicts = load_runs(a.runs)
    dcases, dverdicts = load_runs(a.direct_runs)
    paths = {cid: p for f in a.cases for cid, p in case_paths(f).items()}
    if a.step in ("pass1", "all"):
        do_pass1(a, cases, verdicts, dcases, dverdicts, paths)
    if a.step in ("taxonomy", "all"):
        do_taxonomy(a)
    if a.step in ("assign", "all"):
        do_assign(a, cases, verdicts, dcases, dverdicts, paths)


if __name__ == "__main__":
    main()
