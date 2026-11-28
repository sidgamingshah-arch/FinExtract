"""A STATEMENT'S COLUMN-HEADING LINE IS NOT A ROW, on every template.

"Note  2025  2024" over LATAM's income statement (2025, p6), "(in millions of €, per share amounts in
€)  Note  2025  2024" over Siemens' (2025, p43) and "Particulars  Notes  Amount in Taka" over the date
line "30 June 2025  30 June 2024" on Square Pharmaceuticals' balance sheet (2024-25, p82) were rows
whose figures were the years (or the days): revenue came out 2,025 / 2,024, total assets 30 too high.
See `row_reconstruct._is_column_heading_line`.
"""
from __future__ import annotations

import pytest

from app.services.row_reconstruct import _is_column_heading_line
from tests.b2_page import read, rows


@pytest.mark.parametrize("name", ["latam_2025_profit_or_loss", "siemens_2025_income_statement",
                                  "square_pharma_2025_balance_sheet"])
def test_no_row_carries_the_heading_dates(name):
    items, _ = read(name)
    for caption, _section, vals in rows(items):
        assert not (vals and all(v in {"2025", "2024", "2023", "30"} for v in vals)), (caption, vals)


def test_the_revenue_row_keeps_its_figures():
    items, _ = read("latam_2025_profit_or_loss")
    revenue = [r for r in rows(items) if r[0].startswith("Revenue")]
    assert revenue and revenue[0][2][:2] == ["14265056", "12833043"]


@pytest.mark.parametrize("caption, tokens, heading", [
    ("Note", ["2025", "2024"], True),
    ("EURm Note", ["2025", "2024"], True),
    ("In millions of CHF", ["2025", "2024"], True),
    ("’000 USD Notes", ["2025", "2024"], True),
    ("LIABILITIES Note", ["2025", "2024"], True),
    ("Particulars Notes Amount in Taka ASSETS", ["30", "2025", "30", "2024"], True),
    ("Notes", ["2,025", "2,024"], False),       # printed amounts, not years
    ("Euro", ["20", "8", "23"], False),          # a currency table's row: no year at all
    ("and", ["31", "2023"], False),              # prose cut at a date: no heading word
    ("Revenue", ["2025", "2024"], False),
])
def test_the_heading_shape(caption, tokens, heading):
    assert _is_column_heading_line(caption, tokens) is heading


def test_a_heading_that_excepts_earnings_per_share_is_a_heading():
    # LVMH 2025 (fr), consolidated income statement (pdf p337, printed p336): the heading line
    # "(EUR millions, except for earnings per share)  Notes  2025  2024  2023" was read as a row
    # whose figures were the years, and it was the first row the revenue block met: revenue
    # 2,025 and profit before tax (67,560) against a printed 11,222.
    assert _is_column_heading_line("(EUR millions, except for earnings per share) Notes",
                                   ["2025", "2024", "2023"])
    # A real earnings-per-share row is not a heading: it names no unit, note or side, and its
    # figures are not years.
    assert not _is_column_heading_line("Basic Group share of net earnings per share (EUR)",
                                       ["21.86", "25.13", "30.34"])
