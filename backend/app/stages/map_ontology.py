"""Ontology-mapping stage — applies the multi-strategy matching ensemble.

Wires each extracted ``LineItem`` through ``services.mapping.OntologyMatcher`` and records the
winning canonical key, method, and per-strategy confidence. The ontology + locale come from the
extraction job.

NO ROW IS OFFERED TO A MODEL HERE, and that is the whole shape of this stage. Mapping a printed
caption to a concept is decided by the deterministic ensemble — exact normalised alias, then the
rule tier's authored hints — one row at a time. The batched path that grouped rows by
(statement, basis, period) and asked a model which concept each row was is gone, along with
``batch_groups``, the focus row gate and ``extraction.mapping_scope``. The model is asked about
LINE ITEMS and the notes they name (:mod:`app.services.line_item_requests`), which is a different
question at a different level, planned and grouped somewhere else.

Two things happen here that the matcher cannot do, because they are judgements about the WHOLE
document rather than about one caption:

* **containment and equivalence** — a gross parent may not be filed alongside the children it
  contains (``is_gross_parent`` / ``children_if_decomposed``, and the same rule stated globally in
  ``global_rules.mutually_exclusive_groups``), and two captions the rulebook declares to be one fact
  (``equivalence``) may not disagree in silence. Both are only decidable once every row has a
  concept, so they run as a pass over the mapped document.
* **decomposition from a disclosure** — a combined caption whose components the filing itemises
  somewhere else is split into those components, but ONLY when every one of them belongs to the
  combined caption's own section (:meth:`MapOntologyStage._split_from_disclosure`).

The three run in escalating order over the same declarations, and each hands the case it cannot
settle to the next: children printed on the FACE -> containment; children itemised in a cited
DISCLOSURE -> the split; a subtotal with exactly one declared child and nothing evidencing a
split -> ``sole_component_of``.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

import app.adapters  # noqa: F401 - registers configured LLM adapters
from app.core.models import DocumentModel
from app.core.models.enums import (AllocationStatus, Basis, LineRole, MappingMethod,
                                   PrintedIn)
from app.core.models.line_item import ExtractedValue, LineItem
from app.core.stage import PipelineContext
from app.services.face_context import OWNERS_SHARE_ROW
from app.services.buckets import statement_resolver
from app.services import line_item_notes, line_item_routes
from app.services.caption_shape import prose_reasons
from app.services.mapping import (
    OntologyMatcher,
    normalize_label,
    normalize_statement,
    section_of_banner,
)
from app.ports.registry import registry
from app.services.rollups import section_members


_MATRIX_COLUMN = re.compile(r"^(?:current|prior|col\d+)$", re.IGNORECASE)
# The two splits an income statement prints, and the words by which a banner names which total it
# splits ("Profit/(loss) attributable to:", "Total comprehensive loss attributable to:") rather than
# a bare "Attributable to:" — see the attribution-row arm of `MapOntologyStage.run`.
_SPLIT_SECTIONS = frozenset({"profit_attributable_to", "total_comprehensive_income_attributable_to"})
_NAMES_A_SPLIT_TOTAL = re.compile(
    r"(?i)profit|loss|comprehensive|溢利|利潤|利润|虧損|亏损|全面|綜合|综合")
_CLOSING_BALANCE = re.compile(r"^(?:at\b|closing\s+(?:balance|net)|net\s+(?:book|carrying))",
                              re.IGNORECASE)

# A row that ends the revenue block walk by its caption: a Roman or CJK spine number, or "Total".
_SPINE_OR_TOTAL = re.compile(r"^\W*(?:[IVX]{1,5}\.\s|[一二三四五六七八九十]+、|total\b)", re.IGNORECASE)
# THE REVENUE BLOCK — see `MapOntologyStage._revenue_block_parts`.
_REVENUE_PART = "sub__face_principal_revenue"
_COST_OF_SALES = "is_pl__cost_of_sales"
# A row bound here is not revenue, whatever it is printed beside: other income stays other income.
_NOT_REVENUE = frozenset({"is_pl__other_operating_income"})
_OTHER_OPERATING_INCOME = "is_pl__other_operating_income"
_REVENUE_BLOCK_MAX = 6
REVENUE_BLOCK_FLAG = "revenue_block_part"
# THE INCOME STATEMENT'S CLOSING TOTAL — see `MapOntologyStage._closing_total_once`.
_CLOSING_TOTAL = "is_pl__profit_loss_bef_extraord_items"
#: The share of results a face prints after its tax line (`MapOntologyStage._after_the_tax_line_only`).
AFTER_TAX_SHARE_KEY = "sub__share_of_results_after_tax"
#: The line the template keeps below the operating profit, and the operating profit itself
#: (`MapOntologyStage._non_operating_above_the_operating_profit`).
_NON_OPERATING_LINE = "is_pl__other_non_operating_inc_exp"
_OPERATING_PROFIT_LINE = "is_pl__net_operating_profit"
# A revenue caption that says it is the total or the net of the rows above it.
_PRINTED_REVENUE_TOTAL = re.compile(
    r"^(?:total|net)\s+(?:operating\s+)?(?:revenues?|sales|turnover)\b|^(?:revenues?|sales),?\s+net$")
# A ROW CAPTIONED AS REVENUE, and not as a cost — see `_revenue_rows_above_their_printed_total`.
_REVENUE_ROW = re.compile(r"\b(?:revenues?|sales|turnover)\b")
_COST_WORD = re.compile(r"\b(?:costs?|expenses?|charges?|duties|taxes|rebates|discounts)\b")
# THE OWNERS' EQUITY PRINTED AS ONE ROW — see `MapOntologyStage._owners_subtotal_alone`.
_OWNERS_PART = "sub__face_owners_equity"
_TOTAL_EQUITY = "bs_equity__total_equity_and_reserves"
_MINORITY_EQUITY = "bs_equity__minority_interest_equity"
OWNERS_ALONE_FLAG = "owners_subtotal_alone"
_OWNERS_SUBTOTAL = re.compile(
    r"^(?:total\s+)?(?:share|stock)holders?\W{0,2}\s*(?:equity|funds)\s*$"
    r"|^(?:total\s+)?equity\s+attributable\s+to\s+(?:the\s+)?"
    r"(?:owners|equity\s+holders|(?:common\s+|ordinary\s+)?(?:share|stock)holders)\b"
    # (review R6) the owners named by the company: "Capital and reserves attributable to UCB
    # shareholders" (UCB 2025 p.192), "Equity attributable to Nestlé shareholders"
    r"|^(?:total\s+)?(?:capital\s+and\s+reserves|equity)\s+attributable\s+to\s+(?:the\s+)?"
    r"(?:[\w&.'’-]+\s+){0,4}?(?:owners|equity\s+holders|(?:common\s+|ordinary\s+)?"
    r"(?:share|stock)\s*holders)\b")

# A 10-K COMPREHENSIVE-INCOME ROW READ WITH ITS BLOCK'S HEADING — see `_block_caption`.
_OCI_SECTION = "other_comprehensive_income"
# …AND A PER-SHARE BLOCK'S, wherever it is printed. A 10-K prints its earnings per share as a bare
# "Basic" / "Diluted" pair under "Earnings per share:" (or "Net income per share:") and the same pair
# again under "Shares used in computing earnings per share:" (or "Weighted-average shares
# outstanding:"). The captions alone name neither line, so each pair was left unplaced: Apple FY2025
# published no EPS and no share count. Read with the heading ("Earnings per share: Basic"), the
# lines' own patterns tell the four apart — the per-share pair prints a "$", the share count none.
_PER_SHARE_HEADING = re.compile(
    r"\bper\s+(?:common\s+|ordinary\s+)?shares?\b|\bshares\s+used\b"
    r"|\bweighted[\s-]*average\b.*\bshares?\b|\bnumber\s+of\s+(?:common\s+)?shares\b", re.IGNORECASE)
# …AND A REVENUE OR COST-OF-REVENUE HEADING, the WHOLE heading and nothing else. A 10-K states its
# net sales of products and its revenues from services apart (Regulation S-X Rule 5-03) as a bare
# pair — Apple's "Products" / "Services" under "Net sales:", Microsoft's "Product" / "Service and
# other" under "Revenue:" — and the same pair again under "Cost of sales:" / "Cost of revenue:".
# Read with the heading ("Net sales: Products", "Cost of sales: Products") the four product and
# service lines place them. Not "Costs and expenses:", which heads every cost of a statement.
_SPLIT_HEADING = re.compile(
    r"^\W*(?:net\s+sales|sales|(?:total\s+)?(?:net\s+)?(?:operating\s+)?revenues?"
    r"|(?:total\s+)?costs?\s+of\s+(?:net\s+)?(?:sales|revenues?|goods\s+sold))\W*$", re.IGNORECASE)
BLOCK_HEADING_FLAG = "bound_with_block_heading"


def _block_caption(li, section: str | None) -> tuple[str, str] | None:
    """``(heading, joined)``: what a 10-K comprehensive-income row is read by a second time — its
    block's heading, then its own caption — or None for a row this reading is not for.

    A US STATEMENT OF COMPREHENSIVE INCOME PRINTS EACH COMPONENT AS A BLOCK, AND THE BLOCKS REPEAT
    THEIR CAPTIONS. Alphabet 2025 prints "Change in net unrealized gains (losses)", "Less:
    reclassification adjustment for net (gains) losses included in net income" and "Net change, net
    of income tax benefit (expense) of ..." under "Available-for-sale investments:" and again under
    "Cash flow hedges:". The caption alone names neither block, so it is no line's alias — it would
    put both blocks' rows on one line, and two rows on one line are added. Only the heading tells
    them apart, as it does for a reader, and the reader keeps it as the row's sub-heading
    (`LineItem.group_hint`). Read the two together ("Available-for-sale investments: Change in net
    unrealized gains (losses)") and the line's own patterns place the row.

    WHY THE MAPPER AND NOT THE MODEL ALONE. The request shows the same heading as the row's
    `subheading`, but a model's citation of an unplaced printed row files its figure on a new row of
    the line's own, current and prior year only, while the printed row stays unplaced
    (`stages.line_item_llm._write`): measured on Alphabet with the stand-in placing all six rows, the
    six still raised Unmapped cards and the 2023 column of the section's reconciliation failed. A
    focus run as shipped asks the model about no statement line at all.

    A HEADING THAT NAMES A LINE ITSELF BINDS NO ROW BENEATH IT: the caller keeps the reading only
    when it names a line the heading alone does not. Under "Pension and postretirement plans:" a
    filer prints the actuarial loss, its amortisation and their net change, and every one of them
    read with the heading is "pension …" — three rows on the pension line, added. Under Apple's
    "Change in unrealized gains/losses on marketable debt securities:" the heading is the block's
    net change, and the bare "Adjustment for net (gains)/losses realized and included in net
    income" beneath it would join it there. Such a row stays unplaced, as it was. Only a heading
    that names no line of its own ("Available-for-sale investments:", "Cash flow hedges:") lends
    its rows a name, and then only the row's own words say which of the block's lines it is.

    ASKED ONLY WHERE NOTHING ELSE ANSWERED, AND ONLY HERE: a filing `regime.is_us_10k_filing`
    detected, a face row with a sub-heading whose own caption bound no line, printed under the
    other-comprehensive-income banner — or under a per-share heading (`_PER_SHARE_HEADING`), where
    the bare "Basic" / "Diluted" pairs of earnings per share and of the shares it is computed on are
    told apart only by their headings, or under a revenue or cost-of-revenue heading
    (`_SPLIT_HEADING`), the sub-heading or the banner, where the bare "Products" / "Services" pairs
    of the revenue and the cost of revenue are. A caption that names its line still binds by itself; no
    HKFRS, CAS or Ind AS row is read this way, and nor is any other section of a 10-K.
    """
    if li.printed_in is PrintedIn.NOTES:
        return None
    heading = (getattr(li, "group_hint", "") or "").strip()
    if not heading:
        # A REVENUE OR COST HEADING ARRIVES AS THE BANNER on some faces: Microsoft's "Revenue:" and
        # "Cost of revenue:" head the statement's first two blocks and the reader keeps each as the
        # row's section, where Apple's "Net sales:" and "Cost of sales:" arrive as its sub-heading.
        banner = (getattr(li, "section_hint", "") or "").strip()
        # …AND SO DOES A PER-SHARE HEADING WORDED AS AN ATTRIBUTION: BlackRock 2025 prints
        # "Earnings per share attributable to BlackRock, Inc. common stockholders:" over its bare
        # "Basic" / "Diluted", and "attributable to" makes it the attribution banner, not the
        # rows' sub-heading — the per-share pair reached no line.
        if not (_SPLIT_HEADING.match(banner) or _PER_SHARE_HEADING.search(banner)):
            return None
        heading = banner
    elif (section_of_banner(section or "") != _OCI_SECTION
            and not _PER_SHARE_HEADING.search(heading) and not _SPLIT_HEADING.match(heading)):
        return None
    return heading.rstrip(":").strip(), f"{heading} {li.source_label or ''}"


# THE TWO HALVES OF EACH SIDE OF A BALANCE SHEET, and the banner the mapper reads the second under
# — see `_balance_sheet_past_total`.
_OTHER_HALF = {
    "current_assets": ("non_current_assets", "Non-current assets"),
    "non_current_assets": ("current_assets", "Current assets"),
    "current_liabilities": ("non_current_liabilities", "Non-current liabilities"),
    "non_current_liabilities": ("current_liabilities", "Current liabilities"),
}


def _balance_sheet_past_total(doc) -> dict[int, str | None]:
    """``{id(row): section}`` for the balance-sheet rows the mapper reads OUTSIDE the banner the
    reader carried over them: the section printed after the one that closed, or None for no
    section. Rows not in it keep their banner.

    THE BANNER A SECTION'S TOTAL HAS CLOSED. The reader carries a banner down the page until another
    replaces it, and a US balance sheet prints "Current assets:", its rows, "Total current assets"
    and then the non-current rows with no banner over them (the liabilities likewise). Read under
    the carried "Current assets", 'Property and equipment, net' and 'Long-term debt' were refused
    every non-current line, and the 10-K template scoped each of those lines to the current section
    too, to let them bind. `face_context.block_context` closes a section at its own total and shows
    such a row under no section; the mapper reads the same close.

    BUT NOT AS "NO SECTION", WHICH LOSES THE SIDE. A banner past its total is wrong about which half
    of the side the row is in, and still right about the side. Matched in no section, a 10-K's
    'Deferred income taxes' printed among the long-term liabilities (2,835 / 2,618 on a test
    layout) took the deferred tax ASSET line, which shares the caption, and the liability rows
    swept after it followed it into the non-current assets. A side's two halves are printed one
    after the other, so a row after one half's own total, under no banner of its own, is in the
    other half — the non-current assets after "Total current assets", the long-term liabilities
    after "Total current liabilities"; on an IFRS face, which prints the non-current half first,
    the current half after it — unless that half was already printed above it in the block. Where
    there is no other half (equity), or it has been printed, or a grand total ("Total assets",
    "NET CURRENT ASSETS", 资产总计, `face_context._GRAND_TOTAL`) ends the section, the row is
    matched in no section, as the request text shows it: those rows are the statement's own totals,
    whose lines no banner scopes.

    WHAT IT CANNOT REACH. A row the reader gave no recognised banner keeps none (a balance sheet's
    continuation page — the cash flow carries those, the balance sheet does not), and a banner
    `block_context` still holds open is the row's section, as before. An HKEX, CAS or Ind AS face
    opens every section with its own banner, so there what this changes is its grand and net totals
    — "NET CURRENT ASSETS" and "TOTAL ASSETS LESS CURRENT LIABILITIES" after "Total current
    liabilities", "Net assets", 资产总计 / 负债合计 under the non-current banner, "TOTAL ASSETS" and
    "TOTAL EQUITY AND LIABILITIES" on a Schedule III face — the rows after an owners' equity total
    under a banner naming the owners' share (PetroChina's "NON-CONTROLLING INTERESTS" and "TOTAL
    EQUITY" under "EQUITY ATTRIBUTABLE TO OWNERS OF THE COMPANY:"), matched in no section, and a
    row printed after a current section's total where the reader missed the non-current banner.
    Measured on the statement pages of the five reference filings, the other five HKEX filings, two
    more CAS filings and both Ind AS filings, every row it reaches in the statement set the
    template reads binds the line it bound. (PetroChina's CAS sheet, which the HK template does
    not read, prints its equity rows after "Total liabilities" under the carried non-current
    banner; read, 'Undistributed profits' would bind retained earnings there, which the stale
    banner refused.)

    A row in several blocks (a Group and a Company column) is moved only if every block it is in
    gives it the same section.
    """
    from app.services.face_context import (
        _blocks_context,
        _blocks_past_total,
        _face_blocks,
    )

    blocks, _ = _face_blocks(doc, want={"balance_sheet"})
    if not blocks:
        return {}
    under_of = _blocks_context(doc, blocks)
    past_of = _blocks_past_total(doc, blocks)
    answers: dict[int, set] = {}
    for key, members in blocks.items():
        read: set[str] = set()
        for _page, row, _figures, _unit in sorted(members, key=lambda m: m[0]):
            own = section_of_banner(row.section_hint or "")
            answer = row.section_hint
            if own is not None:
                past = past_of.get((key, id(row)))
                under = under_of.get((key, id(row)), ("", ""))[0]
                if past is not None:
                    half = _OTHER_HALF.get(section_of_banner(past) or "")
                    answer = half[1] if half is not None and half[0] not in read else None
                elif not under:
                    answer = None
                read.add(own)
            answers.setdefault(id(row), set()).add(answer)
    hints = {id(r): r.section_hint for r in (getattr(doc, "line_items", None) or ())}
    return {rid: next(iter(got)) for rid, got in answers.items()
            if len(got) == 1 and next(iter(got)) != hints.get(rid)}


# ── A BALANCE-SHEET SECTION IS CLOSED BY ITS PRINTED TOTAL ─────────────────────────────────
#
# Many IFRS balance sheets print no banner over a section, only its total under it: "ASSETS" /
# "EQUITY AND LIABILITIES" umbrellas and then 'Total non-current liabilities' (CEZ 2025 p.228,
# Ahold Delhaize 2025, Equinor 2025 p.80), or a total captioned by nothing but the section's name
# printed BELOW its rows ('Non-current assets 24,486', OMV 2025; LVMH 2025; Petrobras 2025; OMV
# Petrom 2025; Sasol 2026). With no banner in force, a caption that two sections share ('Trade
# payables', 'Provisions', 'Lease liabilities') was decided by declaration order — usually the
# non-current line — and a section-name caption read as a heading put every row after it in the
# section above.
#
# The rule: a printed section total closes the rows printed since the previous boundary. Each of
# those rows that has no banner of its own — or only a banner whose section already closed above
# it (stale) — is read in the closed section. A row whose caption is exactly a section's name is
# that section's total when its figures are the sum of those rows, in every column both print and
# at least one; it is then asked for by the total's own name ("Total" + the caption).
_BS_SECTION_TOTALS = {
    "bs_nca__total_non_current_assets": "non_current_assets",
    "bs_ca__total_current_assets": "current_assets",
    "bs_equity__total_equity_and_reserves": "equity",
    "bs_ncl__total_non_current_liabilities": "non_current_liabilities",
    "bs_cl__total_current_liabilities": "current_liabilities",
}
_BS_SECTION_LABEL = {
    "non_current_assets": "Non-current assets", "current_assets": "Current assets",
    "equity": "Equity", "non_current_liabilities": "Non-current liabilities",
    "current_liabilities": "Current liabilities",
}
POSITION_SECTION_FLAG = "section_from_its_printed_total"
AFTER_THE_STATEMENT_FLAG = "activity_total_printed_after_the_statement"
SUM_OF_TOTALS_FLAG = "prints_the_sum_of_two_section_totals"
#: A balance-sheet row printed after the equity's own total and above the next section's banner,
#: which the face's totals leave out (`balance_sheet_sections_by_position`): it binds no line.
OUTSIDE_THE_SECTIONS_FLAG = "printed_outside_every_section"
NAMED_SECTION_TOTAL_FLAG = "section_name_caption_is_its_total"


def _bs_slot_figures(li) -> dict[tuple[str, str], Decimal]:
    out: dict[tuple[str, str], Decimal] = {}
    for ev in (li.values or {}).values():
        if ev.value is None or getattr(ev, "column_index", None) is not None:
            continue
        out[(str(getattr(ev.basis, "value", ev.basis)), str(ev.period_label or ""))] = \
            Decimal(str(ev.value))
    return out


def _bs_sums_to(total, rows) -> bool:
    want = _bs_slot_figures(total)
    got: dict = {}
    for li in rows:
        for slot, fig in _bs_slot_figures(li).items():
            got[slot] = got.get(slot, Decimal(0)) + fig
    common = set(want) & set(got)
    if not common:
        return False
    return all(abs(want[s] - got[s]) <= max(Decimal("1.5"), abs(want[s]) * Decimal("0.0005"))
               for s in common)


# …AND THE SAME FOR A CASH FLOW STATEMENT, whose sections are its three activities. A statement
# that prints no activity headings (Equinor 2025 p.82, OMV Petrom 2025 p.217, Eni 2025) is closed
# by its activity totals, and a total captioned by nothing but the activity's heading ('Cash flow
# from operating activities', OMV 2025, Jeronimo Martins 2025, OMV Petrom 2025, CNQ 2025) is that
# activity's total when it is printed after the activity's rows and the block prints no other
# total of the activity (China SCE 2024 p.108 captions a pre-working-capital subtotal with the
# operating heading, and prints the real total below it: that one closes the block).
_CF_SECTION_TOTALS = {
    "cf_oper_indirect__cash_flows_oper_activ_indirect": "cash_flow_from_operating_activities",
    "cf_oper_direct__cash_flows_oper_activ_direct": "cash_flow_from_operating_activities",
    "cf_investing__cash_flows_from_invest_activities": "cash_flow_from_investing_activities",
    "cf_financing__cash_flows_from_finance_activities": "cash_flow_from_financing_activities",
}
_CF_SECTION_LABEL = {
    "cash_flow_from_operating_activities": "Cash flows from operating activities",
    "cash_flow_from_investing_activities": "Cash flows from investing activities",
    "cash_flow_from_financing_activities": "Cash flows from financing activities",
}
_CF_TOTAL_OF = {
    "cash_flow_from_operating_activities": "cf_oper_indirect__cash_flows_oper_activ_indirect",
    "cash_flow_from_investing_activities": "cf_investing__cash_flows_from_invest_activities",
    "cash_flow_from_financing_activities": "cf_financing__cash_flows_from_finance_activities",
}
def section_totals(matcher) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """``(balance-sheet totals, cash-flow totals, cash-flow total of each activity)`` for the ACTIVE
    line-item set: ``{total key: section}``, ``{total key: activity}``, ``{activity: total key}``.

    The keys above (`_BS_SECTION_TOTALS`, `_CF_SECTION_TOTALS`) are the Hong Kong set's. Another set
    names its section totals its own way: the Ind AS and US GAAP 'Total equity' is
    bs_equity__total_equity, ICON's is bs_icon__net_worth and its non-current liabilities total
    bs_icon__total_term_liabilities. With only the Hong Kong keys, a printed 'Total Equity' closed no
    block on Ind AS and Mukand 2024-25's equity rows were read in the non-current liabilities under
    it (cons. non-current liabilities 1,125.04 against 174.42 printed). Each section's total is
    the key the set itself binds to the total's own name ("Total" and the section's name, or "Net
    cash flows from …"), under that section's gate: the Hong Kong set answers with the keys above,
    so it reads exactly as before. A Hong Kong key the set also carries (the direct-method
    operating total) is kept. Cached on the matcher.
    """
    got = getattr(matcher, "_section_totals_cache", None)
    if got is not None:
        return got
    keys = {m.canonical_key for m in getattr(getattr(matcher, "ontology", None), "mappings", ()) or ()}
    bs = {k: v for k, v in _BS_SECTION_TOTALS.items() if k in keys}
    cf = {k: v for k, v in _CF_SECTION_TOTALS.items() if k in keys}
    cf_of = {v: k for v, k in _CF_TOTAL_OF.items() if k in keys}
    for section, label in _BS_SECTION_LABEL.items():
        res = matcher.match(f"Total {label}", statement="balance_sheet", section=label)
        if res is not None and res.canonical_key and section not in bs.values():
            bs[res.canonical_key] = section
    for activity, label in _CF_SECTION_LABEL.items():
        res = matcher.match(label.replace("Cash flows from", "Net cash flows from"),
                            statement="cash_flow", section=label)
        if res is not None and res.canonical_key and activity not in cf.values():
            cf[res.canonical_key] = activity
            cf_of.setdefault(activity, res.canonical_key)
    got = (bs, cf, cf_of)
    try:
        matcher._section_totals_cache = got
    except Exception:                       # a matcher that takes no attribute: ask again next time
        pass
    return got


_CF_HEADING_CAPTION = re.compile(
    r"(?i)^\W*cash\s+flows?\s+(?:from|used\s+in|from\s*/\s*\(?used\s+in\)?)\s+(?:the\s+)?"
    r"(operating|investing|investment|financing)\s+activities\W*$")
_CF_WORD = {"operating": "cash_flow_from_operating_activities",
            "investing": "cash_flow_from_investing_activities",
            "investment": "cash_flow_from_investing_activities",
            "financing": "cash_flow_from_financing_activities"}


_TOTAL_WORD = re.compile(r"^\W*total\s+", re.IGNORECASE)


def _ends_the_cash_flow(caption: str, statement_total) -> bool:
    """Whether ``caption`` is one of the cash flow's bottom lines (net change, opening or closing
    cash, the exchange effect on cash). An ADJUSTMENT for exchange inside the operating section is
    not: Asian Paints 2025-26 (p.234) prints 'Effect of exchange rates on translation of operating
    cashflows' 56.93 among its operating adjustments, and read as the exchange effect on cash it
    ended the statement there, so its three activity totals were taken for a later table's."""
    return bool(statement_total["cash_flow"].search(caption)) \
        and not re.search(r"(?i)\boperating\b", caption)


def _without_subtotals(rows: list) -> list:
    """The rows less any that print the sum of a run of two or more rows directly above them — a
    group's subtotal inside the section ('Long-term receivables' 141,830 over the eight rows of the
    group, Petrobras 2025 p.3), which a sum of the section would otherwise count twice."""
    out: list = []
    for i, li in enumerate(rows):
        figs = _bs_slot_figures(li)
        is_sub = False
        if figs and i >= 2:
            run: dict = {}
            for j in range(i - 1, -1, -1):
                for slot, v in _bs_slot_figures(rows[j]).items():
                    run[slot] = run.get(slot, Decimal(0)) + v
                common = set(run) & set(figs)
                if i - j >= 2 and common and all(abs(run[k] - figs[k]) <= Decimal("1.5") for k in common):
                    is_sub = True
                    break
        if not is_sub:
            out.append(li)
    return out


def _years_only(li) -> bool:
    figs = _bs_slot_figures(li)
    return bool(figs) and all(v == v.to_integral_value() and 1990 <= v <= 2100 for v in figs.values())


