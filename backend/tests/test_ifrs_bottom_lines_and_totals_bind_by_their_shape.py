"""THE IFRS BOTTOM LINES, CASH-FLOW TOTALS AND OPENING / CLOSING CASH BIND BY THE SHAPE OF THEIR WORDING.

NEW FILE -> backend/tests/test_ifrs_bottom_lines_and_totals_bind_by_their_shape.py

The rules route binds a printed caption by exact alias or by a rule hint. Each key line knew only the
few spellings of the reference filings, so 306 of the 741 key-figure captions the 50-country test
prints matched no line (203 of them on a face row the run read). The lines now carry anchored
`regex_hints` that describe the line's wording (profit before tax, the tax charge, the profit for the
year, the operating result, the three activity totals, the opening and closing cash), gated by the
statement and the section like any other hint. Every caption below is copied from the page cited.
"""
from __future__ import annotations

import pytest

from tests.face_row_harness import face, row, run


def _bound(caption: str, statement: str, section: str | None = None) -> str | None:
    rows = [row(caption, "1000", "900", section=section, flags=(f"printed_on:{statement}",))]
    doc, _ = run(rows, [face(statement)], residual=False)
    return doc.line_items[0].canonical_key


PL = "profit_and_loss"
CF = "cash_flow"


@pytest.mark.parametrize("caption, key", [
    # Siemens 2025 p.43, Equinor 2025 p.78, Sasol 2026 p.6, LATAM 2025 p.6, Nestle 2025 p.6
    ("Income from continuing operations before income taxes", "is_pl__profit_loss_before_tax"),
    ("Income/(loss) before tax", "is_pl__profit_loss_before_tax"),
    ("Earnings/(loss) before tax", "is_pl__profit_loss_before_tax"),
    ("Income before taxes", "is_pl__profit_loss_before_tax"),
    ("Profit before taxes, associates and joint ventures", "is_pl__profit_loss_before_tax"),
    # Siemens 2025 p.43, Delta Electronics (Thailand) 2025, OMV Petrom 2025, Nestle 2025, BHP 2026
    ("Income tax expenses", "is_pl__total_income_tax"),
    ("Taxes on income", "is_pl__total_income_tax"),
    ("Taxes", "is_pl__total_income_tax"),
    ("Total taxation expense", "is_pl__total_income_tax"),
    # Siemens 2025 p.43, AstraZeneca 2025 p.127, BHP 2026, Petrobras 2025 p.4
    ("Net income", "is_pl__profit_loss_bef_extraord_items"),
    ("Profit for the period", "is_pl__profit_loss_bef_extraord_items"),
    ("Profit after taxation", "is_pl__profit_loss_bef_extraord_items"),
    ("Net income of the year", "is_pl__profit_loss_bef_extraord_items"),
    # OMV Petrom 2025, Eni 2025, Press Metal 2025
    ("Operating result", "is_pl__net_operating_profit"),
    ("OPERATING PROFIT (LOSS)", "is_pl__net_operating_profit"),
    ("Results from operating activities", "is_pl__net_operating_profit"),
])
def test_a_bottom_line_binds_its_line(caption, key):
    assert _bound(caption, PL) == key


@pytest.mark.parametrize("caption", [
    "Taxes, other than income tax",          # Air Astana 2025: an operating cost
    "Net interest income",
    "Profit before interest and tax and share of associates",
    "Income tax relating to items that will not be reclassified",
])
def test_a_caption_that_only_shares_words_is_not_bound_by_the_shape(caption):
    assert _bound(caption, PL) not in ("is_pl__total_income_tax", "is_pl__profit_loss_before_tax",
                                       "is_pl__profit_loss_bef_extraord_items")


