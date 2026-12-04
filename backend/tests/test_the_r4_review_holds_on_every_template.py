"""fix-all r4 review: what the round-4 lanes moved, held on every template.

The user's rules: a total "has to be computed from its sub line items", printed figures are only
checks, and "these line items should go into others of the relevant sections" (a printed face row
no line reads goes to the others line of the section it is printed in). The review found where the
lanes' new rules reached further than that:

* R1/F3 — a credit printed among the charges below the EBITDA stays in the block's leftover (other
  expenses) and is counted where it is printed, below the total expenses row; it is itemised on the
  line that holds it.
* CR1 — a printed profit (gross profit, operating income, income before income taxes, net income, a
  figure per common share) is a total, never a part of a leftover line, on every income statement.
* CR2 — only a total of the banner's own section closes the banner.
* CR3 — a printed row that returns to its own leftover line by its exact caption keeps its score.
* F1 — a subtotal that does not reach a leftover line is not its section's total.
* CR4 — the conditions of lane A's rules that no test pinned.

Every page here is a real page: tests/fixtures/b2 (the words or spans `pdf_extract` reads), through
each set's own mapping, residual and sign stages.
"""
from __future__ import annotations

import copy
import json
from decimal import Decimal

import pytest

from app.core.models import DocumentModel
from app.core.models.enums import PrintedIn
from app.services import review_state
from tests.b2_page import FIXTURES, fixture, read
from tests.face_row_harness import face
from tests.test_a_10k_income_statement_total_is_its_formula import _shown
from tests.test_code_fixes_hold_on_every_template import _ctx, _run


def _row(doc, caption: str):
    hits = [li for li in doc.line_items if (li.source_label or "").startswith(caption)]
    assert hits, caption
    return hits[0]


def _in_review(li) -> bool:
    return (review_state.REVIEW_FLAG in li.confidence.flags
            or any(review_state.REVIEW_FLAG in ev.confidence.flags for ev in li.values.values())
            or (li.confidence.mapping or 0) < 0.8)


def _doc(*pages: str) -> DocumentModel:
    items, sources = [], []
    for i, name in enumerate(pages):
        got, _ = read(name, page_index=i)
        for li in got:
            li.printed_in = PrintedIn.FACE
        items += got
        sources.append(face(fixture(name)["statement"], i))
    for i, li in enumerate(items):
        li.ordinal = i
    doc = DocumentModel(filename="f.pdf")
    doc.pages = sources
    doc.line_items = items
    return doc


def _run_with_ctx(set_name: str, page: str):
    """`_run`, keeping the context (the residual stage writes its itemisation there)."""
    from app.stages.map_ontology import MapOntologyStage
    from app.stages.normalize import NormalizeStage
    from app.stages.residual import ResidualStage

    doc, logs = _doc(page), []
    ctx = _ctx(set_name, logs)
    MapOntologyStage().run(doc, ctx)
    ResidualStage().run(doc, ctx)
    NormalizeStage().run(doc, ctx)
    return doc, ctx


# ── R1/F3: the credit below the total expenses ────────────────────────────────────────────────────

@pytest.mark.parametrize("fixture_name,figures", [
    ("fix_laurus_income_statement", ("-6.57", "-15.17")),               # consolidated, sheet 137
    ("xb_laurus_standalone_income_statement", ("-46.57", "-35.37")),    # standalone, sheet 104
])
def test_the_credit_below_the_ebitda_is_itemised_on_the_other_expenses(fixture_name, figures):
    doc, ctx = _run_with_ctx("indas", fixture_name)
    li = _row(doc, "Finance income")
    assert li.canonical_key == "is_pl__other_expenses"
    assert [ev.value for ev in li.values.values()] == [Decimal(f) for f in figures]
    entry = next(e for e in ctx.residual_itemisation if e["residual"] == "is_pl__other_expenses")
    swept = [c for c in entry["components"] if c.get("below_cut")]
    assert [c["source_row_label"] for c in swept] == ["Finance income"]
    # …and the other income line holds only the face's own 'Other income' row.
    income = next(e for e in ctx.residual_itemisation if e["residual"] == "is_pl__other_income")
    assert {c["source_row_label"] for c in income["components"]} == {"Other income"}


