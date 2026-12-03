"""Shared code read on every template's own line-item set (fix-all, cross-template round).

The fix-all round was measured on the HK template; each filing was then run on the template made
for its regime (Ind AS, ICON, US GAAP), and shared code that read HK keys or HK layouts moved those
templates. Every page here is a real page of a reference filing, cut as the product's own word
reader reads it (tests/fixtures/b2/*.json), or the raw spans of one (…_spans.json):

* the parts of a line a template prints as one row or as its parts are added, not released as the
  breakdown of a total (Asian Paints on ICON); a total printed below them still keeps the line (BHP);
* a shifted-font page leaves its plain note numbers and list labels as printed (Mukand);
* a balance-sheet section is closed by the active set's own section total (Mukand on Ind AS);
* 'dd-Mon-yy' headings and a restated pair of inner and outer columns are read as one period each
  (Mukand standalone balance sheet and cash flow);
* the sign rules read their lines from the active set (`LineItemSet.sign_keys`);
* the ICON profit before tax is checked against the figures its formulas give (Asian Paints);
* the number of a standard after 'Ind AS -' is caption text (Indigo), and a superscript footnote
  mark is no word of the caption (Petrobras).
"""
from __future__ import annotations

import copy
import json
from functools import cache

import pytest

from app.config import get_settings
from app.core.models import DocumentModel
from app.core.models.enums import PrintedIn
from app.core.stage import PipelineContext
from tests.b2_page import FIXTURES, fixture, read, row, rows
from tests.face_row_harness import TEMPLATES, face


@cache
def _set(name: str):
    from app.schemas.line_items import load_line_item_set

    return load_line_item_set(json.loads(
        (TEMPLATES / f"output_csv_{name}_line_items.json").read_text(encoding="utf-8")), resolve=True)


def _template(name: str) -> dict:
    return json.loads((TEMPLATES / f"output_csv_{name}_v1_template.json").read_text(encoding="utf-8"))


def _ctx(name: str, logs: list[str]) -> PipelineContext:
    from app.services.working_view import build_working_view

    ctx = PipelineContext(raw_bytes=b"", settings=get_settings())
    ctx.log = logs.append
    ctx.ontology = build_working_view(_set(name))
    ctx.line_items = _set(name)
    ctx.template_def = _template(name)
    return ctx


def _run(set_name: str, *pages: str, normalise: bool = False):
    """The real pages through the given set's mapping and residual (and normalising) stages."""
    from app.stages.map_ontology import MapOntologyStage
    from app.stages.normalize import NormalizeStage
    from app.stages.residual import ResidualStage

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
    logs: list[str] = []
    ctx = _ctx(set_name, logs)
    MapOntologyStage().run(doc, ctx)
    ResidualStage().run(doc, ctx)
    if normalise:
        NormalizeStage().run(doc, ctx)
    return doc, logs


def _line(doc, caption: str):
    hits = [li for li in doc.line_items if (li.source_label or "") == caption]
    assert hits, f"no row captioned {caption!r}"
    return hits[0]


# ── M1: a line printed alone or as its parts ──────────────────────────────────────────────────────

def _bound_rows(set_name: str, name: str):
    """The real page's rows, each bound by the given set's own matcher to the line its caption
    names (statement gate only), as the ICON runs bind them."""
    from app.services.mapping import OntologyMatcher
    from app.services.working_view import build_working_view

    items, _ = read(name)
    matcher = OntologyMatcher(build_working_view(_set(set_name)))
    for i, li in enumerate(items):
        li.ordinal = i
        li.printed_in = PrintedIn.FACE
        res = matcher.match(li.source_label or "", statement=fixture(name)["statement"], section=None)
        li.canonical_key = res.canonical_key if res is not None else None
    return [li for li in items if li.canonical_key]


