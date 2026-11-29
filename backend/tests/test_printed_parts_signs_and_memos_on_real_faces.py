"""Stage S8: rows of real faces that were added to the wrong figure, or not at all.

Each case is a page of a filing of the 50-country test, written out as the rows the reader builds
from it (caption, figures, the banner it is printed under), and run through the shipped line-item
set's mapping and residual stages (`face_row_harness`). The user's rule holds throughout: a total
shows what its formula computes from its parts, and the printed total is only the check.

* Ryanair 2026 (p274): revenue printed as two rows over 'Total operating revenues' — the rows are
  the revenue's parts; the printed total stays the check (cause I8).
* Astra International 2025 (sheet 427) and Delta Electronics (Thailand) 2025: the authorised or
  registered capital is a memo, never a balance of equity (cause I7).
* AstraZeneca 2025 (p128): liabilities printed in brackets are read as liabilities, proved by the
  page's own 'Net assets' (cause liabilities-printed-negative-kept-negative).
* ICL 2025 (il): the owners' equity printed as ONE row over the non-controlling interests is a
  part of Other Equity, and only on a face printing no owners' component (cause
  owners-equity-subtotal-has-no-line, restricted by the user's rule, plan conflict C-13).
"""
from __future__ import annotations

from decimal import Decimal

from app.core.models.enums import Basis

from tests.face_row_harness import face, row, run


def _by_label(doc, label):
    return [li for li in doc.line_items if li.source_label == label]


# ── Ryanair 2026, p274 ────────────────────────────────────────────────────────────────────────

def _ryanair_income_statement(total_caption="Total operating revenues",
                              total=("15544.3", "13948.5")):
    return [
        row("Operating revenues Scheduled revenues", "10556.0", "9229.8"),
        row("Ancillary revenues", "4988.3", "4718.7"),
        row(total_caption, *total),
        row("Operating expenses Fuel and oil", "-5418.6", "-5220.2"),
        row("Staff costs", "-1856.5", "-1751.4"),
        row("Total operating expenses", "-7275.1", "-6971.6"),
        row("Operating profit", "8269.2", "6976.9"),
    ]


def test_revenue_rows_above_a_revenue_total_that_binds_nothing_are_the_revenues_parts():
    doc, logs = run(_ryanair_income_statement(), [face("profit_and_loss")])
    for caption in ("Operating revenues Scheduled revenues", "Ancillary revenues"):
        (li,) = _by_label(doc, caption)
        assert li.canonical_key == "sub__face_principal_revenue", caption
    # The printed total is the check, never a part beside the rows it totals.
    (total,) = _by_label(doc, "Total operating revenues")
    assert total.canonical_key != "sub__face_principal_revenue"
    assert "printed_total_of:sub__face_principal_revenue" in total.confidence.flags
    assert any("revenue_rows_above_printed_total" in line for line in logs)


def test_revenue_rows_that_do_not_add_up_to_the_total_are_left_alone():
    doc, _ = run(_ryanair_income_statement(total=("15544.4", "13948.5")),
                 [face("profit_and_loss")])
    (li,) = _by_label(doc, "Ancillary revenues")
    assert li.canonical_key != "sub__face_principal_revenue"


def test_a_page_whose_revenue_is_already_bound_is_left_alone():
    rows = [row("Revenue", "15544.3", "13948.5")] + _ryanair_income_statement()[1:]
    doc, _ = run(rows, [face("profit_and_loss")])
    (li,) = _by_label(doc, "Ancillary revenues")
    assert li.canonical_key != "sub__face_principal_revenue"


# ── Astra International 2025 (sheet 427) and Delta Electronics (Thailand) 2025 ─────────────────

