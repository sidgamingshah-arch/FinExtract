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

from app.core.models.enums import Basis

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


def _revenue_note_part(key: str, words=None):
    """The shipped part, found BY MEANING (its `note_terms`, as the stage finds it), resolved by its
    own rollup over the real p144 note 44 page, or over that page's words as given."""
    import json

    from app.services import note_sourced
    from app.services.notes_extract import extract_note_tables
    from app.services.row_reconstruct import Word, in_force_rules
    from app.core.models.geometry import BBox
    from tests.b2_page import fixture
    from tests.test_code_fixes_hold_on_every_template import _set

    item = next(i for i in _set("hk").items if i.key == key)
    words = words if words is not None else json.loads(json.dumps(fixture("s6_moutai_revenue_note")["words"]))
    scope, norm = in_force_rules()
    tables = extract_note_tables([Word(text=t, bbox=BBox(x0=a, y0=b, x1=c, y1=d))
                                  for t, a, b, c, d in words],
                                 page_index=0, document_id="fixture", source_kind="native",
                                 scope=scope, normalisation=norm, carry_note=None)
    hits = note_sourced.select_rows(item, tables, {"current", "prior"})
    return item, {slot: amount for slot, (amount, _rows) in
                  note_sourced.resolve(hits, item.rollup).items()}


def test_the_english_other_business_row_is_the_other_business_part():
    # p144, note 44 '(1) Operating revenue and operating costs': 'Primary business 168,774,585,187.65
    # / 170,611,838,052.02', 'Other business 63,517,327.14 / 287,314,224.32', 'Total
    # 168,838,102,514.79 / 170,899,152,276.34'; table (2), the breakdown, repeats 'Other business
    # 63,517,327.14 86,377,431.32' (revenue and COST of 2025). The part is the (1) row, once.
    item, got = _revenue_note_part("sub__revenue_note_other_business_revenue")
    assert item.parent == "is_pl__other_operating_income"
    assert got == {("consolidated", "current"): Decimal("63517327.14"),
                   ("consolidated", "prior"): Decimal("287314224.32")}
    # …and Sales(Revenues) is the Primary business row.
    principal, got = _revenue_note_part("sub__revenue_note_principal_revenue")
    assert principal.parent == "is_pl__sales_revenues"
    assert got == {("consolidated", "current"): Decimal("168774585187.65"),
                   ("consolidated", "prior"): Decimal("170611838052.02")}


def test_an_ifrs_revenue_note_with_an_other_businesses_segment_is_not_the_other_business_part():
    # Review R3: the same real page, its note and rows renamed as an IFRS revenue note prints them
    # ('Revenue from contracts with customers', a segment 'Other businesses'), cut before table
    # (2). That segment revenue is inside the face's Revenue already; read into Other Operating
    # Income it would be counted twice. The CAS note is 'operating revenue' (营业收入), and its row
    # is 'Other business', singular.
    import json

    from tests.b2_page import fixture

    words = json.loads(json.dumps(fixture("s6_moutai_revenue_note")["words"]))
    cut = next(i for i in range(len(words)) if words[i][0] == "(2)")
    words = words[:cut]
    renames = [(["44.", "Operating", "revenue", "and", "operating", "costs"],
                ["5.", "Revenue", "from", "contracts", "with", "customers"]),
               (["(1)", "Operating", "revenue", "and", "operating", "costs"],
                ["(a)", "Disaggregation", "of", "revenue", "by", "segment"]),
               (["Primary", "business"], ["Property", "development"]),
               (["Other", "business"], ["Other", "businesses"])]
    for old, new in renames:
        at = next(i for i in range(len(words)) if [w[0] for w in words[i:i + len(old)]] == old)
        for j, text in enumerate(new):
            words[at + j][0] = text
    _item, got = _revenue_note_part("sub__revenue_note_other_business_revenue", words)
    assert got == {}