def test_the_parts_of_an_icon_line_printed_as_its_parts_are_added():
    # Asian Paints 2025-26 sheet 232 prints 'Revenue from Sale of Products' 35,416.25 and '… of
    # Services' 100.12 with no total, and 'Cost of Materials Consumed' 15,384.05 above 'Purchases of
    # Stock-in-Trade' 4,014.05. ICON has one line for each pair (`printed_alone_is_the_line`); the
    # earlier row was released as a breakdown, and revenue came out 167.29 and PBT -14,028.76.
    from app.stages.map_ontology import MapOntologyStage

    items = _bound_rows("icon", "s3_asian_paints_income_statement")
    doc = DocumentModel(filename="f.pdf")
    doc.pages = [face("profit_and_loss")]
    doc.line_items = items
    logs: list[str] = []
    assert MapOntologyStage._one_total_per_printing(doc, None, _ctx("icon", logs)) == 0
    assert _line(doc, "Revenue from Sale of Products").canonical_key == "pl_icon__gross_sales_total"
    assert _line(doc, "Revenue from Sale of Services").canonical_key == "pl_icon__gross_sales_total"
    assert _line(doc, "Cost of Materials Consumed").canonical_key == "pl_icon__raw_materials"
    assert _line(doc, "Purchases of Stock-in-Trade").canonical_key == "pl_icon__raw_materials"


def test_a_total_printed_below_its_part_still_keeps_the_line():
    # BHP 2026 sheet 131: 'Income tax expense' 7,991 above 'Total taxation expense' 9,388, both read
    # as the HK tax line, which the HK template also marks `printed_alone_is_the_line`.
    from tests.face_row_harness import run as hk_run

    got, _ = read("s3_bhp_income_statement")
    for li in got:
        li.printed_in = PrintedIn.FACE
    doc, logs = hk_run(got, [face("profit_and_loss")])
    tax = [li for li in doc.line_items if li.canonical_key == "is_pl__total_income_tax"]
    assert [li.source_label for li in tax] == ["Total taxation expense"]
    assert any("one_total_per_printing is_pl__total_income_tax" in line for line in logs)


# ── M2: a shifted font leaves plain text alone ──────────────────────────────────────────────────────

def test_a_shifted_font_page_keeps_its_plain_note_numbers_and_labels():
    # Mukand 2024-25 sheet 177, its raw spans: ArialMT is the shifted font, and the same name sets
    # the plain note numbers '6', '7', '11', '16' and the page folio.
    from app.services.pdf_extract import unshift_spans

    raw = json.loads((FIXTURES / "xt_mukand_consolidated_balance_sheet_spans.json").read_text())
    spans = copy.deepcopy(raw["spans"])
    unshift_spans(spans)
    by_raw = {(a["font"], a["text"]): b["text"] for a, b in zip(raw["spans"], spans)}
    for note in ("6", "7", "11", "16", "176"):
        assert by_raw[("ArialMT", note)] == note
    assert by_raw[("ArialMT", "3URSHUW\\\x0f\x033ODQW\x03DQG\x03(TXLSPHQW")] == \
        "Property, Plant and Equipment"
    # The shifted font's brackets are control characters: '(f)' is still decoded.
    assert by_raw[("ArialMT", "\x0bI\x0c")] == "(f)"


@pytest.mark.parametrize("text, plain", [
    ("7", True), ("11", True), ("2024-25", True), ("0.00%", True), ("II.", True), ("IV", True),
    ("(A)", True), ("(1)", True), ("125.19", True), ("(122.33)", True), ("-", True),
    (".", False), ("(", False), (",", False), ("()", False),
    ("0HPEHU", False), ("1R", False), ("7RWDO", False), ("\x0bI\x0c", False), ("\x17\x18", False),
])
def test_what_reads_as_plain_text_in_a_shifted_font(text, plain):
    # Mukand's sheets, as printed: note numbers, years, percentages, roman headings, list labels and
    # plain figures ('125.19', '(122.33)' on sheet 122) are plain; 'Member', 'No', 'Total' and the
    # bracketed '(f)' are shifted.
    from app.services.pdf_extract import _PLAIN_SPAN

    assert bool(_PLAIN_SPAN.fullmatch(text)) is plain


