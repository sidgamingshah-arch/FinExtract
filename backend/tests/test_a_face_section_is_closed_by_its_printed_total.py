"""A FACE SECTION IS CLOSED BY ITS PRINTED TOTAL, AND THE FORMULA ORIENTS WHAT THE PAGE LEAVES UNSIGNED.

NEW FILE -> backend/tests/test_a_face_section_is_closed_by_its_printed_total.py

`map_ontology.balance_sheet_sections_by_position`: a balance sheet or cash flow that prints no banner
over a section is closed by the section's printed total, and the rows printed since the previous
boundary are read in that section. A caption that is only the section's name is its total when its
figures are the sum of those rows. `normalize.NormalizeStage._orient_tax_by_bottom_line`: an
unsigned tax charge is stored negative where profit before tax LESS it is the printed profit.
Figures are copied from the pages cited.
"""
from __future__ import annotations

from decimal import Decimal

from app.core.models.enums import PrintedIn

from tests.face_row_harness import face, row, run

BS = "balance_sheet"


def _slot(li, period="current"):
    return next(ev.value for ev in li.values.values() if ev.period_label == period)


def test_cez_liabilities_printed_with_no_banner_are_read_in_the_section_their_total_closes():
    """CEZ 2025 p.164 (CZK m): the liabilities carry no 'Current liabilities' banner; 'Trade
    payables' and the second 'Provisions' are printed after 'Total non-current liabilities'."""
    rows = [
        row("Long-term debt, net of current portion", "205978", "218426"),
        row("Provisions", "182595", "181350"),
        row("Other long-term financial liabilities", "13721", "14057"),
        row("Deferred tax liability", "34558", "51467"),
        row("Other long-term liabilities", "32", "31"),
        row("Total non-current liabilities", "436884", "465331"),
        row("Short-term loans", "10298", "2552"),
        row("Current portion of long-term debt", "32422", "26501"),
        row("Trade payables", "48926", "50869"),
        row("Income tax payable", "8870", "2914"),
        row("Provisions", "37069", "34651"),
        row("Derivatives and other short-term financial liabilities", "22652", "47623"),
        row("Other short-term liabilities", "17548", "18308"),
        row("Total current liabilities", "177785", "186804"),
    ]
    doc, _ = run(rows, [face(BS)])
    keys = [r.canonical_key for r in rows]
    assert keys[8].startswith("bs_cl__"), keys[8]           # Trade payables
    assert keys[10].startswith("bs_cl__"), keys[10]         # the second Provisions
    assert keys[1].startswith("bs_ncl__"), keys[1]          # the first Provisions


def test_petrobras_section_names_printed_below_their_rows_are_the_totals():
    """Petrobras 2025 p.3 (BRL m): each block ends with a caption that is only the section's name;
    'Long-term receivables' is a group subtotal inside the non-current assets."""
    rows = [
        row("Cash and cash equivalents", "35608", "20254"),
        row("Inventories", "45173", "41550"),
        row("Others", "59245", "73408"),
        row("Current assets", "140026", "135212"),
        row("Judicial deposits", "81510", "72745"),
        row("Others", "60320", "54881"),
        row("Long-term receivables", "141830", "127626"),
        row("Investments", "3024", "4081"),
        row("Property, plant and equipment", "924624", "843917"),
        row("Intangible assets", "13885", "13961"),
        row("Non-current assets", "1083363", "989585"),
        row("Total assets", "1223389", "1124797"),
    ]
    # The reader takes a section-name caption for a banner over the rows after it.
    for li in rows[4:11]:
        li.section_hint = "Current assets"
    doc, _ = run(rows, [face(BS)])
    assert rows[3].canonical_key == "bs_ca__total_current_assets"
    assert rows[10].canonical_key == "bs_nca__total_non_current_assets"
    assert rows[8].canonical_key.startswith("bs_nca__"), rows[8].canonical_key