def test_the_english_parent_company_chapter_holds_the_companys_notes():
    # Review P1, p186 / p192 / p193: 'XVIII. Notes to the main items of the parent Company's
    # financial statements' opens the parent company's notes (1. Accounts receivable ...), note 4
    # 'Operating revenue and operating costs' prints 'Primary business 98,259,160,287.86 /
    # 94,221,119,876.28' and 'Other business 59,369,800.87 / 305,616,960.13', and 'XIX.
    # Supplementary information' ends the chapter. The company's notes are read as the company's,
    # as 十九、母公司财务报表主要项目注释 is on a Chinese filing, so the standalone basis splits its
    # revenue the way the consolidated one does; their bare numbers stay as printed.
    from app.services import note_sourced
    from app.services.notes_extract import extract_note_tables
    from app.services.row_reconstruct import in_force_rules
    from tests.b2_page import words
    from tests.test_code_fixes_hold_on_every_template import _set

    scope, norm = in_force_rules()
    chapter, carry, tables = [None, 0, "", None, 0], None, []
    for index, name in enumerate(("fix_moutai_parent_notes_heading",
                                  "fix_moutai_parent_revenue_note",
                                  "fix_moutai_parent_notes_end")):
        opened: list = []
        tables += extract_note_tables(words(name), page_index=index, document_id="fixture",
                                      source_kind="native", scope=scope, normalisation=norm,
                                      carry_note=carry, chapter=chapter, open_out=opened)
        carry = opened[-1] if opened else None
    by_title = {(t.note_number, t.title): t.basis for t in tables}
    assert by_title[("2", "Others")] is None                       # XVII, above the heading
    assert by_title[("1", "Accounts receivable")] == Basis.STANDALONE
    assert by_title[("4", "Operating revenue and operating costs")] == Basis.STANDALONE
    assert by_title[("5", "Investment income")] == Basis.STANDALONE
    assert by_title[("1", "Details of current non-recurring profit and loss")] is None   # XIX
    expected = {"sub__revenue_note_other_business_revenue": ("59369800.87", "305616960.13"),
                "sub__revenue_note_principal_revenue": ("98259160287.86", "94221119876.28")}
    for key, (current, prior) in expected.items():
        item = next(i for i in _set("hk").items if i.key == key)
        hits = note_sourced.select_rows(item, tables, {"current", "prior"})
        got = {slot: amount for slot, (amount, _rows) in
               note_sourced.resolve(hits, item.rollup).items()}
        assert got == {("standalone", "current"): Decimal(current),
                       ("standalone", "prior"): Decimal(prior)}, key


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


def test_the_spanish_working_capital_rows_bind_their_own_lines():
    # Review P2, p14: under 'Cambios netos en operación con activos y pasivos:' the seven
    # working-capital movements bind the section's specific lines, not Other Non-Cash Adjs. The
    # non-cash adjustments other than tax and depreciation add to 8,871 / 6,782, and the operating
    # total is still its formula, 33,342 / 45,127.
    got, _logs, doc = _shown("hk", "c_ecopetrol_cash_flow")
    for caption, key in (
            ("Cuentas comerciales y otras cuentas por cobrar", "cf_oper_indirect__chg_in_trade_receivables"),
            ("Inventarios", "cf_oper_indirect__chg_in_inventories"),
            ("Cuentas comerciales y otras cuentas por pagar", "cf_oper_indirect__chg_in_trade_payables"),
            ("Activos y pasivos por impuestos corrientes", "cf_oper_indirect__chg_in_taxes_payable"),
            ("Provisiones corrientes por beneficios a empleados",
             "cf_oper_indirect__chg_in_other_current_liab"),
            ("Provisiones y contingencias", "cf_oper_indirect__chg_in_provisions"),
            ("Otros activos y pasivos", "cf_oper_indirect__chg_in_other_wkng_capital_items")):
        assert _row(doc, caption).canonical_key == key, caption
    # The non-cash expense above the banner stays an adjustment to profit.
    assert _row(doc, "Gasto por provisiones y contingencias").canonical_key == \
        "cf_oper_indirect__other_non_cash_adjs_oper"
    for period, (other, receivables, payables, cfo) in (("current", (8871, 296, -1290, 33342)),
                                                        ("prior", (6782, 9052, -1275, 45127))):
        shown, calc = got[period]
        assert shown["cf_oper_indirect__other_non_cash_adjs_oper"] == pytest.approx(other)
        assert shown["cf_oper_indirect__chg_in_trade_receivables"] == pytest.approx(receivables)
        assert shown["cf_oper_indirect__chg_in_trade_payables"] == pytest.approx(payables)
        assert calc["cf_oper_indirect__cash_flows_oper_activ_indirect"].complete
        assert shown["cf_oper_indirect__cash_flows_oper_activ_indirect"] == pytest.approx(cfo)


def _add_block_rows(doc, costs) -> set[str]:
    """The captions of the rows printed inside an "Add:" block, read off the page as printed (lead
    "Add:", up to the numbered "III." line), that the set binds to a cost-magnitude line."""
    import re

    inside, out = False, set()
    for li in sorted(doc.line_items, key=lambda li: li.ordinal):
        label = li.source_label or ""
        if re.match(r"^\W*(?:[IVX]+\s*\.|less\s*:)", label, re.IGNORECASE):
            inside = False
        if re.match(r"^\W*add\s*:", label, re.IGNORECASE):
            inside = True
        if inside and li.canonical_key in costs:
            out.add(label)
    return out


def _flagged(doc) -> set[str]:
    return {li.source_label for li in doc.line_items
            if any(PRINTED_SIGNED_FLAG in ev.confidence.flags for ev in li.values.values())}


