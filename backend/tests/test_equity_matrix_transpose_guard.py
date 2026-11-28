"""THE TRANSPOSE GUARD: matrix components stand in for the balance sheet's equity lines only where
they ARE that section restated.

Nokia 2025 (fi), EUR million. Its statement of changes in shareholders' equity (pdf p204) closes
at 31 December 2025 with ten columns: share capital 246, share premium 870, treasury shares (352),
translation differences (1,272), fair value and other reserves 3,955, reserve for invested
unrestricted equity 15,663, retained earnings 1,857, total shareholders' equity 20,967,
non-controlling interests 91 and total equity 21,058 - the same figures the balance sheet prints
on p202. Once the matrix's Notes band was named (soce step 1), the transpose placed its
components on balance-sheet equity lines. Where the balance sheet's own equity block was not
read, only five of them reached a template line and total equity went from missing to 2,712
against the printed 21,058. The rows below are the matrix's balance rows as the reader gives them
on the real page (`_matrix_items`: one cell per component column, the date in the flag).
"""
from __future__ import annotations

from decimal import Decimal

from app.core.models.enums import Basis, LineRole, ValueSource
from app.core.models.geometry import BBox
from app.core.models.line_item import ExtractedValue, LineItem, Provenance
from app.services.equity_matrix import MATCH_STATEMENT_FLAG, transpose_closing_balances
from app.services.row_reconstruct import EQUITY_BALANCE_FLAG

COLUMNS = ("Share capital", "Share premium", "Treasury shares", "Translation differences",
           "Fair value and other reserves", "Reserve for invested unrestricted equity",
           "Retained earnings", "Total shareholders’ equity", "Non-controlling interests",
           "Total equity")
# p204, the four balance rows, in printed order.
BALANCES = (
    ("1 January 2023", "2023-01-01",
     ("246", "503", "-352", "169", "3905", "15487", "1375", "21333", "93", "21426")),
    ("31 December 2023", "2023-12-31",
     ("246", "628", "-352", "-249", "3605", "15255", "1404", "20537", "91", "20628")),
    ("31 December 2024", "2024-12-31",
     ("246", "734", "-431", "263", "3963", "13926", "1956", "20657", "90", "20747")),
    ("31 December 2025", "2025-12-31",
     ("246", "870", "-352", "-1272", "3955", "15663", "1857", "20967", "91", "21058")),
)
SOCE, SHEET = 203, 201          # 0-based sheets of pdf p204 and p202


class _Page:
    def __init__(self, index: int, statement: str):
        self.index, self.statement = index, statement


class _Doc:
    def __init__(self, rows):
        self.line_items = list(rows)
        self.pages = [_Page(SHEET, "balance_sheet"), _Page(SOCE, "changes_in_equity")]


def _value(amount: str, label: str, page: int, column: int | None) -> ExtractedValue:
    return ExtractedValue(value_raw=Decimal(amount), value=Decimal(amount), basis=Basis.CONSOLIDATED,
                          period_label=label, period_display=label, column_index=column,
                          provenance=Provenance(page_index=page, bbox=BBox(x0=0, y0=0, x1=1, y1=1)))


def _matrix(amounts=None) -> list[LineItem]:
    out = []
    for n, (label, when, figures) in enumerate(BALANCES):
        figures = (amounts or {}).get(when, figures)
        row = LineItem(source_label=label, ordinal=100 + 2 * n, role=LineRole.LINE,
                       source=ValueSource.MACHINE)
        for col, (name, amount) in enumerate(zip(COLUMNS, figures)):
            row.set_value(_value(amount, name, SOCE, col))
        row.confidence.flags.append(f"{EQUITY_BALANCE_FLAG}:{when}")
        out.append(row)
        if n < len(BALANCES) - 1:
            move = LineItem(source_label="Profit for the year", ordinal=101 + 2 * n,
                            role=LineRole.LINE, source=ValueSource.MACHINE)
            move.set_value(_value("1", "Retained earnings", SOCE, 6))
            out.append(move)
    return out


