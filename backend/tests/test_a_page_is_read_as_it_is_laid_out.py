"""A PAGE IS READ AS IT IS LAID OUT: two tables side by side are two tables, the folio is not a
figure, the margin and the navigation are not the page's text, and a second statement on a page is
read as that statement.

Pinned on real pages of the 50-country test (word boxes as `pdf_extract._native_words` reads them,
in tests/fixtures/a2/), and on small synthetic pages where the rule is geometric:

* Novo Nordisk 2025, sheet 84: the balance sheet's assets table and its equity-and-liabilities table
  stand side by side, 0.02 of the width apart, under one heading line "DKK million Note 2025 2024
  DKK million Note 2025 2024". Read whole, "Deferred income tax assets" carried total equity
  194,047 / 143,486 (`page_spread.table_cut`).
* Atlas Copco 2025, sheet 105: the 2-up fold `gutter_x` found (0.4875) fell between the income
  statement's Note column and its figures; the cut between the two tables is at 0.583
  (`page_spread.fold_cuts_a_table`).
* Singtel 2026, sheet 145: the Group and Company columns print "2026 2025" twice on one line — one
  table, never cut — and the folio "144" printed at the top was read as the page's first figure, so
  the Group | Company band below it was never read (`row_reconstruct._is_head_folio_row`).
* BHP 2026, sheet 132: the navigation bar with the folio "129" at its end was filed under other
  current assets with 129.
* UCB 2025, sheet 191: the comprehensive income and the balance sheet share the left column; the
  balance sheet runs on into the right one.
"""
from __future__ import annotations

import json
import pathlib

import pytest

from app.core.models.geometry import BBox
from app.services import page_spread
from app.services.row_reconstruct import Word, build_line_items

FIX = pathlib.Path(__file__).resolve().parent / "fixtures" / "a2"


def _page(name: str):
    data = json.loads((FIX / name).read_text(encoding="utf-8"))
    words = [Word(text=t, bbox=BBox(x0=x0, y0=y0, x1=x1, y1=y1)) for t, x0, y0, x1, y1 in data["words"]]
    return words, data["width"], data["height"]


def _key(k) -> dict:
    """A value's period key: the `PeriodKey` itself or its JSON spelling."""
    return json.loads(k) if isinstance(k, str) else k.model_dump(mode="json")


def _values(items, label: str) -> dict[str, str]:
    for li in items:
        if li.source_label.strip().lower() == label.lower():
            return {_key(k)["period_label"]: str(ev.value) for k, ev in li.values.items()}
    raise AssertionError(f"no row {label!r}: {[li.source_label for li in items]}")


# ── two tables side by side ─────────────────────────────────────────────────────────────────────

def test_two_tables_side_by_side_are_cut_between_them():
    words, w, h = _page("novo_2025_sheet84_balance_sheet_words.json")
    assert page_spread.gutter_x(words) is None            # no 2-up fold: the gap is 0.02 wide
    cut, kind = page_spread.page_split(words, w, h)
    assert kind == "tables" and 0.49 < cut < 0.511
    left, right = page_spread.halves(words, cut)
    assert {"Total", "assets"} <= {x.text for x in left}
    assert "liabilities" in {x.text for x in right} and "Assets" not in {x.text for x in right}


def test_each_table_keeps_its_own_captions_and_figures():
    words, w, h = _page("novo_2025_sheet84_balance_sheet_words.json")
    cut, _kind = page_spread.page_split(words, w, h)
    left, right = page_spread.halves(words, cut)
    items_l, n = build_line_items(left, page_index=84, document_id="t",
                                  source_kind="native", statement="balance_sheet", page_fold=None)
    items_r, _n = build_line_items(right, page_index=84, document_id="t", source_kind="native",
                                   statement="balance_sheet", page_fold=None, ordinal_start=n)
    assert _values(items_l, "Deferred income tax assets")["current"] == "23647"
    assert _values(items_l, "Total assets") == {"current": "542902", "prior": "465630"}
    assert _values(items_r, "Total equity") == {"current": "194047", "prior": "143486"}
    assert _values(items_r, "Total non-current liabilities") == {"current": "133194",
                                                                 "prior": "104530"}