@pytest.mark.parametrize("caption, key", [
    # AstraZeneca 2025 p.130, Samsung 2025 p.16, Equinor 2025 p.82, Sasol 2026, BHP 2026
    ("Net cash inflow from operating activities", "cf_oper_indirect__cash_flows_oper_activ_indirect"),
    ("Net cash provided by operating activities", "cf_oper_indirect__cash_flows_oper_activ_indirect"),
    ("Cash retained from operating activities", "cf_oper_indirect__cash_flows_oper_activ_indirect"),
    ("Net operating cash flows", "cf_oper_indirect__cash_flows_oper_activ_indirect"),
    ("Net cash outflow from investing activities", "cf_investing__cash_flows_from_invest_activities"),
    ("Cash flows provided by/(used in) investing activities",
     "cf_investing__cash_flows_from_invest_activities"),
    ("Cash used in financing activities", "cf_financing__cash_flows_from_finance_activities"),
    ("Net cash outflow from financing activities", "cf_financing__cash_flows_from_finance_activities"),
    # AstraZeneca 2025 p.130, Nokia 2025, Samsung 2025 p.16, Saudi Telecom 2025 (misspelt on the page)
    ("Cash and cash equivalents at the beginning of the period",
     "cf_financing__beg_of_period_cash_and_cash_equiv"),
    ("Cash and cash equivalents at 1 January", "cf_financing__beg_of_period_cash_and_cash_equiv"),
    ("Cash and cash equivalents at 31 December", "cf_financing__end_of_period_cash_and_cash_equiv"),
    ("Beginning of the year", "cf_financing__beg_of_period_cash_and_cash_equiv"),
    ("CASH AND CASH EQUIVELENTS AT END OF THE YEAR", "cf_financing__end_of_period_cash_and_cash_equiv"),
])
def test_a_cash_flow_total_binds_its_line(caption, key):
    assert _bound(caption, CF) == key


@pytest.mark.parametrize("caption", [
    "Net cash inflow before financing activities",
    "Cash generated from operations",
    # China SCE 2024 p.108: the heading over a pre-working-capital subtotal of 797,935; the real
    # total 'Net cash flows from operating activities' 5,094,092 is printed on p.109.
    "CASH FLOWS FROM OPERATING ACTIVITIES",
])
def test_a_cash_flow_caption_that_is_not_an_activity_total_is_not_one(caption):
    assert _bound(caption, CF) not in ("cf_oper_indirect__cash_flows_oper_activ_indirect",
                                       "cf_financing__cash_flows_from_finance_activities")


def test_the_cash_flow_tax_paid_stays_on_the_cash_flow():
    assert _bound("Income taxes paid", CF) != "is_pl__total_income_tax"


@pytest.mark.parametrize("caption, statement, refused", [
    # CEZ 2025 p.226: the total that takes the line in, bound beside its 2,946 row
    ("Total revenues and other operating income", PL, "is_pl__other_operating_income"),
    # Square Pharmaceuticals 2025 p.136: a subtotal struck before the line
    ("Profit before Other Operating Income", PL, "is_pl__other_operating_income"),
    # LATAM 2025 p.4: an exclusion of the line
    ("Intangible assets other than goodwill", "balance_sheet", "bs_nca__goodwill"),
    ("Total current assets other than non-current assets (or disposal groups) classified as held "
     "for sale", "balance_sheet", "bs_ca__total_current_assets"),
])
def test_a_keyword_hint_does_not_name_another_figure_built_from_it(caption, statement, refused):
    assert _bound(caption, statement) != refused


def test_a_keyword_hint_still_names_its_line_with_detail_or_a_plural():
    assert _bound("Depreciation on property, plant and equipment", CF) == \
        "cf_oper_indirect__depreciation"
    assert _bound("Depreciations and amortisations", CF) == "cf_oper_indirect__depreciation"


def test_the_cash_flow_depreciation_add_back_is_the_cash_flow_line():
    # CEZ 2025 p.229: 56,494 / 43,420 bound the P&L part and left net cash from operating
    # activities 7,699 against the 64,193 printed.
    assert _bound("Depreciation and amortization", CF) == "cf_oper_indirect__depreciation"


def test_noncurrent_printed_as_one_word_is_non_current():
    # ICTSI 2025 p.4
    assert _bound("Total Noncurrent Assets", "balance_sheet") == "bs_nca__total_non_current_assets"
    assert _bound("Total Noncurrent Liabilities", "balance_sheet") == \
        "bs_ncl__total_non_current_liabilities"


@pytest.mark.parametrize("caption", ["Cost of revenue", "Cost of revenues"])
def test_cost_of_revenue_is_the_cost_of_sales(caption):
    """Astra International 2025 p.428 ('Cost of revenue' (251,948) under 'Net revenue' 323,392) and
    stc 2025 ('Cost of revenues'): once the revenue binds by its 'Net revenue' alias, a cost line
    left in Other Operating Expenses made Gross Profit add up to the revenue alone."""
    assert _bound(caption, PL) == "is_pl__cost_of_sales"