def test_an_authorised_capital_row_is_not_swept_into_equity():
    rows = [
        row("- Authorised - shares with par value of Rp50", "60000000000", page=0,
            section="EQUITY"),
        row("Share capital", "2024", "2024", page=0, section="EQUITY"),
        row("Additional paid-in capital", "1139", "1139", page=0, section="EQUITY"),
        row("- Unappropriated", "218512", "202202", page=0, section="EQUITY"),
        row("Non-controlling interests", "61906", "58328", page=0, section="EQUITY"),
        row("Total equity", "290812", "272004", page=0, section="EQUITY"),
    ]
    doc, _ = run(rows, [face("balance_sheet")])
    (memo,) = _by_label(doc, "- Authorised - shares with par value of Rp50")
    assert not (memo.canonical_key or "").startswith("bs_equity__")
    assert "residual_ineligible:per-share figure" in memo.confidence.flags


def test_registered_capital_printed_above_the_issued_is_a_memo():
    rows = [
        row("12,590,000,000 ordinary shares of Baht 0.1 each", "1259000000", "1259000000",
            section="EQUITY"),
        row("12,473,816,140 ordinary shares of Baht 0.1 each", "1247381614", "1247381614",
            section="EQUITY"),
        row("Share premium", "1491912500", "1491912500", section="EQUITY"),
        row("Unappropriated", "100855493603", "81834974334", section="EQUITY"),
        row("Total shareholders' equity", "96726906680", "79941813695", section="EQUITY"),
    ]
    doc, _ = run(rows, [face("balance_sheet")])
    (registered,) = _by_label(doc, "12,590,000,000 ordinary shares of Baht 0.1 each")
    (issued,) = _by_label(doc, "12,473,816,140 ordinary shares of Baht 0.1 each")
    assert not (registered.canonical_key or "").startswith("bs_equity__")
    assert "residual_ineligible:per-share figure" in registered.confidence.flags
    # The issued capital stays in equity.
    assert (issued.canonical_key or "").startswith("bs_equity__")


def test_two_share_classes_are_both_issued_capital():
    rows = [
        row("12,590,000,000 ordinary shares of Baht 0.1 each", "1259000000", section="EQUITY"),
        row("1,000,000 preference shares of Baht 0.1 each", "100000", section="EQUITY"),
        row("Total shareholders' equity", "1259100000", section="EQUITY"),
    ]
    doc, _ = run(rows, [face("balance_sheet")])
    (ordinary,) = _by_label(doc, "12,590,000,000 ordinary shares of Baht 0.1 each")
    assert "residual_ineligible:per-share figure" not in ordinary.confidence.flags


# ── AstraZeneca 2025, p128 ────────────────────────────────────────────────────────────────────

def _astrazeneca_balance_sheet(net_assets="48719"):
    cl, ncl = "Current liabilities", "Non-current liabilities"
    return [
        row("Property, plant and equipment", "12962", "10252", section="Non-current assets"),
        row("Non-current assets", "85351", "78208", section="Non-current assets"),
        row("Cash and cash equivalents", "5711", "5488", section="Current assets"),
        row("Current assets", "28723", "25827", section="Current assets"),
        row("Total assets", "114074", "104035", section="Current assets"),
        row("Interest-bearing loans and borrowings", "-3104", "-2337", section=cl),
        row("Trade and other payables", "-25280", "-22465", section=cl),
        row("Income tax payable", "-2233", "-3064", section=cl),
        row("Current liabilities", "-30617", "-27866", section=cl),
        row("Interest-bearing loans and borrowings", "-24715", "-26506", section=ncl),
        row("Deferred tax liabilities", "-3500", "-3305", section=ncl),
        row("Other payables", "-6523", "-5487", section=ncl),
        row("Non-current liabilities", "-34738", "-35298", section=ncl),
        row("Total liabilities", "-65355", "-63164", section=ncl),
        row("Net assets", net_assets, "40871", section=ncl),
        row("Share capital", "388", "388", section="Equity"),
        row("Total equity", "48719", "40871", section="Equity"),
    ]


