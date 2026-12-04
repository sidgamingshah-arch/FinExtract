"""fix-all r4 lane C: an English CAS face and a Spanish IFRS face read through the HK set.

The user's rules: a total "has to be computed from its sub line items"; printed figures are only
checks; and "these line items should go into others of the relevant sections". Every page here is
a real page (tests/fixtures/b2), through the HK set's own mapping, residual and sign stages:

* Kweichow Moutai 2025 (English CAS, RMB yuan): the rows of an "Add:" block are printed signed, so
  a credit-impairment REVERSAL printed positive there adds to the operating profit, as the Chinese
  caption's 损失以"－"号填列 note would say (p81 consolidated, p83 company); the English sign notes
  '(or less: losses)' and '(losses are listed with "-")' read as that note; the minority share is
  read off its English caption (p82); the revenue note's 'Other business' row goes to Other
  Operating Income (p144), as 其他业务 does on a Chinese filing.
* Ecopetrol 2025 (Spanish IFRS, COP miles de millones): the section banners and the face captions
  bind their existing lines, and a total is its formula's value (p10, p11, p12, p14).
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from app.services import rollups
from app.services.mapping import section_of_banner
from app.services.rollups import PRINTED_SIGNED_FLAG, prints_loss_with_minus
from tests.test_a_10k_income_statement_total_is_its_formula import _shown
from tests.test_code_fixes_hold_on_every_template import _run


def _shown_with_parts(set_name: str, fixture: str):
    """`_shown`, with the set's cascades run too (`NoteSourcedStage`): the derived lines a formula
    needs, as Sales(Revenues) from the face's principal-revenue part, are written there."""
    from app.api.routes.extractions import _serialize_rows
    from app.core.stage import PipelineContext
    from app.config import get_settings
    from app.services.working_view import build_working_view
    from app.stages.note_sourced import NoteSourcedStage
    from tests.test_code_fixes_hold_on_every_template import _set, _template

    doc, _logs = _run(set_name, fixture, normalise=True)
    ctx = PipelineContext(raw_bytes=b"", settings=get_settings())
    ctx.line_items = _set(set_name)
    ctx.template_def = _template(set_name)
    NoteSourcedStage().run(doc, ctx)
    rows = _serialize_rows(doc, build_working_view(_set(set_name)))
    basis = next(v["basis"] for r in rows for v in r["values"])
    template = _template(set_name)
    return {period: (rollups.figures_as_shown(template, rows, basis, period),
                     rollups.evaluate_rows(template, rows, basis, period))
            for period in ("current", "prior")}, doc


def _row(doc, caption: str):
    hits = [li for li in doc.line_items if (li.source_label or "").startswith(caption)]
    assert hits, caption
    return hits[0]


def _component(calc, key: str):
    return next(c for c in calc.components if c.canonical_key == key)


# ── Moutai: the "Add:" block ──────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("fixture_name,current,prior", [
    ("r3c_moutai_consolidated_income_statement", 17234379.37, -23248436.03),   # p81
    ("r3c_moutai_company_income_statement", 172245.00, -563673.61),            # p83
])
def test_a_credit_impairment_printed_in_the_add_block_enters_as_printed(fixture_name, current,
                                                                         prior):
    got, _logs, doc = _shown("hk", fixture_name)
    li = _row(doc, "Credit impairment loss")
    assert li.canonical_key == "is_pl__bad_debt_expense"
    assert all(PRINTED_SIGNED_FLAG in ev.confidence.flags for ev in li.values.values())
    for period, printed in (("current", current), ("prior", prior)):
        _shown_figures, calc = got[period]
        part = _component(calc["is_pl__net_operating_profit"], "is_pl__bad_debt_expense")
        # The reversal of 2025 adds; the loss of 2024 is charged, as printed.
        assert not part.as_magnitude
        assert part.contribution == pytest.approx(printed)


@pytest.mark.parametrize("fixture_name", ["r3c_moutai_consolidated_income_statement",
                                          "r3c_moutai_company_income_statement"])
