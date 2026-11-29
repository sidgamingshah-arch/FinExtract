"""Stage S8: reading and check rules, each pinned on the real page it was found on.

* THE YEAR OF A US DATE CLOSING A CAPTION IS THE CAPTION'S (NVIDIA 2026, p141: "... as of
  January 26, 2025  24  24").
* A FIGURES LINE THAT OPENS ON A NIL DASH PRINTS NO CAPTION (Samsung 2025, p15: "Net decrease in
  short-term financial assets" / "-  620,858  -  436,644" / "at amortized cost").
* A BILINGUAL RESTATEMENT IS ONE FACT BY EITHER SCRIPT HALF (Kaming 2025/26, p62-63).
* A CHECK RUN ON A SLOT NO OUTPUT READS IS NOT COUNTED IN THE VALIDATION RATE (Pampa, Nokia,
  Atlas Copco).
* AN UNPRINTED INTERMEDIATE IS CHECKED THROUGH ITS PRINTED PARTS (NVIDIA 2026 sheet 140: no
  non-current subtotals).
"""
from __future__ import annotations

from decimal import Decimal

from app.core.models.enums import Basis
from app.core.models.line_item import ExtractedValue, LineItem
from app.services.coverage import coverage, published_slot
from app.services.periods import caption_keys, summable
from tests.b2_page import read, rows


def test_the_year_of_a_us_date_closing_a_caption_is_the_captions():
    items, _ = read("nvidia_2026_balance_sheet")
    (common,) = [r for r in rows(items) if r[0].startswith("Common stock")]
    assert common[0].endswith("as of January 26, 2025")
    assert common[2] == ["24", "24"]


def test_a_figures_line_opening_on_a_nil_dash_keeps_its_caption_on_both_sides():
    items, _ = read("samsung_2025_cash_flows")
    captions = [r[0] for r in rows(items)]
    assert "Net decrease in short-term financial assets at amortized cost" in captions
    assert ("Net decrease (increase) in short-term financial assets at fair value through profit "
            "or loss") in captions
    investing = [it for it in items if it.section_hint == "Investing activities"
                 and not it.source_label.startswith("Net cash")]
    total = sum((v.value for it in investing for v in it.values.values()
                 if v.period_label == "current"), Decimal(0))
    # The statement's own total (p15): (68,512,206).
    assert total == Decimal("-68512206")


def _restated(caption, page, value="-349498"):
    return {"source_label": caption, "canonical_key": "is_pl__profit_loss_bef_extraord_items",
            "values": [{"basis": "consolidated", "period_label": "current", "value": value,
                        "provenance": {"page_index": page}}], "flags": []}


def test_a_bilingual_restatement_is_one_fact_by_either_half():
    group = [_restated("Loss for the year 本年虧損", 62), _restated("Loss for the year 年內虧損", 63)]
    assert [n for _r, n in summable(group, "consolidated", "current")] == [-349498.0]


def test_two_lines_sharing_a_short_half_still_add():
    group = [_restated("Others 其他", 62, "10"), _restated("Others 其他費用", 63, "10")]
    assert len(summable(group, "consolidated", "current")) == 2
    assert caption_keys({"source_label": "Others 其他"}) == ["others 其他"]


def _result(status, period, statement="balance_sheet"):
    return {"rule_id": "rollup:x", "kind": "rollup", "status": status,
            "details": {"statement": statement, "period_label": period}}


def test_a_check_on_a_positional_slot_is_not_counted_in_the_rate():
    assert published_slot({"period_label": "current"})
    assert published_slot({"period_label": "prior"})
    assert not published_slot({"period_label": "col2"})
    assert not published_slot({"period_label": "prior_col2"})
    assert not published_slot({"period_label": "current#3"})
    # Pampa (ar): passes in the slots the outputs read, and three more one column late.
    report = coverage([_result("pass", "current"), _result("fail", "prior"),
                       _result("pass", "col2"), _result("pass", "prior_col2"),
                       _result("pass", "col2")])
    bs = report.statements["balance_sheet"]
    assert bs.validation_rate == 0.5
    assert bs.skips.get("UNPUBLISHED_SLOT") == 3
    # …and they stay in the denominator: those checks did not check what is published.
    assert bs.declarable == 5


def _fact(key, value):
    li = LineItem(source_label=key, canonical_key=key)
    li.set_value(ExtractedValue(basis=Basis.CONSOLIDATED, period_label="current",
                                value=Decimal(value), value_raw=Decimal(value)))
    return li


def test_an_unprinted_intermediate_is_checked_through_its_printed_parts():
    from app.schemas.loader import load_template
    from app.services.structural_checks import evaluate_structure
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "app" / "sample" / "templates"
    template = load_template(json.loads((root / "output_csv_hk_v1_template.json").read_text()))
    # Non-current assets printed only as their leaves; the current-assets total printed.
    items = [_fact("bs_nca__plant_and_equipment", "32446"),
             _fact("bs_nca__goodwill", "6312"),
             _fact("bs_nca__deferred_tax_assets", "13258"),
             _fact("bs_ca__total_current_assets", "125605"),
             _fact("bs_ca__total_assets", "177621")]
    from app.services.working_view import build_working_view
    from tests.face_row_harness import shipped

    ontology = build_working_view(shipped())
    report = evaluate_structure(template, items, ontology)
    (res,) = [r for r in report.results if r.rule_id == "rollup:bs_ca__total_assets"]
    assert res.status == "pass", res
    assert "bs_nca__total_non_current_assets" in res.details.get("stood_in_for_parts", {})
    # A wrong leaf makes it fail: the stand-in is a check, never a plug.
    items[0] = _fact("bs_nca__plant_and_equipment", "30000")
    report = evaluate_structure(template, items, ontology)
    (res,) = [r for r in report.results if r.rule_id == "rollup:bs_ca__total_assets"]
    assert res.status == "fail"
