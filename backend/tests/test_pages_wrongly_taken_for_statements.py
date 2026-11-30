"""PAGES THAT ARE NOT STATEMENTS, read on real pages of the 50-country test.

NEW FILE -> backend/tests/test_pages_wrongly_taken_for_statements.py
FIXTURES -> backend/tests/fixtures/classify_pages/*.json (the classifier's own line reading of one
printed page: text, y, size, bold, x0, x1 and the page height, cut from the downloaded filings,
which are not in the repository).

A page-mapping check of the 50 filings found 102 pages taken for statements that are not. Four
causes, each tested here on the pages that showed it:

* a caption or heading inside a note, a schedule or a contents page matched as a statement title
  (a column heading, a contents entry, a policy heading under the notes' own heading, one statement
  printed alone among the notes);
* the full statements of subsidiaries, printed after the parent's, read as a further parent set;
* a face page printed before any title, which has no statement to continue;
* a statement's run carried onto the blank page, the back cover and the prose after it.

And the guards: the parent's own set past the notes, the narrow caption column of a mainland
equity statement, a continuation page that prints its figures.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.models.enums import PageKind
from app.stages import classify as C

FIX = Path(__file__).parent / "fixtures" / "classify_pages"
F, N, P = C._FACE, C._NOTES, C._PRE


def _page(name: str):
    d = json.loads((FIX / f"{name}.json").read_text())
    return d["lines"], float(d["page_h"]), d["text"]


def _feat(name: str, index: int = 0):
    lines, h, text = _page(name)
    return C._features(index, lines, h, text, dated_titles=True)


# ── a caption or heading is not a title ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", [
    "ictsi_schedule_a_balance_sheet_column",   # "Amount Shown in the Balance Sheet", a row of five
    "ictsi_schedule_d_balance_sheet_column",   # "… in Related Balance Sheet", under its heading band
])
def test_a_column_heading_that_names_a_statement_is_no_title(name):
    assert _feat(name).statement is None


def test_a_list_of_entries_with_page_numbers_is_a_contents_page():
    # Nestlé's parent accounts: "197 | Income statement for the year ended", "198 | Balance sheet
    # as at December 31, 2025", "199 | Notes to the annual accounts" … and no amount anywhere
    f = _feat("nestle_parent_accounts_contents")
    assert f.statement is None and f.contents


def test_a_policy_heading_under_the_notes_heading_is_no_title():
    # "Notes to the annual accounts" / "1. Accounting policies" over the paragraph "Income statement"
    assert _feat("nestle_policy_heading_under_notes").statement is None


def test_a_numbered_title_of_its_own_is_still_a_title():
    # the guard: a statement titled with its number ("2.1 Consolidated income statement")
    assert _feat("ucb_income_statement_numbered").statement == "profit_and_loss"


# ── one statement alone among the notes is a note's table ───────────────────────────────────────

def _square(*sheets):
    return [_feat(f"square_sheet_{s}", s) for s in sheets]


def test_a_lone_statement_among_the_notes_is_a_note():
    # Square Pharmaceuticals: the group's statements (81-84), a note (113), the accounting policy
    # "3.19 Statement of Cash Flows" (119) and the notes again. Past the notes its plain title made
    # it the parent's cash flow.
    feats = _square(81, 82, 83, 84, 113, 113, 113, 119, 113)
    out = C._second_printings_are_not_faces([F, F, F, F, N, N, N, F, N], feats)
    assert out == [F, F, F, F, N, N, N, N, N]


def test_the_parents_own_set_past_the_notes_is_kept():
    # …while the parent's statement of financial position and profit or loss (109-110), plain titles
    # too, are a set of two and stay faces.
    feats = _square(81, 82, 83, 84, 113, 113, 113, 109, 110, 113)
    path = [F, F, F, F, N, N, N, F, F, N]
    assert C._second_printings_are_not_faces(path, feats) == path


# ── a third set of the same statements is another entity's ──────────────────────────────────────

def test_a_subsidiarys_statements_after_the_parents_are_not_faces():
    # The group's (81-83), the parent's (109-110), then a subsidiary's own statements (148-149,
    # "SQUARE PHARMACEUTICALS KENYA EPZ LTD.", "Amount in KES"), after other pages (147)
    feats = _square(81, 82, 83, 113, 109, 110, 113, 147, 148, 149)
    path = [F, F, F, N, F, F, N, P, F, F]
    out = C._another_entitys_set_is_not_a_face(path, feats)
    assert out[:7] == path[:7]
    assert out[8:] == [P, P]


# ── a statement starts with its title ───────────────────────────────────────────────────────────

def test_a_face_page_before_the_first_title_takes_the_state_before_it():
    # Ahold Delhaize: the divider page (210) before "Consolidated income statement" (211)
    feats = [_feat("ahold_sheet_209", 209), _feat("ahold_sheet_210", 210),
             _feat("ahold_sheet_211", 211)]
    assert C._a_statement_starts_with_its_title([P, F, F], feats) == [P, P, F]


# ── a run ends where its figures end ────────────────────────────────────────────────────────────

def _pg(index, kind, statement=None, title=None):
    return SimpleNamespace(index=index, kind=kind, statement=statement, scope="company",
                           scope_columns=[], evidence={"matched_title": title})


def test_the_blank_pages_and_back_cover_after_a_cash_flow_are_not_its_pages():
    # Astra: the parent's cash flow (566), a page left blank (567), an empty page (568) and the back
    # cover, whose telephone number "5084 3888" was read as financing cash flows (569)
    names = ["astra_sheet_566", "astra_sheet_567", "astra_sheet_568", "astra_sheet_569"]
    cache = [_page(n)[:2] for n in names]
    pages = [_pg(566, PageKind.FACE, "cash_flow", "STATEMENTS OF CASH FLOWS")] + [
        _pg(i, PageKind.FACE, "cash_flow") for i in (567, 568, 569)]
    assert C._a_run_ends_where_its_figures_end(pages, cache) == 3
    assert [p.kind for p in pages] == [PageKind.FACE] + [PageKind.OTHER] * 3
    assert pages[3].statement is None and pages[3].scope is None


def test_footnotes_under_a_repeated_title_end_the_run():
    # Singtel: the cash flow's last page of figures (152), then two pages of its footnotes under
    # the same title (153-154), then the notes
    names = ["singtel_sheet_152", "singtel_sheet_153", "singtel_sheet_154", "square_sheet_113"]
    cache = [_page(n)[:2] for n in names]
    title = "CONSOLIDATED STATEMENT OF CASH FLOWS"
    pages = [_pg(i, PageKind.FACE, "cash_flow", title) for i in (152, 153, 154)] + [
        _pg(155, PageKind.NOTES)]
    assert C._a_run_ends_where_its_figures_end(pages, cache) == 2
    assert [p.kind for p in pages[:3]] == [PageKind.FACE, PageKind.NOTES, PageKind.NOTES]


def test_a_mainland_equity_statements_caption_column_is_a_continuation():
    # Changjiang: the company equity statement continued, its narrow caption column — few figures,
    # short lines; neither blank nor prose
    lines, h, _t = _page("changjiang_equity_statement_caption_column")
    assert C._blank_or_prose(lines, h) is None


# ── the statement block does not take a second printing across a gap ───────────────────────────

def test_a_balance_sheet_printed_again_after_the_cash_flow_is_outside_the_block():
    # LATAM: the statements (3, 5, 9), note 1 (10-11), and a subsidiary's "Statement of financial
    # position" in it (12), read as the group's balance sheet while it extended the block
    feats = [_feat(f"latam_sheet_{s}", s) for s in (3, 5, 9, 10, 11, 12, 10)]
    path = [F, F, F, N, F, F, N]
    assert C._statement_blocks(path, feats) == [(0, 4)]
    assert C._second_printings_are_not_faces(path, feats)[5] == N


# ── review fixes ────────────────────────────────────────────────────────────────────────────────

def test_a_page_that_prints_its_statements_title_is_not_blank():
    # Astra's empty page after the parent's cash flow (567) is cut as blank; the same page carrying
    # the statement's own title is that statement's last page and stays
    names = ["astra_sheet_566", "astra_sheet_567"]
    cache = [_page(n)[:2] for n in names]
    pages = [_pg(566, PageKind.FACE, "cash_flow", "STATEMENTS OF CASH FLOWS"),
             _pg(567, PageKind.FACE, "cash_flow", "STATEMENTS OF CASH FLOWS (continued)")]
    assert C._blank_or_prose(*cache[1]) == "blank"
    assert C._a_run_ends_where_its_figures_end(pages, cache) == 0
    assert pages[1].kind is PageKind.FACE


def _line(name, text):
    lines, _h, _t = _page(name)
    return lines, next(l for l in lines if l["text"].strip() == text)


def test_a_title_set_larger_after_the_earnings_per_share_is_a_title():
    # Siemens 42: "Net income | 12.11 | 10.38" (earnings per share), then "2. Consolidated
    # Statements of Comprehensive Income" in a larger size over its rows
    lines, title = _line("siemens_sheet_42", "2. Consolidated Statements of Comprehensive Income")
    assert not C._a_column_heading(title, lines)


@pytest.mark.parametrize("name, text", [
    # ČEZ's restatement note: "Diluted | 55.8 | (1.5) | 54.3", then the table's next heading in
    # the table's own size
    ("cez_sheet_172", "CONSOLIDATED STATEMENT OF COMPREHENSIVE INCOME"),
    # Sasol's joint-venture note: set larger, under a heading band that prints no figure
    ("sasol_sheet_76", "Statement of financial position"),
])
def test_a_statement_name_heading_a_notes_table_is_a_column_heading(name, text):
    lines, title = _line(name, text)
    assert C._a_column_heading(title, lines)


def test_a_date_in_another_language_above_a_title_is_no_note_heading():
    # Astra prints its dates in Indonesian too ("31 DESEMBER 2025 DAN 2024"); over the equity
    # statement's title (sheet 430) it is a date, not a numbered note heading
    _l, date = _line("astra_bilingual_financial_position", "31 DESEMBER 2025 DAN 2024")
    _l, title = _line("astra_sheet_430", "CONSOLIDATED STATEMENTS OF CHANGES IN EQUITY")
    assert not C._under_a_note_heading([date, title], title["text"], {})
    assert _feat("astra_sheet_430", 430).statement == "changes_in_equity"


def test_a_third_set_whose_basis_is_read_only_around_its_title_is_still_another_entitys():
    # The group's (81-83) and the parent's (109-110) sets, then a set whose pages name the Group
    # only in a breadcrumb or a footer (Novo 82, Sasol 24) and not in their titles: what a page
    # prints around its title does not say whose the set is
    feats = _square(81, 82, 83, 113, 109, 110, 113, 147) + [
        _feat("novo_sheet_82", 148), _feat("sasol_sheet_24", 149)]
    assert {f.scope_rule for f in feats[8:]} <= set(C._OUTSIDE_RULES)
    path = [F, F, F, N, F, F, N, P, F, F]
    assert C._another_entitys_set_is_not_a_face(path, feats)[8:] == [P, P]
