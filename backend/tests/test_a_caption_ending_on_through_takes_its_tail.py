"""A CAPTION NEVER ENDS ON "THROUGH": the line under it is its tail.

Samsung Electronics 2025 (p15) prints "Disposal of financial assets at fair value through" beside its
figures and "other comprehensive income" under them. The tail, a section phrase on a line of its own,
opened an OCI section in the middle of investing activities, and the investing rows and their total
were refused the investing lines.
"""
from __future__ import annotations

from tests.b2_page import read, row


def test_the_tail_completes_the_caption_and_investing_stays_open():
    items, _ = read("samsung_2025_cash_flows")
    caption = "Disposal of financial assets at fair value through other comprehensive income"
    assert row(items, caption)[1] == "Investing activities"
    assert row(items, "Net cash used in investing activities")[1] == "Investing activities"
