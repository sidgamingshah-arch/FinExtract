"""Captions each template's own line-item set reads (fix-all, cross-template config round).

The fix-all round grew the Hong Kong set's captions; each filing was then run on the template made
for its regime, and the same rows stayed unbound on ICON, Ind AS or US GAAP. Every page here is a
real page of a reference filing, cut as the product's own word reader reads it
(tests/fixtures/b2/*.json), and goes through that set's mapping and residual stages:

* ICON: the tax of earlier years, the inventory-change word orders, mining royalties, the
  exceptional items under their own Schedule III heading and the share of joint ventures and
  associates (JSW Steel, Chemplast Sanmar); a liability caption with a note reference that ends in
  a letter (IndiGo); non-current tax liabilities (HUL);
* Ind AS: the owners' total of other comprehensive income as the check of its items (Chemplast
  Sanmar), the opening cash printed as 'Balance at the beginning of the year' (Mukand), an
  inventory-change word order (JSW Steel);
* US GAAP: 'Product revenue, net' and a loss on extinguishment of debt (Madrigal), 'Sales, general
  and administrative' (NVIDIA).
"""
from __future__ import annotations

from decimal import Decimal

from tests.test_code_fixes_hold_on_every_template import _line, _run


def _key(doc, caption: str) -> str | None:
    return _line(doc, caption).canonical_key


def _figures(doc, caption: str) -> list[Decimal]:
    return [ev.value for ev in _line(doc, caption).values.values()]


# ── ICON ────────────────────────────────────────────────────────────────────────────────────────

def test_icon_reads_jsw_standalone_expenses_exceptional_items_and_earlier_years_tax():
    # JSW Steel 2024-25 sheet 218: these four rows reached no ICON line, so ICON's profit before tax
    # (a formula of its lines) was 17,907 / 20,416 against the printed 6,543 / 12,102, and its tax
    # 924 / 3,030 against 706 / 4,061.
    doc, _ = _run("icon", "fix_jsw_standalone_income_statement")
    assert _key(doc, "Changes in inventories of finished and semi-finished goods, work-in-progress "
                     "and stock-in-trade") == "pl_icon__changes_in_inventory"
    assert _key(doc, "Mining premium and royalties") == "pl_icon__other_manufacturing_expenses_others"
    # The face deducts it ('VII Profit before tax (V-VI)'); the line is a non-cash expense.
    assert _key(doc, "VI Exceptional items") == "pl_icon__non_operating_expense_non_cash_others"
    assert _key(doc, "Tax impact for earlier years") == "pl_icon__current_tax"


def test_icon_reads_jsw_consolidated_share_of_associates_as_added():
    # Sheet 276 prints 'V Profit before share of profit / (loss) ... 5,877', 'VI Share of profit /
    # (loss) from joint ventures and associates (net) (311)', 'VII ... (V+VI) 5,566': the share is
    # added as printed, so it reaches the non-cash income line, which the profit before tax adds.
    doc, _ = _run("icon", "fix_jsw_consolidated_income_statement")
    share = "VI Share of profit / (loss) from joint ventures and associates (net)"
    assert _key(doc, share) == "pl_icon__non_operating_income_non_cash_others"
    assert _figures(doc, share) == [Decimal("-311"), Decimal("-172")]
    assert _key(doc, "VIII Exceptional items") == "pl_icon__non_operating_expense_non_cash_others"
    assert _key(doc, "Tax impact of earlier years") == "pl_icon__current_tax"
    assert _key(doc, "Changes in inventories of finished goods and semi-finished goods, "
                     "work-in-progress and stock-in-trade") == "pl_icon__changes_in_inventory"


def test_icon_reads_chemplast_inventory_change_and_earlier_years():
    # Chemplast Sanmar 2024-25 sheet 220: the inventory change (165.54) / (8.49) was unbound on
    # ICON, and its consolidated profit before tax came out (334.61) against a printed (169.07).
    doc, _ = _run("icon", "s3_chemplast_profit_and_loss")
    assert _key(doc, "Changes in inventories of stock-in-trade finished goods and "
                     "work-in-progress") == "pl_icon__changes_in_inventory"
    assert _key(doc, "b) Earlier years") == "pl_icon__current_tax"


