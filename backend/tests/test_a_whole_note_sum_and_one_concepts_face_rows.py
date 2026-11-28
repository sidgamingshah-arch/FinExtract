"""A WHOLE NOTE'S SUM IS A FIGURE ONLY WHEN THE FACE CAN HOLD IT; ONE CONCEPT'S FACE ROWS ADD AS LAID OUT.

`stages.note_sourced`:

* `_guard_whole_note_sums` - a part that takes every row of its note is cleared in a column when
  the current and the non-current part read the same rows to the same amount, when its sum exceeds
  the face's printed section total (the printed total used as the check, never as the figure), or
  when its rows come from three tables or more (or two with a row that is no component at all).
* `_column_figures` - several face rows of one concept printed together are its parts: they add,
  with a printed subtotal of the rows above it folding them (`_fold_printed_subtotals`); a row whose
  figures are the column headings' years is a heading, not the figure (`_heading_years`).
* `_only_swept` - a column carried only by rows the residual swept there is not the line's
  printed figure, so a rung's figure arrives beside it.

Figures are copied from the pages cited (sheet = 0-based page index of the run).
"""
from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

from app.core.models import DocumentModel
from app.core.models.enums import Basis, PrintedIn
from app.core.models.line_item import ExtractedValue, LineItem, Provenance

from app.stages import note_sourced as ns


def _row(caption, key, values, *, page=0, method="exact", printed=PrintedIn.FACE, flags=()):
    li = LineItem(source_label=caption, canonical_key=key, printed_in=printed)
    for period, value in values.items():
        li.set_value(ExtractedValue(basis=Basis.CONSOLIDATED, period_label=period,
                                    value=Decimal(value), value_raw=Decimal(value),
                                    provenance=Provenance(page_index=page, text_snippet=caption)))
    li.confidence.method = method
    li.confidence.flags.extend(flags)
    return li


class _Ctx:
    def __init__(self):
        self.logs = []

    def log(self, msg):
        self.logs.append(msg)


# --- one concept's face rows -------------------------------------------------------------------

def test_astrazeneca_layered_revenue_folds_to_its_printed_total():
    """AstraZeneca 2025 sheet 126 (US$ m): Product Sales 55,573 + Alliance Revenue 3,067 = Product
    Revenue 58,640, + Collaboration Revenue 99 = Total Revenue 58,739. A plain sum gave 176,118."""
    assert ns._fold_printed_subtotals([Decimal(v) for v in
                                       ("55573", "3067", "58640", "99", "58739")]) == Decimal("58739")


def test_delta_two_revenue_rows_with_no_total_add():
    """Delta Electronics (Thailand) 2025 sheet 281 prints 'Sales' and 'Service income' and no
    revenue total, both bound to the face revenue part. The cascade took 'Sales' alone."""
    doc = DocumentModel(filename="f.pdf")
    doc.line_items = [
        _row("Sales", "sub__face_principal_revenue",
             {"current": "194798505898", "prior": "162063374674"}, page=281),
        _row("Service income", "sub__face_principal_revenue",
             {"current": "3354910685", "prior": "2669367821"}, page=281),
        _row("Cost of sales", "is_pl__cost_of_sales",
             {"current": "-142011041812", "prior": "-122488678299"}, page=281),
    ]
    slots, _sources = ns._column_figures(doc)
    assert slots[("consolidated", "current")]["sub__face_principal_revenue"] == \
        Decimal("198153416583")
    assert slots[("consolidated", "prior")]["sub__face_principal_revenue"] == \
        Decimal("164732742495")


