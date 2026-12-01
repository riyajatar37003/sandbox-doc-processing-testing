"""Build the pptx and docx files (and their benchmark questions) for the router's office-file sets.

Runs in a separate venv with python-pptx, python-docx and pdf2docx, so the router venv's PyMuPDF (used by
doc_features) is never upgraded. No LLM here.

    slidevqa   SlideVQA decks (20 slide images each, already on disk, not used elsewhere) rebuilt as .pptx at
               5, 20 and 80 slides; the 5-slide copy keeps the answer slides, the 80-slide copy appends 3
               other decks. 2 SlideVQA questions per deck (no slide/page references) are asked on every size.
    zenodo     real .pptx decks from Zenodo10K (open licences, English, 5-200 slides), spread over slide counts;
               decks of 15+ slides also get a 5-slide copy. Writes each deck's slide titles and the text of
               the slides the question writer will see (the kept slides of the 5-slide copy).
    docx       unused text-layer PDFs from the benchmarks, converted to .docx with pdf2docx; a conversion
               is kept only if the docx holds at least 80% of the PDF's text. Up to 2 benchmark questions per
               file (no page references) with their answers, plus an excerpt for the question writer.

    python make_office_sets.py slidevqa|zenodo|docx
Outputs under data/synth_office/; benchmark cases in ../cases_slides_bench.json and ../cases_docx_bench.json.
"""

from __future__ import annotations

import io
import json
import random
import re
import shutil
import sys
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

ROUTER = Path(__file__).resolve().parent
DOC_QNA = ROUTER.parent
PDFBENCH = DOC_QNA / "dataset/pdfbench/unified"
OUT = ROUTER / "data/synth_office"
USED_CASES = ["cases.json", "cases_pdfbench_small.json", "cases_synthdoc.json", "cases_synth_sandbox.json",
              "cases_synth_direct.json"]
PAGE_REF = re.compile(r"\b(slides?|pages?|p\.)\s*\d|\b(slide|page)s?\b", re.I)
EN_WORDS = {"the", "and", "of", "to", "in", "for", "is", "with", "on", "are", "this", "that", "by", "from", "data"}
OPEN_LICENCES = re.compile(r"^(cc-by(-sa)?(-\d\.\d.*)?|cc-zero|cc-pddc|mit-license|apache2\.0|bsd-3-clause)$")


def rel(p: Path) -> str:
    return str(p.relative_to(DOC_QNA))


def used_files() -> set:
    out = set()
    for f in USED_CASES:
        for c in json.loads((DOC_QNA / f).read_text(encoding="utf-8")):
            for p in [c.get("file_path")] + [x.get("path") if isinstance(x, dict) else x for x in c.get("files") or []]:
                if p:
                    out.add(Path(p).name)
    return out


