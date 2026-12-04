"""LEFTOVER ROWS AND BLOCK SCOPE ON ICON, LAURUS LABS AND THE 10-K (fix-all r4 lane B).

The user's rules: "These line items should go into others of the relevant sections" (a printed face
row no line reads goes to the others line of the section it is printed in), a total "has to be
computed from its sub line items", and printed figures are only checks. Three gaps:

* B1 — A ROW PRINTED BELOW THE TOTAL EXPENSES IS COUNTED WHERE IT IS PRINTED. Laurus Labs 2025-26
  prints 'Finance income' in brackets among the charges below its EBITDA. The sweep puts it in Other
  expenses, the leftover the Ind AS cut names for that block, at its printed sign; r3 counted it
  inside the total expenses, printed above it (5,028.62 against 5,035.19). fix-all r4 review R1: the
  total expenses counts the other expenses printed above its row, and the profit before exceptional
  items and tax spends the ones printed below, as it spends finance costs and depreciation there.
  (Lane B had moved the row into other income by its caption; held: no line was moved by caption.)
* B2 — ICON'S P&L LEFTOVERS. Others (selling, general and administrative) and Misc Income sweep
  their sections' unread rows; a row printed after a printed profit is in no such section and
  stays in review (exceptional items whose direction is the user's decision).
* B3 — A PRINTED TOTAL CHECKS THE SCOPE ITS BLOCK COVERS. Madrigal's 'Total operating expenses'
  holds its cost of sales, so it is total costs and expenses.

Every figure is a real page: tests/fixtures/b2 (the words `pdf_extract` reads), through each set's
own mapping, residual and sign stages.
"""
from __future__ import annotations

import json
import pathlib
from decimal import Decimal

import pytest

from app.schemas.template import TemplateDefinition
from app.services import rollups
from app.services.structural_checks import evaluate_structure
from app.services.working_view import build_working_view
from tests.test_a_10k_income_statement_total_is_its_formula import _shown
from tests.test_code_fixes_hold_on_every_template import _run, _set, _template

TEMPLATES = pathlib.Path(__file__).resolve().parents[1] / "app" / "sample" / "templates"


def _row(doc, caption: str):
    hits = [li for li in doc.line_items if (li.source_label or "").startswith(caption)]
    assert hits, caption
    return hits[0]


def _checks(set_name: str, fixture: str) -> dict:
    doc, _logs = _run(set_name, fixture, normalise=True)
    report = evaluate_structure(TemplateDefinition.model_validate(_template(set_name)),
                                doc.line_items, build_working_view(_set(set_name)))
    out: dict = {}
    for r in report.results:
        out.setdefault(r.rule_id, []).append(r.status)
    return out


# ── B1: Laurus Labs, Ind AS ──────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("fixture,income,figures", [
    # consolidated, sheet 137: EBITDA 1,826.09 - D&A 480.05 + 6.57 - finance costs 170.73 = 1,181.88
    ("fix_laurus_income_statement",
     (6861.28, 5613.89), {"current": (5035.19, 1826.09, 1181.88), "prior": (4498.68, 1115.21, 484.29)}),
    # standalone, sheet 104: 1,469.12 - 378.64 + 46.57 - 142.96 = 994.09
    ("xb_laurus_standalone_income_statement",
     (6119.93, 5282.08), {"current": (4650.81, 1469.12, 994.09), "prior": (4272.65, 1009.43, 503.81)}),
])
def test_a_credit_below_the_total_expenses_is_an_other_expense_counted_where_it_is_printed(
        fixture, income, figures):
    got, _logs, doc = _shown("indas", fixture)
    li = _row(doc, "Finance income")
    assert li.canonical_key == "is_pl__other_expenses"
    assert "residual_printed_below:is_pl__ebitda" in li.confidence.flags
    assert all(ev.value < 0 and ev.value == ev.value_raw for ev in li.values.values())
    for (period, (expenses, ebitda, pbt)), total_income in zip(figures.items(), income):
        shown, calc = got[period]
        assert shown["is_pl__total_income"] == pytest.approx(total_income)
        assert shown["is_pl__total_expenses"] == pytest.approx(expenses)
        assert shown["is_pl__ebitda"] == pytest.approx(ebitda)
        assert shown["is_pl__profit_loss_before_tax"] == pytest.approx(pbt)
        for key, printed in (("is_pl__total_income", total_income),
                             ("is_pl__total_expenses", expenses), ("is_pl__ebitda", ebitda)):
            assert rollups.check_status(calc[key], printed) == "agrees", (period, key)
    checks = _checks("indas", fixture)
    for rule in ("rollup:is_pl__total_income", "rollup:is_pl__total_expenses",
                 "rollup:is_pl__ebitda"):
        assert checks[rule] and set(checks[rule]) == {"pass"}, (rule, checks[rule])