def test_a_banner_named_total_that_does_not_add_up_is_not_bound():
    rows = [row("Inventories", "100", "90"), row("Receivables", "50", "40"),
            row("Current assets", "999", "888")]
    doc, _ = run(rows, [face(BS)])
    assert rows[2].canonical_key != "bs_ca__total_current_assets"


def test_toyota_unsigned_tax_is_stored_as_the_charge_the_formula_deducts():
    """Toyota 20-F FY2026 p.164 (JPY m): 'Income before income taxes 6,965,085', 'Income tax
    expense 1,893,665', 'Net income 5,071,421' — printed unsigned and deducted by layout."""
    from app.stages.normalize import NormalizeStage

    rows = [row("Income before income taxes", "6965085", "6414590"),
            row("Income tax expense", "1893665", "1624835"),
            row("Net income", "5071421", "4789755")]
    for li, key in zip(rows, ("is_pl__profit_loss_before_tax", "is_pl__total_income_tax",
                              "is_pl__profit_loss_bef_extraord_items")):
        li.canonical_key = key
    doc, _ = run([], [face("profit_and_loss")], residual=False)
    doc.line_items = rows

    class _Ctx:
        def log(self, _msg):
            pass

    assert NormalizeStage._orient_tax_by_bottom_line(doc, _Ctx()) == 2
    assert _slot(rows[1]) == Decimal("-1893665") and _slot(rows[1], "prior") == Decimal("-1624835")


def test_a_tax_credit_is_left_positive():
    from app.stages.normalize import NormalizeStage

    rows = [row("Loss before tax", "-100", "-80"), row("Income tax credit", "20", "10"),
            row("Loss for the year", "-80", "-70")]
    for li, key in zip(rows, ("is_pl__profit_loss_before_tax", "is_pl__total_income_tax",
                              "is_pl__profit_loss_bef_extraord_items")):
        li.canonical_key = key
    doc, _ = run([], [face("profit_and_loss")], residual=False)
    doc.line_items = rows

    class _Ctx:
        def log(self, _msg):
            pass

    assert NormalizeStage._orient_tax_by_bottom_line(doc, _Ctx()) == 0
    assert _slot(rows[1]) == Decimal("20")


def test_astrazeneca_revenue_components_above_the_printed_total_are_its_breakdown():
    """AstraZeneca 2025 p.127 (USD m): 'Product Sales' 55,573 and 'Alliance Revenue' make 'Product
    Revenue'; with 'Collaboration Revenue' they make 'Total Revenue' 58,739."""
    rows = [row("Product Sales", "55573", "50938", page=126),
            row("Alliance Revenue", "1964", "1626", page=126),
            row("Product Revenue", "57537", "52564", page=126),
            row("Collaboration Revenue", "1202", "1509", page=126),
            row("Total Revenue", "58739", "54073", page=126),
            row("Cost of sales", "-10633", "-10207", page=126)]
    doc, _ = run(rows, [face("profit_and_loss", 126)])
    on_revenue = [r.source_label for r in rows if r.canonical_key == "sub__face_principal_revenue"]
    assert on_revenue == ["Total Revenue"], on_revenue
    assert all(r.parent_id == rows[4].id for r in rows[:4])


