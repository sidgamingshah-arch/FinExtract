"""Row reading: headings, figure tokens and section banners (fix-all stage S2).

Every page here is a real page of a reference filing, cut as the product's own word reader reads it
(tests/fixtures/b2/s2_*.json), or the rows the product read from one (s2_delta_*_rows.json):

* a figure-less heading, a column-label line or a blank statutory line is not glued onto the
  caption of the row below it (Novo Nordisk, Eni, Jerónimo Martins, MediaTek, Moutai, Sasol,
  Toyota);
* a caption wrapped around its own figures line, whose only "caption" is its note references,
  keeps its figures (Samsung);
* a caption learnt as page chrome drops a row only where a running header is printed (Orlen);
* a page cross-reference, a running header with its folio and a superscript footnote mark are not
  figures (Atlas Copco, Novo Nordisk, Petrobras);
* a row with a header phrase is no header line when it prints a signed or nil cell (Ahold
  Delhaize, Petrobras);
* figures grouped with '.' in a column grouped with ',' are thousands (Petrobras);
* a note table printed under a balance sheet is not read as its rows (CLP);
* an opening-balance column is not the prior period (Equinor);
* a total whose parts are all printed nil is 0 (Delta Electronics);
* a font whose codes are shifted by 29 is decoded (Mukand).
"""
from __future__ import annotations

import json
from pathlib import Path

from tests.b2_page import read, row, rows, words

FIXTURES = Path(__file__).parent / "fixtures" / "b2"


def _captions(items) -> list[str]:
    return [r[0] for r in rows(items)]


# ── a heading is not the first line of the caption under it ───────────────────────────────────

def test_a_statement_heading_is_not_glued_onto_the_first_caption():
    # Novo Nordisk 2025 p82 sets "Income statement" over "Net sales 309,064": read as one caption
    # it bound nothing and revenue and every P&L total below it went empty.
    items, _ = read("s2_novo_income_statement")
    assert row(items, "Net sales")[2][:2] == ["309064", "290403"]
    assert row(items, "Basic earnings per share (DKK)")[2][:2] == ["23.06", "22.67"]
    assert not any(c.startswith("Income statement") for c in _captions(items))


def test_the_statement_of_comprehensive_income_heading_is_no_caption_and_its_folio_no_figure():
    # The right half of the same page: "Statement of comprehensive income" over "Net profit", and the
    # running breadcrumb with the page number 83 on its line.
    items, logs = read("s2_novo_comprehensive_income", page_index=82)
    assert row(items, "Net profit")[2][:2] == ["102434", "100988"]
    assert not any(r[2] == ["83"] for r in rows(items))
    assert any("running_header_with_folio_dropped" in line for line in logs)


def test_a_line_of_column_labels_is_no_caption():
    # Eni 2025 p286: "(€ million) Note amount parties amount parties ..." over "Sales from operations".
    items, _ = read("s2_eni_income_statement")
    assert row(items, "Sales from operations")[2][:2] == ["82151", "88797"]


def test_a_heading_ending_on_changes_is_no_caption():
    # Jerónimo Martins 2025 p79: "Cash and cash equivalents changes" over the opening cash row.
    items, _ = read("s2_jeronimo_cash_flow")
    assert row(items, "Cash and cash equivalents at the beginning of the year")[2][:2] == [
        "1823", "1938"]


def test_an_oci_block_heading_with_its_note_references_is_no_caption():
    # MediaTek 2025 p9: "Other comprehensive income  4, 6(10), ..." and "Items that may not be
    # reclassified subsequently to profit or loss" over "Remeasurements of defined benefit plan".
    items, _ = read("s2_mediatek_income_statement")
    assert row(items, "Remeasurements of defined benefit plan")[2][:2] == ["1286", "84794"]
    assert row(items, "Basic Earnings Per Share (in New Taiwan Dollars)")[2][:2] == ["66.16", "66.92"]


def test_blank_statutory_lines_of_an_english_cas_face_are_lines_of_their_own():
    # Moutai 2025 p72 prints "Including: Data resources", "Contract assets", "Assets held for sale"
    # with no figures over "Non-current assets due within one year 26,871,114,612.71".
    items, _ = read("s2_moutai_balance_sheet")
    assert row(items, "Non-current assets due within one year")[2][:2] == [
        "26871114612.71", "1210959803.42"]
    assert row(items, "Notes receivable")[2][:1] == ["1984407967.50"]
    assert row(items, "Long-term equity investments")[2] == ["147181873.67"]


def test_a_title_case_wrap_whose_tail_is_one_word_still_joins():
    # Press Metal 2025 p319: "Proceeds from issuance of Islamic Medium-Term" / "Notes 1,500,000".
    items, _ = read("s2_pmetal_cash_flow")
    assert row(items, "Proceeds from issuance of Islamic Medium-Term Notes")[2] == ["1500000", "1500000"]
    assert "Notes" not in _captions(items)