def bench() -> list:
    return json.loads((PDFBENCH / "full.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------- pptx helpers

def slide_texts(path: Path) -> list:
    """Per slide, in deck order: its text (shapes, groups and table cells), tables, pictures and charts."""
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    def walk(shapes, acc):
        for sh in shapes:
            if sh.shape_type == MSO_SHAPE_TYPE.GROUP:
                walk(sh.shapes, acc)
                continue
            if getattr(sh, "has_text_frame", False) and sh.has_text_frame and sh.text_frame.text.strip():
                acc["text"].append(sh.text_frame.text.strip())
            if getattr(sh, "has_table", False) and sh.has_table:
                acc["tables"] += 1
                acc["text"].append("\n".join(" | ".join(c.text.strip() for c in r.cells) for r in sh.table.rows))
            if getattr(sh, "has_chart", False) and sh.has_chart:
                acc["charts"] += 1
            if sh.shape_type == MSO_SHAPE_TYPE.PICTURE:
                acc["pictures"] += 1

    out = []
    for s in Presentation(str(path)).slides:
        acc = {"text": [], "tables": 0, "pictures": 0, "charts": 0}
        walk(s.shapes, acc)
        out.append({**acc, "text": "\n".join(acc["text"])})
    return out


def keep_slides(src: Path, dst: Path, keep: list) -> None:
    from pptx import Presentation
    prs = Presentation(str(src))
    lst = prs.slides._sldIdLst  # noqa: SLF001
    for i, sid in reversed(list(enumerate(list(lst)))):
        if i not in keep:
            prs.part.drop_rel(sid.rId)
            lst.remove(sid)
    dst.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(dst))


# ---------------------------------------------------------------- SlideVQA -> pptx

def slidevqa(n_decks: int = 50, per_deck: int = 2) -> None:
    import fitz
    from pptx import Presentation
    from pptx.util import Emu

    used = used_files()
    rows = [r for r in bench() if r["dataset"] == "SlideVQA" and r["pdf"]["file_name"] not in used]
    by_pdf = defaultdict(list)
    for r in rows:
        if not PAGE_REF.search(r["question"]) and not r.get("unanswerable") and r.get("answer_pages"):
            by_pdf[r["pdf"]["path"]].append(r)
    pdfs = sorted(p for p, qs in by_pdf.items() if len(qs) >= per_deck)
    rng = random.Random(11)
    rng.shuffle(pdfs)
    chosen, fillers = pdfs[:n_decks], sorted(set(p for p in {r["pdf"]["path"] for r in rows}) - set(pdfs[:n_decks]))
    out_dir = OUT / "slides_bench"
    cases, meta = [], []

    def images(pdf_rel: str) -> list:
        doc = fitz.open(PDFBENCH / pdf_rel)
        try:
            out = []
            for page in doc:
                imgs = page.get_images(full=True)
                if imgs:
                    im = doc.extract_image(imgs[0][0])
                    out.append((im["image"], im["width"], im["height"]))
                else:
                    pix = page.get_pixmap(dpi=96)
                    out.append((pix.tobytes("jpeg"), pix.width, pix.height))
            return out
        finally:
            doc.close()

    def build(path: Path, imgs: list) -> None:
        prs = Presentation()
        w, h = imgs[0][1], imgs[0][2]
        prs.slide_width = Emu(9144000)
        prs.slide_height = Emu(int(9144000 * h / w))
        blank = prs.slide_layouts[6]
        for data, _, _ in imgs:
            s = prs.slides.add_slide(blank)
            s.shapes.add_picture(io.BytesIO(data), 0, 0, prs.slide_width, prs.slide_height)
        path.parent.mkdir(parents=True, exist_ok=True)
        prs.save(str(path))

    for i, pdf_rel in enumerate(chosen):
        qs = sorted(by_pdf[pdf_rel], key=lambda r: r["qa_id"])
        qs = rng.sample(qs, per_deck)
        imgs = images(pdf_rel)
        n = len(imgs)
        need = sorted({p - 1 for q in qs for p in q["answer_pages"] if 1 <= p <= n})
        lo = max(0, min(min(need), n - 5)) if need else 0
        small = sorted(set(range(lo, min(n, lo + 5))) | set(need))
        if len(small) > 5:  # answer slides far apart: answer slides first, then neighbours
            small = sorted(need + [j for j in range(n) if j not in need][: max(0, 5 - len(need))])
        extra = [x for f in rng.sample(fillers, 3) for x in images(f)]
        name = f"svqa_{i:03d}.pptx"
        files = {"s5": [imgs[j] for j in small], "s20": imgs, "s80": imgs + extra}
        for size, im in files.items():
            build(out_dir / size / name, im)
        meta.append({"deck": i, "pdf": pdf_rel, "slides": {k: len(v) for k, v in files.items()}, "small_keeps": small})
        for j, q in enumerate(qs, 1):
            for size in files:
                cases.append({
                    "id": f"SlidesBench__d{i:03d}_q{j}_{size}", "category": "pptx", "file_name": name,
                    "file_path": rel(out_dir / size / name), "file_exists": True, "query_type": q.get("question_type") or "",
                    "test_query": q["question"], "gold_standard": str(q.get("answer") or ""),
                    "source": {"dataset": "SlidesBench", "from": "SlideVQA", "qa_id": q["qa_id"], "deck": i,
                               "size": size, "slides": len(files[size]), "mirrors": f"SlidesBench__d{i:03d}_q{j}"},
                })
        print(f"  deck {i}: {n} slides, answer slides {[x + 1 for x in need]}", flush=True)
    (OUT / "slides_bench_meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    (DOC_QNA / "cases_slides_bench.json").write_text(json.dumps(cases, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"-> cases_slides_bench.json: {len(cases)} questions on {len(chosen)} decks x 3 sizes")


# ---------------------------------------------------------------- Zenodo10K pptx

BANDS = [(5, 14, 25), (15, 39, 30), (40, 89, 30), (90, 200, 15)]


def english(text: str) -> float:
    w = re.findall(r"[a-zA-Z]+", text.lower())
    return sum(x in EN_WORDS for x in w) / len(w) if len(w) >= 150 else 0.0


def zenodo(n_candidates: int = 360) -> None:
    import pyarrow.parquet as pq
    from huggingface_hub import hf_hub_download

    cache = OUT / "zenodo_cache"
    cache.mkdir(parents=True, exist_ok=True)
    meta_p = hf_hub_download("Forceless/Zenodo10K", "data/pptx-00000-of-00001.parquet", repo_type="dataset",
                             local_dir=str(cache))
    rows = pq.read_table(meta_p).to_pylist()
    ok = [r for r in rows if OPEN_LICENCES.match(r["license"] or "") and 100e3 <= r["size"] <= 30e6
          and re.fullmatch(r"[A-Za-z0-9 ,.:;'()&/\-_!?]+", r["title"] or "") and len((r["title"] or "").split()) >= 3]
    rng = random.Random(7)
    rng.shuffle(ok)
    prof_p = OUT / "zenodo_profile.jsonl"
    done = {json.loads(l)["checksum"]: json.loads(l) for l in prof_p.read_text().splitlines()} if prof_p.exists() else {}
    for k, r in enumerate(ok[:n_candidates]):
        if r["checksum"] in done:
            continue
        repo_path = f"pptx/{r['license']}/{r['created'][:4]}/{r['checksum'][4:]}-{r['filename']}"
        rec = {"checksum": r["checksum"], "title": r["title"], "license": r["license"], "doi": r["doi"],
               "repo_path": repo_path, "size": r["size"]}
        try:
            p = Path(hf_hub_download("Forceless/Zenodo10K", repo_path, repo_type="dataset", local_dir=str(cache)))
            st = slide_texts(p)
            text = "\n".join(s["text"] for s in st)
            rec.update({"local": str(p), "slides": len(st), "chars": len(text), "english": round(english(text), 3),
                        "tables": sum(s["tables"] for s in st), "pictures": sum(s["pictures"] for s in st)})
        except Exception as e:  # noqa: BLE001
            rec["error"] = f"{type(e).__name__}: {str(e)[:120]}"
        with prof_p.open("a") as fh:
            fh.write(json.dumps(rec) + "\n")
        done[r["checksum"]] = rec
        if k % 20 == 0:
            print(f"  {k}/{n_candidates} candidates profiled", flush=True)

    good = [d for d in done.values() if not d.get("error") and d.get("english", 0) >= 0.08
            and d.get("chars", 0) >= 1500 and 5 <= d.get("slides", 0) <= 200]
    good.sort(key=lambda d: d["checksum"])
    chosen, short = [], 0
    for lo, hi, k in reversed(BANDS):        # largest decks first; a band's shortfall goes to the next band down
        band = [d for d in good if lo <= d["slides"] <= hi]
        take = band[: k + short]
        short = k + short - len(take)
        chosen = take + chosen
        print(f"  band {lo}-{hi} slides: {len(band)} usable, {len(take)} kept")
    chosen.sort(key=lambda d: d["slides"])
    out_dir = OUT / "synth_slides"
    decks = []
    for i, d in enumerate(chosen):
        name = f"zen_{i:03d}.pptx"
        full = out_dir / "full" / name
        full.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(d["local"], full)
        st = slide_texts(full)
        text_idx = [j for j, s in enumerate(st) if len(s["text"]) >= 80] or list(range(len(st)))
        if len(st) >= 15:
            pick = sorted({text_idx[round(t * (len(text_idx) - 1) / 4)] for t in range(5)})
            for j in text_idx:
                if len(pick) >= 5:
                    break
                if j not in pick:
                    pick = sorted(pick + [j])
            keep_slides(full, out_dir / "s5" / name, pick)
            shown = pick
        else:
            shown = sorted({text_idx[round(t * (len(text_idx) - 1) / 4)] for t in range(min(5, len(text_idx)))})
        decks.append({"deck": i, "name": name, "title": d["title"], "license": d["license"], "doi": d["doi"],
                      "slides": len(st), "has_small": len(st) >= 15, "shown": shown,
                      "titles": [s["text"].split("\n", 1)[0][:90] for s in st][:80],
                      "shown_text": [{"slide_index": j, "text": st[j]["text"][:1500], "tables": st[j]["tables"],
                                      "pictures": st[j]["pictures"]} for j in shown],
                      "tables": sum(s["tables"] for s in st), "pictures": sum(s["pictures"] for s in st),
                      "paths": {"full": rel(full), **({"s5": rel(out_dir / "s5" / name)} if len(st) >= 15 else {})}})
    (OUT / "synth_slides_decks.json").write_text(json.dumps(decks, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"-> synth_slides_decks.json: {len(decks)} decks, {sum(d['has_small'] for d in decks)} with a 5-slide copy")


# ---------------------------------------------------------------- PDF -> docx

TIERS = [("small", 1, 10, 80), ("medium", 11, 60, 80), ("large", 61, 200, 40)]


def pdf_chars(path: Path) -> int:
    import fitz
    with fitz.open(path) as d:
        return sum(len(p.get_text("text").strip()) for p in d)


def docx_text(path: Path) -> tuple:
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8", "replace")
    paras = []
    for p in re.findall(r"<w:p[ >].*?</w:p>", xml, re.S):
        t = "".join(re.findall(r"<w:t(?:\s[^>]*)?>([^<]*)</w:t>", p)).strip()
        style = re.search(r'<w:pStyle w:val="([^"]+)"', p)
        if t:
            paras.append((style.group(1) if style else "", t))
    return paras, len(re.findall(r"<w:tbl[ >]", xml))


def convert_one(src: str, dst: str) -> dict:
    import warnings
    warnings.filterwarnings("ignore")
    import logging
    logging.disable(logging.CRITICAL)
    from pdf2docx import Converter
    try:
        cv = Converter(src)
        cv.convert(dst, multi_processing=False, parse_stream_table=False)  # ruled tables only; layout is not a table
        cv.close()
        pc = pdf_chars(Path(src))
        paras, _ = docx_text(Path(dst))
        dc = sum(len(t) for _, t in paras)
        return {"ok": True, "pdf_chars": pc, "docx_chars": dc, "ratio": round(dc / pc, 3) if pc else 0}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {str(e)[:160]}"}


def docx(workers: int = 8) -> None:
    used = used_files()
    rows = [r for r in bench() if r["dataset"] != "SlideVQA" and r["pdf"]["file_name"] not in used
            and r["pdf"].get("document_type") == "native"]
    by_pdf = defaultdict(list)
    for r in rows:
        by_pdf[r["pdf"]["path"]].append(r)
    info = {p: qs[0]["pdf"] for p, qs in by_pdf.items()}
    rng = random.Random(23)
    picks = []
    for tier, lo, hi, k in TIERS:
        pool = defaultdict(list)
        for p, f in sorted(info.items()):
            if lo <= (f.get("num_pages") or 0) <= hi and (f.get("avg_chars_per_page") or 0) >= 300:
                pool[by_pdf[p][0]["dataset"]].append(p)
        for v in pool.values():
            rng.shuffle(v)
        want, got = int(k * 1.25), []          # 25% spare for failed conversions
        while len(got) < want and any(pool.values()):
            for ds in sorted(pool):
                if pool[ds] and len(got) < want:
                    got.append(pool[ds].pop())
        picks += [(tier, p) for p in got]
        print(f"  {tier}: {len(got)} candidates from {dict(Counter(by_pdf[p][0]['dataset'] for p in got))}")
    out_dir = OUT / "docx"
    out_dir.mkdir(parents=True, exist_ok=True)
    conv_p = OUT / "docx_conversions.jsonl"
    done = {json.loads(l)["pdf"]: json.loads(l) for l in conv_p.read_text().splitlines()} if conv_p.exists() else {}
    todo = [(t, p) for t, p in picks if p not in done]
    with ProcessPoolExecutor(max_workers=workers) as ex:
        futs = {}
        for t, p in todo:
            name = f"{by_pdf[p][0]['dataset'].replace('-', '')}__{Path(p).stem}.docx"
            futs[ex.submit(convert_one, str(PDFBENCH / p), str(out_dir / name))] = (t, p, name)
        for k, fut in enumerate(as_completed(futs), 1):
            t, p, name = futs[fut]
            try:
                res = fut.result(timeout=900)
            except Exception as e:  # noqa: BLE001
                res = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:160]}"}
            rec = {"pdf": p, "tier": t, "docx": name, "pages": info[p].get("num_pages"), **res}
            with conv_p.open("a") as fh:
                fh.write(json.dumps(rec) + "\n")
            done[p] = rec
            if k % 10 == 0:
                print(f"  {k}/{len(todo)} converted", flush=True)

    cases, files = [], []
    for tier, lo, hi, k in TIERS:
        ok = [done[p] for t, p in picks if t == tier and done.get(p, {}).get("ok") and done[p]["ratio"] >= 0.8][:k]
        print(f"  {tier}: {len(ok)} kept of {sum(1 for t, _ in picks if t == tier)} "
              f"(failed {sum(1 for t, p in picks if t == tier and not done.get(p, {}).get('ok'))}, "
              f"text below 80%: {sum(1 for t, p in picks if t == tier and done.get(p, {}).get('ok') and done[p]['ratio'] < 0.8)})")
        for rec in ok:
            i = len(files)
            dpath = out_dir / rec["docx"]
            paras, tables = docx_text(dpath)
            n = len(paras)
            heads = [t[:90] for s, t in paras if s.lower().startswith(("heading", "title"))][:40]
            idx = sorted({round(j * (n - 1) / 5) for j in range(6)}) if n > 6 else list(range(n))
            sample = []
            for j in idx:
                chunk, m = [], j
                while m < n and sum(len(x) for x in chunk) < 1200:
                    chunk.append(paras[m][1])
                    m += 1
                sample.append("\n".join(chunk)[:1200])
            qs = [q for q in by_pdf[rec["pdf"]] if not PAGE_REF.search(q["question"]) and not q.get("unanswerable")]
            qs = random.Random(i).sample(qs, min(2, len(qs)))
            files.append({"file": i, "docx": rec["docx"], "path": rel(dpath), "pdf": rec["pdf"], "tier": tier,
                          "pdf_pages": rec["pages"], "paragraphs": n, "tables": tables, "chars": rec["docx_chars"],
                          "headings": heads, "sample": sample, "dataset": by_pdf[rec["pdf"]][0]["dataset"],
                          "bench_questions": [q["question"] for q in qs]})
            for j, q in enumerate(qs, 1):
                cases.append({
                    "id": f"DocxBench__f{i:03d}_q{j}", "category": "docx", "file_name": rec["docx"],
                    "file_path": rel(dpath), "file_exists": True, "query_type": q.get("question_type") or "",
                    "test_query": q["question"], "gold_standard": str(q.get("answer") or ""),
                    "source": {"dataset": "DocxBench", "from": q["dataset"], "qa_id": q["qa_id"], "pdf": rec["pdf"],
                               "tier": tier, "pdf_pages": rec["pages"]},
                })
    (OUT / "docx_files.json").write_text(json.dumps(files, indent=1, ensure_ascii=False), encoding="utf-8")
    (DOC_QNA / "cases_docx_bench.json").write_text(json.dumps(cases, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"-> cases_docx_bench.json: {len(cases)} benchmark questions on {len(files)} docx files")


if __name__ == "__main__":
    {"slidevqa": slidevqa, "zenodo": zenodo, "docx": docx}[sys.argv[1]]()
