"""THE NOTE COLUMN AND THE PERIOD HEADINGS OF A FACE ARE READ AS THE PAGE PRINTS THEM.

NEW FILE -> backend/tests/test_note_columns_and_period_headings_are_read_as_printed.py (50-country test,
lane B1)

Real pages of the 50-country test, read by `row_reconstruct.build_line_items` from word fixtures
(tests/fixtures/b1, the words `pdf_extract._native_words` gives for the page):

* a Notes column found from references that are not bare numbers — sectioned ("11.1", "19.1.1"),
  bracketed ("(6)") — and headed in another language ("Nota");
* the NOTE CELL taken out of the caption by where it stands: "24‑25", "30.2.1", "4, 5, 6(23), 7";
* a bracketed aside that cites several notes, "(Notes 1, 5 and 24)";
* a column headed "%" or "of which …" dropped as no period's;
* a small first-year figure on a page with no note column kept as the figure it is;
* the period headings read from the words over the figures, not from the title's date line.
"""
from __future__ import annotations

from tests.b1_page import read, row, rows


def _values(r):
    return r[2]


def test_a_column_of_sectioned_references_is_the_note_column():
    """Pampa Energía 2025, balance sheet (sheet 12, printed page 8): "Property, plant and equipment
    11.1  3,303  2,607" under "Note | 12.31.2025 | 12.31.2024". No reference is a bare number, so no
    note column was found and 11.1 was the 2025 figure; the printed 2025 figures moved to 2024."""
    items, logs = read("pampa_2025_financial_position")
    assert _values(row(items, "Property, plant and equipment")) == ["3303", "2607"]
    assert _values(row(items, "Right-of-use assets")) == ["36", "11"]          # "19.1.1" is the note
    assert _values(row(items, "Total assets")) == ["6594", "6345"]
    ppe = next(it for it in items if it.source_label == "Property, plant and equipment")
    assert [str(n) for n in ppe.note_refs[0].numbers] == ["11.1"]


def test_the_period_headings_over_the_figures_win_over_the_title_date_line():
    """…and the same page heads its columns "12.31.2025 | 12.31.2024" under the title's "As of
    December 31, 2025 and 2024": the headings over the figures are the periods (month-day-year)."""
    items, logs = read("pampa_2025_financial_position")
    assert any("period_headings_over_the_figures=12.31.2025|12.31.2024" in line for line in logs)
    ppe = next(it for it in items if it.source_label == "Property, plant and equipment")
    shown = {v.period_label: v.period_display for v in ppe.values.values()}
    assert shown == {"current": "12.31.2025", "prior": "12.31.2024"}


def test_bracketed_note_references_and_of_which_columns():
    """Eni 2025, balance sheet (sheet 285, printed page 284): "Cash and cash equivalents  (6)  8,100
    8,183" under "Note | Total amount | of which with related parties" for each year. The "(6)" was
    a negative current-year figure, and the "of which" columns were read as periods by position."""
    items, _ = read("eni_2025_financial_position")
    assert _values(row(items, "Cash and cash equivalents")) == ["8100", "8183"]
    assert _values(row(items, "Current assets")) == ["40862", "43582"]
    assert _values(row(items, "Trade and other receivables")) == ["12436", "16901"]


def test_a_note_range_leaves_the_caption():
    """LVMH 2025, income statement (sheet 337, printed page 336): "Revenue  24‑25  80,807 84,683
    86,153" — the range (a non-breaking hyphen) kept the caption from its alias."""
    items, _ = read("lvmh_2025_income_statement")
    assert _values(row(items, "Revenue")) == ["80807", "84683", "86153"]
    assert _values(row(items, "Profit from recurring operations")) == ["17755", "19571", "22802"]


def test_a_three_level_note_leaves_the_caption():
    """Thai Union / Delta 2025, income statement (sheet 281): "Selling and distribution expenses
    30.2.1"."""
    items, _ = read("thai_union_2025_income_statement")
    assert row(items, "Selling and distribution expenses")
    assert row(items, "Research and development expenses")


