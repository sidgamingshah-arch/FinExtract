"""A TOTAL IS ITS FORMULA'S VALUE, AND THE PRINTED FIGURE IS THE CHECK ON IT.

NEW FILE -> backend/tests/test_a_total_is_its_formula_and_the_printed_figure_is_its_check.py

The user's rule: a total or subtotal line keeps the value its formula computes from its parts; the
figure the filing prints is what that value is checked against, never a substitute for it. These
tests hold the four places that rule needed a formula, every figure taken from a real printed page:

1. A FORMULA MISSING A PART IT NEEDS HAS NO VALUE. Gross profit without revenue is not gross profit
   (Square Pharmaceuticals 2024/25, p82: cost of sales (39,770,251,727) read, "Net Revenue" swept,
   gross profit printed 36,518,204,124). The line is published empty — not the partial sum, and not
   the printed figure — and the card names the missing part.
2. THE UNEXPLAINED ADJUSTMENT TO CASH IS THE PRINTED CLOSING CASH LESS ITS ROLL-FORWARD (ADNOC Gas
   2025, p52: opening 4,530,944, operating 5,928,959, investing (1,781,130), financing (4,977,042),
   closing 3,701,731 — zero), not the sum of all six (7,403,462). CLP 2025 (p170) prints closing
   cash 3,905 against a computed roll-forward of 4,075: the line shows the -170 the check is about.
3. THE REVIEW SCREEN RE-EVALUATES WHAT THE STAGE EVALUATED. A bottom line printed on the income
   statement and again at the head of the comprehensive-income statement (Lai Sun Garment 2024/25,
   p185 and p186: LOSS FOR THE YEAR (3,237,857)) is one fact; `items_of_rows` must carry the page so
   `collect_values` counts it once, as the stage does.
4. A FIGURE PRINTED TO ONE DECIMAL IS ROUNDED TO A TENTH PER ROW (Ryanair 2026, p272): 6.3 of
   equity inside non-current liabilities is a break, not seven rounding units.
"""
from __future__ import annotations

import json
import pathlib
from decimal import Decimal

from app.services import rollups
from app.services.structural_checks import _printed_step, items_of_rows

TEMPLATES = pathlib.Path(__file__).resolve().parents[1] / "app" / "sample" / "templates"
TEMPLATE = json.loads((TEMPLATES / "output_csv_hk_v1_template.json").read_text(encoding="utf-8"))


def _row(key, current, prior=None, *, label="", page=1, method="exact", basis="consolidated"):
    values = [{"basis": basis, "period_label": "current", "value": str(current),
               "provenance": {"page_index": page}}]
    if prior is not None:
        values.append({"basis": basis, "period_label": "prior", "value": str(prior),
                       "provenance": {"page_index": page}})
    return {"canonical_key": key, "source_label": label or key, "printed_in": "face",
            "mapping_method": method, "flags": [], "values": values}


# ── 1. a formula missing a part it needs ────────────────────────────────────────────────────────

def _square_pl():
    return [_row("is_pl__cost_of_sales", -39770251727, label="Cost of Goods Sold", page=82),
            _row("is_pl__gross_profit", 36518204124, label="Gross Profit", page=82)]


def test_gross_profit_without_revenue_is_published_empty_not_partial_and_not_printed():
    shown = rollups.figures_as_shown(TEMPLATE, _square_pl(), "consolidated", "current")
    assert "is_pl__gross_profit" not in shown            # neither -39,770,251,727 nor the printed
    calc = rollups.evaluate_rows(TEMPLATE, _square_pl(), "consolidated", "current")
    gp = calc["is_pl__gross_profit"]
    assert gp.missing_required == ["is_pl__sales_revenues | is_pl__net_premium_earned"]
    assert gp.value == -39770251727                      # the partial sum is kept for the card


def test_a_parent_that_needs_revenue_is_incomplete_too():
    calc = rollups.evaluate_rows(TEMPLATE, _square_pl(), "consolidated", "current")
    assert calc["is_pl__net_operating_profit"].missing_required
    assert calc["is_pl__profit_loss_before_tax"].missing_required


