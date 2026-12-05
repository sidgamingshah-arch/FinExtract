"""The 50-country set's misses (fix-all round 4, lane D).

Every page here is a real page of a filing in the 50-country set, cut as the product's own word reader
reads it (tests/fixtures/b2/*.json), and run through the shipped Hong Kong line-item set's mapping,
residual and normalising stages. Each test names the filing, the sheet and the printed figure.
"""
from __future__ import annotations

from decimal import Decimal

from tests.test_face_line_binding_and_sign_orientation import _run

NCI = "is_pl__minority_interests_pl"


def _bound(doc, key):
    return sorted((li for li in doc.line_items if li.canonical_key == key), key=lambda li: li.ordinal)


def _figures(li) -> list[Decimal]:
    return [ev.value for ev in li.values.values()]


# ── the non-controlling interests' share of the profit ───────────────────────────────────────────

def test_the_share_of_profit_is_read_whatever_its_caption_says_around_the_owners():
    # OMV 2025 (sheets 373-374): 'thereof attributable to hybrid capital owners' 60 / 64 and
    # 'thereof attributable to non-controlling interests' 443 / 571 under 'Net income for the year'
    # 1,520 / 2,024; the owners' 1,017 / 1,389 is the profit less both. The same captions under the
    # total comprehensive income (sheet 374) are its shares, not the profit's.
    doc, _ = _run("s4_omv_income_statement", "s4_omv_oci")
    rows = _bound(doc, NCI)
    assert [li.source_label for li in rows] == ["thereof attributable to hybrid capital owners",
                                                "thereof attributable to non-controlling interests"]
    assert [_figures(li) for li in rows] == [[Decimal(-60), Decimal(-64)],
                                             [Decimal(-443), Decimal(-571)]]


def test_a_profit_split_headed_net_income_is_the_profits():
    # MediaTek 2025 (sheet 9) heads the split 'Net income for the periods attributable to :' and
    # prints the total comprehensive income above it: 'Non-controlling interests' 798,320 / 754,045
    # is the profit's share, the 793,242 / 780,663 below the comprehensive income's.
    doc, _ = _run("s5_mediatek_income_statement")
    assert [_figures(li) for li in _bound(doc, NCI)] == [[Decimal(-798320), Decimal(-754045)]]


def test_the_variant_captions_of_the_share():
    # Nestle 2025 'of which attributable to non-controlling interests' 221 / 290; Lucky Cement 2026
    # (sheet 288) 'Non–controlling interest' printed with an en dash, 7,414,072 / 7,542,230.
    doc, _ = _run("s3_nestle_income_statement")
    assert [_figures(li) for li in _bound(doc, NCI)] == [[Decimal(-221), Decimal(-290)]]
    doc, _ = _run("s3_lucky_income_statement")
    assert [_figures(li) for li in _bound(doc, NCI)] == [[Decimal(-7414072), Decimal(-7542230)]]


def test_three_attributions_under_one_total_bind_the_first_only_on_the_hong_kong_set():
    # HCLTech 2025-26 (sheets 374-375) prints the profit's, the OCI's and the total comprehensive
    # income's attributions one after another (NCI 10, 4, 14). The Hong Kong set has no owners' line
    # of its own; the owners' caption opens each next attribution.
    doc, _ = _run("xr_hcltech_consolidated_income_statement_374",
                  "xr_hcltech_consolidated_income_statement_375")
    assert [_figures(li) for li in _bound(doc, NCI)] == [[Decimal(-10), Decimal(-9)]]


# ── a 2-up spread whose running head crosses the fold ────────────────────────────────────────────

def test_a_spread_is_cut_at_its_fold_under_a_running_head_across_it():
    from app.services import page_spread
    from tests.b2_page import words

    # Press Metal 2025 sheet 156 (the directors' report beside the statements of financial
    # position): the section navigation crosses the fold at the top of the sheet.
    assert abs(page_spread.gutter_x(words("d_pmetal_2025_sheet_156")) - 0.4975) < 0.01
    # A narrow gap between two columns of one table is still no fold (Atlas Copco 2025 sheet 106).
    assert abs(page_spread.gutter_x(words("s2_atlas_balance_sheet")) - 0.43) < 0.01


def test_the_folio_under_the_running_head_leaves_the_group_and_company_band_readable():
    from tests.b2_page import read

    # Press Metal 2025 sheet 156, right half: 'SECTION 6: FINANCIAL STATEMENTS 311' a line below
    # the navigation; 'Total assets' 19,185,412 / 16,634,211 (Group), 5,620,372 / 5,156,979 (Company).
    items, logs = read("d_pmetal_2025_financial_position_half", page_index=156)
    assert any("two_basis_header" in line for line in logs)
    total = next(li for li in items if li.source_label == "Total assets")
    got = sorted((ev.basis.value, ev.period_label, ev.value) for ev in total.values.values())
    assert got == [("consolidated", "current", Decimal(19185412)),
                   ("consolidated", "prior", Decimal(16634211)),
                   ("standalone", "current", Decimal(5620372)),
                   ("standalone", "prior", Decimal(5156979))]