def test_the_page_that_prints_the_statement_in_full_gives_the_figure():
    """Delta 2025: a highlights page (sheet 118) prints a revenue figure and is listed first; the
    income statement (sheet 281) prints the statement in full and is the one read."""
    doc = DocumentModel(filename="f.pdf")
    doc.line_items = [
        _row("Total Revenue", "sub__face_principal_revenue", {"current": "200819"}, page=118),
        _row("Sales", "sub__face_principal_revenue", {"current": "194798505898"}, page=281),
        _row("Service income", "sub__face_principal_revenue", {"current": "3354910685"}, page=281),
        _row("Cost of sales", "is_pl__cost_of_sales", {"current": "-142011041812"}, page=281),
        _row("Gross profit", "is_pl__gross_profit", {"current": "53606106526"}, page=281),
    ]
    slots, _ = ns._column_figures(doc)
    assert slots[("consolidated", "current")]["sub__face_principal_revenue"] == \
        Decimal("198153416583")


def test_a_heading_line_bound_to_revenue_is_not_the_revenue_figure():
    """LATAM 2025 sheet 6: the column-heading line 'Note 2025 2024' read as a row and bound to the
    face revenue part was the revenue cascade's first writer, so revenue showed 2025 / 2024."""
    heading = _row("Revenue", "sub__face_principal_revenue", {"current": "2025", "prior": "2024"},
                   page=6)
    assert ns._heading_years(heading)
    doc = DocumentModel(filename="f.pdf")
    doc.line_items = [
        heading,
        _row("Passenger", "sub__face_principal_revenue",
             {"current": "12700000", "prior": "11500000"}, page=6),
        _row("Cargo", "sub__face_principal_revenue", {"current": "1565056", "prior": "1333043"},
             page=6),
    ]
    slots, _ = ns._column_figures(doc)
    assert slots[("consolidated", "current")]["sub__face_principal_revenue"] == Decimal("14265056")
    assert not ns._heading_years(_row("Revenue", "x", {"current": "14265056"}))


def test_a_single_face_row_and_one_fact_printed_twice_stay_one_figure():
    doc = DocumentModel(filename="f.pdf")
    doc.line_items = [
        _row("Revenue", "sub__face_principal_revenue", {"current": "18509161"}, page=49),
        _row("Revenue", "sub__face_principal_revenue", {"current": "18509161"}, page=49),
    ]
    slots, _ = ns._column_figures(doc)
    assert slots[("consolidated", "current")]["sub__face_principal_revenue"] == Decimal("18509161")


def test_a_swept_row_does_not_join_the_bound_rows():
    doc = DocumentModel(filename="f.pdf")
    doc.line_items = [
        _row("Sales", "sub__face_principal_revenue", {"current": "100"}, page=5),
        _row("Other revenue", "sub__face_principal_revenue", {"current": "7"}, page=5,
             method="residual"),
    ]
    slots, _ = ns._column_figures(doc)
    assert slots[("consolidated", "current")]["sub__face_principal_revenue"] == Decimal("100")


# --- a swept row is not the line's printed figure ----------------------------------------------

def test_a_column_carried_only_by_swept_rows_is_not_the_lines_printed_figure():
    """Lucky Cement 2026 sheet 287: a swept 'Non-controlling interest' 45,387,171 displaced the
    bound 'Reserves' 425,587,675 (total equity 48,317,171 against 473,904,846 printed)."""
    swept = _row("Non-controlling interest", "bs_equity__other_reserves", {"current": "45387171"},
                 method="residual")
    bound = _row("Reserves", "bs_equity__other_reserves", {"current": "425587675"})
    assert ns._only_swept([swept], "consolidated", "current")
    assert not ns._only_swept([swept, bound], "consolidated", "current")
    assert not ns._only_swept([], "consolidated", "current")


# --- a whole note's sum ------------------------------------------------------------------------

def _defs():
    item = lambda parent: SimpleNamespace(parent=parent)          # noqa: E731
    return {
        "sub__ca_securities_note": item("bs_ca__securities"),
        "sub__nca_securities_note": item("bs_nca__securities"),
        "bs_ca__securities": SimpleNamespace(parent="", inherits="bs_ca"),
        "bs_nca__securities": SimpleNamespace(parent="", inherits="bs_nca"),
    }


def _written(key, value):
    return _row(key, key, {"current": value}, printed=PrintedIn.NOTES, method="note_source")


