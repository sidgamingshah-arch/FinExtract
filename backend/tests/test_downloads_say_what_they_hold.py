"""The downloads say what they hold (lane F of the 50-country fixes).

Every case here is one a real filing of the 50-country test produced, with the figures it printed:

* a control character in a disclosure snippet made the default workbook an HTTP 500 (BHP,
  Australia, p.109: "... Directors' Report. 1 \\x07Review of operations" — 7 of 50 filings);
* the flat workbook put a company-only figure in the group's Current column (28 of 50), and a
  matrix component or a third column there by position;
* a CSV column was headed by its first row's period text (ADNOC Gas, UAE: the prior-year column
  headed "2025" because the first prior figure read carried it; 21 of 50);
* the units line was missing or did not say what was not detected (22 of 50);
* an empty statement sheet looked like a complete one (Repsol, Spain; Ecopetrol, Colombia);
* figures in review did not reach the CSV, and a statement cell did not say it was in review;
* a computed total the printed figure contradicts was only in a comment on the label.
"""
from __future__ import annotations

import csv
import io
import json

import openpyxl
import pytest

from app.services import export as X


def _v(period, value, basis="consolidated", display=None, review=None):
    out = {"period_label": period, "value": value, "basis": basis, "period_display": display}
    if review is not None:
        out.update({"in_review": True, "review_reasons": [review]})
    return out


def _csv(data: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))


# ── a control character from the PDF's text layer ─────────────────────────────────────────────

_TEMPLATE = {"schema_version": 1, "template_key": "t", "name": "T", "statements": [
    {"type": "balance_sheet", "sections": [
        {"role": "header", "label": "Assets", "canonical_key": "bs_hdr", "children": [
            {"canonical_key": "bs_nca__total_non_current_assets", "label": "Non-current assets",
             "role": "subtotal"},
            {"canonical_key": "bs_ca__total_current_assets", "label": "Current assets",
             "role": "subtotal"},
            {"canonical_key": "bs_ca__total_assets", "label": "Total assets", "role": "total",
             "rollup": {"op": "sum", "children": ["bs_nca__total_non_current_assets",
                                                  "bs_ca__total_current_assets"]}}]}]},
    {"type": "cash_flow", "sections": [
        {"role": "header", "label": "Operating", "canonical_key": "cf_hdr", "children": [
            {"canonical_key": "cf_oper_indirect__cash_flows_oper_activ_indirect",
             "label": "Net cash from operating activities", "role": "total"}]}]}]}


def test_a_bell_character_from_a_symbol_font_does_not_fail_the_workbook():
    """BHP's subsequent-events snippet (p.109), as its stored run holds it: openpyxl raised
    IllegalCharacterError on the cell and the route answered 500. The character reads as a space."""
    snippet = "form part of this Directors’ Report. 1 \x07Review of operations"
    data = X.build_statement_workbook(
        [], _TEMPLATE, filename="woodside\x08.pdf",
        disclosures=[{"key": "subsequent_events", "label": "Subsequent events", "present": True,
                      "page": 54, "snippet": snippet}])
    wb = openpyxl.load_workbook(io.BytesIO(data))
    cells = [c.value for row in wb["Disclosures"].iter_rows() for c in row if c.value]
    assert "form part of this Directors’ Report. 1  Review of operations" in cells


def test_a_comment_carrying_a_control_character_still_opens():
    """A comment is not checked when it is set, and a control character in it leaves a file that
    neither Excel nor openpyxl opens. The disclosure text quoted into a label's comment is cleaned
    with everything else."""
    rows = [{"canonical_key": "bs_ca__total_assets", "source_label": "Total assets",
             "values": [_v("current", "32467014")],
             "disclosure": {"notes": [{"note": "8", "title": "SUBSEQUENT EVENTS\x08",
                                       "text": "none\x07", "pages": [328]}]}}]
    data = X.build_statement_workbook(rows, _TEMPLATE, filename="f.pdf")
    openpyxl.load_workbook(io.BytesIO(data))           # raises on a corrupt comment


def test_the_snippet_reads_a_control_character_as_a_space():
    import re

    from app.services.derived import _snippet

    text = "8. SUBSEQUENT EVENTS\x08 329 None."
    assert _snippet(text, re.search("SUBSEQUENT", text)) == "8. SUBSEQUENT EVENTS 329 None."


# ── the flat workbook: one basis per column pair ───────────────────────────────────────────────