def test_a_part_printed_below_its_anchor_enters_as_its_anchor_does():
    # The profit before exceptional items and tax spends the total expenses as a magnitude; a part
    # of the other expenses printed below the total expenses row enters the way that total does, so
    # the credit (6.57) raises the profit: 6,861.28 - 5,035.19 - 480.05 + 6.57 - 170.73 = 1,181.88.
    got, _logs, _doc = _shown("indas", "fix_laurus_income_statement")
    shown, calc = got["current"]
    assert shown["is_pl__profit_before_exceptional_items_and_tax"] == pytest.approx(1181.88)
    parts = {c.canonical_key: c for c in calc["is_pl__profit_before_exceptional_items_and_tax"]
             .components if c.canonical_key == "is_pl__other_expenses"}
    assert parts["is_pl__other_expenses"].value == pytest.approx(-6.57)
    assert parts["is_pl__other_expenses"].sign == -1


@pytest.mark.parametrize("fixture_name,total_expenses", [
    # Faces that print no charge below their total expenses row: nothing moves.
    ("s5_asianpaints_income_statement", 28887.62),
    ("fix_hul_income_statement", 50020.0),
])
def test_a_face_with_no_row_below_its_total_expenses_is_unchanged(fixture_name, total_expenses):
    got, _logs, _doc = _shown("indas", fixture_name)
    assert got["current"][0]["is_pl__total_expenses"] == pytest.approx(total_expenses)


# ── CR1: a printed profit is no part of a leftover line ───────────────────────────────────────────

@pytest.mark.parametrize("fixture_name,captions", [
    # Lucky Cement 2026 (sheet 288): swept into Others it took the ICON profit before tax from
    # -14,560,032 to -139,318,859.
    ("s3_lucky_income_statement", ("Gross Profit",)),
    # Ahold Delhaize 2025 (sheet 211).
    ("s6_ahold_income_statement", ("Income before income taxes", "Net income")),
    # Siemens 2025: the results and both OCI block lines.
    ("siemens_2025_income_statement", ("Income from continuing operations before",
                                       "Items that will not be reclassified",
                                       "Items that may be reclassified")),
    # Madrigal 2025 (sheet 6): a loss from operations and a loss per common share.
    ("xc_madrigal_operations", ("Loss from operations", "Basic and diluted net loss per common")),
])
def test_a_printed_profit_is_not_swept_into_an_icon_leftover(fixture_name, captions):
    doc, _logs = _run("icon", fixture_name, normalise=True)
    for caption in captions:
        li = _row(doc, caption)
        assert li.canonical_key not in ("pl_icon__sga_others", "pl_icon__misc_income"), caption
        assert any(f.startswith("residual_ineligible:printed result(") for f in
                   li.confidence.flags), (caption, li.confidence.flags)


def test_lucky_cements_icon_others_hold_its_charges_only():
    got, _logs, _doc = _shown("icon", "s3_lucky_income_statement")
    assert got["current"][0]["pl_icon__profit_before_tax"] == pytest.approx(-8013832)


@pytest.mark.parametrize("set_name,fixture_name,caption", [
    # The same caption test on the Ind AS set: Siemens 2025 'Income from continuing operations
    # before income taxes' was swept into the other expenses.
    ("indas", "siemens_2025_income_statement", "Income from continuing operations before"),
    # …and on the HK set: Madrigal's loss per common share into the other non-operating items.
    ("hk", "xc_madrigal_operations", "Basic and diluted net loss per common"),
])
def test_a_printed_profit_is_not_swept_on_any_template(set_name, fixture_name, caption):
    doc, _logs = _run(set_name, fixture_name, normalise=True)
    li = _row(doc, caption)
    assert li.confidence.method != "residual", li.canonical_key


def test_an_income_from_investments_is_still_a_part():
    # OMV 2025 'Net income from equity-accounted investments' is a part (the share of their
    # results), not a printed result: it is still swept on the HK set.
    doc, _logs = _run("hk", "s4_omv_income_statement", normalise=True)
    li = _row(doc, "Net income from equity-accounted investments")
    assert li.canonical_key == "is_pl__other_operating_expenses"


# ── CR2: a banner is closed by its own section's total ────────────────────────────────────────────

def test_an_unbound_total_of_another_section_closes_no_banner():
    # Asian Paints 2025-26 (sheet 232) read on the HK set, every row under one garbled banner
    # ('REVENUE FROM OPERATIONS PROFIT ATTRIBUTABLE TO'): 'Total Income (I)' does not name that
    # banner's section, so the rows below it keep it, and none reaches the other operating
    # expenses (the EBITDA, an EPS figure and four charges did).
    doc, _logs = _run("hk", "s3_asian_paints_income_statement", normalise=True)
    assert not [li.source_label for li in doc.line_items
                if li.canonical_key == "is_pl__other_operating_expenses"]