def balance_sheet_sections_by_position(doc, matcher, statement_of) -> tuple[dict, dict]:
    """``({id(row): section label}, {id(row): total key})`` — see the two comments above. The
    first is the section each banner-less (or stale-bannered) balance-sheet or cash-flow row is read
    in; the second the section-name-captioned rows proved to be their section's total."""
    from app.services.face_context import _GRAND_TOTAL, _STATEMENT_TOTAL, _face_blocks
    from app.services.mapping import section_of_banner, section_of_banner_only

    where: dict[int, set] = {}
    named: dict[int, str] = {}
    bs_totals, cf_totals, cf_total_of = section_totals(matcher)
    for statement in ("balance_sheet", "cash_flow"):
        blocks, _ = _face_blocks(doc, want={statement})
        totals = bs_totals if statement == "balance_sheet" else cf_totals
        labels = _BS_SECTION_LABEL if statement == "balance_sheet" else _CF_SECTION_LABEL
        for (_st, _entity, part, _set), members in blocks.items():
            if part:
                continue                      # a cash-flow supplement is no part of the face
            ordered = [row for _p, row, _f, _u in sorted(members, key=lambda m: m[0])]
            exact: dict[int, str] = {}
            for row in ordered:
                if row.values:
                    res = matcher.match(row.source_label or "", statement=statement, section=None)
                    if res is not None and res.canonical_key in totals:
                        exact[id(row)] = totals[res.canonical_key]
            printed = set(exact.values())
            # A FACE THAT PRINTS EACH SECTION'S TOTAL ABOVE ITS ROWS is not closed by its totals: the
            # total opens its block. MEASURED on Turk Telekom 2025 (p.2): 'Total current assets'
            # 115,153,435 is the first figured row of the balance sheet and 'Total non-current
            # assets' 311,505,169 is printed above the non-current rows, so reading the totals as
            # closing put cash, receivables and inventories (the current block) in the non-current
            # assets. Where the first figured row of a block is one of its section totals the block
            # is left to its banners, as before this rule.
            first_figured = next((r for r in ordered if _bs_slot_figures(r) and not _years_only(r)),
                                 None)
            if first_figured is not None and id(first_figured) in exact:
                # fix-all r4 lane D — …BUT EACH TOTAL OPENS ITS SECTION. Turk Telekom prints no
                # banner over its liabilities, only 'Total current liabilities' and then its rows,
                # 'Total non-current liabilities' and then its rows: with no section in force,
                # '- Lease liabilities' 36,896 / 2,613,540 and 'Employee benefit obligations'
                # 2,040,102 printed under the current total took the non-current lines their
                # captions name first, and 4,690,538 moved from current to non-current
                # liabilities. A row with no banner of its own, below a section's total and above
                # the next total or grand total, is read in that section.
                if statement == "balance_sheet":
                    current = None
                    for row in ordered:
                        caption = (row.source_label or "").strip()
                        if id(row) in exact:
                            current = exact[id(row)]
                            continue
                        if _GRAND_TOTAL.search(caption) or _years_only(row):
                            current = None
                            continue
                        if (current is not None and row.values
                                and section_of_banner(row.section_hint or "") is None):
                            where.setdefault(id(row), set()).add(labels[current])
                continue
            closed: set[str] = set()
            open_rows: list = []
            last_totals: list = []
            ended = False
            for row in ordered:
                caption = (row.source_label or "").strip()
                # A CASH FLOW'S SECTIONS END AT ITS BOTTOM LINES (the net change, the opening and
                # closing cash, the exchange effect): rows after them — a free-cash-flow table that
                # repeats 'Net cash from operating activities' (LVMH 2025 p.342) — are in no activity.
                if statement == "cash_flow" and (ended or _ends_the_cash_flow(caption,
                                                                         _STATEMENT_TOTAL)):
                    if ended and id(row) in exact:
                        # …and an activity total printed again there is the table's, not the
                        # statement's: it binds no line (`AFTER_THE_STATEMENT_FLAG`).
                        named[id(row)] = AFTER_THE_STATEMENT_FLAG
                    ended = True
                    continue
                # A COLUMN-HEADING LINE READ AS FIGURES ("(EUR millions) Notes 2025 2024") is no row
                # of any section; given one, the residual would sweep the years.
                if _years_only(row):
                    continue
                total_of = exact.get(id(row))
                figured = [li for li in open_rows if _bs_slot_figures(li)]
                if total_of is None and row.values and len(figured) >= 2:
                    if statement == "balance_sheet":
                        # The section's name alone, or "Total" and its name where the active set
                        # binds no line to that total (`section_totals`).
                        tok = section_of_banner_only(_TOTAL_WORD.sub("", caption.rstrip(":：")))
                        if tok in labels and tok not in printed and _bs_sums_to(
                                row, _without_subtotals(
                                    [li for li in figured if getattr(li, "parent_id", None) is None])):
                            total_of = tok
                            # It closes its section whether or not the active set has a line for
                            # that total: ICON has none for the non-current assets, and Mukand
                            # 2024-25's 'Total Non-Current Assets' 835.35 (sheet 177), left
                            # unclosed, put every row above it in the current assets that 'Total
                            # Current Assets' closes (PPE 536.74 read as an other current asset).
                            key = next((k for k, v in totals.items() if v == tok), None)
                            if key is not None:
                                named[id(row)] = key
                    else:
                        m = _CF_HEADING_CAPTION.match(caption)
                        tok = _CF_WORD[m.group(1).lower()] if m else None
                        if (tok is not None and tok not in printed and tok not in closed
                                and tok in cf_total_of):
                            total_of = tok
                            named[id(row)] = cf_total_of[tok]
                if total_of is None:
                    # A GRAND TOTAL ("Total assets", "Net current assets") ENDS THE BLOCK and closes
                    # no section: the rows above it are not the next section total's. So does a row
                    # that prints the sum of the two section totals before it, whatever it is
                    # captioned ('Current and non-current liabilities' 805,802 = 198,368 +
                    # 607,434, Petrobras 2025 p.3).
                    if statement == "balance_sheet" and _GRAND_TOTAL.search(caption):
                        open_rows = []
                    elif (statement == "balance_sheet" and len(last_totals) >= 2 and not open_rows
                            and _bs_sums_to(row, last_totals[-2:])):
                        # …and the residual is told so: it is no row of either section.
                        named[id(row)] = SUM_OF_TOTALS_FLAG
                        open_rows = []
                    elif row.values:
                        open_rows.append(row)
                    continue
                # ROWS PRINTED ABOVE THE SECTION'S OWN BANNER are not its rows. A 10-K that prints
                # no total of its long-term liabilities ('Long-term debt', 'Asset retirement
                # obligations' under the current liabilities' total, then 'Equity:' and 'Total
                # equity') left them open, and once the active set's own 'Total equity' closed the
                # equity block (US GAAP and Ind AS now do) they were read as equity. A row still
                # carrying an earlier closed section's banner, above the first row the section's
                # own banner heads, keeps its place for the residual to decide.
                # …BUT NOT IN THE SECTION ITS STALE BANNER NAMES WHEN THAT SECTION HAS NO OTHER
                # HALF. A liabilities banner past its own total is still right about the side, and
                # the mapper reads the row in the other half (`_balance_sheet_past_total`); a row
                # printed after the equity's own total is in no part of the equity. Nokia 2025's
                # parent company (sheet 266) prints 'Total equity 17,269', then 'Provisions 30' as a
                # block of its own, then the 'Non-current liabilities' banner, and its printed
                # totals of equity and of liabilities both leave the 30 out: read under the stale
                # equity banner it was swept into the equity (17,300 against 17,269); closed into
                # the non-current liabilities (the reading before this guard) those were 30 over.
                # Read in no section it took the non-current provisions line by its caption; it
                # binds no line (`OUTSIDE_THE_SECTIONS_FLAG`) and is left for review.
                owns = [section_of_banner(li.section_hint or "") for li in open_rows]
                opened_at = next((i for i, own in enumerate(owns) if own == total_of), None)
                for i, li in enumerate(open_rows):
                    li_own = owns[i]
                    if (opened_at is not None and i < opened_at and li_own is not None
                            and li_own in closed and li_own != total_of):
                        if statement == "balance_sheet" and li_own == "equity":
                            where.setdefault(id(li), set()).add("")
                            named[id(li)] = OUTSIDE_THE_SECTIONS_FLAG
                        continue
                    # fix-all S5 (S5-04): ON A CASH FLOW A BANNER NAMING NO CASH-FLOW SECTION SETS
                    # NONE. Repsol 2025 (sheet 17) prints no activity banners, only totals, and its
                    # figure-printing sub-heading 'Proceeds from and (payments for) equity
                    # instruments:' 26 / (850) was carried down as an EQUITY banner: 'Dividends paid
                    # to non-controlling interests' (257) / (337) was then refused its financing
                    # line, and net cash from financing came out -581 / -2,154 against -864 /
                    # -1,641 printed. Those rows take the activity whose printed total closes them.
                    if statement == "cash_flow" and li_own is not None and li_own not in labels:
                        li_own = None
                    # A banner that already names this section stands: nothing to record.
                    if li_own is None or (li_own in closed and li_own != total_of):
                        where.setdefault(id(li), set()).add(labels[total_of])
                closed.add(total_of)
                last_totals.append(row)
                open_rows = []
    return ({rid: next(iter(s)) for rid, s in where.items() if len(s) == 1}, named)


# ── A SEPARATE STATEMENT OF COMPREHENSIVE INCOME IS THE OCI SECTION ─────────────────────────
#
# IFRS lets a filer print the statement of comprehensive income on its own: it opens by restating
# the profit for the year and then prints only other comprehensive income down to the total
# comprehensive income. Many print no "Other comprehensive income" banner over its items (Equinor
# 2025 p.79, Nestle 2025 p.7, LATAM 2025 p.7, OMV Petrom 2025 p.215, Petrobras 2025 p.5, Lucky
# Cement 2026 p.290 "Other comprehensive (loss) / income:"), and the page title "...statement of
# comprehensive income" was read as the comprehensive-income ATTRIBUTION banner ('comprehensive').
# The items were matched as profit-and-loss rows and swept into Other Operating Expenses.
#
# The rule: on a page whose title is a statement OF comprehensive income (not of profit or loss and
# comprehensive income), and on the part of a page below such a title (Siemens 2025 p.43), the rows
# after the restated profit and before the total comprehensive income are read in the OCI section,
# unless their own banner already names a section other than the income statement's.
_SEPARATE_OCI_TITLE = re.compile(r"(?i)\bcomprehensive\s+(?:income|loss)")
_COMBINED_TITLE = re.compile(
    r"(?i)profit\s+(?:or|and)\s+loss|\boperations\b|\bearnings\b|\bincome\s+and\s+(?:other\s+)?"
    r"comprehensive|statements?\s+of\s+(?:consolidated\s+)?income\b(?!\s+and)|损益|利润|利潤")
_TCI_CAPTION = re.compile(r"(?i)^\W*(?:total\s+)?comprehensive\s+(?:income|loss|\(loss\))")
OCI_STATEMENT_FLAG = "read_in_the_oci_statement"


def _row_y(li) -> float | None:
    for ev in (li.values or {}).values():
        box = getattr(getattr(ev, "provenance", None), "bbox", None)
        if box is not None:
            return float(getattr(box, "y0", 0.0))
    return None


def separate_oci_statement_rows(doc, matcher) -> set[int]:
    """``{id(row)}`` read in the OCI section — see the comment above."""
    from app.services.mapping import section_of_banner

    out: set[int] = set()
    by_page: dict[int, list] = {}
    for li in doc.line_items:
        if li.printed_in is PrintedIn.FACE and li.values:
            pg = _page_of(li)
            if pg is not None:
                by_page.setdefault(pg, []).append(li)
    for page in doc.pages or ():
        if str(getattr(page, "statement", "") or "") not in ("profit_and_loss", "comprehensive_income"):
            continue
        ev = getattr(page, "evidence", None) or {}
        title = str(ev.get("matched_title") or "")
        closing = str(ev.get("closing_title") or "")
        below = None
        if title and _SEPARATE_OCI_TITLE.search(title) and not _COMBINED_TITLE.search(title):
            below = -1.0
        elif closing and _SEPARATE_OCI_TITLE.search(closing) and not _COMBINED_TITLE.search(closing) \
                and ev.get("closing_title_y") is not None:
            below = float(ev["closing_title_y"])
        if below is None:
            continue
        rows = sorted(by_page.get(page.index, []), key=lambda r: getattr(r, "ordinal", 0))
        rows = [r for r in rows if (_row_y(r) or 0.0) > below]
        opened = False
        for li in rows:
            caption = li.source_label or ""
            if _TCI_CAPTION.search(caption):
                break
            if not opened:
                res = matcher.match(caption, statement="profit_and_loss", section=None)
                if res is not None and res.canonical_key in (_CLOSING_TOTAL, "is_pl__profit_for_the_year"):
                    opened = True
                    # THE RESTATED PROFIT IS THE OCI SECTION'S OWN OPENING LINE where the template
                    # gives it one: a US GAAP statement of comprehensive income opens on "Net
                    # income", which is `is_oci__net_income` there and never the statement of
                    # operations' line, or the profit is filed twice and comprehensive income
                    # (net income plus OCI by its formula) lacks it. Read in the OCI section only
                    # when the caption matches a line of that section there; a template with no
                    # such line (the HK set) keeps the row where it was.
                    oci = matcher.match(caption, statement="profit_and_loss",
                                        section="Other comprehensive income")
                    if (oci is not None and oci.canonical_key
                            and oci.canonical_key.startswith("is_oci__")
                            and oci.canonical_key not in (_CLOSING_TOTAL,
                                                          "is_pl__profit_for_the_year")):
                        out.add(id(li))
                continue
            own = section_of_banner(li.section_hint or "")
            if own in (None, "income_and_expenses", "total_comprehensive_income_attributable_to",
                       "income", "expenses"):
                out.add(id(li))
    return out


def bind_section_total(li, res, matcher, *, block_totals, named, reader_flag, statement,
                       section):
    """``(res, outcome)``: the match a row keeps once the two proofs that a caption naming only its
    SECTION is that section's printed TOTAL have been tried. ``outcome`` is "block", "reader",
    "position", "refused" or None (nothing changed).

    One function for both proofs, in this order:

    1. A BLOCK OF THE SECTION IS NOT ITS TOTAL (`sub_block_subtotals`, Mauritius), whatever its
       borrowed caption matches. The caption is the section's banner, and a banner that is itself
       an alias of the section's total ("OTHER COMPREHENSIVE INCOME") bound the block to that total
       directly. MEASURED on Far East Horizon 2024 (p173): the cash-flow-hedge block 674,974 /
       216,597 sat on Total Other Comprehensive Income beside the printed total 641,328 / 136,036,
       and the two added up. This refusal comes first and nothing below overrides it.
    2. THE READER'S PROOF (`row_reconstruct.FACE_SECTION_TOTAL_FLAG`): a bare line the reader proved
       is the sum of the rows under the banner in force carries the banner as its caption.
    3. A ROW PRINTED AFTER THE CASH FLOW'S BOTTOM LINES, or one that prints the SUM OF THE TWO
       SECTION TOTALS before it (`balance_sheet_sections_by_position`), is no section's total: the
       first binds nothing, the second keeps only what it matched so far.
    4. THE PROOF BY POSITION (`balance_sheet_sections_by_position`, lane C1): a caption that is only
       the section's name, printed after its rows, whose figures are their sum (a balance sheet), or
       that is the activity's heading with no other total of the activity in the block (a cash flow).

    Either proof asks for the row by the total's OWN name ("Total" and the banner, or the banner and
    合计), under the same statement and section gates, so it binds only the subtotal the rulebook
    declares for that section. No alias is added: the caption stays a banner wherever neither proof
    holds. Only a row its own caption matched nothing for is asked.
    """
    if named.get(id(li)) == OUTSIDE_THE_SECTIONS_FLAG:
        li.confidence.flags.append(OUTSIDE_THE_SECTIONS_FLAG)
        return None, "refused"
    if li.id in block_totals:
        if named.get(id(li)) in (AFTER_THE_STATEMENT_FLAG, SUM_OF_TOTALS_FLAG):
            li.confidence.flags.append(named[id(li)])
        return None, "block"
    outcome = None
    if ((res is None or not res.canonical_key)
            and reader_flag in li.confidence.flags and li.source_label):
        banner_text = li.source_label.strip().rstrip(":：")
        asked = (f"{banner_text}合计" if re.search(r"[㐀-鿿]", banner_text)
                 else f"Total {banner_text}")
        alt = matcher.match(asked, statement=statement, section=section)
        if alt is not None and alt.canonical_key:
            li.confidence.flags.append(f"bound_as_section_total:{alt.canonical_key}")
            res, outcome = alt, "reader"
    if named.get(id(li)) in (AFTER_THE_STATEMENT_FLAG, SUM_OF_TOTALS_FLAG):
        li.confidence.flags.append(named[id(li)])
        if named[id(li)] == AFTER_THE_STATEMENT_FLAG or res is None or not res.canonical_key:
            return None, "refused"
        return res, outcome
    if res is not None and res.canonical_key:
        return res, outcome
    total_key = named.get(id(li))
    bs_totals, cf_totals, _cf_of = section_totals(matcher)
    if total_key is not None and (total_key in bs_totals or total_key in cf_totals):
        if total_key in bs_totals:
            label = _BS_SECTION_LABEL[bs_totals[total_key]]
            alt = matcher.match(f"Total {label}", statement="balance_sheet", section=label)
        else:
            label = _CF_SECTION_LABEL[cf_totals[total_key]]
            alt = matcher.match(label.replace("Cash flows from", "Net cash flows from"),
                                statement="cash_flow", section=label)
        if alt is not None and alt.canonical_key == total_key:
            li.confidence.flags.append(f"{NAMED_SECTION_TOTAL_FLAG}:{total_key}")
            return alt, "position"
    return res, None


def _columns_of(li) -> set[tuple[str, str]]:
    """The (basis, period) columns one row carries."""
    return {(ev.basis.value, ev.period_label or "") for ev in li.values.values()}


# ── The cash roll-forward block ─────────────────────────────────────────────────────────────
#
# A CASH FLOW STATEMENT CAN CLOSE ON A BLOCK OF ITS OWN instead of on captioned opening and closing
# lines:
#
#     Movement in cash and cash equivalents
#     At July 1,                         (41,918)   (14,015)
#     Increase/(decrease)                  12,091    (27,903)
#     At June 30,                        (29,827)   (41,918)
#
# The two balances are captioned by nothing but a date, so no alias can name them, and the rows
# were swept into the financing residual beside the year's change. MEASURED on Moroil 2025 (p69):
# net cash used in financing activities showed (161,552) / (190,488) against the (131,725) /
# (148,570) printed, opening cash was missing and closing cash showed (234,875) against (29,827).
# Phoenix Beverages 2025 (p131) prints the same block ("At 1 July" / "(Decrease)/increase" /
# "Effect of foreign exchange rate changes" / "At 30 June"), and Gamma Civic 2024 (p94) captions
# the two balances "CASH AND CASH EQUIVALENTS AT / 1 JANUARY" and "... AT / 31 DECEMBER", which no
# alias names either.
#
# The balances are bound only where the block's own arithmetic proves them: the first dated row,
# plus the year's change (the bare "Increase/(decrease)" or the statement's "Net increase/(decrease)
# in cash and cash equivalents"), plus any exchange effect printed in the block, equals the last
# dated row, in every column that prints all three and in at least one.
ROLL_FORWARD_FLAG = "bound_as_cash_roll_forward"
_MOVEMENT_IN_CASH = re.compile(
    r"^\W*(?:(?:analysis\s+of\s+(?:the\s+)?)?(?:movements?|changes?)\s+in\s+)?cash\s+and\s+cash"
    r"\s+equivalents\b[\s:：]*", re.IGNORECASE)
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_BARE_DATE_CAPTION = re.compile(
    rf"^\W*(?:balance\s+)?(?:at|as\s+at|as\s+of|on)\s+"
    rf"(?:\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH}|{_MONTH}(?:\s+\d{{1,2}}(?:st|nd|rd|th)?)?)"
    rf"(?:\s*,?\s*(?:19|20)\d{{2}})?\s*,?\s*"
    rf"(?:\(?(?:note\s*)?\d{{1,3}}(?:\s*\([a-z0-9]{{1,4}}\))*\)?)?"
    # …or a footnote letter under the statement: Lux Island Resorts 2025 closes its cash flow on
    # "Cash and cash equivalents at 30 June (a)" (p127), and the block went unproved.
    r"(?:\s*\((?:[a-z]|[ivx]{2,4})\))?\s*$", re.IGNORECASE)
_YEARS_CHANGE = re.compile(
    r"^\W*(?:net\s+)?\(?(?:increase|decrease)\)?\s*/\s*\(?(?:increase|decrease)\)?"
    r"(?:\s+in\s+cash\s+and\s+cash\s+equivalents)?(?:\s+for\s+the\s+(?:year|period))?\W*$",
    re.IGNORECASE)
_FX_EFFECT = re.compile(r"\b(?:foreign\s+)?exchange\b|\btranslation\b", re.IGNORECASE)


def _slot_figures(li) -> dict[tuple[str, str], Decimal]:
    out: dict[tuple[str, str], Decimal] = {}
    for ev in (li.values or {}).values():
        if ev.value is None or getattr(ev, "column_index", None) is not None:
            continue
        basis = getattr(ev.basis, "value", ev.basis)
        out[(str(basis), str(ev.period_label or ""))] = Decimal(str(ev.value))
    return out


def cash_roll_forward_rows(doc, statement_of) -> dict:
    """``{row id: the caption to ask for}`` — the opening and closing balances of each proved
    cash roll-forward block on a cash flow face (see the comment above)."""
    by_page: dict[int | None, list] = {}
    for li in doc.line_items:
        if li.canonical_key or li.printed_in is not PrintedIn.FACE or not li.values:
            continue
        if (statement_of(li) or "") != "cash_flow":
            continue
        by_page.setdefault(_page_of(li), []).append(li)
    out: dict = {}
    for page, rows in by_page.items():
        if page is None:
            continue
        rows.sort(key=lambda r: getattr(r, "ordinal", 0))
        dated = [li for li in rows
                 if _BARE_DATE_CAPTION.match(_MOVEMENT_IN_CASH.sub("", li.source_label or ""))]
        if len(dated) < 2:
            continue
        opening, closing = dated[0], dated[-1]
        inside = [li for li in rows
                  if getattr(opening, "ordinal", 0) < getattr(li, "ordinal", 0)
                  < getattr(closing, "ordinal", 0)]
        change = next((li for li in inside if _YEARS_CHANGE.match(li.source_label or "")), None)
        if change is None:
            change = next((li for li in reversed(rows)
                           if getattr(li, "ordinal", 0) < getattr(opening, "ordinal", 0)
                           and _YEARS_CHANGE.match(li.source_label or "")), None)
        if change is None:
            continue
        # The exchange effect is printed inside the block, or between the statement's own change
        # line and the block (Gamma Civic 2024, p94: "Net Foreign Exchange Differences" under
        # "NET (DECREASE)/INCREASE IN CASH AND CASH EQUIVALENTS", over the opening balance).
        start = min(getattr(change, "ordinal", 0), getattr(opening, "ordinal", 0))
        fx = [li for li in rows
              if start < getattr(li, "ordinal", 0) < getattr(closing, "ordinal", 0)
              and li is not change and li is not opening
              and _FX_EFFECT.search(li.source_label or "")]
        o, c, d = _slot_figures(opening), _slot_figures(closing), _slot_figures(change)
        fx_slots = [_slot_figures(li) for li in fx]
        proved = 0
        refuted = False
        for slot in set(o) & set(c) & set(d):
            total = o[slot] + d[slot] + sum((f.get(slot, Decimal(0)) for f in fx_slots), Decimal(0))
            if abs(total - c[slot]) <= Decimal("1.5"):
                proved += 1
            else:
                refuted = True
        if proved and not refuted:
            out[opening.id] = "Cash and cash equivalents at beginning of the year"
            out[closing.id] = "Cash and cash equivalents at end of the year"
    return out


# ── The foot of the cash flow statement ───────────────────────────────────────────────────────
#
# THE OPENING CASH, THE CLOSING CASH AND THE EXCHANGE EFFECT ARE PRINTED BELOW THE ACTIVITIES, in
# no activity's section, and a row there is read under whatever banner was last in force. MEASURED
# on the S2 runs: CNQ 2025 (p66) 'Cash and cash equivalents – beginning of year' was read under the
# investing banner and refused; Atlas Copco 2025 (p108) prints 'Cash and cash equivalents, Jan. 1'
# and 'Dec. 31' (the day is read as a figure column) and 'Exchange-rate difference in cash and cash
# equivalents'; BHP, LATAM, Jeronimo Martins, Delta, Eni, Nokia, Turk Telekom, Repsol, Bimbo, Press
# Metal and Sasol print their exchange effect in wordings no alias names ('Effect of currency
# translation differences', 'Decrease in translation adjustments', 'Translation differences',
# 'IMPACT OF MONETARY GAIN/LOSS ON CASH AND CASH EQUIVALENTS'). The closing cash is the formula
# opening + the three activities + the exchange effect, so each missed row left it short or empty.
#
# THE ARITHMETIC IS THE PROOF. Per basis, in every column that prints the opening, the closing and
# the three activity totals: opening + activities + the exchange rows = closing. Only then are the
# unbound rows bound — the opening and closing by their own caption (or the first and last dated
# cash row), the exchange rows (exchange, translation or currency words, or the IAS 29 monetary
# gain or loss on cash, printed after the financing total and before the closing cash) to the
# exchange-difference line, summed. Where no column prints the three totals, a change line printed
# above the exchange rows ("Net cash flow for the year") stands for them. The closing cash stays
# the formula's value; its printed row is the check.
CASH_FOOT_FLAG = "bound_in_cash_flow_foot"
ONE_TOTAL_FLAG = "one_total_per_printing"
_TCI_ROW = re.compile(r"^total\s+comprehensive\s+(?:income|loss|\(?loss\)?\s*/?\s*income)")
_BEG_CASH = "cf_financing__beg_of_period_cash_and_cash_equiv"
_END_CASH = "cf_financing__end_of_period_cash_and_cash_equiv"
_FX_CASH = "cf_financing__net_foreign_exchange_difference"
_CF_TOTALS = (("cf_oper_indirect__cash_flows_oper_activ_indirect",
               "cf_oper_direct__cash_flows_oper_activ_direct"),
              ("cf_investing__cash_flows_from_invest_activities",),
              ("cf_financing__cash_flows_from_finance_activities",))
_FOOT_FX_WORDS = re.compile(
    r"\b(?:exchange|translation|currenc(?:y|ies)|monetary\s+(?:gain|loss))", re.IGNORECASE)
_FOOT_DATED = re.compile(
    rf"^\W*cash\s+and\s+cash\s+equivalents\b[\s,:–—-]*(?:(?:at|as\s+at|as\s+of|on)\s+)?"
    rf"(?:\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH}|{_MONTH}(?:\s*\d{{1,2}}(?:st|nd|rd|th)?)?)"
    rf"(?:\s*,?\s*(?:19|20)\d{{2}})?\W*$", re.IGNORECASE)
_FOOT_CHANGE = re.compile(
    r"^\W*(?:net\s+)?(?:\(?(?:increase|decrease)\)?(?:\s*/?\s*\(?(?:increase|decrease)\)?)?"
    r"|changes?|cash\s+flow)\s+(?:in\s+cash\s+and\s+cash\s+equivalents\s*)?"
    r"(?:for\s+the\s+(?:year|period))?\W*$", re.IGNORECASE)


# The change line itself, before or after the exchange effect, is not an exchange row.
_FOOT_NOT_FX = re.compile(
    r"\bbefore\b|\b(?:increase|decrease)\b.{0,30}\bin\s+cash\b|^\W*net\s+(?:changes?|cash)\b",
    re.IGNORECASE)


def _doubled_slots(li) -> bool:
    """Whether a row carries two figures under one (basis, period) slot."""
    seen: set = set()
    for ev in (li.values or {}).values():
        if ev.value is None or getattr(ev, "column_index", None) is not None:
            continue
        slot = (str(getattr(ev.basis, "value", ev.basis)), str(ev.period_label or ""))
        if slot in seen:
            return True
        seen.add(slot)
    return False