def test_a_list_of_references_and_a_percent_column():
    """MediaTek 2025, statement of comprehensive income (sheet 9, printed page 10): "Net sales 4, 5,
    6(23), 7  $ 595,965,682  100  $ 530,585,886  100" under "Notes | 2025 | % | 2024 | %". The list
    stayed in the caption, and the "%" columns made every 2024 figure a percentage."""
    items, _ = read("mediatek_2025_comprehensive_income")
    assert _values(row(items, "Net sales")) == ["595965682", "530585886"]
    assert _values(row(items, "Operating costs")) == ["-312885741", "-267200185"]
    assert _values(row(items, "Net income")) == ["106117575", "107140623"]


def test_a_bracketed_aside_citing_several_notes_is_the_note():
    """ICTSI 2025, balance sheet (sheet 95): "Intangibles (Notes 1, 5 and 24) US$2,389,063,462 …".
    The closing "24)" parsed as a figure and the caption was left open."""
    items, _ = read("ictsi_2025_balance_sheet")
    caps = [r[0] for r in rows(items)]
    assert "Intangibles" in caps and "Property and equipment" in caps
    assert not any(c.endswith(("and", "(Notes 1, 5 and")) for c in caps)


def test_a_small_first_figure_on_a_page_with_no_note_column_is_a_figure():
    """Equinor 2025, statement of comprehensive income (sheet 78): "Share of OCI from equity
    accounted investments  51  (42)  (113)". No row cites a note; 51 was read as note 51."""
    items, _ = read("equinor_2025_comprehensive_income")
    assert _values(row(items, "Share of OCI from equity accounted investments")) == ["51", "-42", "-113"]


def test_two_references_joined_by_and_leave_the_caption():
    """Buenaventura 2025, balance sheet (sheet 11): "Cash and cash equivalents  6(a) and 2.4(c)",
    "Trade and other receivables  7(a) and 2.4(b)(i)" — a note and a policy note in one cell."""
    items, _ = read("peru_2025_financial_position")
    caps = [r[0] for r in rows(items)]
    assert "Cash and cash equivalents" in caps and "Inventories" in caps
    assert not any(c.endswith((" and", "2.4(c)", "2.4(d)")) for c in caps)


def test_sectioned_references_of_three_levels_and_a_note_list_by_position():
    """ČEZ 2025 (sheet 164, printed page 158): "Non-controlling interests 3.3.1"; ORLEN 2025 (sheet 5):
    "Property, plant and equipment 12.1  142,380 …", "Right-of-use assets 15.2.1"."""
    items, _ = read("cez_2025_financial_position")
    assert row(items, "Non-controlling interests")
    items, _ = read("orlen_2025_financial_position")
    ppe = row(items, "Property, plant and equipment")
    assert _values(ppe)[:2] == ["142380", "141639"]
    assert row(items, "Right-of-use assets")


def test_period_headings_named_over_the_figures_head_their_columns():
    """MediaTek 2025, balance sheet (sheet 7): "December 31, 2025 | December 31, 2024" under the title's
    "December 31, 2025 and 2024" — every value was headed "2024". Petrobras 2025 (sheet 2): the
    subtitle "December 31, 2025 and 2024 (In millions of reais …)" over headings "2025 | 2024"."""
    for name, want in (("mediatek_2025_financial_position", ("December 31, 2025", "December 31, 2024")),
                       ("petrobras_2025_financial_position", ("2025", "2024"))):
        items, _ = read(name)
        cash = next(it for it in items if it.source_label.startswith("Cash and cash equivalents"))
        shown = {v.period_label: v.period_display for v in cash.values.values()}
        assert (shown["current"], shown["prior"]) == want, (name, shown)


def test_a_year_heading_with_a_footnote_mark_is_a_heading():
    """Astra 2025, statement of profit or loss and OCI (sheet 429): "2025 | 2024*)" under a bilingual
    title line "31 DESEMBER 2025 DAN 2024 … 31 DECEMBER 2025 AND 2024". The nearest of the title's
    words headed each column and current and prior were swapped: profit for the year 2025 is the
    40,205 printed (truth, sheet 428), not the 43,273 of 2024."""
    items, _ = read("astra_2025_comprehensive_income")
    first = next(it for it in items if it.source_label.startswith(("Laba tahun berjalan", "Profit for the year")))
    got = {v.period_label: str(v.value) for v in first.values.values()}
    assert got == {"current": "40205", "prior": "43273"}


