"""Patent drawings for the document-question router: black-and-white line drawings with reference numerals.

FIG. 1  high-level design: the system, its two answer paths and offline training
FIG. 2  low-level design: routing one question (method steps)
FIG. 3  low-level design: building the labels and training the router
FIG. 4  low-level design: the classifier network

Each sheet is 170 x 260 mm (the drawing area of an A4 sheet inside patent margins); reference numerals are
12.5 pt (about 3.2 mm high). Output: patent/figures/fig{1..4}_*.{pdf,svg,png}

    <python with matplotlib> scripts/patent_figures.py
"""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyBboxPatch, Polygon  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "patent/figures"
OUT.mkdir(parents=True, exist_ok=True)
plt.rcParams.update({"font.family": "Arial", "svg.fonttype": "none", "pdf.fonttype": 42})
MM = 1 / 25.4
W, H = 170, 260
FT, FB, FN, FL, FF = 11, 9.5, 12.5, 9.5, 18      # title, body, numeral, arrow label, figure label (pt)
LT, LB, GAP = 4.5, 4.0, 1.5                       # line heights (mm) for title / body text, gap between them
LW = 1.0
K = "black"
DASH = (0, (4.5, 2.5))


def page():
    fig = plt.figure(figsize=(W * MM, H * MM))
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, W)
    ax.set_ylim(H, 0)
    ax.axis("off")
    return fig, ax


def text_block(ax, cx, cy, title, body, ft=FT, fb=FB, ha="center", mono=False):
    nt = len(title.split("\n")) if title else 0
    nb = len(body.split("\n")) if body else 0
    total = nt * LT + (GAP if nt and nb else 0) + nb * LB
    y0 = cy - total / 2
    if nt:
        ax.text(cx, y0 + nt * LT / 2, title, ha=ha, va="center", fontsize=ft, weight="bold", linespacing=1.15, zorder=3)
    if nb:
        ax.text(cx, y0 + nt * LT + (GAP if nt else 0) + nb * LB / 2, body, ha=ha, va="center", fontsize=fb, linespacing=1.2,
                zorder=3, family="monospace" if mono else None)


def box(ax, x, y, w, h, title="", body="", dashed=False, r=1.8, ft=FT, fb=FB):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle=f"round,pad=0,rounding_size={r}", fc="white", ec=K, lw=LW,
                                ls=DASH if dashed else "-", zorder=2))
    if title or body:
        text_block(ax, x + w / 2, y + h / 2, title, body, ft, fb)


def frame(ax, x, y, w, h, label):
    """Dashed boundary of a subsystem, its name in the top-left corner."""
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0,rounding_size=3", fc="none", ec=K, lw=LW, ls=DASH, zorder=1))
    ax.text(x + 3.5, y + 4.3, label, ha="left", va="center", fontsize=9, weight="bold", zorder=3)


def num(ax, x, y, n, side="ne", d=3.2):
    """Reference numeral with a short leader line starting at (x, y)."""
    dx = {"ne": 1, "nw": -1, "se": 1, "sw": -1, "e": 1.3, "w": -1.3}[side]
    dy = {"ne": -1, "nw": -1, "se": 1, "sw": 1, "e": 0, "w": 0}[side]
    ax.plot([x, x + dx * d * 0.6], [y, y + dy * d * 0.6], color=K, lw=0.7, zorder=4)
    ax.text(x + dx * d, y + dy * d, str(n), ha="left" if dx > 0 else "right",
            va="center" if dy == 0 else ("bottom" if dy < 0 else "top"), fontsize=FN, zorder=4)


def bnum(ax, x, y, w, n, inset=6):
    """Numeral above a box's top edge, near its right end."""
    num(ax, x + w - inset, y, n, "ne", 2.8)


def arrow(ax, pts, label=None, lpos=None, lha="center", dashed=False, head=True, rot=0):
    xs, ys = zip(*pts)
    ax.plot(xs, ys, color=K, lw=LW, ls=DASH if dashed else "-", zorder=3, solid_joinstyle="miter", dash_joinstyle="miter")
    if head:
        ax.annotate("", xy=pts[-1], xytext=pts[-2], zorder=4,
                    arrowprops=dict(arrowstyle="-|>,head_length=0.6,head_width=0.3", lw=LW, color=K, shrinkA=0, shrinkB=0))
    if label:
        ax.text(*lpos, label, ha=lha, va="center", fontsize=FL, style="italic", zorder=5, rotation=rot, linespacing=1.1,
                bbox=dict(fc="white", ec="none", pad=0.8))