def test_a_fold_inside_a_table_gives_way_to_the_cut_between_the_tables():
    words, w, h = _page("atlascopco_2025_sheet105_income_statement_words.json")
    fold = page_spread.gutter_x(words)
    assert fold is not None and 0.48 < fold < 0.50        # between "Note" and "2025"
    assert page_spread.fold_cuts_a_table(words, fold)
    cut, kind = page_spread.page_split(words, w, h)
    assert kind == "tables" and 0.58 < cut < 0.599        # right of 2024, left of the OCI captions


def test_a_group_and_company_table_prints_its_periods_twice_and_is_one_table():
    words, _w, _h = _page("singtel_2026_sheet145_balance_sheet_words.json")
    assert page_spread.table_cut(words) is None


def test_two_text_columns_of_one_page_are_two_tables():
    words, w, h = _page("ucb_2025_sheet191_oci_and_balance_sheet_words.json")
    cut, kind = page_spread.page_split(words, w, h)
    assert kind == "tables" and 0.495 < cut < 0.513


def test_a_portrait_page_is_never_cut():
    words, w, h = _page("novo_2025_sheet84_balance_sheet_words.json")
    assert page_spread.page_split(words, h, w) == (None, None)


def test_a_half_of_two_tables_cites_the_page_s_own_folio():
    page = {"printed_page": "85", "evidence": {"spread": {
        "fold": 0.5, "layout": "tables",
        "halves": [{"side": "left", "printed_page": None}, {"side": "right", "printed_page": None}]}}}
    assert page_spread.folio_at(page, 0.25) == "85"
    assert page_spread.folio_at(page, 0.75) == "85"
    spread = {"printed_page": "66", "evidence": {"spread": {
        "fold": 0.5, "halves": [{"side": "left", "printed_page": "66"},
                                {"side": "right", "printed_page": None}]}}}
    assert page_spread.folio_at(spread, 0.75) == "67"        # a 2-up spread: the facing page + 1


# ── the folio at the top of the page ────────────────────────────────────────────────────────────

def test_a_folio_at_the_top_does_not_end_the_column_header_band():
    words, _w, _h = _page("singtel_2026_sheet145_balance_sheet_words.json")
    logs: list[str] = []
    items, _n = build_line_items(words, page_index=145, document_id="t", source_kind="native",
                                 statement="balance_sheet", page_fold=None, log=logs.append)
    assert any("two_basis_header" in line for line in logs), logs
    cash = next(li for li in items if li.source_label.startswith("Cash and cash equivalents"))
    by_basis = {(_key(k)["basis"], _key(k)["period_label"]): str(ev.value)
                for k, ev in cash.values.items()}
    assert by_basis[("consolidated", "current")] == "3470.4"
    assert by_basis[("standalone", "current")] == "93.1"


def test_the_running_header_with_its_folio_is_not_a_row():
    words, _w, _h = _page("bhp_2026_sheet132_balance_sheet_words.json")
    chrome = frozenset({"operating and financial review", "sustainability report", "governance",
                        "financial statements", "additional information"})
    items, _n = build_line_items(words, page_index=132, document_id="t", source_kind="native",
                                 statement="balance_sheet", page_fold=None, page_chrome=chrome)
    assert not any("Operating and Financial Review" in li.source_label for li in items)
    assert not any(str(ev.value) == "129" for li in items for ev in li.values.values())