def test_flat_current_is_the_group_figure_and_the_company_figure_has_its_own_column():
    """A row of a filing printing Group and Company side by side (Siemens' layout): the company
    figure was first in the row's values and went out as the group's Current."""
    rows = [{"source_label": "Total assets", "canonical_key": "bs_ca__total_assets",
             "values": [_v("current", "150000", "standalone"), _v("prior", "140000", "standalone"),
                        _v("current", "160000"), _v("prior", "155000")]}]
    ws = openpyxl.load_workbook(io.BytesIO(X.build_rows_xlsx(rows, filename="f")))["Extraction"]
    head = [c.value for c in ws[1]]
    assert head[:10] == ["#", "Line item", "Note", "Mapped to", "Method", "Confidence",
                         "Current", "Prior", "Formula", "Source"]         # columns unmoved
    row = [c.value for c in ws[2]]
    assert row[head.index("Current")] == "160000" and row[head.index("Prior")] == "155000"
    assert row[head.index("Standalone current")] == "150000"
    assert row[head.index("Standalone prior")] == "140000"


def test_flat_matrix_component_is_not_promoted_to_current():
    """NVIDIA's statement of shareholders' equity, 'Net income' (Retained Earnings 29,760; Total
    Shareholders' Equity 29,760): a component column is not this year's figure."""
    rows = [{"source_label": "Net income",
             "values": [_v("Retained Earnings", "29760"),
                        _v("Total Shareholders' Equity", "29760")]}]
    ws = openpyxl.load_workbook(io.BytesIO(X.build_rows_xlsx(rows, filename="f")))["Extraction"]
    head = [c.value for c in ws[1]]
    row = [c.value for c in ws[2]]
    assert row[head.index("Current")] is None
    assert row[head.index("Other columns")] == ("Retained Earnings: 29760; "
                                                "Total Shareholders' Equity: 29760")


def test_flat_two_column_positional_rows_still_read_current_and_prior():
    rows = [{"source_label": "Revenue", "values": [_v("col0", "5000"), _v("col1", "4400")]}]
    ws = openpyxl.load_workbook(io.BytesIO(X.build_rows_xlsx(rows, filename="f")))["Extraction"]
    assert [c.value for c in ws[2]][6:8] == ["5000", "4400"]


# ── the CSV's column headings are the column's ─────────────────────────────────────────────────

def test_csv_heading_is_the_columns_not_its_first_rows():
    """ADNOC Gas: the first prior-year figure read carried "2025" (a heading read off a summary
    table); the faces print 31 December 2024 over the prior column."""
    rows = [{"source_label": "Revenue", "printed_in": "note",
             "values": [_v("current", "1", display="2025"), _v("prior", "2", display="2025")]}]
    rows += [{"source_label": f"Face line {i}", "printed_in": "face",
              "values": [_v("current", str(i), display="31 December 2025"),
                         _v("prior", str(i), display="31 December 2024")]} for i in range(3)]
    assert _csv(X.build_rows_csv(rows))[0] == ["Line item", "31 December 2025", "31 December 2024"]


def test_csv_headings_that_collide_fall_back_to_current_and_prior():
    """Air Astana: both columns read as "2025". Neither is believed; the slots are known."""
    rows = [{"source_label": "Revenue", "values": [_v("current", "1", display="2025"),
                                                   _v("prior", "2", display="2025")]}]
    assert _csv(X.build_rows_csv(rows))[0] == ["Line item", "Current", "Prior"]


def test_csv_heading_that_is_a_list_of_dates_is_not_a_heading():
    """Ahold Delhaize: a run of dates read as the column heading. Cut to its one year (2018) it would run
    backwards against the prior column's 2024, so neither printed heading is believed."""
    dates = "December 28, December 29, December 31, January 1, January 2, January 3, 2018"
    rows = [{"source_label": "Revenue", "values": [_v("current", "1", display=dates),
                                                   _v("prior", "2", display="2024")]}]
    assert _csv(X.build_rows_csv(rows))[0] == ["Line item", "Current", "Prior"]


# ── the unit, said in every download ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("units, text, complete", [
    ({"currency": "EUR", "units_label": "million", "scale_factor": "1000000"},
     "Amounts in EUR million (as read on p.36)", True),
    ({"units_label": "million", "scale_factor": "1000000"},
     "Amounts in million — currency not detected (as read on p.36)", False),
    ({"currency": "CNY", "scale_factor": "1"},              # a CAS face printing 单位：元
     "Amounts in CNY — no scale was detected: the figures are as printed (as read on p.36)", False),
    ({"currency": "CNY", "units_label": "units", "scale_factor": "1"},   # a STATED scale of one
     "Amounts in CNY (as read on p.36)", True),
    ({}, "Units not detected: the figures are as the filing prints them.", False),
])
def test_units_caption_says_what_was_and_was_not_detected(units, text, complete):
    assert X.units_caption(units, page_label="p.36") == (text, complete)


def test_the_json_carries_its_unit():
    data = json.loads(X.build_rows_json([], filename="f", units=X.units_block(
        {"currency": "EUR", "units_label": "million", "scale_factor": "1000000"})))
    assert data["units"]["currency"] == "EUR" and data["units"]["complete"] is True


