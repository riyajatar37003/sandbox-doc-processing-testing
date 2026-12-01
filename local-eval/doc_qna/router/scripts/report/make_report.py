"""Render the router report PDF from report_data.json (run report_data.py first).

    rptenv/bin/python make_report.py [out.pdf]
"""

from __future__ import annotations

import json
import re
import sys
import textwrap
from pathlib import Path
from xml.sax.saxutils import escape

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyBboxPatch  # noqa: E402
from reportlab.lib import colors  # noqa: E402
from reportlab.lib.enums import TA_LEFT  # noqa: E402
from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.lib.styles import ParagraphStyle  # noqa: E402
from reportlab.lib.units import mm  # noqa: E402
from reportlab.pdfbase import pdfmetrics  # noqa: E402
from reportlab.pdfbase.ttfonts import TTFont  # noqa: E402
from reportlab.platypus import (BaseDocTemplate, CondPageBreak, Frame, Image, KeepTogether, PageBreak,  # noqa: E402
                                PageTemplate, Paragraph, Preformatted, Spacer, Table, TableStyle)
from reportlab.platypus.tableofcontents import TableOfContents  # noqa: E402

HERE = Path(__file__).resolve().parent
D = json.loads((HERE / "report_data.json").read_text(encoding="utf-8"))
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "router_report.pdf"
FIG = HERE / "fig"
FIG.mkdir(exist_ok=True)

HAS_V6 = D["has_v6"]
FINAL = "combined_v6"
FV = "v6"
M = {k: v for k, v in D["metrics"].items()}
MF = M[FINAL]
THR = MF["threshold"]
LAB = D["labelling"][FV]

# ------------------------------------------------------------------ fonts, colours, styles

FONT_DIR = Path(matplotlib.get_data_path()) / "fonts/ttf"
pdfmetrics.registerFont(TTFont("Sans", str(FONT_DIR / "DejaVuSans.ttf")))
pdfmetrics.registerFont(TTFont("Sans-Bold", str(FONT_DIR / "DejaVuSans-Bold.ttf")))
pdfmetrics.registerFont(TTFont("Sans-Oblique", str(FONT_DIR / "DejaVuSans-Oblique.ttf")))
pdfmetrics.registerFont(TTFont("Mono", str(FONT_DIR / "DejaVuSansMono.ttf")))
from reportlab.pdfbase.pdfmetrics import registerFontFamily  # noqa: E402

registerFontFamily("Sans", normal="Sans", bold="Sans-Bold", italic="Sans-Oblique", boldItalic="Sans-Bold")

INK, INK2, MUTED = colors.HexColor("#0b0b0b"), colors.HexColor("#52514e"), colors.HexColor("#8a8984")
RULE, HEAD, CODEBG, NOTEBG = colors.HexColor("#d9d8d2"), colors.HexColor("#f1f0ec"), colors.HexColor("#f6f5f2"), colors.HexColor("#eef4fc")
BLUE, ORANGE, GREY = "#2a78d6", "#eb6834", "#9a9890"
C_BLUE = colors.HexColor(BLUE)

S = {
    "title": ParagraphStyle("title", fontName="Sans-Bold", fontSize=22, leading=27, textColor=INK, spaceAfter=6),
    "subtitle": ParagraphStyle("subtitle", fontName="Sans", fontSize=11.5, leading=16, textColor=INK2, spaceAfter=4),
    "h1": ParagraphStyle("h1", fontName="Sans-Bold", fontSize=15, leading=19, textColor=INK, spaceBefore=6, spaceAfter=8, keepWithNext=1),
    "h2": ParagraphStyle("h2", fontName="Sans-Bold", fontSize=11.5, leading=15, textColor=INK, spaceBefore=10, spaceAfter=4, keepWithNext=1),
    "h3": ParagraphStyle("h3", fontName="Sans-Bold", fontSize=9.6, leading=13, textColor=INK, spaceBefore=6, spaceAfter=2, keepWithNext=1),
    "body": ParagraphStyle("body", fontName="Sans", fontSize=9.4, leading=13.6, textColor=INK, spaceAfter=5, alignment=TA_LEFT),
    "bullet": ParagraphStyle("bullet", fontName="Sans", fontSize=9.4, leading=13.4, textColor=INK, leftIndent=12,
                             bulletIndent=2, spaceAfter=2.5),
    "cell": ParagraphStyle("cell", fontName="Sans", fontSize=7.9, leading=10.2, textColor=INK),
    "cellb": ParagraphStyle("cellb", fontName="Sans-Bold", fontSize=7.9, leading=10.2, textColor=INK),
    "cap": ParagraphStyle("cap", fontName="Sans-Oblique", fontSize=8, leading=10.8, textColor=INK2, spaceBefore=2, spaceAfter=8),
    "code": ParagraphStyle("code", fontName="Mono", fontSize=7.0, leading=8.9, textColor=INK),
    "exh": ParagraphStyle("exh", fontName="Sans-Bold", fontSize=8.6, leading=11.5, textColor=colors.HexColor("#1d5aa3"), spaceAfter=3),
    "ex": ParagraphStyle("ex", fontName="Sans", fontSize=8.4, leading=11.6, textColor=INK, spaceAfter=2.5),
    "toc1": ParagraphStyle("toc1", fontName="Sans-Bold", fontSize=9.6, leading=14, leftIndent=0),
    "toc2": ParagraphStyle("toc2", fontName="Sans", fontSize=8.8, leading=12, leftIndent=14, textColor=INK2),
}
W = A4[0] - 36 * mm   # text width


def esc(s) -> str:
    return escape(str(s if s is not None else ""))


def brk(s, n=22) -> str:
    """Escape; break long snake_case names after underscores (ReportLab wraps only at spaces)."""
    s = str(s if s is not None else "")
    words, out = s.split(" "), []
    for w in words:
        if len(w) <= n or "_" not in w:
            out.append(esc(w))
            continue
        parts, lines, cur = w.split("_"), [], ""
        for i, part in enumerate(parts):
            piece = part + ("_" if i < len(parts) - 1 else "")
            if cur and len(cur) + len(piece) > n:
                lines.append(cur)
                cur = piece
            else:
                cur += piece
        lines.append(cur)
        out.append("<br/>".join(esc(x) for x in lines))
    return " ".join(out)


def P(text, st="body"):
    return Paragraph(text, S[st])


def B(items, st="bullet"):
    return [Paragraph(t, S[st], bulletText="•") for t in items]


class H(Paragraph):
    def __init__(self, text, level):
        super().__init__(text, S["h1" if level == 1 else "h2"])
        self.level = level


def H1(t):
    return [CondPageBreak(60 * mm), H(t, 1)]


def H2(t):
    return [CondPageBreak(35 * mm), H(t, 2)]


def H3(t):
    return P(t, "h3")


def pct(x, d=1):
    return f"{100 * x:.{d}f}%"


def frac(a, b):
    return f"{a:,} / {b:,}"


def tbl(rows, widths, header=1, bold_first_col=False, align_right_from=None, zebra=False, font=None):
    data = []
    for i, r in enumerate(rows):
        cells = []
        for j, c in enumerate(r):
            st = "cellb" if i < header or (bold_first_col and j == 0) else "cell"
            if isinstance(c, (Paragraph, Table, Image)):
                cells.append(c)
            else:
                cells.append(Paragraph(str(c), S[st]))
        data.append(cells)
    t = Table(data, colWidths=[w * mm for w in widths], repeatRows=header)
    style = [("VALIGN", (0, 0), (-1, -1), "TOP"),
             ("LINEBELOW", (0, header - 1), (-1, header - 1), 0.8, INK2) if header else ("LINEBELOW", (0, 0), (-1, 0), 0, colors.white),
             ("LINEBELOW", (0, header), (-1, -1), 0.3, RULE),
             ("BACKGROUND", (0, 0), (-1, header - 1), HEAD) if header else ("BACKGROUND", (0, 0), (0, 0), colors.white),
             ("LEFTPADDING", (0, 0), (-1, -1), 3.5), ("RIGHTPADDING", (0, 0), (-1, -1), 3.5),
             ("TOPPADDING", (0, 0), (-1, -1), 2.4), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.6)]
    if zebra:
        for i in range(header, len(rows)):
            if (i - header) % 2:
                style.append(("BACKGROUND", (0, i), (-1, i), colors.HexColor("#faf9f7")))
    t.setStyle(TableStyle(style))
    return t


def code(text, width=104, max_lines=None):
    text = re.sub(r"/workspace/[^'\"\s]+/([^/'\"\s]+)", r"/workspace/…/\1", text or "")
    lines = []
    for line in text.splitlines():
        lines += textwrap.wrap(line, width, subsequent_indent="    ", drop_whitespace=False, replace_whitespace=False) or [""]
    if max_lines and len(lines) > max_lines:
        lines = lines[:max_lines] + ["…"]
    pre = Preformatted("\n".join(lines), S["code"])
    t = Table([[pre]], colWidths=[W - 6 * mm])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), CODEBG), ("BOX", (0, 0), (-1, -1), 0.3, RULE),
                           ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                           ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    return t


def example(title, flows):
    """One row per flowable, so a long example can break across pages."""
    head = Paragraph(title, S["exh"])
    rows = ([[[head, flows[0]]]] + [[f] for f in flows[1:]]) if flows else [[head]]  # title stays with its first item
    t = Table(rows, colWidths=[W], splitByRow=1)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), NOTEBG), ("LINEBEFORE", (0, 0), (0, -1), 2.2, C_BLUE),
                           ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                           ("TOPPADDING", (0, 0), (-1, -1), 1.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
                           ("TOPPADDING", (0, 0), (-1, 0), 6), ("BOTTOMPADDING", (0, -1), (-1, -1), 6)]))
    return [CondPageBreak(45 * mm), t, Spacer(1, 7)]


def EX(t):
    return Paragraph(t, S["ex"])


