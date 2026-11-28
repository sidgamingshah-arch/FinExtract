"""A SECTION HEADING IS DECIDED BY WHAT IT SAYS, NOT BY ITS LETTER CASE.

Sentence-case headings were glued onto the first caption beneath them: "Cash flows from operating
activities Net income" (Siemens 2025, p45), "Equity and liabilities Equity Share capital" (ADNOC Gas
2025, p50), and the two-line "Other comprehensive income not to be reclassified to profit / or loss in
subsequent periods" onto the remeasurement under it (ADNOC Gas 2025, p50). See
`row_reconstruct._is_heading_by_content` and `_OCI_BLOCK_HEADING`.
"""
from __future__ import annotations

import pytest

from app.services.row_reconstruct import _is_heading_by_content
from tests.b2_page import read, row, rows


def test_cash_flow_banners_open_their_sections():
    items, _ = read("siemens_2025_cash_flows")
    assert row(items, "Net income")[1] == "Cash flows from operating activities"
    captions = [r[0] for r in rows(items)]
    # The banners stand alone; only the printed section totals ("Cash flows from operating
    # activities – continuing operations") still open with the phrase.
    assert not any(c.startswith("Cash flows from") and "operations" not in c for c in captions), captions
    assert row(items, "Additions to intangible assets and property, plant and equipment")[1] == \
        "Cash flows from investing activities"


def test_the_balance_sheet_umbrella_is_no_part_of_share_capital():
    items, _ = read("adnoc_gas_2025_financial_position")
    caption, section, vals = row(items, "Share capital")
    assert section == "Equity" and vals[:2] == ["19187855", "19187855"]


def test_a_wrapped_oci_heading_heads_the_rows_under_it():
    items, _ = read("adnoc_gas_2025_oci")
    hits = [r for r in rows(items) if r[2][:2] == ["424", "3307"]]
    assert hits and hits[0][0].startswith("Re-measurement gain on employees"), rows(items)


@pytest.mark.parametrize("text, heading", [
    ("Cash flows from operating activities", True),
    ("A. Cash flows from operating activities", True),
    ("Cash flows (used in)/from investing activities", True),
    ("Cash flows inflow (out flow) from financing activities", True),
    ("Equity and liabilities", True),
    ("Liabilities and shareholders' equity", True),
    ("Shareholders’ equity", True),
    ("Share capital and reserves", True),
    ("Net cash flows from investing activities", False),   # a total
    ("Owners' equity", False),                              # an alias of share capital
    ("Equity", False),                                      # one word: `_is_one_word_banner`'s job
])
def test_the_closed_list_of_shapes(text, heading):
    assert _is_heading_by_content(text) is heading
