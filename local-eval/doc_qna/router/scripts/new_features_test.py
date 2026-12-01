"""Would new file statistics help the router? A cheap CPU test, no retraining.

New statistics (PDF files; other files get "missing"):
  outline   number of outline (bookmark) entries and depth
  target    the question names "Figure 4", "Table 3", "Section 2", "page 12" ...: is it in the file, and on how many pages
            (sections: page span from the outline)
  captions  distinct "Figure N" and "Table N" captions in the file
  numbers   share of the text that is digits; lines with 3 or more numbers per page
  spread    pages that contain most of the question's content words (share of all pages)
  layout    vector drawings (a stand-in for charts) and detected tables, averaged over the 8 sampled pages

Test: gradient-boosted trees on [design C's out-of-fold score] versus [the score + one group of new statistics],
5-fold, split by the same file groups as training, threshold 1/3. Then the trees trained on all 6,390 questions
score ScopeTest (held-out, final-model scores). Each statistic is timed per file.

    .venv/bin/python scripts/new_features_test.py   -> models/combined_v7_C/new_features_test/{features.jsonl,summary.json}
"""

import json
import re
import statistics as st
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

ROUTER = Path(__file__).resolve().parents[1]
DOC_QNA = ROUTER.parent
sys.path.insert(0, str(ROUTER))
sys.path.insert(0, str(DOC_QNA))
OUT = ROUTER / "models/combined_v7_C/new_features_test"
jl = lambda p: [json.loads(l) for l in Path(p).read_text().splitlines() if l.strip()]  # noqa: E731

TGT_NUM = re.compile(r"\b(figures?|fig\.|tables?|charts?|exhibits?|sections?|chapters?|appendix|pages?|slides?)\s*(\d+(?:\.\d+)*)\b", re.I)
TGT_LET = re.compile(r"\b((?i:appendix|annex|chapter|section|part))\s+([A-Z]|[IVX]+)\b")


class TGT:  # noqa: N801  first target named in the question: digits, or a capital letter / Roman numeral after appendix, section ...
    @staticmethod
    def search(q):
        m = TGT_NUM.search(q) or TGT_LET.search(q)
        if not m:
            return None
        kind = m.group(1).lower().rstrip(".")
        kind = {"figures": "figure", "tables": "table", "charts": "chart", "exhibits": "exhibit", "sections": "section",
                "chapters": "chapter", "pages": "page", "slides": "slide", "annex": "appendix", "part": "section"}.get(kind, kind)
        return kind, m.group(2)
CAP_FIG = re.compile(r"^\s*(?:figure|fig\.)\s*(\d+)", re.I | re.M)
CAP_TAB = re.compile(r"^\s*table\s*(\d+)", re.I | re.M)
NUM = re.compile(r"[-+]?\$?\d[\d,]*\.?\d*%?")
STOP = set("""about above after again against along also among another any anything are aren around because been before being
below between both but by can cannot could did does doing done down during each either else every few find from further give
given had has have having her here hers him his how however into its itself just least less list many more most much must
near need needs other others over own same shall should show since some such than that the their them then there these they
this those through under until upon very want was were what when where which while who whom whose why will with within without
would your yours document documents report reports file files page pages total number numbers value values please provide
answer question based according mentioned shown listed""".split())


def words(q):
    return [w for w in re.findall(r"[a-z][a-z0-9\-]{3,}", q.lower()) if w not in STOP][:8]


def sample_idx(n, k=8):
    return list(range(n)) if n <= k else sorted({round(i * (n - 1) / (k - 1)) for i in range(k)})


