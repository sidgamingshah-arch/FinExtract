"""The cross-template review fixes (fix-all, cross-template round), each on the real page it was found on.

Every page here is a real page of a reference filing, cut as the product's own readers read it
(tests/fixtures/b2/*.json: the words `pdf_extract` reads, classify's lines, or a page's raw spans
with the glyphs its text trace maps to no character), and goes through each template's own
line-item set:

* R1 — the tax rule reads which way the active template's profit takes the tax (ICON subtracts it,
  Ind AS says so, Hong Kong adds it), so a charge printed in brackets (HUL) and a credit printed
  unsigned (Chemplast) are stored as each formula needs; a set's sign block must name every role
  whose Hong Kong keys it does not carry;
* R3 — the profit attribution reads the set's own owners' and non-controlling interests' lines, and
  the second and third attribution (OCI, total comprehensive income) are not the profit's (HCLTech);
* R4, P8, P7 — the tax of earlier years on ICON and HK, and the shorter MSME trade-payables
  captions on Ind AS and ICON (Mukand);
* C1 — a shifted-font word that the shift turns into digits is still decoded (Mukand's 'EURO',
  'KMP'), and a plain word under the same font name is not (its 'USD');
* C2 — a row printed after the equity's own total and above the next section's banner, which the
  face's totals leave out, binds no line (Nokia's parent 'Provisions');
* C3 — a number inside a figure column is not a note reference (Hyperstrong);
* P1 — the net change in cash printed with its formula '[A+B+C]' is no part of financing (Mukand);
* P2 — an equity-statement component on no line of the set is no part, so the balance sheet's lump
  stays the part (Mukand standalone, Ind AS);
* P5 — a printed 'Others' line numbered '(5)' returns to its own bucket (Mukand standalone).
"""
from __future__ import annotations

import copy
import json
from decimal import Decimal

import pytest

from app.core.models import DocumentModel
from app.core.models.enums import PrintedIn
from tests.b2_page import FIXTURES, fixture, read
from tests.face_row_harness import face
from tests.test_code_fixes_hold_on_every_template import TEMPLATES, _ctx, _line, _run, _set


def _figures(doc, caption: str) -> list[Decimal]:
    return [ev.value for ev in _line(doc, caption).values.values()]


def _bound(doc, key: str) -> list:
    return [li for li in doc.line_items if li.canonical_key == key]


# ── R1: the tax takes the sign the active template's profit needs ──────────────────────────────────

@pytest.mark.parametrize("set_name, current, deferred", [
    ("icon", "pl_icon__current_tax", "pl_icon__deferred_tax"),
    ("indas", "is_pl__current_income_taxes", "is_pl__deferred_income_taxes_nc"),
])
def test_a_charge_printed_in_brackets_is_stored_positive_where_the_profit_subtracts_it(
        set_name, current, deferred):
    # HUL 2024-25 consolidated (sheet 185): 'Profit before tax 14,415', 'Current tax (3,620)',
    # 'Deferred tax (124)', 'PROFIT FOR THE YEAR (A) 10,671'. ICON's 'Net Profit (12 - 13)' is profit
    # before tax LESS the provision for taxes; kept in brackets the tax was added, and ICON's profit
    # after tax (a formula) came to 17,862 against the printed 10,671.
    doc, logs = _run(set_name, "fix_hul_income_statement", normalise=True)
    assert _figures(doc, "Current tax") == [Decimal("3620"), Decimal("3521")]
    assert _figures(doc, "Deferred tax") == [Decimal("124"), Decimal("123")]
    assert [li.canonical_key for li in doc.line_items
            if li.source_label in ("Current tax", "Deferred tax")] == [current, deferred]
    assert any("tax_oriented_by_bottom_line" in line for line in logs)


@pytest.mark.parametrize("set_name", ["icon", "indas"])
def test_a_credit_printed_unsigned_under_a_loss_is_stored_negative_there(set_name):
    # Chemplast Sanmar 2024-25 consolidated (sheet 220): '(169.07)' before tax, 'Deferred tax 58.71',
    # '(110.36)' after: a credit. Stored +58.71 it was read as a charge, and ICON's profit after tax
    # came to (227.78). The prior year's block is the deferred tax and 'b) Earlier years' 1.69.
    doc, _ = _run(set_name, "s3_chemplast_profit_and_loss", normalise=True)
    assert _figures(doc, "Deferred tax") == [Decimal("-58.71"), Decimal("-65.45")]
    assert _figures(doc, "b) Earlier years") == [Decimal("-1.69")]