def test_a_numbered_title_and_a_one_figure_row_are_not_folios():
    from app.services.row_reconstruct import _CHROME_WORDS, _is_head_folio_row

    def row(*cells):
        return [Word(text=t, bbox=BBox(x0=x0, y0=0.06, x1=x1, y1=0.075)) for t, x0, x1 in cells]

    token = _CHROME_WORDS.set(frozenset({"bhp", "annual", "report"}))
    try:
        assert _is_head_folio_row(row(("128", 0.048, 0.067), ("BHP", 0.095, 0.12),
                                      ("Annual", 0.123, 0.16), ("Report", 0.163, 0.199),
                                      ("2026", 0.202, 0.229)))
        assert _is_head_folio_row(row(("311", 0.869, 0.896)))
        # "1 Consolidated Financial Statements": a section number, set close to its title.
        assert not _is_head_folio_row(row(("1", 0.048, 0.07), ("Consolidated", 0.075, 0.242)))
        # A statement row with one figure: its caption is not the page template.
        assert not _is_head_folio_row(row(("Inventories", 0.05, 0.12), ("512", 0.85, 0.88)))
    finally:
        _CHROME_WORDS.reset(token)


# ── margin text and navigation ──────────────────────────────────────────────────────────────────

def _pdf_with_a_sideways_stamp(tmp_path):
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((60, 300), "Profit after taxation", fontsize=10)
    page.insert_text((480, 300), "13,026", fontsize=10)
    page.insert_text((530, 300), "11,143", fontsize=10)
    # "For personal use only", written up the left edge, as an ASX stamp is.
    page.insert_text((30, 560), "For personal use only", fontsize=30, rotate=90)
    path = tmp_path / "stamp.pdf"
    doc.save(path)
    return fitz.open(path)


def test_sideways_text_in_the_margin_of_an_upright_page_is_not_read(tmp_path):
    from app.services.pdf_extract import _native_words

    pdf = _pdf_with_a_sideways_stamp(tmp_path)
    page = pdf[0]
    texts = [w.text for w in _native_words(page, page.rect.width, page.rect.height, rotation=0)]
    assert "Profit" in texts and "13,026" in texts
    assert not {"For", "personal", "use", "only"} & set(texts)


def test_a_menu_printed_at_the_same_place_on_every_page_is_navigation():
    from app.services.pdf_extract import navigation_template

    menu = [("Consolidated income statement", (28, 254, 120, 262)),
            ("Consolidated balance sheet", (28, 270, 115, 278)),
            ("Notes", (28, 286, 50, 294)), ("Parent company", (28, 302, 80, 310))]
    pages = [(i, 1032.0, 595.0, menu + [(f"Note {i} Leases", (235, 60, 400, 72)),
                                        ("Consolidated balance sheet", (235, 90, 400, 102))])
             for i in range(6)]
    nav = navigation_template(pages)
    assert sorted(nav) == list(range(6)) and all(len(boxes) == 4 for boxes in nav.values())
    # A title or a running header printed in the body is never navigation, nor is a menu that is
    # printed on fewer pages than `_NAV_MIN_PAGES`.
    assert navigation_template(pages[:4]) == {}


# ── a second statement part-way down a page ─────────────────────────────────────────────────────