def test_a_cost_printed_above_the_add_block_is_still_spent_as_a_cost(fixture_name):
    # 'Selling expenses' is printed in the cost block, above 'Add: Other income': unsigned, a cost.
    got, _logs, doc = _shown("hk", fixture_name)
    li = _row(doc, "Selling expenses")
    assert not any(PRINTED_SIGNED_FLAG in ev.confidence.flags for ev in li.values.values())
    _shown_figures, calc = got["current"]
    part = _component(calc["is_pl__net_operating_profit"], "is_pl__selling_and_marketing_expenses")
    assert part.as_magnitude


@pytest.mark.parametrize("caption,signed", [
    ("Investment income (or less: losses)", True),
    ("IV. Profit before tax (or less: total loss)", True),
    ('Credit impairment losses (losses are listed with "-")', True),
    ('Assets impairment loss (loss is indicated by "-")', True),
    ("信用减值损失（损失以“-”号填列）", True),
    ("Credit impairment loss", False),
    ("Other gains/(losses), net", False),
    ("Less: Income tax expenses", False),
])
def test_the_english_sign_note_reads_as_the_chinese_one(caption, signed):
    assert prints_loss_with_minus(caption) is signed


def test_the_minority_share_is_read_off_its_english_caption():
    # p82: '2. Net profit attributable to minority shareholders (or less: net loss) 2,990,257,731.99
    # / 3,106,581,604.28', deducted from the year's profit to give the owners' share.
    doc, _logs = _run("hk", "c_moutai_income_statement_continued", normalise=True)
    li = _row(doc, "2. Net profit attributable to minority shareholders")
    assert li.canonical_key == "is_pl__minority_interests_pl"
    assert sorted(ev.value for ev in li.values.values()) == [Decimal("-3106581604.28"),
                                                            Decimal("-2990257731.99")]


def test_the_english_other_business_row_is_the_other_business_part():
    import re

    from tests.test_code_fixes_hold_on_every_template import _set

    item = next(i for i in _set("hk").items
                if i.key == "sub__revenue_note_other_business_revenue")
    src = item.note_source
    # p144, note 44 '(1) Operating revenue and operating costs': 'Other business 63,517,327.14'.
    assert any(re.search(p, "Other business", re.IGNORECASE) for p in src.row_caption_any)
    assert not any(re.search(p, "Other business", re.IGNORECASE) for p in src.row_caption_none)
    assert not any(re.search(p, "Primary business", re.IGNORECASE) for p in src.row_caption_any)
    assert item.parent == "is_pl__other_operating_income"


# ── Ecopetrol: the Spanish faces ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("banner,token", [
    ("Activos corrientes", "current_assets"),
    ("Activos no corrientes", "non_current_assets"),
    ("Pasivos corrientes", "current_liabilities"),
    ("Pasivos no corrientes", "non_current_liabilities"),
    ("Patrimonio", "equity"),
    ("Pasivos y patrimonio", None),
    ("Flujos de efectivo de las actividades de operación:", "cash_flow_from_operating_activities"),
    ("Flujos de efectivo de las actividades de inversión:", "cash_flow_from_investing_activities"),
    ("Otros resultados integrales:", "other_comprehensive_income"),
    ("Resultado integral del año atribuible a:", "total_comprehensive_income_attributable_to"),
    ("Utilidad atribuible del año:", "profit_attributable_to"),
    ("Resultado integral de financiamiento:", None),
])
def test_a_spanish_banner_names_its_section(banner, token):
    assert section_of_banner(banner) == token


def test_the_spanish_balance_sheet_totals_are_their_formulas():
    # p10: total activos corrientes 53,445 / 60,642, total activos no corrientes 230,692 / 240,702,
    # total activos 284,137 / 301,344, total pasivos 174,891 / 191,368; every unbound row goes to
    # its section's others line.
    got, _logs, doc = _shown("hk", "s5_ecopetrol_balance_sheet")
    assert _row(doc, "Efectivo y equivalentes de efectivo").canonical_key == \
        "bs_ca__cash_in_hand_and_at_banks"
    assert _row(doc, "Recursos naturales y del medio ambiente").canonical_key == \
        "bs_nca__other_non_current_assets"
    for period, figures in (("current", (53445, 230692, 284137, 34514, 140377, 174891)),
                            ("prior", (60642, 240702, 301344, 39634, 151734, 191368))):
        shown, calc = got[period]
        for key, printed in zip(("bs_ca__total_current_assets", "bs_nca__total_non_current_assets",
                                 "bs_ca__total_assets", "bs_cl__total_current_liabilities",
                                 "bs_ncl__total_non_current_liabilities",
                                 "bs_cl__total_liabilities"), figures):
            assert calc[key].complete, key
            assert calc[key].value == pytest.approx(printed), (period, key)
            assert shown[key] == pytest.approx(printed), (period, key)