@pytest.mark.parametrize("set_name", ["hk", "indas", "icon", "usgaap"])
def test_the_add_block_reads_only_the_active_sets_cost_magnitudes(set_name):
    # On every template the marker is read off the active template's own `cost_magnitude_children`,
    # never a key list: exactly the Add-block rows the set binds to one of them are marked, and a
    # set that spends no cost by its magnitude (US GAAP) marks nothing. On the HK set that is the
    # p81 'Credit impairment loss' row alone ('Selling expenses' is above the block).
    from tests.test_code_fixes_hold_on_every_template import _template

    from app.stages.normalize import _cost_magnitude_keys

    class _Ctx:
        template_def = _template(set_name)

    costs = _cost_magnitude_keys(_Ctx())
    doc, _logs = _run(set_name, "r3c_moutai_consolidated_income_statement", normalise=True)
    assert _flagged(doc) == _add_block_rows(doc, costs)
    if set_name == "hk":
        assert _flagged(doc) == {"Credit impairment loss"}
    if not costs:
        assert _flagged(doc) == set()


# ── Review R1 / R2: the "Add:" block across a page break, and past a "Net ..." row ─────────────────

def _pages_shown(set_name: str, *names: str):
    from app.api.routes.extractions import _serialize_rows
    from app.services.working_view import build_working_view
    from tests.test_code_fixes_hold_on_every_template import _set, _template

    doc, logs = _run(set_name, *names, normalise=True)
    rows = _serialize_rows(doc, build_working_view(_set(set_name)))
    basis = next(v["basis"] for r in rows for v in r["values"])
    return {period: rollups.evaluate_rows(_template(set_name), rows, basis, period)
            for period in ("current", "prior")}, logs, doc


def _variant(tmp_path, monkeypatch, name: str, pages: list[list]) -> list[str]:
    """The real page's words as given, one fixture per page, read from a folder of their own."""
    import json

    import tests.b2_page as b2_page

    source = json.loads((b2_page.FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    names = []
    for i, words in enumerate(pages):
        (tmp_path / f"{name}__{i}.json").write_text(json.dumps(dict(source, words=words)),
                                                    encoding="utf-8")
        names.append(f"{name}__{i}")
    monkeypatch.setattr(b2_page, "FIXTURES", tmp_path)
    return names


def test_a_page_break_inside_the_add_block_does_not_close_it():
    # 河钢股份 000709 2024, consolidated income statement: 加：其他收益 541,118,945.69 and 投资收益 are
    # printed at the foot of page index 85, and 信用减值损失 27,075,719.69 / -85,480,110.92 and
    # 资产减值损失 at the top of page index 86. The block runs on to them.
    doc, logs = _run("hk", "fix_hesteel_income_statement_page1",
                     "fix_hesteel_income_statement_page2", normalise=True)
    assert _flagged(doc) == {"信用减值损失（损失以“-”号填列）", "资产减值损失（损失以“-”号填列）"}
    assert any("row_printed_signed_in_an_add_block page=1" in line for line in logs)


def _moutai_bad_debt(calc):
    return _component(calc["is_pl__net_operating_profit"], "is_pl__bad_debt_expense")


def test_the_english_add_block_split_across_two_pages_still_adds_the_reversal(tmp_path,
                                                                              monkeypatch):
    # Review R1: the real p81 face, broken into two pages before 'Investment income (or less:
    # losses)', as 000709's face breaks. The 2025 reversal 17,234,379.37 still adds.
    from tests.b2_page import fixture

    words = fixture("r3c_moutai_consolidated_income_statement")["words"]
    at = next(i for i in range(len(words))
              if [w[0] for w in words[i:i + 2]] == ["Investment", "income"])
    names = _variant(tmp_path, monkeypatch, "r3c_moutai_consolidated_income_statement",
                     [words[:at], words[at:]])
    got, _logs, doc = _pages_shown("hk", *names)
    assert _flagged(doc) == {"Credit impairment loss"}
    for period, printed in (("current", 17234379.37), ("prior", -23248436.03)):
        part = _moutai_bad_debt(got[period])
        assert not part.as_magnitude
        assert part.contribution == pytest.approx(printed)


def test_a_net_caption_inside_the_add_block_does_not_close_it(tmp_path, monkeypatch):
    # Review R2: the real p81 face with its fair-value row captioned as a translation may print it,
    # 'Net gains from fair value changes (or less: losses)' 76,162,597.66 / 60,980,724.35 — above
    # the credit-impairment row, as 净敞口套期收益 'Net exposure hedging gains' is on every CAS face.
    import json

    from tests.b2_page import fixture

    words = json.loads(json.dumps(fixture("r3c_moutai_consolidated_income_statement")["words"]))
    old = ["Gains", "on", "changes", "in", "fair", "value"]
    at = next(i for i in range(len(words)) if [w[0] for w in words[i:i + len(old)]] == old)
    for j, text in enumerate(["Net", "gains", "from", "fair", "value", "changes"]):
        words[at + j][0] = text
    names = _variant(tmp_path, monkeypatch, "r3c_moutai_consolidated_income_statement", [words])
    got, _logs, doc = _pages_shown("hk", *names)
    assert any((li.source_label or "").startswith("Net gains from fair value changes")
               for li in doc.line_items)
    assert "Credit impairment loss" in _flagged(doc)
    for period, printed in (("current", 17234379.37), ("prior", -23248436.03)):
        part = _moutai_bad_debt(got[period])
        assert not part.as_magnitude
        assert part.contribution == pytest.approx(printed)
