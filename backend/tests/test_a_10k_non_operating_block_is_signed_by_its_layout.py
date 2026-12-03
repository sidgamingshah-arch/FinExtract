"""fix-all r3 review CC1: A 10-K'S NON-OPERATING ROWS ARE SIGNED BY THE BLOCK'S LAYOUT.

The US GAAP template computes 'Total other income (expense)' as interest income + interest expense +
other income and expense, each as stored, and income before income taxes as operating income plus
that total. A 10-K prints the block in one of two layouts:

* NVIDIA 2026 (sheet 138) signs it as income: 'Interest income 2,300', 'Interest expense (259)',
  'Other income, net 9,022' — kept as printed;
* Walmart 2025 (page index 54) prints it as charges: 'Interest:' over 'Debt 2,249', 'Finance lease
  479', 'Interest income (483)' and their net 'Interest, net 2,245', then 'Other (gains) and losses
  794', between 'Operating income 29,348' and 'Income before income taxes 26,309'. Kept as printed,
  the formula added the charges and the interest income twice: 31,904 before tax.

The layout decides (`normalize.orient_non_operating_rows_by_their_layout`), never a printed total:
the printed figures here are only the checks.

Walmart's rows are the reader's rows of the real page (tests/fixtures/b2/cc1_walmart_income_
statement_rows.json, cut from the product's run of the filing; the page's words file is not on
disk). NVIDIA and Madrigal are word fixtures, read as `pdf_extract` reads them.
"""
from __future__ import annotations

import json
from decimal import Decimal

import pytest

from app.api.routes.extractions import _serialize_rows
from app.core.models import BBox, DocumentModel, Provenance
from app.core.models.enums import LineRole, PrintedIn
from app.core.models.line_item import ExtractedValue, LineItem
from app.services import rollups
from app.services.working_view import build_working_view
from tests.b2_page import FIXTURES
from tests.face_row_harness import face
from tests.test_a_10k_income_statement_total_is_its_formula import _shown
from tests.test_code_fixes_hold_on_every_template import _ctx, _set, _template


def _rows_page(name: str):
    """The reader's rows of a real page through the US GAAP set's mapping, residual and sign stages."""
    from app.stages.map_ontology import MapOntologyStage
    from app.stages.normalize import NormalizeStage
    from app.stages.residual import ResidualStage

    fx = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    items = []
    for i, r in enumerate(fx["rows"]):
        li = LineItem(source_label=r["label"], role=LineRole(r["role"]), printed_in=PrintedIn.FACE,
                      ordinal=i)
        for basis, period, display, raw, box in r["values"]:
            li.set_value(ExtractedValue(
                basis=basis, period_label=period, period_display=display,
                value_raw=Decimal(raw), value=Decimal(raw),
                provenance=Provenance(page_index=0, bbox=BBox(x0=box[0], y0=box[1], x1=box[2], y1=box[3]),
                                      label_bbox=BBox(x0=r["label_bbox"][0], y0=r["label_bbox"][1],
                                                      x1=r["label_bbox"][2], y1=r["label_bbox"][3]),
                                      text_snippet=r["label"])))
        items.append(li)
    doc = DocumentModel(filename="f.pdf")
    doc.pages = [face(fx["statement"], 0)]
    doc.line_items = items
    logs: list[str] = []
    ctx = _ctx("usgaap", logs)
    ctx.us_10k_filing = True
    MapOntologyStage().run(doc, ctx)
    ResidualStage().run(doc, ctx)
    NormalizeStage().run(doc, ctx)
    rows = _serialize_rows(doc, build_working_view(_set("usgaap")))
    return doc, rows, logs


WALMART_PRINTED = {  # current, prior, two years before
    "is_pl__operating_income": (29348, 27012, 20428),
    "is_pl__income_before_taxes": (26309, 21848, 17016),
    "is_pl__profit_for_the_year": (20157, 16270, 11292),
}


@pytest.mark.parametrize("col", [0, 1, 2])
def test_a_block_printed_as_charges_is_deducted_and_its_totals_are_the_prints(col):
    period = ("current", "prior", "col2")[col]
    _doc, rows, logs = _rows_page("cc1_walmart_income_statement_rows")
    template = _template("usgaap")
    shown = rollups.figures_as_shown(template, rows, "consolidated", period)
    calc = rollups.evaluate_rows(template, rows, "consolidated", period)
    for key, printed in WALMART_PRINTED.items():
        assert shown[key] == pytest.approx(printed[col]), key
        assert rollups.check_status(calc[key], printed[col]) == "agrees", key
    assert any("non_operating_block_printed_as_charges" in line for line in logs)


def test_the_interest_income_inside_the_net_interest_row_is_shown_and_not_added_again():
    doc, rows, _logs = _rows_page("cc1_walmart_income_statement_rows")
    by = {li.source_label: li for li in doc.line_items}
    # 'Interest, net 2,245' and 'Other (gains) and losses 794' are charges: negative.
    assert {ev.period_label: ev.value for ev in by["Interest, net"].values.values()}["current"] \
        == Decimal("-2245")
    assert {ev.period_label: ev.value for ev in by["Other (gains) and losses"].values.values()}[
        "current"] == Decimal("-794")
    # 'Interest income (483)' is income: positive, on its line, and already inside 'Interest, net'.
    income = by["Interest income"]
    assert income.canonical_key == "is_pl__interest_income"
    cur = next(ev for ev in income.values.values() if ev.period_label == "current")
    assert cur.value == Decimal("483")
    assert rollups.CARVED_FROM_FACE in cur.confidence.flags
    calc = rollups.evaluate_rows(_template("usgaap"), rows, "consolidated", "current")
    assert calc["is_pl__total_other_income_expense"].value == pytest.approx(-3039)


@pytest.mark.parametrize("fixture,printed", [
    ("xc_nvidia_income_statement", {"is_pl__total_other_income_expense": 11063,
                                    "is_pl__income_before_taxes": 141450}),
    ("xc_madrigal_operations", {"is_pl__total_other_income_expense": 11813,
                                "is_pl__profit_for_the_year": -288284}),
])
def test_a_block_printed_as_income_is_kept_as_printed(fixture, printed):
    got, logs, doc = _shown("usgaap", fixture)
    shown, calc = got["current"]
    for key, figure in printed.items():
        assert shown[key] == pytest.approx(figure), key
    assert not any("non_operating_block_printed_as_charges" in line for line in logs)
    assert not any("normalize:interest_row_inside_its_net_row" in line for line in logs)
