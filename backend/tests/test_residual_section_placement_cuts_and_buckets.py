"""Where the residual sweep places a face row, and which line it goes to (fix-all stage S5).

Every page here is a real page of a reference filing, cut as the product's own word reader reads it
(tests/fixtures/b2/), and run through the shipped line-item set's mapping and residual stages:

* rows printed above a bound gross profit are its parts: a cost of sales, and the revenue where
  none is bound - only where they add to the printed gross profit (MediaTek, Delta Electronics,
  Jeronimo Martins group and company, Nornickel);
* an operating income line bound below the bound operating profit is non-operating (MediaTek);
* a CAS numbered block whose total is printed on its heading (六、其他综合收益的税后净额) opens its
  section for its leaves, so total OCI is the formula of its parts (688008, 000709, 300319);
* the residual reads the section caption mapping read the row in (Press Metal);
* a cash flow banner naming no cash-flow section sets none (Repsol);
* 'attributable to' is an attribution only where it names who owns the money, and 'Equity
  attributable to <owners>' on a balance sheet is the owners' equity (ICTSI, ORLEN, Ahold Delhaize,
  Turk Telekom);
* a row of a separate OCI statement that restates the bound profit is not an OCI item (Grupo Bimbo);
* an income row above its income block's printed total is other operating income (ICTSI, Asian
  Paints);
* a total-first balance sheet places its rows by the total printed above them (Turk Telekom);
* a balance-sheet section reached by position ends at an unbound printed total (Ecopetrol).
"""
from __future__ import annotations

from decimal import Decimal

from app.core.models.enums import PrintedIn
from tests.b2_page import fixture, read
from tests.face_row_harness import face, run


def _run(*names: str, scopes: dict | None = None):
    items, pages = [], []
    for i, name in enumerate(names):
        got, _ = read(name, page_index=i)
        for li in got:
            li.printed_in = PrintedIn.FACE
        items += got
        pages.append(face(fixture(name)["statement"], i))
    return run(items, pages)


def _rows(doc, caption: str):
    hits = [li for li in doc.line_items if (li.source_label or "") == caption]
    assert hits, f"no row captioned {caption!r}"
    return hits


def _row(doc, caption: str):
    return _rows(doc, caption)[0]


def _keys(doc, caption: str) -> list:
    return [li.canonical_key for li in _rows(doc, caption)]


def _sum(doc, key: str, column: str) -> Decimal:
    """The sum of the rows bound or swept to ``key`` in one column ('<basis>|<period>')."""
    total = Decimal(0)
    for li in doc.line_items:
        if li.canonical_key != key:
            continue
        for ev in li.values.values():
            if f"{ev.basis.value}|{ev.period_label}" == column and ev.value is not None:
                total += ev.value
    return total


def _refused(li) -> list[str]:
    return [f for f in li.confidence.flags if f.startswith("residual_ineligible")]


# ── S5-01: rows printed above a bound gross profit ─────────────────────────────────────────────

def test_an_unclaimed_cost_above_the_gross_profit_is_its_cost_of_sales():
    # MediaTek 2025 sheet 9: 'Operating costs' (312,885,741) between 'Net sales' and 'Gross profit'.
    doc, _ = _run("s5_mediatek_income_statement")
    li = _row(doc, "Operating costs")
    assert li.canonical_key == "is_pl__cost_of_sales"
    assert "residual_printed_above:is_pl__gross_profit" in li.confidence.flags
    # Revenue + the cost is the printed gross profit, which stays its check.
    assert (_sum(doc, "sub__face_principal_revenue", "consolidated|current")
            + _sum(doc, "is_pl__cost_of_sales", "consolidated|current")) == Decimal(283079941)
    # A row below the gross profit is untouched.
    assert _row(doc, "Expected credit impairment gains").canonical_key == \
        "is_pl__other_operating_expenses"


def test_a_second_cost_line_joins_the_bound_cost_of_sales_in_every_basis():
    # Delta Electronics (Thailand) 2025 sheet 281, the group's and the company's columns.
    doc, _ = _run("s5_delta_income_statement")
    assert _row(doc, "Cost of services").canonical_key == "is_pl__cost_of_sales"
    for col, printed in (("consolidated|current", "53606106526"),
                         ("standalone|current", "49963086966")):
        assert (_sum(doc, "sub__face_principal_revenue", col)
                + _sum(doc, "is_pl__cost_of_sales", col)) == Decimal(printed), col


