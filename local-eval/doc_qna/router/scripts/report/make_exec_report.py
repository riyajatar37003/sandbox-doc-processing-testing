"""Executive report on the doc-QnA router v7: data creation, labels, the two graders and agreement, MCC and evaluation.
Every number is read from the v7 result files. Run from the folder that holds make_report.py (its styles are reused).

    rptenv/bin/python make_exec_report.py router_executive_report.pdf
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "router_executive_report.pdf"
sys.argv = sys.argv[:1]
import make_report as R  # noqa: E402
from make_report import B, EX, H1, H2, H3, P, esc, example, fig, plt, tbl  # noqa: E402
from reportlab.platypus import PageBreak, Spacer  # noqa: E402
from reportlab.platypus.tableofcontents import TableOfContents  # noqa: E402

ROUTER = Path("/Users/riyaj.atar/Documents/offglide/sandbox-doc-processing-testing/local-eval/doc_qna/router")
DOC_QNA = ROUTER.parent
WORK, MODEL = ROUTER / "data/combined_v7", ROUTER / "models/combined_v7"
MODEL_C = ROUTER / "models/combined_v7_C"   # design C: the main results
PAPER = json.loads((MODEL_C / "paper/paper_metrics.json").read_text())
SCOPE = json.loads(((MODEL_C if (MODEL_C / "scope_test.json").exists() else MODEL) / "scope_test.json").read_text())
SD = SCOPE.get("design", "A")
_LC = ROUTER / "models/combined_v7_C/loso_metrics.json"
MET = json.loads((_LC if _LC.exists() else MODEL / "metrics.json").read_text())
LD = "C" if MET.get("design") == "text_feats" else "A"
C1, C2, C3 = PAPER["claim1_routes_correctly"], PAPER["claim2_labels_reliable"], PAPER["claim3_robust"]
FIG = R.FIG
THR = 1 / 3


def jl(p):
    return [json.loads(l) for l in Path(p).read_text().splitlines() if l.strip()]


def pct(x, d=1):
    return "–" if x is None else f"{x * 100:.{d}f}%"


def n(x):
    return f"{x:,.0f}"


# ------------------------------------------------------------------ metrics with intervals

GEN = {"SynthSandbox", "SynthDirect", "SynthSheets", "SynthSwap", "SlidesBench", "SynthSlides", "DocxBench", "SynthDocx", "SynthScope", "ScopeTest"}
SRC = {}
for f, name in [("cases.json", "doc_qna_174"), ("cases_pdfbench_small.json", None), ("cases_synthdoc.json", "SynthDocBench"),
                ("cases_synth_sandbox.json", "SynthSandbox"), ("cases_synth_direct.json", "SynthDirect"), ("cases_slides_bench.json", "SlidesBench"),
                ("cases_synth_slides.json", "SynthSlides"), ("cases_docx_bench.json", "DocxBench"), ("cases_synth_docx.json", "SynthDocx"),
                ("cases_synth_scope.json", "SynthScope"), ("cases_scope_test.json", "ScopeTest")]:
    for c in json.loads((DOC_QNA / f).read_text()):
        SRC[c["id"]] = name or (c.get("source") or {}).get("dataset") or "benchmark"
ROWS = [r for r in jl(WORK / "dataset_nosheet.jsonl") if r.get("category") not in (None, "new")]
OOF = {r["id"]: r["p_fused"] for r in jl(MODEL_C / "oof_predictions.jsonl")}
ROWS = [r for r in ROWS if r["id"] in OOF]


def metrics(y, p):
    s = p > THR
    tp, tn, fp, fn = int((y & s).sum()), int((~y & ~s).sum()), int((~y & s).sum()), int((y & ~s).sum())
    nn = len(y)
    rec = tp / (tp + fn) if tp + fn else np.nan
    prec = tp / (tp + fp) if tp + fp else np.nan
    spec = tn / (tn + fp) if tn + fp else np.nan
    den = np.sqrt(float((tp + fp) * (tp + fn) * (tn + fp) * (tn + fn)))
    return {"n": nn, "tp": tp, "tn": tn, "fp": fp, "fn": fn, "accuracy": (tp + tn) / nn, "recall": rec, "precision": prec,
            "specificity": spec, "f1": 2 * tp / (2 * tp + fp + fn) if tp else 0.0, "mcc": (tp * tn - fp * fn) / den if den else 0.0}


def with_ci(sel):
    rs = [r for r in ROWS if sel(r)]
    y = np.array([r["route"] == "sandbox" for r in rs])
    p = np.array([OOF[r["id"]] for r in rs])
    est = metrics(y, p)
    rng = np.random.default_rng(0)
    draws = {k: [] for k in ("accuracy", "recall", "precision", "specificity", "f1", "mcc")}
    for _ in range(1000):
        i = rng.integers(0, len(y), len(y))
        m = metrics(y[i], p[i])
        for k in draws:
            if not np.isnan(m[k]):
                draws[k].append(m[k])
    for k, v in draws.items():
        est[k + "_ci"] = (np.percentile(v, 2.5), np.percentile(v, 97.5)) if v else None
    return est


ALL = with_ci(lambda r: True)
_P1 = PAPER["claim1_routes_correctly"]["all"]   # the same 95% ranges as the detailed report
for _k, _pk, _flip in (("accuracy", "accuracy_ci95", False), ("recall", "sandbox_recall_ci95", False), ("mcc", "mcc_ci95", False),
                       ("specificity", "wasted_sandbox_rate_ci95", True)):
    if _P1.get(_pk):
        ALL[_k + "_ci"] = (1 - _P1[_pk][1], 1 - _P1[_pk][0]) if _flip else tuple(_P1[_pk])


CQ = json.loads((ROUTER / "models/combined_v7_C/cost_per_question.json").read_text())
ARCH = json.loads((ROUTER / "models/arch_v7/comparison_all.json").read_text()) if (ROUTER / "models/arch_v7/comparison_all.json").exists() else {}
RD = json.loads((HERE / "report_data_v7.json").read_text())


def ENCMB(k):
    return (RD.get("encoder_study") or {}).get(k, {}).get("router_mb", "?")


def flip_comb(*xs):
    """Rewording flip rate over several groups together (counts recovered from n and the 4-decimal rate)."""
    xs = [x for x in xs if x]
    n = sum(x["n"] for x in xs)
    return (sum(round(x["n"] * x["flip_rate"]) for x in xs) / n if n else 0.0), n


def conf_comb(*ms):
    """Accuracy and MCC over several groups together, from their confusion counts."""
    tp, tn, fp, fn = (sum(m[k] for m in ms) for k in ("tp", "tn", "fp", "fn"))
    d = ((tp + fp) * (tp + fn) * (tn + fp) * (tn + fn)) ** 0.5
    return (tp + tn) / (tp + tn + fp + fn), ((tp * tn - fp * fn) / d if d else 0.0)


SETNAME = {"doc_qna_174": "Internal (doc_qna_174)"}


def ci3(m, k):
    v, c = m[k], m.get(k + "_ci")
    return f"{v:.3f} ({c[0]:.3f}–{c[1]:.3f})" if c else f"{v:.3f}"


def ci(m, k, d=1, as_pct=True):
    v, c = m[k], m.get(k + "_ci")
    f = (lambda x: f"{x * 100:.{d}f}%") if as_pct else (lambda x: f"{x:.2f}")
    return f"{f(v)} ({f(c[0])}–{f(c[1])})" if c else f(v)


# ------------------------------------------------------------------ charts

def chart_confusion(m, title):
    f, ax = plt.subplots(figsize=(4.6, 3.0))
    cells = [[m["tp"], m["fn"]], [m["fp"], m["tn"]]]
    good = [[True, False], [False, True]]
    for i in range(2):
        for j in range(2):
            col = "#d9ebfb" if good[i][j] else "#fde3d6"
            ax.add_patch(plt.Rectangle((j, 1 - i), 1, 1, color=col, ec="white", lw=3))
            ax.text(j + 0.5, 1.5 - i + 0.08, f"{cells[i][j]:,}", ha="center", va="center", fontsize=15, weight="bold", color="#0b0b0b")
            lab = [["needs code,\nsent to sandbox", "MISSED:\nneeds code, sent direct"], ["UNNEEDED:\nreading enough, sent to sandbox", "reading enough,\nsent direct"]][i][j]
            ax.text(j + 0.5, 1.5 - i - 0.24, lab, ha="center", va="center", fontsize=6.6, color="#3a3936")
    ax.set_xlim(0, 2), ax.set_ylim(0, 2), ax.axis("off")
    ax.text(0.5, 2.06, "router: sandbox", ha="center", fontsize=7.5, weight="bold")
    ax.text(1.5, 2.06, "router: direct", ha="center", fontsize=7.5, weight="bold")
    ax.text(-0.06, 1.5, "label:\nneeds code", ha="right", va="center", fontsize=7.5, weight="bold")
    ax.text(-0.06, 0.5, "label:\nreading enough", ha="right", va="center", fontsize=7.5, weight="bold")
    ax.set_title(title, fontsize=8.5, pad=16)
    p = FIG / f"exec_confusion_{title[:8].replace(' ', '_')}.png"
    f.savefig(p, bbox_inches="tight", facecolor="white")
    plt.close(f)
    return p


def chart_agreement():
    a2 = C2["all"]
    pairs = [("claude~human_grader_1", "Claude vs\nhuman-grader-1"), ("claude~human_grader_2", "Claude vs\nhuman-grader-2"),
             ("human_grader_1~human_grader_2", "human-grader-1 vs\nhuman-grader-2")]
    f, ax = plt.subplots(figsize=(6.4, 2.7))
    x = np.arange(len(pairs) + 1)
    v2 = [a2[k]["cohen_kappa"] for k, _ in pairs] + [a2["fleiss_kappa"]]
    ax.bar(x, v2, 0.5, color=R.BLUE)
    for i, b in enumerate(v2):
        ax.text(i, b + 0.015, f"{b:.2f}", ha="center", fontsize=7)
    ax.set_xticks(x, [l for _, l in pairs] + ["all three\n(Fleiss' κ)"], fontsize=7)
    ax.set_ylim(0, 1.08), ax.set_ylabel("kappa (1 = perfect)")
    ax.axhline(0.8, color="#8a8984", ls="--", lw=0.8)
    ax.text(-0.55, 0.82, "above 0.80: almost perfect", fontsize=6.3, color="#52514e", ha="left")
    p = FIG / "exec_agreement.png"
    f.savefig(p, bbox_inches="tight", facecolor="white")
    plt.close(f)
    return p


# ------------------------------------------------------------------ report

def main():
    st = {r["source"]: r for r in json.loads((HERE / "report_data_v7.json").read_text())["stages"]["case_files"]}
    a2 = C2["all"]
    sc_new = SCOPE["new"]["scope_test"]["all"]["acc"]
    flips = C3
    cost = next(x for x in PAPER["claim5_cost_estimate"]["by_page_image_tokens"] if x["tokens_per_page_image"] == 800)
    cpu = {r["name"]: r for r in json.loads(((MODEL_C if (MODEL_C / "encoders_cpu.json").exists() else MODEL) / "encoders_cpu.json").read_text())["results"]}
    lat = cpu["bge_small"]["latency_ms_1_thread"]["p50"]   # one timing everywhere: the 300-question CPU benchmark
    story = [Spacer(1, 30 * R.mm), P("Doc-QnA router", "title"),
             P("Sending each question to the right path: an executive report", "subtitle"),
             P("Model v7 · 2026-11-23", "subtitle"), Spacer(1, 8 * R.mm)]

    story += [P("<b>The answer in one page</b>", "h2")]
    story += B([
        "<b>What it does.</b> Each question about a document can be answered on a fast path (<b>direct</b>: the AI reads the "
        "file and answers in one call) or a slow path (<b>sandbox</b>: the AI writes and runs code on the file, over several calls). "
        "Today every question takes the slow path. The router picks the path per question.",
        f"<b>How well it picks.</b> On {ALL['n']:,} questions, each scored by a model that never saw its file, the router "
        f"chose the right path for <b>{pct(ALL['accuracy'])}</b>. It sent <b>{pct(ALL['recall'])}</b> of the questions that need code "
        f"to the sandbox, and kept <b>{pct(ALL['specificity'])}</b> of the questions that only need reading on the fast path. "
        f"Its overall score (MCC, from −1 to 1) is <b>{ALL['mcc']:.3f}</b>.",
        (f"<b>Three designs compared.</b> The same BERT-based model was built three ways (A, B, C; Section 6 of the detailed "
         f"report). C, which writes the file's statistics into the question as words, scored highest (MCC "
         f"{ARCH['all']['text_feats']['mcc']:.3f} against {ARCH['all']['fused']['mcc']:.3f} for A). This report describes design C" + (("." if LD == "C" else "; the check on sets never seen in training was run on design A.") if SD == "C"
                                           else "; the held-out checks in Section 6 were run on design A.")
         if ARCH.get("all", {}).get("text_feats") else ""),
        f"<b>Labels we can trust.</b> Three graders label every question with one written rule. They agree on "
        f"<b>{pct(a2['all_three_agree'])}</b> of questions (Fleiss' κ <b>{a2['fleiss_kappa']:.2f}</b>: agreement beyond luck, where 1 is perfect).",
        f"<b>Robust.</b> The same question in other words takes a different path only "
        f"{pct(flip_comb(flips.get('rewording_flip_rate:real'), flips.get('rewording_flip_rate:generated'))[0])} of the time. On a held-out test of whole-document versus page-range "
        f"questions design {SD} is right <b>{pct(sc_new)}</b> of the time.",
        f"<b>Cheap to run.</b> One small model ({ENCMB('bge_small')} MB, about {lat:.0f} ms per question on one CPU "
        f"thread plus about 40-50 ms to read the file, no AI call). A typical question uses about "
        f"{round(CQ['policies']['router']['typical_tokens_per_question'] / 1000)}k AI tokens and "
        f"{CQ['policies']['router']['ai_calls_per_question']:.1f} AI calls with the router, against "
        f"{round(CQ['policies']['all_sandbox']['typical_tokens_per_question'] / 1000)}k tokens and "
        f"{CQ['policies']['all_sandbox']['ai_calls_per_question']:.1f} calls when everything goes to the sandbox (estimate).",
        "<b>Spreadsheets</b> (Excel, CSV) always go to the sandbox by a fixed rule; the model routes PDF, Word, PowerPoint, text and "
        "images.",
    ])
    story += [PageBreak(), P("Contents", "h1")]
    toc = TableOfContents()
    toc.levelStyles = [R.S["toc1"], R.S["toc2"]]
    story += [toc, PageBreak()]

    # 1
    story += H1("1. The decision the router makes")
    story += [tbl([["", "Direct (fast path)", "Sandbox (slow path)"],
                   ["What happens", "The AI reads the file and answers in one call", "The AI writes code, runs it on the file, reads the "
                    "result, and may repeat"],
                   ["Good for", "Finding, quoting, summarising, explaining; reading a table or chart; simple arithmetic on two "
                    "numbers", "Counting or listing every item across many pages; calculations over many values; facts hidden inside "
                    "the file; making or changing a file"],
                   ["Example", "\"What was revenue in 2021?\"", "\"How many tables are in this 300-page report?\""],
                   ["Speed and cost", "1 AI call", "about 4 AI calls plus code runs (median 45 seconds)"]], [30, 72, 72], zebra=True), Spacer(1, 4)]
    story += [P("The router can make two kinds of mistake:")]
    story += B(["<b>Missed code question</b> (false negative): the question needs code but is sent direct. The answer is likely "
                "wrong, for example a count read by eye. This is the costly mistake.",
                "<b>Unneeded sandbox run</b> (false positive): the question only needs reading but is sent to the sandbox. The answer is "
                "usually still right, but it takes about four times the AI calls and longer."])

    # 2
    story += H1("2. How the questions were built")
    story += fig(FIG / "v7_pipeline.png", 172, "Figure 1. Questions are gathered, three graders label them, and one small model routes every "
                                               "question that is not about a spreadsheet.")
    rows = [["Set", "Where it comes from", "Why it is there", "Questions"],
            ["Internal", "The internal doc-QnA test set", "Questions from our internal test set", n(st["doc_qna_174"]["questions"])],
            ["Public benchmarks", "A sample of 10 public PDF benchmarks, plus SynthDocBench", "Questions with known answers",
             n(st["10 public benchmarks"]["questions"] + st["SynthDocBench"]["questions"])],
            ["SynthSandbox", "Written by the question-writer model on the benchmark PDFs, two per PDF, each needing code",
             "Questions that need code are rare in the benchmarks", n(st["SynthSandbox"]["questions"])],
            ["SynthDirect", "Written by the question-writer model to look like those but need only reading", "So the router learns the need, not the wording",
             n(st["SynthDirect"]["questions"])],
            ["SlidesBench", "SlideVQA benchmark questions on .pptx decks of 5, 20 and 80 slides",
             "PowerPoint, and the same question on decks of different length", n(st["SlidesBench"]["questions"])],
            ["SynthSlides", "Generated questions on 100 public Zenodo decks (5-102 slides) and 5-slide copies", "Actual published presentations",
             n(st["SynthSlides"]["questions"])],
            ["DocxBench, SynthDocx", "Benchmark questions and generated questions on 200 .docx files",
             "Word files of 2 to 200 pages", n(st["DocxBench"]["questions"] + st["SynthDocx"]["questions"])],
            ["SynthScope", "100 long PDFs and a copy of their first 5-10 pages; the same count or list question about the whole "
                           "file and about a page range, asked on both", "Teaches that what the question covers and the file's length "
                                                                          "decide", n(st["SynthScope"]["questions"])],
            ["ScopeTest", "Built the same way on 20 other PDFs", "Held-out test, never used for training", n(st["ScopeTest"]["questions"])]]
    story += [tbl(rows, [26, 70, 54, 22], zebra=True), Spacer(1, 3),
              P("The data is split by file, so a test question's file is never seen in training.", "cap")]
    sx = (json.loads((HERE / "report_data_v7.json").read_text()).get("new_examples") or {}).get("synth_scope")
    if sx:
        q = sx["questions"]
        story += example("Example: SynthScope questions on one PDF and on its first pages (final labels)", [
            tbl([["Question", "Covers", f"Long copy ({q[0].get('pages_long', '')} pages)", f"Short copy ({q[0].get('pages_short', '')} pages)"]] +
                [[esc(x["question"]), "whole file" if x["scope"] == "whole" else "page range", x["long"], x["short"]] for x in q],
                [96, 22, 27, 27])])

    # 3
    story += H1("3. How the labels were made")
    story += [P("No question came with a correct path, so the label (the right path) had to be decided for every question. It was "
                "decided by three graders and a vote:")]
    story += B(["<b>Claude (Fable)</b> reads each question with the file's statistics (and, for benchmark questions, what the "
                "sandbox agent actually did) and also writes a reason and a category for it.",
                "<b>human-grader-1</b> and <b>human-grader-2</b> label every question with the same rule.",
                "<b>The final label is the majority of the three.</b>"])
    story += [H3("The written rule all three graders follow"),
              P("<b>Sandbox</b> when the question needs: (1) counting, listing or finding <i>every</i> item of a kind (headings, "
                "captions, figures, tables, mentions of a term, references) over <b>10 or more pages or slides</b>; (2) a "
                "<b>calculation</b> combining more than two values or a formula (averages, ratios, percentage changes, totals); "
                "(3) exact facts about the file's insides (page count of a long file, word counts, embedded images, fonts); (4) "
                "making or changing a file. <b>Direct</b> for everything else: reading or quoting a value, summarising, explaining, "
                "describing a page, chart or image, a sum or difference of two stated numbers, a few items in fewer than 10 pages.", "ex")]

    # 4
    story += H1("4. Do the graders agree?")
    story += [P("<b>How to read the scores.</b> <b>Agreement</b> is the share of questions where two graders pick the same path. It "
                "can look high just because most questions are easy. <b>Cohen's kappa (κ)</b> corrects for that: it is the agreement "
                "beyond what luck alone would give. 1 means perfect, 0 means no better than luck; 0.61-0.80 is called substantial and "
                "above 0.80 almost perfect. <b>Fleiss' κ</b> is the same idea for all three graders at once."),
              P("<i>Example:</i> two graders agree on 90% of questions, and from how often each picks the sandbox, luck alone would "
                "give 60% agreement. Then κ = (0.90 − 0.60) / (1 − 0.60) = 0.75.")]
    rows = [["Pair", "Agreement", "Kappa (κ)"]]
    for k, nm in (("claude~human_grader_1", "Claude vs human-grader-1"), ("claude~human_grader_2", "Claude vs human-grader-2"),
                  ("human_grader_1~human_grader_2", "human-grader-1 vs human-grader-2")):
        rows.append([nm, pct(a2[k]["agreement"]), f"<b>{a2[k]['cohen_kappa']:.2f}</b>"])
    rows.append(["All three (share where all three agree; Fleiss' κ)", pct(a2["all_three_agree"]), f"<b>{a2['fleiss_kappa']:.2f}</b>"])
    story += [tbl(rows, [90, 40, 40], zebra=True), Spacer(1, 4)]
    story += fig(chart_agreement(), 150, f"Figure 2. Kappa for each pair of graders and for all three ({a2['n']:,} questions).")
    story += [P(f"<b>The model as a fourth grader.</b> The router agrees with the three graders with a mean κ of "
                f"{a2['model_vs_graders_mean_kappa']:.2f}, close to how much they agree with each other ({a2['grader_pairs_mean_kappa']:.2f}).")]

    # 5
    story += H1("5. How good is the router?")
    story += [P(f"<b>How it is tested.</b> The {ALL['n']:,} questions are split by file into 5 parts. Each part is scored by "
                f"a model trained on the other four, so every question is scored by a model that never saw its file. The router sends a "
                f"question to the sandbox when its score is above 1/3.")]
    story += H2("5.1 What the router did, against the label")
    story += fig(chart_confusion(ALL, f"All {ALL['n']:,} questions"), 110,
                 "Figure 3. Blue: right path. Orange: the two kinds of mistake.")
    story += H2("5.2 The scores")
    rows = [["Metric", "What it tells you", "Result (95% range)"],
            ["<b>Accuracy</b>", "share of all questions sent to the right path", ci(ALL, "accuracy")],
            ["<b>Recall</b> (sandbox)", "of the questions that need code, the share sent to the sandbox; the rest are missed code "
                                         "questions", ci(ALL, "recall")],
            ["<b>Precision</b> (sandbox)", "of the questions sent to the sandbox, the share that really needed it", ci(ALL, "precision")],
            ["<b>Specificity</b>", "of the questions that only need reading, the share kept on the fast path", ci(ALL, "specificity")],
            ["<b>F1</b>", "one number balancing recall and precision", ci(ALL, "f1")],
            ["<b>MCC</b>", "overall score from −1 to 1 (1 = always right, 0 = no better than guessing); fair even when one path "
                           "is much more common than the other", f"<b>{ci3(ALL, 'mcc')}</b>"],
            ["<b>PR-AUC</b>", "how well the router's score puts the questions that need code ahead of the others, at any "
                              "threshold (1 = perfect)", f"{C1['all']['pr_auc']:.3f}"]]
    story += [tbl(rows, [32, 100, 42], zebra=True), Spacer(1, 3),
              P("95% range: the result would fall inside this range 19 times out of 20 if the test questions were drawn again "
                "(bootstrap, 1,000 redraws).", "cap")]
    story += [P("<b>Why MCC is the headline number.</b> About two thirds of the questions only need reading. A router that always "
                f"answered \"direct\" would already score {pct(ALL['tn'] / ALL['n'] + ALL['fp'] / ALL['n'])} accuracy but MCC 0, "
                "because it never catches a question that needs code. MCC is high only when both kinds of question are routed well.")]
    story += H2("5.3 By file type")
    rows = [["File type", "Questions", "Need code", "Accuracy", "Recall", "Specificity", "MCC"]]
    nm = {"pdf": "PDF", "doc": "Word", "slides": "PowerPoint", "image": "Image"}
    for k, v in sorted(C1["slices"].items()):
        if k.startswith("file:"):
            rows.append([nm.get(k[5:], k[5:]), n(v["n"]), n(v["sandbox"]), pct(v["accuracy"]),
                         pct(v["sandbox_recall"]) if v.get("sandbox") else "–", pct(1 - v["wasted_sandbox_rate"]),
                         f"{v['mcc']:.2f}" if v.get("sandbox") else "–"])
    story += [tbl(rows, [30, 24, 22, 24, 22, 26, 18], zebra=True)]

    # 6
    story += H1("6. Is it robust?")
    rows = [["Test", "What it checks", "Result"],
            ["Reworded questions", "the same question in other words should take the same path",
             f"path changes for {pct(flip_comb(flips.get('rewording_flip_rate:real'), flips.get('rewording_flip_rate:generated'))[0])} of reworded questions"],
            [f"Question set never seen (design {LD})", f"each of {len(MET['loso'])} sets ({', '.join(('Internal' if k.split(' (')[0] == 'doc_qna_174' else k.split(' (')[0]) for k in MET['loso'])}) is left out of training in turn and then tested",
             f"{pct(min(v['route_accuracy'] for v in MET['loso'].values()))} to {pct(max(v['route_accuracy'] for v in MET['loso'].values()))} accurate"],
            [f"Scope test (240 held-out questions; design {SD})", "whole document versus a page range, on long and short PDFs",
             f"<b>{pct(sc_new)}</b> accurate"]]
    story += [tbl(rows, [40, 76, 58], zebra=True), Spacer(1, 6)]
    pr = SCOPE["new"]["probes"]
    q = "List every figure caption in the report with its page number."
    if q in pr:
        story += [P(f"<i>Example:</i> \"{esc(q)}\" scores {pr[q]['10']:.2f} on a 10-page report and {pr[q]['300']:.2f} on a 300-page "
                    f"report (above 0.33 goes to the sandbox).")]

    # 7
    story += H1("7. Speed, size and cost")
    story += [P(f"The router is one small model: {ENCMB('bge_small')} MB, about {lat:.0f} ms per question on one "
                f"CPU thread, no AI call. The file is read in about 40-50 ms to compute its statistics.")]
    F, pol = CQ["fixed_tokens_per_call"], CQ["policies"]
    kk = lambda x: f"{round(x / 1000):,}k"  # noqa: E731
    story += [P(f"<b>AI usage per question (estimate).</b> A token is about 4 characters of text. Every AI call sends the agent's "
                f"fixed instructions and tool list, about {kk(F)} tokens, plus the question. Direct is one call that also carries the "
                f"whole file; the sandbox takes about 4 calls, each re-sending the code and outputs so far.")]
    rows = [["How the path is chosen", "AI calls per question", "Tokens, typical question", "Questions needing code sent direct (answer likely wrong)"]]
    for key, nm_ in (("all_sandbox", "Everything goes to the sandbox (today)"), ("router", "The router (design C) decides"),
                     ("router_page_limit_100", "The router decides; files over 100 pages always go to the sandbox")):
        v = pol[key]
        rows.append([nm_, f"{v['ai_calls_per_question']:.1f}", f"about {kk(v['typical_tokens_per_question'])}",
                     f"{v['code_questions_sent_direct']} of {v['code_questions']}"])
    e, t, r = CQ.get("example") or {}, pol["all_sandbox"], pol["router"]
    ex = (f"<i>Example:</i> a question on a {e.get('pages', 0):.0f}-page PDF that only needs reading uses about {kk(e.get('direct', 0))} "
          f"tokens in 1 AI call direct, and about {kk(e.get('sandbox', 0))} tokens in {e.get('calls', 0)} AI calls in the sandbox. "
          f"Measured on {CQ['questions']:,} questions with a logged sandbox run. Estimates.")
    story += [tbl(rows, [70, 26, 30, 48], zebra=True), Spacer(1, 3), P(ex, "cap")]

    # 8
    story += H1("8. A smaller model")
    story += [P("Sixteen text encoders, the part of the model that reads the question, were trained the same way. Four options:")]
    enc = PAPER["encoders"]
    rows = [["Text encoder", "Size on disk", "Time per question (ms)", "Sent to the right path", "Overall score (MCC, 1 = perfect)",
             "Scope test: sent to the right path", "Path changed when the question was reworded"]]
    for k, nm_ in (("bge_small", "bge-small"), ("bert_mini", "bert-mini"), ("bert_tiny", "bert-tiny"), ("potion_8m", "potion-base-8M (lookup table)")):
        e = enc.get(k)
        if e:
            rw = e.get("rewording") or {}
            rows.append([nm_, f"{ENCMB(k)} MB", f"{cpu[k]['latency_ms_1_thread']['p50']:.1f}", pct(e["all"]["accuracy"]), f"{e['all']['mcc']:.2f}",
                         pct(e.get("scope_test_accuracy")), pct(flip_comb(rw.get("real"), rw.get("generated"))[0])])
    story += [tbl(rows, [36, 18, 24, 22, 22, 26, 26], zebra=True), Spacer(1, 3),
              P("Sent to the right path: share of all questions sent to the right path. Overall score: MCC from −1 to 1, 1 = always right (Section 5.2). "
                "Scope test: share right on the 240 held-out whole-file versus page-range questions (Section 6). Time: the model alone "
                "on one CPU thread. Each encoder was trained in its own run, so bge-small's numbers differ slightly from Section 5. "
                "bert-mini scores about the same as bge-small at a third of the size and about five times the speed; its path changes a "
                "little more often when a question is reworded.", "cap")]

    # 9
    story += H1("9. Limits and next steps")
    story += B([x for x in ["<b>Costs are estimates</b> (characters ÷ 4, no cache discounts).",
                f"<b>Design C catches fewer code questions on short files</b>: "
                f"{pct(ARCH.get('by_length', {}).get('2-9', {}).get('text_feats', {}).get('recall') or 0)} on 2-9-page files and "
                f"{pct(ARCH.get('by_length', {}).get('no pages (Word, text, image)', {}).get('text_feats', {}).get('recall') or 0)} on Word, "
                f"text and image files.",
                (("" if LD == "C" else "<b>The check on sets never seen in training</b> (Section 6) was run on design A, not C.") if SD == "C"
                 else "<b>The held-out checks in Section 6</b> (scope test, sets never seen) were run on design A, not C."),
                "<b>Next:</b> choose between bge-small and the smaller bert-mini; review the code questions that the router "
                "still sends direct; consider a page limit for very long files."] if x])
    doc = R.Doc(OUT)
    doc.multiBuild(story)
    print("->", OUT)


if __name__ == "__main__":
    main()
