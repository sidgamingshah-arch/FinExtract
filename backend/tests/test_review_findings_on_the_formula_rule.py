"""THE REVIEW OF THE 50-COUNTRY FIXES (stage "fix"): one test per finding fixed, smallest first.

Every figure is the one the filing prints; the page is named. The user's rule throughout: a total
SHOWS the value its formula computes from its parts, and the printed figure is only its CHECK.

* G1/F3 — a subtotal missing a part is empty, and so is every total built on it (MediaTek p.10).
* R6    — a total whose only parts read are nil, against a printed figure, read no part (UCB p.192).
* F2    — a KPI never reads the printed figure of a line the grid publishes empty.
* F5    — a control total is blank where its line is empty on the face.
* G2/R2 — the downloads allow the printed rounding the structural checks allow (OMV p.374).
* G3    — a total's printed check is ONE printing of it, not every row bound to it.
* R3    — a stated scale of one says what it was converted from.
* R1 (code), R4, R5, R7 (code) — the sweep's captions and the column-year guard.
* R6    — the owners' subtotal named by the company.
* R1    — a whole-PDF sum that holds a cascade row is not added to again (688008 p.157).
* F1    — the whole-PDF fallback remakes the equity-matrix rows over what Page Scope keeps.
* R3    — parent-company headings and the segment reconciliation appendix.
* R4 (code) — a note numbered "A6" in the page's note column is the note, not the caption's.
"""
from __future__ import annotations

import json
import pathlib
from decimal import Decimal
from types import SimpleNamespace

from app.services import control_totals, rollups
from app.services.derived import compute_ratios
from app.services.export import units_caption
from app.services.periods import concept_value, printed_check

TEMPLATES = pathlib.Path(__file__).resolve().parents[1] / "app" / "sample" / "templates"
TEMPLATE = json.loads((TEMPLATES / "output_csv_hk_v1_template.json").read_text(encoding="utf-8"))


def _row(key, current, prior=None, *, label="", page=1, method="exact", basis="consolidated",
         printed_in="face"):
    values = [{"basis": basis, "period_label": "current", "value": str(current),
               "provenance": {"page_index": page}}]
    if prior is not None:
        values.append({"basis": basis, "period_label": "prior", "value": str(prior),
                       "provenance": {"page_index": page}})
    return {"canonical_key": key, "source_label": label or key, "printed_in": printed_in,
            "mapping_method": method, "flags": [], "values": values}


def _tiny_template():
    """total = sub + other; sub = a + b, b required."""
    nodes = [
        {"canonical_key": "t", "role": "total", "rollup": {"op": "sum", "children": ["sub", "o"]}},
        {"canonical_key": "sub", "role": "subtotal",
         "rollup": {"op": "sum", "children": ["a", "b"], "required_children": ["b"]}},
        {"canonical_key": "a", "role": "line"}, {"canonical_key": "b", "role": "line"},
        {"canonical_key": "o", "role": "line"},
    ]
    return {"statements": [{"type": "profit_and_loss",
                            "sections": [{"canonical_key": "sec", "role": "header",
                                          "children": nodes}]}]}


# ── G1 / F3: an incomplete part makes its parent incomplete ────────────────────────────────────

def test_a_parent_of_an_incomplete_subtotal_is_empty_not_built_on_the_partial_sum():
    tdef = _tiny_template()
    figures = {"a": 595965682.0, "o": -486551298.0}          # MediaTek p.10: revenue, no cost of sales
    calc = rollups.evaluate(tdef, lambda k: figures.get(k))
    assert calc["sub"].missing_required == ["b"]
    assert rollups.withheld(calc["sub"]) == "incomplete"
    # the total does not list `sub` as required, and still is not built on its partial sum
    assert calc["t"].missing_required == ["b"]
    assert rollups.withheld(calc["t"]) == "incomplete"


def test_mediatek_operating_profit_is_empty_with_its_gross_profit():
    rows = [_row("is_pl__sales_revenues", 595965682, label="Net revenue", page=10),
            _row("is_pl__gross_profit", 283079941, label="Gross profit", page=10),
            _row("is_pl__other_operating_expenses", -486551298, label="Operating expenses",
                 page=10, method="residual")]
    shown = rollups.figures_as_shown(TEMPLATE, rows, "consolidated", "current")
    calc = rollups.evaluate_rows(TEMPLATE, rows, "consolidated", "current")
    if calc["is_pl__gross_profit"].missing_required:
        assert "is_pl__gross_profit" not in shown
        assert "is_pl__net_operating_profit" not in shown
        assert rollups.withheld(calc["is_pl__net_operating_profit"]) == "incomplete"