def diamond(ax, cx, cy, hw, hh, title, dashed=False):
    ax.add_patch(Polygon([(cx, cy - hh), (cx + hw, cy), (cx, cy + hh), (cx - hw, cy)], closed=True, fc="white", ec=K, lw=LW,
                         ls=DASH if dashed else "-", zorder=2))
    ax.text(cx, cy, title, ha="center", va="center", fontsize=FB + 0.5, weight="bold", linespacing=1.15, zorder=3)


def label(ax, x, y, s, ha="left"):
    ax.text(x, y, s, ha=ha, va="center", fontsize=FL, style="italic", zorder=5)


def dot(ax, x, y):
    ax.plot([x], [y], "o", ms=3, color=K, zorder=5)


def save(fig, ax, name, figno):
    ax.text(W / 2, H - 6, f"FIG. {figno}", ha="center", va="center", fontsize=FF, weight="bold")
    for ext in ("pdf", "svg", "png"):
        fig.savefig(OUT / f"{name}.{ext}", dpi=300 if ext == "png" else None, facecolor="white")
    plt.close(fig)
    print("->", OUT / f"{name}.pdf")


# ------------------------------------------------------------------ FIG. 1  high-level design
def fig1():
    fig, ax = page()
    box(ax, 50, 8, 56, 14, "User device", "question + file(s)")
    bnum(ax, 50, 8, 56, 102)
    arrow(ax, [(78, 22), (78, 29)])
    box(ax, 33, 29, 90, 14, "Question-answering service", "receives each question and its files")
    bnum(ax, 33, 29, 90, 104)

    frame(ax, 6, 50, 150, 64, "ROUTER")
    num(ax, 156, 52, 110, "ne", 3.4)
    bw, y1, y2, bh = 38, 59, 87, 19
    xa, xb, xc = 12, 62, 112                                    # left, middle, right column of the router
    box(ax, xc, y1, bw, bh, "File-type rule", "spreadsheet:\ncode path")
    bnum(ax, xc, y1, bw, 112)
    box(ax, xb, y1, bw, bh, "File statistics", "pages, images,\ntext, size ...")
    bnum(ax, xb, y1, bw, 114)
    box(ax, xa, y1, bw, bh, "Input composer", "statistics as words\n+ question")
    bnum(ax, xa, y1, bw, 116)
    box(ax, xa, y2, bw, bh, "Text classifier", "fine-tuned encoder,\nscore p (0 to 1)")
    bnum(ax, xa, y2, bw, 118)
    box(ax, xb, y2, bw, bh, "Routing decision", "p above a\nthreshold?")
    bnum(ax, xb, y2, bw, 120)
    arrow(ax, [(78, 43), (78, 47), (131, 47), (131, y1)])
    arrow(ax, [(xc, y1 + bh / 2), (xb + bw, y1 + bh / 2)], "other\nfiles", (106, y1 + bh / 2 - 5.2))
    arrow(ax, [(xb, y1 + bh / 2), (xa + bw, y1 + bh / 2)])
    arrow(ax, [(xa + bw / 2, y1 + bh), (xa + bw / 2, y2)])
    arrow(ax, [(xa + bw, y2 + bh / 2), (xb, y2 + bh / 2)])
    arrow(ax, [(141, y1 + bh), (141, 128)], "spreadsheet", (139, 100), lha="right")

    # the two answer paths
    frame(ax, 6, 128, 68, 54, "DIRECT READING PATH")
    num(ax, 74, 180, 130, "se", 3.4)
    box(ax, 13, 140, 54, 33, "Language model", "one call: the\nquestion and the\nwhole file")
    bnum(ax, 13, 140, 54, 132)
    frame(ax, 90, 128, 66, 54, "CODE-EXECUTION PATH")
    num(ax, 156, 130, 140, "ne", 3.4)
    box(ax, 96, 140, 54, 15, "Language-model agent", "writes code, reads results")
    bnum(ax, 96, 140, 54, 142)
    box(ax, 96, 166, 54, 12, "Code sandbox", "runs the code on the file")
    bnum(ax, 96, 166, 54, 144)
    arrow(ax, [(112, 155), (112, 166)], "code", (110, 160.5), lha="right")
    arrow(ax, [(134, 166), (134, 155)], "results", (132, 160.5), lha="right")
    arrow(ax, [(80, 106), (80, 121), (40, 121), (40, 128)], "direct", (60, 121))
    arrow(ax, [(80, 121), (113, 121), (113, 128)], "code needed", (97, 121))
    dot(ax, 80, 121)

    # answer
    box(ax, 50, 190, 60, 13, "Answer", "to the user device 102")
    bnum(ax, 50, 190, 60, 150)
    arrow(ax, [(60, 182), (60, 190)])
    arrow(ax, [(100, 182), (100, 190)])

    # offline training
    frame(ax, 6, 211, 150, 35, "OFFLINE TRAINING")
    num(ax, 156, 213, 160, "ne", 3.4)
    yt = 222
    box(ax, xc, yt, bw, bh, "Question set", "logged, benchmark,\ngenerated")
    bnum(ax, xc, yt, bw, 162)
    box(ax, xb, yt, bw, bh, "Labelling", "graders + written\nrule; majority vote")
    bnum(ax, xb, yt, bw, 164)
    box(ax, xa, yt, bw, bh, "Model training", "fine-tunes the\nclassifier 118")
    bnum(ax, xa, yt, bw, 166)
    arrow(ax, [(xc, yt + bh / 2), (xb + bw, yt + bh / 2)])
    arrow(ax, [(xb, yt + bh / 2), (xa + bw, yt + bh / 2)])
    arrow(ax, [(146, 182), (146, yt)], "logged runs", (144, 197), lha="right")
    arrow(ax, [(xa, yt + bh / 2), (2.6, yt + bh / 2), (2.6, y2 + bh / 2), (xa, y2 + bh / 2)], "trained model", (2.6, 168),
          dashed=True, rot=90)
    save(fig, ax, "fig1_high_level_design", 1)


