"""A ROW PRINTED AFTER ITS SECTION'S OWN TOTAL IS NOT IN THAT SECTION.

`stages.residual`: a row no line claims used to be placed by walking to its nearest bound
neighbour, and nothing stopped the walk at the section's own printed total. Now where a row was
printed decides: a row printed after the bound total that closes its section is not swept into
that section (`ResidualStage._closed_above`); on the balance sheet it goes to the other half of the
same side when exactly one is still open (`_sibling_sections`); in the cash flow, whose closing
cash adds opening cash and the exchange effect to the activity totals, it goes to review.

The run of rows that `_sums_of_the_rows_above` reads as a subtotal's parts stops at a section's
bound total, so a row that happens to equal the sum of rows across two sections is not refused.

Figures are copied from the pages cited (sheet = 0-based page index of the run).
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from tests.face_row_harness import face, row, run

CF, BS = "cash_flow", "balance_sheet"


def _sum(rows, key, period="current"):
    return sum((ev.value for li in rows if li.canonical_key == key
                for ev in li.values.values() if ev.period_label == period), Decimal(0))


def _cash_flow(spec, page, banners):
    rows, banner = [], None
    for i, (caption, current, prior) in enumerate(spec):
        banner = banners.get(i, banner)
        rows.append(row(caption, current, prior, page=page, section=banner))
    return rows


# CLP Holdings 2025, consolidated statement of cash flows (sheet 169, HK$ m).
CLP_CF = [
    ("Net cash inflow from operations", "26258", "25178"),
    ("Interest received", "197", "209"),
    ("Income tax paid", "-2077", "-2247"),
    ("Net cash inflow from operating activities", "24378", "23140"),
    ("Capital expenditure", "-15539", "-15076"),
    ("Capitalised interest and other finance costs paid", "-459", "-564"),
    ("Proceeds from disposal of fixed assets", "109", "45"),
    ("Additions of other intangible assets", "-756", "-663"),
    ("Acquisition of a subsidiary", None, "-3023"),
    ("Deconsolidation of subsidiaries", "170", None),
    ("Cash consideration", "188", None),
    ("Cash and cash equivalents disposed of", "-18", None),
    ("Increase in investments at fair value through profit or loss", "-130", "-14"),
    ("Proceeds from disposal of investment at fair value through other comprehensive income",
     None, "481"),
    ("Proceeds from disposal of investments at fair value through profit or loss", "13", "161"),
    ("Increase in other financial assets", "-4", None),
    ("Increase in investments in and loans to joint ventures", "-133", "-40"),
    ("Decrease in investments in and loans to joint ventures", "10", "29"),
    ("Dividends received from Joint ventures", "629", "770"),
    ("Associates", "1762", "1659"),
    ("Equity investments", None, "15"),
    ("Decrease in bank deposits with maturities of more than three months", None, "4"),
    ("Net cash outflow from investing activities", "-14328", "-16216"),
    ("Net cash inflow before financing activities", "10050", "6924"),
    ("Proceeds from long-term borrowings", "12508", "9817"),
    ("Repayment of long-term borrowings", "-10672", "-7131"),
    ("Redemption of perpetual capital securities", "-3933", None),
    ("Issue of perpetual capital securities", "3872", None),
    ("(Decrease) / increase in short-term borrowings", "-1768", "2269"),
    ("Payment of principal portion of lease liabilities", "-233", "-346"),
    ("Interest and other finance costs paid", "-1418", "-1765"),
    ("Settlement of derivative financial instruments", "-381", "-648"),
    ("Decrease in advances from other non-controlling interests", "-104", "-278"),
    ("Distributions paid to perpetual capital securities holders", "-159", "-139"),
    ("Dividends paid to shareholders", "-7958", "-7832"),
    ("Dividends paid to other non-controlling interests", "-975", "-987"),
    ("Net cash outflow from financing activities", "-11221", "-7040"),
    ("Net decrease in cash and cash equivalents", "-1171", "-116"),
    ("Cash and cash equivalents at beginning of year", "4976", "5182"),
    ("Effect of exchange rate changes", "100", "-90"),
    ("Cash and cash equivalents at end of year", "3905", "4976"),
]
CLP_BANNERS = {0: "Operating activities", 4: "Investing activities", 24: "Financing activities"}


def test_clp_rows_after_the_financing_total_are_not_other_financing():
    """CLP 2025 sheet 169: 'Effect of exchange rate changes' 100 / (90) is printed after 'Net cash
    outflow from financing activities' (11,221) / (7,040). It was swept into Other financing, which
    then computed (11,121) / (7,130). It now binds the exchange line, and no row printed after the
    bound financing total is on Other financing."""
    rows = _cash_flow(CLP_CF, 169, CLP_BANNERS)
    run(rows, [face(CF, 169)])
    by = {li.source_label: li for li in rows}
    assert by["Effect of exchange rate changes"].canonical_key == \
        "cf_financing__net_foreign_exchange_difference"
    end = [li.source_label for li in rows].index("Net cash outflow from financing activities")
    assert by["Net cash outflow from financing activities"].canonical_key == \
        "cf_financing__cash_flows_from_finance_activities"
    for li in rows[end + 1:]:
        assert li.canonical_key != "cf_financing__other_financing_cash_flows", li.source_label
    # The financing section's parts add to the printed total: the formula shows what it prints.
    parts = [li for li in rows[24:end] if (li.canonical_key or "").startswith("cf_financing__")]
    assert sum((ev.value for li in parts for ev in li.values.values()
                if ev.period_label == "current"), Decimal(0)) == Decimal("-11221")


def test_clp_a_parent_printed_above_its_two_parts_is_not_added_beside_them():
    """CLP 2025 sheet 169: 'Deconsolidation of subsidiaries' 170 is printed over 'Cash
    consideration' 188 and 'Cash and cash equivalents disposed of' (18). Swept with its parts it
    counted 170 twice; the parent is refused as their subtotal and investing adds to (14,328)."""
    rows = _cash_flow(CLP_CF, 169, CLP_BANNERS)
    run(rows, [face(CF, 169)])
    by = {li.source_label: li for li in rows}
    parent = by["Deconsolidation of subsidiaries"]
    assert parent.canonical_key is None
    assert "residual_ineligible:section subtotal" in parent.confidence.flags
    assert by["Cash consideration"].canonical_key == "cf_investing__other_invest_cash_flows"
    investing = [li for li in rows[4:22] if (li.canonical_key or "").startswith("cf_investing__")]
    assert sum((ev.value for li in investing for ev in li.values.values()
                if ev.period_label == "current"), Decimal(0)) == Decimal("-14328")


# ICL Group 2025, consolidated statement of cash flows (sheet 348, US$ m; three years printed).
ICL_CF = [
    ("Net income", "280", "464"),
    ("Depreciation and amortization", "615", "596"),
    ("Fixed assets impairment", "111", "14"),
    ("Exchange rate, interest and derivative, net", "59", "152"),
    ("Tax expenses", "161", "172"),
    ("Change in provisions", "26", "-50"),
    ("Other", "18", "13"),
    ("Change in inventories", "-210", "-7"),
    ("Change in trade receivables", "-11", "26"),
    ("Change in trade payables", "100", "104"),
    ("Change in other receivables", "-22", "39"),
    ("Change in other payables", "80", "43"),
    ("Net change in operating assets and liabilities", "-63", "205"),
    ("Income taxes paid, net of refund", "-151", "-98"),
    ("Net cash provided by operating activities", "1056", "1468"),
    ("Proceeds (payments) from deposits, net", "-86", "56"),
    ("Purchases of property, plant and equipment and intangible assets", "-824", "-713"),
    ("Proceeds from divestiture of assets and businesses, net of transaction expenses", "1", "19"),
    ("Payments from settlement of derivatives, net", "-9", None),
    ("Interest received", "15", "17"),
    ("Business combinations", "-12", "-74"),
    ("Other", None, "1"),
    ("Net cash used in investing activities", "-915", "-694"),
    ("Dividends paid to the Company's shareholders", "-224", "-251"),
    ("Receipts of long-term debt", "1666", "889"),
    ("Repayments of long-term debt", "-1599", "-1302"),
    ("Receipts (repayments) of short-term debt, net", "146", "-1"),
    ("Interest paid", "-117", "-122"),
    ("Receipts (payments) from transactions in derivatives", "-3", "-2"),
    ("Dividend paid to the non-controlling interests", "-64", "-57"),
    ("Net cash used in financing activities", "-195", "-846"),
    ("Net change in cash and cash equivalents", "-54", "-72"),
    ("Cash and cash equivalents as of the beginning of the year", "327", "420"),
    ("Net effect of currency translation on cash and cash equivalents", "18", "-21"),
    ("Cash and cash equivalents as of the end of the year", "291", "327"),
]
ICL_BANNERS = {0: "Cash flows from operating activities", 15: "Cash flows from investing activities",
               23: "Cash flows from financing activities"}


def test_icl_a_row_is_not_a_subtotal_of_rows_across_the_operating_total():
    """ICL 2025 sheet 348: from 'Change in other receivables' (22) down across 'Net cash provided
    by operating activities' 1,056 to 'Proceeds from divestiture' 1 the rows add by chance to (9),
    the figure of 'Payments from settlement of derivatives, net'. Read as their subtotal the row
    was left out of investing: (906) against (915) printed. The run stops at the bound operating
    total; the row is an investing row and investing adds to (915)."""
    rows = _cash_flow(ICL_CF, 348, ICL_BANNERS)
    run(rows, [face(CF, 348)])
    by = {li.source_label: li for li in rows}
    deriv = by["Payments from settlement of derivatives, net"]
    assert "residual_ineligible:section subtotal" not in deriv.confidence.flags
    assert (deriv.canonical_key or "").startswith("cf_investing__"), deriv.canonical_key
    investing = [li for li in rows[15:22] if (li.canonical_key or "").startswith("cf_investing__")]
    assert sum((ev.value for li in investing for ev in li.values.values()
                if ev.period_label == "current"), Decimal(0)) == Decimal("-915")
    # The operating section's own subtotal of its working-capital rows is still a subtotal.
    assert by["Net change in operating assets and liabilities"].canonical_key is None


def test_icl_the_rows_after_the_financing_total_are_not_other_financing():
    """ICL 2025 sheet 348: the net change, the opening cash and the exchange effect are printed
    after 'Net cash used in financing activities'. The net change and the closing cash had been
    swept into Other financing (369 / (192) against (195) / (846) printed)."""
    rows = _cash_flow(ICL_CF, 348, ICL_BANNERS)
    run(rows, [face(CF, 348)])
    end = [li.source_label for li in rows].index("Net cash used in financing activities")
    for li in rows[end + 1:]:
        assert li.canonical_key != "cf_financing__other_financing_cash_flows", li.source_label
    by = {li.source_label: li for li in rows}
    assert by["Net effect of currency translation on cash and cash equivalents"].canonical_key == \
        "cf_financing__net_foreign_exchange_difference"
    assert by["Net change in cash and cash equivalents"].canonical_key is None


def test_ryanair_memo_rows_after_the_closing_cash_are_on_no_cash_flow_line():
    """Ryanair 2026 sheet 276 (EUR m): 'Interest income received' 81.0 and 'Interest expense
    paid' (51.0) are a memo printed after 'Cash and cash equivalents at end of year'. They had been
    swept into Other financing. The cash flow's sections are not halves of one side, so a row past
    the financing total goes to review."""
    spec = [
        ("Capital expenditure - purchase of property, plant and equipment", "-1892.4", "-1552.5"),
        ("(Increase)/decrease in financial assets: cash > 3 months", "-712.3", "137.7"),
        ("(Increase)/decrease in restricted cash", "-8.1", "-16.7"),
        ("Net cash (used in) investing activities", "-2612.8", "-1431.5"),
        ("Proceeds from shares issued", "3.2", "4.9"),
        ("Share buyback", "-536.5", "-1477.8"),
        ("Dividends paid", "-443.3", "-437.7"),
        ("Repayments of borrowings", "-1190.0", "-50.0"),
        ("Lease liabilities paid", "-34.1", "-36.4"),
        ("Net cash (used in) financing activities", "-2200.7", "-1997.0"),
        ("(Decrease)/increase in cash and cash equivalents", "-1118.6", "-12.8"),
        ("Net foreign exchange differences", "-11.3", "0.7"),
        ("Cash and cash equivalents at beginning of year", "3863.3", "3875.4"),
        ("Cash and cash equivalents at end of year", "2733.4", "3863.3"),
        ("Interest income received", "81.0", "112.9"),
        ("Interest expense paid", "-51.0", "-55.4"),
    ]
    rows = _cash_flow(spec, 276, {0: "Investing activities", 4: "Financing activities"})
    run(rows, [face(CF, 276)])
    by = {li.source_label: li for li in rows}
    assert by["Cash and cash equivalents at end of year"].canonical_key == \
        "cf_financing__end_of_period_cash_and_cash_equiv"
    for caption in ("Interest income received", "Interest expense paid"):
        assert by[caption].canonical_key != "cf_financing__other_financing_cash_flows", caption


def test_nvidia_rows_after_total_current_assets_go_to_the_other_half():
    """NVIDIA 2026 sheet 140 (US$ m) prints no 'Total non-current assets': the long-lived assets
    follow 'Total current assets' 125,605 / 80,126 under the carried 'Current assets' banner. Two
    of them were swept into Other current assets (138,855 / 88,202 computed). A row printed after
    the bound current-assets total goes to the other half of the assets side, the only one open."""
    spec = [
        ("Cash and cash equivalents", "10605", "8589"),
        ("Marketable securities", "51951", "34621"),
        ("Accounts receivable, net", "38466", "23065"),
        ("Inventories", "21403", "10080"),
        ("Prepaid expenses and other current assets", "3180", "3771"),
        ("Total current assets", "125605", "80126"),
        ("Property and equipment, net", "10383", "6283"),
        ("Operating lease assets", "2867", "1793"),
        ("Goodwill", "20832", "5188"),
        ("Intangible assets, net", "3306", "807"),
        ("Deferred income tax assets", "13258", "10979"),
        ("Non-marketable equity securities", "22251", "3387"),
        ("Other assets", "8301", "3038"),
        ("Total assets", "206803", "111601"),
    ]
    rows = [row(c, a, b, page=140, section="Current assets") for c, a, b in spec]
    run(rows, [face(BS, 140)])
    assert rows[5].canonical_key == "bs_ca__total_current_assets"
    current = [li for li in rows[:5] if (li.canonical_key or "").startswith("bs_ca__")]
    assert sum((ev.value for li in current for ev in li.values.values()
                if ev.period_label == "current"), Decimal(0)) == Decimal("125605")
    for li in rows[6:13]:
        assert not (li.canonical_key or "").startswith("bs_ca__"), (li.source_label,
                                                                    li.canonical_key)


# --- the exchange line knows the common wordings -----------------------------------------------

@pytest.mark.parametrize("caption", [
    "Effect of exchange rate changes",                                   # CLP sheet 169
    "Effect of movements in exchange rates on cash held",                # Edita sheet 86
    "IV. EFFECT OF EXCHANGE RATE CHANGES",                               # LVMH sheet 341
    "Effects of exchange rate changes",                                  # Dangote sheet 155
    "Net effect of currency translation on cash and cash equivalents",   # ICL sheet 348
    "Effect of exchange rate changes on cash and cash equivalents",
    # Found measuring this stage: once a row printed after the financing total no longer falls into
    # Other financing, these wordings must bind the exchange line or the closing cash loses them.
    "Exchange gains/(losses) on cash and cash equivalents",              # Novo Nordisk sheet 83
    "Exchange rate effects",                                             # AstraZeneca sheet 129
    "Currency retranslations",                                           # Nestle sheet 9
    "Net effect of currency translation and allowances in cash",         # CEZ sheet 168
    "Foreign currency translation effects",                              # Equinor sheet 81
])
def test_the_exchange_effect_on_cash_binds_its_line(caption):
    rows = [row("Net cash used in financing activities", "-195", "-846", page=1,
                section="Financing activities"),
            row("Net change in cash and cash equivalents", "-54", "-72", page=1),
            row("Cash and cash equivalents at beginning of year", "327", "420", page=1),
            row(caption, "18", "-21", page=1),
            row("Cash and cash equivalents at end of year", "291", "327", page=1)]
    run(rows, [face(CF, 1)])
    assert rows[3].canonical_key == "cf_financing__net_foreign_exchange_difference", caption


@pytest.mark.parametrize("caption", ["Exchange gains", "Exchange (gains)/losses"])
def test_an_exchange_adjustment_is_not_the_exchange_effect_on_cash(caption):
    """An indirect cash flow adjusts profit for exchange gains; that is no effect on cash."""
    rows = [row("Net cash used in financing activities", "-195", "-846", page=1),
            row(caption, "18", "-21", page=1),
            row("Cash and cash equivalents at end of year", "291", "327", page=1)]
    run(rows, [face(CF, 1)])
    assert rows[1].canonical_key != "cf_financing__net_foreign_exchange_difference"


def test_an_oci_translation_row_is_not_the_cash_flow_exchange_line():
    rows = [row("Profit for the year", "100", "90", page=1),
            row("Exchange differences on translating foreign operations", "-12", "4", page=1),
            row("Total comprehensive income for the year", "88", "94", page=1)]
    run(rows, [face("profit_and_loss", 1)])
    assert rows[1].canonical_key != "cf_financing__net_foreign_exchange_difference"


@pytest.mark.parametrize("caption", [
    "Cash flows from operating activities – continuing operations",
    "Cash flow from investment activities",
    "Net change in cash",
    "(Decrease) Increase in cash and cash equivalents",
    "Equity and non-current liabilities",
    "Current and non-current liabilities",
])
def test_the_total_wordings_the_corpus_prints_read_as_totals(caption):
    from app.stages.residual import _reads_as_total

    assert _reads_as_total(caption) is not None, caption


def test_an_ordinary_cash_flow_caption_is_not_a_total():
    from app.stages.residual import _reads_as_total

    for caption in ("Interest received", "Dividends paid to shareholders",
                    "Proceeds from disposal of fixed assets"):
        assert _reads_as_total(caption) is None, caption


def test_turk_telekom_section_totals_printed_above_their_rows_close_nothing():
    """Turk Telekom 2025 sheet 2 (TRY '000) prints each section's total ABOVE its rows: 'Total
    current assets' 115,153,435 is the first figured row and 'Total non-current assets' 311,505,169
    heads the non-current rows. Read as closing totals they left machinery, licences and the
    deferred tax asset unplaced (total assets 229,781,000-odd against 426,658,604 printed). A
    printing whose first figured row is a section's total is read by its banners."""
    spec = [
        ("Total current assets", "115153435", "77843165", "Current assets"),
        ("Cash and cash equivalents", "66941659", "9859133", "Current assets"),
        ("- Trade receivables due from unrelated parties", "31151701", "27114780",
         "Current assets"),
        ("Inventories", "1832569", "3595589", "Current assets"),
        ("Total non-current assets", "311505169", "275902380", "Non-current assets"),
        ("- Machinery and equipments", "89556551", "76764959", "Non-current assets"),
        ("- Licences", "15519985", "17052584", "Non-current assets"),
        ("Deferred tax asset", "1182715", "3971968", "Non-current assets"),
        ("TOTAL ASSETS", "426658604", "353745545", None),
    ]
    rows = [row(c, a, b, page=2, section=s) for c, a, b, s in spec]
    run(rows, [face(BS, 2)])
    by = {li.source_label: li for li in rows}
    for caption in ("- Machinery and equipments", "- Licences", "Deferred tax asset"):
        assert (by[caption].canonical_key or "").startswith("bs_nca__"), \
            (caption, by[caption].canonical_key)