def test_a_section_closed_in_the_company_statement_leaves_the_groups_banner_standing():
    """Lucky Cement 2026 (PKR '000): the company's balance sheet (p.234) closes 'CURRENT ASSETS'
    127,042,576; the group's (p.286) prints its current assets under its own CURRENT ASSETS banner.
    The company's closing total spent the group's banner, and the group's stores, stock-in-trade
    and short-term investments were swept into the group's non-current assets. The company's
    smaller rows are merged here into 'Long-term loans, advances and deposits' and 'Cash and bank
    balances' so each block adds up to its printed total."""
    from app.core.models.enums import Basis

    S = Basis.STANDALONE
    company = [
        row("Property, plant and equipment", "114846947", "107195352", page=234,
            section="NON–CURRENT ASSETS", basis=S),
        row("Long–term investments", "59272376", "58555707", page=234,
            section="NON–CURRENT ASSETS", basis=S),
        row("Long–term loans, advances and deposits", "247979", "235376", page=234,
            section="NON–CURRENT ASSETS", basis=S),
        row("NON–CURRENT ASSETS", "174367302", "165986435", page=234,
            section="NON–CURRENT ASSETS", basis=S),
        row("Stores and spares", "11612060", "19895130", page=234, section="CURRENT ASSETS",
            basis=S),
        row("Short–term investments", "94844435", "61298052", page=234,
            section="CURRENT ASSETS", basis=S),
        row("Cash and bank balances", "20586081", "19568413", page=234,
            section="CURRENT ASSETS", basis=S),
        row("CURRENT ASSETS", "127042576", "100761595", page=234, section="CURRENT ASSETS",
            basis=S),
        row("TOTAL ASSETS", "301409878", "266748030", page=234, section="CURRENT ASSETS",
            basis=S),
    ]
    group = [
        row("Property, plant and equipment", "304895116", "305126058", page=286,
            section="NON–CURRENT ASSETS"),
        row("Stores, spares and consumables", "21589491", "29585458", page=286,
            section="CURRENT ASSETS"),
        row("Stock–in–trade", "67184154", "61689309", page=286, section="CURRENT ASSETS"),
        row("Short–term investments", "173100462", "80091215", page=286,
            section="CURRENT ASSETS"),
        row("TOTAL ASSETS", "566769223", "476492040", page=286, section="CURRENT ASSETS"),
    ]
    doc, _ = run(company + group, [face(BS, 234), face(BS, 286)])
    assert company[7].canonical_key == "bs_ca__total_current_assets"
    for li in group[1:4]:
        assert li.canonical_key and li.canonical_key.startswith("bs_ca__"), \
            (li.source_label, li.canonical_key)


def test_jeronimo_martins_investment_activities_heading_opens_the_investing_section():
    """Jeronimo Martins 2025 p.77 (EUR m) heads its investing section 'Investment activities' and
    totals it 'Cash flow from investment activities' (-1,018 / -893). Without the word in the
    section vocabulary the heading opened nothing, the investing rows were read in the operating
    section above it, and the total was swept into Other Non-Cash Adjs(Oper)."""
    from app.services.mapping import section_of_banner, section_of_banner_only

    assert section_of_banner_only("Investment activities") == "cash_flow_from_investing_activities"
    assert section_of_banner_only(
        "Cash flow from investment activities") == "cash_flow_from_investing_activities"
    # A caption that only mentions the words is not a banner.
    assert section_of_banner_only("Net cash used in investment activities") is None
    assert section_of_banner("Investment activity expense (-)") is None

    sec = "Investment activities"
    rows = [
        row("Cash flow from operating activities", "2425", "1654",
            section="Operating activities"),
        row("Disposals of tangible and intangible assets", "17", "8", section=sec),
        row("Interest received", "47", "45", section=sec),
        row("Dividends received", "0", "1", section=sec),
        row("Acquisition of tangible and intangible assets", "-1057", "-1005", section=sec),
        row("Acquisition of businesses, net of cash acquired", "-85", "-20", section=sec),
        row("Short-term investments that don't qualify as cash equivalents", "59", "78",
            section=sec),
        row("Cash flow from investment activities", "-1018", "-893", section=sec),
    ]
    doc, _ = run(rows, [face("cash_flow")])
    assert rows[-1].canonical_key == "cf_investing__cash_flows_from_invest_activities", \
        (rows[-1].canonical_key, rows[-1].confidence.flags)
    assert rows[2].canonical_key == "cf_investing__interest_income_rcvd_invest", rows[2].canonical_key