def test_rows_below_a_closing_title_of_another_statement_are_their_own_batch():
    from app.services.pdf_extract import _split_at_closing_title

    def w(text, y):
        return Word(text=text, bbox=BBox(x0=0.1, y0=y, x1=0.2, y1=y + 0.01))

    words = [w("Net income", 0.30), w("Remeasurements", 0.70), w("Total", 0.84)]
    evidence = {"closing_title_y": 0.62, "closing_statement": "profit_and_loss",
                "closing_statement_printed": "comprehensive_income",
                "closing_title": "2. Consolidated Statements of Comprehensive Income",
                "scope_after_closing_title": "consolidated"}
    logs: list[str] = []
    out = _split_at_closing_title([(words, "profit_and_loss", "consolidated", "1. Income")],
                                  evidence, "profit_and_loss", 42, logs.append)
    assert [[x.text for x in b[0]] for b in out] == [["Net income"], ["Remeasurements", "Total"]]
    assert out[1][3].startswith("2. Consolidated Statements of Comprehensive Income")
    # The parent company's copy of the same statement (000709 p88) is not cut here.
    same = dict(evidence, closing_statement="cash_flow", closing_statement_printed="cash_flow")
    assert len(_split_at_closing_title([(words, "cash_flow", "consolidated", None)], same,
                                       "cash_flow", 88, logs.append)) == 1
    # A five-year summary (Jerónimo Martins 2025, sheet 41: "Financial Performance 2021-2025")
    # heads a balance-sheet block and an "Income Statement" block with five years each: it is
    # not two statements, and the share count printed under it is no income-statement row.
    heading = [Word(text=y, bbox=BBox(x0=0.5 + 0.08 * k, y0=0.12, x1=0.55 + 0.08 * k, y1=0.13))
               for k, y in enumerate(("2025", "2024", "2023", "2022", "2021"))]
    summary = dict(evidence, closing_title_y=0.36, closing_statement="profit_and_loss",
                   closing_statement_printed="profit_and_loss", closing_title="Income Statement")
    out = _split_at_closing_title([(heading + words, "balance_sheet", "consolidated", None)],
                                  summary, "balance_sheet", 41, logs.append)
    assert len(out) == 1 and "extract:page=41:closing_title_kept(multi_year_table)" in logs


def test_a_table_heading_repeated_over_many_pages_and_scattered_headings_are_not_navigation():
    from app.services.pdf_extract import navigation_template

    # 000709's guarantee schedule repeats its column headings at y 0.094 on eight pages.
    heads = [("担保方", (100, 79, 140, 88)), ("担保金额", (210, 79, 260, 88)),
             ("担保起始日", (296, 79, 350, 88)), ("担保起止日期", (372, 79, 430, 88))]
    assert navigation_template((i, 595.0, 842.0, heads) for i in range(8)) == {}
    # A section heading, a sub-heading and a footer at fixed places down the left margin.
    scattered = [("SUSTAINABLE OPERATIONS", (21, 51, 110, 66)),
                 ("MANAGEMENT APPROACH", (33, 496, 115, 511)),
                 ("Asian Paints Limited", (33, 814, 100, 823))]
    assert navigation_template((i, 595.0, 842.0, scattered) for i in range(8)) == {}


def test_the_column_headings_of_a_spread_s_right_page_are_not_a_side_menu():
    from app.services.pdf_extract import navigation_template

    # Hindustan Unilever's 2-up statement sheets (1190 wide) print the right page's headings in
    # the sheet's outer fifth, at the same place on every statement sheet: read as a menu, the
    # right half lost its period heading and was no longer seen to continue the balance sheet.
    heads = [("As at", (1010, 120, 1035, 128)), ("31st March, 2025", (1000, 130, 1050, 138)),
             ("As at", (1090, 120, 1115, 128)), ("31st March, 2024", (1080, 130, 1130, 138)),
             ("Year ended", (1000, 140, 1045, 148)), ("Note", (965, 130, 985, 138)),
             ("(₹ in crores)", (1090, 100, 1140, 108))]
    assert navigation_template((i, 1190.0, 842.0, heads) for i in range(8)) == {}
    # A side menu that names the year in one entry is still a menu (Nokia's "Nokia in 2025").
    menu = [("Contents", (500, 60, 560, 68)), ("Business overview", (500, 76, 580, 84)),
            ("Nokia in 2025", (500, 92, 570, 100)), ("Financial statements", (500, 108, 590, 116))]
    nav = navigation_template((i, 595.0, 842.0, menu) for i in range(6))
    assert sorted(nav) == list(range(6)) and all(len(boxes) == 4 for boxes in nav.values())


