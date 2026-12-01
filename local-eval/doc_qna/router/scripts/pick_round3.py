"""Round 3 file pick (seed 13). Files are compared by NAME (paths differ between copies): not on a 997 file, not near a
997 file name, not used in rounds 1-2. PDFs: pdfbench files not in training, under 40 MB, no TAT-DQA: 14 long (5 of
100-199 pages, 5 of 200-399, 4 of 400+) and 8 short (2-20 pages). Office: 4 .docx of 350+ paragraphs and 2 .pptx of
15+ slides from training rows not on a 997 file. 4 batches (file i -> batch i % 4).

    python scripts/pick_round3.py      # -> data/newstyle_r3/raw/files.json, batch_<i>_files.json
"""
import glob, json, os, random, re, zipfile
from pathlib import Path
import fitz
ROUTER = Path(__file__).resolve().parents[1]
DOC_QNA = ROUTER.parent
jl = lambda p: [json.loads(l) for l in Path(p).read_text().splitlines() if l.strip()]  # noqa: E731
stem = lambda p: Path(p).stem.lower().split("__", 1)[-1]  # noqa: E731
rows = jl(ROUTER / "data/combined_v7/dataset_nosheet.jsonl")
hold = {l.strip() for l in (ROUTER / "data/combined_v7/holdout_997_ids.txt").read_text().splitlines() if l.strip()}
f997 = {Path(p).name for r in rows if r["id"] in hold for p in r["paths"]}
s997 = {stem(n) for n in f997}
pre = {s[:20] for s in s997}
train = {Path(p).name for r in rows for p in r["paths"]}
used = {Path(q["path"]).name for d in ("newstyle", "newstyle_r2") for q in jl(ROUTER / f"data/{d}/questions.jsonl")}
def ok(p):
    n, s = Path(p).name, stem(p)
    return n not in f997 and n not in used and s not in s997 and not (len(s) >= 12 and s[:20] in pre)
def pages(p):
    try:
        with fitz.open(p) as d:
            return d.page_count
    except Exception:  # noqa: BLE001
        return None
def paragraphs(p):
    with zipfile.ZipFile(p) as z:
        x = z.read("word/document.xml").decode("utf-8", "ignore")
    return x.count("<w:p ") + x.count("<w:p>")
def slides(p):
    with zipfile.ZipFile(p) as z:
        return sum(1 for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n))
rng = random.Random(13)
pb = sorted(os.path.abspath(p) for p in glob.glob(str(DOC_QNA / "dataset/pdfbench/unified/**/*.pdf"), recursive=True))
pb = [p for p in pb if Path(p).name not in train and ok(p) and "/TAT-DQA/" not in p and os.path.getsize(p) < 40e6]
rng.shuffle(pb)
want = {"100-199": 5, "200-399": 5, "400+": 4, "short": 8}
got = {k: [] for k in want}
for p in pb:
    if all(len(got[k]) >= want[k] for k in want):
        break
    n = pages(p)
    if n is None:
        continue
    k = "short" if 2 <= n <= 20 else "100-199" if 100 <= n < 200 else "200-399" if 200 <= n < 400 else "400+" if n >= 400 else None
    if k and len(got[k]) < want[k]:
        got[k].append({"path": p, "kind": "short pdf" if k == "short" else "long pdf", "size": n})
off = sorted({p for r in rows if r["id"] not in hold for p in r["paths"] if p.endswith((".docx", ".pptx")) and ok(p) and os.path.exists(p)})
rng.shuffle(off)
dx, px = [], []
for p in off:
    if p.endswith(".docx") and len(dx) < 4 and paragraphs(p) >= 350:
        dx.append({"path": p, "kind": "docx", "size": paragraphs(p)})
    elif p.endswith(".pptx") and len(px) < 2 and slides(p) >= 15:
        px.append({"path": p, "kind": "pptx", "size": slides(p)})
sel = got["100-199"] + got["200-399"] + got["400+"] + got["short"] + dx + px
out = ROUTER / "data/newstyle_r3/raw"
out.mkdir(parents=True, exist_ok=True)
(out / "files.json").write_text(json.dumps(sel, indent=0))
for i in range(4):
    (out / f"batch_{i}_files.json").write_text(json.dumps(sel[i::4], indent=0))
for x in sel:
    print(x["kind"], x["size"], Path(x["path"]).name[-70:])
print(len(sel), "files; re-check overlaps:", sum(Path(x["path"]).name in used | f997 for x in sel))