# ── R6: nil parts only ─────────────────────────────────────────────────────────────────────────

def test_a_total_whose_only_part_read_is_nil_read_no_part():
    """UCB 2025 (p.192): non-controlling interests 0, total equity printed 10,867."""
    rows = [_row("bs_equity__minority_interest_equity", 0, label="Non-controlling interests",
                 page=191),
            _row("bs_equity__total_equity_and_reserves", 10867, label="Total equity", page=191)]
    calc = rollups.evaluate_rows(TEMPLATE, rows, "consolidated", "current")
    nil_totals = [k for k, c in calc.items() if c.no_part_read and c.components
                  and any(comp.value == 0 for comp in c.components)]
    assert nil_totals, "a total reading only the nil NCI is 'read no part'"
    shown = rollups.figures_as_shown(TEMPLATE, rows, "consolidated", "current")
    for key in nil_totals:
        assert shown.get(key) != 0.0


def test_a_nil_part_beside_a_figure_still_adds():
    tdef = _tiny_template()
    calc = rollups.evaluate(tdef, {"sub": None, "a": 0.0, "b": 0.0, "o": 5.0}.get)
    assert calc["t"].computable and calc["t"].value == 5.0


# ── F2: the KPIs read the figures as the grid shows them, empty included ──────────────────────

def test_a_kpi_does_not_read_the_printed_figure_of_a_line_published_empty():
    """Buenaventura 2025: profit for the year is incomplete (its tax is not read), printed 782,145;
    ROE was 18.33% off the printed figure."""
    rows = [_row("is_pl__profit_loss_before_tax", 900000, label="Profit before income tax"),
            _row("is_pl__profit_loss_bef_extraord_items", 782145, label="Profit for the year"),
            _row("bs_equity__total_equity", 4267000, label="Total equity"),
            _row("bs_ca__total_assets", 6021000, label="Total assets")]
    calc = rollups.evaluate_rows(TEMPLATE, rows, "consolidated", "current")
    assert rollups.withheld(calc["is_pl__profit_loss_bef_extraord_items"]) == "incomplete"
    ratios = {r["key"]: r for r in compute_ratios(rows, template_def=TEMPLATE)}
    for r in ratios.values():
        for side in ("numerator", "denominator"):
            for inp in r.get("inputs", {}).get(side, []):
                if inp["canonical_key"] in ("is_pl__profit_loss_bef_extraord_items",
                                            "is_pl__profit_for_the_year"):
                    assert inp["value"] != 782145
    roe = ratios.get("roe") or ratios.get("return_on_equity")
    if roe is not None:
        assert roe["value"] is None or abs(roe["value"] - 18.33) > 0.01


# ── F5: a control on an empty line is blank ────────────────────────────────────────────────────

def test_a_control_total_is_blank_where_its_line_is_empty_on_the_face():
    """UCB standalone: total assets printed 12,509, none of its parts read."""
    rows = [_row("bs_ca__total_assets", 12509, label="Total assets", basis="standalone")]
    calc = rollups.evaluate_rows(TEMPLATE, rows, "standalone", "current")
    assert rollups.withheld(calc["bs_ca__total_assets"]) == "unread"
    out = control_totals.compute(TEMPLATE, rows, "standalone")
    assert out.total_assets is None
    flags = out.flags[control_totals.SETUP_KEYS["total_assets"]]
    assert any(f.startswith("control:empty_on_face:bs_ca__total_assets:unread:printed=12509")
               for f in flags)
    assert out.difference is None


# ── G2 / R2: one rounding rule ─────────────────────────────────────────────────────────────────

def test_a_one_unit_gap_over_ten_rounded_parts_agrees_within_rounding():
    """OMV 2025 operating profit (p.374): the ten parts add to 3,109, printed 3,110."""
    parts = [24308, 408, 401, -13975, -2174, -686, -2311, -2002, -149, -711]
    calc = rollups.Calculated(canonical_key="op", op="sum", value=float(sum(parts)),
                              computable=True,
                              components=[rollups.Component("p", "p", float(v)) for v in parts])
    assert sum(parts) == 3109
    assert rollups.check_status(calc, 3110.0) == "agrees_within_rounding"
    assert rollups.check_status(calc, 3109.0) == "agrees"
    assert rollups.check_status(calc, 3125.0) == "differs"
    assert rollups.check_status(calc, None) is None