# ------------------------------------------------------------------ FIG. 2  routing one question
def fig2():
    fig, ax = page()
    x0, bw = 14, 92
    cx = x0 + bw / 2
    bus = 163

    def step(y, h, t, b, n, r=1.8):
        box(ax, x0, y, bw, h, t, b, r=r)
        num(ax, x0, y + 3, n, "nw", 3.0)

    step(8, 15, "Receive a question", "and its attached file(s)", 202, r=7)
    arrow(ax, [(cx, 23), (cx, 28)])
    diamond(ax, cx, 40, 30, 12, "Spreadsheet\nattached?")
    num(ax, cx - 30, 40, 204, "w", 3.0)
    arrow(ax, [(cx, 52), (cx, 59)], "no", (cx + 4.5, 55.5))
    step(59, 17, "Extract file statistics", "read from the file itself", 206)
    arrow(ax, [(cx, 76), (cx, 83)])
    step(83, 17, "Combine all files", "totals and maxima", 208)
    arrow(ax, [(cx, 100), (cx, 107)])
    step(107, 17, "Write statistics as words", "in front of the question", 210)
    arrow(ax, [(cx, 124), (cx, 131)])
    step(131, 17, "Score with the classifier", "(FIG. 4): score p from 0 to 1", 212)
    arrow(ax, [(cx, 148), (cx, 157)])
    diamond(ax, cx, 170, 30, 13, "p above\nthreshold?")
    num(ax, cx - 30, 170, 214, "w", 3.0)
    arrow(ax, [(cx, 183), (cx, 191)], "no", (cx + 4.5, 187))
    diamond(ax, cx, 204, 30, 13, "Optional:\nover N pages?", dashed=True)
    num(ax, cx - 30, 204, 216, "w", 3.0)
    arrow(ax, [(cx, 217), (cx, 226)], "no", (cx + 4.5, 221.5))
    step(226, 18, "Direct reading path", "one call with the whole file (130)", 218, r=7)
    box(ax, 112, 226, 54, 18, "Code-execution path", "agent runs code (140)", r=7)
    num(ax, 118, 226, 220, "nw", 3.0)
    arrow(ax, [(cx + 30, 40), (bus, 40), (bus, 226)])
    label(ax, cx + 33, 37, "yes")
    arrow(ax, [(cx + 30, 170), (bus, 170)], head=False)
    label(ax, cx + 33, 167, "yes")
    dot(ax, bus, 170)
    arrow(ax, [(cx + 30, 204), (bus, 204)], head=False, dashed=True)
    label(ax, cx + 33, 201, "yes")
    dot(ax, bus, 204)

    # call-outs: what the statistics are; an example of the written text
    box(ax, 113, 54, 44, 30, dashed=True, r=1.2)
    text_block(ax, 135, 69, "Statistics", "pages or slides;\ntext layer; images;\nparagraphs; tables;\nrows; characters;\nfile size", ft=9.5, fb=9)
    arrow(ax, [(113, 67.5), (106, 67.5)], head=False, dashed=True)
    box(ax, 113, 98, 44, 35, dashed=True, r=1.2)
    text_block(ax, 135, 115.5, "Example", "[pdf] (352 pages,\nimages on 80%\nof pages, 1.2\nmillion chars,\n12 MB) How many\ntables are there?",
               ft=9.5, fb=8.6, mono=True)
    arrow(ax, [(113, 115.5), (106, 115.5)], head=False, dashed=True)
    save(fig, ax, "fig2_routing_one_question", 2)