def test_a_face_presented_by_nature_does_not_need_a_cost_of_sales():
    """CLP 2025 prints no gross profit and no cost of sales (by nature): revenue alone completes
    the gross-profit formula there, so operating profit is still computed."""
    rows = [_row("is_pl__sales_revenues", 88018, label="Revenue", page=165),
            _row("is_pl__other_operating_expenses", -73746, label="Fuel and other operating expenses",
                 page=165, method="residual")]
    calc = rollups.evaluate_rows(TEMPLATE, rows, "consolidated", "current")
    assert calc["is_pl__gross_profit"].missing_required == []
    assert calc["is_pl__net_operating_profit"].complete


# ── 2. the unexplained adjustment to cash ───────────────────────────────────────────────────────

def _cash(closing, opening, cfo, cfi, cff, fx=None, page=52):
    rows = [_row("cf_financing__end_of_period_cash_and_cash_equiv", closing, page=page),
            _row("cf_financing__beg_of_period_cash_and_cash_equiv", opening, page=page),
            _row("cf_oper_indirect__other_non_cash_adjs_oper", cfo, page=page, method="residual"),
            _row("cf_investing__other_invest_cash_flows", cfi, page=page, method="residual"),
            _row("cf_financing__other_financing_cash_flows", cff, page=page, method="residual")]
    if fx is not None:
        rows.append(_row("cf_financing__net_foreign_exchange_difference", fx, page=page))
    return rows


def test_a_cash_flow_that_reconciles_leaves_nothing_unexplained():
    rows = _cash(3701731, 4530944, 5928959, -1781130, -4977042)      # ADNOC Gas, no FX line
    shown = rollups.figures_as_shown(TEMPLATE, rows, "consolidated", "current")
    assert shown["cf_financing__unexplained_adjustment_to_cash"] == 0


def test_the_unexplained_adjustment_is_the_printed_closing_cash_less_the_computed_roll_forward():
    rows = _cash(3905, 4976, 24378, -14158, -11121, page=170)         # CLP: 4,075 computed
    shown = rollups.figures_as_shown(TEMPLATE, rows, "consolidated", "current")
    assert shown["cf_financing__unexplained_adjustment_to_cash"] == -170


def test_without_the_printed_closing_cash_or_a_flow_there_is_no_adjustment():
    rows = [r for r in _cash(3701731, 4530944, 5928959, -1781130, -4977042)
            if r["canonical_key"] != "cf_financing__end_of_period_cash_and_cash_equiv"]
    shown = rollups.figures_as_shown(TEMPLATE, rows, "consolidated", "current")
    assert "cf_financing__unexplained_adjustment_to_cash" not in shown
    rows = [r for r in _cash(3701731, 4530944, 5928959, -1781130, -4977042)
            if r["canonical_key"] != "cf_oper_indirect__other_non_cash_adjs_oper"]
    shown = rollups.figures_as_shown(TEMPLATE, rows, "consolidated", "current")
    assert "cf_financing__unexplained_adjustment_to_cash" not in shown


# ── 3. the screen re-evaluates what the stage evaluated ─────────────────────────────────────────

def test_items_of_rows_keeps_the_page_the_flags_and_the_printed_figure():
    row = _row("is_pl__deprec_and_impairment_oper_exp", 102572, page=None)
    row["flags"] = ["cascade_rung:P3"]
    row["values"][0]["value_raw"] = "102572"
    paged = _row("is_pl__profit_loss_bef_extraord_items", -3237857, page=185)
    items = items_of_rows([row, paged])
    assert "cascade_rung:P3" in items[0].confidence.flags
    ev = next(iter(items[1].values.values()))
    assert ev.provenance is not None and ev.provenance.page_index == 185


# ── 4. the rounding unit of a section check ────────────────────────────────────────────────────

def test_a_figure_printed_to_a_tenth_rounds_to_a_tenth():
    assert _printed_step([Decimal("1079.8"), Decimal("1073.5")]) == Decimal("0.1")
    assert _printed_step([Decimal("64711"), Decimal("61353")]) == Decimal(1)
