"""fix-all r3 lane C: how a printed row is read, and which line it binds.

Every page here is a real page (tests/fixtures/b2/), read as `pdf_extract` reads it, through each
shipped template's own mapping, residual and normalising stages.

(1) review P6 — Mukand 2024-25 consolidated balance sheet (sheet 177) numbers its Schedule III
    subsections in the caption column: '1 Non-Current Liabilities', '2 Current Liabilities' (no
    figure) and '3 Asset Held For Sale 15.b 7.57 23.24'. The '1' was read as the figure of the
    'Liabilities' banner above it.
(2) Grupo Bimbo 2025 cash flows (sheet 16, the left table): 'Depreciation and amortization 8, 9, 11,'
    and, half a line lower, '22, 24 24,838 23,051 18,929'. The figures were read under the caption
    '22,' and bound no line.
(3) Kweichow Moutai 2025, English CAS (sheets 81 and 83): 'Including:' is the 其中 of the Chinese face.
    'Financial expenses' prints 'Including: Interest expenses' and 'Interest income' as its sub line
    items; 'I. Total operating revenue' and 'II. Total operating cost' are the statement's spine.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from tests.b2_page import read, rows
from tests.test_code_fixes_hold_on_every_template import _line, _run

SETS = ("hk", "indas", "icon")


def _figures(doc, caption: str) -> list[Decimal]:
    return [ev.value for ev in _line(doc, caption).values.values()]


# ── (1) a bare list number before a caption ───────────────────────────────────────────────────────

def test_a_bare_list_number_is_no_figure_of_the_banner_above():
    items, _ = read("r3c_mukand_consolidated_balance_sheet")
    got = rows(items)
    # 'Liabilities' printed no figure; the '1' is the list label of the line under it.
    assert not [r for r in got if r[0] == "Liabilities" and r[2]]
    assert not [r for r in got if r[2] == ["1"]]


def test_the_numbered_subsection_banners_head_their_rows():
    items, _ = read("r3c_mukand_consolidated_balance_sheet")
    hint = {}
    for it in items:
        hint.setdefault(it.source_label, []).append(it.section_hint or "")
    assert "Non-Current Liabilities" in hint["i) Borrowings"][0]
    assert hint["i) Borrowings"][1].endswith("Current Liabilities")
    assert "Non-Current" not in hint["i) Borrowings"][1]
    assert "NON-CURRENT ASSETS" in hint["(a) Property, Plant and Equipment (i)"][0]
    assert "Current Assets" in hint["(a) Inventories"][0]


def test_a_numbered_row_with_figures_keeps_them():
    # '3 Asset Held For Sale 15.b 7.57 23.24': read as a figure, the '3' pushed the figures a column
    # right and the row was lost.
    items, _ = read("r3c_mukand_consolidated_balance_sheet")
    hit = [r for r in rows(items) if r[0].startswith("3 Asset Held For Sale")]
    assert hit and hit[0][2] == ["7.57", "23.24"]


def test_the_held_for_sale_row_binds_its_ind_as_line():
    # The Ind AS set names the line 'Assets held for sale'; Mukand prints it in the singular.
    doc, _ = _run("indas", "r3c_mukand_consolidated_balance_sheet")
    row = [li for li in doc.line_items if (li.source_label or "").startswith("3 Asset Held")][0]
    assert row.canonical_key == "bs_ca__assets_related_to_disc_ops"


@pytest.mark.parametrize("set_name", SETS)
def test_the_non_current_borrowings_reach_a_non_current_line(set_name):
    doc, _ = _run(set_name, "r3c_mukand_consolidated_balance_sheet")
    first = [li for li in doc.line_items if li.source_label == "i) Borrowings"][0]
    assert [ev.value for ev in first.values.values()] == [Decimal("107.25"), Decimal("1433.09")]
    assert first.canonical_key and "_cl__" not in first.canonical_key
    assert not [li for li in doc.line_items
                if li.source_label == "Liabilities" and li.values]


# ── (2) a note list that goes on from the caption line above ──────────────────────────────────────

def test_the_figures_under_a_note_list_left_open_are_the_caption_lines():
    items, _ = read("r3c_bimbo_operating_cash_flows")
    got = rows(items)
    assert not [r for r in got if r[0].startswith("22")]
    hit = [r for r in got if r[0] == "Depreciation and amortization"]
    assert hit and hit[0][2] == ["24838", "23051", "18929"]


def test_depreciation_binds_its_line():
    doc, _ = _run("hk", "r3c_bimbo_operating_cash_flows")
    assert _line(doc, "Depreciation and amortization").canonical_key == "cf_oper_indirect__depreciation"


def test_operating_cash_flow_adds_to_its_print():
    # 'Net cash flows from operating activities 47,753 / 39,907 / 31,411' is the check; the rows
    # above it, depreciation among them, add to it.
    doc, _ = _run("hk", "r3c_bimbo_operating_cash_flows", normalise=True)
    rows_ = [li for li in doc.line_items if li.source_label not in (
        "Profit from continuing operations before income tax $",
        "(Loss)/profit from discontinued operations before income tax",
        "Net cash flows from operating activities")]
    total = {}
    for li in rows_:
        for ev in li.values.values():
            total[ev.period_label] = total.get(ev.period_label, Decimal(0)) + ev.value
    printed = {ev.period_label: ev.value
               for ev in _line(doc, "Net cash flows from operating activities").values.values()}
    assert total["current"] == printed["current"] == Decimal("47753")


# ── (3) 'Including:' is a breakdown, and the rows under a row decide its line ─────────────────────

def _parent(doc, caption: str):
    by_id = {li.id: li for li in doc.line_items}
    return by_id.get(_line(doc, caption).parent_id)


def test_including_opens_a_breakdown_of_the_row_above():
    doc, _ = _run("hk", "r3c_moutai_company_income_statement")
    assert _parent(doc, "Including: Interest expenses").source_label == "Financial expenses"
    assert _parent(doc, "Interest income").source_label == "Financial expenses"
    assert _parent(doc, "Add: Other income") is None


def test_financial_expenses_are_the_net_interest_its_sub_line_items_make():
    doc, logs = _run("hk", "r3c_moutai_company_income_statement", normalise=True)
    fin = _line(doc, "Financial expenses")
    assert fin.canonical_key == "is_pl__net_interest_income_expense"
    assert "bound_by_its_sub_line_items" in fin.confidence.flags
    # Its printed -1,017,357,824.20 (a net income) is the check, as for 财务费用.
    assert _figures(doc, "Financial expenses")[0] == Decimal("1017357824.20")
    assert _line(doc, "Including: Interest expenses").canonical_key == "is_pl__interest_expense"
    assert _line(doc, "Interest income").canonical_key == "is_pl__interest_income"


def test_the_cost_block_is_read_as_the_chinese_face_reads_it():
    doc, _ = _run("hk", "r3c_moutai_company_income_statement", normalise=True)
    assert _line(doc, "Less: Operating cost").canonical_key == "is_pl__cost_of_sales"
    # 'Taxes and surcharges' (税金及附加) is a charge printed positive, added by a signed term.
    assert _figures(doc, "Taxes and surcharges")[0] == Decimal("-26122663643.16")


def test_the_spine_totals_are_not_the_revenue_block():
    doc, _ = _run("hk", "r3c_moutai_consolidated_income_statement", normalise=True)
    revenue = [li.source_label for li in doc.line_items
               if li.canonical_key == "sub__face_principal_revenue"]
    assert revenue == ["Including: Operating revenue"]
    assert _line(doc, "Including: Operating cost").canonical_key == "is_pl__cost_of_sales"
    # The spine's components are the section's lines, not breakdowns the residual refuses.
    for caption in ("Interest expenses", "Handling fees and commissions", "Financial expense"):
        assert _line(doc, caption).canonical_key, caption
    assert _line(doc, "Financial expense").canonical_key == "is_pl__net_interest_income_expense"


def test_a_row_after_the_current_assets_total_is_not_a_current_liability():
    # ICON's net working capital is current assets LESS current liabilities (`op: diff`). Read as
    # two halves of one side, it put '3 Asset Held For Sale' (printed after 'Total Current Assets')
    # into other current liabilities. The row is left for review instead.
    doc, _ = _run("icon", "r3c_mukand_consolidated_balance_sheet")
    row = [li for li in doc.line_items if (li.source_label or "").startswith("3 Asset Held")][0]
    assert not (row.canonical_key or "").startswith("bs_icon__other_current_liabilities")


@pytest.mark.parametrize("name", ["r3c_moutai_consolidated_income_statement",
                                  "r3c_moutai_company_income_statement"])
def test_the_gains_the_english_cas_face_adds_reach_their_lines(name):
    # 'Add: Other income' opens the block the statement ADDS to operating profit; its rows are the
    # Chinese face's 公允价值变动收益, 信用减值损失 and 资产处置收益 in English. Swept into other operating
    # expenses, a gain of 76,162,597.66 was taken off profit instead of added to it.
    doc, _ = _run("hk", name, normalise=True)
    assert (_line(doc, "Gains on changes in fair value (or less: losses)").canonical_key
            == "is_pl__fmv_adj_on_fncl_assets")
    assert (_line(doc, "Gains on asset disposal (or less: losses)").canonical_key
            == "is_pl__gain_loss_disp_of_fixed_assets")
    assert _line(doc, "Credit impairment loss").canonical_key == "is_pl__bad_debt_expense"
    assert _figures(doc, "Gains on changes in fair value (or less: losses)")[0] == Decimal(
        "76162597.66")


def test_a_bare_list_number_on_a_note_page_is_left_as_it_was_read():
    # FACE ROWS ONLY, held back on notes: Sasol 2026 (za) prints its company note '7 Trade and
    # other payables' on a page that names no basis. Read as the note's label, the company's
    # 'Trade payables 52' reached the group's trade payables (28,660 printed, 28,712 read).
    items, _ = read("r3c_sasol_company_payables_note")
    assert not [r for r in rows(items) if r[0].startswith("7 Trade and other payables")]
    assert ["52", "48"] in [r[2] for r in rows(items) if r[0] == "Trade payables"]


# ── fix-all r3 review CC2: a page's footer that opens on its page number ──────────────────────────

@pytest.mark.parametrize("name,footer", [
    ("adnoc_gas_2025_financial_position", "ADNOC Gas"),
    ("s3_nestle_income_statement", "Consolidated Financial Statements of the Nestl"),
    ("s6_nestle_income_statement", "Consolidated Financial Statements of the Nestl"),
])
def test_a_footer_that_opens_on_its_page_number_is_no_face_row(name, footer):
    # ADNOC Gas 2025 prints '98 ADNOC Gas ––– Integrated Report 2025' at the foot of its balance
    # sheet (y 0.963), Nestlé 2025 '80 Consolidated Financial Statements of the Nestlé Group 2025'.
    # Read as a list label, the page number made the footer a row whose one figure was the year.
    items, _ = read(name)
    assert not [r for r in rows(items) if footer in r[0]]
    assert not [r for r in rows(items) if r[2] == ["2025"]]


def test_the_held_for_sale_row_still_keeps_its_list_label_and_figures():
    # The same rule leaves a body row alone: '3 Asset Held For Sale 15.b 7.57 23.24' (Mukand).
    items, _ = read("r3c_mukand_consolidated_balance_sheet")
    (held,) = [r for r in rows(items) if "Held For Sale" in r[0]]
    assert held[0].startswith("3 ") and held[2] == ["7.57", "23.24"]


# ── fix-all r3 review P1: the mainland face's column-heading line, 'Items  Note No.  2025  2024' ──

@pytest.mark.parametrize("set_name", SETS)
def test_the_column_heading_line_is_no_part_of_the_face_revenue(set_name):
    # Kweichow Moutai 2025, company income statement (sheet 82): 'Items 2025 2024' over 'I.
    # Operating revenue 4 98,318,530,088.73 94,526,736,836.41'. The heading's years were bound to the
    # face's revenue part on the HK template, 2,025 / 2,024 over the print.
    items, _ = read("r3c_moutai_company_income_statement")
    assert not [r for r in rows(items) if r[2] == ["2025", "2024"]]
    doc, _ = _run(set_name, "r3c_moutai_company_income_statement", normalise=True)
    revenue = [li for li in doc.line_items if li.canonical_key == "sub__face_principal_revenue"]
    if set_name == "hk":
        assert [li.source_label for li in revenue] == ["I. Operating revenue"]
        assert _figures(doc, "I. Operating revenue") == [Decimal("98318530088.73"),
                                                         Decimal("94526736836.41")]


@pytest.mark.parametrize("set_name", SETS)
def test_a_total_that_heads_the_rows_under_it_is_not_swept_as_the_statement_opens(set_name):
    # Kweichow Moutai 2025, consolidated income statement (sheet 81): with the heading line 'Items
    # Note 2025 2024' read as the heading it is, 'I. Total operating revenue 172,054,171,890.91' is
    # the statement's first figure. It heads 'Including: Operating revenue' and 'Interest income'
    # (their block is its caption), so it is their total, not a part of Other operating expenses
    # (`residual._opens_its_statement`); swept there, profit before tax came to (57.4bn) against
    # the 114.8bn printed.
    doc, _ = _run(set_name, "r3c_moutai_consolidated_income_statement", normalise=True)
    total = _line(doc, "I. Total operating revenue")
    assert not (total.canonical_key or "").startswith(("is_pl__other", "pl_icon__other"))
    assert not any(f.startswith("residual_opens_its_statement") for f in total.confidence.flags)
    if set_name == "hk":
        assert [li.source_label for li in doc.line_items
                if li.canonical_key == "sub__face_principal_revenue"] == ["Including: Operating revenue"]