# ------------------------------------------------------------------ FIG. 3  labels and training
def fig3():
    fig, ax = page()
    cx = 85
    for x, t, b, n in ((6, "Logged questions", "with recorded\ncode-path runs", 302),
                       (61, "Benchmark questions", "public question\nsets", 304),
                       (116, "Generated questions", "written per file by\na question generator", 306)):
        box(ax, x, 8, 48, 18, t, b)
        bnum(ax, x, 8, 48, n, inset=7)
    arrow(ax, [(30, 26), (30, 31), (140, 31), (140, 26)], head=False)
    arrow(ax, [(cx, 26), (cx, 37)])
    box(ax, 20, 37, 130, 15, "Statistics written as words", "same steps as 206 to 210 in FIG. 2")
    num(ax, 150, 44.5, 308, "e", 3.0)
    arrow(ax, [(cx, 52), (cx, 61)])

    frame(ax, 6, 61, 152, 85, "LABELLING")
    num(ax, 158, 63, 310, "ne", 3.4)
    box(ax, 12, 71, 140, 29, r=1.4)
    ax.text(17, 75.5, "Written routing rule", fontsize=FT, weight="bold", va="center")
    ax.text(17, 79.5, "Code path when the question needs:\n"
                      "(1) counting or listing every item over 10 or more pages;\n"
                      "(2) a calculation that combines more than two values;\n"
                      "(3) exact facts about the file's insides;\n"
                      "(4) making or changing a file.  Otherwise: direct reading path.", fontsize=9, va="top", linespacing=1.3)
    bnum(ax, 12, 71, 140, 312, inset=7)
    for i, x in enumerate((18, 65, 112)):
        box(ax, x, 108, 40, 13, f"Grader {i + 1}")
        bnum(ax, x, 108, 40, 314 + 2 * i, inset=7)
        arrow(ax, [(x + 20, 100), (x + 20, 108)])
    arrow(ax, [(38, 121), (38, 125.5), (132, 125.5), (132, 121)], head=False)
    arrow(ax, [(cx, 121), (cx, 130)])
    box(ax, 50, 130, 70, 11, "Majority vote: route label")
    num(ax, 120, 135.5, 320, "e", 3.0)
    arrow(ax, [(cx, 141), (cx, 151)])

    steps = [("Add rewordings", "same meaning, same label", 322),
             ("Split into 5 folds by file", "a file's questions stay together", 324),
             ("Train the classifier (FIG. 4)", "loss = route + 0.5 category + 0.2 operation + 0.2 scope", 326),
             ("Set the threshold from error costs", "missed code question = 2 unneeded runs, so T = 1/3", 328),
             ("Deploy the trained router", "text classifier 118 in FIG. 1", 330)]
    y = 151
    for i, (t, b, n) in enumerate(steps):
        box(ax, 20, y, 130, 13.5, t, b)
        num(ax, 150, y + 6.75, n, "e", 3.0)
        if i < len(steps) - 1:
            arrow(ax, [(cx, y + 13.5), (cx, y + 18.5)])
        y += 18.5
    save(fig, ax, "fig3_labels_and_training", 3)