# ── an empty statement sheet says so ───────────────────────────────────────────────────────────

def test_an_empty_statement_sheet_says_why():
    """Ecopetrol: no page was read as a statement, and the three sheets were the template's empty
    lines under a title, indistinguishable from a statement with no figures in error.

    The balance sheet's one figure is a PART (current assets): a total whose formula read no part
    is published empty (U2), so a printed total alone would leave the sheet with no figure."""
    rows = [{"canonical_key": "bs_ca__total_current_assets", "source_label": "Current assets",
             "values": [_v("current", "100")]}]
    wb = openpyxl.load_workbook(io.BytesIO(X.build_statement_workbook(
        rows, _TEMPLATE, filename="f.pdf", statement_pages={"cash_flow": ["p.272"]})))
    bs = [str(wb["Balance Sheet"].cell(r, 1).value or "") for r in range(1, 6)]
    cf = [str(wb["Cash Flow"].cell(r, 1).value or "") for r in range(1, 6)]
    # current assets as printed, and total assets computed from it (no part is required here)
    assert any(t.startswith("Figures on 2 of 3 lines") for t in bs), bs
    assert any(t.startswith("No figure of this statement was read: p.272 was read as the cash "
                            "flow statement") for t in cf), cf


# ── review and the check, on the cell and in every download ─────────────────────────────────

def _rows_with_a_failed_check():
    """Total assets printed 32,467,014; its parts come to 32,400,000 (a part misread)."""
    return [
        {"canonical_key": "bs_nca__total_non_current_assets", "source_label": "Non-current assets",
         "printed_in": "face", "values": [_v("current", "20000000")]},
        {"canonical_key": "bs_ca__total_current_assets", "source_label": "Current assets",
         "printed_in": "face", "values": [_v("current", "12400000", review="caption_score")]},
        {"canonical_key": "bs_ca__total_assets", "source_label": "Total assets",
         "printed_in": "face", "values": [_v("current", "32467014")]},
    ]


def test_the_check_is_carried_beside_the_computed_total():
    rows = _rows_with_a_failed_check()
    checks = X.calculated_checks(_TEMPLATE, rows)
    c = next(c for c in checks if c["canonical_key"] == "bs_ca__total_assets")
    assert (c["computed"], c["printed"], c["status"]) == (32400000.0, 32467014.0, "differs")

    wb = openpyxl.load_workbook(io.BytesIO(X.build_statement_workbook(rows, _TEMPLATE,
                                                                      filename="f.pdf")))
    ws = wb["Balance Sheet"]
    hdr = next(r for r in range(1, 10) if ws.cell(r, 1).value == "Line item")
    heads = [ws.cell(hdr, c).value for c in range(1, ws.max_column + 1)]
    total = next(r for r in range(hdr, ws.max_row + 1) if ws.cell(r, 1).value == "Total assets")
    cell = ws.cell(total, 3)
    assert cell.value == 32400000                       # the computed figure, never the printed
    assert "CHECK FAILS" in cell.comment.text and cell.fill.fgColor.rgb.endswith("FFE699")
    assert ws.cell(total, heads.index("Check") + 1).value.startswith("✗")
    ca = next(r for r in range(hdr, ws.max_row + 1) if ws.cell(r, 1).value == "Current assets")
    assert ws.cell(ca, 3).comment.text.startswith("In review")
    assert "In review" in wb.sheetnames

    data = json.loads(X.build_rows_json(rows, filename="f", template_def=_TEMPLATE, checks=checks))
    assert any(c["status"] == "differs" for c in data["calculated_lines"])

    table = _csv(X.build_rows_csv(rows, checks=checks))
    assert table[0][-2:] == ["In review", "Check"]
    assert table[2][-2] == "Value" or table[2][-2]          # the in-review figure's column named
    assert "CHECK FAILS" in table[3][-1]


def test_a_total_that_read_no_part_is_empty_and_carries_its_printed_figure_as_the_check():
    """U2 in the downloads: AstraZeneca's total assets as printed (114,074, p128) with neither
    half of the assets side read. The statement cell is EMPTY — the printed figure is the check,
    never the figure — and the Check column, the cell, the JSON and the CSV all say so."""
    rows = [{"canonical_key": "bs_ca__total_assets", "source_label": "Total assets",
             "printed_in": "face", "values": [_v("current", "114074")]}]
    checks = X.calculated_checks(_TEMPLATE, rows)
    c = next(c for c in checks if c["canonical_key"] == "bs_ca__total_assets")
    assert (c["computed"], c["printed"], c["status"]) == (None, 114074.0, "unread")

    wb = openpyxl.load_workbook(io.BytesIO(X.build_statement_workbook(rows, _TEMPLATE,
                                                                      filename="f.pdf")))
    ws = wb["Balance Sheet"]
    hdr = next(r for r in range(1, 10) if ws.cell(r, 1).value == "Line item")
    heads = [ws.cell(hdr, c).value for c in range(1, ws.max_column + 1)]
    total = next(r for r in range(hdr, ws.max_row + 1) if ws.cell(r, 1).value == "Total assets")
    cell = ws.cell(total, 3)
    assert cell.value is None                            # never the printed figure
    assert "printed 114,074" in cell.comment.text and cell.fill.fgColor.rgb.endswith("FFE699")
    assert "not computed" in ws.cell(total, heads.index("Check") + 1).value

    data = json.loads(X.build_rows_json(rows, filename="f", template_def=_TEMPLATE, checks=checks))
    assert [x["status"] for x in data["calculated_lines"]] == ["unread"]
    table = _csv(X.build_rows_csv(rows, checks=checks))
    assert table[1][1] == "114074" and "not computed" in table[1][-1]