def test_the_sub_block_refusal_comes_before_either_proof_of_a_section_total():
    """`map_ontology.bind_section_total`: a bare line the reader flagged as its section's total but
    that only closes a BLOCK of the section (`sub_block_subtotals`, Lai Sun Garment 2024/25 p.186:
    253,776 under 'OTHER COMPREHENSIVE INCOME/(EXPENSE)', the section closing on 268,064 below it)
    binds nothing, even where the position proof also names it a total."""
    from types import SimpleNamespace

    from app.services.row_reconstruct import FACE_SECTION_TOTAL_FLAG
    from app.stages.map_ontology import bind_section_total

    class _Never:
        def match(self, *a, **k):            # neither proof may be asked
            raise AssertionError("asked")

    li = SimpleNamespace(id="r1", source_label="OTHER COMPREHENSIVE INCOME/(EXPENSE)",
                         confidence=SimpleNamespace(flags=[FACE_SECTION_TOTAL_FLAG]))
    named = {id(li): "bs_ca__total_current_assets"}
    res, outcome = bind_section_total(li, None, _Never(), block_totals={"r1"}, named=named,
                                      reader_flag=FACE_SECTION_TOTAL_FLAG, statement=None,
                                      section=None)
    assert (res, outcome) == (None, "block")


def test_turk_telekom_totals_printed_above_their_rows_do_not_close_the_rows_below():
    """Turk Telekom 2025 p.2 (TRY thousand) prints each section's total ABOVE its rows: 'Total
    current assets' is the first figured row of the balance sheet and 'Total non-current assets'
    heads the non-current block. Read as closing totals, they put cash, receivables and inventories
    in the non-current assets. The position pass leaves such a block to its banners."""
    rows = [
        row("Total current assets", "115153435", "77843165"),
        row("Cash and cash equivalents", "66941659", "9859133"),
        row("Inventories", "1832569", "3595589"),
        row("Current tax assets", "110918", "210399"),
        row("Subtotal", "114286704", "76976434"),
        row("Non-current assets classified as held for sale", "866731", "866731"),
        row("Total non-current assets", "311505169", "275902380"),
        row("Right of use assets", "11031767", "11585016"),
        row("Deferred tax asset", "1182715", "3971968"),
        row("Total assets", "426658604", "353745545"),
    ]
    doc, _ = run(rows, [face(BS)])
    from app.stages.map_ontology import POSITION_SECTION_FLAG

    # fix-all r4 lane D: each total OPENS its section instead — the rows below a total are read in
    # it, never in the section a later total closes.
    def _read_in(r):
        return [f.split(":", 1)[1] for f in r.confidence.flags if f.startswith(POSITION_SECTION_FLAG)]
    assert all(_read_in(r) == ["Current assets"] for r in rows[1:6]), [_read_in(r) for r in rows]
    assert all(_read_in(r) == ["Non-current assets"] for r in rows[7:9])
    assert rows[2].canonical_key == "bs_ca__inventories", rows[2].canonical_key
    assert not (rows[1].canonical_key or "").startswith("bs_nca__"), rows[1].canonical_key


def test_omv_separate_oci_statement_reads_its_items_and_refuses_its_block_totals():
    """OMV 2025 p.374 (EUR m): a separate statement of comprehensive income with no OCI banner. Its
    items are read in the OCI section (`map_ontology.separate_oci_statement_rows`), and its block
    totals are not swept beside the items they total (`residual`, total caption in the OCI
    statement)."""
    from app.core.models.document import PageSource
    from app.core.models.enums import PageKind

    page = PageSource(index=0, kind=PageKind.FACE, statement="profit_and_loss",
                      evidence={"matched_title": "Consolidated statement of comprehensive income"})
    rows = [
        row("Net income for the year", "1520", "2024"),
        row("Exchange differences from translation of foreign operations", "-1196", "550"),
        row("Remeasurement gains (+)/losses (-) on defined benefit plans", "92", "-7"),
        row("Total of items that may be reclassified (“recycled”) subsequently to the "
            "income statement", "-1187", "511"),
        row("Total income taxes relating to components of other comprehensive income", "-4", "-3"),
        row("Other comprehensive income for the year, net of tax", "-1098", "493"),
        row("Total comprehensive income for the year", "421", "2517"),
    ]
    doc, _ = run(rows, [page])
    from app.stages.map_ontology import POSITION_SECTION_FLAG

    assert f"{POSITION_SECTION_FLAG}:Other comprehensive income" in rows[1].confidence.flags
    assert rows[1].canonical_key and rows[1].canonical_key.startswith("is_oci__"), \
        rows[1].canonical_key
    for li in rows[3:5]:
        assert "residual_ineligible:total caption in the OCI statement" in li.confidence.flags, \
            (li.source_label, li.canonical_key, li.confidence.flags)
    assert rows[5].canonical_key == "is_oci__total_other_comprehensive_income"


