"""Chart & table integrity checks for generated PPTX decks.

The existing structural / aesthetics metrics never look INSIDE a chart or table
shape -- a slide can score perfectly while its one chart is unreadable. This
module adds four checks, each grounded in a defect confirmed on real rendered
slides (see the "Chart & Table Defects" findings):

  1. chart_series_undistinguished -- a chart compares >=2 things but gives them
     no distinct colors, so categories/series are separable only by size
     (e.g. a 2-bar US-vs-China chart where both bars are the same green).
  2. chart_missing_legend -- a chart has >=2 series OR a varied-color single
     series, but no legend, so the colors have no key.
  3. chart_single_datapoint -- a bar/column/pie chart with exactly one data
     point: nothing to compare, so the chart form adds nothing.
  4. table_cell_overflow -- a table cell holds far more text than its column
     width can show at body size; PowerPoint doesn't reflow, so it clips or
     collides with the next row.
  5. table_row_height_imbalance -- a table gives every row the same fixed
     height regardless of content, so a one-word row wastes a large empty
     block while a full-paragraph row is packed edge to edge (the real
     Bioethics slide-17 defect: 15-char rows and 182-char rows both 1.6in).

Every metric is a RAW DEFECT RATE in [0,1] matching its name (0.0 = clean,
1.0 = every applicable element defective), consistent with structural.py.
Charts and tables that don't apply to a check are excluded from that check's
denominator (a deck with no charts scores 0.0 / None-safe, not a false alarm).

Reads python-pptx geometry plus the raw chart-part XML (python-pptx's
high-level fill API returns _NoneFill for these charts, so series/point colors
must be read from `<c:spPr>` / `<c:dPt>` in the chart XML directly). Zero
rendering, zero model calls.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from pptx import Presentation

INCH_EMU = 914400

# --- tunables --------------------------------------------------------------
# Two fills count as "the same color" when their RGB distance is at or below
# this. PowerPoint's default per-point shading nudges an auto-varied series by
# more than this; a single hardcoded series color leaves points at distance 0.
COLOR_DISTINCT_MIN_DISTANCE = 40  # 0-441 (max sqrt(3*255^2)); ~ perceptibly different

# A table cell is "overflowing" when its text needs more horizontal room than
# the column can show at an assumed body size. We estimate how many characters
# fit on one line of the column and how many lines the cell height allows; if
# the text needs more lines than fit, it overflows. Conservative constants so
# we flag only clear cases (full paragraphs in a label-width column), not
# borderline near-fits.
TABLE_BODY_PT = 12          # assumed body font size when a cell run has none
TABLE_CHAR_WIDTH_FACTOR = 0.5   # avg glyph advance as a fraction of font size (pt)
TABLE_LINE_HEIGHT_FACTOR = 1.3  # line box height as a multiple of font size
EMU_PER_PT = 12700

# A table's rows are "imbalanced" when they're all forced to (nearly) the same
# height while their content lengths differ a lot -- the fixed-row-height bug.
# Flag a table when its rows are near-uniform in height (max/min <= this ratio)
# AND its cell text lengths are far from uniform (longest data row needs at
# least this many times the lines of the shortest non-empty one). Both
# conditions matter: uniform heights are fine if content is also uniform, and
# varied content is fine if the table sized its rows to match.
TABLE_ROW_HEIGHT_UNIFORM_RATIO = 1.15   # rows within 15% count as "same height"
TABLE_ROW_CONTENT_IMBALANCE_RATIO = 3.0  # longest row >=3x the lines of shortest


@dataclass
class ChartTableResult:
    """Raw defect rates in [0,1], one per check. None when the deck has no
    element that check applies to (e.g. chart_* is None for a table-only deck),
    so a missing category is never mistaken for a passing score of 0.0."""
    chart_series_undistinguished: Optional[float] = None
    chart_missing_legend: Optional[float] = None
    chart_single_datapoint: Optional[float] = None
    table_cell_overflow: Optional[float] = None
    table_row_height_imbalance: Optional[float] = None
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "chart_series_undistinguished": self.chart_series_undistinguished,
            "chart_missing_legend": self.chart_missing_legend,
            "chart_single_datapoint": self.chart_single_datapoint,
            "table_cell_overflow": self.table_cell_overflow,
            "table_row_height_imbalance": self.table_row_height_imbalance,
            "details": self.details,
        }


# --- color helpers ---------------------------------------------------------

# Standard Office theme accent cycle -- the colors PowerPoint assigns to
# points/series when a chart says "vary colors" and supplies no explicit fill.
# We use these to model the ACTUAL rendered colors of an auto-varied chart,
# since the XML itself carries no srgbClr in that case.
_DEFAULT_ACCENT_CYCLE = [
    (0x4F, 0x81, 0xBD), (0xC0, 0x50, 0x4D), (0x9B, 0xBB, 0x59),
    (0x80, 0x64, 0xA2), (0x4B, 0xAC, 0xC6), (0xF7, 0x96, 0x46),
]


def _rgb_distance(a: Tuple[int, int, int], b: Tuple[int, int, int]) -> float:
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2) ** 0.5


def _hex_to_rgb(h: str) -> Tuple[int, int, int]:
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _chart_xml(chart) -> str:
    try:
        return chart.part.blob.decode("utf-8")
    except Exception:
        return ""


def _series_blocks(xml: str) -> List[str]:
    """Return the raw XML of each `<c:ser>...</c:ser>` block, in order."""
    return re.findall(r"<c:ser>.*?</c:ser>", xml, re.S)


def _first_srgb(fragment: str) -> Optional[str]:
    """First explicit solidFill srgbClr hex in a fragment (a series or a dPt).
    Skips FFFFFF/000000 that belong to text/line styling by only reading fills
    inside a `<c:spPr>` block, which is where a chart carries its shape fill."""
    sppr = re.search(r"<c:spPr>.*?</c:spPr>", fragment, re.S)
    if not sppr:
        return None
    m = re.search(r"<a:solidFill>\s*<a:srgbClr val=\"([0-9A-Fa-f]{6})\"", sppr.group(0))
    return m.group(1) if m else None


def _point_colors_for_series(ser_xml: str, n_points: int, series_idx: int) -> List[Tuple[int, int, int]]:
    """Resolve the rendered color of each data point in one series.

    Precedence mirrors how PowerPoint paints a point:
      1. an explicit per-point `<c:dPt>` solidFill, if present for that index;
      2. else the series-level `<c:spPr>` solidFill, if present (this is the
         bug case -- ONE color shared by every point);
      3. else the theme accent cycle (varyColors auto-coloring): points cycle
         accents when varyColors=1, or the whole series takes one accent when
         it's a real multi-series chart.
    """
    vary = re.search(r'varyColors val="(\d)"', ser_xml)
    vary_on = bool(vary and vary.group(1) == "1")

    dpt_color: Dict[int, Tuple[int, int, int]] = {}
    for dpt in re.findall(r"<c:dPt>.*?</c:dPt>", ser_xml, re.S):
        idx_m = re.search(r'<c:idx val="(\d+)"', dpt)
        hexv = _first_srgb(dpt)
        if idx_m and hexv:
            dpt_color[int(idx_m.group(1))] = _hex_to_rgb(hexv)

    series_hex = _first_srgb(ser_xml)
    series_rgb = _hex_to_rgb(series_hex) if series_hex else None

    colors: List[Tuple[int, int, int]] = []
    for i in range(n_points):
        if i in dpt_color:
            colors.append(dpt_color[i])
        elif series_rgb is not None:
            colors.append(series_rgb)
        elif vary_on:
            colors.append(_DEFAULT_ACCENT_CYCLE[i % len(_DEFAULT_ACCENT_CYCLE)])
        else:
            colors.append(_DEFAULT_ACCENT_CYCLE[series_idx % len(_DEFAULT_ACCENT_CYCLE)])
    return colors


# --- table helpers ---------------------------------------------------------

def _cell_font_pt(cell) -> float:
    for para in cell.text_frame.paragraphs:
        if para.font.size is not None:
            return para.font.size.pt
        for run in para.runs:
            if run.font.size is not None:
                return run.font.size.pt
    return TABLE_BODY_PT


def _cell_overflows(cell, col_width_emu: int, row_height_emu: int) -> bool:
    text = cell.text.strip()
    if not text:
        return False
    pt = _cell_font_pt(cell)
    col_width_pt = col_width_emu / EMU_PER_PT
    row_height_pt = row_height_emu / EMU_PER_PT if row_height_emu else 0

    char_w = pt * TABLE_CHAR_WIDTH_FACTOR
    if char_w <= 0:
        return False
    chars_per_line = max(1, int(col_width_pt / char_w))
    # honor author line breaks: the longest visual line drives fit, and total
    # wrapped lines drive height.
    logical_lines = text.split("\n")
    wrapped_lines = sum(max(1, -(-len(ln) // chars_per_line)) for ln in logical_lines)

    line_h = pt * TABLE_LINE_HEIGHT_FACTOR
    if not row_height_pt:
        # No usable row height -> fall back to "single line must fit the width."
        return len(max(logical_lines, key=len)) > chars_per_line
    lines_that_fit = max(1, int(row_height_pt / line_h))
    return wrapped_lines > lines_that_fit


def _row_height_imbalance(row_heights: List[int], row_max_chars: List[int],
                          col_widths: List[int], table) -> Optional[Dict[str, Any]]:
    """Detect the fixed-row-height defect: rows near-uniform in height while
    their content lengths differ a lot. Returns a detail dict when flagged,
    else None.

    Content is measured in WRAPPED LINES, not raw chars, so a wide column
    holding a long line isn't wrongly compared against a narrow column -- a
    row that legitimately needs more vertical room is only "imbalanced" when
    the table refused to give it that room while over-provisioning a short row.
    """
    heights = [h for h in row_heights if h]
    if len(heights) < 2 or len(row_max_chars) < 2:
        return None

    hi, lo = max(heights), min(heights)
    if lo <= 0:
        return None
    heights_uniform = (hi / lo) <= TABLE_ROW_HEIGHT_UNIFORM_RATIO
    if not heights_uniform:
        return None  # table already sized its rows differently -- not this bug

    # lines each row's fullest cell would need, at a representative column width
    ref_col_pt = (max(col_widths) / EMU_PER_PT) if col_widths else 0
    chars_per_line = max(1, int(ref_col_pt / (TABLE_BODY_PT * TABLE_CHAR_WIDTH_FACTOR))) if ref_col_pt else 40
    row_lines = [max(1, -(-c // chars_per_line)) for c in row_max_chars if c > 0]
    if len(row_lines) < 2:
        return None
    most, fewest = max(row_lines), min(row_lines)
    if fewest <= 0:
        return None
    if (most / fewest) < TABLE_ROW_CONTENT_IMBALANCE_RATIO:
        return None

    return {
        "uniform_row_height_in": round(hi / INCH_EMU, 2),
        "shortest_row_chars": min(c for c in row_max_chars if c > 0),
        "longest_row_chars": max(row_max_chars),
        "content_line_ratio": round(most / fewest, 1),
    }


# --- the four checks -------------------------------------------------------

def _iter_charts(prs):
    for si, slide in enumerate(prs.slides):
        for shape in slide.shapes:
            if getattr(shape, "has_chart", False):
                yield si, shape.chart


def _iter_tables(prs):
    for si, slide in enumerate(prs.slides):
        for shape in slide.shapes:
            if getattr(shape, "has_table", False):
                yield si, shape.table


def evaluate_chart_table(pptx_path: str) -> ChartTableResult:
    try:
        prs = Presentation(pptx_path)
    except Exception as exc:
        return ChartTableResult(details={"error": f"could not open pptx: {exc}"})

    charts = list(_iter_charts(prs))
    tables = list(_iter_tables(prs))

    # counters
    undist_applicable = undist_bad = 0
    legend_applicable = legend_bad = 0
    single_applicable = single_bad = 0
    chart_details: List[Dict[str, Any]] = []

    for slide_idx, chart in charts:
        xml = _chart_xml(chart)
        try:
            plot = chart.plots[0]
            cats = list(plot.categories)
            series = list(plot.series)
        except Exception:
            continue
        n_cats = len(cats)
        n_series = len(series)
        ser_blocks = _series_blocks(xml)

        # total distinct data points across the chart (categories x series,
        # but for a 1-series categorical chart each category IS a point).
        try:
            title = chart.chart_title.text_frame.text
        except Exception:
            title = ""

        info: Dict[str, Any] = {"slide": slide_idx + 1, "title": title,
                                "chart_type": str(chart.chart_type),
                                "n_categories": n_cats, "n_series": n_series}

        # (3) single-datapoint: a comparison chart with one point to compare.
        total_points = (n_cats * n_series) if n_cats else n_series
        single_applicable += 1
        if total_points <= 1:
            single_bad += 1
            info["single_datapoint"] = True

        # (1) undistinguished colors. MULTI-series charts rely on color to
        # tell series apart -- each series must be a distinct colour.
        # SINGLE-series categorical charts (1 series, N category bars) with
        # all bars the same color are also flagged: a reader can't visually
        # distinguish the categories without color variation.
        segment_colors: List[Tuple[int, int, int]] = []
        if n_series >= 2:
            for i, sb in enumerate(ser_blocks):
                segment_colors.append(_point_colors_for_series(sb, 1, i)[0])
        elif n_series == 1 and n_cats >= 2:
            # single-series: check if all category bars use the same color
            # (vary_colors_by_point is off). Get per-point colors.
            cat_colors = _point_colors_for_series(ser_blocks[0], n_cats, 0)
            unique_colors = set(cat_colors)
            if len(unique_colors) <= 1:
                undist_applicable += 1
                undist_bad += 1
                info["same_color_categories"] = True

        if len(segment_colors) >= 2:
            undist_applicable += 1
            # any two segments closer than the threshold = not distinguishable.
            collision = any(
                _rgb_distance(segment_colors[i], segment_colors[j]) <= COLOR_DISTINCT_MIN_DISTANCE
                for i in range(len(segment_colors))
                for j in range(i + 1, len(segment_colors))
            )
            if collision:
                undist_bad += 1
                info["undistinguished_colors"] = [
                    "#%02X%02X%02X" % c for c in segment_colors
                ]

        # (2) missing legend: only a MULTI-series chart needs a legend to decode
        # which colour is which series. A single-series categorical chart labels
        # its categories on the axis, so it needs no legend (see (1) above).
        needs_legend = (n_series >= 2)
        if needs_legend:
            legend_applicable += 1
            if not chart.has_legend:
                legend_bad += 1
                info["missing_legend"] = True

        # (6) label-bar overlap: charts with negative values where bars extend
        # toward the category axis labels, covering them.
        #   - Horizontal BAR charts: labels on left, negative bar goes LEFT
        #   - Vertical COLUMN charts: labels at bottom, negative bar goes DOWN
        try:
            chart_type_str = str(chart.chart_type).upper()
            import lxml.etree as ET
            _ns = {'c': 'http://schemas.openxmlformats.org/drawingml/2006/chart'}
            root = ET.fromstring(xml.encode())
            cat_ax = root.find('.//c:catAx', _ns)
            ax_pos = cat_ax.find('.//c:axPos', _ns).get('val') if cat_ax is not None else None

            is_bar = "BAR" in chart_type_str
            is_col = "COLUMN" in chart_type_str

            # bar chart: labels on left, negative goes left
            # column chart: labels at bottom, negative goes down
            labels_at_risk = (is_bar and ax_pos == 'l') or (is_col and ax_pos == 'b')

            if labels_at_risk:
                has_negative = False
                for ser in series:
                    try:
                        if any(v is not None and v < 0 for v in ser.values):
                            has_negative = True
                            break
                    except Exception:
                        pass
                if has_negative:
                    info["label_bar_overlap"] = True
        except Exception:
            pass

        if any(k in info for k in ("single_datapoint", "undistinguished_colors", "missing_legend", "same_color_categories", "label_bar_overlap")):
            chart_details.append(info)

    # (4) table cell overflow  and  (5) table row-height imbalance
    table_cells_applicable = table_cells_bad = 0
    tables_applicable = tables_imbalanced = 0
    table_details: List[Dict[str, Any]] = []
    for slide_idx, table in tables:
        col_widths = [c.width for c in table.columns]
        row_heights = [r.height for r in table.rows]
        bad_cells = []
        # per-row max text length across its cells, for the imbalance check
        row_max_chars: List[int] = []
        for r_i, row in enumerate(table.rows):
            row_chars = 0
            for c_i, cell in enumerate(row.cells):
                if not cell.text.strip():
                    continue
                row_chars = max(row_chars, len(cell.text.strip()))
                table_cells_applicable += 1
                cw = col_widths[c_i] if c_i < len(col_widths) else 0
                rh = row_heights[r_i] if r_i < len(row_heights) else 0
                if cw and _cell_overflows(cell, cw, rh):
                    table_cells_bad += 1
                    bad_cells.append({"row": r_i, "col": c_i,
                                      "chars": len(cell.text.strip()),
                                      "col_width_in": round(cw / INCH_EMU, 2)})
            row_max_chars.append(row_chars)

        imbalance_info = _row_height_imbalance(row_heights, row_max_chars, col_widths, table)
        if len(table.rows) >= 2:
            tables_applicable += 1
            if imbalance_info:
                tables_imbalanced += 1

        if bad_cells or imbalance_info:
            entry: Dict[str, Any] = {"slide": slide_idx + 1}
            if bad_cells:
                entry["overflowing_cells"] = bad_cells
            if imbalance_info:
                entry["row_height_imbalance"] = imbalance_info
            table_details.append(entry)

    def rate(bad, applicable):
        return (bad / applicable) if applicable else None

    return ChartTableResult(
        chart_series_undistinguished=rate(undist_bad, undist_applicable),
        chart_missing_legend=rate(legend_bad, legend_applicable),
        chart_single_datapoint=rate(single_bad, single_applicable),
        table_cell_overflow=rate(table_cells_bad, table_cells_applicable),
        table_row_height_imbalance=rate(tables_imbalanced, tables_applicable),
        details={
            "n_charts": len(charts),
            "n_tables": len(tables),
            "undistinguished_applicable": undist_applicable,
            "legend_applicable": legend_applicable,
            "single_datapoint_applicable": single_applicable,
            "table_cells_checked": table_cells_applicable,
            "tables_checked": tables_applicable,
            "flagged_charts": chart_details,
            "flagged_tables": table_details,
        },
    )


if __name__ == "__main__":
    import sys
    import json

    for path in sys.argv[1:]:
        res = evaluate_chart_table(path)
        print(f"\n=== {path.split('/')[-1][:70]} ===")
        print(json.dumps(res.to_dict(), indent=2))