# ── the whole-PDF route cuts every file ────────────────────────────────────────────────────────

def test_the_parts_are_cut_without_form_fields(monkeypatch):
    """Eni and Air Astana carry 1,440 and 1,454 navigation buttons; copying their parent chains
    overflowed MuPDF's exception stack and the route never sent the file. No field is copied."""
    fitz = pytest.importorskip("fitz")
    from app.services import whole_pdf as W

    src = fitz.open()
    for _ in range(3):
        src.new_page().insert_text((72, 72), "Consolidated statement of financial position")
    raw = src.tobytes()
    seen = []
    real = fitz.Document.insert_pdf

    def spy(self, *a, **k):
        seen.append(k.get("widgets"))
        return real(self, *a, **k)

    monkeypatch.setattr(fitz.Document, "insert_pdf", spy)
    parts, dropped = W.build_parts(raw, [0, 1, 2], max_pages=600, max_request_bytes=20 << 20)
    assert parts and not dropped and seen and all(w is False for w in seen)


def test_a_part_over_the_request_cap_is_sent_with_its_pictures_resampled():
    """A page with a 300-dpi photograph: over a 1 MB cap as cut, under it resampled — one part,
    not a dropped page."""
    fitz = pytest.importorskip("fitz")
    from app.services import whole_pdf as W

    import random

    random.seed(1)
    side = 1600                                  # 1,600 pixels over 2 inches: 800 dpi
    noise = bytes(random.getrandbits(8) for _ in range(side * side * 3))   # does not compress
    pix = fitz.Pixmap(fitz.csRGB, side, side, noise, False)
    doc = fitz.open()
    page = doc.new_page(width=612, height=792)
    page.insert_image(fitz.Rect(72, 72, 216, 216), pixmap=pix)
    page.insert_text((72, 700), "Revenue 18,509,161")
    raw = doc.tobytes(deflate=True)
    cap = 2 << 20
    assert len(raw) * 4 // 3 > cap, "the fixture must be over the cap as cut"
    parts, dropped = W.build_parts(raw, [0], max_pages=600, max_request_bytes=cap,
                                   overhead_bytes=0)
    assert not dropped and len(parts) == 1 and parts[0].b64_bytes <= cap
    assert "Revenue 18,509,161" in fitz.open(stream=parts[0].pdf, filetype="pdf")[0].get_text()


# ── Page Scope on the whole-PDF route ──────────────────────────────────────────────────────────

def test_a_fallback_to_the_rules_drops_what_page_scope_leaves_out():
    """The rules read every page beside the model; when the model route falls back, the rows of a
    switched-off cash flow, and the page Page Scope would leave unread, are dropped again."""
    from types import SimpleNamespace

    from app.core.models import DocumentModel
    from app.core.models.line_item import LineItem
    from app.stages.whole_pdf import honour_page_scope

    bs, cf, shared_cf = (LineItem(source_label="Total assets"),
                         LineItem(source_label="Net cash from operating activities"),
                         LineItem(source_label="Cash at end of year"))
    doc = DocumentModel(filename="f.pdf")
    doc.line_items = [bs, cf, shared_cf]
    logs = []
    ctx = SimpleNamespace(log=logs.append, page_scope_deferred={
        "included": None, "sections_off": {"cash_flow"},
        "rows": {str(bs.id): (150, "balance_sheet"), str(cf.id): (157, "cash_flow"),
                 str(shared_cf.id): (150, "cash_flow")},
        "unread": [{"page": 158, "reason": "section_off", "sections": ["cash_flow"]}],
        "dropped_pages": {157}})
    honour_page_scope(doc, ctx)
    assert [li.source_label for li in doc.line_items] == ["Total assets"]
    assert doc.unread_pages == [{"page": 158, "reason": "section_off", "sections": ["cash_flow"]}]
    assert ctx.page_scope_deferred is None and "rows_dropped=2" in logs[-1]