def test_the_oci_section_heading_in_its_long_form_opens_the_section():
    # Sasol 2026 p25: "Other comprehensive (loss)/income, net of tax" over "Items that can be
    # subsequently reclassified to the income statement (2 325)".
    items, _ = read("s2_sasol_oci")
    _caption, section, values = row(
        items, "Items that can be subsequently reclassified to the income statement")
    assert values[:2] == ["-2325", "1592"]
    assert (section or "").startswith("Other comprehensive (loss)/income, net of tax")


def test_an_oci_block_heading_wrapped_over_two_lines_is_no_caption():
    # Toyota 2026 p164: "Items that will not be reclassified to" / "profit (loss)" over the FVOCI row.
    items, _ = read("s2_toyota_oci")
    assert row(items, "Exchange differences on translating foreign operations")[2] == [
        "1178875", "-827848", "946309"]
    assert row(items, "Remeasurements of defined benefit plans")[2][0] == "46328"


def test_the_heading_tests_keep_true_wraps():
    from app.services.row_reconstruct import _is_face_group_heading

    assert _is_face_group_heading("Cash and cash equivalents changes")
    assert _is_face_group_heading("Items that will not be reclassified to profit (loss)")
    assert _is_face_group_heading("Other comprehensive (loss)/income, net of tax")
    assert _is_face_group_heading("Continuing operations")
    # a caption in capitals that goes on, and an OCI heading cut mid-phrase
    assert not _is_face_group_heading("EFFECT OF EXCHANGE RATE CHANGES")
    assert not _is_face_group_heading("Items that will not be reclassified to profit or loss in")


# ── a caption wrapped around its own figures ──────────────────────────────────────────────────

def test_a_figures_line_whose_caption_is_only_its_note_references_takes_its_head_and_tail():
    # Samsung 2025 p5: "Short-term financial assets at fair value" / "4, 6, 29  25,715 ..." /
    # "through profit or loss".
    items, _ = read("s2_samsung_balance_sheet")
    assert row(items, "Short-term financial assets at fair value through profit or loss")[2][:2] == [
        "25715", "36877"]
    assert row(items, "Financial assets at fair value through other comprehensive income")[2][:2] == [
        "16295005", "10580932"]
    assert row(items, "Trade receivables")[2][:2] == ["51127642", "43623073"]
    assert "4," not in _captions(items)


# ── page chrome, folios and cross-references ──────────────────────────────────────────────────

def test_a_body_row_with_a_chrome_caption_keeps_its_figures():
    # Orlen 2025 learns 'revenue' as a head key from three notes pages; its income statement's
    # "Revenue 267,827 294,886" stands in the body of p4, not in the head band.
    from app.services.row_reconstruct import (
        _group_rows,
        _in_chrome_band,
        _is_noise_row,
        _line_tol,
    )

    ws = words("s2_orlen_income_statement")
    revenue = next(r for r in _group_rows(ws, _line_tol(ws))
                   if min(r, key=lambda w: w.bbox.x0).text == "Revenue")
    assert not _in_chrome_band(revenue)
    chrome = frozenset({"revenue"})
    assert not _is_noise_row("Revenue", [267827.0, 294886.0], page_chrome=chrome,
                             printed=["267,827", "294,886"], in_chrome_band=False)
    assert _is_noise_row("Revenue", [267827.0, 294886.0], page_chrome=chrome,
                         printed=["267,827", "294,886"], in_chrome_band=True)


def test_a_page_cross_reference_is_no_figure_and_a_heading_of_two_sides_no_section():
    # Atlas Copco 2025 p106: "ASSETS  EQUITY  Page 106" over two tables side by side.
    from app.services.mapping import section_of_banner

    items, _ = read("s2_atlas_balance_sheet")
    assert not any(r[2] == ["106"] for r in rows(items))
    assert row(items, "Total non-current assets")[2][:2] == ["115436", "113027"]
    assert section_of_banner("ASSETS EQUITY") is None
    assert section_of_banner("EQUITY") == "equity"


def test_comprehensive_financing_names_no_comprehensive_income_section():
    # Grupo Bimbo 2025 p12 heads its interest rows "Comprehensive financing cost:".
    from app.services.mapping import section_of_banner

    assert section_of_banner("Comprehensive financing cost:") is None
    assert section_of_banner("TOTAL COMPREHENSIVE") == "total_comprehensive_income_attributable_to"
    assert section_of_banner("Total comprehensive income attributable to:") == (
        "total_comprehensive_income_attributable_to")


# ── header phrases, footnote marks and dot-grouped figures ───────────────────────────────────

def test_a_row_with_a_header_phrase_and_signed_figures_is_a_row():
    # Ahold Delhaize 2025 p212: "Fair value result for the year (4) 5" and "— (27)".
    items, _ = read("s2_ahold_oci")
    fair_value = [r[2] for r in rows(items) if r[0] == "Fair value result for the year"]
    assert ["-27"] in fair_value and ["-4", "5"] in fair_value
    assert row(items, "Total other comprehensive income (loss)")[2] == ["-1511", "927"]


