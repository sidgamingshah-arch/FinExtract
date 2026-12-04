"""fix-all r4 lane A: rows Mukand 2024-25 prints that were not read, and why — each decided by the
page's own layout, never by comparing with a printed total (the printed totals are only the checks).

(A1) The shifted font, padded. On a justified line the extractor puts a real space into a wide gap
     between two words of the shifted font, and the test of "shifted codes only" refused the span:
     '(h) Expenditure Transferred to Capital Accounts / Capital Work-in-Progress' (standalone profit
     and loss, sheet 120) stayed undecoded and its prior-year (1.06) reached no line.
(A2) A numbered list printed straight over its total holds that total's parts: the working-capital
     list '(1)' … '(13)' over 'Net Working Capital changes' (standalone cash flow, sheet 122), which
     the mainland sub-enumeration test refused. And a "Less:" row that prints a bare figure in one
     column and a bracketed one in the other keeps its signs on every filing ('Less : Direct taxes
     paid (net of refunds) 8.65 / (2.37)').
(A3) A part a subtotal counts only where it is printed above it — assets held for sale under total
     current assets — is left out where the layout prints it below: in the section reconciliation
     as in the rollup, and also where the total printed over it binds no line ('Total (B)').

Every page here is a real page (tests/fixtures/b2/).
"""
from __future__ import annotations

import copy
import json
from decimal import Decimal

import pytest

from tests.b2_page import FIXTURES
from tests.test_an_ind_as_income_statement_total_is_its_formula import _shown
from tests.test_code_fixes_hold_on_every_template import _line, _run


# ── (A1) a shifted-font span padded with real spaces ──────────────────────────────────────────────

def _bands():
    raw = json.loads((FIXTURES / "xa_mukand_padded_shifted_spans.json").read_text())
    return {b["sheet"]: b for b in raw["bands"]}


def _words(band, *, trace: bool = True) -> list[str]:
    from app.services.pdf_extract import _words_from_raw, shifted_fonts

    spans = copy.deepcopy(band["spans"])
    unmapped = frozenset((round(a, 1), round(b, 1)) for a, b in band["unmapped"]) if trace else None
    return [w[4] for w in _words_from_raw([{"lines": [{"spans": spans}]}], shifted_fonts(spans),
                                          unmapped)]


def test_a_shifted_span_the_extractor_padded_with_spaces_is_decoded():
    # Sheet 120: '\x03([SHQGLWXUH\x03 7UDQVIHUUHG\x03 WR\x03 …' — the real U+0020 after each code-3
    # space is the extractor's padding, not a glyph of the font (the text trace has none there).
    got = _words(_bands()[120])
    assert got[:8] == ["(h)", "Expenditure", "Transferred", "to", "Capital", "Accounts", "/", "-"]
    assert got[-1] == "(1.06)"


def test_a_real_code_32_glyph_of_the_shifted_font_is_its_equals_sign():
    # Sheet 167: 'Equity = Equity Capital + Other Equity'. The '=' is a glyph of code 32 (it is in the
    # text trace), which reads as a space until decoded.
    got = _words(_bands()[167])
    assert got[-7:] == ["Equity", "=", "Equity", "Capital", "+", "Other", "Equity"]


def test_with_no_text_trace_a_padded_span_is_left_as_printed():
    got = _words(_bands()[120], trace=False)
    assert "Expenditure" not in got and "([SHQGLWXUH" in got


def test_the_dict_shape_keeps_the_padding_as_spaces():
    from app.services.pdf_extract import unshift_spans

    band = _bands()[120]
    spans = [{"font": s["font"], "origin": s["origin"], "text": "".join(c["c"] for c in s["chars"])}
             for s in band["spans"]]
    unmapped = frozenset((round(a, 1), round(b, 1)) for a, b in band["unmapped"])
    unshift_spans(spans, unmapped=unmapped)
    assert spans[2]["text"].split() == ["Expenditure", "Transferred", "to", "Capital", "Accounts",
                                        "/"]


@pytest.mark.parametrize("set_name", ("hk", "indas"))
def test_the_prior_years_capitalised_expenditure_is_read_into_an_expense_line(set_name):
    # 'V Profit before Tax (III) - (IV)' 129.16 / 127.04 is the check; without the (1.06) the
    # formula read 125.98 for the prior year.
    row = _line(_run(set_name, "xa_mukand_standalone_income_statement_decoded", normalise=True)[0],
                "(h) Expenditure Transferred to Capital Accounts /")
    assert row.canonical_key and "engine_unclassified_face" not in row.confidence.flags
    assert {ev.period_label: ev.value for ev in row.values.values()} == {"prior": Decimal("-1.06")}


def test_the_ind_as_profit_before_tax_is_its_formula_over_the_row():
    got, _, _ = _shown("indas", "xa_mukand_standalone_income_statement_decoded")
    assert got["prior"][0]["is_pl__total_expenses"] == pytest.approx(5063.53)
    assert got["prior"][0]["is_pl__profit_loss_before_tax"] == pytest.approx(127.04)
    assert got["current"][0]["is_pl__profit_loss_before_tax"] == pytest.approx(129.16)


