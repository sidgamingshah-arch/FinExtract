"""Which face rows the residual sweep may take, and which are printed subtotals (fix-all stage S4).

Every page here is a real page of a reference filing, cut as the product's own word reader reads it
(tests/fixtures/b2/), and run through the shipped line-item set's mapping and residual stages:

* a row with a long caption is a row when it prints its figures in the statement's columns, also on
  a face that prints a third year or a convenience currency (BHP, Samsung); prose stays prose
  (AstraZeneca's signature sentence);
* a verb in a relative clause and the IAS 1 OCI block names do not make a caption a sentence (OMV
  Petrom, MediaTek);
* a printed subtotal with no 'Total' in its caption is refused beside its parts: within the filing's
  rounding (OMV), with a nil dash in a part (Repsol), over eight parts (Toyota), and as a total of
  headings that each carry their own parts (Repsol);
* an OCI block total of one row and the wrapped block names (Delta Electronics, LATAM);
* the printed parts of a claimed line, above it (BHP net finance costs) or below it (Dangote);
* 'therein:' memo rows (Siemens);
* discontinued operations (Siemens cash flow and income statement);
* the issued share capital whose caption carries a par value 'per share' (Astra).
"""
from __future__ import annotations

from app.core.models.enums import PrintedIn
from app.services.caption_shape import prose_reasons
from tests.b2_page import fixture, read, rows
from tests.face_row_harness import face, run


def _run(*names: str):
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


def _refused(li) -> list[str]:
    return [f for f in li.confidence.flags if f.startswith("residual_ineligible")]


def _figures(li) -> list[str]:
    return sorted(str(v.value) for v in li.values.values())


# ── S4-01: a row in the statement's columns is a row ────────────────────────────────────────────

def test_a_long_caption_on_a_three_year_face_is_swept_as_the_row_it_is():
    # BHP 2026 sheet 133 prints 2026 / 2025 / 2024. Refused as narrative rows, the impairment
    # add-back left operating cash flow at 19,372 against a printed 21,778.
    doc, _ = _run("s3_bhp_cash_flow")
    impairment = _row(doc, "Impairments of property, plant and equipment, financial assets and "
                           "intangibles net of reversals")
    assert impairment.canonical_key == "cf_oper_indirect__other_non_cash_adjs_oper"
    assert not _refused(impairment)
    for caption in (("Exploration and evaluation expenditure expensed and included in operating "
                     "cash flows"),
                    ("Proceeds from sale of subsidiaries, operations and joint operations, net of "
                     "their cash")):
        li = _row(doc, caption)
        assert li.canonical_key == "cf_investing__other_invest_cash_flows", caption
        assert not _refused(li), caption


def test_a_row_printing_a_convenience_translation_beside_its_figures_is_swept():
    # Samsung 2025 prints won and a dollar translation (current / prior / current_col2 / prior_col3).
    doc, _ = _run("samsung_2025_cash_flows")
    li = _row(doc, "Net decrease (increase) in short-term financial assets at fair value through "
                   "profit or loss")
    assert li.canonical_key == "cf_investing__other_invest_cash_flows"
    assert {"11163", "-9735"} <= set(_figures(li))


def test_a_sentence_printed_with_figures_is_still_refused():
    # AstraZeneca 2025 sheet 127: the approval sentence carries '10' and '2026' as figures.
    doc, _ = _run("s4_astrazeneca_balance_sheet")
    hits = [li for li in doc.line_items
            if (li.source_label or "").startswith("The Financial Statements from pages 125 to 196")]
    assert hits
    assert all("residual_ineligible:narrative row" in li.confidence.flags for li in hits)


def test_a_verb_in_a_relative_clause_or_an_ias1_block_name_is_not_a_sentence():
    captions = {r[0] for r in rows(read("s4_omvpetrom_oci")[0])} | {
        r[0] for r in rows(read("s4_mediatek_oci")[0])}
    hedges = ("Gains/(losses) on hedges that are subsequently transferred to the carrying amount of "
              "the hedged item")
    tax = "Income tax relating to those items not to be reclassified to profit or loss"
    assert hedges in captions and tax in captions
    assert prose_reasons(hedges) == []
    assert prose_reasons(tax) == []
    # ...and a clause that is a sentence still reads as one
    assert prose_reasons("Amounts which have been included in revenue during the year were "
                         "recognised on delivery") == ["finite_verb"]