def test_one_sum_on_both_sides_writes_neither():
    """LATAM 2025 notes 11-12 gave 521,357 to both the current and the non-current securities
    lines from the same rows: the note was not split by side, so neither side's figure is known."""
    rows = frozenset({("Bonds", "300000", 80), ("Deposits", "221357", 80)})
    ca, nca = _written("sub__ca_securities_note", "521357"), \
        _written("sub__nca_securities_note", "521357")
    doc = DocumentModel(filename="f.pdf")
    doc.line_items = [ca, nca]
    slot = ("consolidated", "current")
    whole = {"sub__ca_securities_note": {slot: (Decimal("521357"), rows, ca, 1, False)},
             "sub__nca_securities_note": {slot: (Decimal("521357"), rows, nca, 1, False)}}
    ns._guard_whole_note_sums(doc, _Ctx(), whole, _defs())
    for li in (ca, nca):
        assert ns._slot(li, *slot).value is None
        assert "whole_note_sum_refused:consolidated/current" in li.confidence.flags


def test_a_sum_larger_than_its_section_is_not_written():
    """LVMH 2025: a current-asset part summed its whole note past the face's printed total current
    assets in the same column. The printed total is the check that refuses it."""
    ca = _written("sub__ca_securities_note", "2977300")
    total = _row("Current assets", "bs_ca__total_current_assets", {"current": "48179"})
    doc = DocumentModel(filename="f.pdf")
    doc.line_items = [total, ca]
    slot = ("consolidated", "current")
    whole = {"sub__ca_securities_note": {slot: (Decimal("2977300"), frozenset(), ca, 1, False)}}
    ns._guard_whole_note_sums(doc, _Ctx(), whole, _defs())
    assert ns._slot(ca, *slot).value is None


def test_rows_from_three_tables_are_not_one_breakdown():
    """Samsung 2025 note 6: the category table, two roll-forwards and the listed-shares table
    summed to 54,697,157 for a current FVOCI asset Samsung does not hold."""
    ca = _written("sub__ca_securities_note", "54697157")
    doc = DocumentModel(filename="f.pdf")
    doc.line_items = [ca]
    slot = ("consolidated", "current")
    whole = {"sub__ca_securities_note": {slot: (Decimal("54697157"), frozenset(), ca, 4, False)}}
    ns._guard_whole_note_sums(doc, _Ctx(), whole, _defs())
    assert ns._slot(ca, *slot).value is None


def test_china_sce_two_guarantee_tables_of_plain_rows_still_add():
    """China SCE 2025 note 41 prints its two guarantees in two tables (sheets 247 and 249): 27,163,103
    + 1,530,500 = 28,693,603. Two tables of plain component rows are still one breakdown."""
    ca = _written("sub__ca_securities_note", "28693603")
    doc = DocumentModel(filename="f.pdf")
    doc.line_items = [ca]
    slot = ("consolidated", "current")
    whole = {"sub__ca_securities_note": {slot: (Decimal("28693603"), frozenset(), ca, 2, False)}}
    ns._guard_whole_note_sums(doc, _Ctx(), whole, _defs())
    assert ns._slot(ca, *slot).value == Decimal("28693603")
    # …but two tables with a row that is no component (a balance carried forward) are refused.
    whole = {"sub__ca_securities_note": {slot: (Decimal("28693603"), frozenset(), ca, 2, True)}}
    ns._guard_whole_note_sums(doc, _Ctx(), whole, _defs())
    assert ns._slot(ca, *slot).value is None


def test_a_balance_line_and_a_year_are_not_components():
    hit = lambda caption, amount: SimpleNamespace(caption=caption, amount=Decimal(amount))  # noqa
    assert ns._not_a_component(hit("Balance at 31 December 2025", "1200"))
    assert ns._not_a_component(hit("At 1 January", "2025"))
    assert not ns._not_a_component(hit("Guarantees given to banks", "27163103"))