def test_lux_company_only_rows_between_group_only_rows_stay_in_the_companys_section():
    """Lux Island Resorts 2025 p.62 (MUR '000) prints the group's and the company's columns side by
    side. '(Impairment)/reversal of impairment of investment in subsidiaries' has a figure for the
    company alone, and sits between rows with figures for the group alone. The walk to the next
    subtotal stops at a row of another basis only when it is on another page, so the company's row
    is still read in the profit and loss and swept there."""
    from app.core.models.enums import Basis
    from app.core.models.line_item import ExtractedValue, Provenance

    def both(caption, g, c, page=62):
        li = row(caption, g[0], g[1], page=page)
        for period, value in (("current", c[0]), ("prior", c[1])):
            li.set_value(ExtractedValue(basis=Basis.STANDALONE, period_label=period,
                                        value=Decimal(value), value_raw=Decimal(value),
                                        provenance=Provenance(page_index=page)))
        return li

    S = Basis.STANDALONE
    rows = [
        both("Employee benefit expenses", ("-2593140", "-2330953"), ("-88930", "-65752")),
        row("Impairment of financial assets", "-357", "-9571", page=62),
        row("(Impairment)/ reversal of impairment of investment in subsidiaries", "-338228",
            "22619", page=62, basis=S),
        row("(Impairment)/ reversal of impairment of right-of-use assets", "-29327", "23585",
            page=62),
        both("Operating profit", ("1929634", "1941361"), ("307618", "200840")),
    ]
    doc, _ = run(rows, [face("profit_and_loss", index=62)])
    assert rows[2].canonical_key == "is_pl__other_operating_expenses", \
        (rows[2].canonical_key, rows[2].confidence.flags)


def test_asian_paints_operating_exchange_adjustment_does_not_end_the_cash_flow():
    """Asian Paints 2025-26 p.234 (INR crore) prints 'Effect of exchange rates on translation of
    operating cashflows' among its operating adjustments. It is not the exchange effect on cash at
    the foot of the statement, so the operating total below it is the statement's own."""
    from app.stages.map_ontology import AFTER_THE_STATEMENT_FLAG

    rows = [
        row("Profit before tax", "6003.44", "5103.07"),
        row("Depreciation and amortisation expense", "1228.85", "1026.34"),
        row("Effect of exchange rates on translation of operating cashflows", "56.93", "18.66"),
        row("Operating Profit before working capital changes", "7186.28", "6389.66"),
        row("Income Tax paid (net of refund)", "-1573.82", "-1395.52"),
        row("Net Cash generated from Operating activities", "7088.18", "4423.96"),
        row("Purchase of property, plant and equipment", "-1467.02", "-1805.32"),
        row("Net Cash used in Investing activities", "-1334.07", "-874.12"),
    ]
    doc, _ = run(rows, [face("cash_flow")])
    assert AFTER_THE_STATEMENT_FLAG not in rows[5].confidence.flags
    assert rows[5].canonical_key == "cf_oper_indirect__cash_flows_oper_activ_indirect", \
        (rows[5].canonical_key, rows[5].confidence.flags)
    assert rows[7].canonical_key == "cf_investing__cash_flows_from_invest_activities"