def fig(path, width_mm, caption=None):
    from reportlab.lib.utils import ImageReader
    iw, ih = ImageReader(str(path)).getSize()
    w = width_mm * mm
    out = [Image(str(path), width=w, height=w * ih / iw)]
    if caption:
        out.append(P(caption, "cap"))
    return out


# ------------------------------------------------------------------ charts

plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 8.5, "axes.edgecolor": "#b9b8b2", "axes.labelcolor": "#52514e",
                     "xtick.color": "#52514e", "ytick.color": "#52514e", "axes.spines.top": False, "axes.spines.right": False,
                     "axes.grid": True, "grid.color": "#ecebe6", "grid.linewidth": 0.6, "axes.axisbelow": True,
                     "legend.frameon": False, "figure.dpi": 220})


def chart_pipeline():
    f, ax = plt.subplots(figsize=(7.4, 3.5))
    ax.set_xlim(0, 100), ax.set_ylim(0, 48), ax.axis("off")

    def box(x, y, w, h, title, sub, fc="#f4f3ef", ec="#b9b8b2", tc="#0b0b0b"):
        ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.25,rounding_size=1.2", fc=fc, ec=ec, lw=0.8))
        ax.text(x + w / 2, y + h - 2.4, title, ha="center", va="top", fontsize=7.6, weight="bold", color=tc)
        ax.text(x + w / 2, y + h - 6.0, sub, ha="center", va="top", fontsize=6.5, color="#52514e", linespacing=1.25)

    def arrow(x1, y1, x2, y2):
        ax.annotate("", xy=(x2, y2), xytext=(x1, y1), arrowprops=dict(arrowstyle="-|>", color="#8a8984", lw=0.9, shrinkA=0, shrinkB=0))

    st = {r["source"]: r for r in D["stages"]["case_files"]}
    real_q = sum(st[k]["questions"] for k in ("doc_qna_174", "10 public benchmarks", "SynthDocBench") if k in st)
    ax.text(0, 46.5, "1  DATA", fontsize=7, weight="bold", color="#8a8984")
    srcs = [("Real questions", f"{real_q:,} questions\nusers + benchmarks"),
            ("SynthSandbox", f"{st['SynthSandbox']['questions']:,} questions\nneed code"),
            ("SynthDirect", f"{st['SynthDirect']['questions']:,} questions\nonly need reading"),
            ("SynthSheets", f"{st['SynthSheets']['questions']:,} questions\nour own sheets")]
    if "SynthSwap" in st:
        srcs.append(("SynthSwap", f"{st['SynthSwap']['questions']:,} questions\nsmall + large copies"))
    n = len(srcs)
    bw = 96 / n - 1.6
    for i, (t, s) in enumerate(srcs):
        box(2 + i * (bw + 1.6), 33, bw, 11, t, s)
    ax.text(0, 30.2, "2  LABELS  (Fable, offline)", fontsize=7, weight="bold", color="#8a8984")
    lab = [("Pass 1", "route + free reason tag\nper question"), ("Taxonomy", "tags → categories\neach with one route"),
           ("Assign + re-check", "flagged labels\nlooked at again"), ("Consistency", "near-identical questions\nlabelled together")]
    for i, (t, s) in enumerate(lab):
        box(2 + i * 24.5, 16.5, 21.5, 11.5, t, s, fc="#eef4fc", ec="#9cc0ec")
        if i:
            arrow(2 + i * 24.5 - 2.9, 22.2, 2 + i * 24.5 - 0.4, 22.2)
    ax.text(0, 13.8, "3  MODEL", fontsize=7, weight="bold", color="#8a8984")
    mod = [("Features", "question text +\n24 file statistics"), ("Fused router", "bge-small + feature MLP\n→ p_sandbox"),
           ("Evaluation", "unseen files, reworded\nquestions, unseen benchmarks")]
    for i, (t, s) in enumerate(mod):
        box(2 + i * 33.2, 0.5, 29.5, 11, t, s, fc="#fdf0ea", ec="#f2b39a")
        if i:
            arrow(2 + i * 33.2 - 3.3, 6, 2 + i * 33.2 - 0.4, 6)
    arrow(50, 32.6, 50, 28.8)
    arrow(50, 16.1, 50, 12.0)
    p = FIG / "pipeline.png"
    f.savefig(p, bbox_inches="tight", facecolor="white")
    plt.close(f)
    return p


def chart_labels(lc):
    order = [("real", "Real questions"), ("SynthSandbox", "SynthSandbox"), ("SynthDirect", "SynthDirect"),
             ("SynthSheets", "SynthSheets"), ("SynthSwap", "SynthSwap")]
    order = [(k, n) for k, n in order if k in lc]
    f, ax = plt.subplots(figsize=(7.2, 0.55 * len(order) + 0.7))
    for i, (k, n) in enumerate(order[::-1]):
        d, s = lc[k].get("direct", 0), lc[k].get("sandbox", 0)
        ax.barh(i, d, color=BLUE, height=0.55, edgecolor="white", linewidth=1.5)
        ax.barh(i, s, left=d, color=ORANGE, height=0.55, edgecolor="white", linewidth=1.5)
        ax.text(d + s + 25, i, f"{d:,} direct · {s:,} sandbox", va="center", fontsize=7.4, color="#0b0b0b")
    ax.set_yticks(range(len(order)), [n for _, n in order[::-1]])
    ax.set_xlabel("questions")
    ax.grid(axis="y", visible=False)
    ax.set_xlim(0, max(sum(v.values()) for v in lc.values()) * 1.42)
    ax.legend(handles=[plt.Rectangle((0, 0), 1, 1, color=BLUE), plt.Rectangle((0, 0), 1, 1, color=ORANGE)],
              labels=["direct", "sandbox"], loc="lower right", ncol=2, fontsize=7.4)
    p = FIG / "labels.png"
    f.savefig(p, bbox_inches="tight", facecolor="white")
    plt.close(f)
    return p


def chart_fable_size():
    fs = D["fable_size"]
    panels = [("PDF questions that need work over many items\n(SynthSandbox count/aggregate/sort/distinct/search), by length", fs["synth_sandbox_many_by_pages"])]
    sheet = {}
    for src in ("SynthSheets_by_rows", "SynthSwap_by_rows"):
        for r in fs.get(src, {}).get("size_dependent", []):
            c = sheet.setdefault(r["bucket"], {"direct": 0, "sandbox": 0})
            c["direct"] += r.get("direct", 0)
            c["sandbox"] += r.get("sandbox", 0)
    order = ["≤20 rows", "21-80", "81-600", "601-5,000", ">5,000"]
    panels.append(("Spreadsheet questions whose need depends on size\n(SynthSheets" + (" + SynthSwap" if "SynthSwap_by_rows" in fs else "") + "), by rows",
                   [{"bucket": b, **sheet[b]} for b in order if b in sheet]))
    f, axes = plt.subplots(1, 2, figsize=(7.4, 2.6))
    for ax, (title, rows) in zip(axes, panels):
        xs = [r["bucket"] for r in rows]
        share = [r.get("sandbox", 0) / max(1, r.get("sandbox", 0) + r.get("direct", 0)) * 100 for r in rows]
        ns = [r.get("sandbox", 0) + r.get("direct", 0) for r in rows]
        ax.bar(range(len(xs)), share, color=ORANGE, width=0.62, edgecolor="white", linewidth=1.5)
        for i, s in enumerate(share):
            ax.text(i, s + 2, f"{s:.0f}%", ha="center", fontsize=7.4, color="#0b0b0b")
        ax.set_xticks(range(len(xs)), [f"{x}\nn={n}" for x, n in zip(xs, ns)], fontsize=6.8)
        ax.set_ylim(0, 108)
        ax.set_ylabel("labelled sandbox (%)")
        ax.set_title(title, fontsize=7.8, color="#0b0b0b", loc="left")
        ax.grid(axis="x", visible=False)
    f.tight_layout(w_pad=2.5)
    p = FIG / "fable_size.png"
    f.savefig(p, bbox_inches="tight", facecolor="white")
    plt.close(f)
    return p


def chart_threshold():
    cv = D["curve"][FINAL]
    f, axes = plt.subplots(1, 2, figsize=(7.4, 2.7), sharey=True)
    for ax, (title, a, b, c, d) in zip(axes, [("Real questions", "real_sbx_caught", "real_sbx", "real_dir_kept", "real_dir"),
                                              ("Generated questions", "gen_sbx_caught", "gen_sbx", "gen_dir_kept", "gen_dir")]):
        t = [r["t"] for r in cv]
        y1 = [100 * r[a] / max(1, r[b]) for r in cv]
        y2 = [100 * r[c] / max(1, r[d]) for r in cv]
        ax.plot(t, y1, color=ORANGE, lw=2, marker="o", ms=3.5)
        ax.plot(t, y2, color=BLUE, lw=2, marker="o", ms=3.5)
        ax.text(t[-1] + 0.02, y1[-1], "sandbox\ncaught", color="#0b0b0b", fontsize=6.8, va="center")
        ax.text(t[-1] + 0.02, y2[-1], "direct\nkept", color="#0b0b0b", fontsize=6.8, va="center")
        for x, lab in ((1 / 3, "1/3"), (M[FINAL]["threshold_tuned"] or 0.72, "t*")):
            ax.axvline(x, color="#8a8984", lw=0.8, ls="--")
            ax.text(x, 101, lab, ha="center", fontsize=6.8, color="#52514e")
        ax.set_xlim(0, 1.05), ax.set_ylim(40, 104)
        ax.set_xlabel("threshold on p_sandbox")
        ax.set_title(f"{title} (n sandbox={cv[0][b]:,}, direct={cv[0][d]:,})", fontsize=7.8, loc="left", color="#0b0b0b")
    axes[0].set_ylabel("% of questions")
    f.tight_layout(w_pad=3)
    p = FIG / "threshold.png"
    f.savefig(p, bbox_inches="tight", facecolor="white")
    plt.close(f)
    return p


