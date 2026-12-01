"""ROWS PRINTED BELOW THE OPERATING PROFIT ARE NOT OPERATING COSTS.

The income statement's formula says where a row belongs; its printed position says which part of
the formula it is in. The rulebook's `residual_framework.sweep.position_cuts` names them: a row no
line claims, printed after the BOUND operating profit, goes to Other Non-Operating Inc(Exp) (inside
profit before tax, outside the operating profit); one printed after the bound profit before tax or
the bound profit for the year is swept nowhere and goes to review (`stages.residual._read_cuts`,
`_cut_of_rows`). A cost printed unsigned stays a cost below the cut
(`stages.normalize._negate_swept_costs_below_the_cut`).

Figures are copied from the pages cited (sheet = 0-based page index of the run).
"""
from __future__ import annotations

from decimal import Decimal

from tests.face_row_harness import face, row, run

PL = "profit_and_loss"


def _template_ctx():
    import json

    from tests.face_row_harness import TEMPLATES

    class _Ctx:
        template_def = json.loads((TEMPLATES / "output_csv_hk_v1_template.json")
                                  .read_text(encoding="utf-8"))

        def log(self, _msg):
            pass
    return _Ctx


def _cur(li, period="current"):
    return next(ev.value for ev in li.values.values() if ev.period_label == period)


# ADNOC Gas 2025, consolidated statement of profit or loss (sheet 49, US$ '000).
ADNOC = [
    ("Revenue", "18509161", "19064641"),
    ("- Minimum price", "-3711834", "-3610514"),
    ("- Profit sharing", "-6728003", "-7591633"),
    ("- Fuel gas payment", "-182099", "-182418"),
    ("Other operating income", "1134360", "1096552"),
    ("Employee costs", "-1104642", "-1111601"),
    ("Depreciation and amortisation", "-1299483", "-1216377"),
    ("Inventory consumption", "-52723", "-48800"),
    ("Other operating costs", "-386101", "-371382"),
    ("Other expenses, net", "-231395", "-188996"),
    ("Recharge of operating costs by AGP JV", "-251881", "-268005"),
    ("Share of results of equity accounted investees", "428294", "518538"),
    ("Recharges to related parties", "597523", "574891"),
    ("Operating profit", "6721177", "6664896"),
    ("Finance income", "104708", "127134"),
    ("Finance costs", "-176782", "-180125"),
    ("Profit before tax for the year", "6649103", "6611905"),
    ("Current income tax expense", "-1558562", "-1714663"),
    ("Deferred tax credit", "75219", "103941"),
    ("Profit for the year", "5165760", "5001183"),
]


def test_adnoc_the_tax_charge_binds_and_nothing_below_the_operating_profit_is_an_operating_cost():
    """ADNOC Gas 2025 sheet 49: 'Current income tax expense' (1,558,562) and 'Deferred tax credit'
    75,219 were swept into Other Operating Expenses, so the operating costs took the tax charge.
    The two tax rows now bind their lines, and no row printed after the bound 'Operating profit'
    6,721,177 / 6,664,896 is on Other Operating Expenses."""
    rows = [row(c, a, b, page=49) for c, a, b in ADNOC]
    run(rows, [face(PL, 49)])
    by = {li.source_label: li for li in rows}
    assert by["Operating profit"].canonical_key == "is_pl__net_operating_profit"
    assert by["Profit before tax for the year"].canonical_key == "is_pl__profit_loss_before_tax"
    assert by["Current income tax expense"].canonical_key == "is_pl__current_income_taxes"
    assert by["Deferred tax credit"].canonical_key == "is_pl__deferred_income_taxes_nc"
    tax = _cur(by["Current income tax expense"]) + _cur(by["Deferred tax credit"])
    assert tax == Decimal("-1483343")
    assert _cur(by["Current income tax expense"], "prior") + _cur(by["Deferred tax credit"], "prior") \
        == Decimal("-1610722")
    cut = [li.source_label for li in rows].index("Operating profit")
    for li in rows[cut + 1:]:
        assert li.canonical_key != "is_pl__other_operating_expenses", li.source_label


def test_cez_per_share_rows_after_the_profit_for_the_year_are_swept_nowhere():
    """CEZ 2025 sheet 165 (CZK m): 'Basic' and 'Diluted' 52.4 / 54.3 (CZK per share) are printed
    under 'Net income' and its attribution, and were swept into Other Operating Expenses. A row
    printed after the bound profit for the year is swept into no line."""
    rows = [row("Income before income taxes", "66894", "81742", page=165),
            row("Income taxes", "-39496", "-52623", page=165),
            row("Net income", "27398", "29119", page=165),
            row("Equity holders of the parent", "28107", "29163", page=165),
            row("Non-controlling interests", "709", "44", page=165),
            row("Basic", "52.4", "54.3", page=165),
            row("Diluted", "52.4", "54.3", page=165)]
    run(rows, [face(PL, 165)])
    assert rows[2].canonical_key == "is_pl__profit_loss_bef_extraord_items"
    for li in rows[5:]:
        assert li.canonical_key != "is_pl__other_operating_expenses", li.source_label