def cash_flow_foot(doc, matcher, statement_of) -> dict:
    """``{row id: key}`` — the unbound rows of each cash flow foot the arithmetic proves (above)."""
    from app.services.statement_sets import SET_NOT_READ_FLAG

    rows = sorted((li for li in doc.line_items
                   if li.printed_in is PrintedIn.FACE and li.values
                   and (statement_of(li) or "") == "cash_flow"
                   and not any(str(f).startswith(SET_NOT_READ_FLAG) for f in li.confidence.flags)),
                  key=lambda li: getattr(li, "ordinal", 0))
    out: dict = {}
    for basis in sorted({b for li in rows for b in _bases_of(li)}):
        mine = [li for li in rows if basis in _bases_of(li)]

        def figures(li, basis=basis):
            return {p: v for (b, p), v in _slot_figures(li).items() if b == basis}

        totals = []
        for keys in _CF_TOTALS:
            bound = [li for li in mine if li.canonical_key in keys]
            totals.append(bound[0] if len({tuple(sorted(figures(li).items())) for li in bound}) == 1
                          else None)
        if totals[2] is None and totals[1] is None:
            continue
        after = getattr(totals[2] or totals[1], "ordinal", 0)

        def one(key, dated_index, mine=mine):
            bound = [li for li in mine if li.canonical_key == key]
            if bound:
                return (bound[0] if len(bound) == 1 else None), False
            named = []
            for li in mine:
                if li.canonical_key:
                    continue
                res = matcher.match(li.source_label or "", statement="cash_flow", section=None)
                if res is not None and res.canonical_key == key:
                    named.append(li)
            if len(named) == 1:
                return named[0], True
            dated = [li for li in mine if not li.canonical_key
                     and _FOOT_DATED.match(li.source_label or "")]
            if not named and len(dated) == 2:
                return dated[dated_index], True
            return None, False

        opening, open_new = one(_BEG_CASH, 0)
        closing, close_new = one(_END_CASH, 1)
        if opening is None or closing is None or opening is closing:
            continue
        stop = getattr(closing, "ordinal", 0)
        fx_bound = [li for li in mine if li.canonical_key == _FX_CASH]
        fx_new = [li for li in mine
                  if not li.canonical_key and li is not opening
                  and after < getattr(li, "ordinal", 0) < stop
                  and _FOOT_FX_WORDS.search(li.source_label or "")
                  and not _FOOT_NOT_FX.search(li.source_label or "")
                  # Only a row printed in the statement's own two years: a figure printed in a
                  # third, older column alone (YPF 2025, p15: (7) under 2023) is published as the
                  # current year's by a line that reads one figure.
                  and {p for (b, p) in _slot_figures(li) if b == basis} & {"current", "prior"}]
        # A ROW PRINTING TWO COLUMNS UNDER ONE PERIOD LABEL proves nothing: its slots collapse.
        # YPF 2025 (p15) prints three years with the oldest read as a second 'prior'; the exchange
        # row printed only in that column was proved there and added to the 2025 closing cash.
        if any(_doubled_slots(li) for li in [opening, closing, *totals, *fx_new, *fx_bound]
               if li is not None):
            continue
        o, c = figures(opening), figures(closing)
        acts = [figures(li) if li is not None else {} for li in totals]

        def ties(base: dict, extra: list, o=o, c=c, fx_bound=fx_bound,
                 figures=figures) -> tuple[bool, bool]:
            """(every column with all figures ties, the extra rows are non-nil in one)."""
            seen, moved = 0, False
            for period, close in c.items():
                if period not in o or period not in base:
                    continue
                add = sum((figures(li).get(period, Decimal(0)) for li in fx_bound + extra),
                          Decimal(0))
                total = o[period] + base[period] + add
                tol = max(Decimal("1.5"), abs(close) * Decimal("0.00002"))
                if abs(total - close) > tol:
                    return False, False
                seen += 1
                moved |= any(figures(li).get(period, Decimal(0)) != 0 for li in extra)
            return seen > 0, moved

        flows: dict = {}
        if all(acts):
            for period in set.intersection(*(set(a) for a in acts)):
                flows[period] = sum((a[period] for a in acts), Decimal(0))
        bases_to_try = [flows] if flows else []
        if not flows:
            for li in mine:
                if (not li.canonical_key or li.canonical_key.startswith("engine_")) \
                        and _FOOT_CHANGE.match(li.source_label or "") \
                        and getattr(li, "ordinal", 0) < stop:
                    bases_to_try.append(figures(li))
        bind: list = []
        for base in bases_to_try:
            ok, moved = ties(base, fx_new)
            if ok and fx_new and moved:
                bind = [(li, _FX_CASH) for li in fx_new]
                break
            ok, _moved = ties(base, [])
            if ok:
                break
        else:
            continue
        if open_new:
            bind.append((opening, _BEG_CASH))
        if close_new:
            bind.append((closing, _END_CASH))
        for li, key in bind:
            out[li.id] = key
    return out


def sub_block_subtotals(doc, flag: str) -> set:
    """The bare lines flagged as their section's total (``flag``) that only close a BLOCK of it.

    The reader proves a bare line is its section's total when it is the sum of the rows printed
    under the banner in force so far (`row_reconstruct._face_section_total`), and a section that
    prints its rows in blocks closes each block the same way. MEASURED on Lai Sun Garment 2024/25
    (page index 186): under "OTHER COMPREHENSIVE INCOME/(EXPENSE)" the block that may be reclassified
    closes on a bare 253,776 / (234,993), the block that will not on 14,288 / (151,668), and the
    section on "OTHER COMPREHENSIVE INCOME/(EXPENSE) FOR THE YEAR" 268,064 / (386,661). Bound as the
    section's total, the first block's line failed both OCI checks by the second block. A line is the
    section's total only if no later row of the same section on the page prints it plus the rows in
    between — that row is the total, and the line a block of it.
    """
    by_page: dict = {}
    for li in doc.line_items:
        if li.printed_in is PrintedIn.FACE and li.values:
            by_page.setdefault((_page_of(li), li.section_hint or ""), []).append(li)
    out: set = set()
    for (page, section), rows in by_page.items():
        if page is None or not section:
            continue
        rows.sort(key=lambda r: getattr(r, "ordinal", 0))
        for i, li in enumerate(rows):
            if flag not in li.confidence.flags:
                continue
            running = dict(_slot_figures(li))
            for later in rows[i + 1:]:
                figures = _slot_figures(later)
                common = set(figures) & set(running)
                if common and all(abs(figures[k] - running[k]) <= Decimal("1.5") for k in common):
                    out.add(li.id)
                    break
                for k, v in figures.items():
                    if k in running:
                        running[k] += v
    return out


def _totals_its_rows(total, rows) -> bool:
    """Whether ``total`` prints, in every slot it prints, the sum of ``rows`` — its components."""
    want = _slot_figures(total)
    got: dict = {}
    for li in rows:
        for slot, figure in _slot_figures(li).items():
            got[slot] = got.get(slot, Decimal(0)) + figure
    common = set(want) & set(got)
    return bool(common) and all(abs(want[k] - got[k]) <= Decimal("1.5") for k in common)


def _page_of(li) -> int | None:
    return next((ev.provenance.page_index for ev in li.values.values()
                 if ev.provenance is not None), None)



def _bases_of(li) -> set:
    """The bases (consolidated, standalone) a row carries a figure for."""
    return {str(getattr(ev.basis, "value", ev.basis)) for ev in (li.values or {}).values()
            if ev.value is not None or ev.value_raw is not None}


def _pairs_to_keep_apart(ontology) -> list[tuple[str, list[str], str]]:
    """(aggregate, components, why) for every containment the rulebook declares.

    Two declarations, one rule. ``is_gross_parent`` + ``children_if_decomposed`` states it on the
    concept; ``global_rules.mutually_exclusive_groups`` states it globally, and its ``rule`` text is
    the authoritative wording ("Populate the aggregate only when the face prints a single
    undifferentiated 'Reserves' line. If any component is printed, populate components and leave the
    aggregate null."). Both are read, because either one being ignored makes the other a lie.
    """
    out: list[tuple[str, list[str], str]] = []
    seen: set[tuple[str, tuple[str, ...]]] = set()
    for g in ontology.global_rules.mutually_exclusive_groups:
        if g.aggregate and g.components:
            out.append((g.aggregate, list(g.components), g.id or "mutually_exclusive_group"))
            seen.add((g.aggregate, tuple(g.components)))
    for m in ontology.mappings:
        if m.is_gross_parent and m.children_if_decomposed:
            if (m.canonical_key, tuple(m.children_if_decomposed)) in seen:
                continue
            out.append((m.canonical_key, list(m.children_if_decomposed), "is_gross_parent"))
    return out


# A DISCLOSURE'S OWN TOTAL ROW, which must never be counted as one of its components, is now
# answered by the row's ROLE — ``services.notes_extract.note_row_role`` decides it from the caption
# where the ``NoteItem`` is built, and this pass reads the verdict instead of re-deriving it.
#
# ``_DISCLOSURE_TOTAL`` used to live here, with a comment explaining that ``role`` could not answer
# the question because every ``NoteItem`` is built ``LineRole.LINE``. That was true of the row
# BUILDER rather than of the question, and the same regex was therefore needed by a second reader
# that did not have it: ``stages.reconcile``'s "a note's own subtotal isn't a detail" guard, which
# consequently never fired — a note's printed total was summed alongside the rows it totals, so on a
# real filing not one of 109 reconciliation entries graded ``tied`` and two false "does not tie"
# assertions reached the analyst. One definition, in the place that constructs the row, fixes both
# readers at once. The reasoning about WHY the test is an anchored prefix, and why it is not
# ``row_reconstruct._TOTAL_LABEL``, travelled with it.


def _summed_columns(sources: list) -> dict[tuple[str, str], tuple[Decimal, object]]:
    """(basis, period) -> (summed value, one contributing ExtractedValue to copy shape from).

    Summed because a disclosure routinely itemises finer than the template: "trade receivables --
    third parties" and "-- related parties" are two disclosed rows and one template concept. The
    kept ``ExtractedValue`` supplies the period, basis, unit context and provenance; only the number
    is replaced, so a summed figure still points at a printed row rather than at nothing.
    """
    out: dict[tuple[str, str], tuple[Decimal, object]] = {}
    for it in sources:
        for ev in it.values.values():
            if ev.value is None:
                continue
            col = (ev.basis.value, ev.period_label or "")
            prev = out.get(col)
            out[col] = ((prev[0] if prev else Decimal(0)) + Decimal(ev.value),
                        prev[1] if prev else ev)
    return out


def _orientation_accounting_for(parent, hits: dict, tol: Decimal) -> tuple[int, list[str]]:
    """Which sign orientation makes the disclosed components account for the aggregate.

    Returns ``(orientation, columns still not accounted for)``. The orientation is ``1`` when the
    components sum to the aggregate exactly as the note printed them and ``-1`` when their NEGATION
    does; the column list is empty only when ONE orientation accounts for EVERY column the aggregate
    carries a figure in. ``(0, ...)`` means neither did.

    This is the arithmetic support ``global_rules.parent_child_allocation`` asks for, and the only
    one of its four kinds this stage can test. A column the components are silent about is a
    failure, not a column to skip: publishing components for one period and nothing for the other
    leaves the other period's figure deleted from the statement.

    WHY A FLIP IS LEGITIMATE AT ALL, and why it is not a liberty taken with a reported number. A
    note is a schedule OF a charge and prints the charge as a positive amount. The face presents
    that same charge in the flow of the statement it sits in, which for a P&L expense means
    negative -- "Income tax expense (189,504)". Neither is wrong. What decides which orientation the
    template wants is THE TEMPLATE'S OWN ROLLUP: it makes profit for the year the SUM of profit
    before tax and the tax line, which only holds with the tax carried negative (on the filing this
    was measured against, -8,211,620 + -189,504 = -8,401,124, the printed figure). So the
    AGGREGATE'S PRINTED SIGN is the convention of record -- the arithmetic the template asserts is
    written against it -- and components published in the note's own orientation would break the
    very subtotal they were read in order to satisfy.

    ONE ORIENTATION FOR EVERY COLUMN, NEVER ONE PER COLUMN. Flipping per column would accept a
    disclosure whose components are right in one period and sign-wrong in the other, which is
    precisely the error this gate exists to catch. Requiring a single orientation keeps the flip a
    statement about PRESENTATION -- true of the whole disclosure or of none of it -- and leaves a
    real per-column sign error failing, as it should.

    A ONE-COLUMN FILING GETS LESS PROTECTION FROM THIS, unavoidably. With a single period there is
    nothing for the orientation to be consistent WITH, so components of the right magnitude and the
    wrong sign cannot be told from a presentation difference. What still corroborates them there is
    the magnitude itself, which is what the tolerance tests, and the same figures have to satisfy
    the section's rollup afterwards.
    """
    totals: dict[tuple[str, str], Decimal] = {}
    for sources in hits.values():
        for col, (value, _ev) in _summed_columns(sources).items():
            totals[col] = totals.get(col, Decimal(0)) + value

    def unaccounted(orientation: int) -> list[str]:
        out: list[str] = []
        for ev in parent.values.values():
            if ev.value is None:
                continue
            col = (ev.basis.value, ev.period_label or "")
            got = totals.get(col)
            if got is None or abs(Decimal(ev.value) - orientation * got) > tol:
                out.append(f"{col[0]}/{col[1]}")
        return out

    as_disclosed = unaccounted(1)
    if not as_disclosed:
        return 1, []
    if not unaccounted(-1):
        return -1, []
    # Neither orientation accounts for it. The failure reported is the AS-DISCLOSED one, because
    # that is the comparison an analyst can repeat against the printed note without first being
    # told that a flip was tried and also failed.
    return 0, as_disclosed


def _totals_the_split_would_move(doc: DocumentModel, template_def, nodes: dict, parent,
                                 aggregate: str, assignments: dict, orientation: int,
                                 tol: Decimal, *, drop_parent: bool
                                 ) -> list[tuple[str, str, float | None, float | None]]:
    """The template totals a split would change: ``(node, "basis/period", before, after)`` each.

    A SPLIT RE-PRESENTS A PRINTED FIGURE, so it may not change any total the template computes from
    it. The arithmetic gate above proves the components add up to the aggregate; it does not prove
    the TEMPLATE adds them up the same way. Measured on an Ind AS test filing (f4) once its notes
    were read on the face's basis: the inventories split filed stock-in-trade 13,224 under the
    inventories line, whose template node is a residual the HK template's total current assets
    counts alone, so raw materials 486 and finished goods 610 dropped out of every total above it —
    total assets 38,458 against a printed 39,554. And the finance-cost split left lease interest +24
    beside the interest-expense line the template reads as a deduction, moving net interest from
    -1,800 to -1,752.

    WHICH TOTALS ARE WATCHED: those above both the aggregate and every component (where the money
    is still meant to be counted), and those above the aggregate that the face prints as a line of
    its own — a printed total must still show what was printed. A node that is its own reported
    total less its components (`reported_total_key` naming itself) is not watched: it is the
    residual the split is meant to change.

    Read as `normalize` will read it later in the run: a `natural_negative` line carries -|v|
    unless its sign is already settled, and a split component of one is negated the same way when
    the split kept the note's orientation. Each node shows its computed figure where it is
    computable and its reported one otherwise, as the grid does.
    """
    if not nodes:
        return []
    from app.services.rollups import evaluate, withheld
    from app.stages.normalize import _natural_negative_keys

    negative = _natural_negative_keys(template_def or {})
    parents_of: dict[str, set[str]] = {}
    for key, node in nodes.items():
        for child in (node.get("rollup") or {}).get("children") or []:
            parents_of.setdefault(child, set()).add(key)

    def ancestors(key: str) -> set[str]:
        out, todo = set(), [key]
        while todo:
            for up in parents_of.get(todo.pop(), ()):
                if up not in out:
                    out.add(up)
                    todo.append(up)
        return out

    def residual_of_itself(key: str) -> bool:
        return (nodes[key].get("rollup") or {}).get("reported_total_key") == key

    # How many rollups above the aggregate each total sits, so the nearest one a split would move
    # is the one the log names first.
    distance: dict[str, int] = {aggregate: 0}
    frontier = [aggregate]
    while frontier:
        nxt = []
        for key in frontier:
            for up in parents_of.get(key, ()):
                if up not in distance:
                    distance[up] = distance[key] + 1
                    nxt.append(up)
        frontier = nxt

    above = ancestors(aggregate)
    common = set(above)
    for key in assignments:
        if key != aggregate:
            common &= ancestors(key)
    rows_by_key: dict[str, list] = {}
    for li in doc.line_items:
        if li.canonical_key:
            rows_by_key.setdefault(li.canonical_key, []).append(li)
    printed = {key for key, rows in rows_by_key.items()
               if any(li is not parent and li.printed_in == PrintedIn.FACE
                      and any(ev.value is not None for ev in li.values.values())
                      for li in rows)}
    watch = ({k for k in common if not residual_of_itself(k)}
             | {k for k in above if k in printed and not residual_of_itself(k)}) - {aggregate}
    if not watch:
        return []

    moved: list[tuple[str, str, float | None, float | None]] = []
    columns = sorted({(ev.basis.value, ev.period_label or "") for ev in parent.values.values()
                      if ev.value is not None})
    for basis, period in columns:
        extra: dict[str, Decimal] = {}
        for key, sources in assignments.items():
            summed = _summed_columns(sources).get((basis, period))
            if summed is not None:
                extra[key] = summed[0] * orientation

        def reported(key: str, after: bool) -> float | None:
            total: Decimal | None = None
            for li in rows_by_key.get(key, ()):
                if after and drop_parent and li is parent:
                    continue
                for ev in li.values.values():
                    if (ev.column_index is not None or ev.value is None
                            or ev.basis.value != basis or (ev.period_label or "") != period):
                        continue
                    value = Decimal(ev.value)
                    if key in negative and not ev.sign_normalised:
                        value = -abs(value)
                    total = value if total is None else total + value
            if after and key in extra:
                value = extra[key]
                if key in negative and orientation > 0:
                    value = -abs(value)
                total = value if total is None else total + value
            return None if total is None else float(total)

        before = evaluate(template_def, lambda k: reported(k, False))
        after = evaluate(template_def, lambda k: reported(k, True))
        for key in sorted(watch, key=lambda k: (distance.get(k, len(distance)), k)):
            was, now = before.get(key), after.get(key)
            # As the grid shows it: a line `rollups.withheld` publishes empty shows no figure.
            shown_before = (None if withheld(was) else was.value
                            if was is not None and was.computable else reported(key, False))
            shown_after = (None if withheld(now) else now.value
                           if now is not None and now.computable else reported(key, True))
            if ((shown_before is None) != (shown_after is None)
                    or (shown_before is not None
                        and abs(float(shown_before) - float(shown_after)) > float(tol))):
                moved.append((key, f"{basis}/{period}", shown_before, shown_after))
    return moved


def _same_section_decompositions(ontology) -> list[tuple[str, list[str], str]]:
    """(aggregate, children, section) for every declared containment whose children ALL sit in the
    aggregate's OWN section.

    THIS IS THE GATE, and it is the whole of the product rule: a combined caption may be split into
    its components when those components belong where the combined caption is printed, and may not
    when they do not. Splitting across sections would mean deciding how much of one printed amount
    falls on each side of a boundary the page never drew — the twelve-month cut between current and
    non-current borrowings is the standard case, and the maturity profile that would settle it lives
    in a note this stage is not reading as arithmetic.

    Measured on the shipped rulebook: five of the seven declared gross parents pass (prepayments and
    other receivables, cash and cash equivalents, other payables and accruals, reserves, share of
    profit of associates and JVs) and two do not — ``pl_income__other_income`` and
    ``pl_expenses__other_expenses``, whose declared children sit in the non-operating and
    exceptional-item sections rather than in income and expenses.

    ``section_scope`` is read off the RESOLVED ontology (the loader applies ``inherits``), so a
    concept that states nothing itself is judged by its section's defaults, which is where almost
    every concept's scope actually comes from.
    """
    section_of = {m.canonical_key: tuple(m.section_scope or ()) for m in ontology.mappings}
    out: list[tuple[str, list[str], str]] = []
    for aggregate, children, _why in _pairs_to_keep_apart(ontology):
        own = section_of.get(aggregate, ())
        if len(own) != 1:
            # No single home section, so "the same section" is not a question this can answer.
            continue
        if children and all(section_of.get(k, ()) == own for k in children):
            out.append((aggregate, list(children), own[0]))
    return out


def route_fenced_decompositions(decls, defs, strict_face: bool = False):
    """`(kept, declined)` — the split candidates the ROUTE FENCE allows, and the aggregates it refused.

    The fence `services.line_item_routes` draws around a BINDING, applied to a SPLIT, in both
    directions; it had been applied to neither.

      * A face PART is never decomposed by its note. An internal `route: face` part
        (`in_output: false`) exists to state what the FACE prints — the fallback reading of a
        derived parent whose own cascade already reads the note — and `may_read_notes` is False
        for it. Splitting it un-files that figure and hands it to the note's itemisation.

        ONLY THE PART, NOT EVERY FACE LINE, and the first version of this got that wrong: most
        template lines declare `route: face` too, and fencing all of them stopped every split on
        every filing. A printed template line ("Prepayments, other receivables and other assets")
        read into the components its note itemises is exactly what the split is for.
      * A note-only line (`note_tables`, `prose`) never receives a split component. Each component
        is stamped `printed_in = FACE` — "a face concept of this statement, sourced from the note"
        — and `may_read_face` is False for those lines, so filing one there writes a face figure
        into a line that refuses the face. Its own route reads the note.

    MEASURED on China SCE 1966: the FVTPL face row (344,135 under current assets) bound to
    `sub__cp_face_trading_fincl_assets`, cited note 26, and was split into
    `sub__fa_cp_fvtoci_note_total` — a NOTE part, and the wrong fair-value category besides. The
    face part was left holding nothing, so `bs_ca__secur_and_other_fincl_assets_cp`'s FROM_THE_FACE
    rung had nothing to read and the column fell to CP_ZERO. With the fence, 1966's one other split
    (`is_pl__interest_expense`, a template line) is unchanged and no other filing split anything.

    `defs` maps a key to its `LineItemDef`; a key it does not know is left alone, which is what a
    run with no line-item set (a rulebook-only ontology) gets.

    `strict_face` IS THE SET'S `strict_face_route`. With it, a declared `face` line takes no split
    component either — a component is a note's row, and a strict face line reads the statement
    only (`line_item_routes.may_take_note_split`). A split left with no receiving line is declined
    and the face row keeps its printed figure.
    """
    from app.services import line_item_routes

    kept, declined = [], []
    for aggregate, children, section in decls:
        owner = defs.get(aggregate)
        if (owner is not None and getattr(owner, "in_output", None) is False
                and not line_item_routes.may_read_notes(owner)):
            declined.append(aggregate)
            continue
        survivors = [c for c in children
                     if defs.get(c) is None
                     or line_item_routes.may_take_note_split(defs[c], strict_face)]
        if strict_face and not survivors:
            declined.append(aggregate)
            continue
        if survivors:
            kept.append((aggregate, survivors, section))
    return kept, declined


def _note_permitted_decompositions(ontology, template) -> list[tuple[str, list[str], str]]:
    """Aggregates the run's two definitions BETWEEN THEM authorise reading out of a note.

    THIS IS REQUIREMENT 20's automatic arm, and neither half of it is an inference:

    * WHICH LINES ARE THE COMPONENTS is the TEMPLATE's own ``rollup`` — "Income tax expense" is
      declared a subtotal over ``current_tax`` and ``deferred_tax``, so reading those two out of the
      tax note is reading the template's own arithmetic off the page the filing printed it on. The
      alternative, inferring the parent/child relation from which captions happen to appear in a
      note, is how a movement schedule gets mistaken for a decomposition.
    * WHETHER A NOTE MAY BE THE SOURCE is the RULEBOOK's ``note_use``. It fires by default and the
      rulebook overrides it: ``hkfrs_hk_china_ontology.json`` states the policy as a section default
      — "Concepts default to face_only: true. Notes are evidence for a face amount, never an
      independent source of one, unless note_use is decomposition_allowed" — and then names its one
      exception on the tax section, with the reason: "HKEX filings routinely print only 'Income tax
      expense' on the face and split current/deferred in the tax note. Decomposition from that note
      is permitted because the split is a reconciliation of the face."

      WHICH RULEBOOK, MEASURED, because "the shipped rulebook" reads as one file and is two.
      Against ``hkfrs_hk_china_ontology.json`` + ``hkfrs_hk_china_template.json`` this returns
      exactly 1 pair — the tax aggregate over current/deferred tax — which is that author's stated
      intent rather than a limitation of this function. Against the pair that drives the output CSV,
      ``output_csv_hk_ontology.json`` + ``output_csv_hk_v1_template.json``, it returns 52, because
      there ``note_use: decomposition_allowed`` is the SECTION DEFAULT on 394 of 462 concepts rather
      than one named exception. So the "one exception" reading is an hkfrs property, not a property
      of this function, and the gates listed at the bottom of this docstring — not the rarity of the
      opt-in — are what keep the arm safe on the output_csv pair.

    WHY ``note_use`` AND NOT A NEW FIELD. ``stages.residual`` already reads it for the neighbouring
    question — may a residual sweep invent a face row sourced from a note — with the same meaning
    and the same override. The difference is only the default, and the reason for it: the sweep is
    FABRICATING a line the filing never printed, so it demands opt-in; this pass is READING an
    itemisation the filing did print, under a total the template already says is their sum. Two
    defaults, one field, because it is one question about the same rulebook statement — do not
    "unify" them into one default without re-reading both call sites.

    Every gate ``_split_from_disclosure`` already applies still applies, and they are what make the
    automatic arm safe: exactly one face row carries the aggregate, at least two of the declared
    children are itemised in the cited note, the note's own total is excluded by ROLE, and the
    components must account for the aggregate in every column or the split is declined.
    """
    from app.services.rollups import calculated_nodes

    # THE `note_use` OPT-IN IS GONE — decomposition is always allowed, so every mapped concept is
    # eligible and the `permitted` set it was filtered through admitted all of them.
    #
    # THIS ONE DID WIDEN, and it is the only place hardcoding the permission changed anything.
    # Measured: 457 of 527 resolved to `decomposition_allowed` and 70 to `evidence_only`, and those
    # 70 — the covenant, supplemental, off-balance-sheet, capital-commitment and statement-setup
    # lines — are now eligible here too. What still gates them is everything below, which is where
    # the protection always was and which the removed comment said so explicitly: one filed face
    # row carrying the aggregate, a CITED NOTE printing at least two of the declared children, the
    # same section, and the components accounting for the aggregate in every column. A covenant
    # threshold satisfies none of that on any filing seen, because nothing cites a note beside it.
    section_of = {m.canonical_key: tuple(m.section_scope or ()) for m in ontology.mappings}
    out: list[tuple[str, list[str], str]] = []
    for key, node in calculated_nodes(template).items():
        own = section_of.get(key, ())
        if len(own) != 1:
            # No single home section, so the section-scoped match below has no scope to ask under.
            continue
        children = [c for c in ((node.get("rollup") or {}).get("children") or [])
                    # THE SAME-SECTION RULE, which is the product decision this pass was built on:
                    # a component in another section is left alone. A rollup's children normally
                    # share its section, so this is a guard rather than a filter — but a template may
                    # declare a total over lines from two sections, and that is the case the rule is
                    # about.
                    if section_of.get(c, ()) == own]
        if len(children) >= 2:
            out.append((key, children, own[0]))
    return out


def _cited_notes(parents: list) -> set[str]:
    """The note numbers the subtotal's own rows cite — read the way ``stages.residual`` reads them,
    because ``link_notes`` has not run yet at this point in the pipeline."""
    out: set[str] = set()
    for li in parents:
        out.update(n for ref in li.note_refs for n in ref.numbers if n)
        if li.note_number:
            out.add(li.note_number)
    return out


