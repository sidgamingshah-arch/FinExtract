"""THE STATEMENT'S OWN TITLE IS NO SECTION BANNER.

"CONSOLIDATED STATEMENT OF COMPREHENSIVE INCOME" (Pampa Energia 2025, p11) and the second line of
ORLEN's wrapped title, "COMPREHENSIVE INCOME" (2025, p5), named the total-comprehensive-income split
for every income-statement row, and the section gate refused Revenue, Gross profit and the rest.
"""
from __future__ import annotations

import pytest

from app.services.mapping import section_of_banner, normalize_label
from tests.b2_page import read, row, rows


@pytest.mark.parametrize("name, caption", [("pampa_2025_comprehensive_income", "Revenue"),
                                           ("orlen_2025_profit_or_loss", "Gross profit")])
def test_the_income_statement_rows_are_under_no_title_section(name, caption):
    items, logs = read(name)
    section = row(items, caption)[1]
    assert section_of_banner(normalize_label(section or "")) != "total_comprehensive_income_attributable_to"
    assert any("title_not_a_section" in line for line in logs)


def test_a_second_statement_opening_on_the_restated_bottom_line_keeps_its_title_section():
    # 佳明 2025/26 (p63) prints its statement of comprehensive income on a page of its own, opening
    # on "Loss for the year 年內虧損" (349,498) / (292,055): the income statement on p62 already
    # printed it as "Loss for the year 本年虧損", and a caption worded differently is not recognised
    # as the same fact downstream. The title keeps naming the OCI split, so the restatement is not
    # read as a second income-statement bottom line.
    items, logs = read("kaming_2026_comprehensive_income")
    first = rows(items)[0]
    assert first[0] == "Loss for the year 年內虧損" and first[2] == ["-349498", "-292055"]
    assert section_of_banner(normalize_label(first[1] or "")) == "other_comprehensive_income"
    assert not any("title_not_a_section" in line for line in logs)


def test_a_units_line_above_the_restated_bottom_line_does_not_hide_it():
    # Hon Kwok Land 2023/24 (p57) prints "HK$'000  HK$'000" over "PROFIT FOR THE YEAR 25,927 / 156,392".
    # The units line was taken for the page's first row of amounts, so the restatement was missed, the
    # title stopped being the section, and the profit and both OCI lines were read into the income
    # statement a second time (profit for the year 4,573 -> -534,270).
    items, logs = read("hon_kwok_2024_comprehensive_income")
    assert row(items, "PROFIT FOR THE YEAR")[1] == "CONSOLIDATED STATEMENT OF COMPREHENSIVE INCOME"
    assert not any("title_not_a_section" in line for line in logs)
