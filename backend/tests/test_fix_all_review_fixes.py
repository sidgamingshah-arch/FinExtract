"""Review fixes on the fix-all branch.

Every page here is a real page of a measured filing, cut as the product's own word reader reads it
(tests/fixtures/b2/fix_*.json):

* a per-share figure printed with a decimal point under a column of comma-grouped thousands keeps
  its decimal point, whatever words stand between 'per' and 'share' (Air Astana 2025, CR-2);
* the derivative part of a current FVTPL note reads the note's derivative ASSET rows only: not the
  whole note's current portion (Far East Horizon, Hon Kwok, Lai Sun) and not the forward contracts
  printed under the note's liabilities heading (MediaTek); 300319's 远期结售汇 still reads (R1, R2);
* a change in inventories printed among a face's unsigned costs is a cost: a bracket is a stock
  increase, stored positive on the increase-positive line (HUL, Indigo, P2);
* a note row whose one figure is its page's printed number is the running header, not a figure
  (BHP), and a cascade rung does not borrow a face line whose caption the asking line excludes
  (OMV's cash-flow 'Depreciation, amortization, impairments and write ups', P6, by the rung's
  `lent_caption_none`);
* a row bound to the non-operating line but printed above the face's own operating profit is swept
  among the operating rows it is printed with (Singtel 'Exceptional items', R5);
* an Ind AS face's note reference before a caption ('21.a Current tax') is not part of the name,
  and the 'Profit for the year before share of ...' and '..., net of tax' share rows bind their
  lines (Indigo, Laurus, P3);
* exceptional items printed between the profit before them and the profit before tax take the sign
  that printed arithmetic gives them, and a tax block that prints its own total is oriented by the
  profit before tax and the profit after it, parts and all (JSW Steel, Asian Paints, P3);
* the revenue rows the income-block rule places on the face revenue part add up to the revenue the
  cascade reads (Asian Paints, P5).
"""
from __future__ import annotations

import json
import pathlib
from decimal import Decimal

import pytest

from app.schemas.line_items import load_line_item_set
from app.services import note_sourced
from app.services.notes_extract import extract_note_tables
from app.services.row_reconstruct import in_force_rules
from tests.b2_page import read, row, words

TEMPLATES = pathlib.Path(__file__).resolve().parents[1] / "app" / "sample" / "templates"


@pytest.fixture(scope="module")
def hk_set():
    return load_line_item_set(json.loads((TEMPLATES / "output_csv_hk_line_items.json")
                                         .read_text(encoding="utf-8")), resolve=True)


def _notes(name: str, carry=None):
    scope, norm = in_force_rules()
    return extract_note_tables(words(name), page_index=0, document_id="fixture",
                               source_kind="native", scope=scope, normalisation=norm,
                               carry_note=carry)


# ── CR-2: a per-share row keeps its decimal point ───────────────────────────────────────────────

def test_a_book_value_per_ordinary_share_keeps_its_decimal_point():
    # Air Astana 2025 sheet 119 prints 'Book value per ordinary share (in USD)' 1.025 / 1.104 in the
    # columns whose other figures group thousands with ',' (472,876 / 488,702 cash). The
    # dot-grouped rule read them as 1,025 / 1,104; the Petrobras slip it was built for still reads.
    items, logs = read("fix_kz_air_astana_balance_sheet")
    hit = next(r for r in items if (r.source_label or "").startswith("Book value per ordinary share"))
    assert [str(v.value) for v in hit.values.values()][:2] == ["1.025", "1.104"]
    assert not any("dot_grouped_figures_read_as_thousands" in line for line in logs)
    assert row(items, "Cash and cash equivalents")[2][:2] == ["472876", "488702"]


# ── R1 / R2: the derivative rows of a current FVTPL note ────────────────────────────────────────

_FVTPL_TITLE = r"fair value through profit or loss|交易性金融资产"


def _derivatives(hk_set, *tables) -> dict[tuple[str, str], Decimal]:
    item = next(i for i in hk_set.items if i.key == "sub__fa_cp_fvtpl_note_derivatives")
    # The shipped part, found by its note title (finding a note by meaning is pinned elsewhere).
    part = item.model_copy(update={"note_source": item.note_source.model_copy(
        update={"note_title_any": [_FVTPL_TITLE]})})
    hits = note_sourced.select_rows(part, [t for ts in tables for t in ts], {"current", "prior"})
    return {slot: amount for slot, (amount, _rows) in note_sourced.resolve(hits, "sum").items()}