def test_the_titles_second_line_is_no_oci_banner():
    from tests.b2_page import read

    # Press Metal 2025 sheet 157, left half: "Statements of Profit or Loss and / Other Comprehensive
    # Income" under the running header and its folio.
    items, _ = read("d_pmetal_2025_profit_or_loss_half", page_index=157)
    revenue = next(li for li in items if li.source_label == "Revenue")
    assert revenue.section_hint is None



# ── a cash-flow total captioned with its letter in the statement's arithmetic ───────────────────

def test_a_lettered_total_is_its_activitys_total():
    # HCLTech 2025-26 (sheet 378): 'Net cash flow from operating activities (A)' 19,975,
    # '... investing activities (B)', '... financing activities (C)'.
    doc, _ = _run("d_hcltech_2026_consolidated_cash_flow")
    for caption, key in (("Net cash flow from operating activities (A)",
                          "cf_oper_indirect__cash_flows_oper_activ_indirect"),
                         ("Net cash flow used in investing activities (B)",
                          "cf_investing__cash_flows_from_invest_activities"),
                         ("Net cash flow used in financing activities (C)",
                          "cf_financing__cash_flows_from_finance_activities")):
        assert [li.canonical_key for li in doc.line_items if li.source_label == caption] == [key]


def test_the_letter_is_not_part_of_the_name():
    from app.services.mapping import normalize_label

    assert normalize_label("Net decrease in cash and cash equivalents (A+B+C)") == \
        "net decrease in cash and cash equivalents"
    # A lower-case enumeration opening a caption is untouched.
    assert normalize_label("(a) Property, plant and equipment") == "a property plant and equipment"


# ── the tax charge captioned 'Income taxes and zakat' ─────────────────────────────────────────────

def test_income_taxes_and_zakat_is_the_tax_charge():
    # Saudi Aramco 2025 (sheet 12): 'Income taxes and zakat' (352,650) / (383,588).
    doc, _ = _run("d_aramco_2025_income_statement")
    assert [li.canonical_key for li in doc.line_items
            if li.source_label == "Income taxes and zakat"] == ["is_pl__total_income_tax"]


# ── the operating total captioned as cash available and retained ─────────────────────────────────

def test_cash_available_and_retained_from_operating_activities_is_the_operating_total():
    # Sasol 2026 company (sheet 121): 'Cash available and retained from operating activities'
    # closes the operating section below 'Cash (utilised)/generated by operating activities'.
    doc, _ = _run("d_sasol_2026_company_cash_flow")
    bound = [li.source_label for li in doc.line_items
             if li.canonical_key == "cf_oper_indirect__cash_flows_oper_activ_indirect"]
    assert bound == ["Cash available and retained from operating activities"]


# ── the share of results of equity-accounted investments ────────────────────────────────────────

def test_a_share_of_equity_accounted_results_is_a_part_of_the_profit():
    # Equinor 2025 (sheet 77): 'Net income/(loss) from equity accounted investments' 18 / 49 within
    # its revenues and other income; BHP 2026: 'Profit/(loss) from equity accounted investments,
    # related impairments and expenses' 574 / 153 above 'Profit from operations'.
    doc, _ = _run("d_equinor_2025_income_statement")
    li = next(r for r in doc.line_items
              if r.source_label == "Net income/(loss) from equity accounted investments")
    assert li.canonical_key == "is_pl__other_operating_income"
    doc, _ = _run("s3_bhp_income_statement")
    li = next(r for r in doc.line_items if (r.source_label or "").startswith(
        "Profit/(loss) from equity accounted investments"))
    assert li.canonical_key and not li.canonical_key.startswith("engine_")


# ── assets held for sale and the liabilities that go with them ──────────────────────────────────

def test_held_for_sale_rows_are_current_assets_and_a_part_of_other_current_liabilities():
    # OMV 2025 (sheet 375): 'Assets held for sale' 10,594 / 425 and 'Liabilities associated with
    # assets held for sale' 3,510 / 56, printed outside both section totals.
    doc, _ = _run("s4_omv_balance_sheet")
    keys = {li.source_label: li.canonical_key for li in doc.line_items}
    assert keys["Assets held for sale"] == "bs_ca__assets_related_to_disc_ops"
    assert keys["Liabilities associated with assets held for sale"] == \
        "sub__cl_liabilities_held_for_sale"