def file_job(arg):
    path, questions = arg
    import fitz
    out = {"path": path}
    t = {}
    try:
        doc = fitz.open(path)
    except Exception as e:  # noqa: BLE001
        return {"path": path, "error": str(e)[:80]}, {}
    n = doc.page_count
    t0 = time.perf_counter()
    toc = doc.get_toc(simple=True)
    out.update(outline_entries=len(toc), outline_depth=max((e[0] for e in toc), default=0))
    t["outline"] = time.perf_counter() - t0
    t0 = time.perf_counter()
    texts = [doc.load_page(i).get_text("text") for i in range(n)]
    t["all_text"] = time.perf_counter() - t0
    full = "\n".join(texts)
    t0 = time.perf_counter()
    out.update(fig_captions=len(set(CAP_FIG.findall(full))), table_captions=len(set(CAP_TAB.findall(full))))
    t["captions"] = time.perf_counter() - t0
    t0 = time.perf_counter()
    chars = max(1, len(full))
    out.update(digit_share=round(sum(c.isdigit() for c in full) / chars, 4),
               numeric_lines_per_page=round(sum(len(NUM.findall(l)) >= 3 for l in full.splitlines()) / max(1, n), 2))
    t["numbers"] = time.perf_counter() - t0
    t0 = time.perf_counter()
    idx = sample_idx(n)
    dr, tb = [], []
    for i in idx:
        pg = doc.load_page(i)
        try:
            dr.append(len(pg.get_drawings()))
        except Exception:  # noqa: BLE001
            dr.append(0)
        try:
            tb.append(len(pg.find_tables().tables))
        except Exception:  # noqa: BLE001
            tb.append(0)
    out.update(drawings_per_page=round(st.mean(dr), 1) if dr else 0, tables_per_page=round(st.mean(tb), 2) if tb else 0)
    t["layout_8_pages"] = time.perf_counter() - t0
    low = [x.lower() for x in texts]
    perq = {}
    t0 = time.perf_counter()
    for qid, q in questions:
        w = words(q)
        hit = [sum(x in p for x in w) / len(w) for p in low] if w else []
        spread = sum(h >= 0.6 for h in hit)
        f = {"spread_pages": spread, "spread_share": round(spread / max(1, n), 3)}
        m = TGT.search(q)
        if m:
            kind, label = m
            f["has_target"] = 1
            if kind in ("page", "slide"):
                f["target_found"] = int(label.isdigit() and 1 <= int(label) <= n)
                f["target_pages"] = 1 if f["target_found"] else 0
            elif kind in ("section", "chapter", "appendix"):
                key = re.compile(rf"^\s*(?:{kind}\s*)?{re.escape(label)}\b", re.I)
                ent = [j for j, e in enumerate(toc) if key.search(e[1])]
                if ent:
                    j = ent[0]
                    nxt = next((e[2] for e in toc[j + 1:] if e[0] <= toc[j][0]), n + 1)
                    f["target_found"], f["target_pages"] = 1, max(1, nxt - toc[j][2])
                else:
                    pat = re.compile(rf"\b{kind}\s*{re.escape(label)}\b", re.I)
                    pages = sum(bool(pat.search(p)) for p in texts)
                    f["target_found"], f["target_pages"] = int(pages > 0), pages
            else:
                kinds = "(?:figure|fig\\.)" if kind in ("figure", "fig") else kind
                pat = re.compile(rf"\b{kinds}\s*{re.escape(label)}\b", re.I)
                pages = sum(bool(pat.search(p)) for p in texts)
                f["target_found"], f["target_pages"] = int(pages > 0), pages
        else:
            f["has_target"] = 0
        perq[qid] = f
    t["spread_and_target_per_question"] = (time.perf_counter() - t0) / max(1, len(questions))
    out["pages"] = n
    out["ms"] = {k: round(1000 * v, 1) for k, v in t.items()}
    doc.close()
    return out, perq


GROUPS = {"outline": ["outline_entries", "outline_depth"],
          "target": ["has_target", "target_found", "target_pages"],
          "captions": ["fig_captions", "table_captions"],
          "numbers": ["digit_share", "numeric_lines_per_page"],
          "spread": ["spread_pages", "spread_share"],
          "layout": ["drawings_per_page", "tables_per_page"]}


