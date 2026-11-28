"""A TOTAL PRINTED WITH NO CAPTION TAKES THE NAME OF THE HEADING OVER THE ROWS IT ADDS UP.

* AstraZeneca 2025 (p126) and CLP 2025 (p183): the bare subtotal of the OCI items under "Items that
  will not be reclassified…" / "Items that can be reclassified…" took the outer banner "Other
  comprehensive income" and bound TOTAL other comprehensive income.
* Canadian Natural 2025 (p64): with no "Non-current" banner, the bare total liabilities 47,464 took
  the "Current liabilities" caption from the real subtotal 8,063, and the non-current rows stayed in
  the current section. A section ends at its bare total.
"""
from __future__ import annotations

from tests.b2_page import read, row, rows


def test_the_oci_sub_block_subtotal_is_named_by_its_heading():
    items, _ = read("astrazeneca_2025_comprehensive_income")
    assert row(items, "Items that will not be reclassified to profit and loss")[2][:2] == ["384", "188"]
    assert not any(r[0].rstrip(":") == "Other comprehensive income" for r in rows(items))


def test_the_reclassifiable_block_subtotal_is_not_the_oci_total():
    items, _ = read("clp_2025_profit_or_loss_and_oci")
    assert row(items, "Items that can be reclassified to profit or loss")[2][:2] == ["1033", "-2360"]


def test_the_current_liabilities_keep_their_own_total_and_the_section_ends():
    items, _ = read("cnq_2025_balance_sheet")
    assert row(items, "Current liabilities")[2][:2] == ["8063", "9631"]
    # …and the rows below each bare current total, under no banner, are that side's NON-CURRENT rows.
    assert row(items, "Long-term debt")[1] == "Non-current liabilities"
    assert row(items, "Deferred income taxes")[1] == "Non-current liabilities"
    assert row(items, "Property, plant and equipment")[1] == "Non-current assets"
    assert not [r for r in rows(items) if r[2][:2] == ["47464", "45891"]]


def test_the_net_current_layout_implies_no_non_current_section():
    # 佳明 2025/26 (p64) closes its current liabilities with the bare 5,893,883 and then prints "Net
    # current liabilities" and "Total assets less current liabilities"; its non-current liabilities
    # follow under their own banner on the next page, so nothing is implied here.
    items, logs = read("kaming_2026_financial_position")
    assert row(items, "Net current liabilities 流動淨負債")[1] is None
    assert not any("implied_section" in line for line in logs)