def test_the_other_income_line_is_its_printed_row():
    # The line is the face's own 'Other income 48.38 / 59.93' (sheet 137), and total income is
    # revenue plus it (6,812.90 + 48.38 = 6,861.28).
    got, _logs, doc = _shown("indas", "fix_laurus_income_statement")
    assert got["current"][0]["is_pl__other_income"] == pytest.approx(48.38)
    assert got["prior"][0]["is_pl__other_income"] == pytest.approx(59.93)
    assert got["current"][0]["is_pl__total_income"] == pytest.approx(
        got["current"][0]["is_pl__sales_revenues"] + 48.38)


def test_a_charge_below_ebitda_stays_a_charge():
    # The same block's unsigned charges are bound to their own lines (Laurus Labs consolidated,
    # sheet 137).
    _got, _logs, doc = _shown("indas", "fix_laurus_income_statement")
    assert _row(doc, "Finance costs").canonical_key == "is_pl__finance_costs"
    assert _row(doc, "Depreciation").canonical_key == "is_pl__depreciation_and_amortisation"


# ── B2: ICON's P&L leftovers ─────────────────────────────────────────────────────────────────────

def test_the_icon_set_sweeps_its_pnl_leftovers_and_places_its_profits_in_the_statement():
    raw = json.loads((TEMPLATES / "output_csv_icon_line_items.json").read_text())
    items = {i["key"]: i for i in raw["items"]}
    for key, section in (("pl_icon__sga_others", "pl_expenses"),
                         ("pl_icon__misc_income", "pl_income")):
        assert items[key]["residual_policy"]["section_scope"] == section
        assert items[key]["section_scope"] == [section]
        assert key in raw["others_master"]["keys"]
        assert r"^\W*particulars\b" in items[key]["exclude_hints"]
        # No profit pattern of their own: a printed profit is refused on every template's income
        # statement (fix-all r4 review CR1, `residual._PL_RESULT_CAPTION`).
        assert not any("before|after" in h for h in items[key]["exclude_hints"]), key
        assert items[key]["aliases"]                       # its own captions still bind it
    for key in ("pl_icon__operating_profit_before_interest",
                "pl_icon__operating_profit_after_interest", "pl_icon__profit_before_tax",
                "pl_icon__profit_after_tax", "pl_icon__equity_dividend", "pl_icon__retained_profit"):
        assert items[key]["section_scope"][0] == "is_pl", key


def test_indigo_reads_every_expense_row_into_the_formula_on_icon():
    # IndiGo 2024-25 consolidated (sheet 233): 'Aircraft fuel expenses' 261,973, 'Aircraft and
    # engine rentals' 30,103, 'Supplementary rentals ...' , 'Airport fees and charges' 57,531,
    # 'Purchase of stock-in-trade (In-flight)' 3,834 read no ICON line: the profit before tax was
    # 541,560 against 75,934 printed. Swept into Others, it is the print in both years.
    got, _logs, doc = _shown("icon", "fix_indigo_income_statement")
    for caption in ("Aircraft fuel expenses", "Aircraft and engine rentals",
                    "Airport fees and charges", "Purchase of stock-in-trade"):
        assert _row(doc, caption).canonical_key == "pl_icon__sga_others", caption
    assert _row(doc, "Total expenses").canonical_key is None
    assert _row(doc, "Total income").canonical_key is None
    assert got["current"][0]["pl_icon__profit_before_tax"] == pytest.approx(75934)
    assert got["prior"][0]["pl_icon__profit_before_tax"] == pytest.approx(80493)
    assert got["current"][0]["pl_icon__profit_after_tax"] == pytest.approx(72584)


