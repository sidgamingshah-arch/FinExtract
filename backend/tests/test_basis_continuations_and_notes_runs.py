"""THE BASIS OF A STATEMENT, ITS CONTINUATION PAGES AND THE NOTES' RUN, read on real pages of the
50-country test.

FIXTURES -> backend/tests/fixtures/classify_pages/*.json (the classifier's own line reading of one
printed page: text, y, size, bold, x0, x1 and the page height, cut from the downloaded filings,
which are not in the repository).

A page-mapping check of the 50 filings found statement pages read with the wrong basis or none,
continuation pages missed, and notes runs that stop too early or run on too far. Five causes, each
tested here on the pages that showed it:

* the basis printed outside the title (a breadcrumb, the title's other line, a footer) was not read;
* a column heading that names an entity's owners ("Attributable to owners of the Company") set the
  basis of the Group's equity statement;
* a statement's continuation page was read as notes (numbered rows taken for note headings, a title
  with "(continued)" after its date);
* the notes run was not closed where the notes end (the auditor's report, unaudited supplementary
  information, the attachments after the last notes header), or reopened on back matter;
* the notes run dropped on pages of policy prose between two notes pages, and on the appendices
  the notes cite.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.stages import classify as C

FIX = Path(__file__).parent / "fixtures" / "classify_pages"
N, P, Q = C._NOTES, C._PRE, C._POST


def _page(name: str):
    d = json.loads((FIX / f"{name}.json").read_text())
    return d["lines"], float(d["page_h"]), d["text"]


def _feat(name: str, index: int = 0):
    lines, h, text = _page(name)
    return C._features(index, lines, h, text, dated_titles=True)


# ── the basis printed outside the title ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("name, statement, scope, rule", [
    # "Financial statements / Consolidated financial statements / Income statement", a breadcrumb
    ("novo_sheet_82", "comprehensive_income", "consolidated", "header"),
    # "… are an integral part of these Consolidated Financial Statements", the footer
    ("sasol_sheet_24", "profit_and_loss", "consolidated", "footer"),
    # "Financial statements of the parent company" in the breadcrumb over "Equity statement"
    ("novo_sheet_125", "changes_in_equity", "company", "heading"),
    # "Parent company / financial statements / Income statement", one block
    ("ahold_sheet_280", "profit_and_loss", "company", "heading"),
    # the Group's equity statement turned sideways, each block headed "Group - 2026"
    ("singtel_sheet_147", "changes_in_equity", "consolidated", "entity_head"),
])
def test_the_basis_printed_outside_the_title_is_read(name, statement, scope, rule):
    f = _feat(name)
    assert (f.statement, f.scope, f.scope_rule) == (statement, scope, rule)


def test_a_statement_re_presented_past_the_notes_does_not_take_the_running_header():
    # The breadcrumb names the Group on every page of the report. A plain title printed again past
    # the notes is the parent's, and the breadcrumb does not overrule that.
    lines, h, _t = _page("novo_sheet_82")
    why: dict = {}
    _scope, _cols = C._scope_of("Income statement", lines, h, repeat_after_notes=True, why=why)
    assert why.get("rule") not in C._OUTSIDE_RULES


# ── a heading that names an entity's owners is not a column ────────────────────────────────────

@pytest.mark.parametrize("name", [
    "press_metal_sheet_314",   # "Attributable to owners of the Company" over the Group's columns
    "repsol_sheet_16",         # "Equity attributable to the parent company", wrapped over lines
    "delta_sheet_283",         # "… attributable to owners of the Company"
    "dangote_sheet_153",       # "Group" over the table, "Company" in the wrapped owners' heading
])
def test_an_owners_heading_does_not_make_a_group_equity_statement_mixed(name):
    f = _feat(name)
    assert f.statement == "changes_in_equity"
    assert f.scope == "consolidated"


def test_an_entity_column_heading_of_its_own_still_names_the_page():
    # the guard: "Company" heading the stub column of the Company's equity statement
    f = _feat("press_metal_sheet_316")
    assert (f.statement, f.scope) == ("changes_in_equity", "company")


# ── a statement's continuation page ────────────────────────────────────────────────────────────

def test_numbered_rows_of_a_statement_are_not_a_note_heading():
    # Moutai's income statement continues on a page that opens "4. …" / "5. …" / "6. …"
    lines, _h, _t = _page("moutai_sheet_83")
    assert not C._opens_with_note_heading(lines)


def test_an_untitled_equity_statement_page_is_not_a_note():
    # the 2025 rows of the consolidated equity statement, between its title and its "(continued)"
    lines, _h, _t = _page("moutai_sheet_89")
    assert not C._opens_with_note_heading(lines)


@pytest.mark.parametrize("name, scope", [
    ("moutai_sheet_91", "consolidated"),   # "… for the year ended December 31, 2025 (continued)"
    ("moutai_sheet_95", "company"),
])
def test_a_title_with_continued_after_its_date_is_a_title(name, scope):
    f = _feat(name)
    assert (f.statement, f.scope) == ("changes_in_equity", scope)


def test_a_balance_sheet_title_set_over_two_lines_takes_its_basis_from_the_other_line():
    # "Consolidated" over "balance sheet"
    f = _feat("ahold_sheet_213")
    assert (f.statement, f.scope) == ("balance_sheet", "consolidated")


# ── what is printed after the notes ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", [
    "petrobras_sheet_124",   # supplementary information on oil and gas (unaudited)
    "lvmh_sheet_451",        # the statutory auditors' report
])
def test_a_section_printed_after_the_notes_names_itself(name):
    assert _feat(name).late_backmatter


def test_a_note_that_mentions_the_sustainability_statement_is_still_a_note():
    # OMV Petrom note 2: "… described in the Sustainability Statement chapter" is its prose
    assert not _feat("omv_petrom_sheet_218").late_backmatter


def _feats(names_and_sheets):
    return [_feat(name, sheet) for name, sheet in names_and_sheets]


def test_the_notes_end_where_their_header_ends_and_run_on_into_the_attachments_they_cite():
    # MediaTek prints "NOTES TO CONSOLIDATED FINANCIAL STATEMENTS-(Continued)" on every notes page
    # and refers the reader to "Attachment 1" … (sheet 121). After the last header page come the
    # attachments, which print no header.
    notes = [("mediatek_sheet_121", 121)] + [("mediatek_sheet_123", 123)] * 9
    feats = _feats(notes + [("mediatek_sheet_124", 124), ("mediatek_sheet_125", 125)])
    path = [N] * len(feats)
    cut = C._notes_end_where_their_header_ends(path, feats)
    assert cut == [N] * 10 + [Q, Q]
    assert C._notes_run_on_into_their_appendices(cut, feats) == [N] * 12


def test_attachments_the_notes_do_not_cite_stay_out_of_the_notes():
    feats = _feats([("mediatek_sheet_123", 123)] * 10
                   + [("mediatek_sheet_124", 124), ("mediatek_sheet_125", 125)])
    cut = C._notes_end_where_their_header_ends([N] * len(feats), feats)
    assert C._notes_run_on_into_their_appendices(cut, feats) == cut


def test_the_notes_run_on_into_the_appendix_they_cite_and_stop_at_the_back_cover():
    # Repsol's notes say "see Appendix IA" (sheet 50); note 30 runs on (sheet 94) to "Appendix I:
    # Corporate structure of the Group" (98) and its tables (99). A blank back cover ends it.
    feats = _feats([("repsol_sheet_50", 50), ("repsol_sheet_93", 93), ("repsol_sheet_94", 94),
                    ("repsol_sheet_98", 98), ("repsol_sheet_99", 99), ("vinhomes_sheet_131", 131),
                    ("repsol_sheet_99", 99)])
    path = [N, N, P, P, P, P, P]
    assert C._notes_run_on_into_their_appendices(path, feats) == [N, N, N, N, N, P, P]


def test_an_appendix_of_another_report_is_not_cited():
    # "see Appendix II of the 2025 consolidated Management Report"
    assert C._appendices_cited("see Appendix II of the 2025 consolidated Management Report") == []
    assert C._appendices_cited("see Appendix IA.") == ["appendix I"]


def test_policy_pages_between_two_notes_pages_are_notes():
    # Repsol: note 4 (30), the policy pages of note 5 read as front matter (31), notes 12 on (51-52)
    feats = _feats([("repsol_sheet_30", 30), ("repsol_sheet_31", 31), ("repsol_sheet_31", 31),
                    ("repsol_sheet_51", 51), ("repsol_sheet_52", 52), ("repsol_sheet_52", 52)])
    path = [C._FACE, N, P, P, N, N, N]
    out = C._notes_resume_after_a_gap(path, [feats[0]] + feats)
    assert out == [C._FACE, N, N, N, N, N, N]


def test_a_section_that_numbers_its_parts_from_one_again_is_not_the_notes_resuming():
    # ČEZ: note 30 (300), the back matter (303), the sustainability statement numbering its
    # sections from 1 (322-323)
    feats = _feats([("cez_sheet_300", 300)] * 2 + [("cez_sheet_303", 303)]
                   + [("cez_sheet_322", 322), ("cez_sheet_323", 323), ("cez_sheet_323", 323)])
    path = [C._FACE, N, N, P, N, N, N]
    out = C._notes_resume_after_a_gap(path, [feats[0]] + feats)
    assert out == path


def test_back_matter_does_not_reopen_the_notes():
    # …and once the notes have run and ended, a notes run that opens on that back matter is not
    # the notes
    feats = _feats([("cez_sheet_300", 300)] * 6 + [("cez_sheet_303", 303)]
                   + [("cez_sheet_322", 322), ("cez_sheet_323", 323)])
    path = [N] * 6 + [P, N, N]
    assert C._back_matter_does_not_reopen_the_notes(path, feats) == [N] * 6 + [P, Q, Q]


def test_an_annex_to_the_notes_that_says_so_is_kept():
    # Eni: "Annex to the notes on consolidated financial statements" (sheet 423) after other pages
    feats = _feats([("eni_sheet_422", 422)] * 6 + [("cez_sheet_303", 303)]
                   + [("eni_sheet_423", 423), ("eni_sheet_422", 422)])
    path = [N] * 6 + [P, N, N]
    assert C._back_matter_does_not_reopen_the_notes(path, feats) == path


def test_a_section_after_the_notes_ends_them_but_the_notes_banner_comes_first():
    # The auditors' report (LVMH 451) ends the notes, with the page after it. Eni's "Annex to the
    # notes on consolidated financial statements" (422, read as classify reads it, its navigation
    # taken out) lists "Independent auditor's report" among the annex's contents: its banner says
    # whose page it is, and it stays in the notes.
    annex = _feat("eni_sheet_422", 422)
    assert annex.late_backmatter and annex.notes_banner
    feats = [_feat("novo_sheet_82", 82), _feat("cez_sheet_300", 300), _feat("lvmh_sheet_451", 451),
             _feat("cez_sheet_303", 303), annex, _feat("eni_sheet_423", 423)]
    path = [C._FACE, N, N, N, N, N]
    assert C._late_backmatter_ends_the_notes(path, feats) == [C._FACE, N, Q, Q, N, N]