# ── M3: section totals from the active set ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("set_name, equity, ncl", [
    ("hk", "bs_equity__total_equity_and_reserves", "bs_ncl__total_non_current_liabilities"),
    ("indas", "bs_equity__total_equity", "bs_ncl__total_non_current_liabilities"),
    ("usgaap", "bs_equity__total_equity", "bs_ncl__total_non_current_liabilities"),
    ("icon", "bs_icon__net_worth", "bs_icon__total_term_liabilities"),
])
def test_each_set_names_its_own_section_totals(set_name, equity, ncl):
    from app.services.mapping import OntologyMatcher
    from app.services.working_view import build_working_view
    from app.stages.map_ontology import _BS_SECTION_TOTALS, section_totals

    bs, _cf, _cf_of = section_totals(OntologyMatcher(build_working_view(_set(set_name))))
    assert {v: k for k, v in bs.items()}["equity"] == equity
    assert {v: k for k, v in bs.items()}["non_current_liabilities"] == ncl
    if set_name == "hk":
        assert bs == _BS_SECTION_TOTALS


def test_an_ind_as_total_equity_closes_the_equity_block():
    # Mukand 2024-25 sheet 177 (consolidated): 'Equity (a) Share Capital' 144.51, '(b) Other Equity'
    # 805.11, 'Total Equity' 949.62, then 'Total Non-Current Liabilities' 174.42. With only the HK
    # equity key, 'Total Equity' closed nothing and the equity rows were read as non-current
    # liabilities (1,125.04 against 174.42 printed).
    doc, _ = _run("indas", "xt_mukand_consolidated_balance_sheet")
    assert _line(doc, "Total Equity").canonical_key == "bs_equity__total_equity"
    for caption in ("Equity (a) Share Capital", "(b) Other Equity"):
        assert not (_line(doc, caption).canonical_key or "").startswith("bs_ncl__"), caption


def test_a_section_total_the_set_has_no_line_for_still_closes_its_section():
    # The same sheet on ICON, which has no line for the total non-current assets: 'Total Non-Current
    # Assets' 835.35 is unbound, and left unclosed it put every row above it in the current assets
    # that 'Total Current Assets' closes (PPE 536.74 read as an other current asset).
    doc, _ = _run("icon", "xt_mukand_consolidated_balance_sheet")
    assert _line(doc, "(a) Property, Plant and Equipment (i)").canonical_key == \
        "bs_icon__land_building_plant_machinery"
    assert _line(doc, "(b) Capital Work-in-Progress (ii)").canonical_key == \
        "bs_icon__capital_work_in_progress"
    assert _line(doc, "(h) Other non-current assets").canonical_key == \
        "bs_icon__other_non_current_assets_others"
    assert _line(doc, "(a) Inventories").canonical_key == "bs_icon__inventory"