def test_the_hong_kong_profit_adds_the_tax_and_its_charge_stays_negative():
    # The same HUL page on the HK template, whose 'Profit(Loss) Bef Extraord Items' is profit
    # before tax PLUS Total Income Tax: the charge printed in brackets is already the sign it needs.
    doc, _ = _run("hk", "fix_hul_income_statement", normalise=True)
    assert _figures(doc, "Current tax") == [Decimal("-3620"), Decimal("-3521")]


def test_which_way_each_template_takes_the_tax():
    from app.stages.normalize import tax_in_profit

    for name, want in (("hk", "added"), ("icon", "subtracted"), ("indas", "subtracted"),
                       ("usgaap", None)):
        assert tax_in_profit(_ctx(name, [])) == want, name


def test_a_sign_block_must_name_the_roles_whose_hong_kong_keys_the_set_lacks():
    from app.schemas.line_items import load_line_item_set

    raw = json.loads((TEMPLATES / "output_csv_indas_line_items.json").read_text(encoding="utf-8"))
    del raw["sign_keys"]["profit_for_the_year"]           # left to is_pl__profit_loss_bef_extraord_items
    with pytest.raises(ValueError, match="profit_for_the_year"):
        load_line_item_set(raw, resolve=False)
    raw["sign_keys"]["profit_for_the_year"] = []          # named empty: the rule does not apply
    load_line_item_set(raw, resolve=False)


# ── R3: the profit attribution is read once, on the set's own lines ───────────────────────────────

def test_the_comprehensive_income_attributions_are_not_the_profits():
    # HCLTech 2025-26 consolidated (sheets 374-375): the profit, the OCI and the total comprehensive
    # income are each attributed to 'Owners of the Company' and 'Non-controlling interest', and all
    # six rows bound the Ind AS profit-attribution lines (NCI 28 against a printed 10).
    doc, _ = _run("indas", "xr_hcltech_consolidated_income_statement_374",
                  "xr_hcltech_consolidated_income_statement_375")
    nci = _bound(doc, "is_pl__profit_attributable_to_nci")
    owners = _bound(doc, "is_pl__profit_attributable_to_owners")
    assert [[ev.value for ev in li.values.values()] for li in nci] == [[Decimal("10"), Decimal("9")]]
    assert [[ev.value for ev in li.values.values()] for li in owners] == [
        [Decimal("16642"), Decimal("17390")]]
    released = [li for li in doc.line_items if "nci_not_the_profit_attribution" in li.confidence.flags]
    assert len(released) == 4 and all(li.parent_id for li in released)


# ── R4, P8, P7: the earlier years' tax and the MSME trade payables ───────────────────────────────

@pytest.mark.parametrize("set_name, key", [
    ("icon", "pl_icon__current_tax"),
    ("hk", "is_pl__prior_year_tax_adj"),
    ("indas", "is_pl__earlier_years_tax"),
])
def test_the_tax_of_earlier_years_reaches_each_sets_line(set_name, key):
    # Mukand 2024-25 consolidated (sheet 178): 'Excess/(Short) provision for tax in respect of
    # earlier years' (0.20), between the deferred tax (42.21) and 'Total Tax Expense' (42.41). On
    # ICON and HK it reached no line, so the tax (a formula) was 42.21.
    doc, _ = _run(set_name, "xr_mukand_consolidated_income_statement")
    assert _line(doc, "Excess/(Short) provision for tax in respect of earlier years").canonical_key == key


@pytest.mark.parametrize("set_name, key", [
    ("indas", "bs_cl__trade_payables_cp"),
    ("icon", "bs_icon__sundry_creditors_trade"),
])
def test_the_shorter_msme_captions_are_trade_payables(set_name, key):
    # Mukand 2024-25 standalone (sheet 119): '(ii) Trade Payables', then 22.77 and 571.57; swept,
    # they took other current liabilities to 900.92 against 306.58 printed.
    doc, _ = _run(set_name, "xt_mukand_standalone_balance_sheet")
    for caption in ("Dues to Micro Enterprises and Small Enterprises",
                    "Other than to Micro Enterprises and Small Enterprises"):
        assert _line(doc, caption).canonical_key == key
    assert _figures(doc, "(b) Other Current Liabilities") == [Decimal("306.58"), Decimal("108.78")]


# ── C1: the shifted font is told by its glyphs ────────────────────────────────────────────────────

