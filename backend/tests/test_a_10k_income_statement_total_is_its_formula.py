"""THE US GAAP TEMPLATE'S INCOME-STATEMENT TOTALS ARE THEIR FORMULAS.

fix-all r3 lane A (backlog #61, review R2). The user's rule: "I do not want to move to printed values
- they are used to check versus computed value", and a total "has to be computed from its sub line
items if there are sub line items". The US GAAP template read its income-statement totals as printed.
Each such node now carries a formula over the set's own lines, the printed figure is only its check,
and each formula holds in either layout a 10-K prints: total operating expenses excludes cost of
revenue and total costs and expenses includes it, whichever the filer prints; operating income is
gross profit less total operating expenses; income before income taxes adds the non-operating
total; net income is that less the tax, plus equity-method earnings and discontinued operations.

(The same change on the Ind AS template was built and held back: on five of its eight filings a
Schedule III expense row no Ind AS line reads leaves the formula short of the printed profit, so 38
of its 64 profit cells would go from the printed figure to a wrong one.)

Every figure is a real page: tests/fixtures/b2 (the words `pdf_extract` reads), through the set's own
mapping, residual and sign stages.
"""
from __future__ import annotations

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


def test_a_multi_step_10k_computes_its_operating_and_pre_tax_income_and_its_net_income():
    # NVIDIA fiscal 2026 (sheet 138): gross profit 153,463, R&D 18,497, SG&A 4,579, 'Total operating
    # expenses' 23,076, 'Operating income' 130,387, interest income 2,300, interest expense (259),
    # other 9,022, 'Total other income, net' 11,063, 'Income before income tax' 141,450, tax 21,383,
    # 'Net income' 120,067.
    got, _logs, _doc = _shown("usgaap", "xc_nvidia_income_statement")
    shown, calc = got["current"]
    for key, printed in (("is_pl__total_operating_expenses", 23076),
                         ("is_pl__operating_income", 130387),
                         ("is_pl__total_other_income_expense", 11063),
                         ("is_pl__income_before_taxes", 141450),
                         ("is_pl__profit_for_the_year", 120067)):
        assert shown[key] == pytest.approx(printed), key
        assert rollups.check_status(calc[key], printed) == "agrees", key
    assert got["prior"][0]["is_pl__profit_for_the_year"] == pytest.approx(72880)


def test_a_total_operating_expenses_printed_with_its_cost_of_sales_is_checked_not_copied():
    # Madrigal 2025 (sheet 6) prints no gross profit, and its 'Total operating expenses' 1,258,500
    # holds the cost of sales 56,148. The formula excludes cost of revenue, so that check differs by
    # it, while total costs and expenses (which includes it) and every income below are the print's:
    # 'Loss from operations' (300,097) and 'Net loss' (288,284), no tax line printed.
    got, _logs, _doc = _shown("usgaap", "xc_madrigal_operations")
    shown, calc = got["current"]
    assert shown["is_pl__total_operating_expenses"] == pytest.approx(1258500 - 56148)
    assert rollups.check_status(calc["is_pl__total_operating_expenses"], 1258500) == "differs"
    assert shown["is_pl__total_costs_and_expenses"] == pytest.approx(1258500)
    assert shown["is_pl__operating_income"] == pytest.approx(-300097)
    assert shown["is_pl__profit_for_the_year"] == pytest.approx(-288284)
    assert got["prior"][0]["is_pl__profit_for_the_year"] == pytest.approx(-465892)


def test_the_check_of_a_formula_total_runs_and_reports_the_difference():
    # fix-all r3 review R3/P2. 'Total operating expenses' was never checked on a 10-K
    # (`component_signs_not_established`, then `components_not_mapped`): the set declares the total
    # and its parts magnitudes, and a part the face does not print is nil, as the formula counts it.
    # NVIDIA's formula is its print. Madrigal's printed total holds its cost of sales: r3 checked it
    # against total operating expenses (1,202,352 against 1,258,500, fail); fix-all r4 lane B: its
    # block holds the cost of sales row, so it checks total costs and expenses, and passes.
    from app.schemas.template import TemplateDefinition
    from app.services.structural_checks import evaluate_structure

    for fixture, rule in (("xc_nvidia_income_statement", "rollup:is_pl__total_operating_expenses"),
                          ("xc_madrigal_operations", "rollup:is_pl__total_costs_and_expenses")):
        doc, _logs = _run("usgaap", fixture, normalise=True)
        report = evaluate_structure(TemplateDefinition.model_validate(_template("usgaap")),
                                    doc.line_items, build_working_view(_set("usgaap")))
        got = [r for r in report.results if r.rule_id == rule
               and r.scope_key.endswith(("/current", "/prior"))]
        assert len(got) == 2 and all(r.status == "pass" for r in got), (
            fixture, [(r.scope_key, r.status) for r in got])
        assert not any(r.status == "fail" for r in report.results
                       if r.rule_id.startswith("rollup:is_pl__total_")), fixture
