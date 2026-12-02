"""Face line binding, vocabulary and sign orientation (fix-all stage S3).

Every page here is a real page of a reference filing, cut as the product's own word reader reads it
(tests/fixtures/b2/s3_*.json), and run through the shipped line-item set's mapping, residual and
normalising stages:

* the foot of a cash flow statement — the opening cash, the closing cash and the exchange rows printed
  after the financing total — is bound where its own arithmetic ties (CNQ, Delta Electronics, Turk
  Telekom, BHP);
* a footnote marker glued to a caption and a Schedule III line's roman numbering are not part of the
  name (Equinor, Eni, JSW-style numbering on the CEZ and Asian Paints faces);
* a total bound by two rows of one printing keeps the last of them (BHP);
* income-statement vocabulary the set did not know: 'Operating revenue', 'Sales of ...', the Ind AS
  Schedule III captions, an operating-profit caption (Singtel, CEZ, Asian Paints);
* the revenue block ends at a row the revenue part excludes (Nestle);
* rows between two printed subtotals are oriented by the printed arithmetic (CNQ tax, ICL income);
* bracketed current liabilities on a net-assets balance sheet (CLP);
* an English CAS cash flow's unsigned outflow blocks, and its '(or less: losses)' sign notes (Moutai);
* the non-controlling interests' share oriented by the owners' line printed beside it (LVMH).
"""
from __future__ import annotations

import json
from functools import lru_cache

import pytest

from app.config import get_settings
from app.core.models.enums import PrintedIn
from app.core.stage import PipelineContext
from tests.b2_page import fixture, read, rows
from tests.face_row_harness import TEMPLATES, face, run, shipped


def _run(*names: str, normalise: bool = True):
    """The pages through mapping and the residual (and normalising), as one document."""
    items, pages = [], []
    for i, name in enumerate(names):
        got, _ = read(name, page_index=i)
        for li in got:
            li.printed_in = PrintedIn.FACE
        items += got
        pages.append(face(fixture(name)["statement"], i))
    doc, logs = run(items, pages)
    if normalise:
        from app.services.working_view import build_working_view
        from app.stages.normalize import NormalizeStage

        ctx = PipelineContext(raw_bytes=b"", settings=get_settings())
        ctx.log = logs.append
        ctx.ontology = build_working_view(shipped())
        ctx.line_items = shipped()
        ctx.template_def = json.loads((TEMPLATES / "output_csv_hk_v1_template.json")
                                      .read_text(encoding="utf-8"))
        NormalizeStage().run(doc, ctx)
    return doc, logs


def _line(doc, caption: str):
    hits = [li for li in doc.line_items if (li.source_label or "") == caption]
    assert hits, f"no row captioned {caption!r}"
    return hits[0]


def _figures(li) -> list[str]:
    return [str(v.value) for v in li.values.values()]


@lru_cache(maxsize=1)
def _matcher():
    from app.services.mapping import OntologyMatcher
    from app.services.working_view import build_working_view

    return OntologyMatcher(build_working_view(shipped()))


def _bound(caption: str, statement: str = "profit_and_loss", section=None) -> str | None:
    res = _matcher().match(caption, statement=statement, section=section)
    return res.canonical_key if res is not None else None


def _captions(name: str) -> set[str]:
    items, _ = read(name)
    return {r[0] for r in rows(items)}


# ── the foot of the cash flow statement ─────────────────────────────────────────────────────────

def test_the_opening_cash_read_under_the_investing_banner_is_bound_by_the_foot_arithmetic():
    # CNQ 2025 p66 prints its investing activities last, so 'Cash and cash equivalents – beginning
    # of year' was read under the investing banner and refused its line: opening and closing cash
    # were empty. 131 + 15,106 - 6,687 - 7,877 = 673, the printed closing cash, in all three years.
    doc, logs = _run("s3_cnq_cash_flow", normalise=False)
    opening = _line(doc, "Cash and cash equivalents – beginning of year")
    assert opening.canonical_key == "cf_financing__beg_of_period_cash_and_cash_equiv"
    assert _figures(opening) == ["131", "877", "920"]
    assert any("cash_flow_foot cf_financing__beg_of_period_cash_and_cash_equiv" in line
               for line in logs)