def test_petrobras_oci_block_reads_its_marks_its_nil_row_and_its_dot_grouped_column():
    # Petrobras 2025 p4: "investees (1)" is a footnote mark; "Reclassified to the statement of
    # income 8 - - -" is a row; the 2024 column prints '(85.507)', '51.481' beside '19,111'.
    items, logs = read("s2_petrobras_oci")
    assert row(items, "Other comprehensive income (loss)")[2] == ["-18885", "51481", "-18868", "51462"]
    assert ["8"] in [r[2] for r in rows(items) if r[0] == "Reclassified to the statement of income"]
    assert not any(r[2] == ["-1"] for r in rows(items))
    assert any("dot_grouped_figures_read_as_thousands" in line for line in logs)


# ── where a statement's rows end, and which column is prior ──────────────────────────────────

def test_a_note_table_under_a_balance_sheet_is_not_read_as_its_rows():
    # CLP 2025 p217 prints, under the company balance sheet, "The movement of retained profits is as
    # follows:" over the movement table.
    items, logs = read("s2_clp_company_balance_sheet")
    assert "Balance at 1 January" not in _captions(items)
    assert any("note_table_after_the_statement" in line for line in logs)


def test_an_opening_balance_column_is_not_the_prior_period():
    # Equinor 2025 p79 heads its balance sheet "At 31 December 2025 | At 31 December 2024 | At 1
    # January 2024".
    items, _ = read("s2_equinor_balance_sheet")
    hit = next(it for it in items if it.source_label == "Total current assets")
    by_label = {v.period_label: (str(v.period_end), str(v.value)) for v in hit.values.values()}
    assert by_label["prior"] == ("2024-12-31", "45967")
    assert by_label["current"] == ("2025-12-31", "38034")
    assert ("2024-01-01", "60990") in by_label.values()


# ── a total of nil parts ──────────────────────────────────────────────────────────────────────

def test_a_total_whose_parts_are_printed_nil_is_zero():
    # Delta Electronics 2025 p282 prints '-' against every OCI row of the company's 2024 column.
    from app.services.rollups import figures_as_shown

    root = Path(__file__).resolve().parents[1] / "app" / "sample" / "templates"
    template = json.loads((root / "output_csv_hk_v1_template.json").read_text())
    fx = json.loads((FIXTURES / "s2_delta_comprehensive_income_rows.json").read_text())
    key = "is_oci__total_other_comprehensive_income"
    assert figures_as_shown(template, fx["rows"], "standalone", "prior").get(key) == 0.0
    # a column that prints its parts keeps their sum
    assert figures_as_shown(template, fx["rows"], "standalone", "current").get(key) == -148146586.0


# ── a font whose codes are shifted by 29 ──────────────────────────────────────────────────────

def test_a_shifted_font_is_decoded():
    # Mukand 2024-25 sheet 177, as the page's spans read.
    from app.services.pdf_extract import is_shifted, unshifted

    assert is_shifted("3URSHUW\\\x0f\x033ODQW\x03DQG\x03(TXLSPHQW")
    assert unshifted("3URSHUW\\\x0f\x033ODQW\x03DQG\x03(TXLSPHQW") == "Property, Plant and Equipment"
    assert unshifted("\x03\x17\x18\x14\x11\x18\x1c") == " 451.59"
    assert unshifted("3UR\xbfW") == "Profit"
    assert not is_shifted("Property, Plant and Equipment")
    # Asian Paints 2025-26 p183 and JSW Steel 2024-25 p17: a stray control character in front of
    # real text, or after a space in a symbol font, is no shifted font.
    assert not is_shifted("\x07Total Outstanding dues of creditors other than Micro Enterprises  ")
    assert not is_shifted(" \x07")
    assert not is_shifted("\x07")


def test_a_shifted_font_is_known_page_by_page_and_font_by_font():
    # Mukand 2024-25 sheet 14: a one-word span in the shifted font is decoded because another span
    # of that font on the page shows the shift; the same word in another font is left as printed.
    from app.services.pdf_extract import unshift_spans

    spans = [{"font": "ArialMT", "text": "5HJLVWHUHG\x032I\xbfFH\x1d\x03%DMDM\x03%KDZDQ\x0f\x03"},
             {"font": "ArialMT", "text": "&DSLWDO"},
             {"font": "Arial-BoldMT", "text": "CAPITAL"}]
    assert unshift_spans(spans) == 2
    assert [s["text"] for s in spans] == ["Registered Office: Bajaj Bhawan, ", "Capital", "CAPITAL"]
    plain = [{"font": "BreuerText-Medium", "text": " \x07"}, {"font": "BreuerText-Medium", "text": "TOTAL"}]
    assert unshift_spans(plain) == 0 and plain[1]["text"] == "TOTAL"