def test_a_footer_ending_in_the_folio_is_not_a_row():
    from app.services.row_reconstruct import _PAGE_INDEX, _is_foot_folio_row

    def row(*cells, y=0.962):
        return [Word(text=t, bbox=BBox(x0=x0, y0=y, x1=x1, y1=y + 0.008)) for t, x0, x1 in cells]

    footer = row(("Consolidated", 0.477, 0.541), ("statement", 0.544, 0.592),
                 ("December,", 0.814, 0.867), ("2025", 0.871, 0.895), ("215", 0.924, 0.943))
    token = _PAGE_INDEX.set(214)                      # OMV Petrom, sheet 214, printed page 215
    try:
        assert _is_foot_folio_row(footer)
        # A last row with one small figure that does not follow the page sequence is a row.
        assert not _is_foot_folio_row(row(("Number", 0.1, 0.15), ("of", 0.16, 0.17),
                                          ("employees", 0.18, 0.25), ("512", 0.85, 0.88)))
    finally:
        _PAGE_INDEX.reset(token)


# ── the folio forms the margins print ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("text, folio", [
    ("73 / 194", "73"),                                                   # Moutai 2025
    ("ORLEN GROUP CONSOLIDATED FINANCIAL STATEMENTS FOR 2025   5 / 134", "5"),  # ORLEN
    ("F-4", "F-4"),                                                       # Toyota 20-F
    ("Financial Report    273", "273"),             # Delta 2025
    ("182            Dangote Cement Plc Annual Report and Accounts 2024", "182"),
    ("Equinor 2025 Annual Report on Form 20-F   21", "21"),
    ("12  ICL Group Limited", "12"),
])
def test_a_folio_set_apart_in_the_margin_is_read(text, folio):
    from app.stages.classify import _printed_folio

    assert _printed_folio([{"text": text, "y": 0.96 * 842.0}], 842.0) == folio


@pytest.mark.parametrize("text", ["12 Leases", "Annual Report 2025", "2025",
                                  "Dangote Cement Plc Annual Report and Accounts 2024"])
def test_a_heading_a_title_or_a_year_in_the_margin_is_not_a_folio(text):
    from app.stages.classify import _printed_folio

    assert _printed_folio([{"text": text, "y": 0.02 * 842.0}], 842.0) is None
    assert _printed_folio([{"text": text, "y": 0.96 * 842.0}], 842.0) is None


# ── a sheet whose halves are set at different angles ────────────────────────────────────────────
def _landscape_sheet(tmp_path, *, left_upright: bool, right_sideways: bool):
    import fitz

    doc = fitz.open()
    page = doc.new_page(width=1191, height=842)            # Edita 2024's sheets 84-85
    for k in range(14):
        text = f"Caption number {k} of the statement   1,{k:03d}   2,{k:03d}"
        if left_upright:
            page.insert_text((60, 120 + 40 * k), text, fontsize=10)
        else:
            page.insert_text((60 + 36 * k, 800), text, fontsize=10, rotate=90)
    for k in range(14):
        text = f"Reserve column {k} of the equity statement, opening balance   3,{k:03d}   4,{k:03d}"
        if right_sideways:
            page.insert_text((640 + 36 * k, 800), text, fontsize=10, rotate=90)
        else:
            page.insert_text((640, 120 + 40 * k), text, fontsize=10)
    path = tmp_path / f"sheet_{left_upright}_{right_sideways}.pdf"
    doc.save(path)
    return fitz.open(path)[0]


def test_a_sheet_with_an_upright_half_and_a_sideways_half_is_mixed(tmp_path):
    from app.stages.classify import _mixed_rotation

    # More of the sheet's characters run sideways than upright, as on Edita's sheet 84: the
    # sheet's text rotation is 90, and only the halves tell it is two pages set two ways.
    assert _mixed_rotation(_landscape_sheet(tmp_path, left_upright=True, right_sideways=True))
    # Set one way throughout, it is not.
    assert not _mixed_rotation(_landscape_sheet(tmp_path, left_upright=True, right_sideways=False))
    assert not _mixed_rotation(_landscape_sheet(tmp_path, left_upright=False, right_sideways=True))