def test_a_note_reference_in_a_rows_note_column_is_no_note_heading():
    # Mukand 2024-25 sheet 181, the consolidated cash flow's untitled second page, as classify reads
    # its lines: "Material Accounting Policies  1" puts the '1' before its caption, and "1\nMaterial
    # Accounting Policies" read as note 1's heading, so the page was read as notes.
    from app.stages import classify

    fx = json.loads((FIXTURES / "xt_mukand_consolidated_cash_flow_end_lines.json").read_text())
    lines = fx["lines"]
    f = classify._features(181, lines, fx["page_height"], "\n".join(l["text"] for l in lines))
    assert not f.note_one and not f.note_heading
    assert any(classify._note_reference_line(l, lines) for l in lines if l["text"] == "1")
    # A row of several bare numbers is a row of figures, which the rule leaves as it was:
    # Changjiang Pharma 2024 sheet 143, its equity statement set sideways in fragments ('9', '9').
    cj = json.loads((FIXTURES / "xt_changjiang_equity_statement_lines.json").read_text())["lines"]
    nines = [l for l in cj if l["text"] == "9"]
    assert len(nines) >= 2 and not any(classify._note_reference_line(l, cj) for l in nines)
    # A lone number that is the rightmost thing on its table is that row's figure, not a reference:
    # Changjiang Pharma 2024 sheet 173 prints useful lives '土地使用权  50' in a one-column table,
    # and that page keeps the note evidence it had (the decode needs it to read sheets 145-182).
    ul = json.loads((FIXTURES / "xt_changjiang_notes_useful_lives_lines.json").read_text())
    lives = [l for l in ul["lines"] if l["text"] in ("50", "20", "5")]
    assert len(lives) == 3 and not any(classify._note_reference_line(l, ul["lines"]) for l in lives)
    g = classify._features(173, ul["lines"], ul["page_height"],
                           "\n".join(l["text"] for l in ul["lines"]))
    assert g.note_heading
    # A heading's number printed before its title on its own baseline is not a reference.
    heading = [dict(l, text="14", x0=40.0) for l in lines if l["text"] == "1"]
    assert not classify._note_reference_line(heading[0], [heading[0]] + [
        dict(l, x0=52.0) for l in lines if l["text"] == "Material Accounting Policies"])


# ── M4: 'dd-Mon-yy' headings and a restated pair of columns ─────────────────────────────────────────

def test_day_month_year_headings_date_the_columns_and_the_inner_and_outer_columns_are_one_period():
    # Mukand 2024-25 sheet 119 heads its standalone balance sheet '31-Mar-25' and '31-Mar-24
    # Restated *', sets each year's parts in an inner column and its subtotals in an outer one, and
    # closes its subsections 'Total (1)', 'Total (2)'. Read by position, the outer column was a third
    # period nothing reads.
    items, logs = read("xt_mukand_standalone_balance_sheet")
    periods = {r: sorted(v.period_label for v in li.values.values())
               for r, li in ((li.source_label, li) for li in items)}
    assert periods["(a) Property Plant & Equipment"] == ["current", "prior"]
    assert periods["Total (B)"] == ["current", "prior"]
    assert row(items, "Total (B)")[2] == ["2690.22", "2357.54"]
    assert row(items, "Total - Assets")[2] == ["3534.74", "3031.51"]
    assert not any(r[2] and r[2][0] in ("-1", "-2") for r in rows(items))
    assert not any("by_position" in line for line in logs)
    # 'Total (1)' closes the non-current liabilities, and '(2) Current Liabilities' on the line below
    # is the next block's heading, not the rest of that caption ("Total current liabilities").
    assert row(items, "Total (1)")[2] == ["166.55", "1485.75"]
    assert row(items, "(b) Other Current Liabilities")[1] == "(2) Current Liabilities"


def test_a_restated_comparative_in_two_columns_is_one_period():
    # Mukand 2024-25 sheet 122 centres one 'Restated*' over its two 2023-24 columns; the outer one
    # was read as the original beside the restated, and the prior net cash from operations 91.21 was
    # hidden as `prior_original`.
    items, logs = read("xt_mukand_standalone_cash_flow")
    assert row(items, "Net Cash Inflow from Operating Activities")[2] == ["168.42", "91.21"]
    assert any("one_period_two_columns(standalone/prior:2+3)" in line for line in logs)
    assert not any("restated_over_original" in line for line in logs)


def test_a_two_digit_year_heading_is_read_as_its_date():
    from app.services.row_reconstruct import _period_date

    assert _period_date("31-Mar-25") == (2025, 3, 31)
    assert _period_date("31-Mar-24 Restated *") == (2024, 3, 31)
    assert _period_date("Note 12") is None


# ── S1: the sign rules read the active set's lines ──────────────────────────────────────────────────

