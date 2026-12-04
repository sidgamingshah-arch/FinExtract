"""fix-all r3 lane B, review R1: a sign, and whether a block's name is its subtotal, decided by the
LAYOUT of the block — its heading, its caption cue, what is printed under it — never by comparing
with a printed total. The printed totals are only the checks.

Every page here is a real page (tests/fixtures/b2/), read as `pdf_extract` reads it, through each
shipped template's own mapping, residual and normalising stages.

(1) Mukand 2024-25 standalone cash flow (sheets 122-123) prints each activity as an 'Inflow' block and
    a 'Deduct Outflow' block, every figure unsigned, with the activity's net total under them: the
    block under the deducting heading is deducted.
(2) review P3: Mukand consolidated (sheet 178) prints 'Less : Deferred Tax Expense 1.76' under the
    actuarial loss (6.98): the tax on a loss is a credit.
(3) review P4: Mukand standalone (sheet 120) prints 'Items that will not be reclassified to Profit or
    Loss (6.98)' with only 'Deferred Tax 1.76' under it, before 'IX Total Comprehensive Income for the
    year 81.73': it is the item. Türk Telekom 2025 prints the same words over the rows they total,
    and there they stay the block's subtotal.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from tests.b2_page import read
from tests.test_code_fixes_hold_on_every_template import _line, _run

SETS = ("hk", "indas", "icon")


def _figures(doc, caption: str) -> dict[str, Decimal]:
    return {ev.period_label: ev.value for ev in _line(doc, caption).values.values()}


def _added(doc, captions, period: str) -> Decimal:
    return sum((_figures(doc, c).get(period, Decimal(0)) for c in captions), Decimal(0))


# ── (1) a cash flow's block printed unsigned under a deducting heading ────────────────────────────

def test_a_lone_direction_heading_heads_the_rows_under_it():
    items, _ = read("xt_mukand_standalone_cash_flow")
    hint = {it.source_label: it.group_hint for it in items}
    assert hint["(1) Sale of Fixed Assets"] == "Inflow"
    assert hint["(1) Acquisition of Fixed Assets"] == "Deduct Outflow"
    assert hint["(2) Acquisition of Investments"] == "Deduct Outflow"


INVESTING = ("(1) Sale of Fixed Assets", "(2) Dividends received", "(3) Sale of Investments",
             "(1) Acquisition of Fixed Assets", "(2) Acquisition of Investments")


@pytest.mark.parametrize("set_name", SETS)
def test_the_deducted_payments_are_negative_and_the_activity_adds_to_its_print(set_name):
    doc, _ = _run(set_name, "xt_mukand_standalone_cash_flow", normalise=True)
    assert _figures(doc, "(1) Acquisition of Fixed Assets") == {
        "current": Decimal("-125.19"), "prior": Decimal("-63.18")}
    assert _figures(doc, "(2) Acquisition of Investments") == {"current": Decimal("-17.76")}
    assert _figures(doc, "(1) Sale of Fixed Assets") == {
        "current": Decimal("20.27"), "prior": Decimal("0.36")}
    # 'Net Cash (Outflow) / Inflow from Investing Activities' (122.33) / 88.05 is the check.
    assert _added(doc, INVESTING, "current") == Decimal("-122.33")
    assert _added(doc, INVESTING, "prior") == Decimal("88.05")


@pytest.mark.parametrize("set_name", SETS)
def test_the_rows_the_arithmetic_proves_reach_the_sweep_whatever_their_number(set_name):
    # '(1)', '(2)' read as a mainland sub-enumeration and the sweep refused the rows: on the HK
    # template investing came to the dividends alone (0.35). Proven parts are swept.
    doc, _ = _run(set_name, "xt_mukand_standalone_cash_flow", normalise=True)
    for caption in INVESTING:
        row = _line(doc, caption)
        assert "residual_ineligible:sub-enumerated component" not in row.confidence.flags, caption
        if set_name == "hk":  # this page alone names no investing heading the other sets read
            assert row.canonical_key and row.canonical_key.startswith("cf_"), caption


@pytest.mark.parametrize("set_name", SETS)
def test_a_deduct_block_in_the_operating_activities_turns_a_bracketed_loss_too(set_name):
    # 'Deduct :' over 'Investment Income 0.35 / 0.78' and 'Surplus / (Loss) on sale of assets 4.05 /
    # (0.47)', above 'Operating Profit before Working Capital changes 298.49 / 278.19'.
    doc, _ = _run(set_name, "xt_mukand_standalone_cash_flow", normalise=True)
    assert _figures(doc, "(1) Investment Income") == {
        "current": Decimal("-0.35"), "prior": Decimal("-0.78")}
    assert _figures(doc, "(2) Surplus / (Loss) on sale of assets - (net)") == {
        "current": Decimal("-4.05"), "prior": Decimal("0.47")}


@pytest.mark.parametrize("set_name", SETS)
def test_the_financing_payments_under_deduct_outflow_are_negative(set_name):
    # Sheet 123: 'Increase in Other Unsecured Loans (net) 70.11' under 'Inflow'; 'Decrease in Unsecured
    # Loans 15.63', 'Dividends paid 28.82 / 28.73', 'Interest / Lease charges 116.26 / 121.11' under
    # 'Deduct Outflow'; 'Net Cash Inflow / (Outflow) from Financing Activities' (74.97) / (165.47).
    doc, _ = _run(set_name, "xc_mukand_standalone_cash_flow_end", normalise=True)
    rows = ("(1) Increase in Other Unsecured Loans (net)", "(1) Decrease in Unsecured Loans",
            "(2) Dividends paid", "(3) Interest / Lease charges - (net)")
    assert _added(doc, rows, "current") == Decimal("-74.97")
    assert _added(doc, rows, "prior") == Decimal("-165.47")


# ── (2) review P3: a "Less:" tax row under the loss it is the tax on ──────────────────────────────

@pytest.mark.parametrize("set_name", ("hk", "indas"))
def test_a_less_tax_row_under_a_loss_is_a_credit(set_name):
    doc, _ = _run(set_name, "xr_mukand_consolidated_income_statement", normalise=True)
    assert _figures(doc, "Less : Deferred Tax Expense") == {
        "current": Decimal("1.76"), "prior": Decimal("2.18")}
    oci = ("(i) Actuarial Gain on Employee defined benefit funds", "Less : Deferred Tax Expense")
    assert _added(doc, oci, "current") == Decimal("-5.22")  # 'Total Other Comprehensive Income'
    assert _added(doc, oci, "prior") == Decimal("-6.48")


@pytest.mark.parametrize("set_name", SETS)
def test_a_less_row_printing_both_signs_keeps_its_own(set_name):
    # 'Cash Flow from Operations 159.77 / 93.58', 'Less : Direct taxes paid (net of refunds) 8.65 /
    # (2.37)', 'Net Cash Inflow from Operating Activities 168.42 / 91.21'. fix-all r4 lane A: the
    # ROW's layout decides (review R1), never the printed total — it prints a bare figure in one
    # column and a bracketed one in the other, so each figure carries its own sign (a net refund,
    # then a payment), on every filing and not only a 10-K (`normalize._prints_both_signs`).
    # The printed 168.42 / 91.21 is only the check.
    doc, _ = _run(set_name, "xt_mukand_standalone_cash_flow", normalise=True)
    assert _figures(doc, "Less : Direct taxes paid (net of refunds)") == {
        "current": Decimal("8.65"), "prior": Decimal("-2.37")}



@pytest.fixture
def altered_total(tmp_path, monkeypatch):
    """The same real page with only its printed investing TOTAL changed by 1.00 in both columns
    (review R1's demonstration): (122.33) / 88.05 read as (123.33) / 89.05."""
    import json

    import tests.b2_page as b2

    src = json.loads((b2.FIXTURES / "xt_mukand_standalone_cash_flow.json").read_text())
    for w in src["words"]:
        w[0] = {"88.05": "89.05", "(122.33)": "(123.33)"}.get(w[0], w[0])
    for p in b2.FIXTURES.glob("*.json"):
        (tmp_path / p.name).symlink_to(p)
    (tmp_path / "zz_altered_total.json").write_text(json.dumps(src))
    monkeypatch.setattr(b2, "FIXTURES", tmp_path)
    return "zz_altered_total"


@pytest.mark.parametrize("set_name", SETS)
def test_the_printed_total_does_not_decide_the_signs_of_its_parts(set_name, altered_total):
    # review R1: under the printed arithmetic a misread total turned both payments positive
    # (investing 163.57). The heading decides, so the parts are the same whatever the total says.
    doc, _ = _run(set_name, altered_total, normalise=True)
    assert _figures(doc, "(1) Acquisition of Fixed Assets") == {
        "current": Decimal("-125.19"), "prior": Decimal("-63.18")}
    assert _figures(doc, "(2) Acquisition of Investments") == {"current": Decimal("-17.76")}
    assert _added(doc, INVESTING, "current") == Decimal("-122.33")


def test_a_less_row_its_block_deducts_keeps_the_cue():
    # Lucky Cement (sheet of its profit and loss): 'Less: Sales tax and federal excise duty' printed
    # unsigned under the gross sales: the cue's -|figure| is what the page deducts.
    doc, _ = _run("hk", "s3_lucky_income_statement", normalise=True)
    got = _figures(doc, "Less: Sales tax and federal excise duty")
    assert got and all(v < 0 for v in got.values())


# ── (3) review P4: an OCI block's name, subtotal or item by what is printed under it ──────────────

@pytest.mark.parametrize("set_name", ("hk", "indas"))
def test_a_block_name_printed_with_its_one_items_figure_is_that_item(set_name):
    doc, _ = _run(set_name, "xb_mukand_standalone_income_statement", normalise=True)
    row = _line(doc, "Items that will not be reclassified to Profit or Loss")
    assert row.canonical_key and row.canonical_key.startswith("is_oci__")
    oci = [li for li in doc.line_items if (li.canonical_key or "").startswith("is_oci__")
           and "total" not in li.canonical_key]
    for period, printed in (("current", "-5.22"), ("prior", "-6.48")):
        assert sum((ev.value for li in oci for ev in li.values.values()
                    if ev.period_label == period), Decimal(0)) == Decimal(printed)


def test_a_block_name_over_the_rows_it_totals_stays_the_subtotal():
    # 'Other comprehensive income that will not be reclassified to profit or loss' (346,507) and '...
    # that will be reclassified ...' (1,419,585) over their rows: both stay refused, neither is an item.
    from app.stages.residual import OCI_BLOCK_NAME_AS_ITEM_FLAG

    doc, _ = _run("hk", "s5_ttkom_oci", normalise=True)
    names = [li for li in doc.line_items
             if (li.source_label or "").startswith("Other comprehensive income that will")]
    assert len(names) == 2
    for li in names:
        assert li.canonical_key is None
        assert OCI_BLOCK_NAME_AS_ITEM_FLAG not in li.confidence.flags
        assert any(f.startswith("residual_ineligible:") for f in li.confidence.flags)