def _decoded(name: str, *, glyphs: bool = True) -> dict[str, list[str]]:
    from app.services.pdf_extract import unshift_spans

    raw = json.loads((FIXTURES / f"{name}.json").read_text())
    spans = copy.deepcopy(raw["spans"])
    unmapped = frozenset((round(a, 1), round(b, 1)) for a, b in raw["unmapped"]) if glyphs else None
    unshift_spans(spans, unmapped=unmapped)
    out: dict[str, list[str]] = {}
    for a, b in zip(raw["spans"], spans):
        out.setdefault(a["text"], []).append(b["text"])
    return out


def test_a_shifted_word_that_reads_as_digits_is_still_decoded():
    # Mukand 2024-25 sheet 168 (derivatives note): the prior-year 'EURO' is set in the shifted
    # ArialMT, where it reads '(852'; the plain 'USD' beside it is set in a mapped ArialMT. Read by
    # shape alone, '(852' was left as a figure and 'USD' was decoded to 'rpa'.
    got = _decoded("xr_mukand_derivatives_note_spans")
    assert set(got["(852"]) == {"EURO"}
    assert set(got["USD"]) == {"USD"}
    # …and sheet 158 (related parties): '…payable to Relatives of KMP', 'KMP' read '.03'.
    assert _decoded("xr_mukand_related_party_note_spans")[".03"] == ["KMP"]


def test_with_no_text_trace_the_shape_test_decides_as_before():
    got = _decoded("xr_mukand_derivatives_note_spans", glyphs=False)
    assert set(got["(852"]) == {"(852"}


# ── C2: a row the face prints outside every section ───────────────────────────────────────────────

def test_a_row_after_the_equitys_total_and_before_the_next_banner_binds_no_line():
    # Nokia 2025 parent company (sheet 266): 'Total equity 17,269 / 14,707', then 'Provisions 30 /
    # 30' as a block of its own, then the 'Non-current liabilities' banner; the printed totals of
    # equity and of liabilities (10,574 / 13,590) both leave it out. Swept into equity, the total
    # equity came to 17,300; read as a non-current provision, the liabilities were 30 over.
    doc, _ = _run("hk", "xr_nokia_parent_balance_sheet")
    provisions = _line(doc, "Provisions")
    assert provisions.canonical_key is None
    assert "printed_outside_every_section" in provisions.confidence.flags
    equity = [li for li in doc.line_items if li.canonical_key and li.canonical_key.startswith("bs_equity__")
              and li.canonical_key != "bs_equity__total_equity_and_reserves"]
    # The printed parts, which the filing's own rounding sums to 17,270 against its 17,269.
    assert sum(next(iter(li.values.values())).value for li in equity) == Decimal("17270")
    ncl = [li for li in doc.line_items if li.canonical_key and li.canonical_key.startswith("bs_ncl__")
           and li.canonical_key != "bs_ncl__total_non_current_liabilities"]
    assert sum(next(iter(li.values.values())).value for li in ncl) == Decimal("2087")


# ── C3: a number in a figure column is no note reference ──────────────────────────────────────────

def _lines(name: str):
    return json.loads((FIXTURES / f"{name}.json").read_text())


@pytest.mark.parametrize("name, text, y", [
    # '境内会计师事务所审计年限  4' (auditor tenure), the '4' under '450,000.00'.
    ("xr_hyperstrong_auditor_tenure_lines", "4", 445),
    # The last digit of '1,108,589.8' wrapped onto the next line of the equity statement.
    ("xr_hyperstrong_equity_statement_lines", "5", 187),
    # …and of '578,117,525.7'.
    ("xr_hyperstrong_equity_statement_wrapped_lines", "1", 293),
])
def test_a_number_inside_a_figure_column_is_not_a_note_reference(name, text, y):
    from app.stages import classify

    page = _lines(name)
    hits = [l for l in page["lines"] if l["text"] == text and abs(l["y"] - y) < 3]
    assert hits
    assert not any(classify._note_reference_line(l, page["lines"]) for l in hits)


def test_a_note_column_still_holds_note_references():
    # Mukand 2024-25 sheet 181 closes its cash flow 'Material Accounting Policies  1' and 'Notes
    # forming part of … 2 - 53', in the note column left of the figures.
    from app.stages import classify

    page = _lines("xt_mukand_consolidated_cash_flow_end_lines")
    refs = [l for l in page["lines"] if l["text"] in ("1", "2 - 53")]
    assert refs and all(classify._note_reference_line(l, page["lines"]) for l in refs)