def test_the_first_positive_row_is_the_revenue_where_no_revenue_row_is_bound():
    # Jeronimo Martins 2025 sheet 76: 'Sales and services rendered' 35,991 has no revenue alias.
    doc, _ = _run("s5_jm_income_statement")
    assert _row(doc, "Sales and services rendered").canonical_key == "sub__face_principal_revenue"
    # ...and the company (sheet 144): revenue and its cost, both unclaimed.
    doc, _ = _run("s5_jm_company_income_statement")
    assert _row(doc, "Services rendered").canonical_key == "sub__face_principal_revenue"
    assert _row(doc, "Costs of services rendered").canonical_key == "is_pl__cost_of_sales"
    # Rows below the gross profit stay operating items.
    assert _row(doc, "Administrative costs").canonical_key == "is_pl__other_operating_expenses"


def test_the_parts_of_the_revenue_are_not_counted_in_the_proof():
    # Nornickel 2025 sheet 138 (the income statement half of the spread): 'Metal sales' and 'Other
    # sales' are the parts of 'Total revenue'; the two costs are the cost of sales.
    doc, _ = _run("s5_nornickel_income_statement")
    assert _keys(doc, "Cost of metal sales") == ["is_pl__cost_of_sales"]
    assert _keys(doc, "Cost of other sales") == ["is_pl__cost_of_sales"]
    assert _row(doc, "Metal sales").canonical_key in (None, "") or \
        _row(doc, "Metal sales").canonical_key.startswith("engine_")


def test_no_row_moves_where_the_block_does_not_add_to_the_gross_profit():
    from app.stages.residual import _Cut, _Residual, _rows_above_a_bound_total

    doc, _ = _run("s5_mediatek_income_statement")
    ordered = sorted(doc.line_items, key=lambda r: r.ordinal)
    cost = _row(doc, "Operating costs")
    cost.canonical_key = "is_pl__other_operating_expenses"
    for ev in cost.values.values():
        ev.value = ev.value - 1            # one unit off: the block no longer proves itself
    main = _Residual(key="is_pl__other_operating_expenses", section="is_pl", token=None,
                     statement="profit_and_loss", rows=[cost])
    cut = _Cut(section="is_pl", before=("is_pl__gross_profit",), residual="is_pl__cost_of_sales",
               opening="sub__face_principal_revenue")
    moved = _rows_above_a_bound_total(ordered, [cut], {"is_pl": main},
                                      lambda li: "profit_and_loss", {}, type("C", (), {
                                          "log": staticmethod(lambda *_: None)})())
    assert moved == 0
    assert cost.canonical_key == "is_pl__other_operating_expenses"


# ── S5-02: an operating income line bound below the bound operating profit ──────────────────

def test_other_income_printed_below_the_operating_profit_is_non_operating():
    # MediaTek 2025 sheet 9: 'Other income' 5,944,689 after 'Operating income' 103,469,695.
    doc, _ = _run("s5_mediatek_income_statement")
    li = _row(doc, "Other income")
    assert li.canonical_key == "is_pl__other_non_operating_inc_exp"
    assert "residual_printed_below:is_pl__net_operating_profit" in li.confidence.flags
    # The rows above the operating profit add to it again (the printed figure is its check).
    above = sum((_sum(doc, k, "consolidated|current") for k in (
        "sub__face_principal_revenue", "is_pl__cost_of_sales",
        "is_pl__selling_and_marketing_expenses", "is_pl__general_and_admin_expenses",
        "is_pl__research_and_development", "is_pl__other_operating_expenses",
        "is_pl__other_operating_income")), Decimal(0))
    assert above == Decimal(103469695)


def test_other_income_printed_above_the_operating_profit_stays_operating():
    # Delta Electronics (Thailand) 2025 sheet 281 prints 'Other income' above 'Operating profit'.
    doc, _ = _run("s5_delta_income_statement")
    assert _row(doc, "Other income").canonical_key == "is_pl__other_operating_income"


# ── S5-09: the CAS OCI block, total printed on its heading ─────────────────────────────────────