# ── (A2) a numbered list over its total; a "Less:" row printing both signs ─────────────────────────

WORKING_CAPITAL = 13


@pytest.mark.parametrize("set_name", ("hk", "indas", "icon"))
def test_a_numbered_list_printed_over_its_total_is_swept_whatever_its_numbers(set_name):
    from app.stages.normalize import ARITHMETIC_PARTS_FLAG

    doc, _ = _run(set_name, "xa_mukand_standalone_cash_flow_decoded", normalise=True)
    rows = [li for li in doc.line_items if (li.source_label or "").startswith("(")
            and "Increase" in (li.source_label or "")]
    assert len(rows) == WORKING_CAPITAL
    for li in rows:
        assert ARITHMETIC_PARTS_FLAG in li.confidence.flags, li.source_label
        assert "residual_ineligible:sub-enumerated component" not in li.confidence.flags


@pytest.mark.parametrize("set_name", ("hk", "indas"))
def test_the_operating_cash_flow_is_its_formula_over_every_row_printed(set_name):
    # 'Net Cash Inflow from Operating Activities 168.42 / 91.21' is the check.
    got, _, _ = _shown(set_name, "xa_mukand_standalone_cash_flow_decoded")
    key = "cf_oper_indirect__cash_flows_oper_activ_indirect"
    assert got["current"][0][key] == pytest.approx(168.42)
    assert got["prior"][0][key] == pytest.approx(91.21)


def test_a_list_that_does_not_open_on_its_first_item_is_left_alone():
    from app.stages.normalize import _list_number

    class Row:
        def __init__(self, label):
            self.source_label = label

    assert _list_number(Row("(1) (Increase)/Decrease in Trade Receivables")) == 1
    assert _list_number(Row("(13) Increase/(Decrease) in Others Financial Liabilities")) == 13
    assert _list_number(Row("(Increase)/Decrease in inventories")) is None
    assert _list_number(Row("2024-25")) is None


# ── (A3) a part printed below the subtotal that counts it only above ──────────────────────────────

def test_the_section_reconciliation_reads_the_subtotals_position_rule():
    from app.schemas.loader import load_template
    from app.services.structural_checks import section_relations
    from app.services.working_view import build_working_view
    from tests.test_code_fixes_hold_on_every_template import _set, _template

    rels = {r.id: r for r in section_relations(load_template(_template("indas")),
                                               build_working_view(_set("indas")))}
    rel = rels["section_reconciliation:bs_ca"]
    assert rel.target == "bs_ca__total_current_assets"
    assert rel.counted_above == {"bs_ca__assets_related_to_disc_ops": "bs_ca__total_current_assets"}


def test_held_for_sale_printed_under_an_unbound_section_total_is_outside_it():
    # Standalone (sheet 119): 'Total (B) 2,690.22 / 2,357.54', then '(C) Assets Held for Sale 7.57 /
    # 23.24', then 'Total - Assets 3,534.74 / 3,031.51'. The two totals are the checks.
    got, _, _ = _shown("indas", "xt_mukand_standalone_balance_sheet")
    for period, tca, ta in (("current", 2690.22, 3534.74), ("prior", 2357.54, 3031.51)):
        shown = got[period][0]
        assert shown["bs_ca__total_current_assets"] == pytest.approx(tca)
        assert shown["bs_ca__total_assets"] == pytest.approx(ta)


def test_the_checks_leave_it_out_where_the_formula_does():
    # The same page's checks: total assets = non-current + current (stood in through their printed
    # parts, the held for sale outside the current assets) + the held for sale added below.
    from app.schemas.loader import load_template
    from app.services.structural_checks import evaluate_structure
    from app.services.working_view import build_working_view
    from tests.test_code_fixes_hold_on_every_template import _set, _template

    doc, _ = _run("indas", "xt_mukand_standalone_balance_sheet", normalise=True)
    report = evaluate_structure(load_template(_template("indas")), doc.line_items,
                                ontology=build_working_view(_set("indas")))
    got = {(r.rule_id, r.scope_key): r.status.value if hasattr(r.status, "value") else r.status
           for r in report.results}
    for period in ("current", "prior"):
        assert got[("rollup:bs_ca__total_assets", f"standalone/{period}")] == "pass"


def test_held_for_sale_printed_above_a_bound_section_total_stays_inside_it():
    # Hindustan Unilever 2024-25 standalone (sheet 143): an uncaptioned subtotal 20,876 / 20,284,
    # then 'Assets held for sale 23 / 12', then 'Total - Current assets (B) 20,899 / 20,296', which
    # counts it. A row is bound to the anchor there, so its position alone decides.
    got, _, _ = _shown("indas", "xa_hul_standalone_balance_sheet_assets")
    assert got["current"][0]["bs_ca__total_current_assets"] == pytest.approx(20899)
    assert got["prior"][0]["bs_ca__total_current_assets"] == pytest.approx(20296)