# ── G3: one printing ───────────────────────────────────────────────────────────────────────────

def test_a_totals_check_is_its_first_printing_not_every_row_bound_to_it():
    """Atlas Copco 2025: 'NET PROFIT' printed on the income statement and again at the top of the
    comprehensive-income statement, both bound; the check read 52,850 for a printed 26,425."""
    group = [_row("is_pl__profit_loss_bef_extraord_items", 26425, label="Profit for the year",
                  page=106),
             _row("is_pl__profit_loss_bef_extraord_items", 26425, label="Profit for the year",
                  page=106)]
    assert concept_value(group, "consolidated", "current") == 52850
    assert printed_check(group, "consolidated", "current") == 26425
    # the face row before a note row, then the lowest page
    group = [_row("k", 168002, page=125), _row("k", 215661, page=85),
             _row("k", 1, page=10, printed_in="note")]
    assert printed_check(group, "consolidated", "current") == 215661
    # a calculated LINE is printed in several rows that add to it: its check is their sum
    swept = [_row("is_pl__other_operating_expenses", -6758, page=3, method="residual"),
             _row("is_pl__other_operating_expenses", -8347, page=3, method="residual")]
    assert printed_check(swept, "consolidated", "current", "line") == -15105
    assert printed_check(swept, "consolidated", "current", "subtotal") == -6758


# ── R3: the units caption ──────────────────────────────────────────────────────────────────────

def test_a_conversion_from_units_names_the_unit():
    units = {"currency": "CNY", "units_label": "units", "scale_factor": 1}
    text, complete = units_caption(units, "thousands", page_label="p.150")
    assert "converted from -" not in text and "converted from CNY units" in text and complete
    text, _ = units_caption(units, None, page_label="p.150")
    assert text == "Amounts in CNY (as read on p.150)"


# ── R1 (code), R4, R5, R7 (code): the sweep's captions ─────────────────────────────────────────

def _li(*figures):
    return SimpleNamespace(values={i: SimpleNamespace(value=Decimal(f), value_raw=None)
                                   for i, f in enumerate(figures)})


def test_the_same_year_in_every_column_is_money_not_column_headings():
    from app.stages.residual import _years_as_figures

    assert not _years_as_figures(_li("2024", "2024"))       # Astra p.428 issued capital, Rp bn
    assert not _years_as_figures(_li("2000", "2000"))
    assert not _years_as_figures(_li("2025", "2023"))       # not consecutive
    assert _years_as_figures(_li("2025", "2024"))           # LVMH p.342 "Notes 2025 2024"
    # a single year is a title read as a figure: OMV p.374 'Consolidated Income Statement for' 2025
    assert _years_as_figures(_li("2025"))


def _face(rid, key, *figures, page=163):
    def ev(i, f):
        return SimpleNamespace(value=Decimal(f), value_raw=None, period_label=("current", "prior")[i],
                               basis=SimpleNamespace(value="consolidated"),
                               provenance=SimpleNamespace(page_index=page))
    return SimpleNamespace(id=rid, canonical_key=key,
                           values={i: ev(i, f) for i, f in enumerate(figures)})


def test_the_printed_parts_of_a_claimed_line_are_not_swept_again():
    """Toyota 20-F 2026 (sheet 163): 'Sales of products' + 'Financial services' = 'Total sales
    revenues', which binds the revenue part; swept into other operating expenses they made the
    operating profit -46,918,736 against a printed 3,766,216 (review R7)."""
    from app.stages.residual import _parts_of_a_claimed_line

    rows = [_face("a", None, "45865949", "43598877"), _face("b", None, "4819003", "4437827"),
            _face("t", "sub__face_principal_revenue", "50684952", "48036704"),
            _face("c", None, "39141418", "35510157"), _face("d", None, "3079794", "2948509"),
            _face("e", None, "4697524", "4782452"),
            _face("tc", "bs_ca__total_current_assets", "46918736", "43241118")]
    line = {"sub__face_principal_revenue"}
    assert _parts_of_a_claimed_line(rows, lambda r: r.canonical_key in line) == {"a", "b"}
    # a section total is no line: the rows above it are the section's own, and are swept
    assert _parts_of_a_claimed_line(rows, lambda r: False) == set()
    # not exact in every column: not its parts
    rows[1] = _face("b", None, "4819003", "4437828")
    assert _parts_of_a_claimed_line(rows, lambda r: r.canonical_key in line) == set()