def test_the_cas_oci_leaves_are_read_and_the_total_is_their_sum():
    # 688008 sheets 153-154: the leaves are an FVOCI change and the translation difference; the
    # owners' line and the two 1．/2． block lines are heading totals.
    doc, _ = _run("s5_688008_income_statement", "s5_688008_income_statement_continued")
    assert _row(doc, "（3）其他权益工具投资公允价值变动").canonical_key == \
        "is_oci__unreal_gain_loss_investments"
    assert _row(doc, "（6）外币财务报表折算差额").canonical_key == \
        "is_oci__other_equity_and_reserves_adj"
    for heading in ("1．不能重分类进损益的其他综合收益", "2．将重分类进损益的其他综合收益",
                    "（一）归属母公司所有者的其他综合收益的税后净额"):
        li = _row(doc, heading)
        assert not li.canonical_key or li.canonical_key.startswith("engine_"), heading
        assert _refused(li), heading
    parts = (_sum(doc, "is_oci__unreal_gain_loss_investments", "consolidated|current")
             + _sum(doc, "is_oci__other_equity_and_reserves_adj", "consolidated|current"))
    assert parts == Decimal("66341399.44")


def test_a_one_leaf_block_and_an_unprefixed_owners_line():
    # 000709 sheet 86: '归属母公司所有者的…' (no （一）), '（二）将重分类…', '6.外币财务报表折算差额'.
    doc, _ = _run("s5_000709_income_statement")
    assert _row(doc, "6.外币财务报表折算差额").canonical_key == "is_oci__other_equity_and_reserves_adj"
    assert _sum(doc, "is_oci__other_equity_and_reserves_adj", "consolidated|prior") == \
        Decimal("13228106.27")


def test_the_block_runs_on_to_the_next_page_and_the_company_block_too():
    # 300319 sheets 102-103 (the group) and 104 (the company, 五、 then 六、).
    doc, _ = _run("s5_300319_income_statement", "s5_300319_income_statement_continued")
    assert _row(doc, "3.其他权益工具投资公允价值变动").canonical_key == \
        "is_oci__unreal_gain_loss_investments"
    assert _row(doc, "6.外币财务报表折算差额").canonical_key == "is_oci__other_equity_and_reserves_adj"
    assert (_sum(doc, "is_oci__unreal_gain_loss_investments", "consolidated|current")
            + _sum(doc, "is_oci__other_equity_and_reserves_adj", "consolidated|current")) == \
        Decimal("-10758236.29")
    doc, _ = _run("s5_300319_company_income_statement")
    assert _sum(doc, "is_oci__unreal_gain_loss_investments", "standalone|prior") == \
        Decimal("-284303.92")


def test_the_attribution_lines_after_the_block_stay_refused():
    doc, _ = _run("s5_688008_income_statement", "s5_688008_income_statement_continued")
    for caption in ("（一）归属于母公司所有者的综合收益总额", "（二）归属于少数股东的综合收益总额"):
        li = _row(doc, caption)
        assert not li.canonical_key or li.canonical_key.startswith("engine_"), caption


def test_the_enumeration_levels():
    from app.stages.residual import _enum_level

    assert _enum_level("（一）归属母公司所有者的其他综合收益的税后净额") == 1
    assert _enum_level("1．不能重分类进损益的其他综合收益") == 2
    assert _enum_level("6.外币财务报表折算差额") == 2
    assert _enum_level("（3）其他权益工具投资公允价值变动") == 3
    assert _enum_level("归属母公司所有者的其他综合收益") == 0
    assert _enum_level("(I) Not to be reclassified subsequently to profit or loss") == 1


# ── S5-03: the section caption mapping read the row in ─────────────────────────────────────────

def test_a_row_read_in_a_liabilities_section_by_its_total_is_swept_there():
    # Press Metal 2025 sheet 312: the two 'Loans and borrowings' rows.
    doc, _ = _run("s5_pmetal_balance_sheet")
    assert _keys(doc, "Loans and borrowings") == ["bs_ncl__other_non_current_liabilities",
                                                  "bs_cl__other_current_liabilities"]


# ── S5-04: a cash flow banner naming no cash-flow section ──────────────────────────────────────

def test_a_figure_printing_sub_heading_is_no_equity_banner_on_a_cash_flow():
    # Repsol 2025 sheet 17: 'Proceeds from and (payments for) equity instruments:' 26 / (850).
    doc, _ = _run("s5_repsol_cash_flow")
    assert _row(doc, "Dividends paid to non-controlling interests").canonical_key == \
        "cf_financing__dvds_paid_minority_sholders"
    flows = sum((_sum(doc, k, "consolidated|current") for k in (
        "cf_financing__other_financing_cash_flows", "cf_financing__dvds_paid_minority_sholders",
        "cf_financing__interest_paid_fin")), Decimal(0))
    assert flows == Decimal(-864)


# ── S5-05: 'attributable to' and the owners' equity ────────────────────────────────────────────

