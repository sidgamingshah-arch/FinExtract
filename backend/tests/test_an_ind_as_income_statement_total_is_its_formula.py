"""THE IND AS INCOME-STATEMENT TOTALS ARE THEIR FORMULAS, THE PRINTED FIGURES ONLY THEIR CHECKS.

fix-all r3 lane E (backlog #61, review R2), landing what lane A built and held. The user's rule: "I do
not want to move to printed values - they are used to check versus computed value", and a total "has
to be computed from its sub line items if there are sub line items". Total expenses is every
Schedule III expense line, finance costs and depreciation included; profit before exceptional items
and tax is total income less total expenses plus the share of associates; profit before tax adds the
exceptional items; profit for the year subtracts the tax. A face that prints EBITDA prints its total
expenses before finance costs and depreciation, so that one check differs by those two lines and
every profit below it is the formula's and the print's alike. Lane A held this because printed rows
reached no line; they now go to the others line of their section
(`test_an_unread_row_goes_to_the_others_line_of_its_section`).

Every figure is a real page: tests/fixtures/b2 (the words `pdf_extract` reads), through the set's own
mapping, residual and sign stages.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from app.api.routes.extractions import _serialize_rows
from app.services import rollups
from app.services.working_view import build_working_view
from tests.test_code_fixes_hold_on_every_template import _run, _set, _template


def _shown(set_name: str, fixture: str):
    """The real page through the set's stages, then the grid's figures and the evaluations."""
    doc, logs = _run(set_name, fixture, normalise=True)
    rows = _serialize_rows(doc, build_working_view(_set(set_name)))
    basis = next(v["basis"] for r in rows for v in r["values"])
    template = _template(set_name)
    out = {}
    for period in ("current", "prior"):
        out[period] = (rollups.figures_as_shown(template, rows, basis, period),
                       rollups.evaluate_rows(template, rows, basis, period))
    return out, logs, doc


def _printed(doc, key: str) -> list[Decimal]:
    return [ev.value for li in doc.line_items if li.canonical_key == key
            for ev in li.values.values()]


def test_an_ebitda_layout_reaches_the_printed_profits_through_the_schedule_iii_formulas():
    # Asian Paints 2025-26 consolidated (sheet 232): 'Total Expenses (II)' 28,887.62 is printed
    # BEFORE 'Finance Costs' 195.41 and 'Depreciation and Amortisation Expense' 1,228.85, then the
    # share of associates 165.59, 'PROFIT BEFORE EXCEPTIONAL ITEMS AND TAX' 6,161.05, 'Exceptional
    # Items' 157.61 printed unsigned, 'PROFIT BEFORE TAX' 6,003.44 and 'PROFIT AFTER TAX' 4,394.69.
    got, logs, doc = _shown("indas", "s5_asianpaints_income_statement")
    shown, calc = got["current"]
    assert shown["is_pl__profit_before_exceptional_items_and_tax"] == pytest.approx(6161.05)
    assert shown["is_pl__profit_loss_before_tax"] == pytest.approx(6003.44)
    assert shown["is_pl__profit_for_the_year"] == pytest.approx(4394.69)
    prior, _ = got["prior"]
    assert prior["is_pl__profit_loss_before_tax"] == pytest.approx(5103.07)
    assert prior["is_pl__profit_for_the_year"] == pytest.approx(3709.71)
    # The exceptional charge printed unsigned is a deduction by its place, and is stored so.
    assert _printed(doc, "is_pl__exceptional_items") == [Decimal("-157.61"), Decimal("-363.10")]
    assert any("exceptional_items_oriented" in line for line in logs)
    # Total expenses is the Schedule III total: the printed 28,887.62 is its check, short of it by
    # the finance costs and depreciation this face prints below EBITDA.
    assert shown["is_pl__total_expenses"] == pytest.approx(28887.62 + 195.41 + 1228.85)
    assert rollups.check_status(calc["is_pl__total_expenses"], 28887.62) == "differs"
    assert rollups.check_status(calc["is_pl__profit_loss_before_tax"], 6003.44) == "agrees"


def test_a_schedule_iii_layout_adds_the_share_of_associates_and_keeps_a_net_credit():
    # HUL 2024-25 consolidated (sheet 185): TOTAL EXPENSES 50,020 with finance costs and
    # depreciation inside it, 'Share of loss of equity accounted investee (net of tax)' (8),
    # 'Profit before exceptional items and tax' 14,110, 'Exceptional items (net)' 305 (a credit,
    # added as printed), 'Profit before tax' 14,415, 'PROFIT FOR THE YEAR (A)' 10,671.
    got, _logs, doc = _shown("indas", "fix_hul_income_statement")
    shown, _calc = got["current"]
    assert shown["is_pl__total_expenses"] == pytest.approx(50020)
    assert shown["is_pl__profit_before_exceptional_items_and_tax"] == pytest.approx(14110)
    assert shown["is_pl__profit_loss_before_tax"] == pytest.approx(14415)
    assert shown["is_pl__profit_for_the_year"] == pytest.approx(10671)
    assert got["prior"][0]["is_pl__profit_for_the_year"] == pytest.approx(10282)
    assert _printed(doc, "is_pl__exceptional_items") == [Decimal("305"), Decimal("6")]


def test_a_schedule_iii_face_whose_every_row_is_read_reaches_its_printed_profits():
    # JSW Steel 2024-25 standalone (sheet 218): 'Mining premium and royalties' 9,144 / 10,011, a
    # Schedule III expense row the set has no line of its own for, is an other expense now, so
    # total expenses is the printed 121,720 / 124,743. 'VI Exceptional items' 1,304 under 'VII
    # Profit before tax (V-VI)' is a deduction.
    got, _logs, doc = _shown("indas", "fix_jsw_standalone_income_statement")
    shown, calc = got["current"]
    assert shown["is_pl__total_expenses"] == pytest.approx(121720)
    assert rollups.check_status(calc["is_pl__total_expenses"], 121720) == "agrees"
    assert _printed(doc, "is_pl__exceptional_items") == [Decimal("-1304"), Decimal("-39")]
    assert shown["is_pl__profit_loss_before_tax"] == pytest.approx(6543)
    assert shown["is_pl__profit_for_the_year"] == pytest.approx(5837)
    prior, _ = got["prior"]
    assert prior["is_pl__profit_loss_before_tax"] == pytest.approx(12102)
    assert prior["is_pl__profit_for_the_year"] == pytest.approx(8041)