def test_activity_cash_flows_from_continuing_operations_are_totals():
    from app.stages.residual import _reads_as_total

    for caption in ("Investing cash flows from continuing operations",
                    "Operating cash flows from continuing operations",
                    "Financing cash flows from continuing operations",
                    "Operating cash flows before changes in operating assets and liabilities",
                    "Net change in cash", "Change in cash and cash equivalents"):
        assert _reads_as_total(caption), caption
    # the profit an indirect cash flow opens on is a part of it, and so are hedges in OCI
    for caption in ("Income from continuing operations", "Net change in cash flow hedges",
                    "Changes in cash flow hedge reserve",
                    "Movement in cash flow hedge reserve, net of tax"):
        assert _reads_as_total(caption) is None, caption


def test_the_oci_block_subtotals_and_the_opening_profit_are_not_oci_components():
    from app.stages.residual import _OCI_OPENING_PROFIT, _OCI_SUBTOTAL_CAPTION

    for caption in ("Items that will not be reclassified to the Consolidated statement of income",
                    "Items that may subsequently be reclassified to the Consolidated statement of "
                    "income",
                    "Other comprehensive income that will not be reclassified to profit or loss",
                    "Other comprehensive income (loss) reclassifiable to profit or loss"):
        assert _OCI_SUBTOTAL_CAPTION.search(caption), caption
    for caption in ("Exchange differences on translation",
                    "Tax effect of other comprehensive income items not to be reclassified to "
                    "profit or loss",
                    "Remeasurement of defined benefit plans, net of taxes"):
        assert not _OCI_SUBTOTAL_CAPTION.search(caption), caption
    for caption in ("Net income for the year", "Profit for the period", "NET INCOME FOR THE YEAR",
                    "Profit for the year recognized in the income statement"):
        assert _OCI_OPENING_PROFIT.search(caption), caption
    for caption in ("Other comprehensive income for the year",
                    "Total comprehensive income for the year", "Share of profit of associates",
                    "Currency translation differences"):
        assert not _OCI_OPENING_PROFIT.search(caption), caption


def test_the_owners_subtotal_named_by_the_company():
    from app.services.mapping import normalize_label
    from app.stages.map_ontology import _OWNERS_SUBTOTAL

    assert _OWNERS_SUBTOTAL.match(normalize_label(
        "Capital and reserves attributable to UCB shareholders"))
    assert not _OWNERS_SUBTOTAL.match(normalize_label(
        "Capital and reserves attributable to non-controlling interests"))


# ── R1: a whole-PDF sum that already holds the cascade row ─────────────────────────────────────

def test_a_model_sum_of_rows_holding_the_rung_figure_is_recognised():
    from app.stages.note_sourced import _model_sum_holds

    ev = SimpleNamespace(confidence=SimpleNamespace(flags=[
        "whole_pdf", "whole_pdf:sum_of_rows:销售商品、提供劳务收到的现金 334329099.30 + Other cash "
        "received relating to operating activities (direct-method face row) 179796014.16"]))
    li = SimpleNamespace(values={("standalone", "current"): ev})
    import app.stages.note_sourced as ns

    real = ns._slot
    ns._slot = lambda row, b, p: row.values.get((b, p))
    try:
        assert _model_sum_holds([li], Decimal("179796014.16"), "standalone", "current")
        assert not _model_sum_holds([li], Decimal("64354847.49"), "standalone", "current")
    finally:
        ns._slot = real


# ── F1: the fallback remakes the equity-matrix rows over the rows Page Scope keeps ─────────────