def test_equity_attributable_to_non_controlling_interests_is_the_nci_line():
    doc, _ = _run("s5_ictsi_balance_sheet")
    assert _row(doc, "Equity Attributable to Non-controlling Interests").canonical_key == \
        "bs_equity__minority_interest_equity"
    doc, _ = _run("s5_orlen_balance_sheet")
    assert _row(doc, "Equity attributable to non-controlling interests").canonical_key == \
        "bs_equity__minority_interest_equity"
    # The owners' subtotal printed over its parts is refused as the subtotal it is.
    owners = _row(doc, "Equity attributable to owners of the parent")
    assert "residual_ineligible:section subtotal" in owners.confidence.flags


def test_the_owners_equity_printed_alone_is_swept_into_equity():
    # Ahold Delhaize 2025 sheet 213, straight under 'Equity and liabilities'.
    doc, _ = _run("s5_ahold_balance_sheet")
    li = _row(doc, "Equity attributable to common shareholders")
    assert li.canonical_key == "bs_equity__other_reserves"


def test_attributable_to_a_change_in_credit_risk_is_an_oci_item():
    # Turk Telekom 2025 sheet 6, the 2024 column.
    doc, _ = _run("s5_ttkom_oci")
    li = next(li for li in doc.line_items
              if (li.source_label or "").startswith("Change in fair value of financial liability"))
    assert li.canonical_key == "is_oci__other_equity_and_reserves_adj"
    assert _sum(doc, "is_oci__other_equity_and_reserves_adj", "consolidated|prior") == \
        Decimal(-5595351)


def test_an_attribution_that_names_its_owners_is_still_one():
    from app.stages.residual import _ATTRIBUTION

    for caption in ("Profit attributable to owners of the parent", "Attributable to:",
                    "Profit attributable to Equinor shareholders",
                    "Total comprehensive income attributable to non-controlling interests",
                    "归属母公司所有者的其他综合收益"):
        assert _ATTRIBUTION.search(caption), caption
    assert not _ATTRIBUTION.search("Change in fair value of financial liability attributable to "
                                   "change in credit risk of liability")
    # Review CR-3: the IFRS 9 own-credit-risk OCI line is commonly printed with the entity's
    # possessive, and a hedge's fair value 'attributable to interest rate risk'; neither names who
    # the money belongs to.
    for caption in (("Change in fair value of financial liabilities attributable to changes in the "
                     "Group's own credit risk"),
                    "Fair value changes attributable to the Company’s own credit risk",
                    "Fair value gain on hedges attributable to interest rate risk"):
        assert not _ATTRIBUTION.search(caption), caption
    assert _ATTRIBUTION.search("Profit attributable to Company's shareholders")


# ── S5-06: the profit that opens a separate OCI statement ─────────────────────────────────────

def test_the_restated_profit_is_not_an_oci_item():
    # Grupo Bimbo 2025 sheets 12-13.
    doc, _ = _run("s5_bimbo_income_statement", "s5_bimbo_oci")
    for li in _rows(doc, "Consolidated net profit $"):
        assert li.canonical_key != "is_oci__other_equity_and_reserves_adj", li.confidence.flags
    assert _sum(doc, "is_oci__other_equity_and_reserves_adj", "consolidated|current") == \
        Decimal(-11045)


# ── S5-07: income rows of an income-and-expense face ──────────────────────────────────────────

def test_income_rows_above_the_income_total_are_other_operating_income():
    # ICTSI 2025 sheet 96: printed unsigned, the costs below 'INCOME'.
    doc, _ = _run("s5_ictsi_income_statement")
    for caption in ("Foreign exchange gain", "Equity in net income of joint ventures"):
        assert _row(doc, caption).canonical_key == "is_pl__other_operating_income", caption
    assert _row(doc, "Foreign exchange loss").canonical_key == "is_pl__other_operating_expenses"


def test_the_schedule_iii_revenue_rows_leave_the_expense_line():
    # Asian Paints 2025-26 sheet 232 (the statement half of the spread): above 'Total Income (I)'.
    # Review P5: the revenue rows are revenue (Schedule III adds them into revenue from
    # operations), so they go to the face's revenue part, and Other Operating Income keeps the
    # printed 'Other Income' 723.80 / 572.61 alone.
    doc, _ = _run("s5_asianpaints_income_statement")
    for caption in ("Revenue from Sale of Products", "Revenue from Sale of Services",
                    "Other Operating Revenue"):
        assert _row(doc, caption).canonical_key == "sub__face_principal_revenue", caption
    assert _row(doc, "Other Expenses").canonical_key == "is_pl__other_operating_expenses"
    assert [str(v.value) for v in _row(doc, "Other Income").values.values()][:2] == \
        ["723.80", "572.61"]
    assert _keys(doc, "Other Income") == ["is_pl__other_operating_income"]