@pytest.mark.parametrize("name", [
    # Far East Horizon 2024 sheet 279, note 20: unlisted / listed equity and unlisted debt
    # investments, 'Analysed into: Current portion 3,467,958 / 1,735,854'.
    "fix_feh_fvtpl_note_20",
    # Hon Kwok 2023-24 sheet 128, note 21: key-management insurance, listed equity and unlisted
    # investment, 'Analysed for reporting purposes as: Current assets 6,918 / 7,406'.
    "fix_honkwok_fvtpl_note_21",
    # Lai Sun Garment 2024-25 sheet 285, note 26: listed and unlisted investments, 'Less: Portion
    # classified as current' (174,822) / (70,948).
    "fix_laisun_fvtpl_note_26",
])
def test_a_note_with_no_derivative_row_gives_the_derivative_part_nothing(hk_set, name):
    assert _derivatives(hk_set, _notes(name)) == {}


def test_forward_contracts_under_the_liabilities_heading_are_not_a_derivative_asset(hk_set):
    # MediaTek 2025 sheets 47-48, note 6: 'Current / Forward exchange contracts 5,131 / 265,406'
    # under the financial assets, then 'Held for trading financial liabilities / Forward exchange
    # contracts $3,313 / $4,229' at the top of the next sheet. Only the assets are the part's.
    title = "Financial assets and financial liabilities at fair value through profit or loss"
    got = _derivatives(hk_set, _notes("fix_tw_mediatek_fvtpl_note_47"),
                       _notes("fix_tw_mediatek_fvtpl_note_48", carry=("6", title)))
    assert sorted(got.values()) == [Decimal("5131"), Decimal("265406")]


def test_a_forward_contract_inside_the_cas_trading_assets_note_still_reads(hk_set):
    # 300319 2024 sheet 145, note 七、2 交易性金融资产: 其中：远期结售汇 565,202.29 in the prior
    # year, inside 181,124,711.32.
    got = _derivatives(hk_set, _notes("fix_maijie_fvtpl_note_2"))
    assert list(got.values()) == [Decimal("565202.29")]


# ── P2: a change in inventories printed among unsigned costs ────────────────────────────────────

def _normalised(name: str):
    from tests.test_face_line_binding_and_sign_orientation import _run
    doc, _ = _run(name)
    return doc


@pytest.mark.parametrize("name, figures", [
    # HUL 2024-25 sheet 185 (the statement half): 'Changes in inventories of finished goods,
    # work-in-progress and stock-in-trade (153) / (11)' between 'Purchases of stock-in-trade' and
    # 'Employee benefits expense', every cost printed unsigned. A stock increase of 153 / 11.
    ("fix_hul_income_statement", ["153", "11"]),
    # Indigo 2024-25 sheet 233: 'Changes in inventories of stock-in-trade (2) / 54'.
    ("fix_indigo_income_statement", ["2", "-54"]),
])
def test_an_inventory_change_printed_among_unsigned_costs_is_read_as_a_cost(name, figures):
    doc = _normalised(name)
    li = next(li for li in doc.line_items
              if li.canonical_key == "is_pl__changes_in_inventories_incr_dcr")
    assert [str(v.value) for v in li.values.values()][:2] == figures
    assert "inventory_change_printed_as_a_cost" in li.confidence.flags


# ── P6: depreciation in operating expenses ──────────────────────────────────────────────────────

def test_a_running_header_read_with_its_folio_is_not_a_depreciation_charge(hk_set):
    # BHP 2026 sheet 154 (printed page 151), the continuation of note 11: the running header
    # 'Operating and Financial Review Sustainability Report Governance Financial Statements
    # Additional Information 151' is read as a row printing 151. The run carried the previous
    # sheet's heading 'Depreciation basis ...' onto it as its group, which is how the depreciation
    # part matched it; the group is set here as the run read it.
    from app.stages.note_sourced import _without_page_folios

    tables = _notes("fix_bhp_ppe_note_continued", carry=("11", "Property, plant and equipment"))
    header = next(r for t in tables for r in t.items
                  if r.raw_label.startswith("Operating and Financial Review"))
    header.group_hint = ("Depreciation basis Not applicable On a component-by-component basis "
                         "using the units of production")
    item = next(i for i in hk_set.items if i.key == "sub__ppe_depreciation")
    part = item.model_copy(update={"note_source": item.note_source.model_copy(
        update={"note_title_any": ["Property, plant and equipment"]})})
    hits = note_sourced.select_rows(part, tables, {"current", "prior"})
    assert [h.amount for h in hits] == [Decimal("151")]
    logs: list[str] = []
    assert _without_page_folios(hits, {0: Decimal("151")}, part.key, logs.append) == []
    assert any("printed page number" in line for line in logs)
    # A real figure of the note is not refused for being small.
    assert _without_page_folios(hits, {0: Decimal("150")}, part.key, logs.append) == hits