# ── P1: the net change in cash is no part of financing ───────────────────────────────────────────

def test_the_net_change_with_its_formula_is_not_swept_into_financing():
    # Mukand 2024-25 consolidated (sheet 181): 'Net (decrease) in cash and cash equivalents -
    # [A+B+C]' (29.41) / 11.65, under 'Net cash (used in) financing activities - [C]'. Swept on the
    # HK template it went into Other financing, and the prior financing total (a formula) came to
    # (140.68) against the printed (152.33).
    doc, _ = _run("hk", "xr_mukand_consolidated_cash_flow_end")
    row = _line(doc, "Net (decrease) in cash and cash equivalents - [A+B+C]")
    assert row.canonical_key != "cf_financing__other_financing_cash_flows"
    assert any(f.startswith("residual_ineligible:total caption") for f in row.confidence.flags)


# ── P2 and P5: the Mukand standalone balance sheet on Ind AS ─────────────────────────────────────

def _mukand_standalone_with_its_equity_statement(set_name: str):
    from app.services.equity_matrix import transpose_closing_balances
    from app.stages.map_ontology import MapOntologyStage
    from app.stages.residual import ResidualStage

    items, sources = [], []
    for i, name in enumerate(("xt_mukand_standalone_balance_sheet",
                              "xr_mukand_standalone_changes_in_equity")):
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
    assert transpose_closing_balances(doc, log=logs.append) > 0
    ctx = _ctx(set_name, logs)
    MapOntologyStage().run(doc, ctx)
    ResidualStage().run(doc, ctx)
    return doc


@pytest.mark.parametrize("set_name, lump_key, equity_lines", [
    ("indas", "bs_equity__other_equity", ("bs_equity__",)),
    ("icon", "bs_icon__other_reserves", ("bs_icon__share_capital", "bs_icon__share_premium",
                                         "bs_icon__other_reserves", "bs_icon__general_reserve",
                                         "bs_icon__capital_redemption_reserve",
                                         "bs_icon__surplus_or_deficit_in_profit_and_loss")),
    ("hk", "bs_equity__other_equity", ("bs_equity__",)),
])
def test_an_equity_lump_whose_components_are_not_all_lines_is_the_part(set_name, lump_key,
                                                                      equity_lines):
    # Mukand 2024-25 standalone (sheets 119 and 121): '(b) Other Equity' 815.31 / 758.29 is the sum
    # of the equity statement's seven closing components. On Ind AS none is a line of the set (the
    # lump was unfiled and total equity came to the share capital alone, 144.51 against 959.82
    # printed); on ICON two are on no line and one shares the lump's line (net worth 1,819.12); on
    # HK some reach no line (631.02). The lump is the part, and the equity adds up to the print.
    doc = _mukand_standalone_with_its_equity_statement(set_name)
    assert _line(doc, "(b) Other Equity").canonical_key == lump_key
    assert _figures(doc, "(b) Other Equity") == [Decimal("815.31"), Decimal("758.29")]
    total = sum(ev.value for li in doc.line_items
                if li.canonical_key and li.canonical_key.startswith(equity_lines)
                and "total" not in li.canonical_key
                for ev in li.values.values() if ev.period_label == "current")
    assert total == Decimal("959.82")  # the printed 'Total Equity'


def test_a_numbered_others_line_returns_to_its_own_bucket():
    # Mukand 2024-25 standalone (sheet 119): '(5) Other Non-Current Assets' 39.39 and '(3) Other
    # Current Assets' 114.52 are the Schedule III lines themselves; the bracketed number read as a
    # mainland sub-enumeration and both were refused.
    doc, _ = _run("indas", "xt_mukand_standalone_balance_sheet")
    assert _line(doc, "(5) Other Non-Current Assets").canonical_key == "bs_nca__other_non_current_assets"
    assert _line(doc, "(3) Other Current Assets").canonical_key == "bs_ca__other_current_assets"
    assert _figures(doc, "(5) Other Non-Current Assets") == [Decimal("39.39"), Decimal("24.57")]


def test_every_shipped_set_names_its_sign_block_in_full():
    from app.schemas.line_items import SIGN_KEY_DEFAULTS

    for name in ("icon", "indas", "usgaap"):
        block = _set(name).sign_keys
        keys = {d.key for d in _set(name).items}
        for role, defaults in SIGN_KEY_DEFAULTS.items():
            assert role in block or not defaults or set(defaults) & keys, (name, role)