def test_an_expenses_subtotal_captioned_income_is_no_income_block():
    # Review R3. Petrobras 2025 sheet 3 totals its operating expenses as 'Income (expenses)'
    # -91,128: selling, G&A, exploration, R&D, other taxes, impairment losses and 'Other income and
    # expenses, net' add to it exactly. Read as an income block's total, it moved three cost rows
    # onto Other Operating Income. The captions are the ones the product reads off the two pages.
    from app.services.mapping import strip_face_numbering
    from app.stages.residual import _INCOME_BLOCK_TOTAL

    petrobras, _ = read("fix_br_petrobras_income_statement")
    asian_paints, _ = read("s5_asianpaints_income_statement")
    caption = next(li.source_label for li in petrobras if li.source_label == "Income (expenses)")
    assert not _INCOME_BLOCK_TOTAL.match(strip_face_numbering(caption))
    caption = next(li.source_label for li in asian_paints
                   if (li.source_label or "").startswith("Total Income"))
    assert _INCOME_BLOCK_TOTAL.match(strip_face_numbering(caption)), caption


# ── S5-08: a total-first balance sheet ────────────────────────────────────────────────────────

def test_a_total_printed_above_its_rows_places_them():
    # Turk Telekom 2025 sheets 2-3.
    doc, _ = _run("s5_ttkom_balance_sheet_assets", "s5_ttkom_balance_sheet_liabilities")
    assert _row(doc, "- Other current assets due from unrelated parties").canonical_key == \
        "bs_ca__other_current_assets"
    # fix-all r4 lane D: the held-for-sale assets are their own current-assets line now.
    assert _row(doc, "Non-current assets classified as held for sale").canonical_key == \
        "bs_ca__assets_related_to_disc_ops"
    assert _keys(doc, "Prepayments - Prepayments to unrelated parties") == [
        "bs_ca__other_current_assets", "bs_nca__other_non_current_assets"]
    assert _keys(doc, "- Trade payables to unrelated parties") == [
        "bs_cl__other_current_liabilities"]
    assert _keys(doc, "- Bank loans")[-1] == "bs_ncl__other_non_current_liabilities"
    assert _keys(doc, "- Bank loans")[0] == "bs_cl__other_current_liabilities"


def test_a_rolled_up_line_read_as_a_subtotal_does_not_end_the_block():
    # In the product run the reader gives 'Inventories' the subtotal role (the rulebook rolls its
    # stocks up into it); it is still a part of current assets, not the end of the block.
    from app.core.models.enums import LineRole

    items, pages = [], []
    for i, name in enumerate(("s5_ttkom_balance_sheet_assets", "s5_ttkom_balance_sheet_liabilities")):
        got, _ = read(name, page_index=i)
        for li in got:
            li.printed_in = PrintedIn.FACE
            if li.source_label == "Inventories":
                li.role = LineRole.SUBTOTAL
        items += got
        pages.append(face(fixture(name)["statement"], i))
    doc, _ = run(items, pages)
    assert _row(doc, "Non-current assets classified as held for sale").canonical_key == \
        "bs_ca__assets_related_to_disc_ops"


# ── S5-10: a section reached by position ends at an unbound printed total ──────────────────────

def test_no_row_below_an_unbound_total_is_swept_into_the_section_above_it():
    # Ecopetrol 2025 sheet 9 (Spanish). fix-all r4 lane C gave its captions and banners Spanish
    # spellings of the HK lines, so the totals now bind too; the rows the others line holds are
    # still only the non-current assets no line reads, every one printed above 'Total activos no
    # corrientes', and none of the liabilities or equity printed below it.
    doc, _ = _run("s5_ecopetrol_balance_sheet")
    swept = [li.source_label for li in doc.line_items
             if li.canonical_key == "bs_nca__other_non_current_assets"]
    assert swept == ["Cuentas comerciales y otras cuentas por cobrar", "Otros activos financieros",
                     "Recursos naturales y del medio ambiente",
                     "Activos por impuestos no corrientes", "Otros activos"]
    for caption in ("Préstamos y financiaciones", "Reservas", "Participación no controladora"):
        for li in _rows(doc, caption):
            assert li.canonical_key != "bs_nca__other_non_current_assets", caption
