"""Render the v7 router report from report_data_v7.json (run report_data_v7.py first).

    rptenv/bin/python make_report_v7.py router_report_v7.pdf
Helpers (styles, tables, figures, the document class) come from make_report.py.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "router_report_v7.pdf"
sys.argv = sys.argv[:1]
import make_report as R  # noqa: E402
from make_report import B, EX, H1, H2, H3, P, brk, esc, example, fig, pct, plt, tbl  # noqa: E402
from reportlab.platypus import PageBreak, Spacer  # noqa: E402
from reportlab.platypus.tableofcontents import TableOfContents  # noqa: E402

D = json.loads((HERE / "report_data_v7.json").read_text(encoding="utf-8"))
FIG = R.FIG
PAPER = D["paper"] or {}
C1, C2, C3 = PAPER.get("claim1_routes_correctly", {}), PAPER.get("claim2_labels_reliable", {}), PAPER.get("claim3_robust", {})
C5 = PAPER.get("claim5_cost_estimate", {})
V1 = ((D.get("graders_rule_v1") or {}).get("claim2_labels_reliable") or {})
ENC = PAPER.get("encoders", {})
CPU = {r["name"]: r for r in (D.get("encoders_cpu") or {}).get("results", [])}
MET = D["metrics"]
LD = "C" if MET.get("design") == "text_feats" else "A"   # design the leave-one-set-out check was run on
BLUE, ORANGE, GREY = R.BLUE, R.ORANGE, R.GREY
DISP = {"all": "All"}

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
def MB(k):
    v = (D.get("encoder_study") or {}).get(k) or {}
    return v.get("router_mb", "?")


def _static_ranges():
    b = ENC.get("bge_small", {}).get("all", {}).get("accuracy")
    bl = (CPU.get("bge_small", {}).get("latency_ms_1_thread") or {}).get("p50")
    xs = [(bl / (CPU[k]["latency_ms_1_thread"]["p50"]), 100 * (b - ENC[k]["all"]["accuracy"])) for k, v in NAMES.items()
          if v[1] == "static" and k in ENC and k in CPU and (CPU[k].get("latency_ms_1_thread") or {}).get("p50")]
    return (min(x[0] for x in xs), max(x[0] for x in xs), min(x[1] for x in xs), max(x[1] for x in xs)) if xs and b and bl else (0, 0, 0, 0)


FLIP_ALL = flip_comb(C3.get("rewording_flip_rate:real"), C3.get("rewording_flip_rate:generated"))
NAMES = {"bge_small": ("bge-small-en-v1.5", "transformer", "English"),
         "minilm_l6": ("all-MiniLM-L6-v2", "transformer", "English"), "minilm_l3": ("paraphrase-MiniLM-L3-v2", "transformer", "English"),
         "bge_micro": ("bge-micro-v2", "transformer", "English"), "bert_mini": ("bert-mini (4 × 256)", "transformer", "English"),
         "bert_tiny": ("bert-tiny (2 × 128)", "transformer", "English"),
         "e5_small": ("multilingual-e5-small", "transformer", "~100 languages"),
         "granite_107m": ("granite-embedding-107m-multilingual", "transformer", "~100 languages"),
         "bekko_a8m": ("Bekko a8m", "transformer", "100+ languages"),
         "potion_multi_128m": ("potion-multilingual-128M", "static", "101 languages"),
         "ssmrl_multi_64": ("static-similarity-mrl-multilingual (64)", "static", "50 languages"),
         "bekko_static_64": ("Bekko static (64)", "static", "multilingual"),
         "blink_8m": ("blink-8M", "static", "English"), "potion_8m": ("potion-base-8M", "static", "English"),
         "potion_4m": ("potion-base-4M", "static", "English"), "potion_2m": ("potion-base-2M", "static", "English")}


def ci(m, k, d=1, as_pct=True):
    v = m.get(k)
    c = m.get(f"{k}_ci95")
    if v is None:
        return "–"
    f = (lambda x: f"{x * 100:.{d}f}%") if as_pct else (lambda x: f"{x:.2f}")
    return f"{f(v)} ({f(c[0])}–{f(c[1])})" if c else f(v)


def cut(t, k=110):
    t = " ".join(str(t).split())
    return t if len(t) <= k else t[:k].rsplit(" ", 1)[0] + " …"


def n(x):
    return f"{x:,.0f}" if isinstance(x, (int, float)) else str(x)


# ------------------------------------------------------------------ charts

def chart_pipeline():
    from matplotlib.patches import FancyBboxPatch
    f, ax = plt.subplots(figsize=(7.4, 3.6))
    ax.set_xlim(0, 100), ax.set_ylim(0, 48), ax.axis("off")

    def box(x, y, w, h, t, s, fc="#f4f3ef", ec="#b9b8b2"):
        ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.25,rounding_size=1.2", fc=fc, ec=ec, lw=0.8))
        ax.text(x + w / 2, y + h - 2.4, t, ha="center", va="top", fontsize=7.4, weight="bold")
        ax.text(x + w / 2, y + h - 6.0, s, ha="center", va="top", fontsize=6.3, color="#52514e", linespacing=1.25)

    def arrow(x1, y1, x2, y2):
        ax.annotate("", xy=(x2, y2), xytext=(x1, y1), arrowprops=dict(arrowstyle="-|>", color="#8a8984", lw=0.9))
    st = {r["source"]: r["questions"] for r in D["stages"]["case_files"]}
    real = sum(st.get(k, 0) for k in ("doc_qna_174", "10 public benchmarks", "SynthDocBench"))
    ax.text(0, 46.5, "1  QUESTIONS", fontsize=7, weight="bold", color="#8a8984")
    items = [("Internal + public", f"{real:,} questions\nrun in the sandbox"),
             ("PDF generated", f"{st.get('SynthSandbox', 0) + st.get('SynthDirect', 0):,} questions\nneed code / only read"),
             ("PowerPoint", f"{st.get('SlidesBench', 0) + st.get('SynthSlides', 0):,} questions\n5 to 102 slides"),
             ("Word", f"{st.get('DocxBench', 0) + st.get('SynthDocx', 0):,} questions\n2 to 200 pages"),
             ("Scope", f"{st.get('SynthScope', 0) + st.get('ScopeTest', 0):,} questions\nwhole vs page range")]
    bw = 96 / len(items) - 1.6
    for i, (t, s) in enumerate(items):
        box(2 + i * (bw + 1.6), 33, bw, 11, t, s)
    ax.text(0, 30.2, "2  LABELS", fontsize=7, weight="bold", color="#8a8984")
    lab = [("Claude (Fable)", "route + reason\nper question"), ("human-grader-1", "route only,\nsame inputs"),
           ("human-grader-2", "route only,\nsame inputs")]
    for i, (t, s) in enumerate(lab):
        box(2 + i * 33.2, 16.5, 29.5, 11.5, t, s, fc="#eef4fc", ec="#9cc0ec")
    ax.text(0, 13.8, "3  ROUTER", fontsize=7, weight="bold", color="#8a8984")
    mod = [("Spreadsheet?", "yes -> sandbox\n(rule, no model)"), ("Model", "question + file statistics\nas words -> p_sandbox"),
           ("Evaluation", "unseen files, rewordings,\nunseen benchmarks, scope")]
    for i, (t, s) in enumerate(mod):
        box(2 + i * 33.2, 0.5, 29.5, 11, t, s, fc="#fdf0ea", ec="#f2b39a")
        if i:
            arrow(2 + i * 33.2 - 3.3, 6, 2 + i * 33.2 - 0.4, 6)
    arrow(50, 32.6, 50, 28.8)
    arrow(50, 16.1, 50, 12.0)
    p = FIG / "v7_pipeline.png"
    f.savefig(p, bbox_inches="tight", facecolor="white")
    plt.close(f)
    return p


def chart_encoders():
    pts = []
    for k, e in ENC.items():
        c = CPU.get(k)
        if not c:
            continue
        pts.append((k, (c.get("latency_ms_1_thread") or {}).get("p50"), e["all"]["mcc"], c.get("weights_mb_fp32"), NAMES.get(k, (k, "?", ""))[1]))
    f, ax = plt.subplots(figsize=(7.2, 3.6))
    for k, lat, mcc, mb, typ in pts:
        if lat is None:
            continue
        col = BLUE if typ == "transformer" else ORANGE
        ax.scatter(lat, mcc, s=max(18, (mb or 10) / 2.2), color=col, alpha=0.85, edgecolor="white", linewidth=0.8, zorder=3)
        if k in ("bge_small", "bert_mini", "bert_tiny", "e5_small", "granite_107m", "blink_8m", "potion_8m", "potion_2m", "minilm_l3"):
            ax.annotate(NAMES.get(k, (k,))[0].split(" (")[0], (lat, mcc), textcoords="offset points",
                        xytext=(5, -9 if k in ("e5_small", "minilm_l3", "potion_8m") else 4), fontsize=6.3, color="#3a3936")
    ax.set_xscale("log")
    ax.set_xlabel("latency per question, 1 CPU thread, ms (log scale)")
    ax.set_ylabel("MCC (all questions, out-of-fold)")
    ax.scatter([], [], color=BLUE, label="transformer"), ax.scatter([], [], color=ORANGE, label="static (lookup table)")
    ax.legend(loc="lower right", fontsize=7)
    p = FIG / "v7_encoders.png"
    f.savefig(p, bbox_inches="tight", facecolor="white")
    plt.close(f)
    return p


def chart_threshold():
    sw = C1.get("threshold_sweep") or []
    f, ax = plt.subplots(figsize=(6.6, 2.8))
    t = [x["threshold"] for x in sw]
    ax.plot(t, [x["sandbox_recall"] for x in sw], color=BLUE, lw=2, label="recall: code questions sent to the sandbox")
    ax.plot(t, [1 - x["wasted_sandbox_rate"] for x in sw], color=ORANGE, lw=2, label="specificity: reading-only questions kept direct")
    ax.axvline(1 / 3, color="#8a8984", ls="--", lw=0.9)
    ax.set_xlabel("threshold on p_sandbox"), ax.set_ylim(0.7, 1.0)
    ax.legend(loc="lower left", fontsize=7)
    p = FIG / "v7_threshold.png"
    f.savefig(p, bbox_inches="tight", facecolor="white")
    plt.close(f)
    return p


def chart_costs():
    b = D["costs"]["bands"]
    f, ax = plt.subplots(figsize=(6.6, 2.8))
    x = range(len(b))
    ax.bar([i - 0.2 for i in x], [r["direct"] / 1000 for r in b], 0.38, color=BLUE, label="direct (1 AI call)")
    ax.bar([i + 0.2 for i in x], [r["sandbox"] / 1000 for r in b], 0.38, color=ORANGE, label="sandbox (several AI calls)")
    ax.set_xticks(list(x), [f"{r['band']}\nn={r['n']}" for r in b])
    ax.set_ylabel("tokens per question (thousands)")
    ax.legend(fontsize=7)
    p = FIG / "v7_costs.png"
    f.savefig(p, bbox_inches="tight", facecolor="white")
    plt.close(f)
    return p


# ------------------------------------------------------------------ report

def main():
    st = {r["source"]: r for r in D["stages"]["case_files"]}
    labels = D["labels"]
    real_lab = labels.get("real", {})
    r1, g1, a1 = C1.get("real", {}), C1.get("generated", {}), C1.get("all", {})
    ga = C2.get("all", {})
    sc = D.get("scope") or {}
    STAT = _static_ranges()
    lat_main = (CPU.get("bge_small", {}).get("latency_ms_1_thread") or {}).get("p50")   # one timing everywhere: the 300-question CPU benchmark
    story = [Spacer(1, 30 * R.mm), P("Doc-QnA router: direct or sandbox", "title"),
             P("Problem, data, labels, classifier, encoder study, cost and evaluation", "subtitle"),
             P(f"Report generated {D['generated']} · model v7", "subtitle"), Spacer(1, 8 * R.mm)]
    summ = [
        "<b>Problem.</b> Each doc-QnA turn goes either <b>direct</b> (the file goes to the AI, which answers in one call) or to "
        "the <b>sandbox</b> (the AI writes and runs code on the file over several calls). Today every turn uses the sandbox.",
        f"<b>How the router works.</b> Spreadsheets (csv, tsv, xlsx, xls, xlsm) always go to the sandbox, by rule. Every other turn (PDF, "
        f"Word, PowerPoint, text, images) is routed by one small model that reads the question with the file's statistics written in front "
        f"of it as words (for example <i>[pdf] (352 pages, 12 MB) How many tables are there?</i>), "
        f"in about {lat_main or 10:.0f} ms on one CPU thread plus about 40-50 ms to read the file, with no AI call. Section 6.4 compares "
        f"three designs of this model (A, B, C); C scores highest there. Sections 7 and 8 report design C" + (
        ("." if LD == "C" else "; the leave-one-set-out check in 7.2 was run on design A.") if (D.get("scope") or {}).get("design") == "C" else
        "; the held-out checks in 7.2 (ScopeTest, sets left out of training, probe questions) were run on design A."),
        f"<b>Data.</b> Questions from the internal test set and public benchmarks, and generated questions on PDFs, Word files, "
        f"PowerPoint decks and long/short copies of PDFs. {a1.get('n', 0):,} train and score the model; {D['n_rows']['scope_test']} "
        f"are a held-out test it never sees (Section 3 shows where every question goes).",
        f"<b>Labels.</b> Three graders label every question (spreadsheets aside, which go by rule) with one written rule: Claude (Fable), "
        f"human-grader-1 and human-grader-2. The final label is their majority vote. "
        f"The three agree on {pct(ga.get('all_three_agree') or 0)} "
        f"of questions (Fleiss' κ {ga.get('fleiss_kappa', 0):.2f}; κ measures agreement beyond luck, 1 = perfect).",
        f"<b>Result.</b> Every question is scored by a model that never saw its file. Across all "
        f"{a1.get('n', 0):,} questions the router catches {pct(a1.get('sandbox_recall') or 0)} of those that need code and keeps "
        f"{pct(1 - (a1.get('wasted_sandbox_rate') or 0))} of the questions that only need reading on the fast direct path (MCC {a1.get('mcc') or 0:.3f}; MCC is an overall score from −1 to 1, 1 = always right); "
        f"Section 7.1 shows every question set on its own. The model agrees with the three graders (mean κ "
        f"{ga.get('model_vs_graders_mean_kappa', 0):.2f}) nearly as closely as they agree with each other "
        f"({ga.get('grader_pairs_mean_kappa', 0):.2f}).",
        f"<b>Robustness.</b> Asking the same question in other words changes the path for "
        f"{pct(FLIP_ALL[0])} of questions. On the held-out scope test "
        f"(whole file versus a page range, on long and short PDFs) design {(D.get('scope') or {}).get('design', 'A')}'s accuracy is "
        f"{pct(sc.get('new', {}).get('scope_test', {}).get('all', {}).get('acc') or 0)}.",
        f"<b>Smaller model.</b> Sixteen text encoders were trained the same way. bert-mini ({MB('bert_mini')} MB) matches bge-small "
        f"({MB('bge_small')} MB); static lookup-table models are {STAT[0]:.0f}-{STAT[1]:.0f} times faster but {STAT[2]:.0f}-{STAT[3]:.0f} "
        f"points less accurate.",
        f"<b>AI usage (estimate).</b> AO-v2 is the doc-QnA agent the router is for; every AI call sends its fixed instructions, "
        f"about {round((D.get('cost_pq') or {}).get('fixed_tokens_per_call', 35000) / 1000)}k tokens. A typical question uses about "
        f"{round(((D.get('cost_pq') or {}).get('policies') or {}).get('router', {}).get('typical_tokens_per_question', 0) / 1000)}k tokens "
        f"with the router, against {round(((D.get('cost_pq') or {}).get('policies') or {}).get('all_sandbox', {}).get('typical_tokens_per_question', 0) / 1000)}k "
        f"when everything goes to the sandbox, and "
        f"{((D.get('cost_pq') or {}).get('policies') or {}).get('router', {}).get('ai_calls_per_question', 0):.1f} AI calls instead of "
        f"{((D.get('cost_pq') or {}).get('policies') or {}).get('all_sandbox', {}).get('ai_calls_per_question', 0):.1f} (Section 8).",
    ]
    story += B(summ)
    story += [PageBreak(), P("Contents", "h1")]
    toc = TableOfContents()
    toc.levelStyles = [R.S["toc1"], R.S["toc2"]]
    story += [toc, PageBreak()]

    # 1 problem
    story += H1("1. Problem")
    story += [tbl([["Path", "What happens", "Needed for", "Cost"],
                   ["<b>direct</b>", "The file goes to the AI with the question; it answers in one call. No code runs.",
                    "Reading, finding, summarising, explaining, comparing; reading tables and charts; arithmetic on a few numbers.",
                    "One AI call."],
                   ["<b>sandbox</b>", "The AI writes code, runs it on the file, reads the output and may run more code.",
                    "Exact work over many values (count, total, sort, filter, list every); making or changing a file.",
                    "Several AI calls plus code runs; slower."]], [22, 52, 70, 30]), Spacer(1, 6)]
    story += [P("A router picks the path for each turn. Its two mistakes cost different things:")]
    story += B(["<b>Missed code question</b> (false negative): the question needed code but went direct. The answer is likely wrong (a count or total read "
                "by eye, or a file that cannot be produced). This is the costly mistake.",
                "<b>Unneeded sandbox run</b> (false positive): the question could be answered by reading but went to the sandbox. The answer is usually still "
                "right; the turn is slower and uses more AI calls."])
    story += [H3("What a good router does"),
              *B(["Sends every question that needs code to the sandbox.", "Keeps every other question on the faster direct path.",
                  "Takes the same path when a question is asked in other words.", "Works on kinds of documents it was not trained on.",
                  "Is small and fast enough to run on every turn."])]

    # 2 overview
    story += H1("2. Overview")
    story += fig(chart_pipeline(), 172, "Figure 1. Questions are gathered, three graders label them, and one small model routes every "
                                        "turn that is not a spreadsheet.")
    sets = [["Set", "What it is", "Questions"],
            ["Internal", "The internal doc-QnA test set (doc_qna_174)", n(st.get("doc_qna_174", {}).get("questions", 0))],
            ["Public benchmarks", "A sample of 10 public PDF benchmarks, plus SynthDocBench",
             n(sum(st.get(k, {}).get("questions", 0) for k in ("10 public benchmarks", "SynthDocBench")))],
            ["SynthSandbox", "Questions written by the question-writer model on benchmark PDFs so that they need code", n(st.get("SynthSandbox", {}).get("questions", 0))],
            ["SynthDirect", "Look-alikes of those that only need reading", n(st.get("SynthDirect", {}).get("questions", 0))],
            ["SlidesBench", "SlideVQA benchmark questions on .pptx decks of 5, 20 and 80 slides", n(st.get("SlidesBench", {}).get("questions", 0))],
            ["SynthSlides", "Generated questions on 100 published Zenodo decks and their 5-slide copies", n(st.get("SynthSlides", {}).get("questions", 0))],
            ["DocxBench", "Benchmark questions on .docx files", n(st.get("DocxBench", {}).get("questions", 0))],
            ["SynthDocx", "Generated questions on the same .docx files", n(st.get("SynthDocx", {}).get("questions", 0))],
            ["SynthScope", "The same count/list question about the whole file and about a page range, on a long PDF and its "
                           "first pages", n(st.get("SynthScope", {}).get("questions", 0))],
            ["ScopeTest", "Built like SynthScope on 20 other PDFs; labelled, never trained on", n(st.get("ScopeTest", {}).get("questions", 0))]]
    story += [H3("The question sets"), tbl(sets, [30, 118, 26], zebra=True), Spacer(1, 4)]

    # 3 data
    story += H1("3. Data")
    fl = D.get("flow") or {}
    if fl:
        g = lambda key: next((v for k, v in fl.items() if k.startswith(key)), 0)  # noqa: E731
        story += [H3("Where every question goes"), tbl([["", "Questions"],
            ["All questions collected", n(sum(fl.values()))],
            ["Removed: no usable answer or file (no answer produced, a file over 50 MB, blocked by a content filter, and similar)", n(g("excluded"))],
            ["Spreadsheet questions (SynthSheets, SynthSwap and the Internal set's spreadsheets): go to the sandbox by rule; the model never sees them", n(g("spreadsheet"))],
            ["Labelled, but their reason category is too new to train on", n(g("labelled, not trained"))],
            ["ScopeTest: labelled, kept out of training as a held-out test", n(g("held-out"))],
            ["<b>Used to train and score the model</b> (each scored by a model that never saw its file)", f"<b>{n(g('train'))}</b>"]],
            [140, 34], zebra=True), Spacer(1, 3),
            P(f"The graders' agreement (Section 4.3) is measured on the {n(ga.get('n', 0))} of these with a vote from all three graders.", "cap")]
    rows = [["Set", "Questions", "Files", "File types"]]
    for r in D["stages"]["case_files"]:
        rows.append([SETNAME.get(r["source"], r["source"]), n(r["questions"]), n(r["files"]), ", ".join(f"{k} {v}" for k, v in r["types"].items())])
    story += [tbl(rows, [36, 22, 18, 98]), Spacer(1, 3),
              P("The 10 public benchmarks: " + ", ".join(f"{k} {v}" for k, v in D["stages"]["pdfbench_by_benchmark"].items()) + ".", "cap")]
    ex = D["examples"]
    story += H2("3.1 Internal test set and public benchmarks")
    story += [P(f"This group is the internal test set (Internal, {st['doc_qna_174']['questions']} questions), a "
                f"{st['10 public benchmarks']['questions']}-question sample of 10 public PDF benchmarks and "
                f"{st['SynthDocBench']['questions']} SynthDocBench questions. Each was run through the AO-v2 sandbox agent and the "
                f"run was logged (data/runs/).")]
    e = ex["real_sandbox"]
    story += example(f"Example: a benchmark question labelled sandbox ({esc(e['benchmark'])})",
                     [EX(f"<b>Question:</b> {esc(e['question'])}"), EX(f"<b>File:</b> {esc(e['files'][0][2:])}"),
                      EX(f"<b>Final label:</b> {e['route']}")])
    story += H2("3.2 Generated PDF questions")
    sp = ex["synth_pair"]
    story += [P("Benchmark questions labelled sandbox are rare, so the question-writer model wrote two per benchmark PDF that need code (SynthSandbox), and "
                "two look-alikes that only need reading (SynthDirect), so the router learns the need and not the wording.")]
    story += example("Example: a question that needs code and its look-alike that only needs reading, same PDF",
                     [EX(f"<b>Needs code:</b> {esc(sp['sandbox_qs'][0]['question'])}"), EX(f"<b>Only reading:</b> {esc(sp['direct_qs'][0]['question'])}")])
    nx = D["new_examples"]
    story += H2("3.3 PowerPoint")
    story += [P("Two sets. <b>SlidesBench</b>: SlideVQA questions (with their answers) on 50 SlideVQA decks as .pptx files of 5, "
                "20 and 80 slides; the slides are pictures, as in the benchmark. <b>SynthSlides</b>: 100 published decks from Zenodo10K "
                "(Creative Commons, English, 5 to 102 slides); the question-writer model wrote 2 questions that need code and 2 look-alikes that only need reading per "
                "deck from its slide titles and the text of 5 slides; decks of 15+ slides also got a 5-slide copy, and every question "
                "is asked on both.")]
    if nx.get("synth_slides"):
        q = nx["synth_slides"]["questions"]
        story += example("Example: SynthSlides questions on one deck and its 5-slide copy", [
            tbl([["Question", "Written to", f"Full ({q[0].get('slides_full', '')} slides)", "5-slide copy"]] +
                [[esc(x["question"]), "need code" if x["group"] == "A" else "need reading", x.get("full", ""), x.get("s5", "")] for x in q],
                [96, 24, 26, 26])])
    story += H2("3.4 Word")
    story += [P("<b>DocxBench</b>: 200 .docx files (80 of 1-10 pages, 80 of 11-60, 40 of 61-200) with up to 2 benchmark "
                "questions per file, without page references. <b>SynthDocx</b>: the question-writer model wrote one question that needs code and one "
                "look-alike that only needs reading per file.")]
    if nx.get("synth_docx"):
        q = nx["synth_docx"]
        story += example(f"Example: SynthDocx questions on one Word file ({n(q['paragraphs'])} paragraphs)",
                         [EX(f"<b>{'Needs code' if x['group'] == 'A' else 'Only reading'} (label {x['route']}):</b> {esc(x['question'])}") for x in q["questions"]])
    story += H2("3.5 Scope: whole file versus a page range")
    story += [P("<b>SynthScope</b> teaches the router what a question covers: for 100 long benchmark PDFs (30-383 pages) a short copy holds the first "
                "5-10 pages. The question-writer model wrote 3 questions about the whole document and 3 about one page or a small range, about things that "
                "can be counted or listed (figures, tables, headings, term mentions, references), and every question is asked on both "
                "copies. <b>ScopeTest</b> is built the same way on 20 other PDFs and is never trained on.")]
    if nx.get("synth_scope"):
        q = nx["synth_scope"]["questions"]
        story += example("Example: SynthScope questions on one PDF and its first pages", [
            tbl([["Question", "Scope", f"Long ({q[0].get('pages_long', '')} p.)", f"Short ({q[0].get('pages_short', '')} p.)"]] +
                [[esc(x["question"]), x["scope"], x["long"], x["short"]] for x in q], [104, 18, 25, 25])])
    story += H2("3.6 Rewordings")
    story += [P("The question-writer model rewrites questions without changing what they ask, so a rewording keeps the label. Training gets one "
                "rewording per question (two for SynthScope); a separate set of held-out rewordings measures how often wording "
                "changes the route.")]

    # 4 labels
    story += H1("4. Labels")
    story += H2("4.1 Claude (Fable): the first label and a reason")
    lab_all = D["labelling"]
    story += [P(f"Claude (Fable) reads each question with the file's statistics (and, for the benchmark questions, what the sandbox agent did) "
                f"and returns a route, a reason and what the question needs. It labels sandbox only when the question needs exact work "
                f"over more values than can be read reliably, or a new or changed file. The free reasons are grouped into "
                f"{len(lab_all['categories'])} categories (Appendix A); unsure labels get a second look.")]
    story += H2("4.2 One explicit rule, three graders, a vote")
    story += [P("Every question is labelled with one explicit written rule:"),
              P("<b>Sandbox</b> when the question needs: (1) counting, listing or finding <i>every</i> item of a kind (headings, captions, figures, charts, tables, images, term mentions, references, rows) over 10 or more pages or slides; (2) a calculation combining more than two values or a formula (averages, ratios, percentage changes, totals); (3) exact facts about the file's insides (page count of a 10+-page file, word counts, embedded images, fonts, metadata); (4) making or changing a file. <b>Direct</b> for everything else: reading or quoting a value, summarising, explaining, describing a page, chart or image, a single sum or difference of two stated numbers, a few items within fewer than 10 pages.", "ex"),
              P("Three graders then label the route of every question with this rule: Claude (Fable), "
                "<b>human-grader-1</b> and <b>human-grader-2</b>. The <b>final label is the majority of the three</b>. Claude's labelling pass (4.1) still gives each question a reason and a category (Appendix A).")]
    src = D["label_source"]
    ch = D["changed_vs_fable"]
    story += H2("4.3 How much do the graders agree?")
    story += [P("<b>Concepts.</b> <b>Agreement</b> is the share of questions where two graders pick the same route. <b>Cohen's "
                "kappa (κ)</b> is agreement after removing what luck alone would give: 1 is perfect, 0 is no better than luck "
                "(0.61-0.80 is usually called substantial, above 0.80 almost perfect). <b>Fleiss' κ</b> is the same for all three "
                "graders at once. <b>Positive / negative agreement</b> measure agreement on the \"sandbox\" and on the \"direct\" "
                "calls separately; when one route is rare, κ is pulled down by a few "
                "disagreements on the rare cases, and these two numbers show where the agreement is.")]
    rows = [["Questions", "Claude (Fable) vs human-grader-1", "Claude (Fable) vs human-grader-2", "human-grader-1 vs human-grader-2",
             "All three: Fleiss' κ", "All three agree"]]
    for g in ("all",):
        x = C2.get(g, {})
        if not x:
            continue
        cell = lambda k: f"{pct(x[k]['agreement'])}, κ {x[k]['cohen_kappa']:.2f}"  # noqa: E731
        rows.append([n(x["n"]), cell("claude~human_grader_1"), cell("claude~human_grader_2"), cell("human_grader_1~human_grader_2"),
                     f"{x['fleiss_kappa']:.2f}", pct(x["all_three_agree"])])
    story += [tbl(rows, [22, 34, 34, 34, 25, 25], zebra=True), Spacer(1, 3)]
    if (C2.get("all") or {}).get("claude~human_grader_1", {}).get("positive_agreement") is not None:
        x = C2["all"]["claude~human_grader_1"]
        story += [P(f"Claude and human-grader-1 agree on {pct(x['positive_agreement'])} of the \"sandbox\" calls and "
                    f"{pct(x['negative_agreement'])} of the \"direct\" calls: the graders differ only on the few borderline questions "
                    f"that might need code.", "cap")]
    story += [P(f"<b>The model as a fourth grader.</b> The model's mean κ with the three graders is "
                f"{ga.get('model_vs_graders_mean_kappa', 0):.2f}, against {ga.get('grader_pairs_mean_kappa', 0):.2f} between the "
                f"graders themselves.")]
    if nx.get("label_examples"):   # a few example questions: split votes, all-direct, all-sandbox
        pick = nx["label_examples"]
        story += example("Examples: each grader's route and the final label (text of Internal questions withheld)", [
            tbl([["#", "Source", "Question", "Claude (Fable)", "human-grader-1", "human-grader-2", "Final label"]] +
                [[i, esc(SETNAME.get(h["source"], h["source"])), esc(cut(h["question"])), h["votes"].get("claude") or "", h["votes"].get("human_grader_1") or "",
                  h["votes"].get("human_grader_2") or "", f"<b>{h['final']}</b>"] for i, h in enumerate(pick, 1)],
                [7, 24, 74, 16, 16, 16, 19])])
    story += H2("4.4 Final labels")
    rows = [["Set", "Direct", "Sandbox"]] + [["Internal + public benchmarks" if k == "real" else k, n(v.get("direct", 0)),
                                              n(v.get("sandbox", 0))] for k, v in sorted(labels.items())]
    story += [tbl(rows, [70, 30, 30], zebra=True)]

    # 5 inputs
    story += H1("5. Inputs")
    story += [P("The router reads the question (with the file types in brackets, for example <font name='Mono'>[pdf] How many tables "
                "are there?</font>) and statistics of the attached files: 24 are computed by doc_features.py and featurize.py in about "
                "40-50 ms (design A reads all 24 as numbers; design C writes the main ones as words in front of the question, see 6.4). PDF numbers come from 8 evenly spaced sample pages; office files are read from their XML.")]
    story += [tbl([["Feature", "What it is", "Why it can matter for the route"],
                   ["n_files", "number of attached files", "work across several files often needs code"],
                   ["size_mb_total, size_mb_max", "total and largest file size", "big files usually hold many pages or images"],
                   ["has_pdf … has_other (7 flags)", "which file types are attached", "the same question can need different work per file type"],
                   ["content_units_total", "pages + rows + slides + paragraphs + lines", "a count over many units needs code"],
                   ["est_text_chars_total", "estimated characters of text", "finding every mention in a lot of text needs code"],
                   ["pdf_pages_max", "pages of the longest PDF", "\"every page that mentions X\" is reading in 5 pages, code in 300"],
                   ["pdf_text_layer_min", "share of sampled pages with text (0 = scanned)", "code cannot search a scanned page"],
                   ["pdf_image_page_ratio_max", "share of sampled pages with an image", "extracting or counting images needs code"],
                   ["pdf_encrypted_any, pdf_form_any", "encrypted PDF; fillable form", "form fields are read exactly only with code"],
                   ["sheet_* (3)", "rows, sheets, formula cells", "not used at runtime: spreadsheets go to the sandbox by rule"],
                   ["slides_total", "PowerPoint slides", "deck length"],
                   ["doc_paragraphs_total, doc_tables_total", "Word paragraphs and tables", "Word file length and how much is tables"],
                   ["image_megapixels_max", "largest image", "cropping or measuring an image needs code"]], [44, 52, 78], zebra=True)]

    # 6 classifier
    story += H1("6. Classifier")
    story += H2("6.1 One fused network (design A)")
    story += [P("The question goes through a text encoder (bge-small-en-v1.5, fine-tuned); the 24 statistics go through a small "
                "network of their own; both are joined and a final layer gives p_sandbox. Training also predicts the reason category, "
                "operation and scope to help learning; at runtime only p_sandbox is used. Above the threshold 1/3 the turn goes to "
                "the sandbox: a missed code question costs more than an unneeded sandbox run. This is design A of Section 6.4.")]
    hd = (D.get("heads") or {}).get("results") or {}
    if hd:
        story += H2("6.2 Neural network or trees?")
        rows = [["Variant", "Needs code → sent to sandbox (right)", "Sent to the right path", "Only needs reading → sent to sandbox (mistake)", "Path changed when the question was reworded"]]
        lbl = {"A": ("C: the network (BERT reading the file details)" if D.get("heads_design") == "C" else "A: fused network"), "B": "gradient-boosted trees on bge-small", "D": "gradient-boosted trees on words",
               "E": "one decision tree on words"}
        HD = {}
        for v in ("A", "B", "D", "E"):
            if v in hd:
                c = hd[v]["cv"]["1/3"]
                pp = hd[v]["paraphrase"]
                ok_, nd_ = (int(x) for x in c["all"]["direct_kept"].split("/"))
                tp_, ns_ = (int(x) for x in c["all"]["sandbox_caught"].split("/"))
                HD[v] = {"acc": c["all"]["route_accuracy"], "fp": nd_ - ok_, "nd": nd_, "tp": tp_, "flip": flip_comb(pp.get("real"), pp.get("generated"))[0]}
                rows.append([lbl[v], f"{n(tp_)} of {n(ns_)} ({pct(tp_ / ns_)})", pct(c["all"]["route_accuracy"]),
                             f"{n(nd_ - ok_)} of {n(nd_)} ({pct((nd_ - ok_) / nd_)})", pct(HD[v]["flip"])])
        story += [tbl(rows, [50, 30, 26, 34, 30], zebra=True), Spacer(1, 3),
                  P((f"Trees on words score about the same as {D.get('heads_design', 'A')}: right path {pct(HD['D']['acc'])} against {pct(HD['A']['acc'])}, and "
                     f"{n(HD['D']['fp'])} reading questions sent to the sandbox against {n(HD['A']['fp'])}, but their path changes more "
                     f"often when a question is reworded ({pct(HD['D']['flip'])} against {pct(HD['A']['flip'])}). " if "D" in HD and "A" in HD else "")
                    + "Trees on bge-small need the same encoder anyway; the single decision tree is clearly worse.")]
    story += H2("6.3 How small can the text encoder be?")
    story += [P("<b>Concepts.</b> A <b>transformer</b> encoder reads the whole question and works out each word from its neighbours, "
                "so it understands word order and scope. A <b>static</b> model is a lookup table: one fixed vector per word piece, "
                "averaged; it is 50-100 times faster but ignores word order. Most of a model's size is its vocabulary table; "
                "multilingual models need very large ones. Sixteen encoders were each trained as design " + D.get("encoder_design", "A") + " (same data, "
                "folds, rewordings and threshold; leave-one-benchmark-out was not run for them) on one V100 GPU, and timed on CPU. "
                "The bge-small row is the main model itself (the same predictions as Section 7), and every other encoder is tested against it.")]
    story += [H3("How to read the table"), *B([
        "<b>Overall score (MCC, 1 = perfect)</b>: from −1 to 1; 1 = always the right path, 0 = no better than guessing. Higher is better.",
        "<b>Sent to the right path</b>: of all 6,390 questions, the share sent to the right path. Higher is better.",
        "<b>Only needs reading → sent to sandbox (mistake)</b>: of the 4,359 questions that only need reading, the share sent to the sandbox (slower, more "
        "AI calls). 4.6% means about 5 in 100. Lower is better.",
        "<b>Path changed when the question was reworded</b>: the same question asked in other words; the share where the path changes. Lower is better.",
        "<b>Scope test: sent to the right path</b>: 240 questions the model never saw. Each asks about the whole file or about a few pages, on a long and a "
        "short copy of the same PDF. Example: \"How many figures are in the document?\" should go to the sandbox on the 352-page copy "
        "and direct on the 6-page copy. The share it gets right. Higher is better.",
        "<b>Time per question (ms)</b>: the model alone on one CPU thread, in milliseconds (median of 300 questions). <b>Size on disk</b>: "
        "the saved model."])]
    rows = [["Text encoder", "Kind", "Size on disk", "Overall score (MCC, 1 = perfect); 95% range", "Sent to the right path", "Only needs reading → sent to sandbox (mistake)",
             "Path changed when the question was reworded", "Scope test: sent to the right path", "Time per question (ms)"]]
    order = sorted(ENC, key=lambda k: -(ENC[k]["all"]["mcc"] or 0))
    for k in order:
        e = ENC[k]
        nm, typ, langs = NAMES.get(k, (k, "?", ""))
        c = CPU.get(k, {})
        mb = (D["encoder_study"].get(k) or {}).get("router_mb")
        rows.append([f"<b>{esc(nm)}</b>" if k == "bge_small" else esc(nm), typ, f"{mb} MB" if mb else "", ci(e["all"], "mcc", 3, as_pct=False),
                     pct(e["all"]["accuracy"]), pct(e["all"]["wasted_sandbox_rate"]),
                     pct(flip_comb((e.get("rewording") or {}).get("real"), (e.get("rewording") or {}).get("generated"))[0]),
                     pct(e.get("scope_test_accuracy") or 0), f"{(c.get('latency_ms_1_thread') or {}).get('p50', 0):.2f}" if c else ""])
    story += [tbl(rows, [27, 19, 14, 25, 15, 22, 18, 16, 18], zebra=True), Spacer(1, 3),
              P("All questions; each scored by a model that never saw its file. Rows are sorted by overall score. Each encoder was "
                "trained as design " + D.get("encoder_design", "A") + " in its own run. In the names, (4 × 256) means "
                "4 layers of 256 numbers, and (64) means 64 numbers per word.", "cap")]
    story += fig(chart_encoders(), 165, "Figure 2. Quality against speed for each encoder; dot size is the model's size. Up and to the "
                                        "left is better.")
    if "bge_small" in ENC:
        sig = [(k, ENC[k]["vs_bge_small"]) for k in order if k != "bge_small" and ENC[k].get("vs_bge_small")]
        worse = [NAMES.get(k, (k,))[0] for k, v in sig if v["mcnemar"]["p_value"] < 0.05 and v["delta_mcc"]["delta"] < 0]
        same = [NAMES.get(k, (k,))[0] for k, v in sig if v["mcnemar"]["p_value"] >= 0.05]
        story += [P(f"<b>Is the difference significant?</b> McNemar's test compares two encoders on the same questions (is one right where "
                    f"the other is wrong more often than luck would give?). Not distinguishable from bge-small at p &lt; 0.05: "
                    f"{esc(', '.join(same) or 'none')}. Significantly worse: {esc(', '.join(worse) or 'none')}.")]
    i8 = CPU.get("bge_small_int8")
    if i8:
        story += [P(f"<b>Model {D.get('cpu_design', 'A')} (bge-small) stored as 8-bit integers</b>: {i8['weights_mb_fp32']:.0f} MB → {i8['weights_mb_int8']:.0f} MB "
                    f"({i8.get('weights_mb_int8_fp16_embeddings', 0):.0f} MB with the vocabulary table in 16-bit); it changes "
                    f"{(i8.get('route_changes_scored_rows') or i8['route_changes_all_rows'])['changed']} of {(i8.get('route_changes_scored_rows') or i8['route_changes_all_rows'])['n']:,} routing decisions "
                    f"and takes {i8['int8']['latency_ms_1_thread']['p50']:.1f} ms per question on one CPU thread against {lat_main:.1f} ms; ScopeTest "
                    f"{pct(i8.get('scope_test', {}).get('acc_fp32') or 0)} → {pct(i8.get('scope_test', {}).get('acc_int8') or 0)}.")]

    # 7 evaluation
    arch = D.get("arch") or {}
    if arch.get("all"):
        AN = {"fused": "A", "q_only": "B", "text_feats": "C"}
        LN = {"": "all 12 layers", "_last4": "top 4 layers", "_last2": "top 2 layers"}
        story += H2("6.4 Which BERT setup: what it reads, and how many of its layers are trained")
        story += [P("Three designs, all built on the same bge-small BERT encoder and trained on the same 6,390 questions, folds, "
                    "rewordings and threshold (1/3):")]
        story += B(["<b>A</b>: BERT reads the question with the file type (<i>[pdf] question</i>); the 24 file "
                    "statistics go through a small network of their own, and the two are joined before the decision.",
                    "<b>B</b>: BERT reads only <i>[pdf] question</i>, with no file statistics: the score from the question text alone.",
                    "<b>C</b>: the file statistics are written as words in front of the question, for example "
                    "<i>[pdf] (352 pages, images on 80% of pages, 1.2 million characters, 12 MB) How many figures are in the document?</i> "
                    "BERT reads all of it; there is no separate network."])
        story += [P("Each design was trained three ways: all 12 BERT layers trained, or only the top 4, or only the top 2 "
                    "(the lower layers and the word table frozen). <b>How to read the table</b>: "
                    "<b>Needs code → sent to sandbox (right)</b>: of the 2,031 questions that need code, the share sent to the sandbox. <b>Needs code → sent direct (mistake)</b>: "
                    "how many of those 2,031 went direct instead. <b>Only needs reading → sent to sandbox (mistake)</b>: of the 4,359 questions that only need reading, "
                    "how many went to the sandbox anyway (slower, more AI calls). <b>Compared with A</b>: whether the design gets more "
                    "questions right than A (better) or fewer (worse), and whether that is more than luck "
                    "(McNemar's test; p below 0.05 means it is). The other columns are explained in 6.3.")]
        vs = arch.get("vs_fused") or {}
        def against(k):
            if k == "fused":
                return "–"
            v = vs.get(k) or {}
            d = "better" if v.get("right_only_this", 0) > v.get("right_only_fused", 0) else "worse"
            pv = v.get("mcnemar_p", 1)
            return (f"{d}, not luck ({'p < 0.001' if pv < 0.001 else f'p = {pv:.3f}'})" if pv < 0.05
                    else f"no real difference (p = {pv:.2f})")
        rows = [["Design", "How much of BERT was trained", "Overall score (MCC, 1 = perfect)", "Sent to the right path", "Needs code → sent to sandbox (right)",
                 "Needs code → sent direct (mistake)", "Only needs reading → sent to sandbox (mistake)", "Path changed when the question was reworded", "Compared with A"]]
        for d in ("fused", "q_only", "text_feats"):
            for t in ("", "_last4", "_last2"):
                k = d + t
                m = arch["all"].get(k)
                if not m:
                    continue
                fl = (arch.get("rewording_flip_rate") or {}).get(k, {}).get("flip_rate")
                bold = (lambda x: f"<b>{x}</b>") if k == "text_feats" else (lambda x: x)
                rows.append([bold(AN[d]) if t == "" else "", LN[t], bold(f"{m['mcc']:.3f}"), pct(m["accuracy"]), pct(m["recall"]),
                             f"{n(m['fn'])} of {n(m['tp'] + m['fn'])} ({pct(m['fn'] / (m['tp'] + m['fn']))})",
                             f"{n(m['fp'])} of {n(m['fp'] + m['tn'])} ({pct(m['fp'] / (m['fp'] + m['tn']))})",
                             pct(fl) if fl is not None else "–", against(k)])
        story += [tbl(rows, [23, 17, 16, 15, 18, 21, 23, 18, 23], zebra=True), Spacer(1, 3),
                  P("All 6,390 questions; each scored by a model that never saw its file. C's numbers are the ones reported in "
                    "Sections 7 and 8.", "cap")]
        bl = arch.get("by_length") or {}
        if bl:
            rows = [["File length (pages or slides)", "Questions needing code", AN["fused"], AN["q_only"], AN["text_feats"]]]
            for b, v in bl.items():
                if all(k in v for k in ("fused", "q_only", "text_feats")):
                    rows.append([b.replace("no pages (Word, text, image)", "Word, text, image (no pages)").replace("10", "exactly 10", 1)
                                 if b == "10" else b.replace("no pages (Word, text, image)", "Word, text, image (no pages)"),
                                 n(v["fused"]["need_code"])] + [pct(v[k]["recall"]) for k in ("fused", "q_only", "text_feats")])
            story += [H3("Code questions caught, by file length (all 12 layers trained)"), tbl(rows, [44, 30, 34, 32, 34], zebra=True), Spacer(1, 6)]
        a_, c_, q_ = arch["all"]["fused"], arch["all"].get("text_feats"), arch["all"].get("q_only")
        last = [arch["all"].get(d + "_last4") for d in ("fused", "q_only", "text_feats")]
        if c_ and q_:
            v = vs.get("text_feats") or {}
            story += B([f"<b>C scores highest.</b> MCC {c_['mcc']:.3f} against {a_['mcc']:.3f} for A; it gets {v.get('right_only_this', 0)} "
                        f"questions right that A gets wrong, against {v.get('right_only_fused', 0)} the other way. Most of the gain is fewer "
                        f"reading questions sent to the sandbox ({n(c_['fp'])} against {n(a_['fp'])}).",
                        f"<b>The question text alone is not enough.</b> B catches about as many code questions ({pct(q_['recall'])}) but sends "
                        f"{n(q_['fp'])} reading questions to the sandbox: it cannot tell a 6-page file from a 352-page one.",
                        "<b>Training all 12 layers scores highest for every design.</b> With only the top 4 or top 2 layers trained, every score "
                        "drops and reworded questions change path more often.",
                        f"<b>C fixes the 10-page edge</b> (code questions caught on exactly-10-page files: "
                        f"{pct(bl.get('10', {}).get('text_feats', {}).get('recall'))} against {pct(bl.get('10', {}).get('fused', {}).get('recall'))}) "
                        f"but catches fewer on 2-9-page files ({pct(bl.get('2-9', {}).get('text_feats', {}).get('recall'))} against "
                        f"{pct(bl.get('2-9', {}).get('fused', {}).get('recall'))}) and on Word, text and image files."])
    story += H1("7. Evaluation")
    story += [P("<b>Sections 7 and 8 report design C</b> (Section 6.4): BERT reads the file's statistics written as words in front "
                "of the question.")]
    tk = D.get("tokens")
    if tk:
        ex = (tk["train"]["over_limit_examples"] or [{}])[0]
        story += [P(f"<b>How much text the model reads.</b> The encoder's <b>context window</b> is {tk['encoder_context_window_tokens']} "
                    f"tokens (word pieces): the most text it can take at once. The router cuts its input (file type, statistics as words, "
                    f"question) to the first {tk['router_max_tokens']} tokens. A typical input is {tk['train']['median']} tokens and 99 of "
                    f"100 are at most {tk['train']['p99']}. Only {tk['train']['over_limit']} of {tk['train']['questions']:,} questions is "
                    f"longer ({ex.get('tokens', 0)} tokens, a question that spells out a formula; it loses its last {ex.get('tokens_cut', 0)} "
                    f"tokens), and {tk['scope_test']['over_limit']} of {tk['scope_test']['questions']} ScopeTest questions. So the cut "
                    f"almost never removes anything.")]
    story += [P("<b>Concepts.</b> Every number here is <b>out-of-fold</b>: the data is split by file into 5 parts; each part is scored "
                "by a model trained on the other four, so a test file is never seen in training. The router sends a question to the "
                "sandbox when its score is above 1/3. Each question ends in one of four cells: needs code and sent to the sandbox "
                "(true positive), needs code but sent direct (<b>missed code question</b>, false negative), only needs reading but sent "
                "to the sandbox (<b>unneeded sandbox run</b>, false positive), only needs reading and sent direct (true negative).")]
    story += B(["<b>Accuracy</b>: share of all questions sent to the right path.",
                "<b>Recall</b>: of the questions that need code, the share sent to the sandbox.",
                "<b>Precision</b>: of the questions sent to the sandbox, the share that really needed it.",
                "<b>Specificity</b>: of the questions that only need reading, the share kept on the direct path.",
                "<b>F1</b>: one number balancing recall and precision.",
                "<b>MCC</b>: overall score from −1 to 1 (1 = always right, 0 = no better than guessing), fair even when one path is "
                "much more common; a router that always said \"direct\" would get MCC 0 whatever its accuracy.",
                "<b>PR-AUC</b>: how well the score ranks the questions that need code above the others, at any threshold.",
                f"<b>95% range</b>: the result would fall inside it 19 times out of 20 if the questions were drawn again (bootstrap)."])
    story += H2("7.1 Main results (design C)")
    if a1:
        story += [tbl([[f"All {n(a1['n'])} questions, design C", "Sent to the sandbox", "Sent direct"],
                       ["Label: needs code", f"<b>{n(a1['tp'])}</b> (right)", f"<b>{n(a1['fn'])}</b> (mistake: needs code, sent direct)"],
                       ["Label: only needs reading", f"<b>{n(a1['fp'])}</b> (mistake: only needs reading, sent to the sandbox)", f"<b>{n(a1['tn'])}</b> (right)"]],
                      [50, 62, 62]), Spacer(1, 5)]

    def spec(m):
        w, c = m.get("wasted_sandbox_rate"), m.get("wasted_sandbox_rate_ci95")
        return f"{pct(1 - w)} ({pct(1 - c[1])}–{pct(1 - c[0])})" if c else pct(1 - w) if w is not None else "–"
    rows = [["Metric", "All questions"]]
    for lab, f in (("Questions (needing code)", lambda m: f"{n(m['n'])} ({n(m['sandbox'])})"),
                   ("Accuracy", lambda m: ci(m, "accuracy")), ("Recall", lambda m: ci(m, "sandbox_recall")),
                   ("Precision", lambda m: pct(m.get("precision"))), ("Specificity", spec), ("F1", lambda m: pct(m.get("f1"))),
                   ("<b>MCC</b>", lambda m: f"<b>{m['mcc']:.3f}</b> ({m['mcc_ci95'][0]:.3f}–{m['mcc_ci95'][1]:.3f})" if m.get("mcc_ci95") else f"{m['mcc']:.3f}"),
                   ("PR-AUC", lambda m: f"{m.get('pr_auc', 0):.3f}")):
        rows.append([lab, f(a1) if a1 else "–"])
    story += [tbl(rows, [60, 80], zebra=True), Spacer(1, 3), P("Threshold 1/3; 95% ranges in brackets.", "cap")]
    rows = [["Question set", "Questions", "Need code (label)", "Accuracy", "Recall", "Specificity", "MCC"]]
    for k, v in sorted((C1.get("slices") or {}).items()):
        if k.startswith("set:"):
            rows.append([esc(SETNAME.get(k[4:], k[4:])), n(v["n"]), n(v["sandbox"]), pct(v["accuracy"]),
                         pct(v["sandbox_recall"]) if v.get("sandbox_recall") is not None else "–",
                         pct(1 - v["wasted_sandbox_rate"]) if v.get("wasted_sandbox_rate") is not None else "–",
                         f"{v['mcc']:.2f}" if v.get("sandbox", 0) >= 5 and v["n"] - v.get("sandbox", 0) >= 5 else "–"])
    story += [H3("Every question set"), tbl(rows, [38, 20, 22, 22, 24, 26, 22], zebra=True), Spacer(1, 3),
              P("Every set with at least 10 questions is shown on its own. –: the set has no questions of that kind. MCC is shown only "
                "when both routes have at least 5 questions in the set.", "cap")]
    ab = PAPER.get("ablation_question_only", {})
    if ab.get("real") and ab.get("generated"):
        acc, mcc = conf_comb(ab["real"], ab["generated"])
        story += [P(f"<b>Do the file statistics help?</b> Without them (design B, the question text only): accuracy {pct(acc)} instead of "
                    f"{pct(a1.get('accuracy') or 0)}, MCC {mcc:.3f} instead of {a1.get('mcc') or 0:.3f}.")]
    story += fig(chart_threshold(), 150, "Figure 3. Out-of-fold, all questions: recall and specificity at each threshold; dashed: the "
                                         "threshold 1/3 used here.")
    story += H2("7.2 Robustness")
    rows = [["Check", "Result"]]
    if FLIP_ALL[1]:
        rows.append([f"Path changes when the question is reworded ({FLIP_ALL[1]:,} rewordings)", pct(FLIP_ALL[0])])
    for s_, v in (MET.get("loso") or {}).items():
        s0 = s_.split(' (')[0]
        rows.append([f"Set left out of training (design {LD}): {esc(SETNAME.get(s0, s0))}", f"{pct(v['route_accuracy'])} accurate; code questions caught "
                     f"{v['sandbox_caught'].replace('0/0', '–')}"])
    story += [tbl(rows, [100, 74], zebra=True), Spacer(1, 3),
              P("–: the set has no code questions. Each set is left out of training in turn (its files too) and then scored; this "
                f"check was run on design {LD}.", "cap")]
    if sc:
        story += [H3(f"ScopeTest (design {sc.get('design', 'A')}): 240 held-out questions (whole file or page range, long or short PDF)")]
        rows = [["Question about … on which copy (60 questions each; 240 in all)", "Sent to the right path"]]
        for k in ("whole/short", "whole/long", "local/short", "local/long", "all"):
            rows.append([k.replace("local", "page range").replace("whole", "whole file"), f"<b>{pct(sc['new']['scope_test'][k]['acc'])}</b>"])
        story += [tbl(rows, [60, 30], zebra=True)]
        pr = sc["new"].get("probes") or {}
        if pr:
            rows = [["Question, asked on the same 61-page report with its page count set to 10 or to 300", "Sandbox score at 10 pages",
                     "Sandbox score at 300 pages"]]
            for q, v in pr.items():
                rows.append([esc(q), f"{v.get('10', 0):.2f}", f"{v.get('300', 0):.2f}"])
            story += [Spacer(1, 4), tbl(rows, [110, 32, 32], zebra=True), Spacer(1, 3),
                      P(f"Design {sc.get('design', 'A')}'s scores. A score above 0.33 sends the question to the sandbox. By the written rule every one of these counts or lists "
                        "over 10 or more pages, so all should go to the sandbox at both page counts; scores below 0.33 at 10 pages are "
                        "mistakes at the rule's cutoff.", "cap")]
    sl = C1.get("slices") or {}
    rows = [["File type", "Questions", "Need code (label)", "Accuracy", "Recall", "Specificity"]]
    FT = {"pdf": "PDF", "doc": "Word", "slides": "PowerPoint", "image": "Image", "text": "Text"}
    for k, v in sl.items():
        if k.startswith("file:"):
            rows.append([FT.get(k[5:], k[5:]), n(v["n"]), n(v.get("sandbox", 0)), pct(v["accuracy"]),
                         pct(v["sandbox_recall"]) if v.get("sandbox_recall") is not None else "–", pct(1 - v["wasted_sandbox_rate"])])
    story += H2("7.3 By file type") + [tbl(rows, [36, 26, 28, 26, 28, 30], zebra=True), Spacer(1, 3),
                                       P("–: no question of that file type needs code.", "cap")]

    # 8 cost
    story += H1("8. AI usage per question (estimate)")
    cq = D.get("cost_pq") or {}
    kk = lambda x: f"{round(x / 1000):,}k"  # noqa: E731
    if cq:
        F, pol, bands = cq["fixed_tokens_per_call"], cq["policies"], cq["bands"]
        story += [P(f"<b>How it is estimated.</b> A token is about 4 characters of text. Every AI call sends the agent's fixed "
                    f"instructions and tool list, about {kk(F)} tokens on either path, plus the question. <b>Direct</b> is one AI call "
                    f"that also carries the whole file (its text, and about 800 tokens per page picture). <b>Sandbox</b> takes several "
                    f"AI calls, and each call also re-sends the code and outputs of the earlier calls; the number of calls and the size "
                    f"of the code come from the logged sandbox runs. These are estimates, not billed amounts.")]
        rows = [["File length", "Direct: AI calls", "Direct: tokens", "Sandbox: AI calls", "Sandbox: tokens", "Cheaper path"]]
        for b in bands:
            rows.append([b["band"], "1", f"about {kk(b['direct'])}", n(b["calls"]), f"about {kk(b['sandbox'])}",
                         "direct" if b["direct"] < b["sandbox"] else "sandbox"])
        c0 = bands[0]["calls"] if bands else 4
        story += [H3("One typical question, by file length"), tbl(rows, [32, 26, 28, 28, 30, 30], zebra=True), Spacer(1, 3),
                  P(f"The typical (middle) question in each group. On short files the sandbox uses about four times the tokens: its "
                    f"{c0} AI calls send the {kk(F)}-token instructions {c0} times ({kk(c0 * F)} tokens before any file content). On files "
                    f"over about 60 pages the single direct call carries so much file text that the sandbox becomes cheaper.", "cap")]
        e = cq.get("example")
        if e:
            story += [P(f"<b>Example.</b> A question on a {e['pages']:.0f}-page PDF that only needs reading: direct uses about "
                        f"{kk(e['direct'])} tokens in 1 AI call; the sandbox about {kk(e['sandbox'])} tokens in {e['calls']} AI calls "
                        f"({e['seconds']:.0f} seconds).")]
        rows = [["How the path is chosen", "AI calls per question", "Tokens per question: typical", "Tokens per question: average",
                 "Questions needing code sent direct (answer likely wrong)"]]
        for key, nm in (("all_sandbox", "Everything goes to the sandbox (today)"), ("router", "The router (design C) decides"),
                        ("router_page_limit_100", "The router decides; files over 100 pages always go to the sandbox"),
                        ("perfect", "A perfect router that always picks the labelled path (best possible)")):
            v = pol[key]
            rows.append([nm, f"{v['ai_calls_per_question']:.1f}", f"about {kk(v['typical_tokens_per_question'])}",
                         f"about {kk(v['tokens_per_question'])}", f"{v['code_questions_sent_direct']} of {v['code_questions']}"])
        t, r = pol["all_sandbox"], pol["router"]
        story += [H3("One question, for each way of choosing the path"), tbl(rows, [62, 24, 28, 28, 32], zebra=True), Spacer(1, 3),
                  P(f"Measured on the {cq['questions']:,} Internal and benchmark questions that have a logged sandbox run "
                    f"({t['code_questions']} of them need code). <b>Typical</b> is the middle question; the <b>average</b> is higher "
                    f"because a few very long files cost several hundred thousand tokens when sent direct in full. With the router a "
                    f"typical question uses about {kk(r['typical_tokens_per_question'])} tokens instead of "
                    f"{kk(t['typical_tokens_per_question'])}, and {r['ai_calls_per_question']:.1f} AI calls instead of "
                    f"{t['ai_calls_per_question']:.1f}.", "cap")]

    # 9 status
    story += H1("9. Status and limits")
    story += B(["<b>SlidesBench slides are pictures</b>, as in the SlideVQA benchmark, so those decks have no slide text.",
                "<b>Costs are estimates</b>: characters / 4, without skill files or cache discounts.",
                "<b>Spreadsheets</b> are routed by rule, not by the model."] + [x for x in (
                [f"<b>Design C catches fewer code questions on short files</b>: "
                 f"{pct((D.get('arch') or {}).get('by_length', {}).get('2-9', {}).get('text_feats', {}).get('recall'))} on 2-9-page files and "
                 f"{pct((D.get('arch') or {}).get('by_length', {}).get('no pages (Word, text, image)', {}).get('text_feats', {}).get('recall'))} "
                 f"on Word, text and image files (Section 6.4).",
                 (("" if LD == "C" else "<b>The leave-one-set-out check in 7.2</b> was run on design A, not C.")
                  if (D.get("scope") or {}).get("design") == "C"
                  else "<b>The held-out checks in 7.2</b> (ScopeTest, sets left out of training, probe questions) were run on design A, not C.")]
                if (D.get('arch') or {}).get('by_length', {}).get('2-9', {}).get('text_feats') else []) if x])

    story += [PageBreak()] + H1("Appendix A. Categories and their routes")
    cats = sorted((c for c in lab_all["categories"] if c.get("count")), key=lambda c: (c["route"], -c["count"]))
    story += [P("Categories come from Claude's labelling pass (Section 4.1). The final label of each question follows the written rule "
                "(Section 4.2), so a question can be labelled differently from its category's usual route.")]
    story += [tbl([["Category", "Usual route of the category", f"Questions (of {n(sum(c.get('count') or 0 for c in cats))})", "Definition"]]
                  + [[brk(c["name"], 28), c["route"], c.get("count") or "", esc(c["definition"])] for c in cats],
                  [50, 16, 19, 89], zebra=True)]
    inv = D.get("inventory") or {}
    J = inv.get("jsonl", {})
    C = inv.get("cases", {})
    st = {r["source"]: r for r in D["stages"]["case_files"]}
    story += H1("Appendix B. Every dataset, its version and where it is")
    story += [P(f"Everything below is in <font name='Mono'>router/bundle/v7/</font>, one self-contained folder. Versions: model v7 "
                f"(trained {esc(str(inv.get('model_created', ''))[:10])}); labels = majority vote of the three graders under the explicit "
                f"rule; reason categories {esc(', '.join(inv.get('taxonomy', [])))}. Paths are relative to "
                f"<font name='Mono'>bundle/v7/</font>.")]
    story += H2("B.1 Where the documents and questions come from")
    pb = D["stages"]["pdfbench_by_benchmark"]
    rows = [["Source", "What was used", "In this bundle"],
            ["Internal doc-QnA test set (doc_qna_174)", f"{st['doc_qna_174']['questions']} questions on PDFs, Word, "
             f"PowerPoint, Excel, CSV and image files", "data/cases/cases.json; files under data/files/dataset/"],
            ["Public PDF benchmarks (unified file of "
             f"{inv.get('unified_benchmark', {}).get('questions', 0):,} questions)",
             f"a {st['10 public benchmarks']['questions']}-question sample: " + ", ".join(f"{k} {v}" for k, v in pb.items()),
             "data/cases/cases_pdfbench_small.json; PDFs under data/files/dataset/pdfbench/"],
            ["SynthDocBench", f"{st['SynthDocBench']['questions']} benchmark questions on synthetic PDFs", "data/cases/cases_synthdoc.json"],
            ["SlideVQA (in the unified benchmark)", f"{inv.get('sources', {}).get('slidevqa', 0)} unused decks (20 slide images each) "
             f"rebuilt as PowerPoint at 5, 20 and 80 slides; their questions and answers",
             "originals: data/sources/slidevqa_decks_original/; decks: data/files/router/data/synth_office/slides_bench/"],
            ["Zenodo10K (Hugging Face: Forceless/Zenodo10K)", f"100 English decks, 5-102 slides, licences "
             + ", ".join(f"{k} {v}" for k, v in inv.get("zenodo_licences", {}).items()) + "; 75 five-slide copies",
             "data/files/router/data/synth_office/synth_slides/; titles, DOIs: data/generated/synth_slides_decks.json"],
            ["Benchmark PDFs converted to Word", f"{inv.get('sources', {}).get('pdfs_to_docx', 0)} PDFs not used elsewhere, from "
             + ", ".join(f"{k} {v}" for k, v in inv.get("docx_from", {}).items()) + "; converted with pdf2docx (ruled tables only)",
             "originals: data/sources/pdfs_converted_to_docx/; Word files: data/files/router/data/synth_office/docx/"],
            ["Long PDFs for the scope sets", f"{sum(inv.get('scope_from', {}).values())} unused benchmark PDFs (30-383 pages) from "
             + ", ".join(f"{k} {v}" for k, v in inv.get("scope_from", {}).items()) + "; each with a copy of its first 5-10 pages",
             "data/files/router/data/synth_scope/long/ and short/"],
            ["Benchmark records behind SlidesBench and DocxBench", f"{inv.get('sources', {}).get('benchmark_records', 0)} original "
             f"records (question, answer, answer pages)", "data/sources/benchmark_records_used.json"],
            ["Questions written by the question-writer model", "SynthSandbox, SynthDirect, SynthSlides, SynthDocx, SynthScope, ScopeTest, rewordings", "raw outputs: data/generated/; rewordings: data/paraphrases/"]]
    story += [tbl(rows, [46, 74, 54], zebra=True)]
    story += H2("B.2 The question sets")
    nm = {"cases.json": "doc_qna_174 (Internal)", "cases_pdfbench_small.json": "10 public benchmarks",
          "cases_synthdoc.json": "SynthDocBench (benchmark)", "cases_synth_sandbox.json": "SynthSandbox (generated, need code)",
          "cases_synth_direct.json": "SynthDirect (generated, look-alikes needing reading)", "cases_slides_bench.json": "SlidesBench (SlideVQA, PowerPoint)",
          "cases_synth_slides.json": "SynthSlides (generated, PowerPoint)", "cases_docx_bench.json": "DocxBench (benchmark, Word)",
          "cases_synth_docx.json": "SynthDocx (generated, Word)", "cases_synth_scope.json": "SynthScope (generated, whole file vs page range)",
          "cases_scope_test.json": "ScopeTest (held out, never trained on)", "cases_synth_sheets.json": "SynthSheets (spreadsheets; routed by rule)",
          "cases_synth_swap.json": "SynthSwap (spreadsheets; routed by rule)"}
    rows = [["File (data/cases/)", "Set", "Questions"]] + [[f, nm.get(f, ""), n(v)] for f, v in C.items()]
    story += [tbl(rows, [56, 96, 22], zebra=True), Spacer(1, 3),
              P("Each record holds the question, its file path(s) and, for generated sets, what the writer intended and why.", "cap")]
    story += H2("B.3 Labelled data, labels and votes")
    rows = [["Path", "What it holds", "Records"],
            ["data/all_cases.csv", f"one row per question ({inv.get('csv_cols', 0)} columns): question, file, the 24 file statistics, "
             "Claude's reason and category, the three graders' routes, the final label, the "
             "model's out-of-fold prediction and error type, the token and AI-call estimates on each path", n(inv.get("csv_rows", 0))],
            ["data/dataset_final.jsonl", "every labelled question with its three votes and final label", n(J.get("data/dataset_final.jsonl", 0))],
            ["data/dataset_train.jsonl", "the training rows (spreadsheets and ScopeTest removed); 6,390 are used and scored, the other 10 have no category",
             n(J.get("data/dataset_train.jsonl", 0))],
            ["data/dataset_scopetest.jsonl", "ScopeTest, held out", n(J.get("data/dataset_scopetest.jsonl", 0))],
            ["data/labels/pass1.jsonl", "Claude's first answer per question: route, reason tag, reason, confidence, evidence, operation, "
             "scope, target", n(J.get("data/labels/pass1.jsonl", 0))],
            ["data/labels/recheck.jsonl", "Claude's second look at flagged answers", n(J.get("data/labels/recheck.jsonl", 0))],
            ["data/labels/excluded.jsonl", "questions left out, with the reason", n(J.get("data/labels/excluded.jsonl", 0))],
            ["data/labels/" + (inv.get("taxonomy") or ["taxonomy"])[-1], "reason categories and their definitions (Appendix A)", ""],
            ["data/graders/claude.jsonl", "Claude's route under the explicit rule", n(J.get("data/graders/claude.jsonl", 0))],
            ["data/graders/human_grader_1.jsonl", "human-grader-1's route under the explicit rule", n(J.get("data/graders/human_grader_1.jsonl", 0))],
            ["data/graders/human_grader_2.jsonl", "human-grader-2's route under the explicit rule", n(J.get("data/graders/human_grader_2.jsonl", 0))],
            ["data/paraphrases/train.jsonl, test.jsonl", "training rewordings; held-out rewordings for the rewording test",
             f"{n(J.get('data/paraphrases/train.jsonl', 0))} / {n(J.get('data/paraphrases/test.jsonl', 0))}"]]
    story += [tbl(rows, [52, 100, 22], zebra=True)]
    story += H2("B.4 Files, runs and build records")
    ft = inv.get("files_by_type", {})
    rows = [["Path", "What it holds", "Count"],
            ["data/files/", "every file a question points to, at the same relative path as in data/cases/ ("
             + ", ".join(f"{k.lstrip('.')} {v}" for k, v in ft.items()) + ")", f"{sum(ft.values()):,}"],
            ["data/runs/sandbox_runs/", "the AO-v2 sandbox-path runs of the benchmark questions: question, gold answer, final answer, every "
             "code run (code, output, errors), latency, and the judge's verdict against the gold answer",
             f"{inv.get('runs', {}).get('batches', 0)} batches"],
            ["data/runs/traces/", "per question: the run's timeline (every AI call, every code run with its sizes, timings) and the raw "
             "event stream", f"{inv.get('runs', {}).get('traces', 0):,} + {inv.get('runs', {}).get('streams', 0):,}"],
            ["data/runs/internal_174_questions_metadata.json", "the Internal set's questions, files and gold answers (its runs are in "
             "data/runs/traces/)", "174"],
            ["data/generated/", "Question-writer output behind every generated set; build records of the PowerPoint, Word and scope files "
             "(decks kept, conversions, Zenodo profiles)", "13 files"],
            ["data/sources/", "the original SlideVQA decks, the PDFs converted to Word, the benchmark records used",
             f"{inv.get('sources', {}).get('slidevqa', 0)} + {inv.get('sources', {}).get('pdfs_to_docx', 0)} + "
             f"{inv.get('sources', {}).get('benchmark_records', 0)} records"]]
    story += [tbl(rows, [52, 100, 22], zebra=True)]
    story += H2("B.5 Model, results and code")
    rows = [["Path", "What it holds"],
            ["models/router/", f"trained model A, bge-small ({inv.get('sizes', {}).get('models/router', 0):.0f} MB): encoder/, heads.pt, router.json "
             "(threshold 1/3, feature scaling)"],
            ["models/metrics.json, oof_predictions.jsonl, paraphrase_predictions.jsonl", "cross-validation, held-out benchmarks and "
             "rewording scores; the out-of-fold score of every training question"],
            ["results/paper_metrics.json", "every number of this report with 95% ranges, per set and per file type"],
            ["results/grader_agreement.json", "agreement between the three graders, the final label and the model"],
            ["results/scope_test.json, scope_test_predictions.jsonl", "ScopeTest and the probe questions"],
            ["results/encoder_study/", "the 16 encoders: scores, out-of-fold and rewording predictions, ScopeTest predictions"],
            ["results/encoders_cpu.json", "CPU latency, throughput, memory and size of every encoder and the 8-bit model"],
            ["results/mlp_vs_trees.json, mlp_vs_trees_hosting.json", "the network against tree models"],
            ["results/route_costs.jsonl, route_costs_summary.json, aov2_prompt_sizes.json", "token and AI-call estimates per question; "
             "the measured AO-v2 prompt sizes"],
            ["code/", "doc_features.py, featurize.py, predict_fused.py, train_fused.py (runtime and training); pipeline/ (every script "
             "that builds the data, labels, model and results); report/ (the scripts that build both reports)"],
            ["prompts/", "every prompt the pipeline sent, verbatim, one text file per task (Appendix C)"],
            ["README.md, PROJECT_LOG.md", "every file and column explained; what was tried, in order, and the next steps"]]
    story += [tbl(rows, [70, 104], zebra=True)]
    pj = HERE / "prompts.json"
    if pj.exists():
        import textwrap
        story += [PageBreak()] + H1("Appendix C. The prompts used for each task")
        story += [P("Every prompt below is copied verbatim from the code that sent it (also in <font name='Mono'>bundle/v7/prompts/</font>, one "
                    "file per task). <b>Claude (Fable)</b> labels and writes reasons; <b>human-grader-1</b> and <b>human-grader-2</b> are the "
                    "other two graders; <b>one question-writer model</b> wrote all the generated questions and rewordings, for every source. Each "
                    "grader and the question writer received the system prompt shown and, as the user message, the question with the "
                    "file's statistics (and, for labelling, the run evidence) as in C.2.")]
        for i, q in enumerate(json.loads(pj.read_text()), 1):
            story += H2(f"C.{i} {q['task']}")
            story += [P(f"<b>Used by:</b> {esc(q['who'])}. <b>Source:</b> <font name='Mono'>{esc(q['where'])}</font>.", "cap")]
            lines = []
            for line in q["text"].splitlines():
                lines += textwrap.wrap(line, 110, subsequent_indent="    ", drop_whitespace=False, replace_whitespace=False) or [""]
            for k in range(0, len(lines), 58):
                story += [R.code("\n".join(lines[k:k + 58]), width=200), Spacer(1, 2)]
    doc = R.Doc(OUT)
    doc.multiBuild(story)
    print("->", OUT)


if __name__ == "__main__":
    main()