def test_the_mediatek_oci_tax_line_is_swept_into_other_comprehensive_income():
    doc, _ = _run("s4_mediatek_oci")
    li = _row(doc, "Income tax relating to those items not to be reclassified to profit or loss")
    assert li.canonical_key == "is_oci__other_equity_and_reserves_adj"
    assert _figures(li) == ["-100732", "150917"]


# ── S4-02: printed subtotals without 'Total' in the caption ──────────────────────────────────────

def test_a_subtotal_one_off_by_the_filings_rounding_is_not_swept():
    # OMV 2025 sheet 375: 327 + 1,985 + 14,019 = 16,331 exactly; 327 + 1,986 + 15,554 = 17,867
    # against the 17,868 printed.
    doc, logs = _run("s4_omv_balance_sheet")
    li = _row(doc, "Equity of stockholders of the parent")
    assert "residual_ineligible:section subtotal" in li.confidence.flags
    assert any("subtotal_within_rounding('Equity of stockholders of the parent'" in line
               for line in logs)
    hybrid = _row(doc, "Hybrid capital")
    assert hybrid.canonical_key == "bs_equity__other_reserves"
    assert not any(li.canonical_key == "bs_equity__other_reserves"
                   for li in doc.line_items if li.source_label != "Hybrid capital")


def test_a_heading_whose_part_prints_a_nil_dash_is_its_parts_subtotal():
    # Repsol 2025 sheet 14: (97) / (1) over (94) / (1) and (3) / —.
    doc, _ = _run("s4_repsol_oci")
    heading = _row(doc, "Investments in joint ventures and associates:")
    assert "residual_ineligible:section subtotal" in heading.confidence.flags
    parts = [li for li in doc.line_items if li.source_label == "Amounts transferred to the income "
                                                                "statement"]
    assert any(_figures(li) == ["-3"] and li.canonical_key == "is_oci__other_equity_and_reserves_adj"
               for li in parts)


def test_a_subtotal_of_headings_that_carry_their_own_parts_is_not_swept():
    # Repsol 2025 sheet 14: 'OCI - ITEMS RECLASSIFIABLE' (2,361) / 605 adds the four headings.
    doc, _ = _run("s4_repsol_oci")
    li = _row(doc, "OTHER COMPREHENSIVE INCOME / (LOSS) – ITEMS RECLASSIFIABLE TO NET INCOME")
    assert "residual_ineligible:section subtotal" in li.confidence.flags


def test_a_heading_printed_over_two_parts_may_be_one_off_by_rounding():
    # OMV 2025 sheet 374: 'Currency translation differences' (1,180) / 510 over (1,196) / 550 and
    # 17 / (40) — (1,179) in 2025.
    from app.stages.residual import _sums_of_the_rows_below

    items, _ = read("s4_omv_oci")
    for i, li in enumerate(items):
        li.printed_in = PrintedIn.FACE
        li.ordinal = i
    found: dict = {}
    parents = _sums_of_the_rows_below(items, found=found)
    by_id = {li.id: li for li in items}
    heading = next(li for li in items if li.source_label == "Currency translation differences")
    assert heading.id in parents and found.get(heading.id) == 2
    assert [by_id[k].source_label for k in parents[heading.id]] == [
        "Gains (+)/losses (–) arising during the year",
        "Reclassification of gains (–)/losses (+) to the income statement"]


def test_a_heading_over_eight_parts_is_refused_and_its_parts_swept():
    # Toyota 20-F fiscal 2026 sheet 167.
    doc, _ = _run("s4_toyota_cash_flow")
    li = _row(doc, "Changes in operating assets and liabilities, and other")
    assert "residual_ineligible:section subtotal" in li.confidence.flags


def test_a_financing_heading_with_nil_dash_parts_is_not_counted_twice():
    # Repsol 2025 sheet 17: 26 / (850) over 1,492 / —, (758) / —, (727) / (1,135), 19 / 285.
    doc, _ = _run("s4_repsol_cash_flow")
    heading = _row(doc, "Proceeds from and (payments for) equity instruments:")
    assert "residual_ineligible:section subtotal" in heading.confidence.flags
    assert _row(doc, "Acquisition").canonical_key == "cf_financing__other_financing_cash_flows"


# ── S4-03: OCI block totals ──────────────────────────────────────────────────────────────────────

