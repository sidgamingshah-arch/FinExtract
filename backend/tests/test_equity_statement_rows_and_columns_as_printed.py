"""THE STATEMENT OF CHANGES IN EQUITY: a balance dated on the line above its figures, captions wrapped
around their figures, and a Notes column left of the components.

* ORLEN 2025 (p7) prints "01/01/2025" over the opening balance's figures and "(restated)" under them;
  the opening row was lost and every second caption line was glued onto the next movement.
* Nokia 2025 (p204) prints a "Notes" column of 5.1-style references left of its components; the band
  had no name and the page was skipped (`equity_matrix_unnamed_columns`). The skip stays the safety
  net for every other reason a column cannot be named.
"""
from __future__ import annotations

from tests.b2_page import read, row, rows


def test_the_opening_balance_and_the_wrapped_captions():
    items, _ = read("orlen_2025_changes_in_equity")
    assert row(items, "01/01/2025 (restated)")[2][:2] == ["1974", "46405"]
    row(items, "Components of other comprehensive income")
    row(items, "Net profit")
    assert not any(r[0].startswith(("comprehensive", "income ", "(restated) ")) for r in rows(items))


def test_a_notes_column_does_not_unname_the_matrix():
    items, logs = read("nokia_2025_changes_in_equity")
    assert any("equity_matrix_columns=" in line for line in logs)
    assert not any("unnamed_columns" in line for line in logs)
    assert row(items, "Profit for the year")
    # …and the Notes column's references stay out of the captions ("Dividends 5.1").
    assert row(items, "Dividends")
    assert not any(r[0].endswith(" 5.1") for r in rows(items))