def test_a_cash_flow_line_whose_caption_names_impairment_lends_no_depreciation(hk_set):
    # OMV 2025 sheet 378: 'Depreciation, amortization, impairments and write ups' 2,508 / 3,079 binds
    # the cash flow's depreciation line, and is not the income statement's depreciation (2,311 /
    # 2,457 on sheet 373). The operating-expense line excludes impairment by its definition.
    from tests.test_face_line_binding_and_sign_orientation import _run
    from app.stages.note_sourced import _lent_lines_the_line_refuses

    doc, _ = _run("fix_omv_cash_flow", normalise=False)
    assert any(li.canonical_key == "cf_oper_indirect__depreciation" for li in doc.line_items)
    defs = {i.key: i for i in hk_set.items}
    line = defs["is_pl__deprec_and_impairment_oper_exp"]
    refused = _lent_lines_the_line_refuses(line, defs, doc)
    assert refused and all(refs == {"cf_oper_indirect__depreciation"} for refs in refused.values())
    assert {period for _basis, period in refused} == {"current", "prior"}


def test_a_column_whose_own_depreciation_row_is_plain_still_lends_it(hk_set):
    # Per column: the same OMV page with the caption of one column's row taken as plain
    # 'Depreciation' (Mukand 2024-25 prints '(1) Depreciation' in one cash flow and
    # 'Depreciation/Amortisation/Impairment Expenses' in the other) is refused in the other only.
    from tests.test_face_line_binding_and_sign_orientation import _run
    from app.stages.note_sourced import _lent_lines_the_line_refuses

    doc, _ = _run("fix_omv_cash_flow", normalise=False)
    row = next(li for li in doc.line_items if li.canonical_key == "cf_oper_indirect__depreciation")
    prior = {k: ev for k, ev in row.values.items() if ev.period_label == "prior"}
    clone = row.model_copy(deep=True)
    clone.source_label = "Depreciation"
    clone.values = {k: ev.model_copy(deep=True) for k, ev in prior.items()}
    row.values = {k: ev for k, ev in row.values.items() if k not in prior}
    doc.line_items.append(clone)
    defs = {i.key: i for i in hk_set.items}
    refused = _lent_lines_the_line_refuses(defs["is_pl__deprec_and_impairment_oper_exp"], defs, doc)
    assert {period for _basis, period in refused} == {"current"}


# ── R5: a non-operating caption printed above the operating profit ──────────────────────────────

def test_exceptional_items_printed_above_the_operating_profit_are_operating():
    # Singtel 2026 sheet 143: 'Exceptional items' 3,079.4 / 984.9 above 'Profit on operating
    # activities' 4,583.0 / 2,366.2. 14,260.6 - 10,667.7 + 254.6 - 2,343.9 + 3,079.4 = 4,583.0.
    doc = _normalised("fix_sg_income_statement")
    li = next(li for li in doc.line_items if li.source_label == "Exceptional items")
    assert li.canonical_key == "is_pl__other_operating_expenses"
    assert "non_operating_refused:printed_above_the_operating_profit" in li.confidence.flags
    below = next(li for li in doc.line_items
                 if li.source_label == "Share of results of associates and joint ventures")
    assert below.canonical_key == "is_pl__other_non_operating_inc_exp"


# ── P3: Ind AS tax and profit rows ──────────────────────────────────────────────────────────────

def test_a_note_reference_glued_before_the_caption_is_not_part_of_the_name():
    # Indigo 2024-25 sheet 233 prints the note column against the tax row: '21.a Current tax'
    # 3,346 / 10 was refused as an 'of which' row, and the tax charge lost it.
    doc = _normalised("fix_indigo_income_statement")
    li = next(li for li in doc.line_items if li.source_label == "21.a Current tax")
    assert li.canonical_key == "is_pl__current_income_taxes"


def test_the_ind_as_profit_before_the_share_of_associates_and_the_share_bind_their_lines():
    # Laurus Labs 2025-26 sheet 137 (the statement half): 'VI. Profit for the year before share of
    # profit/(loss) from associates and joint venture (IV-V)' 889.85 / 354.41, 'VII. Share of
    # profit/(loss) from associates and joint venture, net of tax' 0.29 / 3.93, 'VIII. Profit for
    # the year after share ...' 890.14 / 358.34. The share was swept into OCI.
    doc = _normalised("fix_laurus_income_statement")
    vi = next(li for li in doc.line_items if (li.source_label or "").startswith("VI. Profit"))
    vii = next(li for li in doc.line_items if (li.source_label or "").startswith("VII. Share"))
    assert vi.canonical_key == "is_pl__profit_loss_bef_extraord_items"
    assert vii.canonical_key == "sub__share_of_results_after_tax"
    assert [str(v.value) for v in vii.values.values()][:2] == ["0.29", "3.93"]