def test_a_wrapped_block_name_is_the_block_total_not_a_part():
    # Delta Electronics 2025 sheet 282.
    doc, _ = _run("s4_delta_oci")
    for caption in ("to profit or loss in subsequent periods",
                    "to profit or loss in subsequent periods - net of income tax"):
        li = _row(doc, caption)
        assert any(f.startswith("residual_ineligible:total caption") for f in li.confidence.flags), \
            caption
    oci = [li for li in doc.line_items if li.canonical_key == "is_oci__other_equity_and_reserves_adj"]
    assert sorted(str(v.value) for li in oci for v in li.values.values()
                  if v.basis.value == "consolidated" and v.period_label == "current") == [
        "-2235426284", "-55848690"]


def test_the_tax_of_a_block_printed_under_its_one_tax_row_is_its_total():
    # LATAM 2025 sheet 6: 662 / 909 printed twice, the tax row and the block's tax total.
    doc, _ = _run("s4_latam_oci")
    total = _row(doc, "Income tax relating to other comprehensive income that will not be "
                      "reclassified to income")
    assert "residual_ineligible:section subtotal" in total.confidence.flags
    part = _row(doc, "Income tax relating to new measurements on defined benefit plans")
    assert "residual_ineligible:section subtotal" not in part.confidence.flags
    # the translation block's total follows a part refused as a narrative row: it is not a repeat
    translation = _row(doc, "Other comprehensive income (loss), before taxes, currency translation "
                            "differences")
    assert "residual_ineligible:section subtotal" not in translation.confidence.flags


def test_the_sum_of_the_block_totals_before_tax_reads_as_an_oci_subtotal():
    from app.stages.residual import _OCI_SUBTOTAL_CAPTION

    captions = {r[0] for r in rows(read("s4_latam_oci")[0])}
    caption = "Other components of other comprehensive income (loss), before taxes"
    assert caption in captions
    assert _OCI_SUBTOTAL_CAPTION.search(caption)
    assert not _OCI_SUBTOTAL_CAPTION.search("Income (loss) on cash flow hedges before taxes")


# ── S4-04: the printed parts of a claimed line ───────────────────────────────────────────────────

def test_the_parts_printed_above_a_bound_net_finance_costs_are_not_swept():
    # BHP 2026 sheet 131: (2,059) + 604 = (1,455) 'Net finance costs'.
    doc, _ = _run("s3_bhp_income_statement")
    assert _row(doc, "Net finance costs").canonical_key == "is_pl__net_interest_income_expense"
    for caption in ("Financial expenses", "Financial income"):
        li = _row(doc, caption)
        assert not li.canonical_key, caption
        assert "residual_ineligible:of which breakdown" in li.confidence.flags, caption


def test_the_parts_printed_below_a_claimed_line_are_not_swept():
    # Dangote 2024 sheet 155, group and company columns (the company's 2023 prepayments a dash).
    doc, _ = _run("s4_dangote_cash_flow")
    assert _row(doc, "Acquisition of property, plant and equipment").canonical_key == \
        "cf_investing__purchase_ppe"
    for caption in ("Additions to property, plant and equipment",
                    "Change in non-current prepayments"):
        li = _row(doc, caption)
        assert "residual_ineligible:of which breakdown" in li.confidence.flags, caption


def test_rows_above_a_bound_margin_that_include_a_printed_subtotal_are_still_swept():
    # Lux Island Resorts 2025 sheet 62 (the income statement half): EBITDA 2,741,789 and
    # 'Depreciation and amortisation' (812,155) add to the bound 'Operating profit' 1,929,634; that is
    # the statement's arithmetic, and the depreciation stays a cost of the operating section.
    doc, _ = _run("s4_lux_income_statement")
    assert _row(doc, "Operating profit").canonical_key == "is_pl__net_operating_profit"
    da = _row(doc, "Depreciation and amortisation")
    assert da.canonical_key == "is_pl__other_operating_expenses"
    assert "residual_ineligible:of which breakdown" not in da.confidence.flags