def test_a_translation_row_after_the_financing_total_is_an_exchange_row_when_the_foot_ties():
    # Delta Electronics 2025 p285-286: 'Decrease in translation adjustments' (1,489,947,966) is
    # printed after the financing total and is in the closing cash 20,288,076,252.
    doc, _ = _run("s3_delta_cash_flow_first", "s3_delta_cash_flow", normalise=False)
    row = _line(doc, "Decrease in translation adjustments")
    assert row.canonical_key == "cf_financing__net_foreign_exchange_difference"


def test_the_monetary_gain_or_loss_on_cash_is_read_with_the_exchange_effect():
    # Turk Telekom 2025 p8-9 (IAS 29): 'IMPACT OF MONETARY GAIN/LOSS ON CASH AND CASH EQUIVALENTS'
    # (3,687,620) between the net change and the opening cash; 8,106,395 + 96,974,044 - 60,859,321
    # + 23,164,669 - 3,687,620 + 1,285,224 = 64,983,391, the printed closing cash.
    doc, _ = _run("s3_ttkom_cash_flow_first", "s3_ttkom_cash_flow", normalise=False)
    row = _line(doc, "IMPACT OF MONETARY GAIN/LOSS ON CASH AND CASH EQUIVALENTS")
    assert row.canonical_key == "cf_financing__net_foreign_exchange_difference"


def test_an_operating_exchange_adjustment_is_not_the_exchange_effect_on_cash():
    # The same statement's operating adjustment for unrealised exchange losses stays where it is.
    doc, _ = _run("s3_ttkom_cash_flow_first", "s3_ttkom_cash_flow", normalise=False)
    row = _line(doc, "Adjustments for unrealised foreign exchange losses")
    assert row.canonical_key != "cf_financing__net_foreign_exchange_difference"


def test_the_exchange_effect_worded_on_cash_and_cash_equivalents_binds_its_line():
    # BHP 2026 p133 'Foreign currency exchange rate changes on cash and cash equivalents' 152 / 24.
    doc, _ = _run("s3_bhp_cash_flow", normalise=False)
    row = _line(doc, "Foreign currency exchange rate changes on cash and cash equivalents")
    assert row.canonical_key == "cf_financing__net_foreign_exchange_difference"


def test_a_footnote_marker_glued_to_the_caption_is_not_part_of_the_name():
    # Equinor 2025 p81 '... at the end of the period (net of overdraft)1)'; Eni 2025 p292
    # '... - end of the year(a)'. Equinor's captions are taken from its page as the reader reads it.
    captions = _captions("s3_equinor_cash_flow_right")
    end = next(c for c in captions if c.startswith("Cash and cash equivalents at the end"))
    assert end.endswith("(net of overdraft)1)")
    assert _bound(end, "cash_flow") == "cf_financing__end_of_period_cash_and_cash_equiv"
    start = next(c for c in captions if c.startswith("Cash and cash equivalents at the beginning"))
    assert _bound(start, "cash_flow") == "cf_financing__beg_of_period_cash_and_cash_equiv"
    assert _bound("Cash and cash equivalents - end of the year(a)", "cash_flow") == \
        "cf_financing__end_of_period_cash_and_cash_equiv"


# ── one total, one printing ─────────────────────────────────────────────────────────────────────

def test_a_total_bound_twice_in_one_printing_keeps_the_last_row():
    # BHP 2026 p131: 'Income tax expense' (7,991) and 'Total taxation expense' (9,388) both bound
    # the tax line, which then held 17,379.
    doc, logs = _run("s3_bhp_income_statement")
    tax = [li for li in doc.line_items if li.canonical_key == "is_pl__total_income_tax"]
    assert [li.source_label for li in tax] == ["Total taxation expense"]
    released = _line(doc, "Income tax expense")
    assert released.parent_id == tax[0].id
    assert any("one_total_per_printing is_pl__total_income_tax" in line for line in logs)


# ── vocabulary ──────────────────────────────────────────────────────────────────────────────────

def test_operating_revenue_is_the_face_revenue():
    # Singtel 2026 p143 'Operating revenue 14,260.6 / 14,146.1'.
    doc, _ = _run("s3_singtel_income_statement", normalise=False)
    assert _line(doc, "Operating revenue").canonical_key == "sub__face_principal_revenue"