# ── P3 / P5: what an Ind AS face's printed arithmetic says about its signs ───────────────────────

def _figures_of(doc, caption: str) -> list[str]:
    li = next(li for li in doc.line_items if (li.source_label or "").startswith(caption))
    return [str(v.value) for v in li.values.values()][:2]


def test_the_revenue_rows_of_an_income_block_add_up_to_the_revenue_the_cascade_reads():
    # Asian Paints 2025-26 sheet 232 prints revenue from operations as three rows and no total of
    # them: 35,416.25 + 100.12 + 67.17 = 35,583.54. The cascade read the first row alone.
    from app.stages.note_sourced import _column_figures

    doc = _normalised("s5_asianpaints_income_statement")
    slots, _ = _column_figures(doc)
    current = next(v for (basis, period), v in slots.items() if period == "current")
    assert current["sub__face_principal_revenue"] == Decimal("35583.54")


@pytest.mark.parametrize("name, caption, figures", [
    # JSW Steel 2024-25 sheet 218 (standalone): 'V Profit before exceptional items and tax (III-IV)'
    # 7,847 / 12,141, 'VI Exceptional items' 1,304 / 39, 'VII Profit before tax (V-VI)' 6,543 / 12,102.
    ("fix_jsw_standalone_income_statement", "VI Exceptional items", ["-1304", "-39"]),
    # Sheet 276 (consolidated): 5,566 - 489 = 5,077, and 12,791 - (589) = 13,380: a gain in brackets.
    ("fix_jsw_consolidated_income_statement", "VIII Exceptional items", ["-489", "589"]),
    # Asian Paints 2025-26 sheet 232: 6,161.05 - 157.61 = 6,003.44; 5,466.17 - 363.10 = 5,103.07.
    ("s5_asianpaints_income_statement", "Exceptional Items", ["-157.61", "-363.10"]),
])
def test_exceptional_items_printed_between_two_profits_are_read_as_they_are_deducted(
        name, caption, figures):
    doc = _normalised(name)
    assert _figures_of(doc, caption) == figures


@pytest.mark.parametrize("name, rows", [
    # JSW Steel sheet 218: profit before tax 6,543, 'Total tax expenses' 706, profit for the year
    # 5,837. The parts printed above the total keep their own signs relative to it: an earlier-years
    # credit (218) and a deferred credit (805) reduce the charge.
    ("fix_jsw_standalone_income_statement", {
        "Current tax": ["-1729", "-2422"], "Deferred tax": ["805", "-608"],
        "Tax impact for earlier years": ["218", "-1031"], "Total tax expenses": ["-706", "-4061"]}),
    # Asian Paints sheet 232: 6,003.44 - 1,608.75 = 4,394.69; 'Short/(Excess) tax provision for
    # earlier years' 27.05 / (13.39) is a part of the total, bound to Prior Year Tax Adj(-).
    ("s5_asianpaints_income_statement", {
        "Current Tax": ["-1523.02", "-1388.98"], "Deferred Tax": ["-58.68", "-17.77"],
        "Short/(Excess) tax provision for earlier years": ["-27.05", "13.39"],
        "Total tax expense": ["-1608.75", "-1393.36"]}),
])
def test_a_tax_block_with_its_own_printed_total_is_oriented_by_the_bottom_lines(name, rows):
    doc = _normalised(name)
    for caption, figures in rows.items():
        assert _figures_of(doc, caption) == figures, caption
    li = next(li for li in doc.line_items
              if (li.source_label or "").startswith(("Tax impact", "Short/(Excess)")))
    assert li.canonical_key == "is_pl__prior_year_tax_adj"


def test_a_bare_earlier_years_row_is_not_bound_to_the_prior_year_tax_line():
    # Chemplast Sanmar 2024-25 sheet 220 prints 'b) Earlier years - / 1.69' under 'Tax expense:',
    # a credit printed positive beside 'Deferred tax 58.71 / 65.45'. The line is a contra stored
    # as -|figure|, which would turn the credit into a charge, and no total tax row is printed to
    # orient the block, so the caption that does not name the tax is left for review.
    doc = _normalised("s3_chemplast_profit_and_loss")
    li = next(li for li in doc.line_items if li.source_label == "b) Earlier years")
    assert li.canonical_key != "is_pl__prior_year_tax_adj"