# ------------------------------------------------------------------ FIG. 4  the classifier network
def fig4():
    fig, ax = page()
    cx = 85
    box(ax, 14, 8, 142, 20, r=1.4)
    ax.text(19, 13, "Composed text (210)", fontsize=FT, weight="bold", va="center")
    ax.text(19, 17, "[pdf] (352 pages, images on 80% of pages, 1.2 million\ncharacters, 12 MB) How many tables are in the report?",
            fontsize=8.8, va="top", family="monospace", linespacing=1.25)
    num(ax, 156, 18, 402, "e", 3.0)
    arrow(ax, [(cx, 28), (cx, 38)])

    ax.text(14, 41.5, "Word pieces (up to 192)", fontsize=FB, weight="bold", va="center")
    toks = ["[CLS]", "[pdf]", "(", "352", "pages", ",", "...", "tables", "?", "[SEP]"]
    for i, t in enumerate(toks):
        box(ax, 14 + i * 14.25, 45, 13.25, 9, r=0.8)
        ax.text(14 + i * 14.25 + 6.6, 49.5, t, ha="center", va="center", fontsize=8.6, zorder=3)
    num(ax, 156, 49.5, 404, "e", 3.0)
    arrow(ax, [(cx, 54), (cx, 61)])
    box(ax, 14, 61, 142, 15, "Token and position embeddings", "384 values per word piece")
    num(ax, 156, 68.5, 406, "e", 3.0)
    arrow(ax, [(cx, 76), (cx, 88)])

    for dxy in (6, 3):                                         # the stack: layers behind, offset up and to the right
        box(ax, 14 + dxy, 88 - dxy, 136, 28, r=1.6)
    box(ax, 14, 88, 136, 28, "Transformer layers 1 to 12", "self-attention + feed-forward;\nall layers fine-tuned", r=1.6)
    num(ax, 156, 99, 408, "e", 3.0)
    arrow(ax, [(82, 116), (82, 126)], "first word piece ([CLS])", (84.5, 121), lha="left")
    for i in range(16):
        ax.add_patch(FancyBboxPatch((40 + i * 5.2, 126), 4.6, 7, boxstyle="round,pad=0,rounding_size=0.5", fc="white", ec=K, lw=0.8))
    ax.text(125.5, 129.5, "384 values", fontsize=FB, va="center")
    num(ax, 40, 129.5, 410, "w", 3.0)
    arrow(ax, [(82, 133), (82, 141)])
    box(ax, 37, 141, 90, 15, "Shared dense layer", "256 values, GELU; dropout in training")
    num(ax, 37, 143, 412, "nw", 3.0)
    arrow(ax, [(82, 156), (82, 165)])
    box(ax, 37, 165, 72, 15, "Routing output", "sigmoid: score p, 0 to 1")
    num(ax, 37, 172.5, 414, "w", 3.0)

    arrow(ax, [(127, 148.5), (139, 148.5), (139, 161)], dashed=True)
    box(ax, 116, 161, 46, 27, "Training only", "category\noperation type (8)\nscope (3)", dashed=True, r=1.4)
    num(ax, 156, 161, 416, "ne", 2.6)

    arrow(ax, [(73, 180), (73, 190)])
    diamond(ax, 73, 203, 30, 13, "p above\nthreshold T?")
    num(ax, 57, 194.5, 418, "nw", 3.0)
    arrow(ax, [(43, 203), (34, 203), (34, 222)], "no", (38.5, 199.5))
    arrow(ax, [(103, 203), (136, 203), (136, 222)], "yes", (110, 199.5))
    box(ax, 6, 222, 56, 17, "Direct reading", "path (218, FIG. 2)", r=7)
    box(ax, 108, 222, 56, 17, "Code-execution", "path (220, FIG. 2)", r=7)
    save(fig, ax, "fig4_classifier_network", 4)


if __name__ == "__main__":
    fig1()
    fig2()
    fig3()
    fig4()