def main():
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.model_selection import GroupKFold
    oof = {r["id"]: r for r in jl(ROUTER / "models/combined_v7_C/oof_predictions.jsonl")}
    rows = [r for r in jl(ROUTER / "data/combined_v7/dataset_nosheet.jsonl") if r["id"] in oof]
    test = jl(ROUTER / "data/combined_v7/dataset_scopetest.jsonl")
    tp = {r["id"]: r["p_sandbox"] for r in jl(ROUTER / "models/combined_v7_C/scope_test_predictions.jsonl")}

    def pdf_of(r):
        ps = [p for p in (r.get("paths") or []) if p.lower().endswith(".pdf")]
        return max(ps, key=lambda p: Path(p).stat().st_size) if ps else None
    jobs = {}
    for r in rows + test:
        p = pdf_of(r)
        if p:
            jobs.setdefault(p, []).append((r["id"], r["question"]))
    print(f"{len(rows)} scored + {len(test)} ScopeTest questions; {len(jobs)} PDF files", flush=True)
    FF, QF = {}, {}
    with ProcessPoolExecutor(8) as ex:
        for i, (f, q) in enumerate(ex.map(file_job, jobs.items(), chunksize=2), 1):
            FF[f["path"]] = f
            QF.update(q)
            if i % 250 == 0:
                print(f"  {i}/{len(jobs)} files", flush=True)
    cols = [c for g in GROUPS.values() for c in g]

    def vec(r):
        p = pdf_of(r)
        f = {**(FF.get(p) or {}), **(QF.get(r["id"]) or {})} if p else {}
        return [float(f[c]) if f.get(c) is not None else np.nan for c in cols]
    X = np.array([vec(r) for r in rows])
    p = np.array([oof[r["id"]]["p_fused"] for r in rows])
    y = np.array([r["route"] == "sandbox" for r in rows])
    g = np.array([r["group"] for r in rows], dtype=object)
    Xt = np.array([vec(r) for r in test])
    pt = np.array([tp[r["id"]] for r in test])
    yt = np.array([r["route"] == "sandbox" for r in test])
    folds = list(GroupKFold(5).split(X, y, g))
    TH = 1 / 3

    def mcc(yy, s):
        tp_, tn = np.sum(s & yy), np.sum(~s & ~yy)
        fp, fn = np.sum(s & ~yy), np.sum(~s & yy)
        d = np.sqrt(float((tp_ + fp) * (tp_ + fn) * (tn + fp) * (tn + fn)))
        return float((tp_ * tn - fp * fn) / d) if d else 0.0

    def mcnemar(a_ok, b_ok):
        b_, c_ = int(np.sum(a_ok & ~b_ok)), int(np.sum(~a_ok & b_ok))
        if b_ + c_ == 0:
            return 1.0
        from math import comb
        k = min(b_, c_)
        return min(1.0, 2 * sum(comb(b_ + c_, i) for i in range(k + 1)) / 2 ** (b_ + c_))

    def model():
        return HistGradientBoostingClassifier(max_iter=200, learning_rate=0.05, max_leaf_nodes=15, l2_regularization=1.0,
                                              min_samples_leaf=20, random_state=0)

    def run(use):
        Z = np.column_stack([p] + [X[:, cols.index(c)] for c in use]) if use else p[:, None]
        Zt = np.column_stack([pt] + [Xt[:, cols.index(c)] for c in use]) if use else pt[:, None]
        q = np.zeros(len(y))
        for tr, te in folds:
            q[te] = model().fit(Z[tr], y[tr]).predict_proba(Z[te])[:, 1]
        qt = model().fit(Z, y).predict_proba(Zt)[:, 1]
        s = q > TH
        return {"mcc": round(mcc(y, s), 4), "right_path": int(np.sum(s == y)), "code_caught": int(np.sum(s & y)),
                "reading_to_sandbox": int(np.sum(s & ~y)), "scope_test_right": int(np.sum((qt > TH) == yt)), "_ok": s == y}

    base_ok = (p > TH) == y
    res = {"C score alone (no trees)": {"mcc": round(mcc(y, p > TH), 4), "right_path": int(base_ok.sum()), "code_caught": int(np.sum((p > TH) & y)),
                                        "reading_to_sandbox": int(np.sum((p > TH) & ~y)), "scope_test_right": int(np.sum((pt > TH) == yt))}}
    trees_only = run([])
    for name, use in [("trees on C score", [])] + [(f"+ {k}", v) for k, v in GROUPS.items()] + [("+ all new statistics", cols)]:
        r_ = trees_only if not use else run(use)
        r_ = dict(r_)
        ok = r_.pop("_ok")
        r_["mcnemar_p_vs_C"] = round(mcnemar(ok, base_ok), 4)
        r_["mcnemar_p_vs_trees_on_C"] = round(mcnemar(ok, trees_only["_ok"]), 4) if use else None
        res[name] = r_
        print(f"{name:26s} MCC {r_['mcc']:.3f}  right {r_['right_path']}  caught {r_['code_caught']}/2030  reading->sandbox {r_['reading_to_sandbox']}/4360"
              f"  ScopeTest {r_['scope_test_right']}/240  p vs C {r_['mcnemar_p_vs_C']}", flush=True)
    files = [f for f in FF.values() if "ms" in f]
    big = [f for f in files if f["pages"] > 100]
    timing = {k: {"median_ms_all_files": round(st.median(f["ms"][k] for f in files), 1),
                  "median_ms_files_over_100_pages": round(st.median(f["ms"][k] for f in big), 1) if big else None}
              for k in files[0]["ms"]}
    coverage = {c: int(np.sum(~np.isnan(X[:, cols.index(c)]))) for c in cols}
    summary = {"questions": len(rows), "code_questions": int(y.sum()), "scope_test": len(test), "pdf_files": len(jobs),
               "questions_with_a_pdf": int(np.sum(~np.isnan(X[:, cols.index("pages") if "pages" in cols else 0]))),
               "questions_naming_a_target": int(np.nansum(X[:, cols.index("has_target")])), "coverage": coverage,
               "results": res, "timing_ms_per_file": timing}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "features.jsonl").write_text("".join(json.dumps({"id": r["id"], **dict(zip(cols, [None if np.isnan(v) else v for v in vec(r)]))}) + "\n"
                                                for r in rows + test))
    (OUT / "summary.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps({k: v for k, v in summary.items() if k != "results"}, indent=1))


if __name__ == "__main__":
    main()
