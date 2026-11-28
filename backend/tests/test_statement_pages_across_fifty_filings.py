"""WHICH PAGE IS A STATEMENT, read on real pages of the 50-country test.

NEW FILE -> backend/tests/test_statement_pages_across_fifty_filings.py
FIXTURES -> backend/tests/fixtures/classify_pages/*.json (the classifier's own line reading of one
printed page: text, y, size, bold, x0, x1 and the page height; made by the design lane's
make_fixtures.py from the downloaded filings, which are not in the repository).

Each case is one printed page and the verdict its print calls for. The pages come from three
families of fault, and the guards from the five reference regimes' look-alikes:

* a statement printed AGAIN — a summary, an analysis, a management report's discussion, a note's
  table — is not the statement;
* a statement that IS printed — titled over two lines, beside another column, with its date on the
  line, in Spanish, as "Equity statement" — is the statement;
* what decides the page's state — a contents page, an auditor's-report footer, the end of the notes,
  a numbered row that prints its figures, a row caption naming the parent company.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.stages import classify as C

FIX = Path(__file__).parent / "fixtures" / "classify_pages"


def _page(name: str):
    d = json.loads((FIX / f"{name}.json").read_text())
    return d["lines"], float(d["page_h"]), d["text"]


def _feat(name: str):
    lines, h, text = _page(name)
    return C._features(0, lines, h, text, dated_titles=True)


# ── a statement printed again is not the statement ──────────────────────────────────────────────

@pytest.mark.parametrize("name", [
    "omv_summarized_income_statement",      # "Consolidated Income Statement (summarized)"
    "eni_summarized_group_balance_sheet",   # "SUMMARIZED GROUP BALANCE SHEET"
    "lucky_analysis_of_financial_position",  # "ANALYSIS OF STATEMENT OF FINANCIAL POSITION"
    "lvmh_comments_on_income_statement",    # "COMMENTS ON THE CONSOLIDATED INCOME STATEMENT"
    "adnoc_strong_balance_sheet",           # "Strong balance sheet", a CFO's statement
    "bhp_deed_of_cross_guarantee",          # under "36 Deed of Cross Guarantee continued"
    "singtel_joint_ventures_note",          # under "24. JOINT VENTURES (Cont'd)"
    "omvpetrom_cash_flow_statement_information",  # "32. CASH FLOW STATEMENT INFORMATION"
    "novo_cash_flow_specifications",        # "4.7 Cash flow statement specifications"
    "ryanair_note_to_cash_flow",            # "23. Note to cash flow statement"
    "moutai_note_61_supplement",            # "61. Supplementary information to the cash flow …"
    # a statement of ANOTHER entity, printed in a note in the statement's own form
    "omv_discontinued_operations_statement",  # "Statement of Comprehensive Income from discontinued operations"
    "omv_material_associates_statement",    # "Statement of comprehensive income – material associates"
    "omv_subgroups_cash_flow_statement",    # "Statement of cash flows of subgroups with material NCI"
])
def test_a_repeat_or_a_note_of_a_statement_names_none(name):
    assert _feat(name).statement is None


# ── a printed statement is the statement ────────────────────────────────────────────────────────

@pytest.mark.parametrize("name, statement", [
    ("ahold_income_statement_title_block", "profit_and_loss"),   # "Consolidated" / "income statement"
    ("bimbo_financial_position_two_lines", "balance_sheet"),     # "… Statements of" / "Financial Position"
    ("astra_bilingual_financial_position", "balance_sheet"),     # Indonesian beside English
    ("nornickel_income_statement_for", "profit_and_loss"),       # "… income statement for" / "the years ended …"
    ("ecopetrol_spanish_financial_position", "balance_sheet"),   # "Estados de situación financiera consolidados"
    ("novo_equity_statement", "changes_in_equity"),              # "Equity statement"
    ("repsol_recognized_income_and_expense", "comprehensive_income"),
    ("repsol_balance_sheet_at_date", "balance_sheet"),           # "Balance sheet at December 31, 2025 and 2024"
    ("moutai_balance_sheet_as_of", "balance_sheet"),             # "… as of December 31, 2025"
    ("icl_income_for_the_year_ended", "profit_and_loss"),        # "… for the Year Ended December 31"
    ("singtel_income_statement_auditor_footer", "profit_and_loss"),
    # the guards
    ("bhp_cash_flow_under_chapter_heading", "cash_flow"),        # "1 Consolidated Financial Statements continued"
    ("nokia_income_statement_side_navigation", "profit_and_loss"),  # "Contents" / "Business overview" tabs
    ("ucb_income_statement_numbered", "profit_and_loss"),        # "2.1 Consolidated income statement"
])
def test_a_printed_statement_is_found(name, statement):
    f = _feat(name)
    assert f.statement == statement
    assert not f.narrative and not f.contents


def test_the_auditor_footer_does_not_make_the_statement_narrative():
    # "Independent Auditors' Report – pages 136 to 141." under Singtel's income statement
    f = _feat("singtel_income_statement_auditor_footer")
    assert not f.narrative


# ── what decides the page's state ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", ["cnq_table_of_contents", "turk_telekom_contents"])
def test_a_contents_page_is_front_matter(name):
    f = _feat(name)
    assert f.contents and f.narrative and f.statement is None


def test_the_sustainability_statement_after_the_notes_is_back_matter():
    assert _feat("siemens_sustainability_statement").late_backmatter


def test_a_numbered_statement_row_with_figures_is_not_a_note_heading():
    # Moutai's second income-statement page, between two titled faces, is reclaimed as their
    # continuation only if it does not OPEN as a note: "1. Net profit from continuing operations |
    # 85,310,324,833.67" is a row, and "2. Net profit from discontinued operations" under it, nil
    # this year, is one of those rows too.
    lines, _h, _t = _page("moutai_income_statement_second_page")
    assert not C._opens_with_note_heading(lines)


def test_a_cas_note_ageing_row_still_marks_the_note():
    # "3 年以上 | 710,061,932.27" — the Latin pattern's only hit on Hesteel's last note pages
    assert _feat("hesteel_note_ageing_rows").note_heading


def test_a_parent_company_row_caption_is_not_the_page_entity():
    # "Total equity attributable to the parent company | 244,637,811,032.18" ends the GROUP's sheet
    assert _feat("moutai_balance_sheet_last_page").scope != "company"


@pytest.mark.parametrize("name, scope", [
    ("astrazeneca_company_balance_sheet", "company"),   # "amounts owed by Group undertakings" row
    ("ahold_parent_balance_sheet", "company"),          # "Parent company financial statements"
    # "Group contributions, net | (20) | —": a caption beside a small figure, no "Group" heading
    ("nokia_parent_cash_flow_small_figures", "company"),
    # "Company - 2025" over the block: an entity heading with its year; the row caption "Company"
    # ("Purchase of treasury shares by" / "Company | - | (33.9)") is not what decides it
    ("singtel_company_equity_year_heading", "company"),
])
def test_the_entity_comes_from_headings_not_captions(name, scope):
    assert _feat(name).scope == scope


def test_the_notes_banner_says_on_as_well_as_to():
    # Eni: "NOTES ON CONSOLIDATED FINANCIAL STATEMENTS"; Atlas Copco: "Notes to the Parent Company
    # financial statements"
    import re
    for banner in ("NOTES ON CONSOLIDATED FINANCIAL STATEMENTS",
                   "Notes to the Parent Company financial statements"):
        assert any(re.search(p, banner, re.I) for p in C._NOTES_BANNER)


@pytest.mark.parametrize("text, title", [
    ("Balance sheet at December 31, 2025 and 2024", "Balance sheet"),
    ("Consolidated balance sheet as of December 31, 2025", "Consolidated balance sheet"),
    ("Statement of cash flows for the years ending December 31, 2025 and 2024",
     "Statement of cash flows"),
    ("Consolidated Statements of Income for the Year Ended December 31",
     "Consolidated Statements of Income"),
])
def test_the_date_tail_is_cut_from_a_title(text, title):
    assert C._without_date_tail(text) == title


# ── the statement block ─────────────────────────────────────────────────────────────────────────

def _f(statement=None, title=None):
    f = C.PageFeat()
    f.statement, f.matched_title = statement, title
    return f


def test_a_second_printing_before_the_statements_is_front_matter():
    F, N, P = C._FACE, C._NOTES, C._PRE
    # a management report's "Statement of financial position" table, three pages before the
    # statements (OMV Petrom's directors' report; stc's MD&A; CLP's "at a Glance" spread)
    feats = [_f("balance_sheet", "Statement of financial position"),
             _f(), _f(), _f(),
             _f("profit_and_loss", "Consolidated income statement"),
             _f("balance_sheet", "Consolidated statement of financial position"),
             _f("cash_flow", "Consolidated statement of cash flows"),
             _f()]
    path = [F, P, P, P, F, F, F, N]
    assert C._second_printings_are_not_faces(path, feats) == [P, P, P, P, F, F, F, N]


def test_a_consolidated_title_inside_the_notes_is_a_note_table_but_the_company_statement_is_not():
    F, N = C._FACE, C._NOTES
    feats = [_f("profit_and_loss", "Consolidated income statement"),
             _f("balance_sheet", "Consolidated statement of financial position"),
             _f("cash_flow", "Consolidated statement of cash flows"),
             _f(), _f(), _f(),
             _f("balance_sheet", "Consolidated Balance Sheet"),        # a closed group's, note 36
             _f(), _f(), _f(),
             _f("balance_sheet", "Statement of financial position of the Company")]
    path = [F, F, F, N, N, N, F, N, N, N, F]
    out = C._second_printings_are_not_faces(path, feats)
    assert out[6] == N and out[10] == F


def test_a_section_printed_after_the_notes_ends_them_but_not_before_the_statements():
    F, N, P, O = C._FACE, C._NOTES, C._PRE, C._POST
    feats = [C.PageFeat() for _ in range(8)]
    feats[0].late_backmatter = True          # a Corporate Governance Report before the statements
    feats[5].late_backmatter = True          # the Sustainability Statement after the notes
    path = [N, F, F, N, N, N, N, N]
    out = C._late_backmatter_ends_the_notes(path, feats)
    assert out[0] == N                        # before the first face: left to the decode
    assert out[3:5] == [N, N] and out[5:] == [O, O, O]


# ── a face that prints no amount ────────────────────────────────────────────────────────────────

def _pg(index, statement=None):
    from types import SimpleNamespace
    return SimpleNamespace(index=index, kind=C.PageKind.FACE, statement=statement, scope=None,
                           evidence={})


def test_an_untitled_face_run_that_prints_no_amount_is_not_a_face():
    # ICL's image-only cover of its statements (sheet 337), the auditor's-report pages 000709
    # sheet 80 and 300319 sheet 96: faces that name no statement and print no amount
    pages = [_pg(80), _pg(81), _pg(90), _pg(91, "balance_sheet")]
    cache = [([{"text": "Independent auditor's report"}], 800.0),
             ([{"text": "Key audit matters"}], 800.0),
             ([{"text": "Total assets"}, {"text": "1,234,567 1,111,111"}], 800.0),
             ([{"text": "Consolidated balance sheet"}, {"text": "Cash 12,345.67"}], 800.0)]
    assert C._drop_runs_without_figures(pages, cache) == 2
    assert [p.kind for p in pages] == [C.PageKind.OTHER, C.PageKind.OTHER,
                                       C.PageKind.FACE, C.PageKind.FACE]


def test_a_dot_grouped_figure_is_an_amount():
    # Türk Telekom prints "115.153.435"; a year and a two-part decimal are not grouped figures
    assert C._prints_a_figure("Trade receivables 115.153.435 98.761.002")
    assert C._prints_a_figure("Toplam 1.234,56")


# ── navigation is found once ────────────────────────────────────────────────────────────────────

def test_navigation_is_found_once_on_the_full_lines():
    # AstraZeneca AR 2025, sheet 126: "Strategic Report | Corporate Governance | Financial Statements
    # | Sustainability Statement | Additional Information" across the top, over "Consolidated
    # Statement of Comprehensive Income". Four of the five tabs are printed at the same place on
    # many pages (`pdf_extract.navigation_template`, kept in the fixture as `navigation_boxes`);
    # the current section's tab is set differently and is not.
    d = json.loads((FIX / "astrazeneca_comprehensive_income_navigation.json").read_text())
    lines, w, h, boxes = d["lines"], float(d["page_w"]), float(d["page_h"]), d["navigation_boxes"]

    def feat(kept):
        return C._features(0, kept, h, "\n".join(l["text"] for l in kept), dated_titles=True)

    kept = C._without_navigation(lines, w, h, boxes)
    dropped = {l["text"] for l in lines} - {l["text"] for l in kept}
    assert dropped == {"Strategic Report", "Corporate Governance", "Financial Statements",
                       "Sustainability Statement", "Additional Information"}
    f = feat(kept)
    assert f.statement == "comprehensive_income"
    assert not f.narrative and not f.contents
    assert f.scope == "consolidated"

    # The defect one pass fixes: the repeated tabs taken out FIRST leave "Strategic Report" alone,
    # which is no strip, and it then reads as the running header of a management report.
    repeated_first = [l for l in lines if not any(
        abs(l["x0"] / w - b[0]) < 1e-6 and abs(l["y"] / h - b[1]) < 1e-6 for b in boxes)]
    assert feat(repeated_first).narrative