def test_a_cost_printed_unsigned_below_the_cut_is_still_a_cost():
    """Samsung Electronics 2025 sheet 8 (KRW m) prints every figure unsigned. 'Other non-operating
    expense' 1,575,901 and 'Financial expense' 11,733,764, swept below the operating profit into an
    either-signed line, ADDED into profit before tax (76,100,801 against 49,481,471 printed). Where
    the bound cost lines on the page and column are all positive, a swept row below the cut whose
    caption names only a cost is negated; a row that could be income keeps its sign."""
    from app.stages.normalize import _negate_swept_costs_below_the_cut

    spec = [
        ("Revenue", "333605938", "300870903", "sub__face_principal_revenue"),
        ("Cost of sales", "202235513", "186562268", "is_pl__cost_of_sales"),
        ("Gross profit", "131370425", "114308635", "is_pl__gross_profit"),
        ("Selling and administrative expenses", "87769374", "81582674", "is_pl__general_and_admin_expenses"),
        ("Operating profit", "43601051", "32725961", "is_pl__net_operating_profit"),
        ("Other non-operating income", "2267083", "1960338", None),
        ("Other non-operating expense", "1575901", "1625229", None),
        ("Share of net profit of associates and joint ventures", "682700", "751044", None),
        ("Financial income", "16240302", "16703304", None),
        ("Financial expense", "11733764", "12985684", None),
        ("Profit before income tax", "49481471", "37529734", "is_pl__profit_loss_before_tax"),
    ]
    rows = []
    for caption, cur, prior, key in spec:
        li = row(caption, cur, prior, page=8)
        if key:
            li.canonical_key = key
            li.confidence.method = "exact"
        else:
            li.canonical_key = "is_pl__other_non_operating_inc_exp"
            li.confidence.method = "residual"
            li.confidence.flags.append("residual_printed_below:is_pl__net_operating_profit")
        rows.append(li)
    doc, _ = run([], [face(PL, 8)], residual=False)
    doc.line_items = rows

    _Ctx = _template_ctx()

    assert _negate_swept_costs_below_the_cut(doc, _Ctx()) == 4
    by = {li.source_label: li for li in rows}
    assert _cur(by["Other non-operating expense"]) == Decimal("-1575901")
    assert _cur(by["Financial expense"], "prior") == Decimal("-12985684")
    assert _cur(by["Other non-operating income"]) == Decimal("2267083")
    assert _cur(by["Financial income"]) == Decimal("16240302")
    below = sum((_cur(by[c]) for c in ("Other non-operating income", "Other non-operating expense",
                                       "Share of net profit of associates and joint ventures",
                                       "Financial income", "Financial expense")), Decimal(0))
    assert _cur(by["Operating profit"]) + below == Decimal("49481471")


def test_a_face_that_signs_its_costs_keeps_the_swept_rows_as_printed():
    from app.stages.normalize import _negate_swept_costs_below_the_cut

    cost = row("Cost of sales", "-500", "-400", page=3)
    cost.canonical_key, cost.confidence.method = "is_pl__cost_of_sales", "exact"
    swept = row("Finance costs", "40", "30", page=3)
    swept.canonical_key, swept.confidence.method = "is_pl__other_non_operating_inc_exp", "residual"
    swept.confidence.flags.append("residual_printed_below:is_pl__net_operating_profit")
    doc, _ = run([], [face(PL, 3)], residual=False)
    doc.line_items = [cost, swept]

    _Ctx = _template_ctx()

    assert _negate_swept_costs_below_the_cut(doc, _Ctx()) == 0
    assert _cur(swept) == Decimal("40")


def test_petrobras_the_oci_tax_effect_binds_no_profit_and_loss_tax_line():
    """Petrobras 2025 sheet 4: the statement of comprehensive income prints a bare 'Deferred income
    tax' as the tax effect of its OCI items. The deferred-tax line's wording needs a qualifier
    (expense, charge, credit, income, benefit), so the bare caption does not bind it."""
    rows = [row("Net income", "110000", "36000", page=4),
            row("Actuarial gains (losses) on post-employment benefits", "-9000", "12000", page=4,
                section="Other comprehensive income"),
            row("Deferred income tax", "3060", "-4080", page=4,
                section="Other comprehensive income"),
            row("Total other comprehensive income", "-5940", "7920", page=4)]
    run(rows, [face(PL, 4)])
    assert rows[2].canonical_key != "is_pl__deferred_income_taxes_nc"