def test_a_banner_of_a_section_with_no_leftover_line_is_not_closed():
    # MediaTek 2025 on the Ind AS set: 'Total non-operating income and expenses' closes its own
    # 'Non-operating income and expenses' banner, a section with no leftover line. Closing it handed
    # 'Net income before income tax' and 'Income tax expense' to the structure signals, which put
    # them into the other comprehensive income items; under their banner they stay in review.
    doc, _logs = _run("indas", "s5_mediatek_income_statement", normalise=True)
    for caption in ("Net income before income tax", "Income tax expense"):
        li = _row(doc, caption)
        assert li.canonical_key != "is_oci__other_comprehensive_income_items", caption


@pytest.mark.parametrize("fixture_name", ["r3c_moutai_consolidated_income_statement",
                                          "s3_moutai_income_statement"])
def test_a_total_printed_as_its_own_banner_opens_its_block(fixture_name):
    # Kweichow Moutai 2024 'I. Total operating revenue' heads its block ('Including: Operating
    # revenue', 'Interest income' under it): the total is its own banner, so it opens the income
    # section, and its first 'Interest income' is still other income on the Ind AS set.
    doc, _logs = _run("indas", fixture_name, normalise=True)
    assert _row(doc, "Interest income").canonical_key == "is_pl__other_income"


def test_a_total_of_its_own_section_still_closes_it():
    # HCLTech 2025-26 (sheet 299): 'Total expenses' closes the carried 'II Expenses' banner, so the
    # exceptional rows printed under it are not expenses on ICON.
    from app.stages.residual import _banners_closed_by_an_unbound_total, _printings, _statement_map

    doc, _logs = _run("icon", "e_hcltech_standalone_income_statement", normalise=True)
    _, statement_of = _statement_map(doc)
    ordered = sorted(doc.line_items, key=lambda li: li.ordinal)
    spent = _banners_closed_by_an_unbound_total(ordered, statement_of, _printings(doc) or {})
    assert spent[_row(doc, "One time impact of New labour codes").id] == frozenset({"expenses"})
    assert _row(doc, "Outsourcing costs").id not in spent


# ── CR3 and F1: the ICON leftover lines' own rows, and their sections' totals ─────────────────────

@pytest.mark.parametrize("fixture_name", ["fix_indigo_income_statement", "fix_hul_income_statement"])
def test_the_icon_leftover_lines_keep_their_own_printed_rows_out_of_review(fixture_name):
    doc, _logs = _run("icon", fixture_name, normalise=True)
    for caption, key in (("Other income", "pl_icon__misc_income"),
                         ("Other expenses", "pl_icon__sga_others")):
        li = _row(doc, caption)
        assert li.canonical_key == key
        assert "reported_other" in li.confidence.flags
        assert li.confidence.mapping >= 0.8, (caption, li.confidence.mapping)
        assert not _in_review(li), caption


@pytest.mark.parametrize("fixture_name", ["fix_indigo_income_statement", "fix_hul_income_statement"])
def test_a_subtotal_that_does_not_reach_the_leftover_is_not_its_sections_total(fixture_name):
    # IndiGo 2024-25 (sheet 233): revenue 808,029 + other income 32,953 = total income 840,982. The
    # section rule took the revenue (total operating income) as the income section's total and the
    # finance costs (interest) as the expenses', and reported gaps (775,076, -663,448) that the
    # faces do not have. Neither sums Misc Income or Others: the sections are unreconciled.
    doc, ctx = _run_with_ctx("icon", fixture_name)
    for caption in ("Revenue from operations", "Finance cost"):
        li = _row(doc, caption)
        assert not any(f.startswith("unallocated_gap:") for f in li.confidence.flags), caption
        assert not any(f.startswith("unallocated_gap:") for ev in li.values.values()
                       for f in ev.confidence.flags), caption
        assert not _in_review(li), caption
    for entry in ctx.residual_itemisation:
        if entry["residual"] in ("pl_icon__sga_others", "pl_icon__misc_income"):
            assert {r["status"] for r in entry["reconciliation"]} == {"no_reported_subtotal"}