def test_the_spanish_income_statement_is_computed_from_its_lines():
    # p11: utilidad antes de impuesto 18,861 / 30,705; utilidad neta 12,934 / 19,614; a los
    # accionistas 9,029 / 14,935 after the participación no controladora 3,905 / 4,679.
    got, doc = _shown_with_parts("hk", "c_ecopetrol_income_statement")
    assert _row(doc, "Ingresos procedentes de contratos").canonical_key == \
        "sub__face_principal_revenue"
    assert _row(doc, "Participación no controladora").canonical_key == \
        "is_pl__minority_interests_pl"
    for period, (pbt, profit, owners) in (("current", (18861, 12934, 9029)),
                                          ("prior", (30705, 19614, 14935))):
        shown, calc = got[period]
        assert shown["is_pl__profit_loss_before_tax"] == pytest.approx(pbt)
        assert rollups.check_status(calc["is_pl__profit_loss_before_tax"], pbt) == "agrees"
        assert shown["is_pl__profit_loss_bef_extraord_items"] == pytest.approx(profit)
        assert shown["is_pl__profit_for_the_year"] == pytest.approx(owners)


def test_the_spanish_other_comprehensive_income_goes_to_its_others_line():
    # p12: otros resultados integrales, neto de impuestos (2,332) / 3,043.
    got, _logs, doc = _shown("hk", "c_ecopetrol_other_comprehensive_income")
    assert _row(doc, "Diferencia en cambio en conversión").canonical_key == \
        "is_oci__other_equity_and_reserves_adj"
    assert got["current"][0]["is_oci__total_other_comprehensive_income"] == pytest.approx(-2332)
    assert got["prior"][0]["is_oci__total_other_comprehensive_income"] == pytest.approx(3043)


def test_the_spanish_cash_flow_totals_bind_their_lines():
    # p14: operación 33,342 / 45,127, inversión (17,912) / (22,034), financiación (17,365) /
    # (22,687), efectivo al final del año 10,694 / 14,054.
    got, _logs, _doc = _shown("hk", "c_ecopetrol_cash_flow")
    for period, figures in (("current", (33342, -17912, -17365, 10694)),
                            ("prior", (45127, -22034, -22687, 14054))):
        shown, _calc = got[period]
        for key, printed in zip(("cf_oper_indirect__cash_flows_oper_activ_indirect",
                                 "cf_investing__cash_flows_from_invest_activities",
                                 "cf_financing__cash_flows_from_finance_activities",
                                 "cf_financing__end_of_period_cash_and_cash_equiv"), figures):
            assert shown[key] == pytest.approx(printed), (period, key)


@pytest.mark.parametrize("set_name", ["indas", "icon", "usgaap"])
def test_the_add_block_reads_only_the_active_sets_cost_magnitudes(set_name):
    # On every template the marker is read off the active template's own `cost_magnitude_children`,
    # never a key list: a set that spends no cost by its magnitude marks nothing.
    from tests.test_code_fixes_hold_on_every_template import _template

    from app.stages.normalize import _cost_magnitude_keys

    class _Ctx:
        template_def = _template(set_name)

    costs = _cost_magnitude_keys(_Ctx())
    doc, _logs = _run(set_name, "r3c_moutai_consolidated_income_statement", normalise=True)
    for li in doc.line_items:
        if any(PRINTED_SIGNED_FLAG in ev.confidence.flags for ev in li.values.values()):
            assert li.canonical_key in costs