def test_the_sign_rules_read_their_lines_from_the_active_set():
    from app.stages.normalize import SIGN_KEY_DEFAULTS, sign_keys

    class Ctx:
        line_items = _set("icon")

    assert sign_keys(Ctx(), "total_equity") == ("bs_icon__net_worth",)
    assert sign_keys(Ctx(), "total_assets") == ("bs_icon__total_assets",)
    # ICON names its own tax lines (the tax rule reads which way its formula takes the tax), and
    # names empty the P&L rules whose premise (a charge stored negative) is the opposite of its
    # magnitudes, so none of them acts here.
    assert sign_keys(Ctx(), "tax_charge") == ("pl_icon__provision_for_taxes", "pl_icon__current_tax")
    assert sign_keys(Ctx(), "tax_lines") == ()
    assert sign_keys(Ctx(), "pl_subtotals") == ()
    Ctx.line_items = _set("indas")
    assert sign_keys(Ctx(), "total_equity") == ("bs_equity__total_equity",)
    Ctx.line_items = _set("hk")
    assert sign_keys(Ctx(), "total_equity") == ("bs_equity__total_equity_and_reserves",)
    assert sign_keys(Ctx(), "tax_charge") == SIGN_KEY_DEFAULTS["tax_charge"]


def test_a_sign_key_this_set_does_not_carry_is_refused():
    from app.schemas.line_items import load_line_item_set

    raw = json.loads((TEMPLATES / "output_csv_indas_line_items.json").read_text(encoding="utf-8"))
    raw["sign_keys"] = {"total_equity": ["bs_equity__total_equity_and_reserves"]}
    with pytest.raises(ValueError, match="does not have"):
        load_line_item_set(raw, resolve=False)
    raw["sign_keys"] = {"total_equty": ["bs_equity__total_equity"]}
    with pytest.raises(ValueError, match="unknown role"):
        load_line_item_set(raw, resolve=False)


# ── S2: the ICON profit before tax is checked ───────────────────────────────────────────────────────

def _pbt_checks(items):
    from app.schemas.template import TemplateDefinition
    from app.services.structural_checks import evaluate_structure
    from app.services.working_view import build_working_view

    report = evaluate_structure(TemplateDefinition.model_validate(_template("icon")), items,
                                ontology=build_working_view(_set("icon")))
    return {r.scope_key: str(getattr(r.status, "value", r.status)) for r in report.results
            if r.rule_id == "rollup:pl_icon__profit_before_tax"}


def test_the_icon_profit_before_tax_is_checked_against_its_formulas():
    # Asian Paints 2025-26 sheet 232 on ICON: no face prints the operating profit after interest or
    # the net non-operating income, so the check read nothing and was skipped on every filing. It is
    # now checked on the figures the grid shows: 6,003.44 / 5,103.07 printed, and the formulas agree.
    items = _bound_rows("icon", "s3_asian_paints_income_statement")
    assert _pbt_checks(items) == {"consolidated/current": "pass", "consolidated/prior": "pass"}
    # …and the regression it missed now fails it: the products row released as a breakdown.
    released = [li for li in items if li.source_label != "Revenue from Sale of Products"]
    assert set(_pbt_checks(released).values()) == {"fail"}


# ── S4, S8: a standard's number and a footnote mark ─────────────────────────────────────────────────

def test_the_number_after_ind_as_dash_is_caption_text():
    # Indigo 2024-25 sheet 157 ends its cash flow with "… as set out in Ind AS - 7 - Statement of
    # Cash Flows": the 7 was read as a prior-year figure of a row that prints none.
    items, _ = read("xt_indigo_standalone_cash_flow_end")
    assert not any(r[2] == ["7"] for r in rows(items))


def test_a_superscript_footnote_mark_is_no_word_of_the_caption():
    # Petrobras 2025 sheet 4: "Translation adjustments in investees ⁽¹⁾".
    items, _ = read("s2_petrobras_oci")
    assert not any("(1)" in r[0] for r in rows(items))
    assert not any(r[2] == ["-1"] for r in rows(items))
