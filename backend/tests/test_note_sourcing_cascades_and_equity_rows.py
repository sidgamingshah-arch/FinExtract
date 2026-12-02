"""Note sourcing, cascades, the equity statement and the P&L rows after the tax line (fix-all S6).

Every page here is a real page of a reference filing, cut as the product's own word reader reads it
(tests/fixtures/b2/s6_*.json):

* a numbered footnote inside a note ('1 Cash and cash equivalents acquired includes $3m relating to
  marketable securities', AstraZeneca 2025 note 27) opens no note of its own (S6-02);
* an 'Including:' row is never an addend, also where a wrapped caption ran into it (Moutai 2025
  note 17), so the part reads the balance once (S6-01);
* the English edition's two-level revenue note ('Amount in the current period / Revenue | Cost')
  reads 'Primary business' by year, revenue column (Moutai 2025 note 44, S6-05);
* a CAS statement of changes in equity is not cut at a numbered movement row, so 提取盈余公积 and
  对所有者的分配 are read under their component headings (688008 2024, S6-06);
* a subtotal whose only parts read are the 其中 rows printed under it is computed from them, with
  its printed row as the check (688008, 300319 and 000709 2024 parent-company 财务费用, S6-07, r4);
* the share of results printed after the tax line binds its own part (Ahold Delhaize 2025 group
  and company, Nestle 2025, S6-09);
* a US GAAP comprehensive-income statement opens on its own net income line (NVIDIA 2026, S6-15);
* a cascade whose rung reads a template face line is enrolled, so it can fall to that rung
  (CNQ 2025 depreciation, S6-03).
"""
from __future__ import annotations

import json
import pathlib
from decimal import Decimal

import pytest

from app.core.models.enums import PrintedIn
from app.schemas.line_items import load_line_item_set
from app.services import note_sourced, rollups
from app.services.notes_extract import extract_note_tables
from app.services.row_reconstruct import in_force_rules
from tests.b2_page import fixture, read, words
from tests.face_row_harness import face, run

