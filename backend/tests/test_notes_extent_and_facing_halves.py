"""WHERE THE NOTES END, A STATEMENT'S BASIS AND LAST PAGE, AND WHAT A FACING HALF IS — read on real
pages of the 50-country test and the reference corpus.

FIXTURES -> backend/tests/fixtures/classify_pages/*.json (the classifier's own line reading of one
printed page) and backend/tests/fixtures/b2/*.json (the row reader's own word reading), cut from the
downloaded filings, which are not in the repository.

A page-mapping check of the 50 filings found notes runs that went on past the notes (into a
Scheme of Control Statement, a list of group companies, a glossary, the contents page of the
parent's statements), the last pages of a note dropped, a basis not read from a wrapped column
heading, a CAS equity statement cut a page short, the footnote tables beside a cash flow read as
the statement, and a bilingual face read off its Indonesian side.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.stages import classify as C

FIX = Path(__file__).parent / "fixtures" / "classify_pages"
F, N, P, Q = C._FACE, C._NOTES, C._PRE, C._POST


def _page(name: str):
    d = json.loads((FIX / f"{name}.json").read_text())
    return d["lines"], float(d["page_h"]), d["text"]


def _feat(name: str, index: int | None = None):
    lines, h, text = _page(name)
    sheet = index if index is not None else int(name.rsplit("_", 1)[1])
    return C._features(sheet, lines, h, text, dated_titles=True)


def _feats(names):
    return [_feat(n) if isinstance(n, str) else _feat(*n) for n in names]


# ── the basis named by a wrapped "Total / consolidated / equity" heading ───────────────────────

def test_a_stacked_total_column_heading_names_the_basis():
    # Petrobras sheet 6: no entity in the title; "consolidated" is the middle line of the total
    # column's heading, with "Profit Reserves" and "earnings" on its baseline.
    f = _feat("petrobras_sheet_6")
    assert (f.statement, f.scope, f.scope_rule) == ("changes_in_equity", "consolidated",
                                                     "stacked_heading")


# ── a section printed after the notes names itself ──────────────────────────────────────────────

@pytest.mark.parametrize("name", [
    "astrazeneca_sheet_205",   # "Sustainability / Statement" in 45 pt, its contents between them
    "nornickel_sheet_173",     # "Glossary" in 36 pt, below a title zone full of tabs
    "novo_sheet_113",          # "(part of the Annual review – not audited)"
])
def test_a_display_heading_or_a_not_audited_section_is_after_the_notes(name):
    assert _feat(name).late_backmatter


@pytest.mark.parametrize("name", ["clp_sheet_171", "clp_sheet_200", "atlascopco_sheet_159",
                                  "eni_sheet_422"])
def test_notes_pages_are_not_taken_for_a_late_section(name):
    f = _feat(name)
    assert not f.late_backmatter or f.banner_first


# ── a sentence that cites the notes is not their banner ────────────────────────────────────────

def test_a_sentence_citing_the_notes_is_not_the_notes_banner():
    # ČEZ sheet 433: "… with Note 4. and Note 5. of the Notes to the Consolidated Financial
    # Statements as at December 31, 2025" in the title zone of its EU taxonomy annex.
    assert not _feat("cez_sheet_433").notes_banner


@pytest.mark.parametrize("name", ["clp_sheet_200", "singtel_sheet_155", "eni_sheet_422"])
def test_the_notes_banner_is_still_read(name):
    # CLP's and Singtel's notes; Eni's "Annex to the notes on consolidated financial statements"
    assert _feat(name).notes_banner


# ── the notes are where the face pages say they are ────────────────────────────────────────────

def test_notes_after_the_page_range_the_face_names_are_not_notes():
    # CLP's face pages print "The notes and disclosures on pages 188 to 250 are an integral part";
    # its folios are sheet + 18, so the notes are sheets 170-232 and its Scheme of Control
    # Statement (233) is past them.
    feats = _feats(["clp_sheet_165", "clp_sheet_171", "clp_sheet_200", "clp_sheet_232",
                    "clp_sheet_233"])
    texts = [_page(n)[2] for n in ("clp_sheet_165", "clp_sheet_171", "clp_sheet_200",
                                   "clp_sheet_232", "clp_sheet_233")]
    path, start = C._notes_end_where_their_page_range_ends([F, N, N, N, N], feats, texts)
    assert path == [F, N, N, N, Q]
    assert start == 170


def test_notes_pages_before_the_range_without_the_banner_are_not_notes():
    # Singtel's face (143) prints "accompanying notes on pages 154 to 240"; its folios are sheet - 1,
    # so the cash flow's footnote pages (153-154) sit before the notes (155 on).
    names = ["singtel_sheet_143", "singtel_sheet_153", "singtel_sheet_154", "singtel_sheet_155"]
    feats = _feats(names)
    texts = [_page(n)[2] for n in names]
    path, start = C._notes_end_where_their_page_range_ends([F, N, N, N], feats, texts)
    assert path == [F, Q, Q, N]
    assert start == 155


def test_a_range_too_few_of_whose_pages_are_notes_is_not_used():
    names = ["clp_sheet_165", "clp_sheet_171", "clp_sheet_200", "clp_sheet_232", "clp_sheet_233"]
    feats = _feats(names)
    texts = [_page(n)[2] for n in names]
    path, start = C._notes_end_where_their_page_range_ends([F, N, P, P, N], feats, texts)
    assert path == [F, N, P, P, N] and start is None


# ── a bare page ends the notes unless they resume after it ─────────────────────────────────────

def test_the_notes_end_at_a_bare_page_before_a_list_of_companies():
    # Nestlé: the last note (88), a page with only its folio and footer (89), then "Companies of
    # the Nestlé Group, joint arrangements and associates" (90) with no note number.
    feats = _feats(["sasol_sheet_24", "nestle_sheet_88", "nestle_sheet_89", "nestle_sheet_90"])
    assert C._bare_pages(feats)[1:] == [False, True, False]
    assert C._notes_end_at_a_bare_page([F, N, N, N], feats) == [F, N, Q, Q]


def test_a_cas_not_applicable_note_page_is_not_bare():
    # Sun Create 152 prints a note heading and "不适用" only: blank, but not bare.
    feats = _feats(["sasol_sheet_24", "sun_create_sheet_151", "sun_create_sheet_152",
                    "sun_create_sheet_153"])
    assert not C._bare_pages(feats)[2]
    assert C._notes_end_at_a_bare_page([F, N, N, N], feats) == [F, N, N, N]


# ── the contents page of a later set of statements ─────────────────────────────────────────────

@pytest.mark.parametrize("names", [
    ["square_sheet_107", "square_sheet_108", "square_sheet_109"],   # "Financial Profile" contents
    ["ahold_sheet_278", "ahold_sheet_279", "ahold_sheet_280"],      # parent company divider
])
def test_the_contents_page_before_a_later_set_is_not_a_note(names):
    feats = _feats(["sasol_sheet_24"] + names)
    assert feats[2].statement_contents
    assert feats[3].strong_title
    assert C._a_later_sets_contents_is_not_a_note([F, N, N, F], feats) == [F, N, Q, F]


# ── the last pages of the last note print the notes' running header ────────────────────────────

def test_the_last_note_runs_on_while_its_running_header_is_printed():
    # Atlas Copco's parent notes "A17." … "A22." (157-162) print "FINANCIAL STATEMENTS – NOTES"
    # and no heading the notes rules read; 163 is the next section.
    names = ["sasol_sheet_24"] + [f"atlascopco_sheet_{s}" for s in range(157, 164)]
    feats = _feats(names)
    path = [F, N, N, N, Q, Q, Q, Q]
    out = C._the_last_note_runs_under_its_header(path, feats)
    assert out[:7] == [F, N, N, N, N, N, N]
    assert out[7] == Q


def test_a_header_printed_before_the_statements_too_does_not_carry_the_notes():
    # The same pages with the notes' header printed on every front page as well: a document-wide
    # header says nothing about where the notes end.
    names = [f"atlascopco_sheet_{s}" for s in (157, 158, 157, 158)] + ["sasol_sheet_24"] + \
        [f"atlascopco_sheet_{s}" for s in range(157, 163)]
    feats = _feats(names)
    path = [P, P, P, P, F, N, N, N, Q, Q, Q]
    assert C._the_last_note_runs_under_its_header(path, feats) == path


# ── a CAS equity statement whose last page opens the notes ─────────────────────────────────────

def _stage_pages(specs):
    from app.core.models import PageKind
    from app.core.models.document import PageSource
    pages, feats, cache = [], [], []
    for name, kind, statement, scope, title in specs:
        lines, h, _t = _page(name)
        sheet = int(name.rsplit("_", 1)[1])
        page = PageSource(index=sheet, kind=PageKind[kind.upper()])
        page.statement, page.scope = statement, scope
        page.evidence = {"matched_title": title}
        pages.append(page)
        feats.append(_feat(name))
        cache.append((lines, h))
    return pages, feats, cache


def _reclaim(specs):
    from app.core.stage import PipelineContext
    from app.stages.classify import ClassifyStage
    pages, feats, cache = _stage_pages(specs)
    n = ClassifyStage._reclaim_statement_continuations(pages, feats, cache,
                                                       PipelineContext(raw_bytes=b""))
    return n, [(p.kind.value, p.statement, p.scope) for p in pages]


def test_an_equity_statement_that_ends_part_way_down_the_notes_first_page_is_reclaimed():
    # Kaishan: the company equity statement (136), its rows (137), its caption column (138), its
    # last rows down to y 0.29 and then "三、公司基本情况" (139), the notes (140).
    lines, h, _t = _page("kaishan_sheet_139")
    assert C._above_a_notes_chapter(lines, h)
    specs = ([("kaishan_sheet_136", "face", "changes_in_equity", "company", "t")]
             + [(f"kaishan_sheet_{s}", "notes", None, None, None) for s in (137, 138, 139, 140)])
    _n, out = _reclaim(specs)
    assert out[1:4] == [("face", "changes_in_equity", "company")] * 3
    assert out[4] == ("notes", None, None)


def test_a_statement_row_numbered_like_a_chapter_is_not_the_notes_opening():
    # Crystal Optech 116 prints the statement's row "四、本期期末余额" in the table's own type size.
    lines, h, _t = _page("crystal_sheet_116")
    assert C._above_a_notes_chapter(lines, h) is None


# ── the footnote tables printed beside a cash flow ─────────────────────────────────────────────

def _halves(name: str, cut: float):
    lines, _h, _t = _page(name)
    left = [l for l in lines if (l["x0"] + l["x1"]) / 2 < cut]
    right = [l for l in lines if (l["x0"] + l["x1"]) / 2 >= cut]
    return left, right


def test_footnote_tables_beside_a_cash_flow_break_down_its_rows():
    # Nokia 202: "(1) Adjustments" closes "Total 2 065 2 157 2 559" = "Adjustments, total(1)";
    # "(2) Change in net working capital" closes "Total (209) (569) (1 282)" = its row. The halves
    # are cut between the cash flow (x 45-540) and the tables (x 562-800).
    left, right = _halves("nokia_sheet_202", 550.0)
    assert C._breaks_down_rows_of(right, left)


def test_a_statement_continued_in_its_right_table_is_no_breakdown():
    # Novo Nordisk 83: the financing activities and cash at the end of the year on the right.
    left, right = _halves("novo_sheet_83", 420.0)
    assert not C._breaks_down_rows_of(right, left)


# ── a bilingual face with its English captions on the right ────────────────────────────────────

def _values(items, caption):
    from tests.b2_page import rows
    hits = [r for r in rows(items) if r[0] == caption]
    assert hits, caption
    return hits[0][2]


def test_a_figure_inside_the_english_caption_is_caption_text():
    # Astra 426: "Fixed assets, net of accumulated depreciation and impairment of 4,899" — read as a
    # value, it made a third column and the year columns slid by one.
    from tests.b2_page import read
    items, logs = read("astra_2025_financial_position", page_index=426)
    assert any("mirror_captions" in line for line in logs)
    assert _values(items, "Total non-current assets")[:2] == ["318811", "295188"]
    assert _values(items, "Total current assets")[:2] == ["188555", "176261"]
    assert not any(r.source_label == "and impairment of" for r in items)


def test_a_page_continuing_a_mirrored_statement_is_mirrored_too():
    # Astra 431 is read off its English side; 432 continues it, and its own captions tie (0 = 0).
    from app.services.row_reconstruct import mirrored_pages
    from tests.b2_page import read
    with mirrored_pages():
        read("astra_2025_cash_flows", page_index=431)
        items, logs = read("astra_2025_cash_flows_continued", page_index=432)
    assert any("mirror_captions(right_side,carried" in line for line in logs)
    assert _values(items, "Net cash flows used in financing activities")[:2] == ["-19721", "-24966"]
    assert _values(items, "Cash and cash equivalents at end of year")[:2] == ["52621", "48439"]


def test_a_continuation_page_alone_is_not_mirrored():
    from tests.b2_page import read
    _items, logs = read("astra_2025_cash_flows_continued", page_index=432)
    assert not any("mirror_captions" in line for line in logs)