def _face(caption: str, current: str, prior: str) -> LineItem:
    """A balance-sheet row as the reader gives it (p202: current 2025, prior 2024)."""
    row = LineItem(source_label=caption, ordinal=1, role=LineRole.LINE, source=ValueSource.MACHINE)
    row.set_value(_value(current, "current", SHEET, None))
    row.set_value(_value(prior, "prior", SHEET, None))
    return row


ASSETS_ONLY = [_face("Total non-current assets", "21805", "21162"),
               _face("Total current assets", "15792", "17987"),
               _face("Total assets", "37597", "39149")]


def _transposed(doc) -> list[str]:
    return [r.source_label for r in doc.line_items
            if any(str(f).startswith(MATCH_STATEMENT_FLAG) for f in r.confidence.flags)]


def test_components_do_not_stand_alone_for_an_equity_block_the_face_did_not_print():
    doc = _Doc(ASSETS_ONLY + _matrix())
    logs: list[str] = []
    assert transpose_closing_balances(doc, log=logs.append) == 0
    assert _transposed(doc) == []
    refused = [m for m in logs if "equity_matrix_transpose_refused" in m]
    assert any("consolidated,current: total 21058 not printed on the balance sheet" in m
               for m in refused), logs
    assert any("consolidated,prior: total 20747 not printed on the balance sheet" in m
               for m in refused), logs


def test_a_face_that_printed_the_section_takes_the_components_it_did_not_print():
    # A face printing only its total equity and share capital: the section is the balance sheet's,
    # and the matrix is the only place the other components exist.
    doc = _Doc(ASSETS_ONLY + [_face("Share capital", "246", "246"),
                              _face("Total equity", "21058", "20747")] + _matrix())
    logs: list[str] = []
    added = transpose_closing_balances(doc, log=logs.append)
    assert not any("refused" in m for m in logs), logs
    assert "Share capital" not in _transposed(doc)          # printed on the face: left to it
    assert "Retained earnings" in _transposed(doc)
    assert "Total equity" not in _transposed(doc)            # a total column, never a component
    assert added == len(_transposed(doc)) == 7


def test_the_whole_block_printed_on_the_face_leaves_nothing_to_restate():
    face = ASSETS_ONLY + [_face(c, a, b) for c, a, b in (
        ("Share capital", "246", "246"), ("Share premium", "870", "734"),
        ("Treasury shares", "-352", "-431"), ("Translation differences", "-1272", "263"),
        ("Fair value and other reserves", "3955", "3963"),
        ("Reserve for invested unrestricted equity", "15663", "13926"),
        ("Retained earnings", "1857", "1956"), ("Total shareholders’ equity", "20967", "20657"),
        ("Non-controlling interests", "91", "90"), ("Total equity", "21058", "20747"))]
    doc = _Doc(face + _matrix())
    logs: list[str] = []
    assert transpose_closing_balances(doc, log=logs.append) == 0
    assert not any("refused" in m for m in logs), logs
    assert any("printed_on_the_balance_sheet=16" in m for m in logs), logs


def test_a_balance_row_whose_cells_do_not_add_up_is_refused():
    # A misread cell (retained earnings 1,857 read as 857): the total columns no longer add up,
    # so the row is not the section restated, whatever the face printed.
    bad = {"2025-12-31": (
        "246", "870", "-352", "-1272", "3955", "15663", "857", "20967", "91", "21058")}
    doc = _Doc(ASSETS_ONLY + [_face("Total equity", "21058", "20747")] + _matrix(bad))
    logs: list[str] = []
    transpose_closing_balances(doc, log=logs.append)
    assert any("equity_matrix_transpose_refused(consolidated,current" in m for m in logs), logs
    assert not any(v.period_label == "current" for r in doc.line_items
                   if r.source_label in _transposed(doc) for v in r.values.values())