def _sibling_evidence(doc: DocumentModel, ontology, parents: list,
                      siblings: list[str]) -> str:
    """Why a ``sole_component_of`` inference must be refused, or "" when nothing contradicts it.

    A sibling is EVIDENCED by its own captions — the rulebook's aliases for it, which is the only
    place those words are written down — appearing either on the face of the same statement or in a
    note the subtotal cites. The mapper having failed to claim such a row is exactly the case that
    matters: an unrecognised "Deferred taxation" line means the split exists and was missed, so
    asserting the whole charge is current would publish a figure the page contradicts.
    """
    by_key = {m.canonical_key: m for m in ontology.mappings}
    captions: list[tuple[str, str]] = []
    for key in siblings:
        m = by_key.get(key)
        if m is None:
            continue
        for caption in [m.label or "", *m.aliases_for(None)]:
            norm = normalize_label(caption)
            if norm:
                captions.append((norm, key))
    if not captions:
        return ""

    def hit(label: str) -> str:
        norm = normalize_label(label or "")
        return next((key for cap, key in captions if cap and cap in norm), "")

    from app.services.buckets import page_statement_resolver

    # The statements the parents are printed on, by half on a 2-up spread sheet.
    statement_of_page = page_statement_resolver(doc)
    statements = {st for st in (statement_of_page(li) for li in parents) if st}
    for li in doc.line_items:
        stmt = statement_of_page(li)
        if stmt not in statements:
            continue
        found = hit(li.source_label or "")
        if found:
            return f"{found} is printed on the face as {li.source_label!r}"
    cited = _cited_notes(parents)
    for table in doc.notes:
        if str(table.note_number) not in cited:
            continue
        for item in table.items:
            found = hit(getattr(item, "raw_label", "") or "")
            if found:
                return (f"{found} is disclosed in note {table.note_number} as "
                        f"{item.raw_label!r}")
    return ""


# `_apply_prose_value` STOOD HERE AND HAS MOVED to `stages.line_item_llm._write_prose`.
#
# It wrote a figure the filing states only in a SENTENCE, keeping the printed amount in
# `value_raw` and recording the sentence in the trail. It was reachable only from
# `MappingResult.sources` — a field the row-driven batch call filled — and nothing produces that
# any more, so leaving it here would be a measured piece of behaviour sitting on an unreachable
# branch. It moved with the request that feeds it, and gained the division by
# `unit_context.scale_factor` it never had: a sentence states its amount in FULL where a table
# states it in the statement's units, so an unscaled prose figure is a thousandfold error on the
# face of the income statement.

def _apply_result(li, result) -> bool:
    """Write one mapping decision onto a row. THE ONE PLACE A ROW IS WRITTEN.

    Hoisted out of `run()` unchanged when there were briefly two engines to choose between, so
    that neither could start flagging differently — one of them forgetting
    `low_mapping_confidence`, say, so a doubtful row reads as certain on one engine and not the
    other. There is now a single configuration engine (the line-item set), so the second caller
    is gone; the function stays hoisted and stays the only writer, which is the property that
    was worth having. It closes over nothing but its two arguments.
    """
    # Secur & Other Fincl Assets(CP)/(LTP) used to bind directly here on a bare "Financial
    # assets at fair value through profit or loss" face caption, at whatever figure was
    # printed. The rulebook's `extraction_mode` governs instead, and on the shipped set both
    # are "derive", so a face row with that caption is left unmatched here — the same rule
    # "derive" already gives every other computed concept. No service computes them any more:
    # their figures have to arrive from the configuration's own note sources.
    if result and result.canonical_key:
        li.canonical_key = result.canonical_key
        li.confidence.mapping = result.confidence
        li.confidence.method = result.method.value
        if result.allocation_status:
            li.confidence.flags.append(f"alloc:{result.allocation_status}")
        if result.rerouted_from:
            # The concept whose caption matched is not the one the row was filed under: the
            # section banner named a different variant of the same fact. Recorded per row,
            # because a reviewer looking at the comprehensive-income bottom line needs to
            # see that the caption on the page said "loss for the year".
            li.confidence.flags.append(f"section_reroute_from:{result.rerouted_from}")
        # NO COMPONENT BRANCH, AND NO PROSE BRANCH. Both read fields only the row-driven batch
        # call filled: `role`/`sign` (this row is one PART of a line's figure) and `sources`
        # (an amount stated in a note's prose). A caption match makes neither claim — it answers
        # "which concept is this caption", which says nothing about completeness and cites
        # nothing — so both are now decided where the question is asked, per LINE ITEM:
        # `line_item_llm.figures_of` sums a declared component set with its signs, and
        # `line_item_llm._write_prose` writes a prose figure with the sentence behind it.
        if result.needs_review:
            li.confidence.flags.append("low_mapping_confidence")
        return True
    if result and result.computed_claim:
        # The caption names a concept the framework COMPUTES (`extraction_mode: derive`), so
        # the matcher refused to bind the row to anything (services.mapping._computed_claim).
        # The row must not fall to the residual sweep either: an unclaimed face row with a
        # value is swept into its section's "Others", which would add a subtotal OF the
        # section back INTO the section under a different name — the same failure the
        # containment pass below marks a subtotal to avoid. A row that is a computed subtotal
        # is marked as one, which the sweep's own eligibility rules already exclude.
        if li.role is LineRole.LINE:
            li.role = LineRole.SUBTOTAL
        li.confidence.flags.append(f"computed_concept_printed:{result.computed_claim}")
        li.confidence.flags.append("low_mapping_confidence")
    return False


def _alias_locale_coverage(matcher, locale: str | None) -> tuple[int, int, int]:
    """``(matchable, with_alias, llm_only)`` concepts for the document's locale. Observation only.

    HOW MANY OF THE RULEBOOK'S CONCEPTS CAN BE REACHED DETERMINISTICALLY IN THE SCRIPT THIS
    FILING IS PRINTED IN. A concept with no alias in the document's locale is not unreachable —
    the LLM tier still sees it in the candidate payload — but nothing about it is DECIDED by
    string evidence, so every row that should land on it depends on the model. That is a
    materially different quality level from a row an exact alias settled at 1.0, and until now
    the run record said nothing about it either way.

    Measured on the shipped ``output_csv_hk_ontology.json`` (462 concepts, 445 matchable): 287 of
    the 445 carry no ``aliases_i18n["zh"]`` at all (286 of those are Han-free outright), against
    ``hkfrs_hk_china_ontology.json``'s 169 of 169 bilingual. On a Chinese-only HK/PRC face
    statement that is the majority of the rulebook resting on the model alone.

    Counted over the MATCHABLE concepts only — ``matcher._unmatchable``, read directly for the
    same reason ``_focus_answerability`` does: a locked residual and a ``derive`` concept are
    indexed by no tier, so an alias on one of them describes nothing the run can use, and
    including them would report coverage the matcher does not have.

    ``en`` (and an undetected locale) additionally counts the locale-neutral ``aliases`` list,
    which is English by construction — see ``OntologyMapping.aliases_for``. No other locale gets
    that fallback, which is exactly what makes the figure for ``zh`` worth printing.

    The locale is used as an ``aliases_i18n`` key unnormalised, which is safe because
    ``stages.language.detect_locale`` only ever returns a bare ``en``/``zh``/``ar``/``fr`` — the
    same key space the rulebooks author. A region subtag would need folding first.
    """
    keys = [k for k in matcher._by_key if k not in matcher._unmatchable]
    neutral = locale in (None, "", "en")
    with_alias = 0
    for k in keys:
        m = matcher._by_key[k]
        if m.aliases_i18n.get(locale or "en") or (neutral and m.aliases):
            with_alias += 1
    return len(keys), with_alias, len(keys) - with_alias


