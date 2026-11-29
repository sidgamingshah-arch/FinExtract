"""A TOTAL THAT READ NO PART IS EMPTY, AND ITS PRINTED FIGURE IS THE CHECK (user decision U2).

The rule: a total or subtotal SHOWS what its formula computes from its parts; the printed figure is
the check on it, never put in its place. Where the formula read no part at all there is no computed
value, so the line is published EMPTY with a card giving the printed figure — not the printed
figure (`rollups.UNREAD_TOTAL_SHOWS`, one switch). A LINE that read no part keeps its own printed
figure (reading the line IS its figure), and so does a subtotal the template marks
`printed_alone_is_the_line`: the one-line income tax charge, its current and deferred parts only in
the tax note. A parent still reads the printed figure of such a part as that part's figure, so it
stays a sum of parts rather than becoming a wrong partial sum.

Also here, from the same stage: the unexplained adjustment to cash is rounded to the printed
precision, and two integration rules of the total-comprehensive-income part (I3) in the residual.
Figures are copied from the pages cited (sheet = 0-based page index of the run).
"""
from __future__ import annotations

import json

import pytest

from app.services import rollups
from app.services.rollups import evaluate, figures_as_shown, withheld
from tests.face_row_harness import TEMPLATES, row, run

TEMPLATE = json.loads((TEMPLATES / "output_csv_hk_v1_template.json").read_text(encoding="utf-8"))


def _reported(figures: dict):
    return lambda k: figures.get(k)


def _rows(figures: dict, period: str = "current") -> list[dict]:
    return [{"canonical_key": k, "source_label": k, "printed_in": "face",
             "values": [{"basis": "consolidated", "period_label": period, "value": str(v)}]}
            for k, v in figures.items()]


# 澜起科技 688008 2024, consolidated income statement (sheet 153): 六、其他综合收益的税后净额 66,341,399.44 is
# printed with its two groups (不能重分类 2,863,238.40, 将重分类 63,478,161.04) unread.
MONTAGE_OCI = {"is_oci__total_other_comprehensive_income": 66341399.44}


def test_a_total_oci_with_no_item_read_is_empty_and_its_printed_figure_is_the_check():
    calc = evaluate(TEMPLATE, _reported(MONTAGE_OCI))
    c = calc["is_oci__total_other_comprehensive_income"]
    assert c.no_part_read and withheld(c) == "unread"
    shown = figures_as_shown(TEMPLATE, _rows(MONTAGE_OCI), "consolidated", "current")
    assert "is_oci__total_other_comprehensive_income" not in shown


def test_the_switch_puts_the_printed_figure_back(monkeypatch):
    monkeypatch.setattr(rollups, "UNREAD_TOTAL_SHOWS", "printed")
    shown = figures_as_shown(TEMPLATE, _rows(MONTAGE_OCI), "consolidated", "current")
    assert shown["is_oci__total_other_comprehensive_income"] == 66341399.44


# CEZ 2025 sheet 165 (CZK m): 'Income taxes' (39,496) / (52,623) printed as one row, its current and
# deferred parts only in the tax note; 'Income before income taxes' 66,894 / 81,742.
CEZ = {"is_pl__profit_loss_before_tax": 66894, "is_pl__total_income_tax": -39496}


def test_a_one_line_tax_charge_is_the_line_not_an_unread_total():
    calc = evaluate(TEMPLATE, _reported(CEZ))
    assert not calc["is_pl__total_income_tax"].no_part_read
    shown = figures_as_shown(TEMPLATE, _rows(CEZ), "consolidated", "current")
    assert shown["is_pl__total_income_tax"] == -39496