def test_icon_reads_a_liability_whose_note_reference_ends_in_a_letter():
    # IndiGo 2024-25 sheet 232 prints its note references after the caption ('17.b'), which
    # normalises to '17 b'. ICON's non-current liabilities came out 24,652 against 722,575.
    doc, _ = _run("icon", "xc_indigo_consolidated_balance_sheet")
    assert _key(doc, "(i) Lease liabilities 17.b") == "bs_icon__lease_liabilities"
    assert _key(doc, "(ii) Other financial liabilities 17.c") == "bs_icon__other_term_liabilities_non_debt"
    assert _key(doc, "d. Deferred incentives") == "bs_icon__other_term_liabilities_non_debt"


def test_icon_term_liabilities_hold_hul_non_current_tax_liabilities():
    # HUL 2024-25 sheet 143 (the liabilities half): 'Non-current tax liabilities (net)' 3,592 /
    # 4,231 was unbound, and ICON's term liabilities were 9,896 against the printed 13,488.
    doc, _ = _run("icon", "xc_hul_standalone_balance_sheet")
    assert _key(doc, "Non-current tax liabilities (net)") == "bs_icon__other_term_liabilities_non_debt"
    term = {"bs_icon__lease_liabilities", "bs_icon__other_term_liabilities_non_debt"}
    bound = [li for li in doc.line_items if li.canonical_key in term]
    current = sum(ev.value for li in bound for ev in li.values.values() if ev.period_label == "current")
    assert current == Decimal("13488")  # the printed 'Total - Non-current liabilities (B)'


# ── Ind AS ──────────────────────────────────────────────────────────────────────────────────────

def test_ind_as_reads_the_owners_total_of_other_comprehensive_income_as_its_check():
    # Chemplast Sanmar 2024-25 consolidated prints no non-controlling share, and its total is the
    # owners' 'Total other comprehensive income attributable to the owners of the parent' 478.21.
    # Refused as an attribution caption, the section had no closing total, its items were never
    # swept, and other comprehensive income was empty. The total stays the sum of its items.
    doc, _ = _run("indas", "s3_chemplast_profit_and_loss")
    total = "Total other comprehensive income attributable to the owners of the parent"
    assert _key(doc, total) == "is_oci__total_other_comprehensive_income"
    items = [li for li in doc.line_items
             if li.canonical_key == "is_oci__other_comprehensive_income_items"]
    current = sum(ev.value for li in items for ev in li.values.values() if ev.period_label == "current")
    assert current == Decimal("478.21")
    # The comprehensive-income attribution line is not taken for the total of the items.
    assert _key(doc, "Total comprehensive income attributable to owners of the parent") != \
        "is_oci__total_other_comprehensive_income"


def test_ind_as_reads_the_opening_cash_printed_as_the_balance_at_the_beginning():
    # Mukand 2024-25 standalone sheet 123: 'Add : Balance at the beginning of the year' 50.37 /
    # 36.58, the opening cash of its closing-cash formula.
    doc, _ = _run("indas", "xc_mukand_standalone_cash_flow_end")
    caption = "Add : Balance at the beginning of the year"
    assert _key(doc, caption) == "cf_financing__beg_of_period_cash_and_cash_equiv"
    assert _figures(doc, caption) == [Decimal("50.37"), Decimal("36.58")]


def test_ind_as_reads_jsw_consolidated_inventory_change():
    doc, _ = _run("indas", "fix_jsw_consolidated_income_statement")
    assert _key(doc, "Changes in inventories of finished goods and semi-finished goods, "
                     "work-in-progress and stock-in-trade") == "is_pl__changes_in_inventories"


# ── US GAAP ─────────────────────────────────────────────────────────────────────────────────────

def test_us_gaap_reads_madrigal_product_revenue_and_debt_extinguishment():
    # Madrigal 2025 sheet 6: no total revenue is printed, so revenue is the formula of its lines,
    # and 'Product revenue, net' 958,403 / 180,133 reached none of them.
    doc, _ = _run("usgaap", "xc_madrigal_operations")
    assert _key(doc, "Product revenue, net $") == "is_pl__net_sales"
    assert _key(doc, "Loss on extinguishment of debt") == "is_pl__other_income_expense"


def test_us_gaap_reads_nvidia_sales_general_and_administrative():
    doc, _ = _run("usgaap", "xc_nvidia_income_statement")
    assert _key(doc, "Sales, general and administrative") == \
        "is_pl__selling_general_and_administrative"