class MapOntologyStage:
    name = "map_line_items"

    @staticmethod
    def _promote_reconciled_matrix_closings(doc: DocumentModel, matcher: OntologyMatcher,
                                            statement_of, ctx: PipelineContext) -> int:
        """Promote mapped category columns only when their closing row ties to its face parent."""
        parents_by_note: dict[str, list] = {}
        for parent in doc.line_items:
            for note_number in _cited_notes([parent]):
                parents_by_note.setdefault(note_number, []).append(parent)

        promoted = 0
        tolerance = Decimal(str(ctx.settings.extraction.recon_abs_tolerance))
        for table in doc.notes:
            parents = parents_by_note.get(str(table.note_number), [])
            if len(parents) != 1:
                continue
            parent = parents[0]
            statement = statement_of(parent)
            headers = {ev.period_label for item in table.items for ev in item.values.values()
                       if ev.period_label and not _MATRIX_COLUMN.match(ev.period_label)}
            mapped_headers = {
                header: matcher.match(header, statement=statement, section=parent.section_hint)
                for header in headers
            }
            mapped_headers = {header: result for header, result in mapped_headers.items()
                              if result and result.canonical_key}
            if len(mapped_headers) < 2:
                continue
            parent_values = [(key, value) for key, value in parent.values.items()
                             if value.value is not None]
            used_parent_columns: set[str] = set()
            for item in table.items:
                if item.role is not LineRole.LINE or not _CLOSING_BALANCE.match(item.raw_label or ""):
                    continue
                cells = [(ev.period_label, mapped_headers[ev.period_label].canonical_key, ev)
                         for ev in item.values.values() if ev.period_label in mapped_headers
                         and ev.value is not None]
                total = sum((ev.value for _header, _key, ev in cells), Decimal(0))
                matches = [(key, value) for key, value in parent_values
                           if key not in used_parent_columns and abs(value.value - total) <= tolerance]
                if len(matches) != 1:
                    continue
                parent_column, parent_value = matches[0]
                grouped: dict[str, list] = {}
                for header, key, ev in cells:
                    grouped.setdefault(key, []).append((header, ev))
                for key, values in grouped.items():
                    row = LineItem(source_label=values[0][0], canonical_key=key, ordinal=parent.ordinal,
                                   role=LineRole.LINE, printed_in=PrintedIn.FACE,
                                   note_number=str(table.note_number), section_hint=parent.section_hint)
                    value = sum((ev.value for _header, ev in values), Decimal(0))
                    source = values[0][1].model_copy(deep=True)
                    # ONE CELL KEEPS ITS PRINTED FIGURE in `value_raw`; several summed into one
                    # concept have none, so the row is derived and `value_raw` is the sum.
                    if len(values) > 1 or source.value_raw is None:
                        source.value_raw = value
                        source.derived = len(values) > 1
                    source.value = value
                    source.period_label = parent_value.period_label
                    source.period_end = parent_value.period_end
                    source.period_display = parent_value.period_display
                    row.set_value(source)
                    row.confidence.mapping = min(parent.confidence.mapping or 0.75, 0.75)
                    row.confidence.method = MappingMethod.RULE.value
                    row.confidence.flags.extend((f"matrix_category:{item.raw_label}",
                                                 f"matrix_column:{key}",
                                                 f"split_from:{parent.canonical_key}"))
                    doc.line_items.append(row)
                    promoted += 1
                used_parent_columns.add(parent_column)
            if used_parent_columns:
                parent.role = LineRole.SUBTOTAL
                parent.confidence.flags.append("note_matrix_decomposed")
                parent.canonical_key = None
        return promoted

    def run(self, doc: DocumentModel, ctx: PipelineContext) -> DocumentModel:
        # The run's LLM call count BEFORE this stage. Captured once so the live figure published
        # from inside the batch loop and the roll-up at the end are the same assignment, rather
        # than an assignment followed by an accumulation that counts every call twice.
        _calls_base = ctx.llm_calls
        ontology = getattr(ctx, "ontology", None)
        if ontology is None or not doc.line_items:
            ctx.log("map_line_items:skipped(no ontology or no line items)")
            return doc

        llm_provider = None
        unavailable_reason = ""
        provider_id = getattr(ctx.settings.llm, "provider", "stub")
        if provider_id != "stub":
            try:
                llm_provider = registry.get("llm", provider_id)
            except Exception as exc:  # noqa: BLE001
                unavailable_reason = f"llm provider unavailable: {type(exc).__name__}: {exc}"
        else:
            unavailable_reason = "stub llm provider configured"

        # A second engine used to be selectable here (`extraction.mapping_engine`), branching to a
        # deterministic-only `_map_from_line_items`. Both the setting and that method are gone: the
        # line-item set is now the ONE configuration engine, so there is nothing to select between
        # and this stage always runs the full tier stack below. Do not reinstate the branch — a
        # second path is how two engines start deciding the same row differently.
        #
        # `llm_provider` IS STILL PASSED, and `match()` no longer reads it. The matcher holds the
        # state a LINE-ITEM request is built from — the system prompt assembled from the rulebook's
        # own policies plus `LineItemSet.prompt`, `_concept_payload` (a concept's authored label,
        # definition, include/exclude and section disambiguation) and `_context_probe` — so it is
        # what the request path is constructed against. What changed is the QUESTION: the provider
        # is no longer consulted about a printed row.
        matcher = OntologyMatcher(ontology, locale=doc.locale, settings=ctx.settings,
                                  llm_provider=llm_provider)
        # Report the rulebook's per-locale alias coverage BEFORE any row is mapped, because it is a
        # property of the loaded file and the detected script, not of the outcome — it says up front
        # how much of this run can be settled deterministically. Carried onto the matcher's usage
        # counters too, so it sits beside the other roll-ups a reader of the run record already
        # consults rather than only in a log line. Observation only: nothing branches on it.
        _cov_matchable, _cov_with_alias, _cov_llm_only = _alias_locale_coverage(matcher, doc.locale)
        matcher.usage["alias_locale_matchable"] = _cov_matchable
        matcher.usage["alias_locale_with_alias"] = _cov_with_alias
        matcher.usage["alias_locale_llm_only"] = _cov_llm_only
        ctx.log(f"map_line_items:alias_locale_coverage locale={doc.locale or 'unknown'}"
                f" matchable={_cov_matchable} with_alias={_cov_with_alias}"
                f" llm_only={_cov_llm_only}")
        # PROSE CAPTIONS (extraction.skip_prose_captions, DEFAULT OFF). The per-line note pass
        # below runs over every LINE row of every extracted note, and on a real filing that means
        # sentences — 587 of 627 note rows on the reference English filing reached no concept, the
        # longest 419 characters. Each reached the ensemble as a question about which balance-sheet
        # concept a sentence fragment is. See services.caption_shape for why the test is
        # script-aware rather than a character count.
        skip_prose = bool(getattr(ctx.settings.extraction, 'skip_prose_captions', False))
        prose_skipped: list[tuple[str, list[str]]] = []
        # THE STRATEGY IS ALWAYS "deterministic" NOW, whatever provider resolved.
        #
        # It used to be `"llm_description" if matcher.llm_enabled else "deterministic"` — the
        # label described whether a PROVIDER had constructed, which was never the same question as
        # whether the provider decided anything. Concept mapping is settled by the deterministic
        # ensemble alone: nothing asks a model which concept a printed ROW is. So a resolved
        # provider no longer changes how a single row is mapped, and reporting "llm_description"
        # because one resolved would be a claim about this stage that is simply false.
        #
        # frontend/src/screens/ExtractionView.tsx:1063 switches on the LITERAL "llm_description"
        # to warn "No language model was configured for this run". That warning now shows on every
        # run, and for the mapping stage it is CORRECT — no model is consulted here. When the
        # line-item request path (`services.line_item_requests`) starts making calls it will report
        # its own strategy, which is the level those calls are actually made at.
        #
        # `unavailable_reason` is still carried, because "stub llm provider configured" and "llm
        # provider unavailable: AuthenticationError" are different facts about the run and the
        # other LLM users in the pipeline (commentary, analysis, gap closing) still depend on one.
        ctx.mapping_strategy = "deterministic"
        ctx.mapping_strategy_reason = (
            unavailable_reason or "concept mapping is deterministic: no row is offered to a model")
        ctx.log(f"map_line_items:strategy={ctx.mapping_strategy}"
                f" reason={ctx.mapping_strategy_reason}")

        _apply = _apply_result

        # Which statement's VOCABULARY names each row's caption — mapping uses it to refuse
        # concepts from a different statement (a P&L caption resolving to a cash-flow key).
        #
        # `buckets.statement_resolver` asks the ROW before the page. Normally those are the
        # same question — a caption on the balance sheet is named by the balance sheet's
        # concepts — and two stamps make them differ. A transposed equity balance DECLARES
        # itself a balance-sheet caption though it was printed on the statement of changes in
        # equity (`equity_matrix.MATCH_STATEMENT_FLAG`), and a row off a page carrying two
        # statements names the one it was actually printed under (`buckets.PRINTED_ON_FLAG`).
        _statement_of = statement_resolver(doc)

        # ONE DETERMINISTIC MATCH PER ROW.
        #
        # There used to be two shapes here, chosen by `extraction.mapping_scope`: a BATCHED path
        # that grouped rows by (statement, basis, period) and asked the model which concept each
        # printed row was, and a per-line path that asked the same question one row at a time.
        # Both are gone, and so is the setting — nothing is decided at ROW level by a model any
        # more. The model is asked about LINE ITEMS and the notes they name
        # (`services.line_item_requests`), so grouping rows bought nothing: the two paths differed
        # only in how many captions shared a request.
        #
        # What went with them: `batch_groups`, the (statement, section) subgroup fan-out and its
        # thread pool, the focus ROW GATE (`llm_focus_only` / `llm_focus_keys`) and the
        # deterministic fallback that gate needed, the per-chunk response budget, and the
        # `llm_only_if_note_tagged` call-skip. Rows are still EXTRACTED and still STORED exactly
        # as before — only the question put to a model about them is gone.
        mapped = 0
        total_rows = len(doc.line_items)
        ctx.emit_step(0, total_rows, "row")
        ctx.log(f"map_line_items:rows={total_rows} (deterministic, one match per row)")
        # Every configured line item by key, so an answer can be checked against the line's own
        # `row_terms` before it is written.
        _cfg_items = getattr(getattr(ctx, "line_items", None), "items", None) or ()
        _cfg_by_key = {i.key: i for i in _cfg_items}
        row_terms_refused = 0
        route_refused = 0
        matrix_refused = 0
        # THE TOTAL AN ATTRIBUTION ROW SPLITS IS ITS SECTION. An HKFRS income statement prints
        # "Owners of the Company" / "Non-controlling interests" under the profit for the year and
        # again under the total comprehensive income, often both under a bare "Attributable to:"
        # (Lai Sun, Hon Kwok) or with the second pair under a stale OCI sub-heading (BYD). By the
        # banner alone both pairs are the profit split, and the owners' share of comprehensive
        # income reached `is_pl__profit_for_the_year` beside the owners' share of profit — two rows
        # on one key, which the engine sums. `attribution_headings` is the one definition the model
        # route already reads ("LOSS FOR THE YEAR — Attributable to:", "TOTAL COMPREHENSIVE INCOME
        # FOR THE YEAR — attributable to:"), and its words resolve through `section_of_banner` to
        # `profit_attributable_to` or `total_comprehensive_income_attributable_to`. Only rows it
        # recognises as attribution rows are affected; a CAS caption naming its own total
        # (归属于母公司股东的净利润, 少数股东损益) is not one.
        #
        # A BANNER THAT NAMES ITS OWN TOTAL STANDS. China SCE prints "Profit/(loss) attributable
        # to:" above the first pair, after the total comprehensive loss: the nearest total before
        # the pair is the comprehensive one, but the banner says which total it splits.
        from app.services.face_context import _page_of, attribution_headings, face_index
        from app.services.mapping import section_of_banner
        _split_heading = attribution_headings(
            (st, _page_of(r), r) for st, _c, r in face_index(doc) if st == "profit_and_loss")

        # A CASH-FLOW ROW IS READ IN THE SECTION IT IS PRINTED UNDER, also on a page that prints no
        # banner over it. The reader names a row's banner from the page it reads the row on, so a
        # page continuing a section gives its rows the statement's title, or nothing: China SCE
        # prints "CONSOLIDATED STATEMENT OF / CASH FLOWS" over page index 109, and its operating
        # rows there were read under "CASH FLOWS 綜合現金流量表", which names no section. Ungated,
        # 'Interest received 已收利息' (98,096 / 141,979), printed under OPERATING beside the taxes
        # paid, took the INVESTING line's alias and left CFO for CFI. The request text has shown
        # these rows in the section in force since c582de1 (`face_context.block_context`); the
        # mapper now reads the same answer where the row's own banner names no section.
        #
        # A BALANCE-SHEET ROW IS READ IN THE SECTION IN FORCE TOO, where a banner the reader
        # carried past its section's total says otherwise — see `_balance_sheet_past_total`.
        from app.services.face_context import _blocks_context, _face_blocks
        _in_force: dict[int, str] = {}
        _bs_section: dict[int, str | None] = {}
        try:
            _cf_blocks, _ = _face_blocks(doc, want={"cash_flow"})
            from app.services.row_reconstruct import _CF_NET_TOTAL
            for (_block, row_id), (under, _sub) in _blocks_context(doc, _cf_blocks).items():
                # fix-all r4 lane D — A NET TOTAL PRINTED AS A HEADING IS NO SECTION IN FORCE. UCB
                # 2025 (sheet 192) prints 'Net cash flow used in (-)/generated by operating
                # activities:' over its continuing / discontinued split, and then its investing
                # rows with no banner: read under it, 'Acquisition of property, plant and
                # equipment' (281) / (234) and 'Interest paid' (128) / (160) were refused their own
                # investing and financing lines, and both totals left them out.
                if (under and section_of_banner(under) is not None
                        and not _CF_NET_TOTAL.match(normalize_label(under))):
                    _in_force.setdefault(row_id, under)
            _bs_section = _balance_sheet_past_total(doc)
            # RECORDED ON THE ROW, so the stages after this one read the row in the section this
            # one reads it in (`mapping.section_of_row`) rather than in the banner the reader
            # carried past its total. "" is "in no section", which is not the same as None ("the
            # banner stands").
            # …AND WHERE NO BANNER SAYS, BY THE PRINTED TOTAL THAT CLOSES THE ROW'S BLOCK — see
            # `balance_sheet_sections_by_position`. It outranks the reading above for the rows it
            # reaches: a printed total is the face's own statement of where its block ends.
            _bs_pos, _bs_named = balance_sheet_sections_by_position(doc, matcher, _statement_of)
            # A SEPARATE STATEMENT OF COMPREHENSIVE INCOME IS READ AS THE OCI SECTION — see
            # `separate_oci_statement_rows`.
            for _rid in separate_oci_statement_rows(doc, matcher):
                _bs_pos[_rid] = "Other comprehensive income"
            for li in doc.line_items:
                li.section_in_force = None
                if id(li) in _bs_section:
                    li.section_in_force = _bs_section[id(li)] or ""
                if id(li) in _bs_pos:
                    li.section_in_force = _bs_pos[id(li)]
                    li.confidence.flags.append(f"{POSITION_SECTION_FLAG}:{_bs_pos[id(li)]}")
        except Exception as exc:  # noqa: BLE001 — a section the request text cannot place is no
            # reason to stop mapping; every row then keeps the banner it was read under.
            ctx.log(f"map_line_items:section_in_force_unavailable({type(exc).__name__})")
            _in_force, _bs_section = {}, {}
            _bs_pos, _bs_named = {}, {}
        _carried = [0]
        _past = [0]

        def _section_for(li):
            heading = _split_heading.get(id(li))
            banner = li.section_hint or ""
            if heading is None or (
                    section_of_banner(banner) in _SPLIT_SECTIONS
                    and _NAMES_A_SPLIT_TOTAL.search(banner)):
                if section_of_banner(banner) is None and id(li) in _in_force:
                    _carried[0] += 1
                    return _in_force[id(li)]
                if id(li) in _bs_pos:
                    return _bs_pos[id(li)]
                if id(li) in _bs_section:
                    _past[0] += 1
                    return _bs_section[id(li)]
                return li.section_hint
            return heading

        # ONE PRINTING OF EACH STATEMENT PER ENTITY BASIS — see `statement_sets.unread_set_pages`.
        # A row printed on the face of the statement set this template does not read is matched to
        # nothing, so it cannot put a second figure on a line the read set already prints.
        from app.services.statement_sets import SET_NOT_READ_FLAG, unread_set_pages
        _unread = unread_set_pages(doc)
        set_refused = 0
        composed = 0
        from app.services.row_reconstruct import COMPOSED_CAPTION_FLAG, FACE_SECTION_TOTAL_FLAG
        us_10k = bool(getattr(ctx, "us_10k_filing", False))
        block_bound = 0
        section_totals_bound = 0

        roll_forward = cash_roll_forward_rows(doc, _statement_of)
        roll_forward_bound = 0
        block_totals = sub_block_subtotals(doc, FACE_SECTION_TOTAL_FLAG)
        block_totals_kept = 0

        for done, li in enumerate(doc.line_items, start=1):
            unread = _unread.get(_page_of(li)) if _unread and li.printed_in is not PrintedIn.NOTES \
                else None
            if unread is not None:
                set_refused += 1
                li.confidence.flags.append(f"{SET_NOT_READ_FLAG}:{unread}")
                if done % 10 == 0 or done == total_rows:
                    ctx.emit_step(done, total_rows, "row")
                continue
            # A CAPTION THE READER COMPOSED from the rows a subtotal totals is no printed caption,
            # and binds nothing (`row_reconstruct.COMPOSED_CAPTION_FLAG`): the row stays a subtotal
            # of the rows above it, as the residual reads it.
            if COMPOSED_CAPTION_FLAG in li.confidence.flags:
                composed += 1
                if done % 10 == 0 or done == total_rows:
                    ctx.emit_step(done, total_rows, "row")
                continue
            res = matcher.match(li.source_label, statement=_statement_of(li),
                                section=_section_for(li))
            # A SECTION'S PRINTED TOTAL, PROVED ONE WAY OR THE OTHER — see `bind_section_total`.
            res, outcome = bind_section_total(
                li, res, matcher, block_totals=block_totals, named=_bs_named,
                reader_flag=FACE_SECTION_TOTAL_FLAG, statement=_statement_of(li),
                section=_section_for(li))
            if outcome == "block":
                block_totals_kept += 1
            elif outcome == "reader":
                section_totals_bound += 1
            # THE OPENING AND CLOSING CASH OF A ROLL-FORWARD BLOCK, captioned by a bare date —
            # see `cash_roll_forward_rows`. Asked for by the line's own name, on the cash flow.
            if (res is None or not res.canonical_key) and li.id in roll_forward:
                asked = roll_forward[li.id]
                alt = (matcher.match(asked, statement="cash_flow", section=_section_for(li))
                       or None)
                if alt is None or not alt.canonical_key:
                    alt = matcher.match(asked, statement="cash_flow")
                if alt is not None and alt.canonical_key:
                    res = alt
                    roll_forward_bound += 1
                    li.confidence.flags.append(f"{ROLL_FORWARD_FLAG}:{alt.canonical_key}")
            # A 10-K COMPREHENSIVE-INCOME BLOCK'S BARE ROW, read with its heading — see
            # `_block_caption`. Every gate below applies to the answer as to any other.
            via_heading = False
            if us_10k and (res is None or not res.canonical_key):
                block = _block_caption(li, _section_for(li))
                if block:
                    heading, joined = block
                    alt = matcher.match(joined, statement=_statement_of(li),
                                        section=_section_for(li))
                    own = (matcher.match(heading, statement=_statement_of(li),
                                         section=_section_for(li))
                           if alt is not None and alt.canonical_key else None)
                    if (alt is not None and alt.canonical_key
                            and (own is None or own.canonical_key != alt.canonical_key)):
                        res, via_heading = alt, True
            # A line that declares `row_terms` has said what its ROW is called, and a caption
            # sharing no subject word with those terms is not that row — it is almost always the
            # note or expense TOTAL the line is a component of.
            #
            # MEASURED on the run that made this necessary: the face row "Other operating
            # expenses" (1,026,959, a real income-statement total) was bound to
            # `sub__operating_expense_depreciation`, whose meaning is the depreciation CHARGED TO
            # those expenses. It matched the CONTAINER's name. That answer fed cascade rung P1 —
            # the FIRST rung — and only `refuse_negative` kept it out of the published figure,
            # which held solely because the wrong number happened to be negative.
            #
            # Refused rather than flagged: the same mistake with a positive figure publishes, and
            # a component that is really the total is the one error the arithmetic downstream
            # cannot see. It now guards EVERY row rather than only the rows a focus run forwarded,
            # because there is no longer a forwarded subset — the check is about the caption and
            # the line's own declaration, neither of which knew anything about routing.
            target = _cfg_by_key.get((res.canonical_key or "") if res is not None else "")
            if target is not None:
                ok, why = line_item_notes.caption_agrees_with_row_terms(
                    target, li.source_label or "")
                if not ok:
                    row_terms_refused += 1
                    ctx.log(f"map_line_items:row_terms_refused "
                            f"{res.canonical_key} <- {(li.source_label or '')[:60]!r} ({why})")
                    res = None
            # THE LINE'S ROUTE REFUSES THE FACE, and this is the only place that can enforce it.
            #
            # `route: note_tables` and `route: prose` say the figure is printed in a NOTE. Every
            # other reader of the field honoured that; this loop did not read the field at all, so
            # a note-only line was still bound to whatever printed statement caption its aliases
            # matched — and that binding is what the whole deterministic proposal downstream rests
            # on. The line then carried a face figure its author had said was not its source, and
            # nothing in the run said so.
            #
            # REFUSED, NOT FLAGGED, for the reason the row-terms gate above gives: a face row bound
            # to a note-only line is a figure from the wrong place, and a wrong figure that
            # publishes is worse than an empty line the note route then fills. All 60 lines that
            # declare `note_tables` in the shipped set declare a `note_source` as well, so the
            # route they asked for is the route that reads them.
            #
            # SILENCE IS NOT A REFUSAL — `line_item_routes.may_read_face` is true for a line that
            # declares no route, which is 100 of the 506 asked-about lines. See that module.
            # A ROW WHOSE EVERY FIGURE IS A MATRIX COLUMN IS NOT CLAIMED, and this is the guard
            # that makes opening the equity gate safe rather than regressive.
            #
            # A statement of changes in equity is a MATRIX: its columns are equity components and
            # its rows are movements, so `row_reconstruct`'s matrix path files each cell with a
            # `column_index` and a `period_label` that is the COLUMN HEADER — "Retained profits",
            # "Non-controlling interests", "Total equity" — not a period. Measured on
            # `tests/test_equity_matrix`'s fixture: "Dividends paid to non-controlling
            # shareholders" carries two values, both `column_index`, labelled by component.
            #
            # EVERY CONSUMER THAT PUBLISHES A FIGURE SKIPS SUCH A VALUE, deliberately and with its
            # own reasons: `services.face_context._figures`, `services.note_context`, and
            # `services.note_sourced` in four places, whose comment states it outright — "a matrix
            # column is not a period", and "every value on a matrix row carries a `column_index`".
            # So a matrix row bound to a line publishes NOTHING.
            #
            # WHY REFUSE RATHER THAN BIND AND PUBLISH NOTHING. Binding is not free: the row leaves
            # the unclassified set, so `stages.face_mapping_contract` stops giving it a stable
            # storage key and the `requires_concept_review` flag, and the review queue's
            # off-template category stops seeing it. The line gets a `canonical_key` and no
            # figure, and the row loses the only record that says a figure is sitting there
            # unplaced. Refusing keeps today's behaviour exactly.
            #
            # WHAT IS STILL MISSING, stated because the refusal is a boundary and not a fix. A
            # movement line wants ONE cell — `is_retained__transfer_to_reserves` wants the amount
            # under the retained-earnings column — and nothing in the configuration says which
            # component column a line reads. The vocabulary to identify one already exists
            # (`bs_equity__retained_profits` carries every spelling of that column's header, in
            # both scripts), but which column a line takes is a DECLARATION nobody has made, and
            # inferring it from the key namespace is the shortcut this file's own gate comments
            # refuse elsewhere. Until that declaration exists the honest outcome is an unplaced
            # row a reviewer can see.
            #
            # A NON-MATRIX EQUITY PAGE IS UNAFFECTED, which is where the widened gate pays off
            # today: `_maybe_matrix` returns None when it cannot detect a matrix, the page is read
            # by the ordinary comparative path, its rows carry real period labels and no column
            # index, and they bind and publish like any other face row.
            if (res is not None and li.values
                    and all(getattr(ev, "column_index", None) is not None
                            for ev in li.values.values())):
                matrix_refused += 1
                ctx.log(f"map_line_items:matrix_column_row_not_claimed "
                        f"{res.canonical_key} <- {(li.source_label or '')[:60]!r} (every figure on "
                        f"this row is a matrix COLUMN, which no consumer publishes as a line's "
                        f"figure; the row stays unclassified so it is visible for review)")
                res = None
            if res is not None and target is not None and not line_item_routes.may_read_face(target):
                route_refused += 1
                ctx.log(f"map_line_items:route_refused_face "
                        f"{res.canonical_key} <- {(li.source_label or '')[:60]!r} "
                        f"(route={line_item_routes.declared_route(target)}: this line is read from "
                        f"its notes, so a printed statement row is not its figure)")
                res = None
            if res is not None and _apply(li, res):
                mapped += 1
                if via_heading:
                    block_bound += 1
                    li.confidence.flags.append(BLOCK_HEADING_FLAG)
                    ctx.log(f"map_line_items:bound_with_block_heading {res.canonical_key} <- "
                            f"{(li.group_hint or '')[:40]!r} {(li.source_label or '')[:50]!r}")
            # Every 10 rows, not every row: a filing carries hundreds and each report is a small
            # database write.
            if done % 10 == 0 or done == total_rows:
                ctx.emit_step(done, total_rows, "row")
        mapped += self._revenue_block_parts(doc, ontology, _statement_of, ctx)
        mapped += self._revenue_rows_above_their_printed_total(doc, ontology, _statement_of, ctx)
        mapped += self._owners_subtotal_alone(doc, ontology, _statement_of, ctx, matcher=matcher)
        mapped += self._closing_total_once(doc, ontology, matcher, _statement_of, ctx)
        self._the_total_printed_below_its_part(doc, ctx)
        mapped += self._bind_cash_flow_foot(doc, ontology, matcher, _statement_of, ctx)
        mapped -= self._one_total_per_printing(doc, ontology, ctx)
        mapped -= self._nci_from_the_profit_attribution(doc, _statement_of, ctx)
        if section_totals_bound:
            ctx.log(f"map_line_items:bound_as_section_total={section_totals_bound} (bare face "
                    f"lines that total their section, read as that section's declared total)")
        if block_totals_kept:
            ctx.log(f"map_line_items:section_block_subtotals_not_bound={block_totals_kept} (a bare "
                    f"line that closes a block of its section, whose total is printed below it)")
        if roll_forward_bound:
            ctx.log(f"map_line_items:cash_roll_forward_bound={roll_forward_bound} (opening and "
                    f"closing cash captioned by a bare date under a movement-in-cash block, "
                    f"proved by opening + change = closing)")
        if block_bound:
            ctx.log(f"map_line_items:bound_with_block_heading={block_bound} (10-K comprehensive-"
                    f"income rows read with the heading over their block)")
        if composed:
            ctx.log(f"map_line_items:composed_caption_not_matched={composed} (face subtotals "
                    f"captioned with the rows they total)")
        if set_refused:
            ctx.log(f"map_line_items:statement_set_not_read={set_refused} (rows printed on the "
                    f"{'/'.join(sorted(set(_unread.values())))} statements, pages "
                    f"{sorted(_unread)}: the template reads one printing of each statement per basis)")
        if matrix_refused:
            ctx.log(f"map_line_items:matrix_column_rows_not_claimed={matrix_refused} "
                    f"(a statement of changes in equity files each cell under a component COLUMN, "
                    f"and no consumer publishes a column as a line's figure — see the refusal in "
                    f"this stage for the declaration that is still missing)")
        if route_refused:
            ctx.log(f"map_line_items:route_refused_face_rows={route_refused} "
                    f"(each row's caption matched a line declared note_tables or prose, whose "
                    f"figure is printed in a note rather than on the statement)")
        if row_terms_refused:
            ctx.log(f"map_line_items:row_terms_refused_answers={row_terms_refused} "
                    f"(the caption shares no subject word with the line's own row terms — most "
                    f"often the total the line is a component of)")
        if _carried[0]:
            ctx.log(f"map_line_items:cash_flow_rows_in_section_in_force={_carried[0]} "
                    f"(read under no section of their own; matched in the section they are "
                    f"printed in)")
        if _past[0]:
            ctx.log(f"map_line_items:balance_sheet_rows_past_section_total={_past[0]} "
                    f"(read under a banner whose section closed above them; matched in the "
                    f"section printed after it, or in none)")

        # A note's pages do not carry a statement title, but its cited face row does. Map each
        # extracted detail row in that context so a disclosure can contribute a dedicated concept
        # without changing the source-faithful table structure.
        parents_by_note: dict[str, list] = {}
        for parent in doc.line_items:
            for note_number in _cited_notes([parent]):
                parents_by_note.setdefault(note_number, []).append(parent)
        mapped_notes = 0
        for table in doc.notes:
            parents = parents_by_note.get(str(table.note_number), [])
            statements = {_statement_of(parent) for parent in parents}
            sections = {parent.section_hint for parent in parents if parent.section_hint}
            statement = next(iter(statements)) if len(statements) == 1 else None
            section = next(iter(sections)) if len(sections) == 1 else None
            for item in table.items:
                if item.role is not LineRole.LINE or item.canonical_key:
                    continue
                if skip_prose:
                    why = prose_reasons(item.raw_label or "")
                    if why:
                        prose_skipped.append((item.raw_label or "", why))
                        continue
                item_statement, item_section = statement, section
                if normalize_label(item.raw_label) in {
                    "depreciation of property plant and equipment",
                    "depreciation of investment property",
                }:
                    item_statement, item_section = "profit_and_loss", "income_and_expenses"
                if _apply(item, matcher.match(item.raw_label, statement=item_statement,
                                                   section=item_section)):
                    mapped_notes += 1
        if prose_skipped:
            # Named, not merely counted: a suppressed caption is an answer withheld, and a
            # reviewer has to be able to see which rows and why.
            sample = "; ".join(f"{lab[:44]!r}({'+'.join(why)})"
                               for lab, why in prose_skipped[:3])
            ctx.log(f"map_line_items:prose_captions_skipped={len(prose_skipped)} {sample}")
        if mapped_notes:
            ctx.log(f"map_line_items:note_items_mapped={mapped_notes}")

        matrix_facts = self._promote_reconciled_matrix_closings(doc, matcher, _statement_of, ctx)
        if matrix_facts:
            ctx.log(f"map_line_items:note_matrix_facts={matrix_facts}")

        # Whole-document rules, which need every row to have a concept first.
        mapped -= self._after_the_tax_line_only(doc, ctx)
        mapped -= self._non_operating_above_the_operating_profit(doc, ctx)
        mapped -= self._enforce_containment(doc, ontology, ctx)
        mapped -= self._unfile_equity_statement_lumps(doc, ctx)
        self._check_equivalence(doc, ontology, ctx)
        # Escalating over the same declarations: containment above handled components printed on
        # the FACE; this handles components itemised in a cited DISCLOSURE; sole-components below
        # handles a subtotal with one declared child and nothing evidencing a split. Order matters —
        # a parent this pass decomposes has children filed by the time the last one looks, which is
        # exactly the condition that makes it decline.
        mapped += self._split_from_disclosure(doc, ontology, matcher, ctx)
        mapped += self._infer_sole_components(doc, ontology, ctx)
        self._bind_parents_by_their_sub_line_items(doc, ctx)
        self._adopt_template_roles(doc, ctx)
        self._carve_breakdowns_beside_their_total(doc, ctx)
        self._mark_breakdowns_of_their_own_total(doc, ctx)

        # THE MAPPER MAKES NO CALLS, so there is nothing to roll up and `ctx.llm_calls` is left
        # exactly as this stage found it. Reported rather than dropped silently: this stage used to
        # be the only one in the pipeline that spent tokens, and a reader who remembers that has to
        # be told the number is zero BY DESIGN and not because a run failed to reach the provider.
        if ctx.llm_calls != _calls_base:  # pragma: no cover - defensive
            ctx.log(f"map_line_items:unexpected_provider_calls={ctx.llm_calls - _calls_base}")
        ctx.log(f"map_line_items:mapped={mapped}/{len(doc.line_items)} llm_calls=0(deterministic)")
        # Named routes, not just a count: "the banner corrected 4 answers" is not reviewable, while
        # "pl_profit_for_the_year -> pl_total_comprehensive_income_for_the_year" is the one line of
        # the run record that says which figure moved and why.
        if matcher.usage["family_resolved"]:
            ctx.log(f"map_line_items:section_reroutes={matcher.usage['family_resolved']}"
                    f" routes={','.join(matcher.usage['family_routes'])}")
        if matcher.usage["computed_refused"]:
            # Rows whose caption named a concept the framework computes. Logged because the
            # alternative the mapper used to take — filing the figure on the nearest neighbouring
            # subtotal — showed up nowhere at all, and the statement still tied.
            ctx.log(f"map_line_items:computed_concept_rows={matcher.usage['computed_refused']}")
        if matcher.usage["confusable_ties"]:
            # `binding.order` step 6: answered with both candidates and a review flag rather than a
            # pick. Counted here because "the mapper declined N rows on purpose" reads very
            # differently from "the mapper failed on N rows".
            ctx.log(f"map_line_items:confusable_ties={matcher.usage['confusable_ties']}")
        return doc

    @staticmethod
    def _pl_face(doc: DocumentModel, statement_of) -> list:
        """The income statement's printed rows in print order, without the set it does not read."""
        from app.services.statement_sets import SET_NOT_READ_FLAG

        return sorted((li for li in doc.line_items
                       if li.printed_in is not PrintedIn.NOTES
                       and statement_of(li) == "profit_and_loss"
                       and not any(str(f).startswith(SET_NOT_READ_FLAG)
                                   for f in li.confidence.flags)),
                      key=lambda li: li.ordinal)

    @staticmethod
    def _revenue_block_parts(doc: DocumentModel, ontology, statement_of,
                             ctx: PipelineContext) -> int:
        """Rows printed in the REVENUE BLOCK are the face's revenue, bound to its face part.

        An income statement that prints its revenue as several rows and no revenue total — a
        lessor-lender's interest income, lease revenue and contract revenue, less the taxes levied on
        them — prints its revenue block between the top of the statement and the cost of sales.
        MEASURED on 远东宏信 (Far East Horizon) 2024: "Interest income" 21,182,108, "Revenue from
        operating leases" 6,350,698, "Revenue from contracts with customers" 10,353,429 and "Tax and
        surcharges" (137,079), then "Cost of sales". Its note 5 prints the same four rows and "Total
        revenue" 37,749,156, which is what Sales(Revenues) reads (rung P1). Only the third row was
        the face's revenue part; the interest income was bound to Interest Income and the other two
        were swept into Other Operating Expenses, so all three were counted a second time beside
        the revenue that already holds them — the computed profit before tax came out 28,314,942
        against a printed 8,021,363.

        The block is what is printed CONTIGUOUSLY with a row already bound to the face's revenue
        part, on its page: down to the cost of sales — which must be reached, or this is not a
        revenue block and nothing is bound — and up to the head of the statement. Each row taken
        carries a figure; a subtotal, a heading or a figureless row ends the walk, and a row bound
        to other income refuses the block. A statement printing one revenue row directly above its
        cost of sales (every other HKFRS face in the corpus) has an empty block and nothing moves.
        """
        keys = {m.canonical_key for m in getattr(ontology, "mappings", None) or ()}
        if _REVENUE_PART not in keys or _COST_OF_SALES not in keys:
            return 0
        face = MapOntologyStage._pl_face(doc, statement_of)

        def figured(li) -> bool:
            return any((ev.value if ev.value is not None else ev.value_raw) not in (None, 0)
                       for ev in (li.values or {}).values())

        # A ROW THE REVENUE PART ITSELF EXCLUDES ends the walk too. Nestle 2025 (p5) prints
        # "Sales 89,490" and then "Other revenue 395" above the cost of goods sold; the part's own
        # `exclude_criteria` names "Other revenue", and the walk took it into revenue anyway
        # (89,885 against the 89,490 printed). The row falls to its own line or the residual.
        part = next((m for m in getattr(ontology, "mappings", None) or ()
                     if m.canonical_key == _REVENUE_PART), None)
        refused_names = [normalize_label(str(c)) for c in (getattr(part, "exclude", None) or ())
                         if str(c).strip()]
        refused_hints = [h for h in (getattr(part, "exclude_hints", None) or ()) if h]

        def excluded(li) -> bool:
            raw = li.source_label or ""
            norm = normalize_label(raw)
            if any(n and (norm == n or norm.startswith(n + " ")) for n in refused_names):
                return True
            return any(re.search(h, t, re.IGNORECASE) for h in refused_hints
                       for t in (raw.lower(), norm))

        # A NUMBERED SPINE LINE OR A PRINTED TOTAL ends it too, whatever role the reader gave it:
        # Kweichow Moutai 2025 (sheet 81) prints "I. Total operating revenue" over "Including:
        # Operating revenue" and "Interest income", then "II. Total operating cost" over "Including:
        # Operating cost". Read as rows of the block, both totals and the column-heading line above
        # them were bound to the face's revenue.
        def ends_walk(li) -> bool:
            return (li.role is not LineRole.LINE or not figured(li)
                    or bool(_SPINE_OR_TOTAL.match(li.source_label or "")))

        # The excluded row is refused only where it is printed directly above the cost of sales
        # (Nestle). Elsewhere — UCB 2025 (p190) prints 'Other revenue' between 'Royalty income and
        # fees' and its 'Revenue' total — the printed total takes it as one of its parts below.
        _next = {id(a): b for a, b in zip(face, face[1:]) if _page_of(a) == _page_of(b)}

        def nxt(li):
            return _next.get(id(li))

        taken: list = []
        for i, anchor in enumerate(face):
            if anchor.canonical_key != _REVENUE_PART:
                continue
            page = _page_of(anchor)
            block: list = []
            reached = None
            refused_row = None
            for li in face[i + 1:i + 2 + _REVENUE_BLOCK_MAX]:
                if _page_of(li) != page:
                    break
                if li.canonical_key == _COST_OF_SALES:
                    reached = li
                    break
                if refused_row is not None:
                    break
                # Another row bound to the revenue part ends the walk: it is an anchor of its own
                # (a printed revenue total takes the rows above it as its parts, below). Lucky
                # Cement 2026 (p288): from 'Gross Revenue' the walk took 'Less: Sales tax',
                # 'Rebates' and 'Net revenue' itself as revenue rows.
                if (ends_walk(li) or li.canonical_key in _NOT_REVENUE
                        or li.canonical_key == _REVENUE_PART):
                    break
                if not li.canonical_key and excluded(li) and nxt(li) is not None \
                        and nxt(li).canonical_key == _COST_OF_SALES:
                    refused_row = li
                    continue
                block.append(li)
            if refused_row is not None:
                # The excluded row printed directly above the cost of sales is the other operating
                # income it says it is, inside the operating profit as printed; anywhere else it is
                # left to the rules below (a printed revenue total above it takes it as its part).
                if reached is not None and _OTHER_OPERATING_INCOME in keys:
                    refused_row.canonical_key = _OTHER_OPERATING_INCOME
                    refused_row.confidence.method = MappingMethod.RULE.value
                    refused_row.confidence.flags.append(
                        f"{REVENUE_BLOCK_FLAG}:refused:{_OTHER_OPERATING_INCOME}")
                    ctx.log(f"map_line_items:revenue_block_refused "
                            f"{(refused_row.source_label or '')[:40]!r} -> {_OTHER_OPERATING_INCOME}")
                continue
            if reached is None:
                # A PRINTED REVENUE TOTAL WITH A REVENUE ROW BOUND ABOVE IT is the revenue even where
                # the walk reaches no cost of sales: Toyota 2026 (p163) prints 'Sales of products'
                # and 'Financial services' over 'Total sales revenues', with its costs in rows the
                # set does not name. Both bound rows on the line were added (96,550,901 against
                # the 50,684,952 printed); the rows above the total are its parts.
                if _PRINTED_REVENUE_TOTAL.match(normalize_label(anchor.source_label or "")):
                    above = []
                    for li in reversed(face[:i]):
                        if (_page_of(li) != page or ends_walk(li) or li.canonical_key in _NOT_REVENUE
                                or len(above) >= _REVENUE_BLOCK_MAX):
                            break
                        above.append(li)
                    if any(li.canonical_key == _REVENUE_PART for li in above):
                        for li in above:
                            if (getattr(li, "parent_id", None) is None
                                    and li.canonical_key in (None, _REVENUE_PART)):
                                li.canonical_key = None
                                li.parent_id = anchor.id
                                li.confidence.flags.append(f"component_of:{_REVENUE_PART}")
                        ctx.log(f"map_line_items:components_of_printed_revenue_total "
                                f"{(anchor.source_label or '')[:40]!r} rows={len(above)}")
                continue
            if block and _totals_its_rows(reached, block):
                # THE ROWS ABOVE THE COST OF SALES ARE ITS OWN PARTS, not revenue. Phoenix
                # Beverages 2025 (p129) prints "Revenue 13 400 370", "Manufacturing costs
                # (5 619 017)", "Excise and other specific duties (3 689 224)" and their total
                # "Cost of sales (9 308 241)": both cost rows were taken as revenue, and the face's
                # revenue part came to 4,092,129 — its gross profit.
                #
                # …AND THEY ARE INSIDE THE COST OF SALES, so they are recorded as its breakdown
                # (`parent_id`, as `row_reconstruct` records a total printed after its
                # components), which the residual refuses as an "of which" breakdown. Left
                # unclaimed they were swept into Other Operating Expenses beside the cost of sales
                # that already holds them: operating profit (8,119,732) against 1,188,509 printed,
                # exactly 9,308,241 short (measured on the first version of this rule).
                for li in block:
                    if li.canonical_key or getattr(li, "parent_id", None) is not None:
                        continue
                    li.parent_id = reached.id
                    li.confidence.flags.append(f"component_of:{_COST_OF_SALES}")
                    ctx.log(f"map_line_items:component_of_cost_of_sales "
                            f"{(li.source_label or '')[:40]!r}")
                block = []
            refused = False
            # A PRINTED TOTAL IS NOT A ROW OF THE BLOCK IT TOTALS. Where the anchor's caption says
            # it is the revenue's total or its net figure — "Total Revenue" (AstraZeneca 2025,
            # p.127) over Product Sales, Alliance Revenue and Collaboration Revenue; "Net revenue"
            # (Lucky Cement 2026, p.288) under Gross revenue less sales tax and rebates — the rows
            # printed above it are its components. Bound to the same part, they were published
            # one at a time (55,573 against the 58,739 printed) or added to the total they make up.
            # They are recorded as its breakdown (`parent_id`), which the residual refuses as an
            # "of which" breakdown, and the anchor alone is the face's revenue.
            if _PRINTED_REVENUE_TOTAL.match(normalize_label(anchor.source_label or "")):
                above = []
                for li in reversed(face[:i]):
                    if _page_of(li) != page or ends_walk(li) or len(above) >= _REVENUE_BLOCK_MAX:
                        break
                    if li.canonical_key in _NOT_REVENUE:
                        above = []
                        break
                    above.append(li)
                for li in above:
                    if getattr(li, "parent_id", None) is None and li.canonical_key in (None, _REVENUE_PART):
                        if li.canonical_key == _REVENUE_PART:
                            li.canonical_key = None
                        li.parent_id = anchor.id
                        li.confidence.flags.append(f"component_of:{_REVENUE_PART}")
                if above:
                    ctx.log(f"map_line_items:components_of_printed_revenue_total "
                            f"{(anchor.source_label or '')[:40]!r} rows={len(above)}")
                taken += [li for li in block if li.canonical_key != _REVENUE_PART]
                continue
            for li in reversed(face[:i]):
                if _page_of(li) != page or ends_walk(li) or len(block) >= _REVENUE_BLOCK_MAX:
                    break
                if li.canonical_key in _NOT_REVENUE:
                    refused = True
                    break
                block.append(li)
            if refused:
                continue
            taken += [li for li in block if li.canonical_key != _REVENUE_PART]
        fresh = 0
        for li in taken:
            was = li.canonical_key
            fresh += not was
            li.canonical_key = _REVENUE_PART
            li.confidence.method = MappingMethod.RULE.value
            li.confidence.flags.append(REVENUE_BLOCK_FLAG + (f":from:{was}" if was else ""))
        if taken:
            ctx.log(f"map_line_items:revenue_block_parts={len(taken)} "
                    + ", ".join(f"{(li.source_label or '')[:40]!r}" for li in taken))
        return fresh

    @staticmethod
    def _revenue_rows_above_their_printed_total(doc: DocumentModel, ontology, statement_of,
                                                ctx: PipelineContext) -> int:
        """Revenue rows printed above a revenue total that binds nothing are the revenue's parts.

        Stage S8 (cause I8). Ryanair 2026 (p274) prints its revenue under an 'Operating revenues'
        heading as 'Scheduled revenues' 10,556.0 / 9,229.8 and 'Ancillary revenues' 4,988.3 /
        4,718.7, then 'Total operating revenues' 15,544.3 / 13,948.5. No caption bound the face's
        revenue part, so the two rows were swept into Other Operating Expenses and the revenue line
        was empty; with the required parts of the profit lines (S6), operating profit, profit
        before tax and profit for the year were empty too.

        The revenue is a formula of what the face prints: the rows are bound to the face's revenue
        part, which adds them, and the printed total stays unbound — it is the check, never the
        figure. All of it must hold, or nothing moves: no row of the income statement's page is
        bound to the revenue part already; the total's caption says it is the revenue's total
        (`_PRINTED_REVENUE_TOTAL`); two to six figured line rows directly above it on its page,
        each captioned as revenue, sales or turnover and none as a cost; and the total prints
        exactly their sum in every slot it prints.
        """
        keys = {m.canonical_key for m in getattr(ontology, "mappings", None) or ()}
        if _REVENUE_PART not in keys:
            return 0
        face = MapOntologyStage._pl_face(doc, statement_of)
        bound_pages = {_page_of(li) for li in face if li.canonical_key == _REVENUE_PART}

        def figured(li) -> bool:
            return any((ev.value if ev.value is not None else ev.value_raw) not in (None, 0)
                       for ev in (li.values or {}).values())

        taken: list = []
        for i, total in enumerate(face):
            if total.canonical_key and total.canonical_key in keys:
                continue
            page = _page_of(total)
            if page is None or page in bound_pages:
                continue
            if not _PRINTED_REVENUE_TOTAL.match(normalize_label(total.source_label or "")):
                continue
            above: list = []
            for li in reversed(face[:i]):
                if (_page_of(li) != page or li.role is not LineRole.LINE or not figured(li)
                        or len(above) >= _REVENUE_BLOCK_MAX):
                    break
                above.append(li)
            above.reverse()
            # The run ends at the first row that is not revenue: only the revenue rows next to
            # the total are its parts.
            while above and not _REVENUE_ROW.search(normalize_label(above[0].source_label or "")):
                above.pop(0)
            if (len(above) < 2
                    or any(not _REVENUE_ROW.search(normalize_label(li.source_label or ""))
                           or _COST_WORD.search(normalize_label(li.source_label or ""))
                           or (li.canonical_key and li.canonical_key != "is_pl__other_operating_expenses")
                           for li in above)):
                continue
            if not _totals_its_rows(total, above) or not all(
                    abs(v - sum((_slot_figures(li).get(k, Decimal(0)) for li in above),
                                Decimal(0))) == 0
                    for k, v in _slot_figures(total).items()):
                continue
            taken += above
            bound_pages.add(page)
            total.confidence.flags.append(f"printed_total_of:{_REVENUE_PART}")
            ctx.log(f"map_line_items:revenue_rows_above_printed_total "
                    f"{(total.source_label or '')[:40]!r} rows={len(above)}")
        for li in taken:
            was = li.canonical_key
            li.canonical_key = _REVENUE_PART
            li.confidence.method = MappingMethod.RULE.value
            li.confidence.flags.append(REVENUE_BLOCK_FLAG + (f":from:{was}" if was else ""))
        return len(taken)

    @staticmethod
    def _owners_subtotal_alone(doc: DocumentModel, ontology, statement_of,
                               ctx: PipelineContext, matcher=None) -> int:
        """The owners' equity printed as ONE row, on a face printing no owners' component, is a part.

        Stage S8 (cause owners-equity-subtotal-has-no-line). ICL 2025 (il) prints 'Total
        shareholders' equity' 5,983 / 5,724, 'Non-controlling interests' 260 / 263 and 'Total
        equity' 6,243 / 5,987 — no share capital, no reserve, no retained earnings. The owners' row
        bound the total-equity line beside the real total, and the computed total equity was the
        non-controlling interests alone, 260 / 263. Equinor 2025 (no) prints 'Shareholders' equity'
        40,424 over its non-controlling interests the same way.

        THE USER'S RULE DECIDES THE SCOPE (plan conflict C-13). Where the face prints the owners'
        components, the owners' subtotal is their sum — a check, and taking it as a figure would be
        a plug that closes equity to print. So the row is bound to `sub__face_owners_equity` (the
        part Other Equity's cascade reads) ONLY where, on its page and basis, no other row of the
        equity section prints a figure except the non-controlling interests and the total equity.
        A row the matcher bound to the total equity moves only when ANOTHER row of the same page
        and basis is bound to the total equity as well (ICL's 'Total equity'); a face that prints
        'Total shareholders' equity' as its only total keeps it as the total.
        """
        keys = {m.canonical_key for m in getattr(ontology, "mappings", None) or ()}
        if _OWNERS_PART not in keys:
            return 0
        from app.services.mapping import section_of_row

        # The set's own total-equity line (`section_totals`); the HK key where no matcher is given.
        total_equity = next((k for k, v in (section_totals(matcher)[0] if matcher is not None
                                            else {}).items() if v == "equity"), _TOTAL_EQUITY)

        face = sorted((li for li in doc.line_items
                       if li.printed_in is PrintedIn.FACE
                       and statement_of(li) == "balance_sheet"), key=lambda li: li.ordinal)
        groups: dict[tuple, list] = {}
        for li in face:
            page = _page_of(li)
            for basis in _bases_of(li):
                groups.setdefault((page, basis), []).append(li)
        moved: dict = {}
        for (page, basis), rows in groups.items():
            if page is None:
                continue
            candidates = [li for li in rows
                          if _OWNERS_SUBTOTAL.match(normalize_label(li.source_label or ""))
                          and li.role is not LineRole.HEADER
                          and li.canonical_key in (None, total_equity)]
            if len(candidates) != 1:
                continue
            owners = candidates[0]
            totals = [li for li in rows if li.canonical_key == total_equity and li is not owners]
            if owners.canonical_key == total_equity and not totals:
                continue
            if not totals:
                continue
            others = [li for li in rows
                      if li is not owners and li not in totals
                      and li.canonical_key != _MINORITY_EQUITY
                      and (section_of_row(li) == "equity"
                           or (li.canonical_key or "").startswith("bs_equity__"))
                      and any(ev.value not in (None, 0) and
                              str(getattr(ev.basis, "value", ev.basis)) == basis
                              for ev in (li.values or {}).values())]
            if others:
                continue
            moved[owners.id] = owners
        for li in moved.values():
            was = li.canonical_key
            li.canonical_key = _OWNERS_PART
            li.confidence.method = MappingMethod.RULE.value
            li.confidence.flags.append(OWNERS_ALONE_FLAG + (f":from:{was}" if was else ""))
            ctx.log(f"map_line_items:owners_subtotal_alone {(li.source_label or '')[:50]!r}"
                    + (f" (was {was})" if was else ""))
        return sum(1 for li in moved.values())

    @staticmethod
    def _closing_total_once(doc: DocumentModel, ontology, matcher, statement_of,
                            ctx: PipelineContext) -> int:
        """The profit for the year is bound once per basis, where the income statement prints it.

        A statement of comprehensive income printed on its own page opens with the profit for the
        year it starts from. Where the income statement's own row was bound, that copy is the same
        figure and stays unbound — two rows on one line are summed. But BYD Electronic prints its
        profit for the year only as the heading over "Attributable to owners of the parent"
        (row context reads it as the owners' row's subheading), so the comprehensive-income copy
        "PROFIT FOR THE YEAR 年度溢利" is the only row printing it — and the stale attribution banner
        it inherits made the matcher refuse it. For a basis no bound row covers, the first unbound
        row whose caption is the line's own (matched with no section) is bound to it.
        """
        keys = {m.canonical_key for m in getattr(ontology, "mappings", None) or ()}
        if _CLOSING_TOTAL not in keys:
            return 0
        face = MapOntologyStage._pl_face(doc, statement_of)
        covered: set = set()
        for li in face:
            if li.canonical_key == _CLOSING_TOTAL:
                covered |= _bases_of(li)
        from app.services.equity_matrix import MOVEMENT_FLAG

        bound = 0
        for li in face:
            if li.canonical_key or li.role is LineRole.HEADER or not (_bases_of(li) - covered):
                continue
            if any(MOVEMENT_FLAG in (ev.confidence.flags or ()) for ev in li.values.values()):
                # A MOVEMENT READ DOWN THE RETAINED-PROFITS COLUMN is the owners' share, under the
                # banner that keeps it off the income statement (`equity_matrix._MOVEMENT_SECTION`)
                # — which matching "with no section" here would step round. MEASURED on Lai Sun
                # Garment 2024/25 once the company's movements (p350) were no longer added into
                # the group's: "Loss for the year" carried a company slot no income-statement row
                # covered, was bound to the profit for the year, and brought the group's owners'
                # share (1,675,589) in beside the printed loss — the rollup failed by exactly it.
                continue
            res = matcher.match(li.source_label, statement="profit_and_loss", section=None)
            if res is None or res.canonical_key != _CLOSING_TOTAL or not _apply_result(li, res):
                continue
            li.confidence.flags.append("closing_total_bound_once")
            covered |= _bases_of(li)
            bound += 1
            ctx.log(f"map_line_items:closing_total_bound_once {_CLOSING_TOTAL} <- "
                    f"{(li.source_label or '')[:60]!r} (no other row prints it on this basis)")
        return bound

    @staticmethod
    def _nci_from_the_profit_attribution(doc: DocumentModel, statement_of,
                                         ctx: PipelineContext) -> int:
        """The non-controlling interests' share of PROFIT is read once per basis, from the
        attribution of the profit for the year. Returns rows released.

        LVMH 2025 binds 'Minority interests' from the profit attribution (p337) and again from the
        comprehensive income's (p338); Nokia 2025 the same (p199, p200); STC 2025 (p106) prints the
        same 306,915 under 'Net profit from continuing operations attributable to' and under 'Net
        profit attributable to', on one page, so it was added twice. A row printed after a total
        comprehensive income line that follows the first NCI row is the comprehensive income's
        share; a later row printing the same figures as an earlier one on its page is the same
        share printed again. Both are recorded as breakdowns (`parent_id`), never added.

        THE ACTIVE SET'S OWN ATTRIBUTION LINES (`normalize.sign_keys`, roles ``nci_share`` and
        ``owners_share``), and the owners' share the same way: the Hong Kong key alone did nothing
        on Ind AS. HCLTech 2025-26 (consolidated, sheet 375) prints 'Profit (loss) for the year
        attributable to' Owners 16,642 / NCI 10, 'Other comprehensive income for the year
        attributable to' Owners 3,705 / NCI 4 and 'Total comprehensive income for the year
        attributable to' Owners 20,347 / NCI 14: all six bound the two profit lines, and the
        non-controlling interests' share came to 28 against a printed 10 (the attribution headings
        are not rows of their own there). An attribution prints the owners' share and the
        non-controlling interests' share as a pair, so a share's row printed after a row of the
        OTHER share that follows its first row opens the next attribution, and is released as one
        after the total comprehensive income is. A set that names no owners' line (Hong Kong: the
        owners' profit is the profit-for-the-year line) reads as before.
        """
        from app.stages.normalize import sign_keys

        released = 0
        nci, owners = set(sign_keys(ctx, "nci_share")), set(sign_keys(ctx, "owners_share"))
        for share_keys, other in ((nci, owners), (owners, nci)):
            if share_keys:
                released += MapOntologyStage._one_share_per_attribution(
                    doc, statement_of, ctx, share_keys, other)
        return released

    @staticmethod
    def _one_share_per_attribution(doc: DocumentModel, statement_of, ctx: PipelineContext,
                                   share_keys: set, other: set) -> int:
        """`_nci_from_the_profit_attribution` for one share's lines."""
        face = sorted((li for li in doc.line_items
                       if li.printed_in is PrintedIn.FACE
                       and statement_of(li) == "profit_and_loss"), key=lambda li: li.ordinal)
        released = 0
        for key in sorted(share_keys):
            for basis in sorted({b for li in face for b in _bases_of(li)}):
                rows = [li for li in face if li.canonical_key == key and basis in _bases_of(li)]
                if len(rows) < 2:
                    continue
                first = rows[0]
                tci = [li for li in face if basis in _bases_of(li) and li.ordinal > first.ordinal
                       and (li.canonical_key == "sub__total_comprehensive_income"
                            or _TCI_ROW.match(normalize_label(li.source_label or "")))]
                # …or the other share's row printed after the first: the next attribution opens.
                # fix-all r4 lane D — A SET WITH NO OWNERS' LINE (Hong Kong: the owners' profit is
                # the formula's) reads the other share by the owners' CAPTION. HCLTech 2025-26
                # (sheets 374-375) prints three pairs under the total comprehensive income, the
                # profit's, the OCI's and the total comprehensive income's, and on the Hong Kong set
                # all three 'Non-controlling interest' rows (10, 4, 14) bound its one line.
                paired = [li for li in face if basis in _bases_of(li) and li.ordinal > first.ordinal
                          and (li.canonical_key in other
                               or (not other and li.canonical_key not in share_keys
                                   and OWNERS_SHARE_ROW.search(li.source_label or "")))]
                cuts = [c for c in (tci[0].ordinal if tci else None,
                                    paired[0].ordinal if paired else None) if c is not None]
                cut = min(cuts) if cuts else None

                def figures(li, basis=basis):
                    return {p: v for (b, p), v in _slot_figures(li).items() if b == basis}

                for li in rows[1:]:
                    again = any(_page_of(e) == _page_of(li) and figures(e) == figures(li)
                                for e in rows if e.ordinal < li.ordinal and e.canonical_key == key)
                    if not ((cut is not None and li.ordinal > cut) or again):
                        continue
                    li.canonical_key = None
                    li.parent_id = first.id
                    li.confidence.flags.append("nci_not_the_profit_attribution")
                    released += 1
                    ctx.log(f"map_line_items:nci_not_the_profit_attribution ({key}) "
                            f"{(li.source_label or '')[:40]!r} page={_page_of(li)} "
                            f"({'printed again' if again else 'under the comprehensive income'})")
        return released

    @staticmethod
    def _one_total_per_printing(doc: DocumentModel, ontology, ctx: PipelineContext) -> int:
        """A total bound by two rows of ONE printing with different figures is the last of them.

        Two rows on one line are added. That is right for the parts of a line and wrong for a
        TOTAL, which a statement prints once: an earlier row bound to it is a block total or a part
        printed above it. MEASURED: BHP 2026 (p131) binds 'Income tax expense' (7,991) and 'Total
        taxation expense' (9,388) to the tax line, which then held 17,379; LATAM 2025 (p6) binds the
        two block totals of its OCI and 'Total Other comprehensive income (loss)' 205,540 to the
        total OCI line (the check read 410,418); Nokia 2025 (p201) binds 'Total shareholders'
        equity' 20,967 and 'Total equity' 21,058 to total equity (the rollup check read 42,025).

        For a line the template calls a subtotal or a total, the face rows bound to it in one
        printed statement (`residual._printing_of`, not the page alone — two statements can share
        a page) and on one basis, where two of them print different figures in a column both
        print: the last printed row keeps the line. Each earlier one is recorded as its breakdown
        (`parent_id`, which the residual refuses as an "of which" breakdown). An owners' subtotal
        printed above the total equity is released the same way: where the face prints the owners'
        components it is their sum, a check (`_owners_subtotal_alone` has already moved the one a face
        prints with no component). Returns rows released.
        """
        from app.services.rollups import node_roles
        from app.stages.residual import _printing_of, _printings

        template = getattr(ctx, "template_def", None) or getattr(ctx, "template", None)
        if hasattr(template, "model_dump"):
            template = template.model_dump(mode="json")
        roles = node_roles(template or {})
        totals = {k for k, r in roles.items() if (r or "").lower() in ("subtotal", "total")}
        if not totals:
            return 0
        # A subtotal the template marks `printed_alone_is_the_line` is a line a filing may print as
        # ONE row or as its parts, each bound to the line because the template has no finer key
        # for them (ICON: 'Revenue from Sale of Products' and '… of Services' both reach
        # pl_icon__gross_sales_total; 'Cost of materials consumed' and 'Purchases of stock-in-trade'
        # both reach pl_icon__raw_materials). Those rows are the line's parts and are added. Only a
        # last row printed AS a total ('Total taxation expense' below 'Income tax expense', BHP)
        # makes the earlier ones its breakdown.
        from app.services.rollups import calculated_nodes
        from app.stages.residual import _reads_as_total
        row_or_parts = {k for k, node in calculated_nodes(template or {}).items()
                        if k in totals and (node.get("rollup") or {}).get("printed_alone_is_the_line")}
        printings = _printings(doc)
        groups: dict = {}
        for li in doc.line_items:
            if li.printed_in is not PrintedIn.FACE or li.canonical_key not in totals:
                continue
            where = _printing_of(li, printings)
            for basis in _bases_of(li):
                groups.setdefault((li.canonical_key, where, basis), []).append(li)
        released = 0
        done: set = set()
        for (key, where, basis), rows in groups.items():
            if len(rows) < 2:
                continue
            rows.sort(key=lambda li: li.ordinal)
            last = rows[-1]
            if key in row_or_parts and not (
                    last.role in (LineRole.SUBTOTAL, LineRole.TOTAL)
                    or _reads_as_total(last.source_label or "") is not None):
                continue

            def figures(li, basis=basis):
                return {p: v for (b, p), v in _slot_figures(li).items() if b == basis}

            keep = figures(last)
            for li in rows[:-1]:
                if li.id in done or li.canonical_key != key:
                    continue
                mine = figures(li)
                common = set(mine) & set(keep)
                if not common or all(mine[p] == keep[p] for p in common):
                    continue
                done.add(li.id)
                li.canonical_key = None
                li.parent_id = last.id
                li.confidence.flags.append(f"{ONE_TOTAL_FLAG}:{key}")
                li.confidence.flags.append(f"component_of:{key}")
                released += 1
                ctx.log(f"map_line_items:one_total_per_printing {key} kept "
                        f"{(last.source_label or '')[:40]!r}; released "
                        f"{(li.source_label or '')[:40]!r}")
        return released

    @staticmethod
    def _bind_cash_flow_foot(doc: DocumentModel, ontology, matcher, statement_of,
                             ctx: PipelineContext) -> int:
        """The opening, closing and exchange rows of a cash flow foot, proved by its arithmetic —
        see `cash_flow_foot`. Returns rows bound."""
        keys = {m.canonical_key for m in getattr(ontology, "mappings", None) or ()}
        if not {_BEG_CASH, _END_CASH, _FX_CASH} <= keys:
            return 0
        bound = cash_flow_foot(doc, matcher, statement_of)
        n = 0
        for li in doc.line_items:
            key = bound.get(li.id)
            if not key or li.canonical_key:
                continue
            li.canonical_key = key
            li.confidence.method = MappingMethod.RULE.value
            li.confidence.mapping = 0.9
            li.confidence.flags.append(f"{CASH_FOOT_FLAG}:{key}")
            n += 1
            ctx.log(f"map_line_items:cash_flow_foot {key} <- {(li.source_label or '')[:60]!r}")
        return n

    @staticmethod
    def _the_total_printed_below_its_part(doc: DocumentModel, ctx: PipelineContext) -> int:
        """A caption bound to a subtotal twice on one face, the lower printing the upper plus the
        rest of a total the template builds from it, is that total. Returns rows rebound.

        "Total shareholders' equity" is the US GAAP set's caption for the owners' equity — the
        line before noncontrolling interests — and it is right for the filer that prints no
        noncontrolling interest, or prints it after a total of its own. Walmart's FY2025 balance
        sheet prints both: "Total Walmart shareholders' equity 91,013 / 83,861", "Nonredeemable
        noncontrolling interest 6,408 / 6,488", "Total shareholders' equity 97,421 / 90,349". Both
        totals bound the owners' line, two rows on one line are summed, and the run published
        owners' equity 188,434 with total equity empty; with a model, total equity took the owners'
        91,013.

        The page proves which is which. Where a template total P sums a subtotal K with other lines,
        and K is claimed by two rows of one printed block with rows of P's other lines between them,
        the lower row is P's when, in every column it prints, it equals the upper row plus those
        rows — K's figure and the parts that build P from it, printed in order. Nothing is moved on
        a caption alone, nor where P is already bound on that block.
        """
        template = getattr(ctx, "template_def", None) or getattr(ctx, "template", None)
        if hasattr(template, "model_dump"):
            template = template.model_dump(mode="json")
        from itertools import pairwise

        from app.services.rollups import calculated_nodes

        totals: dict[str, list[tuple[str, list[str]]]] = {}
        for key, node in calculated_nodes(template or {}).items():
            rollup = node.get("rollup") or {}
            children = list(rollup.get("children") or [])
            if (rollup.get("op") or "sum") != "sum" or len(children) < 2:
                continue
            for child in children:
                totals.setdefault(child, []).append((key, [c for c in children if c != child]))
        if not totals:
            return 0
        tol = Decimal(str(ctx.settings.extraction.recon_abs_tolerance))
        by_page: dict[int, list] = {}
        for li in doc.line_items:
            page = _page_of(li)
            if page is not None and li.canonical_key:
                by_page.setdefault(page, []).append(li)

        def figures(li) -> dict:
            return {(v.basis, v.period_label): v.value for v in li.values.values()
                    if v.value is not None}

        rebound = 0
        for page, rows in sorted(by_page.items()):
            rows.sort(key=lambda li: li.ordinal)
            for key, parents in totals.items():
                claimed = [i for i, li in enumerate(rows) if li.canonical_key == key]
                if len(claimed) < 2:
                    continue
                for upper, lower in pairwise(claimed):
                    for parent, others in parents:
                        if any(li.canonical_key == parent and _bases_of(li) & _bases_of(rows[lower])
                               for li in rows):
                            continue
                        between = [li for li in rows[upper + 1:lower] if li.canonical_key in others]
                        if not between:
                            continue
                        top, below = figures(rows[upper]), figures(rows[lower])
                        parts = [figures(li) for li in between]
                        if not below or any(
                                col not in top or any(col not in p for p in parts)
                                or abs(top[col] + sum(p[col] for p in parts) - value) > tol
                                for col, value in below.items()):
                            continue
                        li = rows[lower]
                        li.canonical_key = parent
                        li.confidence.flags.append(f"total_printed_below_its_part:{key}")
                        rebound += 1
                        ctx.log(f"map_line_items:total_printed_below_its_part {parent} <- "
                                f"{(li.source_label or '')[:50]!r} (page {page}: equals "
                                f"{key} above it plus {','.join(b.canonical_key for b in between)})")
                        break
        return rebound

    @staticmethod
    def _unexplained_columns(parent, children: list, tol: Decimal) -> list[str]:
        """The columns where the printed components do not account for the aggregate.

        ``global_rules.parent_child_allocation`` says to subtract "only on explicit inclusion
        wording, hierarchy, reconciliation or arithmetic support", and the ARITHMETIC is the one of
        those four this stage can actually test: does the aggregate equal the sum of the components
        printed around it? Compared per (basis, period) column and only beyond
        ``recon_abs_tolerance``, because the same figure rounded in two places is not a disagreement.

        A column no component carries a figure in is skipped rather than reported: there is nothing
        to compare, not a disagreement of the whole aggregate.

        A column is its (basis, period label): the value's key also carries the date its heading
        printed, and a component read from a page headed "2024" has none where the aggregate's
        "31 December 2024" has one.
        """
        out: list[str] = []
        for col, pv in parent.values.items():
            if pv.value is None:
                continue
            slot = (pv.basis, pv.period_label)
            got = [ev.value for li in children for ev in li.values.values()
                   if (ev.basis, ev.period_label) == slot and ev.value is not None]
            if not got:
                continue
            if abs(pv.value - sum(got)) > tol:
                out.append(col)
        return out

    @staticmethod
    def _printed_beside(parent, children: list, rows: list, tol: Decimal) -> str | None:
        """The caption of a face row proving the aggregate and its components are SIBLINGS, or None.

        A containment declaration says the aggregate HOLDS its components ("Reserves" is every
        reserve, retained profits included), and that is how a Hong Kong face prints it: one
        undifferentiated 'Reserves 儲備' line, broken down in the statement of changes in equity.
        A face can also print the aggregate's caption BESIDE a component, and then it holds the
        rest and not that one. MEASURED ON PETROCHINA 2024 (IFRS, RMB million): Share capital
        183,021, Retained earnings 987,271, Reserves 344,840 and then TOTAL EQUITY ATTRIBUTABLE TO
        OWNERS OF THE COMPANY 1,515,132 — the three added together. Unfiling 'Reserves' because
        Retained Profits was printed took 344,840 / 348,365 out of Total Equity & Reserves
        (1,364,783 published against a printed 1,709,623).

        The proof is the filing's own arithmetic, the support ``parent_child_allocation`` asks for:
        a later row on the SAME page whose figure, in every column the aggregate prints, is the sum
        of one unbroken run of the rows above it that includes the aggregate AND every component
        printed on that page. A contained component cannot pass — counted beside the aggregate that
        already holds it, it is counted twice and the run overshoots the printed total. Components
        printed on another page (the statement of changes in equity) are never siblings.
        """
        page = _page_of(parent)
        if page is None:
            return None
        bases = _bases_of(parent)
        kids = [c for c in children if _bases_of(c) & bases]
        if not kids or any(_page_of(c) != page for c in kids):
            return None
        cols = [(ev.basis, ev.period_label) for ev in parent.values.values()
                if ev.value is not None and ev.basis in bases]
        if not cols:
            return None

        def figure(li, col):
            return next((ev.value for ev in li.values.values()
                         if (ev.basis, ev.period_label) == col and ev.value is not None), None)

        on_page = sorted((r for r in rows if _page_of(r) == page and _bases_of(r) & bases),
                         key=lambda r: r.ordinal)
        idx = {id(r): i for i, r in enumerate(on_page)}
        members = [idx[id(r)] for r in [parent, *kids] if id(r) in idx]
        if len(members) != len(kids) + 1:
            return None
        first, last = min(members), max(members)
        for j in range(last + 1, len(on_page)):
            total = on_page[j]
            want = [figure(total, c) for c in cols]
            if any(w is None for w in want):
                continue
            for start in range(first, -1, -1):
                run = [r for r in on_page[start:j] if r.role is LineRole.LINE or r in (parent, *kids)]
                sums = [sum((figure(r, c) or Decimal(0)) for r in run) for c in cols]
                if all(abs(s - w) <= tol for s, w in zip(sums, want)):
                    return str(total.source_label or "")[:60]
        return None

    @staticmethod
    def _sums_rows_above(li, rows) -> bool:
        """Whether ``li`` equals, in every column it prints, the sum of a run of two or more face
        rows printed directly above it on its page — the subtotal of the rows above it (LVMH SE
        2025 p420: 'Reserves' 1,953.6 = legal 15.0 + regulated 331.3 + other 1,607.3), which is an
        aggregate whatever is printed beside it."""
        from app.core.models.enums import PrintedIn

        def page(row):
            for ev in (row.values or {}).values():
                p = getattr(getattr(ev, "provenance", None), "page_index", None)
                if p is not None:
                    return p
            return None

        def cols(row):
            return {k: ev.value for k, ev in (row.values or {}).items() if ev.value is not None}

        own_page, own = page(li), cols(li)
        if own_page is None or not own:
            return False
        above = [r for r in rows if r is not li and getattr(r, "printed_in", None) is PrintedIn.FACE
                 and page(r) == own_page and (r.ordinal or 0) < (li.ordinal or 0)]
        above.sort(key=lambda r: r.ordinal or 0)
        run: list = []
        for r in reversed(above):
            theirs = cols(r)
            if not theirs or set(theirs) != set(own):
                break
            run.append(theirs)
            if len(run) >= 2 and all(sum(x[k] for x in run) == v for k, v in own.items()):
                return True
        return False

    @staticmethod
    def _larger_sibling(li, child_rows) -> str:
        """The caption of a component printed on ``li``'s own page as a face row of its own (not a
        breakdown of ``li``) whose figure is larger in magnitude than ``li``'s in every column both
        print, or "" — see the sibling arm of `_enforce_containment`."""
        from app.core.models.enums import PrintedIn

        def page(row):
            for ev in (row.values or {}).values():
                p = getattr(getattr(ev, "provenance", None), "page_index", None)
                if p is not None:
                    return p
            return None

        def cols(row):
            return {k: abs(ev.value) for k, ev in (row.values or {}).items() if ev.value is not None}

        own_page, own = page(li), cols(li)
        if own_page is None or not own:
            return ""
        for c in child_rows:
            if (c is li or getattr(c, "printed_in", None) is not PrintedIn.FACE
                    or page(c) != own_page or getattr(c, "parent_id", None) == li.id):
                continue
            theirs = cols(c)
            shared = [k for k in own if k in theirs]
            if shared and all(own[k] < theirs[k] for k in shared):
                return str(c.source_label or "")[:40]
        return ""

    @staticmethod
    def _after_the_tax_line_only(doc: DocumentModel, ctx: PipelineContext) -> int:
        """fix-all S6-09 — THE POST-TAX SHARE OF RESULTS IS BOUND ONLY AFTER THE TAX LINE.

        `AFTER_TAX_SHARE_KEY` names the share of equity-accounted results (or a parent's income
        from subsidiaries) that a face prints between its income-tax row and its profit for the year
        (Ahold Delhaize 2025 sheet 211, Nestle 2025 sheet 5). The same words are printed ABOVE the
        profit before tax by most IFRS filers, where they are part of the result before tax. A row
        bound to the part is kept only where, on its own page, a row bound to the income tax is
        printed above it and a row bound to the profit for the year (or the profit after tax) below
        it; anywhere else it is unbound. Returns rows unbound."""
        # The income-tax lines of every shipped set (the HK set's current-tax line is
        # `is_pl__current_income_taxes`, which its own aliases bind 'Taxation' and 'Current tax'
        # to), plus the prior-year adjustment the HK set prints as a tax row of its own.
        from app.stages.normalize import _TAX_CHARGES
        tax_keys = set(_TAX_CHARGES) | {"is_pl__prior_year_tax_adj"}
        profit_keys = {"is_pl__profit_for_the_year", "is_pl__profit_loss_bef_extraord_items"}

        def page(li):
            return next((ev.provenance.page_index for ev in li.values.values()
                         if ev.provenance is not None), None)

        unbound = 0
        for li in doc.line_items:
            if li.canonical_key != AFTER_TAX_SHARE_KEY:
                continue
            here = page(li)
            on_page = [x for x in doc.line_items if x is not li and page(x) == here]
            taxes = [x.ordinal for x in on_page
                     if x.canonical_key in tax_keys and x.ordinal < li.ordinal]
            profit_below = any(x.canonical_key in profit_keys and x.ordinal > li.ordinal
                               for x in on_page)
            # …OR A PROFIT AFTER TAX PRINTED BETWEEN THE TAX AND THE SHARE (review P3): the Ind AS
            # face prints 'VI. Profit for the year before share of profit/(loss) from associates',
            # then 'VII. Share of profit/(loss) ..., net of tax', then 'VIII. Profit for the year
            # after share ...' (Laurus Labs 2025-26 sheet 137).
            profit_between = bool(taxes) and any(
                x.canonical_key in profit_keys and min(taxes) < x.ordinal < li.ordinal
                for x in on_page)
            if taxes and (profit_below or profit_between):
                continue
            li.canonical_key = None
            li.confidence.flags.append("after_tax_share_refused:not_between_tax_and_profit")
            ctx.log(f"map_line_items:after_tax_share_refused {(li.source_label or '')[:50]!r} "
                    f"(page {here}): not printed between the income tax and the profit for the year")
            unbound += 1
        return unbound

    @staticmethod
    def _non_operating_above_the_operating_profit(doc: DocumentModel, ctx: PipelineContext) -> int:
        """review R5 — A ROW THE FACE PRINTS ABOVE ITS OWN OPERATING PROFIT IS OPERATING.

        Other Non-Operating Inc(Exp) is a line the template keeps BELOW the operating profit, and a
        caption binds it wherever it is printed ('Exceptional items', added for the Ind AS faces
        that print it between the profit before exceptional items and the profit before tax).
        Singtel 2026 (sheet 143) prints 'Exceptional items' 3,079.4 / 984.9 ABOVE 'Profit on
        operating activities' 4,583.0 / 2,366.2, which it is part of: bound below, the operating
        profit came to 1,503.6 / 1,381.3. A row bound to the line, printed on the same page above a
        row bound to the operating profit, is unbound, so the sweep places it among the operating
        rows it is printed with. Returns rows unbound."""
        def page(li):
            return next((ev.provenance.page_index for ev in li.values.values()
                         if ev.provenance is not None), None)

        unbound = 0
        for li in doc.line_items:
            if li.canonical_key != _NON_OPERATING_LINE:
                continue
            here = page(li)
            if here is None or not any(
                    x.canonical_key == _OPERATING_PROFIT_LINE and page(x) == here
                    and (x.ordinal or 0) > (li.ordinal or 0) for x in doc.line_items):
                continue
            li.canonical_key = None
            li.confidence.flags.append("non_operating_refused:printed_above_the_operating_profit")
            ctx.log(f"map_line_items:non_operating_refused {(li.source_label or '')[:50]!r} "
                    f"(page {here}): printed above the operating profit")
            unbound += 1
        return unbound

    @staticmethod
    def _unfile_equity_statement_lumps(doc: DocumentModel, ctx: PipelineContext) -> int:
        """fix-all S6-04 — A BALANCE-SHEET ROW THAT IS THE SUM OF THE EQUITY STATEMENT'S COMPONENTS
        IS THEIR PRINTED LUMP. Returns rows unfiled.

        `equity_matrix.transpose_closing_balances` places the equity statement's closing balances
        on the equity lines the balance sheet does not print. Where the balance sheet prints them
        as ONE row (Repsol 2025 'Shareholders' equity' 26,654 / 25,883; Phoenix 2025 'Stated
        capital' 366,962, which is share capital 164,470 and share premium 202,492), that row and
        the components were both counted: Repsol's total equity came to 52,376 against a printed
        27,618. A declared aggregate ('Reserves') is unfiled by `_enforce_containment`; a lump the
        set declares nothing about was not.

        The proof is arithmetic, per basis: in EVERY year (two at least) a face row of the balance
        sheet prints the sum of the components the transpose placed for that year — two
        components at least — within the reconciliation tolerance. That row is then their printed
        lump, treated as a declared aggregate is: unfiled, a subtotal, kept as evidence. The
        formula reads the parts; the lump stays the check. A total line of the template (a printed
        total equity) is never one: it is the check already.

        WHICH ONE IS THE PART is the active set's to say. The lump is a row on one of the set's
        own EQUITY lines (its `bs_equity` scope, not a Hong Kong key prefix) or on none. Where every
        component of the basis is on a line of the set, and none on the lump's own line, the
        components are the parts and the lump is their check, as above. Where a component reaches
        no line of the set, or sits beside the lump on its line, the components cannot be the
        parts — the formula would lose the one on no line, or count the lump's line twice — so the
        LUMP is the part and the components' transposed figures of that basis are taken off the
        lines they were placed on. Mukand 2024-25 standalone (sheets 119 and 121) prints '(b) Other
        Equity' 815.31 / 758.29, the sum of its seven components: on Ind AS none is a line (the
        lump unfiled, total equity was the share capital alone, 144.51 against 959.82 printed), on
        ICON two are on no line and one shares the lump's (net worth 1,819.12), on HK some are
        (631.02).
        """
        from app.services.equity_matrix import MATCH_STATEMENT_FLAG, TRANSPOSED_FLAG

        mappings = list(getattr(getattr(ctx, "ontology", None), "mappings", None) or ())
        line_keys = {m.canonical_key for m in mappings if m.canonical_key}
        equity_keys = {m.canonical_key for m in mappings
                       if "bs_equity" in (getattr(m, "section_scope", None) or ())}

        def on_a_line(key: str) -> bool:
            return bool(key) and not key.startswith("engine_") and (not line_keys or key in line_keys)

        def an_equity_line(key: str) -> bool:
            return key in equity_keys if equity_keys else key.startswith("bs_equity__")

        placed: dict[tuple[str, str], list[Decimal]] = {}
        # basis -> the transposed component rows that carry a figure of it
        components: dict[str, list] = {}
        transposed: set[int] = set()
        for li in doc.line_items:
            if f"{MATCH_STATEMENT_FLAG}:balance_sheet" not in (li.confidence.flags or ()):
                continue
            transposed.add(id(li))
            for ev in (li.values or {}).values():
                if ev.value is None or TRANSPOSED_FLAG not in (ev.confidence.flags or ()):
                    continue
                placed.setdefault((ev.basis.value, str(ev.period_label or "")), []).append(
                    Decimal(str(ev.value)))
                rows = components.setdefault(ev.basis.value, [])
                if not any(r is li for r in rows):
                    rows.append(li)
        sums = {slot: sum(v, Decimal(0)) for slot, v in placed.items() if len(v) >= 2}
        if not sums:
            return 0
        sheet_pages = {p.index for p in (doc.pages or ())
                       if str(getattr(p, "statement", "") or "") == "balance_sheet"}
        tol = max(Decimal("0.5"), Decimal(str(ctx.settings.extraction.recon_abs_tolerance)))
        template = getattr(ctx, "template_def", None) or getattr(ctx, "template", None)
        if hasattr(template, "model_dump"):
            template = template.model_dump(mode="json")
        from app.services.rollups import calculated_nodes
        calculated = set(calculated_nodes(template or {}))
        unfiled = 0
        for li in doc.line_items:
            key = li.canonical_key or ""
            if (id(li) in transposed or li.role is not LineRole.LINE or key in calculated
                    or (key and not an_equity_line(key))):
                continue
            by_basis: dict[str, list[bool]] = {}
            for ev in (li.values or {}).values():
                if (ev.value is None or ev.provenance is None
                        or ev.provenance.page_index not in sheet_pages):
                    continue
                total = sums.get((ev.basis.value, str(ev.period_label or "")))
                by_basis.setdefault(ev.basis.value, []).append(
                    total is not None and abs(Decimal(str(ev.value)) - total) <= tol)
            if not by_basis or not all(len(v) >= 2 and all(v) for v in by_basis.values()):
                continue
            parts = [r for basis in by_basis for r in components.get(basis, ())]
            if any(not on_a_line(r.canonical_key or "") or (key and (r.canonical_key or "") == key)
                   for r in parts):
                # THE LUMP IS THE PART: its components' figures of these bases leave their lines.
                taken = 0
                for r in parts:
                    if not on_a_line(r.canonical_key or ""):
                        continue
                    for slot, ev in list((r.values or {}).items()):
                        if (ev.basis.value in by_basis
                                and TRANSPOSED_FLAG in (ev.confidence.flags or ())):
                            del r.values[slot]
                            taken += 1
                    if not r.values:
                        r.canonical_key = None
                    r.confidence.flags.append(f"equity_statement_component_of_its_lump:{key or '-'}")
                ctx.log(f"map_line_items:equity_statement_lump_is_the_part "
                        f"{(li.source_label or '')[:50]!r} ({key or 'unbound'}): a component is on no line of "
                        f"the set or on the lump's own line — {taken} transposed figure(s) taken "
                        f"off the lines")
                continue
            li.canonical_key = None
            li.role = LineRole.SUBTOTAL
            li.confidence.flags.append(f"alloc:{AllocationStatus.PARENT_GROSS_EVIDENCE_ONLY.value}")
            li.confidence.flags.append("contains_mapped_children:equity_statement_components")
            li.confidence.flags.append(f"equity_statement_lump:{key or '-'}")
            ctx.log(f"map_line_items:equity_statement_lump {(li.source_label or '')[:50]!r} "
                    f"({key or 'unbound'}) prints the sum of the equity statement's transposed "
                    f"components in every year — kept as their check, not added")
            unfiled += 1 if key else 0
        return unfiled

    @staticmethod
    def _enforce_containment(doc: DocumentModel, ontology, ctx: PipelineContext) -> int:
        """A gross parent may not be FILED alongside the children it contains. Returns rows unfiled.

        The rulebook states this twice — ``is_gross_parent`` + ``children_if_decomposed`` on the
        concept, ``global_rules.mutually_exclusive_groups`` globally — and states the consequence
        once: "If any component is printed, populate components and leave the aggregate null."
        Filing both double-counts (equity gains its reserves twice) and every check still passes,
        because the statement remains internally consistent — it is just wrong.

        The aggregate's row keeps its value and provenance and loses only its canonical_key, and it
        is marked a SUBTOTAL. That second part is load-bearing: an unclaimed face row with a value is
        swept into its section's "Others" (stages.residual), which would ADD the aggregate back into
        the section under a different name — strictly worse than the double count this pass exists to
        prevent. A row equal to the sum of the children printed around it IS a subtotal, and the
        sweep's own eligibility rules already exclude those.

        Three sentences of ``global_rules`` are enforced here, and they are otherwise live only
        inside the LLM system prompt — so on a run with no provider configured they did nothing at
        all. ``parent_child_allocation``: "Never load a gross parent and its separately mapped
        children additively" is the pass itself; "Subtract only on … arithmetic support" and "If
        containment is uncertain, retain the parent as evidence and route to review" are the
        ``_unexplained_columns`` arm below. ``no_fabricated_split`` is the arm that keeps the
        aggregate when the face printed no component. The rest of those blocks is prose about a
        judgement (which wording evidences containment, how a note decomposition is reconciled) and
        stays prompt-only, because there is nothing deterministic to test it with.
        """
        pairs = _pairs_to_keep_apart(ontology)
        if not pairs:
            return 0
        template = getattr(ctx, "template_def", None) or getattr(ctx, "template", None)
        if hasattr(template, "model_dump"):
            template = template.model_dump(mode="json")
        from app.services.rollups import calculated_nodes
        calculated = set(calculated_nodes(template or {}))
        extraction_mode = {m.canonical_key: m.extraction_mode for m in ontology.mappings}
        validation_totals = {
            key for key in calculated if extraction_mode.get(key) == "extract_or_derive"
        }
        tol = Decimal(str(ctx.settings.extraction.recon_abs_tolerance))
        unfiled = 0
        # Every pair is judged against the keys as MAPPED, snapshotted before this pass unfiles
        # anything. Reading `doc.line_items` live makes the outcome depend on the order concepts
        # happen to sit in the rulebook file: where a rulebook declares a chain (A contains B, B
        # contains C) and the page prints all three, processing B first unfiles it, so A then sees
        # no component present and is KEPT — leaving A and C both filed, which is precisely the
        # double count this pass exists to prevent. Move B after A in the file and the answer
        # changes. The snapshot makes a chain resolve the same way whichever order it is written in:
        # A and B are both unfiled as evidence, C stands. The shipped rulebook declares no chain
        # (tests/test_composite_caption_containment.py holds that), but an uploaded one may.
        as_mapped = {id(li): li.canonical_key for li in doc.line_items}
        # PER BASIS, not filing-wide. A component printed for the company alone says nothing about
        # the group: a filing whose group face prints one undifferentiated "Reserves" line, and whose
        # company balance sheet breaks its own reserves down, would otherwise lose the group's
        # reserves entirely — the aggregate unfiled on the strength of a different entity's rows.
        printed_on: dict[str, set] = {}
        for li in doc.line_items:
            if as_mapped.get(id(li)):
                printed_on.setdefault(as_mapped[id(li)], set()).update(_bases_of(li))
        for aggregate, components, why in pairs:
            # A template-calculated line is not an additive parent. Its printed amount remains
            # attached to the same key as validation evidence, while the statement/export serves
            # the independently calculated value from its components.
            if aggregate in validation_totals:
                continue
            filed = [li for li in doc.line_items if as_mapped.get(id(li)) == aggregate]
            if not filed:
                continue
            bases = set().union(*(_bases_of(li) for li in filed))
            present = [c for c in components if printed_on.get(c, set()) & bases]
            if not present:
                # The face printed only the aggregate — keep it. This arm is also
                # ``global_rules.no_fabricated_split`` ("Where only a combined figure is reported,
                # load the combined concept and leave the children empty") as the deterministic path
                # honours it: nothing here invents a decomposition the page does not print.
                continue
            child_rows = [li for li in doc.line_items if as_mapped.get(id(li)) in present]
            for li in filed:
                if li.canonical_key is None:
                    continue          # an outer containment already unfiled it; do not count twice
                if not any(printed_on.get(c, set()) & _bases_of(li) for c in present):
                    continue          # this row's entity printed no component of it
                beside = MapOntologyStage._printed_beside(li, child_rows, doc.line_items, tol)
                # lane C2 — A COMPONENT PRINTED BESIDE IT, AND LARGER, IS NOT INSIDE IT. BHP 2026
                # (p132) prints 'Reserves' 62 / (2) and 'Retained earnings' 45,721 / 42,670 as two
                # rows of one equity block: the Reserves row is not the Hong Kong all-reserves line
                # that includes retained profits, and unfiling it took 62 / (2) out of total
                # equity. Only a FACE component on the SAME page, not a breakdown of this row, and
                # larger than it in every column both print; a component read from another printing
                # (the equity statement's closing balances, as on 佳明 and China SCE) still unfiles.
                sibling = (not MapOntologyStage._sums_rows_above(li, doc.line_items) and
                           MapOntologyStage._larger_sibling(li, child_rows))
                if sibling and not beside:
                    li.confidence.flags.append(f"containment_refused_sibling:{sibling}")
                    ctx.log(f"map_line_items:containment_refused({why}):{aggregate} "
                            f"{(li.source_label or '')[:40]!r} is printed beside the larger "
                            f"{sibling!r}, which it cannot contain")
                    continue
                if beside:
                    li.confidence.flags.append(f"printed_beside_components:{','.join(present)}")
                    ctx.log(f"map_line_items:containment_refused({why}):{aggregate} "
                            f"{(li.source_label or '')[:40]!r} is printed beside "
                            f"{','.join(present)}: {beside!r} adds them both")
                    continue
                li.canonical_key = None
                if li.role is LineRole.LINE:
                    li.role = LineRole.SUBTOTAL
                li.confidence.flags.append(
                    f"alloc:{AllocationStatus.PARENT_GROSS_EVIDENCE_ONLY.value}")
                li.confidence.flags.append(f"contains_mapped_children:{','.join(present)}")
                li.confidence.flags.append(f"unfiled_aggregate:{aggregate}")
                # ``parent_child_allocation``: "If containment is uncertain, retain the parent as
                # evidence and route to review." Unfiling above is done on the strength of the
                # DECLARATION alone; the arithmetic is the support the same block asks for, and where
                # the printed components do not account for the aggregate the containment is not
                # confirmed on the page — either a component was not printed (or not extracted), or
                # the aggregate is not their sum. The row is still retained as evidence, and now it
                # is routed to review as well: without that, unfiling silently removes the
                # unexplained part of the figure from the statement and every remaining check ties.
                gaps = MapOntologyStage._unexplained_columns(li, child_rows, tol)
                if gaps:
                    li.confidence.flags.append(
                        f"containment_unexplained:{aggregate}:{len(gaps)}")
                    if "low_mapping_confidence" not in li.confidence.flags:
                        li.confidence.flags.append("low_mapping_confidence")
                    ctx.log(f"map_line_items:containment_unexplained({why}):{aggregate}"
                            f" columns={len(gaps)} components={','.join(present)}")
                unfiled += 1
            child_flag = f"alloc:{AllocationStatus.CHILD_COMPONENT.value}"
            for li in doc.line_items:
                # Named on the children too: a reviewer opening the empty aggregate needs the rows
                # that replaced it, and a reviewer opening a child needs to know why the parent is
                # empty. Once each — a concept can be a component of more than one declared group.
                if li.canonical_key in present and child_flag not in li.confidence.flags:
                    li.confidence.flags.append(child_flag)
            ctx.log(f"map_line_items:containment({why}):{aggregate}"
                    f" unfiled_rows={len(filed)} components={','.join(present)}")
        return unfiled

    def _split_from_disclosure(self, doc: DocumentModel, ontology, matcher,
                               ctx: PipelineContext) -> int:
        """Split a combined caption into the components the filing itemises elsewhere — but only
        into components that belong in the combined caption's OWN section. Returns rows added.

        THE RULE, and why the section is the boundary. A filing that prints one line for
        "Prepayments, other receivables and other assets" and itemises it in the note it cites is
        reporting the components; reading them is not an inference, it is reading. What IS an
        inference is deciding how much of a single printed amount falls on each side of a boundary
        the page never drew — the twelve-month cut between current and non-current borrowings, whose
        answer lives in a maturity table this stage does not read as arithmetic. So components in the
        aggregate's own section are published, and components anywhere else leave the aggregate
        standing. ``_same_section_decompositions`` is that gate.

        THE GATE IS ALSO STRUCTURAL, not just a test. Every note caption is matched with the
        aggregate's declared section as the candidate scope, so a concept outside that section cannot
        be produced at all: asked under current assets, a borrowings caption resolves to nothing.
        The section test and the section-scoped match are two expressions of one rule, and the
        second is the one that holds if the first is ever edited wrongly.

                WHAT IT REFUSES, each because publishing would be worse than leaving the aggregate:
                * no dedicated component — there is then no template detail for the note to take priority
                    over, so the face row remains the complete fact;
                * the note's mapped and residual detail together do not ACCOUNT FOR the aggregate, per
                    (basis, period) column, within ``recon_abs_tolerance`` — the arithmetic is the only
                    support this stage can test for ``global_rules.parent_child_allocation``;
        * a disclosure that itemises nothing this section claims, or none at all.

        A DISCLOSURE'S OWN TOTAL ROW is excluded BY ROLE, which is now the one answer to that
        question: ``services.notes_extract.note_row_role`` decides it from the caption where the
        ``NoteItem`` is built, so this pass and reconcile's identical guard read the same verdict.
        They did not. The caption test used to live here and reconcile's role test never fired,
        because every ``NoteItem`` was built ``LineRole.LINE`` — so a note's printed total was
        summed alongside the rows it totals and, on a real filing, not one of 109 reconciliation
        entries graded ``tied``. Counting the note's total as a component here would double the sum
        and fail the arithmetic gate, which is a safe failure; getting it right is what makes the
        common case work rather than silently decline.

        WHAT THE SPLIT ROWS CARRY. Each component's figures are the DISCLOSURE ROW'S OWN
        ``ExtractedValue`` copies, so click-to-source lands on the itemised line the figure was read
        from, on the page it was printed on. They are stamped ``printed_in = FACE`` because that is
        what they are — a face concept of this statement, sourced from the note — and the segment
        stage honours an explicit stamp (``services.buckets``). The aggregate is NOT deleted: it is
        un-filed and demoted to a subtotal carrying ``decomposed_into``, exactly as the containment
        pass treats a parent whose children were printed on the face, so the printed combined figure
        stays auditable and the section does not count the money twice.

        NOTE ITEMS KEEP THE SAME MAPPING. ``NoteItem.canonical_key`` is persisted for the Notes view,
        reconciliation and note storage. A mapped note line carries its dedicated template key; an
        unmatched line in a reconciled partial split carries the original non-calculated face key.
        """
        # TWO SOURCES OF CANDIDATES, ONE PASS. The declared containment pairs
        # (``is_gross_parent``/``mutually_exclusive_groups``) say "these two concepts may never both
        # be populated"; the note-permitted aggregates (§20) say "this total may be read out of its
        # note". Different authorities for the same act, so they share every gate below rather than
        # growing a second pass that could answer the same question differently. Declared pairs
        # first, so where a concept is both it is handled by the stronger statement.
        # The TEMPLATE is what declares which lines are a total's components, so the §20 arm needs
        # it. Taken off the context the same way the ontology is, and dumped to the plain dict shape
        # ``rollups.calculated_nodes`` reads — the same shape the routes hand it.
        template = getattr(ctx, "template", None)
        template_def = (template.model_dump(mode="json")
                        if template is not None and hasattr(template, "model_dump") else template)
        from app.services.rollups import calculated_nodes
        calculated_nodes_by_key = calculated_nodes(template_def or {})
        calculated = set(calculated_nodes_by_key)
        calculated_residuals = {
            key for key, node in calculated_nodes_by_key.items()
            if (node.get("rollup") or {}).get("reported_total_key")
        }
        decls = _same_section_decompositions(ontology)
        seen = {a for a, _c, _s in decls}
        decls = decls + [d for d in _note_permitted_decompositions(ontology, template_def)
                         if d[0] not in seen]
        seen = {a for a, _c, _s in decls}
        # Ordinary face lines may also be itemised by their cited notes. Opt-in is still explicit
        # (`note_use: decomposition_allowed`), and the arithmetic/cross-section/duplicate gates
        # below are identical to the declared aggregate path. Candidate children are every
        # dedicated leaf in the same subsection; only captions the note actually prints are used.
        #
        # "EXPLICIT" IS NOT "RARE", and which rulebook is loaded decides which: the gate here is
        # `note_use == decomposition_allowed` plus a single-entry `section_scope`, and that admits
        # 2 concepts of `hkfrs_hk_china_ontology.json` but 329 of `output_csv_hk_ontology.json`,
        # where `decomposition_allowed` is the section default rather than a named exception. On the
        # output_csv pair this arm is the normal case, so the gates below (one filed parent, a cited
        # note that prints at least two children, same section, arithmetic accounted in every
        # column) are the whole of the protection — do not read the opt-in as a second one.
        dynamic: set[str] = set()
        by_key = {m.canonical_key: m for m in ontology.mappings}
        # A LINE THAT DECLARES HOW ITS OWN PRINTED ROW SPLITS is not itemised a second way here.
        # Trade and other payables(CP) takes the trade part its note prints out of the combined row
        # (`CascadeRung.deducts_from_printed`, the user's r9 decision: "the combined line takes the
        # printed combined row LESS that part"). Measured on PetroChina once 'Accounts payable and
        # accrued liabilities' bound the line: this arm also split 'Dividends payable' 265 / 470 out
        # of note 27, so the line published the printed row less TWO parts, and the split rows came
        # out in scale 1 beside the statement's RMB millions — bs_cl's reconciliation was skipped as
        # `mixed_scale`. One declared split per row; the rest of the row stays the line's.
        declared_splits = {
            item.key for item in (getattr(getattr(ctx, "line_items", None), "items", None) or ())
            if any(getattr(rung, "deducts_from_printed", False)
                   for rung in (getattr(item, "cascade", None) or ()))}
        for parent in doc.line_items:
            key = parent.canonical_key or ""
            mapping = by_key.get(key)
            if key in declared_splits and key not in seen and _cited_notes([parent]):
                ctx.log(f"map_line_items:split_declined({key}): its cascade declares the part its "
                        f"printed row gives up, so its note does not itemise it a second way")
                seen.add(key)
                continue
            # `mapping.note_use != "decomposition_allowed"` WAS A TERM OF THIS CONDITION. Removed
            # with the question: decomposition is always allowed, so it refused nothing that the
            # three surviving terms do not already refuse — a single home section, and the row
            # actually CITING a note, which is what makes a breakdown available to read at all.
            if (not mapping or key in seen or key in calculated
                    or len(mapping.section_scope or []) != 1
                    or not _cited_notes([parent])):
                continue
            section = mapping.section_scope[0]
            children = [
                candidate.canonical_key for candidate in ontology.mappings
                if candidate.canonical_key != key
                and candidate.section_scope == [section]
                and candidate.canonical_key not in calculated
                and candidate.value_scope != "exclusive_residual"
                and candidate.extraction_mode != "do_not_extract"
            ]
            if children:
                decls.append((key, children, section))
                seen.add(key)
                dynamic.add(key)
        # THE ROUTE FENCE — see `route_fenced_decompositions`.
        defs = {i.key: i for i in (getattr(getattr(ctx, "line_items", None), "items", None) or ())}
        strict_face = bool(getattr(getattr(ctx, "line_items", None), "strict_face_route", False))
        decls, fence_declined = route_fenced_decompositions(decls, defs, strict_face)
        for aggregate in fence_declined:
            ctx.log(f"map_line_items:split_declined({aggregate}): "
                    + ("route face is strict in this set, so no line may take a component its "
                       "note itemises" if strict_face else
                       "a face PART states the face and is not decomposed by its note"))
        if not decls:
            return 0
        tol = Decimal(str(ctx.settings.extraction.recon_abs_tolerance))
        from app.services.buckets import page_statement_resolver

        # By half on a 2-up spread sheet, whose own verdict is its first face half's.
        statement_of_page = page_statement_resolver(doc)
        # The notes the income statement's own rows cite — see the cash-flow gate below.
        pl_cited_notes = _cited_notes([li for li in doc.line_items
                                       if li.printed_in is PrintedIn.FACE
                                       and statement_of_page(li) == "profit_and_loss"])
        added = 0
        for aggregate, children, section in decls:
            parents = [li for li in doc.line_items if li.canonical_key == aggregate]
            if len(parents) != 1:
                # Zero: either not printed, or the containment pass already un-filed it because the
                # children were on the face — nothing to do either way. More than one is a mapping
                # problem reported elsewhere, and decomposing an ambiguous total would compound it.
                if len(parents) > 1:
                    ctx.log(f"map_line_items:split_declined({aggregate}):"
                            f" {len(parents)} rows carry it")
                continue
            parent = parents[0]
            if aggregate not in dynamic and any(
                    li.canonical_key in children for li in doc.line_items):
                if aggregate in calculated_residuals:
                    ctx.log(f"map_line_items:split_declined({aggregate}): component already filed")
                continue                  # a component is already filed; containment owns this case
            cited = _cited_notes([parent])
            tables = [t for t in doc.notes if str(t.note_number) in cited]
            if not tables:
                continue
            statement = statement_of_page(parent)
            if aggregate in dynamic and statement == "cash_flow":
                charged = cited & pl_cited_notes
                if charged:
                    # A CASH FLOW IS NOT ITEMISED BY THE NOTE OF THE CHARGE. The income statement
                    # cites the same note, so the note breaks down the EXPENSE, and its rows name
                    # the expense's lines: MEASURED on Moroil 2025, "Interest paid 28" (26,946) /
                    # (29,272) on the cash flow (p69) was split by note 28, finance costs (p122),
                    # into Interest Expense — the add-back of the charge — and Interest Paid (Oper)
                    # was left empty, cited to the note's "- Bank overdrafts" cell (4,841).
                    ctx.log(f"map_line_items:split_declined({aggregate}): its note "
                            f"{','.join(sorted(charged))} is the income statement's, and itemises "
                            f"the charge, not the cash")
                    continue

            def concepts_in(group: list) -> tuple[dict[str, list], list, list]:
                found: dict[str, list] = {}
                residual: list = []
                foreign: list = []
                for table in group:
                    for it in table.items:
                        if not it.values or it.role is not LineRole.LINE:
                            continue
                        res = matcher.match(it.raw_label or "", statement=statement,
                                            section=section)
                        if (res is None or res.canonical_key not in children) and it.group_hint:
                            # THE CAPTION SAID NOTHING, SO ASK THE SUB-HEADING IT WAS PRINTED
                            # UNDER. A note itemises by whatever dimension it likes, and the
                            # dimension is often not a concept at all: under
                            # "Under-provision in prior years, net:" the filing prints
                            # "Mainland China 136,626", and no alias, rule or model should make a
                            # geography into a tax concept. The sub-heading is what names it, which
                            # is also how a person reads the page.
                            #
                            # CAPTION FIRST, ALWAYS. The fallback only runs when the row's own
                            # words named none of THIS SECTION'S components, so a sub-heading can
                            # never override a row that named itself — "Current charge for the
                            # year:" does not get to re-home the CIT and LAT rows beneath it. The
                            # test is on the resolved KEY and not on ``res is None``, because an
                            # unmatched caption comes back as a result object carrying method
                            # ``UNMATCHED`` and a null key rather than as ``None``, and testing the
                            # object meant this fallback never ran at all. And several rows under
                            # one sub-heading all resolving to it is correct, not a collision: they
                            # are a breakdown of that one concept and ``_summed_columns`` adds them.
                            res = matcher.match(it.group_hint, statement=statement,
                                                section=section)
                        if res and res.canonical_key in children:
                            already_on_face = any(
                                li is not parent and li.canonical_key == res.canonical_key
                                for li in doc.line_items)
                            if aggregate in dynamic and already_on_face:
                                foreign.append((it, res.canonical_key))
                            else:
                                found.setdefault(res.canonical_key, []).append(it)
                        else:
                            # Distinguish a genuinely unmatched detail from a known concept in a
                            # different subsection. The former may retain the face key; treating
                            # the latter as residual would cross the printed section boundary.
                            outside = matcher.match(it.raw_label or "", statement=statement)
                            if outside and outside.canonical_key == aggregate:
                                residual.append(it)
                            elif outside and outside.canonical_key:
                                foreign.append((it, outside.canonical_key))
                            else:
                                residual.append(it)
                return found, residual, foreign

            # ONE TABLE AT A TIME, and the union of them only if no single table will do.
            #
            # A cited note number is not one table. ``notes_extract`` builds a ``NotesTable`` per
            # (note section, page), and a note routinely prints several: the filing this was
            # measured against has more than one table under 19 of its note numbers, and its tax
            # note prints the components on one page and the EFFECTIVE-RATE RECONCILIATION on the
            # next -- a derivation from profit before tax down to the same charge, not a
            # decomposition of it. The reconciliation restates one of the components under its own
            # caption ("LAT 90,588"), so reading the union of every table counted that amount TWICE
            # and the arithmetic gate was the only thing standing between a double count and a
            # published figure. Which way it fell was luck, not design.
            #
            # THE UNION IS STILL TRIED, SECOND, because one printed table that breaks across a page
            # becomes two ``NotesTable`` objects here for a reason that is about the PDF and not
            # about the disclosure — ``notes_extract`` cuts a section at each heading occurrence and
            # stamps it with the one page it was read from, so a continuation that RE-PRINTS its
            # heading ("11. Income tax (Continued)") starts a second table. Dropping the union
            # outright would refuse those, so instead it is the fallback: when a single table
            # accounts for the aggregate on its own, that is the table the filing meant, and nothing
            # else is read.
            #
            # THE LIMIT OF THIS, stated because it is not obvious: the unit separated here is the
            # heading, not the printed table. Two printed tables under ONE heading on ONE page are
            # one ``NotesTable``, and this pass cannot tell them apart — the arithmetic gate is
            # again the only thing between a restated component and a published figure there.
            def raw_accounts(group: list) -> bool:
                detail = [item for table in group for item in table.items
                          if item.values and item.role is LineRole.LINE]
                if not detail:
                    return False
                _orientation, unaccounted = _orientation_accounting_for(
                    parent, {"note_detail": detail}, tol)
                return not unaccounted

            # Arithmetic before semantics. A note number can contain many tables, and matching
            # every row in every table against a large ontology made one filing spend minutes in
            # this pass. Only a table whose raw line detail already accounts for the cited face
            # amount can qualify; all other tables are rejected without ontology calls.
            groups = [[table] for table in tables if raw_accounts([table])]
            if len(tables) > 1 and raw_accounts(tables):
                groups.append(tables)
            candidates = [(group, *concepts_in(group)) for group in groups]

            def accounting_for(pool: list) -> list[tuple[list, dict, list, int]]:
                out: list[tuple[list, dict, list, int]] = []
                for group, found, residual, foreign in pool:
                    if not found or foreign:
                        continue
                    # A calculated parent can only be validated from its declared children. An
                    # unmatched amount cannot be made a formula component by assigning it to the
                    # calculated total itself, so partial splits remain available only to leaves.
                    if aggregate in calculated and aggregate not in calculated_residuals and residual:
                        continue
                    accounted = {**found, **({aggregate: residual} if residual else {})}
                    orient, unaccounted = _orientation_accounting_for(parent, accounted, tol)
                    if not unaccounted:
                        out.append((group, found, residual, orient))
                return out

            singles = [c for c in candidates if len(c[0]) == 1]
            qualified = accounting_for(singles) or accounting_for(
                [c for c in candidates if len(c[0]) > 1])
            if not qualified:
                if not candidates:
                    ctx.log(f"map_line_items:split_declined({aggregate}):"
                            " cited note detail does not account for the face amount")
                    continue
                foreign = [entry for _g, _found, _residual, entries in candidates
                           for entry in entries]
                itemised = max((len(found) for _g, found, _r, _f in candidates), default=0)
                if foreign:
                    named = ",".join(sorted({key for _item, key in foreign}))
                    ctx.log(f"map_line_items:split_declined({aggregate}):"
                            f" note contains concepts outside {section}: {named}")
                elif itemised < 1:
                    ctx.log(f"map_line_items:split_declined({aggregate}):"
                            f" the disclosure itemises {itemised} of this section's concepts")
                else:
                    best = max(candidates, key=lambda c: len(c[1]))
                    accounted = {**best[1], **({aggregate: best[2]} if best[2] else {})}
                    _o, short = _orientation_accounting_for(parent, accounted, tol)
                    ctx.log(f"map_line_items:split_declined({aggregate}):"
                            f" components do not account for it in {','.join(short)}")
                continue
            if len(qualified) > 1:
                # Two tables of the same note each account for the aggregate. One of them is a
                # restatement of the other and this stage cannot tell which, so it reads neither.
                ctx.log(f"map_line_items:split_declined({aggregate}):"
                        f" {len(qualified)} tables in the cited note each account for it")
                continue
            tables, hits, residual_items, orientation = qualified[0]
            assignments = {**hits, **({aggregate: residual_items} if residual_items else {})}
            # NO TEMPLATE TOTAL MAY MOVE — see `_totals_the_split_would_move`.
            moved = _totals_the_split_would_move(
                doc, template_def, calculated_nodes_by_key, parent, aggregate, assignments,
                orientation, tol,
                drop_parent=not (aggregate in calculated and aggregate not in calculated_residuals))
            if moved:
                node, column, before, after = moved[0]
                ctx.log(f"map_line_items:split_declined({aggregate}): the template's {node} "
                        f"would show {after} for {column}, not {before}"
                        + (f" (+{len(moved) - 1} more)" if len(moved) > 1 else ""))
                continue
            for key, sources in assignments.items():
                src = sources[0].raw_label or key
                if key == aggregate and aggregate.startswith("is_pl__interest_"):
                    # Preserve the parent caption for the adjusted aggregate, so the output shows
                    # that the overall interest line was modified by note decomposition.
                    src = parent.source_label or src
                row = LineItem(source_label=src, canonical_key=key,
                               ordinal=parent.ordinal, role=LineRole.LINE,
                               printed_in=PrintedIn.FACE, note_number=parent.note_number,
                               section_hint=parent.section_hint)
                columns = {(ev.basis.value, ev.period_label or "")
                           for ev in parent.values.values() if ev.value is not None}
                for col, total in _summed_columns(sources).items():
                    if col not in columns:
                        # A COLUMN THE AGGREGATE NEVER PRINTED IS NOT PART OF WHAT WAS CORROBORATED.
                        # The gate tests every column the aggregate carries; a column only the note
                        # has — an extra numeric column, a maturity or rate column extraction read
                        # as a period — was never tested against anything, and publishing it would
                        # put an unchecked figure on the face and, worse, apply the orientation to
                        # it: a sign decided by arithmetic that column took no part in.
                        continue
                    ev = total[1].model_copy(deep=True)
                    # ``value`` carries the face's convention and ``sign_normalised`` records that
                    # the engine changed a reported sign. ``value_raw`` is what the page said: the
                    # note row's own figure where ONE row is the concept, so the pair is an audit
                    # trail rather than a silent rewrite. Where SEVERAL rows were summed into it
                    # the page printed no figure for it, so the row is derived and ``value_raw`` is
                    # its figure — not a sum dressed as a printed amount.
                    ev.value = total[0] * orientation
                    if sum(1 for it in sources for e in it.values.values()
                           if e.value is not None
                           and (e.basis.value, e.period_label or "") == col) > 1:
                        ev.value_raw = ev.value
                        ev.derived = True
                    elif ev.value_raw is None:
                        ev.value_raw = total[0]
                    ev.sign_normalised = ev.sign_normalised or orientation < 0
                    row.set_value(ev)
                row.confidence.mapping = min(parent.confidence.mapping or 0.75, 0.75)
                row.confidence.method = MappingMethod.RULE.value
                row.confidence.flags.append(f"split_from:{aggregate}")
                if key == aggregate:
                    row.confidence.flags.append("note_residual_to_face_item")
                if orientation < 0:
                    # Visible on the row, because an analyst comparing it to the note will see the
                    # opposite sign there and the row has to say why.
                    row.confidence.flags.append("split_sign_flipped")
                if len(sources) > 1:
                    # The disclosure itemises finer than the template does, so this concept's figure
                    # is the sum of several disclosed rows. Said on the row, because its provenance
                    # can only point at one of them.
                    row.confidence.flags.append(f"split_summed_rows:{len(sources)}")
                doc.line_items.append(row)
                for source in sources:
                    source.canonical_key = key
                    source.confidence.mapping = row.confidence.mapping
                    source.confidence.method = MappingMethod.RULE.value
                    source.confidence.flags.append(f"supports_face_item:{aggregate}")
                added += 1
            if aggregate in calculated and aggregate not in calculated_residuals:
                parent.confidence.flags.append("reported_validation_for_calculated")
                parent.confidence.flags.append(
                    f"note_components:{','.join(sorted(assignments))}")
            else:
                parent.canonical_key = None
                if parent.role is LineRole.LINE:
                    parent.role = LineRole.SUBTOTAL
                parent.confidence.flags.append(
                    f"alloc:{AllocationStatus.PARENT_GROSS_EVIDENCE_ONLY.value}")
                parent.confidence.flags.append(f"note_decomposed_from:{aggregate}")
                parent.confidence.flags.append(
                    f"decomposed_into:{','.join(sorted(assignments))}")
            ctx.log(f"map_line_items:split({aggregate}) into {len(hits)} concepts"
                    f" plus {len(residual_items)} residual note rows"
                    f" from note {','.join(sorted({str(t.note_number) for t in tables}))}"
                    f"{' (signs flipped to the face convention)' if orientation < 0 else ''}")
        return added

    @staticmethod
    def _adopt_template_roles(doc: DocumentModel, ctx: PipelineContext) -> int:
        """A row that resolved to a calculated template node IS a subtotal. Returns rows promoted.

        A filing does not mark its subtotals. "Gross profit", "LOSS FROM OPERATING ACTIVITIES",
        "LOSS BEFORE TAX" and "LOSS FOR THE YEAR" are printed exactly like the lines they total, so
        reconstruction has nothing to read a role from and hands every one of them on as
        ``LineRole.LINE``. The TEMPLATE declares them totals, and once a row is filed against a
        template node that declaration is a fact about the row.

        TWO THINGS FOLLOW, and both are what the product owner asked for. A subtotal's figure is the
        SUM OF ITS CHILDREN rather than a reading of the page — ``rollups.figures_as_shown`` already
        prefers the computed figure over the printed one and keeps the printed one as evidence, and
        it can only do that for a node the template calls calculated. And a subtotal is NEVER SWEPT
        INTO A SECTION RESIDUAL: ``residual``'s eligibility list rules out ``SUBTOTAL`` and ``TOTAL``
        by role, so this promotion is what makes that rule apply. Before it, a subtotal the mapper
        could not place went into the section's Others — on a real HK income statement "LOSS FROM
        OPERATING ACTIVITIES" landed in ``pl_expenses__others`` alongside a genuine expense row, two
        rows on one concept, and the rulebook's own exclusion for that concept says in as many words
        "Section subtotals and statement totals".

        A ROW'S OWN ROLE IS NOT OVERRULED when reconstruction did manage to read one: a printed
        "Total" caption already arrives as ``TOTAL`` and stays that way. Only ``LINE`` is promoted,
        so this adds a verdict where there was none rather than replacing one.
        """
        from app.services.rollups import node_roles

        template = getattr(ctx, "template", None)
        template_def = (template.model_dump(mode="json")
                        if template is not None and hasattr(template, "model_dump") else template)
        roles = node_roles(template_def)
        if not roles:
            return 0
        wanted = {"subtotal": LineRole.SUBTOTAL, "total": LineRole.TOTAL}
        promoted = 0
        for li in doc.line_items:
            if li.role is not LineRole.LINE or not li.canonical_key:
                continue
            role = wanted.get((roles.get(li.canonical_key) or "").lower())
            if role is None:
                continue
            li.role = role
            promoted += 1
        if promoted:
            ctx.log(f"map_line_items:template_roles_adopted={promoted}")
        return promoted

    @staticmethod
    def _bind_parents_by_their_sub_line_items(doc: DocumentModel, ctx: PipelineContext) -> int:
        """fix-all r3 lane C — A ROW PRINTED WITH ITS SUB LINE ITEMS UNDER IT IS THE TOTAL THEY MAKE.

        Kweichow Moutai 2025 publishes its CAS statements in English: "Financial expenses
        -1,017,357,824.20" with "Including: Interest expenses 5,035,669.04" and "Interest income
        1,015,862,460.02" under it (sheet 83). The Chinese face prints the same as 财务费用 / 其中：利息费用
        / 利息收入, and 财务费用 binds the net interest line, a total computed from those two rows with
        the printed figure as its check. "Financial expenses" names no line of the set (European faces
        print it for gross finance costs, so it cannot be an alias), and the residual swept it into
        other operating expenses, where it was taken off profit as a cost while its interest income
        was added again beside it.

        The rows under it decide: where at least two rows printed as its breakdown (`parent_id`) are
        bound to two different lines that one calculated line of the template adds, and the row
        itself holds no line or a line that calculated line does not add, the row is bound to that
        calculated line. Its figure is then that line's printed check; the line is computed from the
        rows under it. Income statement only, and only where the template names the calculated line.
        """
        from app.services.rollups import calculated_nodes

        template = getattr(ctx, "template_def", None) or getattr(ctx, "template", None)
        if hasattr(template, "model_dump"):
            template = template.model_dump(mode="json")
        nodes = calculated_nodes(template or {})
        if not nodes:
            return 0
        kids_of = {key: set((node.get("rollup") or {}).get("children") or ())
                   for key, node in nodes.items()}
        by_id = {li.id: li for li in doc.line_items}
        children: dict[str, list] = {}
        for li in doc.line_items:
            pid = getattr(li, "parent_id", None)
            if pid and li.canonical_key and li.canonical_key.startswith("is_pl__"):
                children.setdefault(pid, []).append(li)
        bound = 0
        for pid, rows in children.items():
            parent = by_id.get(pid)
            if parent is None or not any(ev.value is not None for ev in parent.values.values()):
                continue
            own = parent.canonical_key or ""
            if own in nodes:
                continue
            keys = {r.canonical_key for r in rows}
            if len(keys) < 2:
                continue
            fits = [k for k, kids in kids_of.items() if k.startswith("is_pl__") and keys <= kids
                    and own not in kids]
            if len(fits) != 1:
                continue
            parent.canonical_key = fits[0]
            if "bound_by_its_sub_line_items" not in parent.confidence.flags:
                parent.confidence.flags.append("bound_by_its_sub_line_items")
            bound += 1
            ctx.log(f"map_line_items:bound_by_its_sub_line_items:{fits[0]}"
                    f" ({parent.source_label!r} over {sorted(keys)})")
        return bound

    @staticmethod
    def _carve_breakdowns_beside_their_total(doc: DocumentModel, ctx: PipelineContext) -> int:
        """A 其中 row filed BESIDE the row it breaks down is shown, not added again. Returns slots.

        A mainland income statement prints

            投资收益（损失以“－”号填列）                     649,740,308.49
              其中：对联营企业和合营企业的投资收益          631,525,977.09

        and the two captions reach two lines the template ADDS in one rollup: 投资收益 is
        `is_pl__other_fncl_asset_income_dvds` (its aliases are 投资收益 / "Investment Income", the
        whole line) and the 其中 row is `is_pl__income_loss_from_related_party` (对联营企业和合营企业的
        投资收益, "Share of profits of associates"). Both readings follow the lines' definitions —
        each says "extract the reported value; do not calculate it" — so neither figure is changed.
        What is wrong is ADDING both: the 其中 amount is already inside 投资收益, and
        `is_pl__net_other_financial_inc_exp` counted it twice. MEASURED: 000709 profit before tax
        +631,525,977.09 current / +684,699,218.15 prior over print; 688411 +11,925,414.33 /
        -3,858,610.01.

        The 其中 row's figure is marked `CARVED_FROM_FACE` per (basis, period): shown on its line,
        not added into a total again — the convention `rollups.evaluate` and the structural checks
        already read. Only where the row it breaks down (`LineItem.parent_id`, read off the page by
        `row_reconstruct._breakdown_parent`) is filed on a SIBLING of it in one template rollup, and
        has a figure in the same column. A breakdown of the rollup's own target (财务费用's 其中：利息费用
        under `is_pl__net_interest_income_expense`) is a component of that subtotal, and stays one.
        Income statement only: that is where it was measured.
        """
        from app.services.rollups import CARVED_FROM_FACE, calculated_nodes

        template = getattr(ctx, "template_def", None) or getattr(ctx, "template", None)
        if hasattr(template, "model_dump"):
            template = template.model_dump(mode="json")
        siblings: dict[str, set[str]] = {}
        for node in calculated_nodes(template or {}).values():
            kids = set((node.get("rollup") or {}).get("children") or [])
            for kid in kids:
                siblings.setdefault(kid, set()).update(kids - {kid})
        if not siblings:
            return 0
        by_id = {li.id: li for li in doc.line_items}
        carved = 0
        for li in doc.line_items:
            parent = by_id.get(getattr(li, "parent_id", None))
            key = li.canonical_key
            if (parent is None or not key or not parent.canonical_key
                    or not key.startswith("is_pl__")
                    or parent.canonical_key not in siblings.get(key, ())):
                continue
            columns = {(ev.basis, ev.period_label) for ev in parent.values.values()
                       if ev.value is not None or ev.value_raw is not None}
            here = 0
            for ev in li.values.values():
                if ((ev.basis, ev.period_label) in columns
                        and (ev.value is not None or ev.value_raw is not None)
                        and CARVED_FROM_FACE not in ev.confidence.flags):
                    ev.confidence.flags.append(CARVED_FROM_FACE)
                    here += 1
            carved += here
            if here and f"breakdown_of:{parent.canonical_key}" not in li.confidence.flags:
                li.confidence.flags.append(f"breakdown_of:{parent.canonical_key}")
                ctx.log(f"map_line_items:breakdown_beside_its_total:{key}"
                        f" in {parent.canonical_key} ({li.source_label!r})")
        return carved

    @staticmethod
    def _mark_breakdowns_of_their_own_total(doc: DocumentModel, ctx: PipelineContext) -> int:
        """fix-all S6-07 — A 其中 ROW UNDER THE ROW OF ITS OWN SUBTOTAL says so on its figures.

        财务费用 -42,877,347.66 is `is_pl__net_interest_income_expense`, and the rows printed under
        it, 其中：利息费用 2,488.81 and 利息收入 39,890,021.63, are two of that subtotal's parts: its
        sub line items. The subtotal is computed from them, 39,887,532.82, with the printed
        42,877,347.66 as its check (fix-all r4); the rest of the row, which no page breaks out, is
        read by no line.

        Each such figure is flagged `OF_WHICH_FLAG:<subtotal>` per (basis, period), where the row it
        is printed under (`LineItem.parent_id`) is bound to a calculated line whose rollup lists the
        row's own line and has a figure in that column. The flag is information only: no figure
        reads it, and nothing here changes a figure."""
        from app.services.rollups import OF_WHICH_FLAG, calculated_nodes

        template = getattr(ctx, "template_def", None) or getattr(ctx, "template", None)
        if hasattr(template, "model_dump"):
            template = template.model_dump(mode="json")
        nodes = calculated_nodes(template or {})
        by_id = {li.id: li for li in doc.line_items}
        marked = 0
        for li in doc.line_items:
            parent = by_id.get(getattr(li, "parent_id", None))
            key = li.canonical_key
            if parent is None or not key or not parent.canonical_key:
                continue
            node = nodes.get(parent.canonical_key)
            if node is None or key not in ((node.get("rollup") or {}).get("children") or ()):
                continue
            columns = {(ev.basis, ev.period_label) for ev in parent.values.values()
                       if ev.value is not None}
            flag = f"{OF_WHICH_FLAG}:{parent.canonical_key}"
            for ev in li.values.values():
                if ((ev.basis, ev.period_label) in columns and ev.value is not None
                        and flag not in ev.confidence.flags):
                    ev.confidence.flags.append(flag)
                    marked += 1
        if marked:
            ctx.log(f"map_line_items:breakdowns_of_their_own_total={marked}")
        return marked

    @staticmethod
    def _infer_sole_components(doc: DocumentModel, ontology, ctx: PipelineContext) -> int:
        """A subtotal printed ALONE collapses onto the child the rulebook names, if nothing else is
        evidenced. The mirror image of containment above. Returns rows added.

        ``sole_component_of`` on a concept names the subtotal it is the sole component of. An HKEX
        income statement routinely prints one undifferentiated tax line — "Income tax
        credit/(expenses) 3,159" on the filing this was measured against — and splits current from
        deferred only in the tax note, or not at all. Left as the subtotal alone, the template's two
        tax children stay empty and the analyst has a total with nothing under it.

        Nothing is divided here, which is why ``global_rules.no_fabricated_split`` still holds and
        says so: the whole figure goes to one child, and it is refused the moment any SIBLING child
        is evidenced — mapped on the face, printed on the face under its own caption whether the
        mapper claimed it or not, or named in the subtotal's own cited note. That last one matters
        because the note is where the split usually is: a filing that discloses deferred tax in the
        note has a split, and asserting the whole charge is current would be a fabrication.

        The inferred row carries the subtotal's own figures and provenance, so click-to-source lands
        on the printed line it came from, and it is flagged ``inferred_sole_component`` — never
        mistakable for a caption the filing printed.
        """
        declared = [(m, m.sole_component_of) for m in ontology.mappings if m.sole_component_of]
        if not declared:
            return 0
        members = section_members(ontology)
        added = 0
        for concept, aggregate in declared:
            section = concept.section_scope[0] if concept.section_scope else ""
            siblings = [k for k in (members[section].dedicated if section in members else [])
                        if k != concept.canonical_key]
            parents = [li for li in doc.line_items if li.canonical_key == aggregate]
            if not parents:
                continue
            if any(li.canonical_key in (concept.canonical_key, *siblings)
                   for li in doc.line_items):
                ctx.log(f"map_line_items:sole_component_declined({concept.canonical_key}):"
                        " a child of the subtotal is already filed")
                continue
            evidence = _sibling_evidence(doc, ontology, parents, siblings)
            if evidence:
                ctx.log(f"map_line_items:sole_component_declined({concept.canonical_key}):"
                        f" {evidence}")
                continue
            if len(parents) > 1:
                # Two rows filed on one subtotal is a mapping problem of its own, reported
                # elsewhere; inferring a child from an ambiguous total would compound it.
                ctx.log(f"map_line_items:sole_component_declined({concept.canonical_key}):"
                        f" {len(parents)} rows carry {aggregate}")
                continue
            parent = parents[0]
            row = LineItem(source_label=concept.label or concept.canonical_key,
                           canonical_key=concept.canonical_key,
                           ordinal=parent.ordinal, role=LineRole.LINE,
                           note_number=parent.note_number)
            for ev in parent.values.values():
                row.set_value(ev.model_copy(deep=True))
            row.confidence.mapping = min(parent.confidence.mapping or 0.75, 0.75)
            row.confidence.method = MappingMethod.RULE.value
            row.confidence.flags.append(f"inferred_sole_component:{aggregate}")
            doc.line_items.append(row)
            added += 1
            ctx.log(f"map_line_items:sole_component({concept.canonical_key}) from {aggregate}"
                    f" columns={len(row.values)}")
        return added

    @staticmethod
    def _check_equivalence(doc: DocumentModel, ontology, ctx: PipelineContext) -> int:
        """Two captions the rulebook declares to be ONE fact must not disagree in silence.

        ``equivalence`` ("Net assets" ↔ "Total equity", relation
        ``identical_reported_amount``) says: populate whichever is printed, and "If both are printed
        and differ, route to review — do not average or pick." Both printed and EQUAL is the ordinary
        case and is left alone; both printed and different is a genuine finding — one of the two rows
        is mis-mapped, or the filing itself does not tie — and it is invisible otherwise, because
        each row is individually plausible and each subtotal it feeds still balances.

        Compared per (basis, period) column, and only beyond ``recon_abs_tolerance``: the same figure
        rounded in two places is not a disagreement.
        """
        tol = Decimal(str(ctx.settings.extraction.recon_abs_tolerance))
        pairs = {tuple(sorted((m.canonical_key, m.equivalence.with_)))
                 for m in ontology.mappings
                 if m.equivalence is not None and m.equivalence.with_}
        conflicts = 0
        for a, b in sorted(pairs):
            rows_a = [li for li in doc.line_items if li.canonical_key == a]
            rows_b = [li for li in doc.line_items if li.canonical_key == b]
            if not rows_a or not rows_b:
                continue                       # only one caption printed: nothing to disagree with
            for la in rows_a:
                for lb in rows_b:
                    # By (basis, period label), not by the key, which also carries a printed date
                    # that one caption's page may print and the other's not.
                    by_slot = {(v.basis, v.period_label): v for v in lb.values.values()}
                    for col, va in la.values.items():
                        vb = by_slot.get((va.basis, va.period_label))
                        if vb is None or va.value is None or vb.value is None:
                            continue
                        if abs(va.value - vb.value) <= tol:
                            continue
                        for li, other in ((la, b), (lb, a)):
                            flag = f"equivalence_conflict:{other}"
                            if flag not in li.confidence.flags:
                                li.confidence.flags.append(flag)
                                li.confidence.flags.append("low_mapping_confidence")
                        conflicts += 1
                        ctx.log(f"map_line_items:equivalence_conflict {a}={va.value}"
                                f" {b}={vb.value} column={col}")
        return conflicts