def test_read_cuts_ignores_an_unknown_key_and_a_set_without_cuts():
    from types import SimpleNamespace

    from app.stages.residual import _read_cuts

    assert _read_cuts(None) == []
    assert _read_cuts(SimpleNamespace(sweep=SimpleNamespace(position_cuts=[]))) == []
    cuts = _read_cuts(SimpleNamespace(sweep=SimpleNamespace(position_cuts=[
        {"section": "pl_s2_expenses", "after": ["is_pl__net_operating_profit"],
         "residual": "is_pl__other_non_operating_inc_exp", "colour": "blue"}])))
    assert len(cuts) == 1
    assert cuts[0].after[0] == "is_pl__net_operating_profit"
    assert cuts[0].residual == "is_pl__other_non_operating_inc_exp"


def test_the_shipped_set_declares_the_three_cuts():
    import json

    from tests.face_row_harness import SEED

    sweep = json.loads(SEED.read_text(encoding="utf-8"))["residual_framework"]["sweep"]
    afters = [tuple(c["after"]) for c in sweep["position_cuts"] if c.get("after")]
    assert len(afters) == 3
    assert any("is_pl__net_operating_profit" in a for a in afters)
    assert any("is_pl__profit_loss_before_tax" in a for a in afters)
    below_op = next(c for c in sweep["position_cuts"]
                    if "is_pl__net_operating_profit" in (c.get("after") or ()))
    assert below_op["residual"] == "is_pl__other_non_operating_inc_exp"
    # fix-all S5 (S5-01): and one cut that ENDS at the bound gross profit.
    befores = [c for c in sweep["position_cuts"] if c.get("before")]
    assert [c["before"] for c in befores] == [["is_pl__gross_profit"]]
    assert befores[0]["residual"] == "is_pl__cost_of_sales"
    assert befores[0]["opening"] == "sub__face_principal_revenue"


def test_a_current_period_tax_row_binds_the_current_tax_line():
    """Turk Telekom 2025 sheet 5 prints '- Current period tax expense' (6,905,161) beside '- Deferred
    tax expense' (14,025,498). Below the bound profit before tax an unclaimed row is swept nowhere,
    so the current tax row must bind its own line or the tax charge loses it."""
    rows = [row("Profit before tax from continuing operations", "43911191", "32271167", page=5),
            row("- Current period tax expense", "-6905161", "-1119974", page=5),
            row("- Deferred tax expense", "-14025498", "-20082748", page=5),
            row("Profit for the period", "22980532", "11068445", page=5)]
    run(rows, [face(PL, 5)])
    assert rows[1].canonical_key == "is_pl__current_income_taxes"
    assert rows[2].canonical_key == "is_pl__deferred_income_taxes_nc"


def test_a_bare_deferred_income_tax_row_in_the_tax_charge_binds_the_deferred_tax_line():
    """Credicorp-style tax charge (Peru 2025 sheet 12): 'Current income tax' and a bare 'Deferred
    income tax' printed between the profit before tax and the profit. Below the bound profit before
    tax an unclaimed row goes to review, so the deferred row binds its line. The same caption in an
    OCI section (Petrobras 2025 sheet 4, the tax effect of OCI items) stays in OCI."""
    rows = [row("Profit before income tax", "500", "400", page=12),
            row("Current income tax", "-120", "-103", page=12),
            row("Deferred income tax", "-7", "-53", page=12),
            row("Profit from continuing operations", "373", "244", page=12)]
    run(rows, [face(PL, 12)])
    assert rows[1].canonical_key == "is_pl__current_income_taxes"
    assert rows[2].canonical_key == "is_pl__deferred_income_taxes_nc"


def test_an_oci_tax_row_below_the_profit_is_not_the_profit_and_loss_tax_charge():
    """Square Pharmaceuticals 2024-25 sheet 110 (BDT, the company's combined statement) prints
    'Deferred Tax (Expense) / Income' twice: (268,077,998) in the tax charge and 40,624,230 as the
    tax effect of the OCI items under the profit. The second matched the deferred-tax line's shape;
    a tax-charge binding printed below the bound profit for the year is released to the sweep."""
    rows = [row("Profit Before Income Tax", "19211539154", "17964190262", page=110),
            row("Current Tax (Expense)", "-4289102568", "-4567377453", page=110),
            row("Deferred Tax (Expense) / Income", "-268077998", "270906291", page=110),
            row("Profit for the year", "14654358588", "13667719100", page=110),
            row("Remeasurement of defined benefit obligation", "-271737590", "-1139698649", page=110),
            row("Deferred Tax (Expense) / Income", "40624230", "129430765", page=110),
            row("Total other comprehensive income", "-231113360", "-1010267884", page=110)]
    run(rows, [face(PL, 110)])
    assert rows[2].canonical_key == "is_pl__deferred_income_taxes_nc"
    assert rows[5].canonical_key != "is_pl__deferred_income_taxes_nc"
    assert any(f.startswith("binding_released:") for f in rows[5].confidence.flags)