def test_the_held_for_sale_part_is_added_into_other_current_liabilities():
    from tests.face_row_harness import shipped

    part = next(d for d in shipped().items if d.key == "sub__cl_liabilities_held_for_sale")
    assert (part.parent, part.namespace, part.in_output) == (
        "bs_cl__other_current_liabilities", "internal", False)
    assert str(getattr(part.statement, "value", part.statement)) == "balance_sheet"
    assert list(part.section_scope) == ["bs_cl"]


# ── a statement title matched by its first line ─────────────────────────────────────────────────

def test_the_line_a_dangling_title_continues_on_is_no_oci_banner():
    from tests.b2_page import read

    # Astra International 2025 sheet 564 (parent entity): the classifier matched the title's first
    # line, "STATEMENTS OF PROFIT OR LOSS AND".
    items, _ = read("d_astra_2025_company_profit_or_loss", page_index=564)
    revenue = next(li for li in items if li.source_label == "Net revenue")
    assert revenue.section_hint is None


# ── the opening and closing cash of a fiscal year ───────────────────────────────────────────────

def test_cash_at_the_beginning_and_end_of_the_fiscal_year():
    # LVMH 2025 parent company (sheet 421): 'CASH AND CASH EQUIVALENTS AT BEGINNING OF FISCAL YEAR'
    # 29.6 / 28.0 and '... AT END OF FISCAL YEAR'.
    doc, _ = _run("d_lvmh_2025_company_cash_flow")
    keys = {li.source_label: li.canonical_key for li in doc.line_items}
    assert keys["CASH AND CASH EQUIVALENTS AT BEGINNING OF FISCAL YEAR"] == \
        "cf_financing__beg_of_period_cash_and_cash_equiv"
    assert keys["CASH AND CASH EQUIVALENTS AT END OF FISCAL YEAR"] == \
        "cf_financing__end_of_period_cash_and_cash_equiv"


# ── the equity's total captioned by the section's name, printed below its rows ──────────────────

def test_shareholders_equity_printed_below_its_rows_is_the_equitys_total():
    # Ahold Delhaize 2025 parent company (sheet 281): seven equity rows, then 'Shareholders’ equity'
    # 14,195 / 15,454 and the non-current liabilities after it. The equity rows were read in the
    # non-current liabilities the next printed total closes.
    doc, _ = _run("d_ahold_2025_company_balance_sheet")
    keys = {li.source_label: li.canonical_key for li in doc.line_items}
    assert keys["Shareholders’ equity"] == "bs_equity__total_equity_and_reserves"
    assert keys["Additional paid-in capital"] == "bs_equity__share_premium"
    assert keys["Accumulated surplus"].startswith("bs_equity__")


def test_shareholders_equity_alone_names_the_equity_section():
    from app.services.mapping import section_of_banner_only

    assert section_of_banner_only("Shareholders’ equity") == "equity"
    assert section_of_banner_only("Equity investments designated") is None


# ── a balance sheet that prints each section's total above its rows ─────────────────────────────

def test_a_total_printed_above_its_rows_opens_its_section_for_the_mapper():
    # Turk Telekom 2025 (sheets 2-3): 'Total current liabilities' and then its rows, no banner.
    # '- Lease liabilities' 36,896 / 96,898 and 2,613,540 / 1,987,961 and 'Employee benefit
    # obligations' 2,040,102 / 2,655,248 are current; the 2,809,079 under 'Total non-current
    # liabilities' is not.
    doc, _ = _run("s5_ttkom_balance_sheet_assets", "s5_ttkom_balance_sheet_liabilities")
    lease = [li.canonical_key for li in sorted(doc.line_items, key=lambda r: r.ordinal)
             if li.source_label == "- Lease liabilities"]
    assert lease == ["bs_cl__lease_liabilities_cp", "bs_cl__lease_liabilities_cp",
                     "bs_ncl__lease_liabilities_ltp"]
    assert next(li.canonical_key for li in doc.line_items
                if li.source_label == "Employee benefit obligations") == \
        "bs_cl__retirement_benefits_cp"


# ── a net cash-flow total printed as a heading is no section in force ───────────────────────────

def test_rows_after_a_net_total_heading_take_their_own_lines():
    # UCB 2025 (sheet 192, two tables side by side): 'Net cash flow used in (-)/generated by
    # operating activities:' heads its continuing / discontinued split; the investing rows below
    # print no banner. 'Acquisition of property, plant and equipment' (281) / (234), 'Proceeds from
    # borrowings' 0 / 77 and 'Interest paid' (128) / (160).
    doc, _ = _run("d_ucb_2025_cash_flows_left", "d_ucb_2025_cash_flows_right")
    keys = {li.source_label: li.canonical_key for li in doc.line_items}
    assert keys["Acquisition of property, plant and equipment"] == "cf_investing__purchase_ppe"
    assert keys["Proceeds from borrowings"] == "cf_financing__proceeds_non_cur_borrowings"
    assert keys["Interest paid"] == "cf_financing__interest_paid_fin"