def test_only_a_subtotal_that_adds_lines_lends_its_parts_the_of_which_refusal():
    # A margin is printed under the margin above it and the section's own lines, which add to it by
    # the statement's arithmetic: OMV 2025 sheet 373 ('Total revenues and other income' and seven
    # cost rows over 'Operating Result'), UCB 2025 sheet 190, Square Pharmaceuticals 2025 sheet 82.
    # Only a sum of lines (Net Interest Income(Expense)) is a line whose printed parts are refused.
    import json

    from app.config import get_settings
    from app.core.stage import PipelineContext
    from app.stages.residual import _sums_of_lines
    from tests.face_row_harness import TEMPLATES

    ctx = PipelineContext(raw_bytes=b"", settings=get_settings())
    ctx.template_def = json.loads((TEMPLATES / "output_csv_hk_v1_template.json").read_text())
    sums = _sums_of_lines(ctx)
    assert "is_pl__net_interest_income_expense" in sums
    assert "is_pl__net_operating_profit" not in sums and "is_pl__gross_profit" not in sums
    for name, captions in (
            ("s4_omv_income_statement", ("Purchases (net of inventory variation)",
                                         "Exploration expenses")),
            ("s4_ucb_income_statement", ("Restructuring expenses",)),
            ("s4_square_income_statement", ("Contribution to WPPF & WWF",))):
        doc, _ = _run(name)
        for caption in captions:
            li = _row(doc, caption)
            assert li.canonical_key and not li.canonical_key.startswith("engine_"), (name, caption)
            assert "residual_ineligible:of which breakdown" not in li.confidence.flags


# ── S4-05 / S4-06 / S4-07 ────────────────────────────────────────────────────────────────────────

def test_a_therein_memo_row_is_a_breakdown_of_the_row_above():
    doc, _ = _run("siemens_2025_income_statement")
    memo = _rows(doc, "therein: Income tax effects")
    assert len(memo) == 3
    assert all("residual_ineligible:of which breakdown" in li.confidence.flags for li in memo)


def test_the_discontinued_operations_share_of_an_activity_total_is_swept():
    doc, _ = _run("siemens_2025_cash_flows")
    investing = _row(doc, "Cash flows from investing activities – discontinued operations")
    assert investing.canonical_key == "cf_investing__other_invest_cash_flows"
    assert _figures(investing) == ["-144", "3216"]
    continuing = _row(doc, "Cash flows from investing activities – continuing operations")
    assert not continuing.canonical_key or continuing.canonical_key.startswith("engine_")
    assert _refused(continuing)


def test_income_from_discontinued_operations_binds_the_line_below_profit_after_tax():
    doc, _ = _run("siemens_2025_income_statement")
    li = _row(doc, "Income from discontinued operations, net of income taxes")
    assert li.canonical_key == "is_pl__extraordinary_income_exp"
    # the per-share figures of the same name are not money
    for eps in _rows(doc, "Income from discontinued operations"):
        assert eps.canonical_key != "is_pl__extraordinary_income_exp"


def test_issued_share_capital_with_a_par_value_per_share_in_its_caption_is_an_amount():
    # Astra 2025 sheet 427: 2,024 / 2,024 (Rp billion) under a glued authorised description.
    doc, _ = _run("s4_astra_equity")
    li = _row(doc, "- Authorised - shares with par value of Rp50 (full Rupiah) per share - Issued "
                   "and fully paid -")
    assert li.canonical_key and li.canonical_key.startswith("bs_equity__")
    assert _figures(li) == ["2024", "2024"]
    assert not _refused(li)


def test_a_long_caption_and_a_gain_on_the_sale_of_interests_are_operating_lines():
    # Pampa 2025 sheet 10 prints three years. 'Recovery of impairment (Impairment) of property, plant
    # and equipment, intangible assets and inventories' 15 / (34) / (39) was refused as a narrative
    # row, and 'Profit from sale/acquisition of companies´ interest' — / 34 / 9 by the veto for the
    # 'Profit from …' margins; both sit above 'Operating income' 503 / 440 and are its lines.
    doc, _ = _run("pampa_2025_comprehensive_income")
    for caption in (("Recovery of impairment (Impairment) of property, plant and equipment, "
                     "intangible assets and inventories"),
                    "Profit from sale/acquisition of companies´ interest"):
        li = _row(doc, caption)
        assert li.canonical_key == "is_pl__other_operating_expenses", (caption, li.confidence.flags)
    assert _row(doc, "Operating income").canonical_key == "is_pl__net_operating_profit"


def test_a_wrapped_block_name_glued_to_its_first_item_is_still_the_block_total():
    # ORLEN 2025 sheet 4: the reader glues the wrapped block name to the next caption, 'that will not
    # be reclassified subsequently to profit or loss fair value measurement of investment property'
    # (287) / (31). It is the block's total: 2,201 printed less the 2,488 of the other block.
    doc, _ = _run("s2_orlen_income_statement")
    for prefix in ("that will not be reclassified subsequently to profit or loss",
                   "that may be reclassified subsequently to profit or loss"):
        li = next(li for li in doc.line_items if (li.source_label or "").startswith(prefix))
        assert not li.canonical_key, prefix
        assert any(f.startswith("residual_ineligible:total caption") for f in li.confidence.flags), prefix
