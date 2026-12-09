"""Composite scoring: assembles Branches A-D into one report.

Reports Content / Aesthetics / Editability as separate branch scores (per
pptx_eval_metrics_reference1.md Section E, Option 1: "paper, published/
validated") -- this is what SlidesGen-Bench actually reports and validates
against human preference (Table 2: Spearman 0.71). No single composite
number: structural metrics are raw measured values (e.g. element_overflow
is a defect RATE, not an inverted goodness score), so a weighted-average
composite across them would mix incompatible scales.
"""

from __future__ import annotations

from typing import Any, Dict, Optional


def ve_matrix_quadrant(aesthetics_total: Optional[float], pei_level: int) -> Optional[str]:
    """Figure 4's V-E (Visual-Editability) Matrix quadrant naming. Aesthetics axis
    split is dataset-relative in the paper (~median of evaluated systems); without a
    reference population we use the paper's own reported score band as the split so
    the label is at least directionally meaningful, and always report the raw
    numbers alongside so nothing is hidden behind the label."""
    if aesthetics_total is None:
        return None
    high_aesthetics = aesthetics_total >= 15.0  # paper's evaluated systems spanned ~12.6-27.3 (Table 3)
    high_editability = pei_level >= 3  # L3 = paper's "Toy-to-Tool" structural threshold

    if high_aesthetics and high_editability:
        return "Q1: The North Star"
    if high_aesthetics and not high_editability:
        return "Q2: The Gallery"
    if not high_aesthetics and high_editability:
        return "Q4: The Skeleton"
    return "Q3: The Depths"


def assemble_report(pptx_path: str, structural: Optional[Dict[str, Any]] = None,
                     pei: Optional[Dict[str, Any]] = None,
                     aesthetics: Optional[Dict[str, Any]] = None,
                     content: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    report: Dict[str, Any] = {"pptx_path": pptx_path}

    if structural is not None:
        report["structural"] = structural

    if pei is not None:
        report["editability_pei"] = pei

    if aesthetics is not None:
        report["aesthetics"] = aesthetics
        if pei is not None:
            report["ve_matrix_quadrant"] = ve_matrix_quadrant(aesthetics.get("total_score"), pei.get("level", 0))

    if content is not None:
        report["content_fidelity"] = content

    return report