def test_rows_printed_after_a_profit_stay_in_review_on_icon():
    # HUL 2024-25 consolidated (sheet 185): the wrapped profit caption 'tax' 14,118 / 13,924 and
    # 'Exceptional items (net)' 305 / 6, printed after the profit before exceptional items: not
    # income. HCLTech 2025-26 (sheets 299 and 374): 'One time impact of New labour codes' 948 and
    # '... (BAPA)' 5,733 (standalone), 956 (consolidated), under 'IV Exceptional items' between the
    # profit before exceptional items and the profit before tax, all read under the carried 'II
    # Expenses' banner, which the printed 'Total expenses' closed: not expenses. Their direction is
    # the user's decision, so they stay in review.
    _got, _logs, doc = _shown("icon", "fix_hul_income_statement")
    for caption in ("tax", "Exceptional items (net)"):
        li = _row(doc, caption)
        assert li.canonical_key is None, caption
        assert "residual_ineligible:printed in another section(is_pl)" in li.confidence.flags
    for fixture, captions in (("e_hcltech_standalone_income_statement",
                               ("One time impact of New labour codes",
                                "One time impact of a material Bilateral")),
                              ("xr_hcltech_consolidated_income_statement_374",
                               ("One time impact of New Labour Codes",))):
        doc, _logs = _run("icon", fixture, normalise=True)
        for caption in captions:
            li = _row(doc, caption)
            assert li.canonical_key is None, (fixture, caption)
        assert _row(doc, "Outsourcing costs").canonical_key == "pl_icon__sga_others"


def test_the_exceptional_rows_still_reach_the_ind_as_exceptional_items():
    # The Ind AS set binds the profit before exceptional items, and its cut sends the rows below it
    # to the exceptional items (r3 lane E): the closed banner changes nothing there.
    doc, _logs = _run("indas", "e_hcltech_standalone_income_statement", normalise=True)
    assert _row(doc, "One time impact of New labour codes").canonical_key == \
        "is_pl__exceptional_items"


# ── B3: the 10-K block ───────────────────────────────────────────────────────────────────────────

def test_a_printed_total_holding_the_cost_of_sales_checks_total_costs_and_expenses():
    # Madrigal 2025 (sheet 6): 'Cost of sales 56,148 / 6,233', 'Research and development', 'Selling,
    # general and administrative', 'Total operating expenses 1,258,500 / 678,008'.
    got, _logs, doc = _shown("usgaap", "xc_madrigal_operations")
    li = _row(doc, "Total operating expenses")
    assert li.canonical_key == "is_pl__total_costs_and_expenses"
    assert any(f.startswith("binding_moved:is_pl__total_operating_expenses") for f in
               li.confidence.flags)
    for period, printed in (("current", 1258500), ("prior", 678008)):
        shown, calc = got[period]
        assert shown["is_pl__total_costs_and_expenses"] == pytest.approx(printed)
        assert rollups.check_status(calc["is_pl__total_costs_and_expenses"], printed) == "agrees"
    assert got["current"][0]["is_pl__total_operating_expenses"] == pytest.approx(1258500 - 56148)
    checks = _checks("usgaap", "xc_madrigal_operations")
    assert set(checks["rollup:is_pl__total_costs_and_expenses"]) == {"pass"}
    assert "fail" not in checks.get("rollup:is_pl__total_operating_expenses", [])


def test_a_total_operating_expenses_under_the_gross_profit_stays_where_it_is():
    # NVIDIA fiscal 2026 (sheet 138): the block under 'Gross profit' holds research and development
    # and SG&A only.
    _got, _logs, doc = _shown("usgaap", "xc_nvidia_income_statement")
    li = _row(doc, "Total operating expenses")
    assert li.canonical_key == "is_pl__total_operating_expenses"
    assert not any(f.startswith("binding_moved:") for f in li.confidence.flags)


def test_a_line_that_carries_a_cascade_is_no_total_to_rebind():
    # Montage Technology 2024 company income statement (sheet 154): '研发费用' is the HK template's
    # research and development, a line with a cascade of its own parts, printed under '管理费用'
    # (general and administrative). A first version of the rule read it as a total whose block held
    # another total's part and bound it to the operating profit, which then sent '加：其他收益' below
    # it out of the operating profit: 113 HK cells went from the print to a wrong figure on the 12
    # CAS filings. Only a template total whose row's caption reads as a total is rebound.
    doc, _logs = _run("hk", "r4_688008_company_income_statement",
                      "r4_688008_company_income_statement_continued", normalise=True)
    li = _row(doc, "研发费用")
    assert li.canonical_key == "is_pl__research_and_development"
    assert not any(f.startswith("binding_moved:") for f in li.confidence.flags)