def test_a_parent_reads_the_printed_figure_of_a_part_that_read_nothing():
    """Profit for the year is printed 27,398 on CEZ sheet 165: 66,894 - 39,496, a sum of parts.
    The profit before tax here is printed with nothing read under it, so it is EMPTY itself — and
    its parent still adds its printed figure, rather than leaving -39,496 as a partial sum."""
    calc = evaluate(TEMPLATE, _reported(CEZ))
    pbt = calc["is_pl__profit_loss_before_tax"]
    assert withheld(pbt) == "unread"
    pat = calc["is_pl__profit_loss_bef_extraord_items"]
    assert pat.computable and pat.value == 27398 and not pat.missing_required


def test_a_cash_flow_that_ties_to_the_cent_leaves_exactly_nothing_unexplained():
    """688008 2024 (sheet 156) — the cash flow ties: closing 6,698,931,684.67 = opening 5,665,880,219.28
    + operating 1,691,321,506.14 + investing (443,474,435.73) + financing (276,938,001.46) + FX
    62,142,396.44. The float arithmetic left -1.7e-07; rounded to the printed cents it is 0."""
    figures = {"cf_financing__end_of_period_cash_and_cash_equiv": 6698931684.67,
               "cf_financing__beg_of_period_cash_and_cash_equiv": 5665880219.28,
               "cf_oper_indirect__cash_flows_oper_activ_indirect": 1691321506.14,
               "cf_investing__cash_flows_from_invest_activities": -443474435.7299997,
               "cf_financing__cash_flows_from_finance_activities": -276938001.46000004,
               "cf_financing__net_foreign_exchange_difference": 62142396.44}
    c = evaluate(TEMPLATE, _reported(figures))["cf_financing__unexplained_adjustment_to_cash"]
    assert c.value == 0.0 and str(c.value) == "0.0"


def _page(index: int, statement: str, title: str):
    from app.core.models.document import PageSource
    from app.core.models.enums import PageKind

    return PageSource(index=index, kind=PageKind.FACE, statement=statement,
                      evidence={"matched_title": title, "matched_title_y": 0.1})


_ADJ = "Adjustments to retained profits"
_PL_ROW = ("match_statement:profit_and_loss",)


def test_the_bound_tci_cuts_only_its_own_printing_not_the_equity_statement_after_it():
    """Far East Horizon 2024 (hkex_3360): the statement of comprehensive income (sheet 173) now
    binds 'Total comprehensive income for the year' to its check part, and the P&L's closing total
    then cut every later row as narrative — including the retained-profit movements the rulebook
    reads from the statement of changes in equity on sheet 176: special dividend (664,850), shares
    vested (48,419), safety-fund appropriation (21,603), re-purchase of shares (12,920). The cut
    applies to the rows of its own printing only, so they stay Other Adj to Retained Profits."""
    rows = [row("Revenue", "38150000", page=173),
            row("Profit before tax", "8800000", page=173),
            row("Income tax expense", "-2177378", page=173),
            row("Profit for the year", "6622622", page=173),
            row("Other comprehensive income for the year, net of tax", "136014", page=173),
            row("Total comprehensive income for the year", "6758636", page=173),
            row("Special dividend (Note 11)", "-664850", page=176, section=_ADJ, flags=_PL_ROW),
            row("Shares vested under restricted share award scheme", "-48419", page=176,
                section=_ADJ, flags=_PL_ROW),
            row("Special reserve – safety fund appropriation", "-21603", page=176, section=_ADJ,
                flags=_PL_ROW),
            row("Re-purchase of shares", "-12920", page=176, section=_ADJ, flags=_PL_ROW)]
    run(rows, [_page(173, "profit_and_loss", "CONSOLIDATED STATEMENT OF COMPREHENSIVE INCOME"),
               _page(176, "changes_in_equity", "CONSOLIDATED STATEMENT OF CHANGES IN EQUITY")])
    assert rows[5].canonical_key == "sub__total_comprehensive_income"
    for li in rows[6:]:
        assert li.canonical_key == "is_retained__other_adj_to_retained_profits", li.source_label