def test_the_fallback_drops_the_matrix_rows_and_remakes_them(monkeypatch):
    from app.services.equity_matrix import MOVEMENT_FLAG, TRANSPOSED_FLAG
    from app.stages import extract, whole_pdf

    def item(name, flags=()):
        ev = SimpleNamespace(confidence=SimpleNamespace(flags=list(flags)))
        return SimpleNamespace(id=name, values={"c": ev})

    kept, gone, matrix, moved = item("kept"), item("gone"), item("m", [TRANSPOSED_FLAG]), \
        item("mv", [MOVEMENT_FLAG])
    doc = SimpleNamespace(line_items=[kept, gone, matrix, moved], notes=[], unread_pages=[])
    logs: list[str] = []
    ctx = SimpleNamespace(page_scope_deferred={"sections_off": {"balance_sheet"},
                                               "dropped_pages": set(),
                                               "rows": {"gone": (63, "balance_sheet"),
                                                        "kept": (61, "profit_and_loss")},
                                               "unread": []},
                          log=logs.append)
    remade: list[list] = []
    monkeypatch.setattr(extract, "_transpose_equity_matrix",
                        lambda d, c: remade.append([li.id for li in d.line_items]))
    whole_pdf.honour_page_scope(doc, ctx)
    assert [li.id for li in doc.line_items] == ["kept"]
    assert remade == [["kept"]]
    assert any("equity_matrix_rows_remade_from=2" in line for line in logs)


# ── R3: the parent company's pages, and a segment reconciliation ───────────────────────────────

def test_parent_entity_only_and_segment_reconciliation_headings():
    from app.stages.classify import _NOT_A_TEMPLATE_STATEMENT, _PARENT_HEADING

    assert _PARENT_HEADING.search("STATEMENTS OF FINANCIAL POSITION ENTITAS INDUK SAJA/PARENT "
                                  "ENTITY ONLY")
    assert _PARENT_HEADING.search("Financial statements of the parent company")
    assert _NOT_A_TEMPLATE_STATEMENT.search(
        "Appendix II: Segment reporting and reconciliation with IFRS-EU financial statements50")
    assert not _NOT_A_TEMPLATE_STATEMENT.search("Consolidated income statement")


# ── R4 (code): a lettered note in the note column ──────────────────────────────────────────────

def test_a_lettered_note_counts_toward_the_note_column_only_there():
    from app.services.row_reconstruct import _LETTERED_NOTE_REF, _cited_in_a_note_column

    assert _cited_in_a_note_column("A6") and _cited_in_a_note_column("B12")
    assert not _LETTERED_NOTE_REF.match("a6") and not _LETTERED_NOTE_REF.match("A123")


# ── R2: an ontology identity is checked on the figures as shown ───────────────────────────────

def test_an_identity_reads_a_figure_printed_twice_once():
    """Saudi Telecom (sheet 106): 'NET PROFIT' printed on the income statement and again at the
    top of the comprehensive-income statement, both bound. The tci_tie identity read the profit
    as 30,269,890; the grid shows it once."""
    from app.core.models.enums import Basis
    from app.core.models.line_item import ExtractedValue, LineItem
    from app.schemas.loader import load_template
    from app.services.structural_checks import _as_shown, collect_values

    def node(key, role="line", kids=None):
        n = {"node_id": key, "canonical_key": key, "label": key, "role": role}
        if kids:
            n["rollup"] = {"op": "sum", "children": kids}
        return n

    tpl = load_template({"template_key": "t", "name": "t", "statements": [{
        "type": "profit_and_loss", "identities": [],
        "sections": [{"node_id": "s", "canonical_key": "s", "label": "s", "role": "header",
                      "children": [node("pbt"), node("tax"),
                                   node("profit", "subtotal", ["pbt", "tax"]), node("oci"),
                                   node("tci")]}]}]})

    def item(key, num):
        li = LineItem(source_label=key, canonical_key=key)
        li.set_value(ExtractedValue(value=Decimal(num), value_raw=Decimal(num),
                                    basis=Basis.CONSOLIDATED, period_label="current"))
        return li

    items = [item("pbt", "17000000"), item("tax", "-1865055"), item("profit", "15134945"),
             item("profit", "15134945"), item("oci", "17855"), item("tci", "15152800"),
             item("tci", "15152800")]
    vals = collect_values(items)
    slot = next(iter(vals.all_slots()))
    assert vals.get("profit", slot) == Decimal("30269890")          # the summed rows
    rel = SimpleNamespace(target="tci", components=("profit", "oci"))
    view = _as_shown(tpl, vals, rel)
    assert view.get("profit", slot) == Decimal("15134945")          # computed, as the grid shows
    assert view.get("tci", slot) == Decimal("15152800")             # the first printing
    assert view.get("oci", slot) == Decimal("17855")