TEMPLATES = pathlib.Path(__file__).resolve().parents[1] / "app" / "sample" / "templates"
HK_TEMPLATE = json.loads((TEMPLATES / "output_csv_hk_v1_template.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def hk_set():
    return load_line_item_set(json.loads((TEMPLATES / "output_csv_hk_line_items.json")
                                         .read_text(encoding="utf-8")), resolve=True)


def _notes(name: str, carry=None):
    scope, norm = in_force_rules()
    return extract_note_tables(words(name), page_index=0, document_id="fixture",
                               source_kind="native", scope=scope, normalisation=norm,
                               carry_note=carry)


def _titled(hk_set, key: str, title: str):
    """The shipped part, found by its note title (finding a note by meaning is pinned elsewhere)."""
    item = next(i for i in hk_set.items if i.key == key)
    return item.model_copy(update={"note_source": item.note_source.model_copy(
        update={"note_title_any": [title]})})


def _resolved(part, tables) -> dict[tuple[str, str], Decimal]:
    hits = note_sourced.select_rows(part, tables, {"current", "prior"})
    return {slot: amount for slot, (amount, _rows) in note_sourced.resolve(hits, "sum").items()}


def _face(*names: str):
    items, pages = [], []
    for i, name in enumerate(names):
        got, _ = read(name, page_index=i)
        for li in got:
            li.printed_in = PrintedIn.FACE
        items += got
        pages.append(face(fixture(name)["statement"], i))
    return run(items, pages)


def _figures(doc, key: str) -> list[str]:
    return [str(ev.value) for li in doc.line_items if li.canonical_key == key
            for ev in li.values.values() if ev.value is not None]


# ── S6-02: a numbered footnote inside a note ────────────────────────────────────────────────────

def test_a_numbered_footnote_inside_a_note_opens_no_note():
    # AstraZeneca 2025 sheet 171-172, note 27 (Acquisitions): footnote '1 Cash and cash equivalents
    # acquired includes $3m relating to marketable securities' opened a note '1' whose title matched
    # 'marketable securities', and the acquisition table became Securities (CP) 4,303.
    tables = _notes("s6_astrazeneca_note_27_acquisitions", carry=("27", "Acquisitions"))
    assert "1" not in {str(t.note_number) for t in tables}
    assert any(str(t.note_number) == "27" and t.items for t in tables)


def test_a_heading_over_its_own_first_sub_heading_still_opens_its_note():
    # SPL 2024-25 sheet 132: note 35's footnotes '2. There was no unfulfilled committed expenditure'
    # and '3. Corporate Guarantee ... is still in place' stay note 35's text, and the next heading
    # '36. Related Party Transactions:' over '36.1 Transaction with Key Management Personnel:'
    # still opens note 36 (the sub-number 36.1 is no figure), so note 35 ends there.
    tables = _notes("s6_spl_note_35_36", carry=("35", "Contingent liabilities"))
    numbers = [str(t.note_number) for t in tables]
    assert "2" not in numbers and "3" not in numbers
    assert "36" in numbers and any(n == "35" for n in numbers)


# ── S6-01: an 'Including:' row is not an addend ─────────────────────────────────────────────────

def test_an_including_row_run_into_a_wrapped_caption_is_not_added(hk_set):
    # Moutai 2025 sheet 124, note 17: 'Financial assets measured at fair value / through profit or
    # loss' 4,105,141,593.22 and, on the wrapped line, 'Including: other equity instrument
    # investments' 4,105,141,593.22. Added, the part read 8,210,283,186.44; the face prints
    # 'Other non-current financial assets' 4,105,141,593.22.
    part = _titled(hk_set, "sub__ltp_other_fincl_assets_note_total",
                   "other non-current financial assets")
    got = _resolved(part, _notes("s6_moutai_note_17"))
    assert got[("consolidated", "current")] == Decimal("4105141593.22")
    assert got[("consolidated", "prior")] == Decimal("4028978995.56")


# ── S6-05: the English two-level revenue note ───────────────────────────────────────────────────

def test_the_english_revenue_note_reads_primary_business_by_year(hk_set):
    # Moutai 2025 sheet 143, note 44: 'Amount in the current period | Amount in the prior period'
    # over 'Revenue | Cost | Revenue | Cost'. The cost column of 2025 is not the 2024 revenue.
    part = _titled(hk_set, "sub__revenue_note_principal_revenue", "operating revenue")
    got = _resolved(part, _notes("s6_moutai_revenue_note"))
    assert got == {("consolidated", "current"): Decimal("168774585187.65"),
                   ("consolidated", "prior"): Decimal("170611838052.02")}


# ── S6-06: the CAS statement of changes in equity ───────────────────────────────────────────────

def test_a_cas_equity_statement_is_not_cut_at_a_numbered_movement_row():
    # 688008 2024 sheet 158: the consolidated statement numbers its movements (（三）利润分配,
    # 1．提取盈余公积); the matrix was cut at the 25th row and the rest read by position.
    items, logs = read("s6_688008_changes_in_equity")
    assert any("matrix_cut_refused" in line for line in logs)

    def by_column(caption: str) -> dict[str, str]:
        li = next(i for i in items if (i.source_label or "") == caption)
        return {str(ev.period_label): str(ev.value) for ev in li.values.values()}

    assert by_column("1．提取盈余公积") == {"盈余公积": "32752693.95",
                                       "未分配利润": "-32752693.95"}
    assert by_column("3．对所有者（或股东）的分配")["未分配利润"] == "-338193337.80"


# ── S6-07 / r4: a subtotal whose parts read are its own 其中 rows is computed from them ──────────

def _normalised_face(*names: str):
    """The pages through mapping, the residual and normalising (the CAS signs), as one document."""
    from app.config import get_settings
    from app.core.stage import PipelineContext
    from app.services.working_view import build_working_view
    from app.stages.normalize import NormalizeStage
    from tests.face_row_harness import shipped

    doc, logs = _face(*names)
    ctx = PipelineContext(raw_bytes=b"", settings=get_settings())
    ctx.log = logs.append
    ctx.ontology = build_working_view(shipped())
    ctx.line_items = shipped()
    ctx.template_def = HK_TEMPLATE
    NormalizeStage().run(doc, ctx)
    rows = []
    for li in doc.line_items:
        row = li.model_dump(mode="json")
        row["values"] = list(row["values"].values()) if isinstance(row["values"], dict) \
            else row["values"]
        rows.append(row)
    return doc, rows


@pytest.mark.parametrize("pages, period, computed, printed", [
    # 688008 2024 sheets 154-155, parent company: 财务费用 -42,877,347.66, and under it 其中：利息费用
    # 2,488.81 and 利息收入 39,890,021.63. No note breaks out the rest (everything in 财务费用
    # beyond its 其中 rows).
    (("r4_688008_company_income_statement", "r4_688008_company_income_statement_continued"),
     "current", "39887532.82", "42877347.66"),
    # Its prior year prints no 利息费用: 利息收入 52,741,882.06 alone, under 财务费用 -53,677,730.81.
    (("r4_688008_company_income_statement", "r4_688008_company_income_statement_continued"),
     "prior", "52741882.06", "53677730.81"),
    # 300319 2024 sheets 103-104: 财务费用 -23,955,336.90 / -18,419,726.84, 其中：利息费用 847,412.97 /
    # -757,766.20 (a credit, printed negative), 利息收入 22,173,690.44 / 17,294,715.02.
    (("r4_300319_company_income_statement", "r4_300319_company_income_statement_continued"),
     "current", "21326277.47", "23955336.90"),
    (("r4_300319_company_income_statement", "r4_300319_company_income_statement_continued"),
     "prior", "18052481.22", "18419726.84"),
    # 000709 2024 sheet 87: 财务费用 3,802,382,453.87, 其中：利息费用 2,956,202,632.21 and 利息收入
    # 398,609,829.95; the rest, -1,244,789,651.61, is printed nowhere else.
    (("r4_000709_company_income_statement",), "current", "-2557592802.26", "-3802382453.87"),
])
def test_a_subtotal_read_through_its_own_of_which_rows_is_computed_from_them(pages, period,
                                                                             computed, printed):
    # The user's answer: "it has to be computed from its sub line items if there are sub line
    # items". The 其中 rows are Net Interest's sub line items, so Net Interest is their formula. It
    # is not left empty, not replaced by the printed 财务费用, and not decided by comparing the two:
    # the printed row is the check, and the check says the rows do not add up to it.
    doc, rows = _normalised_face(*pages)
    flag = f"{rollups.OF_WHICH_FLAG}:is_pl__net_interest_income_expense"
    marked = [ev for li in doc.line_items
              if li.canonical_key in ("is_pl__interest_expense", "is_pl__interest_income")
              for ev in li.values.values() if ev.value is not None]
    assert marked and all(flag in ev.confidence.flags for ev in marked)

    calc = rollups.evaluate_rows(HK_TEMPLATE, rows, "standalone", period)
    finance = calc["is_pl__net_interest_income_expense"]
    assert finance.computable and not finance.no_part_read
    assert finance.value == pytest.approx(float(computed), abs=0.005)
    shown = rollups.figures_as_shown(HK_TEMPLATE, rows, "standalone", period)
    assert shown["is_pl__net_interest_income_expense"] == pytest.approx(float(computed), abs=0.005)
    assert rollups.check_status(finance, float(printed)) == "differs"
    # Profit before tax reads the computed figure as this part, never the printed 财务费用.
    pbt = calc["is_pl__profit_loss_before_tax"]
    part = next(c for c in pbt.components
                if c.canonical_key == "is_pl__net_interest_income_expense")
    assert part.value == pytest.approx(float(computed), abs=0.005)


# ── S6-09: the share of results printed after the tax line ──────────────────────────────────────

@pytest.mark.parametrize("name, caption, figures", [
    # Ahold Delhaize 2025 sheet 211: Income taxes (649) / (481), then the share 18 / 23, then
    # Net income 2,264 / 1,764.
    ("s6_ahold_income_statement", "Share in income of joint ventures and associates",
     ["18", "23"]),
    # Its parent company (sheet 266): 'Income from subsidiaries and investments in joint ventures
    # after income taxes' 2,410 / 2,051 after Income taxes 57 / 93.
    ("s6_ahold_company_income_statement",
     "Income from subsidiaries and investments in joint ventures after income taxes",
     ["2410", "2051"]),
    # Nestle 2025 sheet 5: 'Income from associates and joint ventures' 1,143 / 1,249 after taxes.
    ("s6_nestle_income_statement", "Income from associates and joint ventures",
     ["1143", "1249"]),
])
def test_the_share_of_results_after_the_tax_line_binds_its_own_part(name, caption, figures):
    doc, _ = _face(name)
    li = next(i for i in doc.line_items if (i.source_label or "").startswith(caption[:40]))
    assert li.canonical_key == "sub__share_of_results_after_tax"
    assert [str(ev.value) for ev in li.values.values()][:2] == figures


def test_the_share_after_a_tax_row_bound_to_the_current_tax_line_binds_its_own_part(monkeypatch):
    # Review CR-1: the rule must know every tax line of the set. The same real Nestle 2025 sheet 5,
    # its tax row captioned 'Taxation' as UK / HK / SG faces print it: the HK set binds that caption
    # to is_pl__current_income_taxes, not to is_pl__total_income_tax. The share 1,143 / 1,249 is
    # still printed between the tax row and the profit for the year, so it keeps its part.
    from tests import b2_page

    fx = json.loads(json.dumps(fixture("s6_nestle_income_statement")))
    for w in fx["words"]:
        if w[0] == "Taxes":
            w[0] = "Taxation"
    monkeypatch.setattr(b2_page, "fixture", lambda name: fx)
    doc, _ = _face("s6_nestle_income_statement")
    tax = next(i for i in doc.line_items if (i.source_label or "") == "Taxation")
    assert tax.canonical_key == "is_pl__current_income_taxes"
    share = next(i for i in doc.line_items
                 if (i.source_label or "").startswith("Income from associates and joint ventures"))
    assert share.canonical_key == "sub__share_of_results_after_tax"
    assert [str(ev.value) for ev in share.values.values()][:2] == ["1143", "1249"]


# ── S6-15: US GAAP comprehensive income opens on its net income ─────────────────────────────────

def test_a_us_gaap_comprehensive_income_statement_reads_its_net_income():
    # NVIDIA 2026 sheet 'Consolidated Statements of Comprehensive Income': 'Net income' 120,067 /
    # 72,880 is the statement's opening line, and comprehensive income 120,217 / 72,881 is net
    # income plus OCI by its formula.
    from app.config import get_settings
    from app.core.models import DocumentModel
    from app.core.models.document import PageSource
    from app.core.models.enums import PageKind
    from app.core.stage import PipelineContext
    from app.services.working_view import build_working_view
    from app.stages.map_ontology import MapOntologyStage

    us_set = load_line_item_set(json.loads((TEMPLATES / "output_csv_usgaap_line_items.json")
                                           .read_text(encoding="utf-8")), resolve=True)
    items, _ = read("s6_nvidia_comprehensive_income")
    for i, li in enumerate(items):
        li.printed_in = PrintedIn.FACE
        li.ordinal = i
    doc = DocumentModel(filename="f.pdf")
    doc.line_items = items
    fx = fixture("s6_nvidia_comprehensive_income")
    doc.pages = [PageSource(index=0, kind=PageKind.FACE, statement="profit_and_loss",
                            evidence={"matched_title": fx["page_title"]})]
    ctx = PipelineContext(raw_bytes=b"", settings=get_settings())
    ctx.log = lambda *a, **k: None
    ctx.ontology = build_working_view(us_set)
    ctx.line_items = us_set
    ctx.template_def = json.loads((TEMPLATES / "output_csv_usgaap_v1_template.json")
                                  .read_text(encoding="utf-8"))
    MapOntologyStage().run(doc, ctx)
    assert _figures(doc, "is_oci__net_income")[:2] == ["120067", "72880"]
    assert "is_pl__profit_for_the_year" not in {li.canonical_key for li in doc.line_items}


# ── S6-03: a cascade with a face rung is enrolled ───────────────────────────────────────────────

def test_a_cascade_whose_rung_reads_a_face_line_is_enrolled(hk_set):
    # CNQ 2025: no note part of depreciation in operating expenses resolves, and its P6 rung reads
    # the cash flow's own depreciation line (9,384 / 6,681). Enrolled, the cascade is tried and
    # falls to that rung; an internal arithmetic line is left to `_fill_childless_internal`.
    from app.stages.note_sourced import _children_by_parent, _with_face_terms

    enrolled = _with_face_terms(_children_by_parent(hk_set.items), hk_set.items)
    assert "cf_oper_indirect__depreciation" in enrolled["is_pl__deprec_and_impairment_oper_exp"]
    internal = {i.key for i in hk_set.items if str(i.namespace) == "internal"}
    assert not (set(enrolled) - set(_children_by_parent(hk_set.items))) & internal