def test_sales_of_lines_are_the_face_revenue_and_the_operating_caption_its_subtotal():
    # CEZ 2025 p165: 'Sales of electricity, heat, gas and coal' 212,097 and 'Sales of services and
    # other revenues' 118,345 (330,442, the revenue), and 'Income before other income (expenses)
    # and income taxes' 80,145 / 91,731, the operating profit.
    doc, _ = _run("s3_cez_income_statement", normalise=False)
    assert _line(doc, "Sales of electricity, heat, gas and coal").canonical_key == \
        "sub__face_principal_revenue"
    assert _line(doc, "Sales of services and other revenues").canonical_key == \
        "sub__face_principal_revenue"
    assert _line(doc, "Income before other income (expenses) and income taxes").canonical_key == \
        "is_pl__net_operating_profit"


def test_a_sale_of_assets_is_not_revenue():
    assert _bound("Sales of property, plant and equipment") != "sub__face_principal_revenue"


@pytest.mark.parametrize("caption, key", [
    ("Cost of Materials Consumed", "is_pl__material_expenses"),
    ("Purchases of Stock-in-Trade", "is_pl__goods_and_services"),
    ("Changes in Inventories of Finished Goods, Stock-in-Trade and Work-in-Progress",
     "is_pl__changes_in_inventories_incr_dcr"),
    ("Employee Benefits Expense", "is_pl__personnel_and_benefit_expenses"),
    ("Share of profit in Associates", "is_pl__income_loss_from_related_party"),
    ("Exceptional Items", "is_pl__other_non_operating_inc_exp"),
    ("Deferred Tax", "is_pl__deferred_income_taxes_nc"),
])
def test_ind_as_schedule_iii_captions_bind_the_hk_lines(caption, key):
    # Asian Paints 2025-26 p232, consolidated statement of profit and loss: each caption as read.
    assert caption in _captions("s3_asian_paints_income_statement")
    assert _bound(caption) == key


def test_a_schedule_iii_line_number_and_formula_are_not_part_of_the_name():
    # JSW Steel 2024-25 prints 'VII Profit before tax (V-VI)' and 'IX Profit for the year (VII-VIII)'.
    assert _bound("VII Profit before tax (V-VI)") == "is_pl__profit_loss_before_tax"
    assert _bound("IX Profit for the year (VII-VIII)") == "is_pl__profit_loss_bef_extraord_items"
    assert _bound("I Revenue from operations") == "sub__face_principal_revenue"


def test_an_ampersand_is_read_as_and():
    # Moutai 2025 p75 'Total liabilities & equity' was taken by the total-liabilities hint.
    assert _bound("Total liabilities & equity", "balance_sheet") == \
        "bs_cl__total_equity_and_liabilities"


def test_the_revenue_block_ends_at_a_row_the_revenue_part_excludes():
    # Nestle 2025 p5: 'Sales 89,490' then 'Other revenue 395' above the cost of goods sold. The
    # part's own exclusions name 'Other revenue'; it is other operating income, inside the
    # operating profit as printed, and the revenue is the 89,490 printed.
    doc, _logs = _run("s3_nestle_income_statement", normalise=False)
    assert _line(doc, "Other revenue").canonical_key == "is_pl__other_operating_income"
    revenue = [li for li in doc.line_items if li.canonical_key == "sub__face_principal_revenue"]
    assert [li.source_label for li in revenue] == ["Sales"]


def test_a_printed_revenue_total_takes_the_sales_rows_above_it_as_its_parts():
    # Toyota 2026 p163: 'Sales of products' and 'Financial services' over 'Total sales revenues'
    # 50,684,952; Lucky Cement 2026 p288: 'Gross Revenue', 'Less: Sales tax ...', 'Rebates' over
    # 'Net revenue'. Only the printed total stays on the revenue part; the rows above are its parts.
    for name, total in (("s3_toyota_income_statement", "Total sales revenues"),
                        ("s3_lucky_income_statement", "Net revenue")):
        doc, _logs = _run(name, normalise=False)
        revenue = [li.source_label for li in doc.line_items
                   if li.canonical_key == "sub__face_principal_revenue"]
        assert revenue == [total]


def test_an_excluded_row_between_revenue_rows_stays_a_part_of_the_printed_revenue():
    # UCB 2025 p190: 'Net Sales', 'Royalty income and fees', 'Other revenue', then 'Revenue' 7,741.
    doc, _logs = _run("s3_ucb_income_statement", normalise=False)
    assert _line(doc, "Other revenue").canonical_key == "sub__face_principal_revenue"