def chart_size_demo():
    sd = D["size_demo"]
    models = [FINAL]
    f, axes = plt.subplots(2, 2, figsize=(7.4, 4.6), sharex=True, sharey=True)
    for ax, (qi, q) in zip(axes.flat, enumerate(sd["questions"])):
        for m in models:
            col = BLUE
            ax.plot(sd["sizes"], sd[m]["p"][qi], color=col, lw=2, marker="o", ms=3.5, label=m.replace("combined_", ""))
            ax.axhline(sd[m]["threshold"], color=col, lw=0.8, ls="--")
        ax.set_xscale("log")
        ax.set_ylim(-0.04, 1.06)
        ax.set_title(textwrap.fill(q, 48), fontsize=7.6, loc="left", color="#0b0b0b")
    for ax in axes[1]:
        ax.set_xlabel("rows in the sheet (log scale)")
    for ax in axes[:, 0]:
        ax.set_ylabel("p_sandbox")
    h, l = axes.flat[0].get_legend_handles_labels()
    f.legend(h, ["p_sandbox (dashed: threshold 1/3)"], loc="upper center", ncol=1, fontsize=7.4, bbox_to_anchor=(0.5, 1.02))
    f.tight_layout(rect=(0, 0, 1, 0.95))
    p = FIG / "size_demo.png"
    f.savefig(p, bbox_inches="tight", facecolor="white")
    plt.close(f)
    return p


# ------------------------------------------------------------------ document

class Doc(BaseDocTemplate):
    def __init__(self, path):
        super().__init__(str(path), pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=18 * mm, bottomMargin=17 * mm,
                         title="Doc-QnA router report", author="doc-QnA router work")
        frame = Frame(self.leftMargin, self.bottomMargin, self.width, self.height, id="f")
        self.addPageTemplates([PageTemplate("p", [frame], onPage=self.deco)])

    def deco(self, c, doc):
        if doc.page == 1:
            return
        c.saveState()
        c.setFont("Sans", 7.4)
        c.setFillColor(MUTED)
        c.drawString(18 * mm, 10 * mm, "Doc-QnA router: direct or sandbox")
        c.drawRightString(A4[0] - 18 * mm, 10 * mm, f"{doc.page}")
        c.setStrokeColor(RULE)
        c.setLineWidth(0.4)
        c.line(18 * mm, 13 * mm, A4[0] - 18 * mm, 13 * mm)
        c.restoreState()

    def afterFlowable(self, fl):
        if isinstance(fl, H):
            key = f"h{id(fl)}"
            self.canv.bookmarkPage(key)
            self.notify("TOCEntry", (fl.level - 1, fl.getPlainText(), self.page, key))
            self.canv.addOutlineEntry(fl.getPlainText(), key, level=fl.level - 1, closed=fl.level > 1)


def cvrow(m, sub):
    return M[m]["metrics"]["cv"]