def test_liabilities_printed_in_brackets_are_read_as_liabilities():
    doc, logs = run(_astrazeneca_balance_sheet(), [face("balance_sheet")])
    payables = _by_label(doc, "Trade and other payables")[0]
    ev = payables.get_value(Basis.CONSOLIDATED, period_label="current")
    assert ev.value == Decimal("25280") and ev.value_raw == Decimal("-25280")
    assert "sign_rule:liabilities_printed_negative" in payables.confidence.flags
    total = _by_label(doc, "Total liabilities")[0]
    assert total.get_value(Basis.CONSOLIDATED, period_label="prior").value == Decimal("63164")
    # The net assets and the assets keep their printed figures.
    net = _by_label(doc, "Net assets")[0]
    assert net.get_value(Basis.CONSOLIDATED, period_label="current").value == Decimal("48719")
    assert any("liabilities_printed_negative" in line for line in logs)


def test_negative_liabilities_the_page_does_not_prove_are_kept_as_printed():
    # 'Net assets' that is not total assets plus the printed liabilities: no proof, no change.
    doc, _ = run(_astrazeneca_balance_sheet(net_assets="50000"), [face("balance_sheet")])
    payables = _by_label(doc, "Trade and other payables")[0]
    assert payables.get_value(Basis.CONSOLIDATED, period_label="current").value == Decimal("-25280")


def test_one_negative_net_current_liabilities_line_is_not_a_section_of_negatives():
    rows = [
        row("Bank borrowings", "1200", "1100", section="Current liabilities"),
        row("Trade payables", "800", "700", section="Current liabilities"),
        row("Net current liabilities", "-500", "-400", section="Current liabilities"),
        row("Total current liabilities", "2000", "1800", section="Current liabilities"),
    ]
    doc, _ = run(rows, [face("balance_sheet")])
    net = _by_label(doc, "Net current liabilities")[0]
    assert net.get_value(Basis.CONSOLIDATED, period_label="current").value == Decimal("-500")


# ── ICL 2025 (il) ─────────────────────────────────────────────────────────────────────────────

def _icl_equity(with_components=False):
    rows = [row("Total assets", "12413", "11321", section="Assets")]
    if with_components:
        rows += [row("Share capital", "550", "550", section="Equity"),
                 row("Retained earnings", "5433", "5174", section="Equity")]
    rows += [
        row("Total shareholders’ equity", "5983", "5724", section="Equity"),
        row("Non-controlling interests", "260", "263", section="Equity"),
        row("Total equity", "6243", "5987", section="Equity"),
        row("Total liabilities and equity", "12413", "11321", section="Equity"),
    ]
    return rows


def test_owners_equity_printed_alone_is_the_owners_part_of_equity():
    doc, logs = run(_icl_equity(), [face("balance_sheet")])
    (owners,) = _by_label(doc, "Total shareholders’ equity")
    assert owners.canonical_key == "sub__face_owners_equity"
    (total,) = _by_label(doc, "Total equity")
    assert total.canonical_key == "bs_equity__total_equity_and_reserves"
    assert any("owners_subtotal_alone" in line for line in logs)


def test_owners_equity_over_printed_components_is_not_a_part():
    # Where the face prints the components, the owners' subtotal is their sum: taken as a figure it
    # would be a plug that closes equity to print (the user's rule).
    doc, _ = run(_icl_equity(with_components=True), [face("balance_sheet")])
    (owners,) = _by_label(doc, "Total shareholders’ equity")
    assert owners.canonical_key != "sub__face_owners_equity"


def test_a_face_whose_only_total_is_total_shareholders_equity_keeps_it_as_the_total():
    rows = [row("Total assets", "100", section="Assets"),
            row("Total shareholders' equity", "60", section="Equity"),
            row("Total liabilities and shareholders' equity", "100", section="Equity")]
    doc, _ = run(rows, [face("balance_sheet")])
    (owners,) = _by_label(doc, "Total shareholders' equity")
    assert owners.canonical_key != "sub__face_owners_equity"


def test_other_equity_reads_the_owners_part_through_its_cascade():
    from tests.face_row_harness import shipped

    items = {it.key: it for it in shipped().items}
    part = items["sub__face_owners_equity"]
    assert part.namespace == "internal" and part.in_output is False
    assert part.parent == "bs_equity__other_equity"
    rung = items["bs_equity__other_equity"].cascade[0]
    assert [t.ref for t in rung.terms] == ["sub__face_owners_equity"]
    assert rung.adds_to_printed and not rung.outranks_printed