def test_a_section_whose_closing_total_reaches_its_leftover_is_still_reconciled():
    # Asian Paints 2025-26 on the Ind AS set: the other expenses' own total (total expenses) is
    # printed, and the sweep's reconciliation runs against it as before.
    doc, ctx = _run_with_ctx("indas", "s5_asianpaints_income_statement")
    entry = next(e for e in ctx.residual_itemisation if e["residual"] == "is_pl__other_expenses")
    assert {r["subtotal_key"] for r in entry["reconciliation"]} == {"is_pl__total_expenses"}


# ── CR4: lane A's conditions ──────────────────────────────────────────────────────────────────────

def _plain_bands():
    raw = json.loads((FIXTURES / "xf_mukand_plain_spans_in_a_shifted_font.json").read_text())
    return raw, {tuple(b["y"]): b for b in raw["bands"]}


def _band_words(raw, band) -> list[str]:
    from app.services.pdf_extract import _words_from_raw

    spans = copy.deepcopy(band["spans"])
    unmapped = frozenset((round(a, 1), round(b, 1)) for a, b in band["unmapped"])
    return [w[4] for w in _words_from_raw([{"lines": [{"spans": spans}]}],
                                          frozenset(raw["page_shifted_fonts"]), unmapped)]


def test_a_plain_span_in_a_shifted_font_name_stays_as_printed():
    # Mukand 2024-25 sheet 15 (the AGM notice) sets 'MUKAND LIMITED' and 'RESOLVED FURTHER THAT' in
    # Arial-BoldMT, one of the page's shifted font names, in the padded shape (spaces and codes of
    # the shifted range only). Their glyphs are mapped in the text trace, so they are plain text;
    # decoded they would read 'jrh^ka ifjfqba' and 'obplisba croqebo qe^q'.
    raw, bands = _plain_bands()
    assert _band_words(raw, bands[(497.0, 507.0)]) == ["For", "MUKAND", "LIMITED"]
    assert _band_words(raw, bands[(183.0, 193.0)])[:4] == ["RESOLVED", "FURTHER", "THAT", "the"]


def test_a_padded_span_whose_glyphs_are_unmapped_on_the_same_page_is_decoded():
    raw, bands = _plain_bands()
    assert _band_words(raw, bands[(706.0, 715.0)])[:5] == ["Proxies", "submitted", "on", "behalf",
                                                           "of"]


def _numbered(page: str) -> list[str]:
    from app.stages.normalize import ARITHMETIC_PARTS_FLAG, mark_numbered_lists_printed_over_their_total

    doc = _doc(page)
    ctx = _ctx("indas", [])
    mark_numbered_lists_printed_over_their_total(doc, ctx)
    return [li.source_label for li in doc.line_items
            if ARITHMETIC_PARTS_FLAG in li.confidence.flags]


def test_only_a_list_that_opens_on_its_first_item_and_closes_on_a_total_is_marked():
    # Mukand 2024-25 standalone cash flow (sheet 122): '(1)'..'(4)' adjustments run into '(1)
    # Investment Income' (a numbered row, not a total); '(1) Investment Income', '(2) Surplus ...'
    # are followed by 'Operating Profit before Working Capital changes' (no total caption); '(1)
    # Sale of Fixed Assets'..'(3)' run into '(1) Acquisition of Fixed Assets'. Only the working
    # capital list over 'Net Working Capital changes' and the two acquisitions over 'Net Cash
    # (Outflow) / Inflow from Investing Activities' are lists printed over their total.
    got = _numbered("xa_mukand_standalone_cash_flow_decoded")
    assert len(got) == 15
    assert got[:1] == ["(1) (Increase)/Decrease in Trade Receivables"]
    assert got[-2:] == ["(1) Acquisition of Fixed Assets", "(2) Acquisition of Investments"]
    for caption in ("(1) Depreciation", "(4) Actuarial", "(1) Investment Income", "(2) Surplus",
                    "(1) Sale of Fixed Assets", "(3) Sale of Investments"):
        assert not any(c.startswith(caption) for c in got), caption


def test_a_list_that_does_not_open_on_its_first_item_is_left_alone():
    # The same sheet as read before lane A's decode: row (11) stayed in the shifted font, so the
    # rows printed over 'Net Working Capital changes' are '(12)' and '(13)' only, a list that does
    # not open on its first item; and '(1)'..'(10)' run into the undecoded row, which is no total.
    got = _numbered("xt_mukand_standalone_cash_flow")
    assert not any(c.startswith(("(12)", "(13)", "(1) (Increase)")) for c in got), got