def main():
    st = {r["source"]: r for r in D["stages"]["case_files"]}
    real_q = sum(st[k]["questions"] for k in ("doc_qna_174", "10 public benchmarks", "SynthDocBench"))
    gen_q = sum(st[k]["questions"] for k in ("SynthSandbox", "SynthDirect", "SynthSheets", "SynthSwap") if k in st)
    lc = D["labels"][FV]
    real = lc["real"]
    cvF = MF["metrics"]["cv"]
    key_ship = "t=1/3" if abs(THR - 1 / 3) < 1e-3 else next(k for k in cvF if k.startswith("t*"))
    fr = cvF[key_ship]["fused | real"]
    fg = cvF[key_ship]["fused | generated"]
    leak = cvF[key_ship]["fused | gen. direct (leak)"]
    para = MF["metrics"]["paraphrase"]["fused"]
    loso = MF["metrics"]["loso"]
    loso_acc = [v["route_accuracy"] for v in loso.values()]
    thr_txt = "1/3" if abs(THR - 1 / 3) < 1e-3 else f"{THR:.2f}"
    twins = D.get("twins") or {}
    tw_final = next((v for k, v in twins.items() if k.startswith(FINAL) and abs(float(k.split("@")[1]) - THR) < 0.01), None)
    HD = (D.get("heads") or {}).get("results") or {}

    story = []
    # ---------------- title page
    story += [Spacer(1, 30 * mm), P("Doc-QnA router: direct or sandbox", "title"),
              P("Problem, data creation, labelling, classifier and evaluation", "subtitle"),
              P(f"Report generated {D['generated']} · model {FV}", "subtitle"),
              Spacer(1, 10 * mm)]
    summ = [
        f"<b>Problem.</b> Each doc-QnA turn goes either <b>direct</b> (the raw file goes to the model, which answers in one reply) "
        f"or to the <b>sandbox</b> (the model writes and runs code on the file). Today every turn uses the sandbox.",
        f"<b>Router.</b> One small model (bge-small text encoder + 24 file statistics, {D['latency'].get('model_mb', 0):.0f} MB) "
        f"returns p_sandbox per turn in about {D['latency'].get('forward_ms_cpu_pdf', 0):.0f} ms on CPU, with no LLM call and no search index.",
        f"<b>Data.</b> {real_q:,} real questions with AO-v2 run evidence, plus {gen_q:,} generated questions in 4 sets (questions that need "
        f"code, read-only look-alikes, synthetic spreadsheets, and the same questions on smaller and larger copies of those spreadsheets). "
        f"{MF['n_rows']:,} questions are used for training.",
        f"<b>Labels.</b> Claude Fable labels every question offline in four stages: pass 1, taxonomy, re-check and a consistency pass. "
        f"No human labels.",
        f"<b>Result.</b> Each of the {sum(real.values()):,} real questions was scored by a model that never saw its file. "
        f"The router picks the right path for {pct(fr['route_accuracy'])} of them. Of the "
        f"{fr['sandbox_caught'].split('/')[1]} questions that need code, {fr['sandbox_caught'].split('/')[0]} go to the sandbox; "
        f"of the {fr['direct_kept'].split('/')[1]} that do not, {fr['direct_kept'].split('/')[0]} stay on the faster direct path. "
        f"Of the generated questions that only need reading, {pct(leak['wasted_sandbox_rate'])} are sent to the sandbox without "
        f"need (slower, but the answer is still right). Asking the same question in other words changes the path for only "
        f"{pct(para['real']['flip_rate'])} of real questions. When a whole benchmark is hidden from training and used only "
        f"for testing, the router is still {min(loso_acc) * 100:.0f}–{max(loso_acc) * 100:.0f}% right on it.",
    ]
    if HD:
        c = lambda v: HD[v]["cv"]["1/3"]["real"]["sandbox_caught"].split("/")[0]  # noqa: E731
        summ.append(f"<b>Model choice.</b> Gradient-boosted trees and a single decision tree were tested on the same data, folds and "
                    f"tests. The tree variants that need no torch catch fewer real sandbox questions ({c('D')} and {c('E')} of 21, "
                    f"against {c('A')}), and trees on the bge-small encoder need the same encoder and torch as the MLP, so the fused "
                    f"MLP is kept (Section 6.2).")
    story += B(summ)
    story += [PageBreak(), P("Contents", "h1")]
    toc = TableOfContents()
    toc.levelStyles = [S["toc1"], S["toc2"]]
    story += [toc, PageBreak()]

    # ---------------- 1 problem
    story += H1("1. Problem statement")
    story += [P("The doc-QnA assistant answers questions about files that users attach: PDFs (text or scanned), images, Word, "
                "PowerPoint, Excel and CSV files. Every turn can take one of two paths:")]
    story += [tbl([["Path", "What happens", "Needed for", "Cost"],
                   ["<b>direct</b>", "The raw file goes to the model with the question. The model answers in one response; no code runs.",
                    "Reading, finding, extracting, summarising, explaining and comparing content; reading tables and charts; "
                    "arithmetic on a handful of visible numbers.", "One model call."],
                   ["<b>sandbox</b>", "The model writes Python, runs it on the file in a sandbox, reads the output and may run more code "
                    "before it answers.", "Exact work over many values (count, sum, average, sort, filter, group or de-duplicate many "
                    "rows or items); making a new file or changing the file (split, convert, crop, export).",
                    "Several model calls plus code runs; slower."]],
                  [22, 52, 70, 30]), Spacer(1, 6)]
    rv = D["runs"]
    story += [P(f"Today the agent takes the sandbox for every turn. In the AO-v2 runs used here, {rv['with_sandbox_runs']:,} of "
                f"{rv['questions_run']:,} benchmark questions ran code ({rv['sandbox_runs']:,} code runs), and much of that code only "
                f"printed the file's text. Fable judged that only {real.get('sandbox', 0)} of {sum(real.values()):,} real questions "
                f"({pct(real.get('sandbox', 0) / sum(real.values()))}) need the sandbox."),
              P("A router decides the path per turn. Its two errors have different costs:")]
    story += B(["<b>Wrong direct</b>: the question needed code but went direct. The answer is likely wrong or incomplete "
                "(a count or a total read off a long table, or a file the model cannot produce). This is the costly error.",
                "<b>Wasted sandbox</b>: the question could be answered by reading but went to the sandbox. The answer is usually still "
                "right; the turn is slower and costs more."])
    story += [H3("Constraints"), *B(["One small model inside an existing service: no LLM call at routing time, no second model, "
                                     "no BM25 or search index.",
                                     "Inputs: the question text and cheap statistics of the attached file(s), computed in milliseconds.",
                                     "Runs on CPU."]),
              H3("What a good router does"), *B(["Sends every question that needs code to the sandbox, so exact counts, totals "
                                                 "and new files are not answered wrongly.",
                                                 "Keeps every other question on the direct path, which is faster and cheaper.",
                                                 "Takes the same path when the same question is asked in other words.",
                                                 "Works on kinds of documents it was not trained on."])]

    # ---------------- 2 overview
    story += H1("2. Overview of the approach")
    story += fig(chart_pipeline(), 172, "Figure 1. The three parts of the work. Labels are made offline by Claude Fable; at runtime only the router runs.")
    story += [P("Real questions alone are not enough: only about 2% need code, and they are mostly PDFs. So the data adds generated "
                "questions, each set built to teach one thing (Section 3). Fable labels every question from what the question needs, "
                "using the file's statistics and, for real questions, the evidence of the sandbox run (Section 4). The router is one "
                "network that reads the question and the file statistics together (Sections 5 and 6). It is tested by file, so a test "
                "file is never seen in training (Section 7).")]
    ex = D["examples"]
    sp, sw0 = ex["synth_pair"], (ex.get("swap_examples") or [None])[0]
    story += [H3("What each question set is for"),
              tbl([["Set", "What it is", "Example question"],
                   ["Real questions", "Questions asked by users (internal test set) and in public document benchmarks, with a "
                    "record of what the sandbox agent did on each.", esc(ex["real_sandbox"]["question"])],
                   ["SynthSandbox", "Questions GPT-5.4 wrote on the same PDFs so that they need code, because real ones are rare.",
                    esc(sp["sandbox_qs"][0]["question"])],
                   ["SynthDirect", "Questions that look like the SynthSandbox ones but only need reading, so the router learns the "
                    "need and not the wording.", esc(sp["direct_qs"][0]["question"])],
                   ["SynthSheets", "Spreadsheets built by our own script from 10 business recipes (no public dataset), with "
                    "questions written by GPT-5.4.", esc(ex["sheet"]["questions"][0]["question"])],
                   ["SynthSwap", "The same spreadsheet question asked again on a small and a large copy of the same sheet, so the "
                    "router learns that size changes the need.",
                    (esc(sw0["question"]) + " — " + "; ".join(f"{z['rows']:,} rows: {z['route']}" for z in sw0["sizes"])) if sw0 else ""]],
                  [26, 70, 78], zebra=True), Spacer(1, 4)]
    lab_all = D["labelling"][FV]
    total_cases = sum(r["questions"] for r in D["stages"]["case_files"])
    cons_ex = ex["consistency"]["items"]
    chg = next((it for it in cons_ex if it["old"].split(" / ")[0] != it["new"].split(" / ")[0]), cons_ex[0])
    story += [H3("What happens to the questions, step by step"),
              tbl([["Step", "Count", "What happens, with an example"],
                   ["1. Gather questions", f"{total_cases:,} gathered", f"{real_q:,} real questions plus {gen_q:,} written by GPT-5.4 "
                    "(table above)."],
                   ["2. Fable picks a path", f"{lab_all['pass1']:,} labelled", "Fable reads each question and its file's statistics and "
                    "answers direct or sandbox with a reason. Example: \"" + esc(ex["real_sandbox"]["question"]) + "\" on a "
                    "318-page report: sandbox, because it means counting every abbreviation in the file."],
                   ["3. Leave out unusable ones", f"{lab_all.get('excluded') or 0:,} left out", "Questions with no usable answer from the "
                    "sandbox agent, for example a file over 50 MB that the platform refused, or a question Fable's content filter "
                    "blocked."],
                   ["4. Second look at unsure labels", f"{lab_all['label_source'].get('recheck', 0):,} relabelled",
                    f"Fable looks again where it was unsure ({lab_all['flags'].get('low_confidence', 0)}) or where its reason and "
                    f"path disagreed ({lab_all['flags'].get('route_disagrees_with_category', 0)})."],
                   ["5. Make look-alikes agree", f"{lab_all['label_source'].get('consistency', 0):,} changed",
                    f"Near-identical questions are labelled together so they get the same path when they need the same thing: "
                    f"{lab_all['consistency_rows']:,} questions in {lab_all['consistency_groups']} groups. Example: \""
                    + esc(chg["question"]) + f"\" was first labelled {chg['old'].split(' / ')[0]} and was changed to "
                    f"{chg['new'].split(' / ')[0]}. Fable's reason: " + esc(chg["why"])],
                   ["6. Drop questions no category fits", f"{lab_all['new_category_rows']} dropped", "Too few to learn from."],
                   ["<b>7. Train</b>", f"<b>{MF['n_rows']:,} trained</b>", f"{sum(lc['real'].values()):,} real + "
                    f"{MF['n_rows'] - sum(lc['real'].values()):,} generated; {sum(v.get('sandbox', 0) for v in lc.values()):,} need code."],
                   ["+ one reworded copy each", "", "Same label as the original. Example: \"" + esc(ex["paraphrase"]["original"])
                    + "\" becomes \"" + esc(ex["paraphrase"]["train"]) + "\"."]],
                  [40, 28, 106]), Spacer(1, 4)]

    # ---------------- 3 data
    story += H1("3. Data sources and creation")
    story += [P("Seven question sets. Real sets carry run evidence from AO-v2; generated sets were written by GPT-5.4 to cover what "
                "the real data lacks. Generated questions were never run through AO-v2; Fable labels them from the question and the "
                "file statistics alone.")]
    rows = [["Set", "Questions", "Files", "File types", "Role"]]
    role = {"doc_qna_174": "internal test set: office files, PDFs, images", "10 public benchmarks": "real PDF questions (benchmarks below)",
            "SynthDocBench": "benchmark questions on synthetic PDFs", "SynthSandbox": "questions that need code, 2 per PDF",
            "SynthDirect": "read-only look-alikes of SynthSandbox", "SynthSheets": "spreadsheets built by our script (no public dataset)",
            "SynthSwap": "SynthSheets questions on smaller/larger copies"}
    for r in D["stages"]["case_files"]:
        rows.append([r["source"], f"{r['questions']:,}", f"{r['files']:,}", ", ".join(f"{k} {v}" for k, v in r["types"].items()), role.get(r["source"], "")])
    rows.append(["<b>Total</b>", f"<b>{total_cases:,}</b>", f"<b>{sum(r['files'] for r in D['stages']['case_files']):,}</b>", "", ""])
    story += [tbl(rows, [32, 19, 13, 50, 60]), Spacer(1, 4),
              P("Public benchmarks in the real PDF set: " + ", ".join(f"{k} {v}" for k, v in D["stages"]["pdfbench_by_benchmark"].items()) + ".", "cap")]

    # 3.1 real
    story += H2("3.1 Real questions and their AO-v2 runs")
    story += [P(f"The real questions come from the internal 174-question test set, a {st['10 public benchmarks']['questions']}-question "
                f"sample of 10 public PDF benchmarks, and {st['SynthDocBench']['questions']} SynthDocBench questions. The benchmark questions "
                f"were run through the AO-v2 agent on the sandbox path in {rv['batches']} batches. For each turn the run records the "
                f"code, its output, the final answer and whether a judge found it correct against the gold answer. The run outputs of "
                f"the 174 internal questions were lost, so Fable labels them from the question, the files and the gold answer.")]
    for kind, title in (("real_sandbox", "Example: a real question labelled sandbox"), ("real_direct", "Example: a real question labelled direct")):
        e = D["examples"][kind]
        story += example(f"{title} ({esc(e['benchmark'])})", [
            EX(f"<b>Question:</b> {esc(e['question'])}"), EX("<b>File:</b> " + esc("; ".join(e["files"]))),
            EX(f"<b>AO-v2 run:</b> {e['n_runs']} code run(s); first run:"), code(e["code"], max_lines=16), EX("<b>Output:</b>"), code(e["output"], max_lines=8),
            EX(f"<b>Final answer</b> (judged {'correct' if e['judged_correct'] else 'incorrect' if e['judged_correct'] is False else 'not judged'}): "
               f"{esc(e['final_answer'])}"), EX(f"<b>Gold:</b> {esc(e['gold'])}"),
            EX(f"<b>Fable's label:</b> {e['route']} · category <i>{esc(e['category'])}</i> · reason: {esc(e['pass1']['reason'])}")])

    # 3.2 SynthSandbox + 3.3 SynthDirect
    story += H2("3.2 SynthSandbox: questions that need code")
    story += [P(f"GPT-5.4 gets one PDF at a time: its statistics, outline, text from a few sampled pages, the questions already asked "
                f"about it, and two kinds of need to write for. It writes 2 questions per PDF ({st['SynthSandbox']['questions']:,} on "
                f"{st['SynthSandbox']['files']} PDFs). Each question must need code on that file, and the wording must not mention code, "
                f"so the router cannot learn the style instead of the need. The nine kinds of need:")]
    story += [tbl([["Need", "Meaning"],
                   ["count_many", "an exact count over many items (occurrences of a term, tables, figures)"],
                   ["aggregate_many", "a sum, average, minimum or maximum over many values"],
                   ["sort_filter_many", "sorting, ranking or filtering many rows or items"],
                   ["distinct_values", "the complete list of unique values across the file"],
                   ["exhaustive_search", "every place something occurs, with page numbers"],
                   ["produce_file", "a new file made from the content (CSV, Excel, chart image)"],
                   ["modify_file", "a changed copy of the file (split, extract pages, rotate)"],
                   ["file_structure", "exact structural facts reading cannot give reliably (fonts, embedded objects, page sizes)"],
                   ["image_ops", "work on the images in the file (crop a figure, extract every image)"]], [38, 136]), Spacer(1, 3),
              P(f"Fable did not accept all of them: it labelled {lc['SynthSandbox'].get('direct', 0)} of "
                f"{sum(lc['SynthSandbox'].values()):,} direct, mostly count or search questions on short PDFs, where reading is enough "
                f"(Section 4.6).")]
    story += H2("3.3 SynthDirect: read-only look-alikes")
    story += [P(f"If every generated question needs code, a router can learn that the generator's style means sandbox. SynthDirect "
                f"prevents this. For each PDF, GPT-5.4 sees that file's sandbox "
                f"questions and writes 2 questions on the same file and in the same style that only need reading "
                f"({st['SynthDirect']['questions']:,} questions). Kinds: count_few, aggregate_few, sort_filter_few, list_one_place, locate, "
                f"extract_to_reply, read_chart_figure, summarise_compare, visible_fact. Files with almost no text layer get only kinds "
                f"that can be read off page images. Each record keeps the sandbox question it mirrors.")]
    e = D["examples"]["synth_pair"]
    story += example("Example: SynthSandbox and SynthDirect questions on the same PDF", [
        EX("<b>File:</b> " + esc("; ".join(e["file_line"]))),
        tbl([["Set", "Question", "Written as", "Fable"]]
            + [["SynthSandbox", esc(q["question"]), brk(q["need"]), f"{q['fable_route']}<br/><i>{brk(q['category'])}</i>"] for q in e["sandbox_qs"]]
            + [["SynthDirect", esc(q["question"]), brk(q["kind"]), f"{q['fable_route']}<br/><i>{brk(q['category'])}</i>"] for q in e["direct_qs"]],
            [24, 80, 28, 40])])

    # 3.4 sheets
    story += H2("3.4 SynthSheets: synthetic spreadsheets")
    story += [P("The real data has only 5 workbooks, so 160 spreadsheets were built by our own script (make_synth_sheets.py); "
                "no public dataset is used. Each file follows one of 10 business recipes with a fixed random seed. "
                "locally (openpyxl), each from a fixed recipe and random seed:")]
    story += B(["10 business domains (tickets, assets, orders, HR, changes, contracts, daily metrics, expense claims, CMDB, risks), "
                "each with its own main sheet and columns;",
                "row count drawn from 5 size buckets: 6–20 (25%), 21–80 (20%), 81–600 (20%), 601–5,000 (20%) and 5,001–40,000 (15%);",
                "20% are CSV files; workbooks may add Summary (55%), Lookup (30%), Notes (40%) and Archive (20%) sheets, a chart "
                "(60% of workbooks with a Summary), highlighted rows (30%) and formula columns (35%)."])
    story += [P("GPT-5.4 sees each file's sheets, row counts, columns, first rows and notes, and writes 4 questions: one whose need "
                "depends on size (\"the same question is easy to read off a 12-row sheet\"), one that needs code at any size (make or "
                "change a file), and two plain reading questions.")]
    e = D["examples"]["sheet"]
    story += example(f"Example: {esc(e['name'])} ({e['rows']:,} rows, extra sheets: {esc(', '.join(e['extras']) or 'none')})", [
        tbl([["Kind", "Question", "Fable"]] + [[brk(q["kind"]), esc(q["question"]), f"{q.get('fable_route', '')}<br/><i>{brk(q.get('category', ''))}</i>"]
                                              for q in e["questions"]], [26, 106, 40])])

    # 3.5 swap
    story += H2("3.5 SynthSwap: the same question at other sizes")
    if "SynthSwap" in st:
        sw = st["SynthSwap"]
        story += [P(f"In SynthSheets every plain row-count question happens to be on a large sheet, so a model can learn \"row count means "
                    f"sandbox\" and send \"How many rows of data are in this sheet?\" to the sandbox even on a 7-row sheet. SynthSwap rebuilds each of the 160 workbooks at two other sizes from the "
                    f"same recipe and seed: the same sheets, columns, ID scheme and first rows, with only the row count changed. Sizes are "
                    f"small (6–80 rows), medium (81–5,000) and large (5,001–40,000); each question ends up asked at all three. The "
                    f"size-dependent and reading questions are asked again on each copy. The make-or-change-a-file questions are not, "
                    f"because they need code at any size. A question is not reused when it names an ID the copy lacks, quotes the "
                    f"original row count, or names the original file; none had to be dropped. Result: {sw['questions']:,} questions on "
                    f"{sw['files']} files.")]
        for x in (D["examples"].get("swap_examples") or [])[:2]:
            story += example(f"Example: one question at three sizes ({esc(x['kind'])})", [
                EX(f"<b>Question:</b> {esc(x['question'])}"),
                tbl([["Rows", "Fable", "Category", "Fable's reason"]] + [[f"{s['rows']:,}", s["route"], brk(s["category"]), esc(s["reason"])] for s in x["sizes"]],
                    [16, 16, 42, 98])])
    else:
        story += [P("(Not built yet.)")]

    # 3.6 paraphrases
    story += H2("3.6 Rewordings")
    story += [P("GPT-5.4 rewrites questions without changing their meaning or request, so a rewording inherits the original's label. "
                "Rewordings in other alphabets are rejected unless the original uses one. Two sets:")]
    story += B(["<b>train</b>: 1 rewording of every question, added to training with the original's label and file;",
                "<b>test</b>: 3 rewordings of every real question and of 300 generated ones (100 per set), never trained on; used to "
                "measure how often a rewording changes the route. A rewording is always in the same fold as its original."])
    e = D["examples"]["paraphrase"]
    story += example(f"Example: rewordings of a real question (label: {e['route']})", [
        EX(f"<b>Original:</b> {esc(e['original'])}"), EX(f"<b>Train rewording:</b> {esc(e['train'])}"),
        *[EX(f"<b>Test rewording {i}:</b> {esc(t)}") for i, t in enumerate(e["test"], 1)]])

    # ---------------- 4 labelling
    story += H1("4. Labelling")
    story += [P("There are no human labels. Every labelling stage is done by Claude Fable (claude-fable-5-1) through the internal gateway. "
                "Labelling runs offline in four stages. "
                "Each stage writes its own file and is cached, so new questions only cost new calls.")]
    story += [tbl([["Stage", "Calls", "Input", "Output"],
                   ["1. Pass 1", "one per question", "question, file statistics, run evidence (real) or \"not run\" (generated), gold answer",
                    "route, free reason tag, reason, confidence, need fields"],
                   ["2. Taxonomy", "batches of 100 new tags", "all reason tags with counts, routes and example reasons",
                    "categories, each with one route; tag → category map"],
                   ["3. Assign + re-check", "one per flagged question", "the question and the whole taxonomy",
                    "a category picked directly (route = the category's route)"],
                   ["4. Consistency", "one per group of ≤ 12", "near-identical questions with opposite routes and their files",
                    "one rule; a category for each question"]], [27, 30, 65, 52])]

    story += H2("4.1 Pass 1: what Fable sees and decides")
    story += [P("The system prompt defines the two routes and one rule: choose sandbox only for exact computation over more values "
                "than can be done reliably by reading, or for producing or changing a file. Three instructions matter:")]
    story += B(["<b>Judge what the question needs, not what the agent did.</b> The agent ran code on every turn, including turns where "
                "the code only printed text; its code and output are evidence of what the task involved.",
                "<b>File size is not the router's job.</b> Files over the direct path's limits go to the sandbox before the router runs; "
                "length matters only when the question itself needs exact work over many items.",
                "<b>Reason tags are free text</b>: a short snake_case name for the kind of need, general enough to apply to other files. "
                "Fable also fills four need fields: evidence (text, table, chart, figure, image, form, layout, metadata), operation "
                "(lookup, few_values_arithmetic, aggregate_many, count_many, distinct_values, summarise_explain, produce_or_modify_file), "
                "scope (single location, few pages, whole document) and target (the place the question names)."])
    e = D["examples"]["real_sandbox"]
    p1 = e["pass1"]
    story += example("Example: a pass-1 input and output (the real sandbox question of Section 3.1)", [
        code(f"QUESTION:\n{e['question']}\n\nATTACHED FILES:\n{e['files'][0]}\n\nWHAT THE SANDBOX AGENT DID (today every turn uses the "
             f"sandbox, even plain reading):\nrun 1 — {e['code'][:240]} …\noutput:\n{e['output'][:200]} …\n\nFINAL ANSWER (sandbox path), "
             f"judged {'CORRECT' if e['judged_correct'] else 'INCORRECT'}:\n{e['final_answer'][:200]}\n\nGOLD ANSWER:\n{e['gold']}", max_lines=30),
        EX("<b>Fable's reply:</b>"),
        code(json.dumps({k: p1[k] for k in ("route", "reason_tag", "reason", "confidence", "evidence", "operation", "scope", "target")}, ensure_ascii=False, indent=1))])
    story += [P("Generated questions show the same sections without run evidence: \"WHAT THE SANDBOX AGENT DID: not run (a question "
                "written for this file; judge only what it needs)\".")]

    story += H2("4.2 Taxonomy: from free tags to categories with fixed routes")
    tv = lab_all["taxonomy_versions"]
    story += [P(f"Pass 1 produced {lab_all['distinct_tags']:,} distinct tags. Fable groups them into categories: tags that describe the same "
                f"need are merged, needs that route differently are kept apart, and each category gets one route. New tags are then mapped "
                f"in batches of 100, and a new category is added only when none fits. <b>The final route of a question is its category's "
                f"route</b>, so one decision covers every question with the same need. The taxonomy has {tv[-1]['categories']} categories "
                f"covering {tv[-1]['tags']:,} tags; the full list is in Appendix A.")]
    tt = D["examples"]["taxonomy_tags"]
    story += example(f"Example: {tt['n_tags']} free tags mapped to <i>{esc(tt['category'])}</i> (first 14 shown)",
                     [EX(esc(", ".join(tt["tags"])))])

    story += H2("4.3 Assign and re-check")
    story += [P(f"Each question's tag is mapped to its category. Questions are flagged when the pass-1 confidence is below 0.7 "
                f"({lab_all['flags'].get('low_confidence', 0)}), when the pass-1 route disagrees with the category's route "
                f"({lab_all['flags'].get('route_disagrees_with_category', 0)}), or when the tag has no category. Flagged questions go "
                f"back to Fable with the whole taxonomy, and Fable picks the category directly. {lab_all['label_source'].get('recheck', 0)} "
                f"final labels come from a re-check.")]
    e = D["examples"].get("recheck")
    if e:
        story += example(f"Example: a re-check that changed the route ({esc(e['source'])})", [
            EX(f"<b>Question:</b> {esc(e['question'])}"),
            EX(f"<b>Pass 1:</b> {e['pass1']['route']}, tag <i>{esc(e['pass1']['reason_tag'])}</i>, confidence {e['pass1']['confidence']}: "
               f"{esc(e['pass1']['reason'])}"),
            EX(f"<b>Re-check:</b> {e['recheck']['route']}, category <i>{esc(e['recheck']['category'])}</i>, confidence "
               f"{e['recheck']['confidence']}: {esc(e['recheck']['why'])}")])

    story += H2("4.4 Exclusions")
    story += [P(f"{lab_all.get('excluded') or 0} questions are left out of training:")]
    story += [tbl([["Reason", "Questions"]] + [[esc(k), v] for k, v in sorted(lab_all["excluded_reasons"].items(), key=lambda x: -x[1])], [140, 34])]
    story += [P("A sandbox-path answer with no code runs means the agent never opened the PDF (it can only read a PDF by running code), "
                "so that answer says nothing about what the question needs.", "cap")]

    story += H2("4.5 Consistency pass")
    story += [P("Pass 1 makes one call per question, so near-identical questions can come back with opposite routes: \"How many pages "
                "does the report have in total?\" sandbox and \"How many pages does the report consist of?\" direct. The consistency pass "
                "embeds every question with bge-small and finds pairs with cosine ≥ 0.80 and different routes. It groups them (at most 12 "
                "per group) and sends each group to Fable in one call, with every question's file statistics. Fable states one rule and "
                "picks a category for each question. Routes may still differ inside a group when the questions or files really need "
                "different things: one page vs the whole file, a few items vs many, 12 rows vs 30,000 rows.")]
    story += [P(f"In total: {lab_all['consistency_groups']} groups, {lab_all['consistency_rows']:,} questions looked at, "
                f"{lab_all['label_source'].get('consistency', 0)} labels changed, {lab_all.get('consistency_route_changed', 0)} of them in route "
                f"(the rest changed category only).")]
    e = D["examples"].get("consistency")
    if e:
        story += example("Example: one consistency group", [
            EX(f"<b>Rule Fable applied:</b> {esc(e['rule'])}"),
            tbl([["Set", "Question", "Before → after", "Why"]] + [[brk(i["source"], 12), esc(i["question"]), f"{brk(i['old'])}<br/>→ {brk(i['new'])}", esc(i["why"])]
                                                                for i in e["items"]], [26, 58, 44, 44])])

    story += H2("4.6 Final labels and how Fable decides")
    rows = [["Set", "Questions", "direct", "sandbox"]]
    for s_ in ["real", "SynthSandbox", "SynthDirect", "SynthSheets", "SynthSwap"]:
        if s_ in lc:
            rows.append([{"real": "Real"}.get(s_, s_), f"{sum(lc[s_].values()):,}", f"{lc[s_].get('direct', 0):,}", f"{lc[s_].get('sandbox', 0):,}"])
    rows.append(["<b>Total trained</b>", f"<b>{sum(sum(x.values()) for x in lc.values()):,}</b>",
                 f"<b>{sum(x.get('direct', 0) for x in lc.values()):,}</b>", f"<b>{sum(x.get('sandbox', 0) for x in lc.values()):,}</b>"])
    story += [tbl(rows, [50, 40, 40, 44]), Spacer(1, 4)]
    story += fig(chart_labels(lc), 160, "Figure 2. Training labels by set.")
    story += [P("Fable's decisions follow what the question needs and how much of the file it covers. Every question to make or change "
                "a file, about file internals or about image operations is sandbox. For counts, totals and searches, the share labelled "
                "sandbox grows with the file:")]
    story += fig(chart_fable_size(), 172, "Figure 3. Share of questions Fable labelled sandbox. Left: PDF questions GPT-5.4 wrote to need work over many "
                                          "items, by PDF length; on a short PDF those items are few enough to read. Right: size-dependent spreadsheet "
                                          "questions, by row count.")
    bn = D["fable_size"].get("synth_sandbox_by_need") or {}
    if bn:
        story += [P("By the kind of need GPT-5.4 wrote for (all SynthSandbox questions):"),
                  tbl([["Need written for", "Questions", "Labelled sandbox", "Share"]]
                      + [[brk(k), sum(v.values()), v.get("sandbox", 0), pct(v.get("sandbox", 0) / max(1, sum(v.values())), 0)]
                         for k, v in bn.items()], [50, 30, 34, 24]), Spacer(1, 4)]
    story += [P("<b>Label quality.</b> Real labels rest on run evidence. Generated labels are Fable's judgment of the question and the "
                "file statistics: clear for files to produce, file internals, and a few values vs many. The grey zone is a couple of "
                "dozen values scattered through a long document. A check of generated labels against AO-v2 runs on both paths was "
                "proposed but not done.")]

    # ---------------- 5 features
    story += H1("5. Inputs: question text and file statistics")
    story += [P("The router reads two inputs, both computed by the same code at training time and at runtime "
                "(doc_features.py and featurize.py; PyMuPDF plus the Python standard library):")]
    story += B(["<b>Text</b>: the file families in brackets, then the question, for example <font name='Mono'>[pdf] How many tables are "
                "there?</font> or <font name='Mono'>[sheet] What is the total of the Amount column?</font> At most 128 tokens.",
                "<b>24 file statistics</b>, summed or maxed over all attached files. PDF numbers come from 8 evenly spaced sample pages, "
                "so the cost does not grow with page count. Office files are read from their zip XML."])
    story += [tbl([["Feature", "What it is", "Why it can matter for the route"],
                   ["n_files", "number of attached files", "work across several files (compare, merge) often needs code"],
                   ["size_mb_total, size_mb_max", "total and largest file size", "a rough size signal: big files usually hold many pages, rows or images"],
                   ["has_pdf, has_sheet, has_doc, has_slides, has_image, has_text, has_other", "which file types are attached (7 flags)",
                    "the same question can need different work on a PDF, a deck, a Word file or an image"],
                   ["content_units_total", "PDF pages + sheet rows + slides + docx paragraphs + text lines",
                    "how much content there is: a count over many units needs code, over a few it can be read"],
                   ["est_text_chars_total", "estimated characters of text in all files",
                    "how much text there is to search: finding every mention in a lot of text needs code"],
                   ["pdf_pages_max", "pages of the longest PDF", "\"every page that mentions X\" is reading in 5 pages and code in 300"],
                   ["pdf_text_layer_min", "share of sampled pages with extractable text (0 = scanned)",
                    "on a scanned PDF code cannot search the text, so the page images must be read"],
                   ["pdf_image_page_ratio_max", "share of sampled pages with an embedded image",
                    "image-heavy files: extracting or counting images needs code"],
                   ["pdf_encrypted_any, pdf_form_any", "encrypted PDF; fillable form", "form fields and protected files are read exactly only with code"],
                   ["sheet_rows_max, sheet_count_total, sheet_formula_cells_total", "largest sheet's rows; number of sheets; formula cells",
                    "totals and counts over many rows need code (spreadsheets now go to the sandbox by rule, before the model)"],
                   ["slides_total", "pptx slides", "deck length, like pages for a PDF"],
                   ["doc_paragraphs_total, doc_tables_total", "docx paragraphs (table cells included) and tables",
                    "Word file length, and how much of it is tables"],
                   ["image_megapixels_max", "pixel size of the largest image", "cropping, resizing or measuring an image needs code; reading it does not"]],
                  [46, 52, 76]), Spacer(1, 3),
              P(f"Feature extraction time (median): {D['latency'].get('features_ms_pdf', 0):.0f} ms for a {D['latency'].get('pdf_pages', '')}-page "
                f"PDF and {D['latency'].get('features_ms_xlsx_40000_rows', 0):.0f} ms for a 40,000-row workbook.", "cap")]

    # ---------------- 6 classifier
    story += H1("6. Classifier")
    story += H2("6.1 One fused network")
    story += [code(
        '  question text: "[sheet] How many rows ...?"            24 file statistics\n'
        '        │                                                      │\n'
        '  bge-small-en-v1.5 encoder (fine-tuned, 33M)      sign·log1p → standardise → + 24 missing flags\n'
        '        │ [CLS] vector (384)                                   │ 48 values\n'
        '        │                                              MLP 48 → 64 → 64\n'
        '        └──────────────── concatenate (448) ───────────────────┘\n'
        '                                  │\n'
        '                 dropout → Linear 448 → 256 + GELU → dropout\n'
        '                                  │\n'
        '        ┌─────────────────────────┼──────────────────────────┐\n'
        '   route logit → sigmoid    category head           operation and scope heads\n'
        '   = p_sandbox (runtime)    (training only)         (training only)', 110),
              Spacer(1, 5),
              P("The file statistics enter the same network as the question, and the encoder is fine-tuned together with the file "
                "branch, so the model can learn that a count over 30,000 rows needs code and a count over 12 rows does not. The "
                "auxiliary heads predict Fable's category (taxonomy), operation and scope; they shape the shared layer during training "
                "and are not used at runtime.")]
    story += [tbl([["Setting", "Value"],
                   ["Loss", "binary cross-entropy on the route + 0.5 × category CE + 0.2 × operation CE + 0.2 × scope CE"],
                   ["Categories", f"taxonomy categories with ≥ 8 training rows; rarer ones merged into other_direct / other_sandbox ({MF['categories']} targets)"],
                   ["Optimiser", "AdamW, weight decay 0.01; learning rate 3e-5 for the encoder and 1e-3 for the heads; 6% warm-up, then linear decay; gradient clip 1.0"],
                   ["Training", "4 epochs, batch 32, max 128 tokens, dropout 0.1, Apple MPS; about 50 minutes for 5 folds, 8 held-out-source runs and the final model"],
                   ["Augmentation", "each question's training rewording, with the original's label and file statistics"],
                   ["Threshold", f"1/3: a wrong direct costs more than a wasted sandbox run. The tuned t* (highest threshold with out-of-fold "
                                 f"wrong-direct ≤ 2% over all rows) is {MF['threshold_tuned']:.2f}; both are compared in Section 7"],
                   ["Ablation", "<i>question only</i>: the same network without the file branch (Section 7.1)"]], [32, 142])]

    story += H2("6.2 Why an MLP and not trees")
    if HD:
        story += [P("Trees cannot read raw text, so each tree variant gets a text representation plus the same 24 file statistics. "
                    "Three tree variants were compared with the fused MLP on the same rows, the same 5 folds by file, the same "
                    "training rewordings and the same tests (compare_heads.py). Tree settings were fixed, not tuned: gradient-boosted "
                    "trees (scikit-learn HistGradientBoosting, 300 rounds, 31 leaves) and one decision tree (depth 6). Missing file "
                    "statistics are -1.")]
        names = {"A": "Fused MLP (shipped)", "B": "GBT, bge-small", "D": "GBT, words", "E": "Tree, words"}
        story += [tbl([["Variant", "Text input", "Classifier", "Needs at runtime"],
                       [names["A"], "bge-small, fine-tuned with the file branch", "MLP (Section 6.1)", "torch, transformers"],
                       [names["B"], "bge-small, frozen ([CLS], normalised)", "gradient-boosted trees", "torch, transformers, scikit-learn"],
                       [names["D"], "word 1–2-gram counts (3,000 most common)", "gradient-boosted trees", "scikit-learn"],
                       [names["E"], "word 1–2-gram counts (3,000 most common)", "one decision tree, depth 6", "scikit-learn"]],
                      [34, 62, 40, 38]), Spacer(1, 5)]
        rows = [["Variant", "Real sandbox caught", "Real direct kept", "Generated sandbox caught", "Generated direct kept",
                 "Rewording flips: real / real sandbox", "Small sheets", "Worst held-out source"]]
        for v in ("A", "B", "D", "E"):
            r_ = HD[v]
            cv_ = r_["cv"]["1/3"]
            rows.append([f"<b>{names[v]}</b>" if v == "A" else names[v], cv_["real"]["sandbox_caught"].replace("/", " / "),
                         cv_["real"]["direct_kept"].replace("/", " / "), cv_["generated"]["sandbox_caught"].replace("/", " / "),
                         cv_["generated"]["direct_kept"].replace("/", " / "),
                         f"{pct(r_['paraphrase']['real']['flip_rate'])} / {pct(r_['paraphrase']['real sandbox']['flip_rate'])}",
                         pct(r_["twins"]["small"]["route_accuracy"]), pct(min(m["route_accuracy"] for m in r_["loso"].values()))])
        story += [tbl(rows, [27, 20, 20, 22, 22, 25, 18, 20], zebra=True),
                  P("Out-of-fold, threshold 1/3. Small sheets: SynthSwap questions on 6–80-row sheets. Worst held-out source: the "
                    "lowest accuracy over the 8 leave-one-source-out runs.", "cap")]
        rows = [["Variant", "Disk", "Memory (RSS)", "Load time", "Model time per question"]]
        for v in ("A", "B", "D", "E"):
            h_ = HD[v].get("hosting") or {}
            disk = h_.get("disk_mb", 0)
            rows.append([names[v], f"{disk:.0f} MB" if disk >= 1 else f"{disk * 1000:.0f} KB", f"{h_.get('rss_mb', 0)} MB",
                         f"{h_.get('load_s', 0):.1f} s", f"{h_.get('model_ms', 0):.1f} ms"])
        story += [tbl(rows, [40, 30, 34, 30, 40], zebra=True),
                  P(f"CPU, one question, median of 50. Computing the file statistics takes the same time for every variant "
                    f"({D['latency'].get('features_ms_xlsx_40000_rows', 0):.0f}–{D['latency'].get('features_ms_pdf', 0):.0f} ms, "
                    f"Section 5). The word-based variants were measured in a process without torch.", "cap")]
        cA, cB, cD, cE = (HD[v]["cv"]["1/3"] for v in ("A", "B", "D", "E"))
        held = lambda v: (sum(int(m["sandbox_caught"].split("/")[0]) for m in HD[v]["loso"].values()),  # noqa: E731
                          sum(int(m["sandbox_caught"].split("/")[1]) for m in HD[v]["loso"].values()))
        miss = lambda c_: int(c_["generated"]["sandbox_caught"].split("/")[1]) - int(c_["generated"]["sandbox_caught"].split("/")[0])  # noqa: E731
        story += [P(f"<b>Decision: the fused MLP.</b> The two variants that would make hosting simpler (scikit-learn only, under 1 MB, "
                    f"no torch) catch fewer real sandbox questions: {cD['real']['sandbox_caught'].split('/')[0]} and "
                    f"{cE['real']['sandbox_caught'].split('/')[0]} of 21, against {cA['real']['sandbox_caught'].split('/')[0]} for the MLP. "
                    f"Each one missed is a wrong direct, the costly error. On held-out sources they catch {held('D')[0]} and {held('E')[0]} of "
                    f"the {held('A')[1]} sandbox questions, against {held('A')[0]} for the MLP. Trees on the "
                    f"bge-small encoder catch {cB['real']['sandbox_caught'].split('/')[0]} of 21 and keep more real questions direct, "
                    f"but they need the same encoder and torch as the MLP, so hosting is no simpler. They also miss {miss(cB)} generated "
                    f"sandbox questions (MLP: {miss(cA)}) and change route on {pct(HD['B']['paraphrase']['real sandbox']['flip_rate'])} "
                    f"of rewordings of real sandbox questions (MLP: {pct(HD['A']['paraphrase']['real sandbox']['flip_rate'])}).")]
    story += H2("6.3 Using the model")
    story += [code("from predict_fused import FusedRouter\n"
                   "router = FusedRouter(\"models/v6/router\")                 # load once at start-up\n"
                   "router.route(\"What is the total of the Amount column?\", [\"claims.xlsx\"])\n"
                   "# -> {\"route\": \"sandbox\", \"p_sandbox\": 0.97, \"threshold\": 0.3333}\n"
                   "router.p_sandbox(question, files)                       # if the doc_features dicts already exist"),
              Spacer(1, 4),
              P(f"Model size {D['latency'].get('model_mb', 0):.0f} MB (encoder, tokenizer, heads and router.json with the feature scaling and "
                f"threshold). One forward pass takes about {D['latency'].get('forward_ms_cpu_pdf', 0):.0f} ms on CPU. Needs torch, "
                f"transformers, numpy and PyMuPDF. The bundle folder holds the model, this code and all the data (Appendix B).")]

    # ---------------- 7 evaluation
    story += H1("7. Evaluation")
    story += [P("Every score is <b>out-of-fold</b> and split <b>by file</b>: questions on the same file are always in the same fold "
                "(GroupKFold, 5 folds), so a test file was never seen in training. Real and generated questions are scored separately: "
                "real questions show what production will see, generated ones test the hard cases. Terms used below:")]
    story += B(["<b>sandbox caught</b>: labelled sandbox and routed sandbox (the rest are wrong directs);",
                "<b>direct kept</b>: labelled direct and routed direct (the rest are wasted sandbox runs);",
                "<b>leak</b>: generated questions labelled direct that the router sends to the sandbox (style learned instead of need)."])
    story += H2("7.1 Cross-validation")
    rows = [["Network", "Threshold", "Real acc.", "Real sandbox caught", "Real direct kept", "Gen. acc.", "Gen. sandbox caught", "Leak"]]
    for tk, tab in cvF.items():
        for var in ("fused", "q_only"):
            r_, g_, l_ = tab[f"{var} | real"], tab[f"{var} | generated"], tab[f"{var} | gen. direct (leak)"]
            ship = tk == key_ship and var == "fused"
            name = ("fused (shipped)" if ship else "fused") if var == "fused" else "question only"
            rows.append([f"<b>{name}</b>" if ship else name, tk.replace("t=", "").replace("t*=", "t* = "), pct(r_["route_accuracy"]),
                         r_["sandbox_caught"].replace("/", " / "), r_["direct_kept"].replace("/", " / "), pct(g_["route_accuracy"]),
                         g_["sandbox_caught"].replace("/", " / "), pct(l_["wasted_sandbox_rate"])])
    story += [tbl(rows, [26, 22, 15, 23, 23, 15, 34, 16], zebra=True), Spacer(1, 3),
              P(f"Out-of-fold over all {MF['n_rows']:,} training rows. <i>question only</i> is the same network without the file branch.", "cap")]
    story += [P("Reading the file helps: at both thresholds the fused network is more accurate on generated questions and sends fewer "
                "generated direct questions to the sandbox than the same network without the file branch.")]

    story += H2("7.2 Choosing the threshold")
    story += fig(chart_threshold(), 172, f"Figure 4. Out-of-fold: share of sandbox questions caught and direct questions kept, by threshold. "
                                         f"Dashed: 1/3 and the tuned t*.")
    ms = D["misses"].get(FINAL) or []
    story += [P(f"Real sandbox questions are few ({fr['sandbox_caught'].split('/')[1]}), so each one is about "
                f"{100 / int(fr['sandbox_caught'].split('/')[1]):.0f} points of the real catch rate. A wrong direct costs more than a "
                f"wasted sandbox run, so the shipped threshold leans towards the sandbox.")]
    if ms:
        story += [H3(f"Real questions the router gets wrong at threshold {thr_txt} (public sources)"),
                  tbl([["Source", "Question", "Label", "p_sandbox"]] + [[esc(x["source"]), esc(x["question"]), x["route"], f"{x['p']:.2f}"] for x in ms],
                      [31, 105, 18, 20])]

    story += H2("7.3 Rewordings")
    rows = [["Network", "Set", "Rewordings", "Route flips", "Acc. rewordings", "Acc. originals"]]
    for var in ("fused", "q_only"):
        for s_, v in MF["metrics"]["paraphrase"][var].items():
            rows.append(["fused (shipped)" if var == "fused" else "question only", s_, f"{v['n']:,}", pct(v["flip_rate"]),
                         pct(v["accuracy_on_rewordings"]), pct(v["accuracy_on_originals"])])
    story += [tbl(rows, [30, 28, 24, 24, 34, 34], zebra=True), Spacer(1, 3),
              P(f"Held-out rewordings of held-out questions, threshold {thr_txt}. Rewordings of the few real sandbox questions flip "
                f"most often, so wording still matters near the decision line.", "cap")]

    story += H2("7.4 Leave one real source out")
    story += [P("One benchmark at a time is hidden: the model is retrained without any of its questions or files, then tested "
                "on it. This is like a customer bringing a kind of document the router has never seen. It is repeated for each "
                "real source with at least 50 questions.")]
    rows = [["Held-out source", "Questions", "Accuracy", "Sandbox caught", "Direct kept"]]
    for k, v in loso.items():
        rows.append([esc(k.split(" (")[0]), v["n"], pct(v["route_accuracy"]), v["sandbox_caught"].replace("0/0", "–").replace("/", " / "),
                     v["direct_kept"].replace("/", " / ")])
    story += [tbl(rows, [50, 26, 26, 36, 36], zebra=True)]

    story += H2("7.5 Same question, different file size")
    if tw_final:
        rows = [["Sheet size", "Questions", "Accuracy", "Sandbox caught", "Direct kept"]]
        for s_, lab_ in (("small", "Small (6–80 rows)"), ("medium", "Medium (81–5,000)"), ("large", "Large (5,001–40,000)"), ("all", "<b>All</b>")):
            v = tw_final[s_]
            rows.append([lab_, f"{v['n']:,}", pct(v["acc"]), frac(v["caught"], v["sandbox"]), frac(v["kept"], v["direct"])])
        story += [P(f"The {D['stages']['case_files'][-1]['questions']:,} SynthSwap questions, scored out-of-fold against Fable's labels "
                    f"at threshold {thr_txt}: the fold model never saw that twin file.")]
        story += [tbl(rows, [44, 30, 30, 35, 35], zebra=True), Spacer(1, 5)]
    story += fig(chart_size_demo(), 168, "Figure 5. p_sandbox for four questions on new expense-claim workbooks of 8 to 40,000 rows, built from "
                                         "seeds never used in training. The first three should move from direct to sandbox as the sheet grows; "
                                         "a lookup of one claim by its ID should stay direct.")

    # ---------------- 8 final status
    sd = D["size_demo"]
    tot = sd[FINAL]["p"][0]
    p200 = tot[sd["sizes"].index(200)]
    first = next(n for n, p_ in zip(sd["sizes"], tot) if p_ > THR)
    lat = D["latency"]
    story += H1("8. Final status and limits")
    story += H2("8.1 Status")
    story += [tbl([["Item", "Status"],
                   ["Labels", f"Done. {MF['n_rows']:,} training questions, every label from Claude Fable (Section 4)."],
                   ["Model", f"Done. {FV} fused MLP, threshold {thr_txt}, {lat.get('model_mb', 0):.0f} MB, about "
                             f"{lat.get('forward_ms_cpu_pdf', 0):.0f} ms per turn on CPU. In bundle/models/{FV}/router/."],
                   ["Model choice", "Done. MLP kept over gradient-boosted trees and a single tree (Section 6.2)."],
                   ["Evaluation", "Done. Cross-validation, rewordings, held-out sources and size twins (Section 7)."],
                   ["Label check on AO-v2", "Not run. Generated labels have not been run on both paths."]],
                  [52, 122])]
    story += H2("8.2 Limits")
    story += B([f"<b>Generated labels are Fable's judgment</b>, not results of AO-v2 runs.",
                f"<b>Real sandbox questions are few</b> ({real.get('sandbox', 0)}), so the real catch rate moves in steps of about "
                f"{100 / max(1, real.get('sandbox', 1)):.0f} points.",
                "<b>docx and pptx are thin</b>: 9 docx and 5 pptx files, all in the internal set.",
                "<b>File-size limits are a separate rule</b>: files too large for the direct path go to the sandbox before the router. "
                "That rule needs the direct model's context window and its token cost per page image."])

    story += H2("8.3 Planned: how small can the text encoder be?")
    story += [P("<b>What is being tested.</b> The text encoder turns the question into numbers for the router. There are two "
                "kinds. A <b>transformer</b> (like the current bge-small) reads the whole question and works out each word from its "
                "neighbours, so it understands word order and scope (\"figures on pages 1-6\" versus \"every figure in the "
                "report\"). A <b>static</b> model is a lookup table: one fixed list of numbers per word piece, averaged over the "
                "question. It is 50-100 times faster and tiny, but it ignores word order. Most of a model's size is its "
                "vocabulary table (one row per word piece); multilingual models need very large tables (about 100 languages), "
                "so none fits under 50 MB unless its vectors are shortened."),
              P("Every candidate is trained exactly like the current model (same data, folds, rewordings and threshold) and "
                "measured the same way: cross-validation on real and generated questions, rewording flips and ScopeTest for "
                "quality; latency per request (p50, p95), throughput (one at a time and in batches of 32), peak memory, disk "
                "size and load time on CPU for hosting.")]
    enc = [["Model", "Type", "Languages", "Size", "Why it is in the study"],
           ["<b>Under 50 MB</b>", "", "", "", ""],
           ["potion-base-2M", "static", "English", "7.6 MB", "smallest usable static model"],
           ["potion-base-4M", "static", "English", "15.1 MB", "static, mid size"],
           ["potion-base-8M", "static", "English", "30.2 MB", "near-best static classification score at 8M parameters"],
           ["blink-8M", "static", "English", "30.7 MB", "best overall static English model reported"],
           ["static-similarity-mrl-multilingual-v1 (64 numbers per word)", "static", "50 languages", "about 27 MB",
            "the only multilingual option under 50 MB"],
           ["bert-tiny (2 layers × 128)", "transformer", "English", "17.7 MB", "fastest contextual model; plain BERT"],
           ["bge-micro-v2 (3 layers × 384)", "transformer", "English", "34.8 MB", "distilled from bge; keeps word order"],
           ["bert-mini (4 layers × 256)", "transformer", "English", "45.1 MB", "small contextual model; plain BERT"],
           ["bge-small-en-v1.5, stored as 8-bit integers", "transformer", "English", "about 34 MB",
            "the current model at a quarter of the size"],
           ["<b>Over 50 MB (comparison)</b>", "", "", "", ""],
           ["bge-small-en-v1.5 (current)", "transformer", "English", "133 MB", "today's model"],
           ["paraphrase-MiniLM-L3-v2", "transformer", "English", "70 MB", "3 layers: about a quarter of the compute"],
           ["all-MiniLM-L6-v2", "transformer", "English", "91 MB", "6 layers: about half of the compute"],
           ["multilingual-e5-small", "transformer", "about 100 languages", "470 MB", "standard small multilingual encoder"],
           ["granite-embedding multilingual", "transformer", "about 100 languages", "about 430 MB", "6 layers: half of e5-small's compute"],
           ["Bekko a8m", "transformer", "100+ languages", "124 MiB", "about 8M parameters of computation"],
           ["potion-multilingual-128M", "static", "101 languages", "512 MB", "strongest static multilingual model"]]
    story += [tbl(enc, [52, 22, 26, 22, 52], zebra=True), Spacer(1, 3),
              P("Sizes are the published weight files. Scores reported on public benchmarks are the model authors' own; this "
                "study measures every model on the router's data.", "cap")]

    # ---------------- appendix
    story += [PageBreak()] + H1("Appendix A. Taxonomy: categories and routes")
    cats = sorted((c for c in lab_all["categories"] if c.get("count")), key=lambda c: (c["route"], -c["count"]))
    story += [tbl([["Category", "Route", "Questions", "Definition"]] + [[brk(c["name"], 28), c["route"], c.get("count") or "", esc(c["definition"])] for c in cats],
                  [50, 16, 19, 89], zebra=True)]
    story += H1("Appendix B. Where things are")
    story += [tbl([["Path (under doc_qna/router/)", "What"],
                   ["bundle/README.md", "every file and CSV column explained"],
                   [f"bundle/models/{FV}/router/", "the shipped model (encoder, heads.pt, router.json)"],
                   [f"bundle/models/{FV}/metrics.json, oof_predictions.jsonl", "all scores; out-of-fold p_sandbox per question"],
                   [f"bundle/data/{FV}/all_cases.csv", "one row per question: text, files, statistics, every label stage, predictions"],
                   [f"bundle/data/{FV}/dataset_consistent.jsonl", "the training rows"],
                   [f"bundle/data/{FV}/labels/", "pass1, recheck, excluded, taxonomy, consistency records"],
                   ["bundle/data/cases/", "the 7 question sets with their file paths"],
                   ["bundle/data/generated/", "GPT-5.4 output behind each generated set; the synthetic spreadsheets"],
                   ["bundle/code/", "doc_features.py, featurize.py, predict_fused.py, train_fused.py"],
                   ["labeler.py, consistency.py, gen_*.py, make_synth_sheets.py, gen_file_swap.py", "the pipeline scripts that rebuild everything"],
                   ["compare_heads.py", "the MLP vs trees comparison of Section 6.2"]],
                  [80, 94])]

    doc = Doc(OUT)
    doc.multiBuild(story)
    print("->", OUT)


if __name__ == "__main__":
    main()