def test_a_three_year_row_keeps_its_small_current_figure():
    """ICL 2025, cash flows (sheet 348): "Change in provisions  26  (50)  (32)"; Pampa 2025, cash flows
    (sheet 15): "Recovery (Suscription) of mutual funds, net  3  (10)  96"."""
    items, _ = read("icl_2025_cash_flows")
    assert _values(row(items, "Change in provisions")) == ["26", "-50", "-32"]
    items, _ = read("pampa_2025_cash_flows")
    assert _values(row(items, "Recovery (Suscription) of mutual funds, net")) == ["3", "-10", "96"]


def test_a_month_day_year_heading_is_read_as_one():
    """"12.31.2025" (Pampa) has a second number above 12: month, day, year. "31.12.2025" is day first."""
    from app.services.row_reconstruct import _period_date

    assert _period_date("12.31.2025") == (2025, 12, 31)
    assert _period_date("31.12.2025") == (2025, 12, 31)
    assert _period_date("At 1 January 2024") == (2024, 1, 1)


def test_a_notes_heading_names_whose_notes_follow():
    """Siemens 2025 prints "3. Notes to Annual Financial Statements" over Siemens AG's own notes
    (sheet 113); Lucky Cement 2025 "Notes to the Unconsolidated Financial Statements" (sheet 240).
    Read only where the faces print both bases (`pdf_extract.extract_pdf`, ``notes_part``)."""
    from app.services.pdf_extract import _COMPANY_NOTES_HEADING, _GROUP_NOTES_HEADING

    assert _COMPANY_NOTES_HEADING.search("3. Notes to Annual Financial Statements 3.1 General")
    assert _COMPANY_NOTES_HEADING.search("Notes to the Unconsolidated Financial Statements")
    assert _GROUP_NOTES_HEADING.search("Notes to the Consolidated Financial Statements")
    assert not _COMPANY_NOTES_HEADING.search("Notes to the Consolidated Financial Statements")


def test_years_repeated_with_no_basis_header_keep_the_columns_they_had():
    """Singtel 2025-26 (sheet 145) prints Group | Company, each "31 March 2026 | 31 March 2025", with no
    basis header the reader finds; Jerónimo Martins 2025 (sheet 76) prints two statements side by side
    under "2025 | 2024 | 2025 | 2024". Re-read from the words over the figures, two columns would take
    each year, the second pair would become "_colN" columns and the by-position fallback read them:
    Singtel's Company figures reached the Group's totals and Jerónimo Martins' 2024 net profit (606)
    was taken from the fourth column. A re-read that does not give each column a period of its own
    within its basis is not taken (Petrobras, whose two-basis header places each pair, still is)."""
    items, _ = read("singtel_2026_financial_position")
    total = next(it for it in items if it.source_label == "Total assets")
    # The Group's columns (with the page-layout lane's folio rule the reader also finds the
    # Group | Company header, and reads the Company pair, 24,353.4 / 24,260.8, as standalone).
    shown = {v.period_label: str(v.value) for v in total.values.values()
             if str(getattr(v.basis, "value", v.basis)) == "consolidated"}
    assert (shown["current"], shown["prior"]) == ("50696.9", "46783.3")
    items, _ = read("jeronimo_martins_2025_income_statement")
    profit = next(it for it in items if it.source_label == "Net profit")
    shown = {v.period_label: str(v.value) for v in profit.values.values()}
    assert (shown["current"], shown["prior"]) == ("658", "606")


def test_a_heading_repeated_over_two_side_by_side_tables_is_not_joined_to_their_years():
    # Atlas Copco 2025, parent company balance sheet (right half of pdf p150, printed p149): the
    # assets and the equity and liabilities are two tables side by side, each headed "As at
    # December 31" over "2025 | 2024". Joined one year to one heading, the four columns became two
    # pairs of one date each, and the pair with more rows took the plain periods: total assets read
    # 386 (the other provisions printed beside it) for a printed 203,454. Equinor's "At 31 December"
    # over "2025 | 2024" and "At 1 January" over "2024" (distinct dates) is still joined.
    items, logs = read("atlas_copco_2025_parent_balance_sheet")
    assert not any("by_heading_date(As at December 31 2025|As at December 31 2025" in m for m in logs), logs
    assert not any("kept_both" in m for m in logs), logs
