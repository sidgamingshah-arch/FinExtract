"""A PRINTED FACE ROW NO LINE READS GOES TO THE OTHERS LINE OF THE SECTION IT IS PRINTED IN.

fix-all r3 lane E. The user's decision, on the rows lane A found unread on the Ind AS faces: "These
line items should go into others of the relevant sections". So a row under the expenses goes to
other expenses, a row under the income to other income, each at the sign its section gives it, and a
row printed after the expense total goes where the face's position cuts send it: below EBITDA, among
the charges, to other expenses; below the profit before exceptional items, to the exceptional items.
A profit is never swept. With every row read, the income-statement totals are their formulas
(`build_indas_pair`) and each printed total is only the check.

Every figure is a real page: tests/fixtures/b2 (the words `pdf_extract` reads), through the Ind AS
set's own mapping, residual and sign stages.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from app.api.routes.extractions import _serialize_rows
from app.services import rollups
from app.services.working_view import build_working_view
from tests.test_code_fixes_hold_on_every_template import _run, _set, _template


def _through(fixture: str):
    doc, logs = _run("indas", fixture, normalise=True)
    rows = _serialize_rows(doc, build_working_view(_set("indas")))
    basis = next(v["basis"] for r in rows for v in r["values"])
    shown = {p: rollups.figures_as_shown(_template("indas"), rows, basis, p)
             for p in ("current", "prior")}
    return doc, shown, logs


def _row(doc, caption: str):
    hits = [li for li in doc.line_items if (li.source_label or "").startswith(caption)]
    assert hits, f"no row captioned {caption!r}"
    return hits[0]


def _figures(li) -> list[Decimal]:
    return [ev.value for ev in li.values.values()]


def _profits(shown, period: str) -> tuple:
    g = shown[period]
    return (round(g["is_pl__profit_loss_before_tax"], 2), round(g["is_pl__profit_for_the_year"], 2))


@pytest.mark.parametrize("fixture, captions, profits", [
    # IndiGo 2024-25 consolidated (sheet 233) prints six expense rows of its own under 'Expenses':
    # 'Aircraft fuel expenses' 261,973 / 239,046 among them. Unread, the formula's profit before
    # tax came to 557,739 against the 75,934 printed.
    ("fix_indigo_income_statement",
     ["Aircraft fuel expenses", "Aircraft and engine rentals", "Supplementary rentals",
      "Airport fees and charges", "Purchase of stock-in-trade (In-flight)",
      "Foreign exchange loss (net)"],
     {"current": (75934, 72584), "prior": (80493, 81725)}),
    # JSW Steel 2024-25 consolidated (sheet 276): 'Mining premium and royalties' 9,144 / 10,011.
    ("fix_jsw_consolidated_income_statement", ["Mining premium and royalties"],
     {"current": (5077, 3491), "prior": (13380, 8973)}),
    # Mukand 2024-25 consolidated (sheet 178): '(h) Expenditure transferred to Capital Accounts /
    # Capital Work in Progress' (1.54) / (1.06), a credit among the expenses, kept as printed.
    ("xr_mukand_consolidated_income_statement", ["(h) Expenditure transferred"],
     {"current": (118.30, 75.89), "prior": (126.83, 103.85)}),
])
def test_an_expense_row_no_line_reads_is_an_other_expense(fixture, captions, profits):
    doc, shown, _logs = _through(fixture)
    for caption in captions:
        li = _row(doc, caption)
        assert li.canonical_key == "is_pl__other_expenses", caption
        assert li.confidence.method == "residual", caption
    for period, (pbt, pfy) in profits.items():
        assert _profits(shown, period) == (pytest.approx(pbt), pytest.approx(pfy)), period
    # 'Other expenses' itself is still read, and is one of the line's parts.
    own = _row(doc, "Other expenses" if "mukand" not in fixture else "(g) Other Expenses")
    assert own.canonical_key == "is_pl__other_expenses"


def test_mukand_credit_keeps_its_printed_sign():
    doc, _shown, _logs = _through("xr_mukand_consolidated_income_statement")
    assert _figures(_row(doc, "(h) Expenditure transferred")) == [Decimal("-1.54"), Decimal("-1.06")]


def test_rows_under_an_exceptional_items_heading_are_the_exceptional_items():
    # HCLTech 2025-26 standalone (sheet 299) prints 'III Profit before exceptional items and tax'
    # 16,705 / 16,474, the heading 'Exceptional items', 'One time impact of New labour codes' 948
    # and 'One time impact of a material Bilateral Advance Pricing Agreement' 5,733 in the current
    # year only, then 'V Profit before tax' 10,024 / 16,474. They are deducted by their place, and
    # the prior year, with no exceptional item, proves nothing either way.
    doc, shown, logs = _through("e_hcltech_standalone_income_statement")
    for caption, figure in (("One time impact of New labour codes", "-948"),
                            ("One time impact of a material Bilateral", "-5733")):
        li = _row(doc, caption)
        assert li.canonical_key == "is_pl__exceptional_items", caption
        assert _figures(li) == [Decimal(figure)], caption
    assert any("exceptional_items_oriented" in line for line in logs)
    assert shown["current"]["is_pl__exceptional_items"] == pytest.approx(-6681)
    assert _profits(shown, "current") == (pytest.approx(10024), pytest.approx(7627))
    assert _profits(shown, "prior") == (pytest.approx(16474), pytest.approx(12266))
    # 'Outsourcing costs' 8,852 / 7,437, under the expenses, is an other expense.
    assert _row(doc, "Outsourcing costs").canonical_key == "is_pl__other_expenses"


def test_an_income_among_the_charges_below_ebitda_is_other_income():
    # Laurus Labs 2025-26 consolidated (sheet 137): 'III. Earnings before Interest, Tax,
    # Depreciation and Amortisation' 1,826.09, 'Depreciation and amortisation expense' 480.05,
    # 'Finance income' (6.57) / (15.17), 'Finance costs' 170.73, 'IV. Profit before tax' 1,181.88.
    # 1,826.09 - 480.05 + 6.57 - 170.73 = 1,181.88: an income printed in brackets among unsigned
    # charges. fix-all r4 lane B: it is other income, at its income sign (the cut's `income`).
    doc, shown, _logs = _through("fix_laurus_income_statement")
    li = _row(doc, "Finance income")
    assert li.canonical_key == "is_pl__other_income"
    assert _figures(li) == [Decimal("6.57"), Decimal("15.17")]
    assert [ev.value_raw for ev in li.values.values()] == [Decimal("-6.57"), Decimal("-15.17")]
    assert "residual_printed_below:is_pl__ebitda" in li.confidence.flags
    assert shown["current"]["is_pl__profit_for_the_year"] == pytest.approx(890.14)
    assert shown["prior"]["is_pl__profit_for_the_year"] == pytest.approx(358.34)


def test_a_share_of_associates_printed_after_the_tax_is_inside_the_profit_for_the_year():
    # Laurus Labs 2025-26 consolidated (sheet 137) prints 'IV. Profit before tax' 1,181.88 /
    # 484.29, the tax, 'VI. Profit for the year before share of profit/(loss) from associates and
    # joint venture' 889.85, then 'VII. Share of profit/(loss) from associates and joint venture,
    # net of tax' 0.29 / 3.93 and 'VIII. Profit for the year after share ...' 890.14 / 358.34. The
    # share is printed after the tax, so it is inside the profit for the year and not the profit
    # before tax (`Rollup.counted_above`, `Rollup.added_below`); where a face prints it above the
    # profit before exceptional items (Asian Paints, JSW Steel, HUL) it is inside that profit.
    doc, shown, logs = _through("fix_laurus_income_statement")
    share = _row(doc, "VII. Share")
    assert share.canonical_key == "is_pl__share_of_profit_of_associates"
    assert all("printed_below:is_pl__profit_loss_before_tax" in ev.confidence.flags
               for ev in share.values.values())
    assert _profits(shown, "current") == (pytest.approx(1181.88), pytest.approx(890.14))
    assert _profits(shown, "prior") == (pytest.approx(484.29), pytest.approx(358.34))
    _doc, ap, _ = _through("s5_asianpaints_income_statement")
    assert ap["current"]["is_pl__profit_before_exceptional_items_and_tax"] == pytest.approx(6161.05)


def test_a_profit_printed_among_the_charges_is_never_swept():
    # Asian Paints 2025-26 consolidated (sheet 232) prints 'PROFIT BEFORE SHARE OF PROFIT IN
    # ASSOCIATES, EXCEPTIONAL ITEMS AND TAX' 5,995.46 after the charges below EBITDA. No line reads
    # it; as an expense it would be counted a second time.
    doc, shown, _logs = _through("s5_asianpaints_income_statement")
    li = _row(doc, "PROFIT BEFORE SHARE OF PROFIT")
    assert li.canonical_key is None
    assert any(f.startswith("residual_never_sweep:exclude_hints") for f in li.confidence.flags)
    assert _profits(shown, "current") == (pytest.approx(6003.44), pytest.approx(4394.69))
    assert _profits(shown, "prior") == (pytest.approx(5103.07), pytest.approx(3709.71))


def test_a_printed_other_income_row_returns_to_its_own_line():
    # Chemplast Sanmar 2024-25 consolidated (sheet 220) glues the 'Expenses' heading onto 'Total
    # Income' ('Total Income Expenses' 4,393.12), so no income total is bound and the walk from
    # 'Other income' 47.05 reaches 'Total expenses'. Its caption is its own line's.
    doc, shown, _logs = _through("s3_chemplast_profit_and_loss")
    li = _row(doc, "Other income")
    assert li.canonical_key == "is_pl__other_income"
    assert "residual_returned_to_its_own_line:is_pl__other_income" in li.confidence.flags
    assert shown["current"]["is_pl__total_income"] == pytest.approx(4393.12)
    assert _profits(shown, "current") == (pytest.approx(-169.07), pytest.approx(-110.36))