def test_a_retained_profit_row_restating_the_years_loss_is_not_an_other_adjustment():
    """佳明集團 (Grand Ming) 2025/26 sheet 65: the statement of changes in equity's 'Loss for the
    year 年內虧損' (349,498) / (292,055) in the retained-profits column was swept into Other Adj to
    Retained Profits, whose formula already adds the profit for the year — the loss counted twice.
    It is refused, flagged; 'Transfer of reserves 儲備轉撥' (3,605) keeps its own line."""
    rows = [row("Loss before tax 除稅前虧損", "-340000", "-290000", page=62),
            row("Income tax expense 所得稅開支", "-9498", "-2055", page=62),
            row("Loss for the year 年內虧損", "-349498", "-292055", page=62),
            row("Total comprehensive income for the year 年內全面收益總額", "-344759", "-307628",
                page=62),
            row("Loss for the year 年內虧損", "-349498", "-292055", page=65, section=_ADJ,
                flags=_PL_ROW),
            row("Transfer of reserves 儲備轉撥", "-3605", page=65, section=_ADJ, flags=_PL_ROW)]
    run(rows, [_page(62, "profit_and_loss", "CONSOLIDATED STATEMENT OF PROFIT OR LOSS AND OTHER "
                                            "COMPREHENSIVE INCOME"),
               _page(65, "changes_in_equity", "CONSOLIDATED STATEMENT OF CHANGES IN EQUITY")])
    soce_loss = rows[4]
    assert soce_loss.canonical_key != "is_retained__other_adj_to_retained_profits"
    assert "residual_ineligible:restates the profit for the year" in soce_loss.confidence.flags
    assert rows[5].canonical_key == "is_retained__transfer_to_reserves"


@pytest.mark.parametrize("name", ["output_csv_icon_v1_template.json",
                                  "output_csv_indas_v1_template.json",
                                  "output_csv_usgaap_v1_template.json"])
def test_the_shipped_templates_mark_their_one_line_subtotals(name):
    """Every shipped template names the formula lines its face prints as one row (built by its
    script): those keep their printed figure where none of their parts is read."""
    tpl = json.loads((TEMPLATES / name).read_text(encoding="utf-8"))
    marked = [k for k, n in rollups.calculated_nodes(tpl).items()
              if (n.get("rollup") or {}).get("printed_alone_is_the_line")]
    assert marked


def test_a_dash_in_the_company_column_is_a_printed_nil_not_a_missing_part():
    """Lux Island Resorts 2025 (sheet 62, p.123) prints the group and the company side by side;
    the company, an investment holding company, prints "–" against 'Revenue from contracts with
    customers' (group 10,555,607). The operating profit requires revenue, and it read the dash as
    missing: the company's operating profit 307,618, right, went empty. The dash is a nil."""
    def v(basis, value, page=62):
        return {"basis": basis, "period_label": "current", "value": str(value),
                "provenance": {"page_index": page}}

    rows = [{"canonical_key": "is_pl__sales_revenues", "printed_in": "face",
             "values": [v("consolidated", 10555607)]},
            {"canonical_key": "is_pl__other_operating_income", "printed_in": "face",
             "values": [v("standalone", 786210)]},
            {"canonical_key": "is_pl__personnel_and_benefit_expenses", "printed_in": "face",
             "values": [v("standalone", -88930)]},
            {"canonical_key": "is_pl__other_operating_expenses", "printed_in": "face",
             "values": [v("standalone", -389662)]},
            {"canonical_key": "is_pl__net_operating_profit", "printed_in": "face",
             "values": [v("standalone", 307618)]}]
    shown = figures_as_shown(TEMPLATE, rows, "standalone", "current")
    assert shown["is_pl__net_operating_profit"] == 307618
    # A company statement printed on a page of its own is not read this way: revenue is missing.
    apart = [dict(r, values=[dict(x, provenance={"page_index": 70 if x["basis"] == "standalone"
                                                 else 62}) for x in r["values"]]) for r in rows]
    assert "is_pl__net_operating_profit" not in figures_as_shown(TEMPLATE, apart, "standalone",
                                                                 "current")