# ── sign orientation ────────────────────────────────────────────────────────────────────────────

def test_an_unsigned_tax_charge_in_two_rows_is_deducted_where_the_bottom_line_proves_it():
    # CNQ 2025 p64: 'Earnings before taxes 13,241', current 1,911 and deferred 510 printed unsigned,
    # 'Net earnings 10,820'.
    doc, _ = _run("s3_cnq_income_statement")
    assert _figures(_line(doc, "Current income tax expense")) == ["-1911", "-1531", "-1879"]
    assert _figures(_line(doc, "Deferred income tax expense")) == ["-510", "-422", "-53"]


def test_bracketed_income_rows_on_a_face_printing_costs_positive_are_added():
    # ICL 2025 p343: 'Other income (38)' and 'Finance income (159)' are deductions from positive
    # costs. 2,186 - 1,114 - 299 - 70 - 161 + 38 = 580 and 580 - 298 + 159 = 441, as printed.
    doc, _ = _run("s3_icl_income_statement")
    assert _figures(_line(doc, "Other income")) == ["38", "21", "22"]
    assert _figures(_line(doc, "Finance income")) == ["159", "41", "91"]


def test_an_ind_as_stock_increase_printed_under_expenses_reduces_the_costs():
    # Chemplast Sanmar 2024-25 p220: no gross or operating profit printed; 'Changes in inventories
    # ... (165.54)' under 'Expenses' is a stock increase. 4,346.07 + 47.05 - 2,918.46 + 165.54
    # - 259.31 - 235.88 - 198.91 - 1,115.17 = (169.07), the printed profit before tax.
    doc, _ = _run("s3_chemplast_profit_and_loss")
    row = next(li for li in doc.line_items
               if (li.source_label or "").startswith("Changes in inventories"))
    assert _figures(row) == ["165.54", "8.49"]
    # Turned as a cost printed among the unsigned costs (review P2), before the subtotal proof
    # needs to: the proof then has nothing left to turn.
    assert "inventory_change_printed_as_a_cost" in row.confidence.flags


def test_bracketed_current_liabilities_are_read_by_the_net_current_line():
    # CLP 2025 p167 (left half): six bracketed current liabilities and 'Net current liabilities
    # (15,576)' = current assets 22,838 - 38,414.
    doc, logs = _run("s3_clp_balance_sheet_left")
    assert _figures(_line(doc, "Trade payables and other liabilities")) == ["18598", "19788"]
    assert _line(doc, "Trade payables and other liabilities").canonical_key.startswith("bs_cl__")
    assert any("current_liabilities_printed_negative" in line for line in logs)


def test_an_english_cas_outflow_block_is_negated_by_its_printed_subtotal():
    # Moutai 2025 p84-85: every outflow unsigned, two net decreases in brackets; the block adds to
    # 'Subtotal of cash outflows from operating activities' 124,606,593,776.59.
    doc, _ = _run("s3_moutai_cash_flow", "s3_moutai_cash_flow_continued")
    assert _figures(_line(doc, "Cash payments for goods purchased and services received"))[0] == \
        "-11450143940.22"
    assert _figures(_line(doc, "Net increase of loans to others")) == ["900000000.00",
                                                                        "400000000.00"]
    # The financing block prints no inflow subtotal; it opens after the investing total.
    assert _figures(_line(doc, "Other cash payments related to financing activities 60(3)"))[0] \
        .startswith("-6185347863")


def test_a_cas_sign_note_is_not_a_deduction():
    # Moutai 2025 p80 'III. Operating profit (or less: losses)' was read as a 'Less:' row.
    doc, _ = _run("s3_moutai_income_statement")
    assert _figures(_line(doc, "III. Operating profit (or less: losses)")) == [
        "114808950164.24", "119688579453.23"]
    assert _figures(_line(doc, "V. Net profit (or less: net loss)")) == [
        "85310324833.67", "89334728025.90"]


def test_the_minority_share_printed_as_a_deduction_keeps_its_sign():
    # LVMH 2025 p337: 'Net profit before minority interests 11,222', 'Minority interests (344)',
    # 'Net profit, Group share 10,878'.
    doc, logs = _run("s3_lvmh_income_statement")
    assert _figures(_line(doc, "Minority interests")) == ["-344", "-408", "-778"]
    assert any("nci_oriented_by_owners_line" in line for line in logs)
