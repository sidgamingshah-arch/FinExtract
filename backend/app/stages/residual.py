"""Residual routing — a printed face line never disappears, on the terms the rulebook sets.

A statement is a complete document: every line the filing prints on the face of the balance
sheet, income statement or cash flow statement contributes to that section's subtotal, and the
subtotal to the statement's total. So an extracted face line that matched no specific concept
cannot simply be dropped — doing that silently removes real money from the statement and the
subtotals stop tying. It belongs in its own section's residual bucket ("Others"), which is what
that bucket is for.

Placing a line in the right section is the whole problem, and the statement's own structure
answers it: **a section runs up to its subtotal**. "Trade and bills payables" through to "Total
current liabilities" are the current liabilities; whatever is printed between the previous
subtotal and the next one belongs to the next one's section. That works where banners do not —
the income statement prints no section banners at all, and a cash flow continuation page often
shows only a truncated running header.

Three signals are used, strongest first:

1. the section banner above the row, when it names a section we know (``section_hint``);
2. the next section subtotal at a higher ordinal — the accounting structure above;
3. the section of the nearest preceding mapped line, for a trailing row after the last subtotal.

WHO DECIDES THE TERMS. With a ``schema_version: 2`` rulebook loaded, none of the sweep's terms are
this module's opinion: ``residual_framework`` states when the sweep runs, which rows it may take,
what a component must record, the identity the section must then satisfy, and the six conditions
that send a section to review — and each of those is read here (:func:`_read_terms`,
:class:`_Residual`, :func:`_reconcile`). A per-concept ``residual_policy`` overrides the framework
for one residual (``population``, ``cross_section``, ``notes_as_source``, ``plug``, ``itemise``),
and ``never_sweep`` names what that residual must never absorb however similar the wording. Editing
any of those in the ontology changes what this stage does; that is the point of authoring them.

Two terms are declarations the engine refuses rather than implements. ``plug_behaviour: forbidden``
and ``derivation: forbidden`` say a residual is never computed as (reported subtotal − mapped
children): a plug hides a missed row inside a plausible number, while a sum of components leaves the
loss visible as an ``unallocated_gap`` the reconciliation reports. So a residual whose own policy
asks to be plugged is a contradiction in the rulebook, and it is reported as one instead of being
honoured.

THE FIVE PROHIBITIONS are read the same way (:func:`_read_prohibitions`), and each one switches on
the guard named beside it in ``_PROHIBITIONS``: delete the sentence from the rulebook and the guard
goes with it. They are not restatements of the sweep's per-row terms — every one of them catches a
residual holding a figure the sweep never took, which is the failure a section subtotal cannot show.

WHAT IS PROSE HERE, and deliberately left as prose. ``sweep.candidate_set``, ``itemisation.rule``
and ``reconciliation.identity`` each state in one sentence what several read terms already do, so
driving the engine from the sentence would only add a second, weaker copy of a live switch:

* ``candidate_set`` ("every printed value row on the FACE … whose resolved section equals the
  residual's single section_scope value") is the population built from ``population``,
  ``eligibility`` 1-4 and ``notes_as_source``, all read below. Its one independent clause — a
  SINGLE section_scope — is enforced, under prohibition 5, because a residual scoped to two
  sections has no candidate set at all.
* ``itemisation.rule`` is ``aggregation: sum_of_components`` (read) plus the promise that a swept
  row keeps its own label and sign, which :func:`_component` does by construction.
* ``reconciliation.identity`` is the equation :func:`_reconcile` evaluates through
  ``rollups.reconcile_section``; the terms that can vary — ``tolerance``, ``on_failure``,
  ``sections_without_reported_subtotal`` — are all read.

Those three sentences are held by ``tests/test_residual_framework.py``:
``test_the_reconciliation_identity_and_the_candidate_set_are_performed_as_written`` is the reference
they point at, alongside the itemisation and aggregation tests beside it.

Rows deliberately NOT routed: anything that is itself a subtotal or total (it would be counted
twice — by its role, and on the balance sheet and cash flow by its caption, `_TOTAL_CAPTION`), a
row of a statement-of-changes-in-equity matrix, a section header, an attribution caption, a per-share figure, a narrative sentence, a
note-reference-only row, and rows with no value at all — the eligibility list the framework prints,
each entry with its own test here. A row whose SECTION cannot be resolved is not swept either: it
goes to review, because guessing a section is exactly the cross-section rescue the block forbids.

Whether the routing is *correct* is not a matter of opinion: once residuals are in place, each
section subtotal must equal the sum of its children. The framework's reconciliation identity checks
that here, per column, and the structural stage checks the template's rollups again later — so a
mistake shows up as a reported gap rather than as a plausible-looking number.

Without a v2 rulebook (a v1 ontology, or none at all) the template-driven routing below is used
unchanged: the template's ``__others`` keys, the same three signals, no itemisation to record.
"""
from __future__ import annotations

import re
from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal

from app.core.models import DocumentModel
from app.core.models.enums import LineRole, PrintedIn
from app.core.models.line_item import ExtractedValue, LineItem
from app.core.stage import PipelineContext
from app.services.caption_shape import prose_reasons
from app.services.review_state import REVIEW_FLAG
from app.services.statement_sets import SET_NOT_READ_FLAG
from app.services.han import to_simplified
from app.services.mapping import (
    label_segments,
    normalize_label,
    section_of_banner,
    section_of_key,
    section_of_row,
    section_token_of_scope,
    strip_face_numbering,
)
from app.services.row_reconstruct import opens_a_bracket_it_never_closes
from app.services.rollups import SectionMembers, reconcile_section, section_members

# The two splits of an income statement's bottom lines (owners / non-controlling interests).
_SPLIT_TOKENS = frozenset({"profit_attributable_to", "total_comprehensive_income_attributable_to"})

# How a residual assignment is recorded on the line, so the review queue and the statement
# inspector can both say the figure was combined rather than identified.
FALLBACK_ALLOC = "fallback_combined"
# A PRINTED "Other …" LINE, not a leftover. A caption that matched its own bucket exactly ("Other
# current assets" against `bs_ca__other_current_assets`) is still released and swept (prohibition
# 2), so it lands in the same bucket by the only way in; this flag says the figure IS the filing's
# own Others line, so the review queue does not list it as a row swept there for want of a home.
REPORTED_OTHER = "reported_other"
#: The flag the mapper leaves on a row whose own caption's concept it refused by the row's printed
#: position (see `MapOntologyStage._non_operating_above_the_operating_profit`).
_REFUSED_BY_POSITION = "non_operating_refused:"
_ATTRIBUTION_LINE = re.compile(
    r"\b(non[-\s]?controlling|minorit(?:y|ies)|owners?\s+of\s+the\s+"
    r"(?:parent|company)|profit\s+attributable|loss\s+attributable|"
    r"minority\s+share(?:\s+of\s+results)?)\b",
    re.IGNORECASE,
)


def _sections_from_template(template_def: dict) -> dict[str, list[tuple[str, str, str]]]:
    """Per statement type, the sections in printed order as (section_token, subtotal_key,
    others_key). A section with no residual bucket is skipped — there is nowhere to put a line.
    """
    out: dict[str, list[tuple[str, str, str]]] = {}
    for st in (template_def or {}).get("statements", []):
        rows: list[tuple[str, str, str]] = []
        for sec in st.get("sections", []):
            kids = [c for c in sec.get("children", []) if c.get("canonical_key")]
            if not kids:
                continue
            others = next((c["canonical_key"] for c in kids
                           if c["canonical_key"].endswith("__others")), None)
            subtotal = next((c["canonical_key"] for c in kids
                             if c.get("role") in ("subtotal", "total")), None)
            if not others:
                continue
            # The token between the statement prefix and "__" is the section namespace
            # ("bs_current_liabilities__others" -> "current_liabilities").
            token = others.split("__", 1)[0].split("_", 1)[1]
            rows.append((token, subtotal or "", others))
        if rows:
            out[st.get("type", "")] = rows
    return out


def _has_value(li) -> bool:
    return any(ev.value is not None or ev.value_raw is not None for ev in li.values.values())


def _bases_of(li) -> frozenset:
    """The bases (consolidated, standalone) a row's figures are printed in."""
    return frozenset(str(getattr(ev.basis, "value", ev.basis))
                     for ev in (getattr(li, "values", None) or {}).values()
                     if getattr(ev, "basis", None) is not None)


def _page_of_row(li) -> int | None:
    """The page a face row was read from, off its first provenanced figure."""
    for ev in (getattr(li, "values", None) or {}).values():
        page = getattr(getattr(ev, "provenance", None), "page_index", None)
        if page is not None:
            return int(page)
    return None


def _rows_past_their_total(doc: DocumentModel) -> frozenset[int]:
    """``id(row)`` of each balance-sheet face row read under a banner whose section closed at its
    OWN total above it, with no grand total since (`face_context.banners_past_their_total`) — in
    every block the row is in. The rows the mapper reads in the section printed after their own
    (`map_ontology._balance_sheet_past_total`), and the ones `_section_of_row` stops at the next
    banner."""
    try:
        from app.services.face_context import _blocks_past_total, _face_blocks

        blocks, _ = _face_blocks(doc, want={"balance_sheet"})
        past = _blocks_past_total(doc, blocks)
    except Exception:  # noqa: BLE001 — without it every row walks down as it always has
        return frozenset()
    members: dict[int, int] = {}
    marked: dict[int, int] = {}
    for key, rows in blocks.items():
        for _page, row, _figures, _unit in rows:
            members[id(row)] = members.get(id(row), 0) + 1
            if (key, id(row)) in past:
                marked[id(row)] = marked.get(id(row), 0) + 1
    return frozenset(rid for rid, n in marked.items() if n == members.get(rid))


def _statement_map(doc: DocumentModel):
    """(page -> statement) plus the per-row lookup both paths use.

    The per-row lookup is `buckets.statement_resolver`, which asks the ROW before the page: a page
    can carry two statements, and this stage's section filter is what turned that into 78bn of
    parent-company equity and borrowings in the income statement's catch-all.
    """
    from app.services.buckets import statement_resolver

    stmt_by_page = {p.index: p.statement for p in doc.pages if p.statement}
    return stmt_by_page, statement_resolver(doc)


# --- eligibility vocabulary --------------------------------------------------------------------
# Rows that carry a figure and still are not a component of their section. Hardcoded like
# ``mapping.SECTION_WORDS``, and for the same reason: this is a property of how statements are
# printed, not of one rulebook. Each test is only REACHED while the framework's eligibility list
# still names it, so the rulebook decides which of them apply (see `_read_terms`).
_ATTRIBUTION = re.compile(
    # fix-all S5 (S5-05): 'ATTRIBUTABLE TO' INTRODUCES THE SPLIT only where it names who the money
    # belongs to (owners, shareholders, holders, members, the parent, non-controlling interests) or
    # opens the caption. Turk Telekom 2025 (sheet 6) 'Change in fair value of financial liability
    # attributable to change in credit risk of liability' 317,921 and its tax (79,480) are OCI
    # items, and refused as attribution captions they left total OCI 2024 at -5,833,792 against
    # -5,595,351 printed.
    r"^\W*attributable\s+to\b"
    # The owner word is a WHOLE word and not a possessive or a risk: 'attributable to changes in the
    # Group's own credit risk' and 'attributable to interest rate risk' name a cause of an OCI
    # movement, not who the money belongs to (review CR-3).
    r"|attributable\s+to\s+(?:[\w'’.&-]+\s+){0,3}?(?:owners?|(?:share|stock)\s*-?\s*holders?|"
    r"(?:equity\s+)?holders?|members?|parent|company|group|interests?|minorit\w*|"
    r"non-?\s*controlling)\b(?!['’]s)(?!\s+rates?\b)"
    r"|owners of the (parent|company)|non-?controlling interests?:"
    r"|归属于|歸屬於|母公司拥有人|母公司擁有人|本公司拥有人|本公司擁有人"
    # 归属母公司所有者的其他综合收益 — THE SAME PHRASE WITHOUT 于, which a mainland OCI block
    # prints. 归属于母公司所有者的净利润 carries it and matched; the OCI attribution line drops it
    # and did not, so 300319's -10,758,236.29 was swept into the income statement's catch-all as
    # an operating charge. An attribution line re-states money already in the line above it,
    # split by who owns it, which is why it is on this list at all.
    r"|归属母公司|歸屬母公司|归属少数股东|歸屬少數股東", re.IGNORECASE)
# "OF WHICH" IS A BREAKDOWN OF THE LINE ABOVE IT, not a line of its own.
#
# A mainland statement itemises inside a line with 其中：/ 其中: — "其中：营业收入" under 营业总收入,
# "其中：应收利息" under 其他应收款, "其中：对联营企业和合营企业的投资收益" under 投资收益 — and an
# HKEX one writes "of which" or "including". The amount is ALREADY IN the row above, so adding it
# to a section total counts the same money twice; in a residual that also means the component list
# claims a line the section never printed separately.
#
# MEASURED ON 000709: 其中：营业收入 121,616,519,837.62 was swept into
# `is_pl__other_operating_expenses` and, the expense residual being net of its charges, SUBTRACTED
# the company's entire revenue — operating profit came to -119,668,723,602.64 against a printed
# 800,840,003.25. 300319 swept 其中：营业收入 and 其中：对联营企业和合营 the same way.
#
# NOT A NARRATIVE TEST. `_is_narrative` asks whether a caption is prose; this row is a perfectly
# good caption naming a perfectly good amount, and a dedicated concept may still MAP it — 其中：数据资源
# and 其中：应收利息 are real disclosures. What it must not do is enter a section total a second time.
# THE SAME BREAKDOWN IN CAS'S OTHER SPELLING: the sub-levels of an enumerated statement line.
#
# `row_reconstruct._CAS_STATEMENT_LINE` reads the mainland spine — 一、营业总收入 … 八、每股收益 —
# and its comment says "a component is prefixed 其中： or 加： or 减：, or carries no prefix at
# all". That list is short by the two forms these filings actually print underneath those lines:
#
#     五、净利润（净亏损以"－"号填列）        1,619,087,223.63
#       （一）持续经营净利润                 1,619,087,223.63
#       （二）终止经营净利润
#     六、其他综合收益的税后净额              -37,916,928.33
#         （二）将重分类进损益的其他综合收益      -37,916,928.33
#           6.外币财务报表折算差额              -37,916,928.33
#
# Every indented line there is ALREADY INSIDE the enumerated line above it, and the innermost is
# inside both — so the sweep took the same money two and three times over, into the income
# statement's expense catch-all, where its arithmetic then charged it. 000709 contributed
# 1,619,087,223.63 twice and -37,916,928.33 twice; 300319 and 688008 the same shape.
#
# A CONCEPT MAY STILL MAP ONE. This is an exclusion from the RESIDUAL, not from the mapper: the
# OCI section's own concepts are printed exactly like this (3.其他权益工具投资公允价值变动 is
# `is_oci__unreal_gain_loss_investments`) and they still reach their concepts by caption. What
# stops is a catch-all adding them to a total that already contains them.
#
# THE ARABIC FORM REQUIRES A CJK CAPTION after the number, so "1." alone stays with
# `_NOTE_REF_ONLY` and an English "1. Revenue" is untouched — no HKEX filing enumerates this way,
# and the two shapes above are the mainland face's.
_CAS_SUB_ENUMERATED = re.compile(
    r"^\W*[(（]\s*[一二三四五六七八九十0-9０-９]+\s*[)）]\s*[^\s0-9０-９]"
    r"|^\W*[0-9０-９]+\s*[.．、]\s*[\u3400-\u9fff]")

_OF_WHICH = re.compile(
    r"^\W*(?:其中|其中|內中|内中)\s*[:：]"                      # 其中：… / 其中:…
    r"|^\W*(?:of which|including|thereof)\b\s*[:：]?"          # of which: … / including: …
    # fix-all S4 (S4-05): …and the German-English 'therein:' / 'hereof:'. Siemens 2025 (sheet 42)
    # prints 'therein: Income tax effects' (618) / 411 under each OCI block, the tax already inside
    # the row above it; swept, total other comprehensive income was 2,643 against a printed 3,361.
    r"|^\W*(?:therein|hereof)\b\s*[:：]?",
    re.IGNORECASE)
# …AND THE BREAKDOWN'S FURTHER LINES, which carry no marker. Only the FIRST line of a 其中 group is
# captioned 其中：; the rest are set beneath it with a bare caption, so `_OF_WHICH` cannot see them.
# `row_reconstruct` reads the group off the page and records each line's `parent_id` — see
# `row_reconstruct._breakdown_parent`, which also carries the measurement (000709's 永续债
# 7,001,608,333.33 swept into the equity residual beside the 其他权益工具 that contains it, and
# 应收股利 / 应付股利 beside 其他应收款 / 其他应付款).
#
# EXCEPT UNDER A STATEMENT-SPINE LINE. 二、营业总成本 prints its components as a 其中 group —
# 其中：营业成本, then 税金及附加 … 财务费用 aligned beneath it — and 一、营业总收入 the same. There the
# parent is the statement's own TOTAL, which no residual ever holds, and the breakdown IS the list of
# lines the section is made of: refusing them would empty the section rather than stop a double
# count. A breakdown of anything else — a line (其他权益工具), a total printed after its components
# (…合计) — is money the section already holds once.
_CAS_SPINE_LINE = re.compile(r"^\W*[一二三四五六七八九十]+、\s*(?![0-9０-９])\S")
# …AND THE ENGLISH CAS FACE'S, numbered in Roman: Kweichow Moutai 2025 (sheet 81) prints "II. Total
# operating cost 57,370,818,034.33" over "Including: Operating cost", "Interest expenses", "Taxes and
# surcharges" … "Financial expense". Read as a breakdown of a line, the components were refused and
# operating cost was lost from profit. A Roman number also opens counted lines elsewhere ("I Revenue
# from operations" on an Ind AS face), so only a numbered line no line of the set holds is the
# statement's own total here.
_ROMAN_SPINE_LINE = re.compile(r"^\W*[IVX]{1,5}\.\s+[A-Za-z]")


# fix-all S5 (S5-09) — A NUMBERED BLOCK WHOSE TOTAL IS PRINTED ON ITS HEADING. The mainland face prints
# its other comprehensive income as 六、其他综合收益的税后净额 66,341,399.44 and only then the parts,
# enumerated at up to three levels, down to the next spine line 七、综合收益总额 — the English CAS
# face the same with 'VI.' / 'VII.'. See `_numbered_blocks`.
_SPINE_HEADING = re.compile(
    r"^\W*(?:[一二三四五六七八九十]+、\s*(?![0-9０-９])\S"
    r"|(?:I|II|III|IV|V|VI|VII|VIII|IX|X|XI|XII)\s*[.．、]\s+[A-Za-z])")
_ENUM_LEVELS = (
    (1, re.compile(r"^\W*[(（]\s*(?:[一二三四五六七八九十]+|[IVX]+)\s*[)）]")),
    (2, re.compile(r"^\W*[0-9０-９]{1,2}\s*[.．、](?![0-9０-９])")),
    (3, re.compile(r"^\W*[(（]\s*[0-9０-９]{1,2}\s*[)）]")),
)
#: The non-controlling interests' share of the block, which no row beneath it breaks down.
_MINORITY_SHARE = re.compile(r"少数股东|少數股東|minority\s+(?:shareholders|interests?)"
                             r"|non-?\s*controlling\s+interests?", re.IGNORECASE)


def _enum_level(label: str) -> int:
    for level, pattern in _ENUM_LEVELS:
        if pattern.match(label):
            return level
    return 0


def _numbered_blocks(ordered: list, closes_of: dict, section_by_key: dict, statement_of,
                     printings) -> dict:
    """``{row id: (section, role)}`` — the rows of a numbered block whose TOTAL IS ITS HEADING.

    fix-all S5 (S5-09). A section's bound closing total printed on a spine line (六、 / VI.) with no
    row of its section bound above it in the printing opens that section for the rows printed
    beneath it, down to the next spine line. Inside it only the LEAVES of the enumeration are parts:
    a row with deeper-numbered rows beneath it ('（一）归属母公司所有者的…', '1．不能重分类进损益的…',
    '（二）将重分类进损益的…') is the heading total of those rows (``role`` "heading"). A
    non-controlling interests' line printed without a breakdown is a part too ("minority"), since
    the block's total holds it; every other attribution line stays refused.

    THE ARITHMETIC IS THE EVIDENCE: the block is read so only where its leaves (bound or not) add to
    the heading's total in every column the total prints. MEASURED on 688008 (sheets 153-154),
    000709 (sheet 86) and 300319 (sheets 102-104): every part of the OCI was 'section unresolved' or
    a sub-enumerated component, so total other comprehensive income could not be computed; the
    printed 六、 figure is its check, never its value."""
    out: dict = {}
    for ti, total in enumerate(ordered):
        section = closes_of.get(total.canonical_key or "")
        if (section is None or (total.confidence.method or "") in ("residual", "")
                or getattr(total, "printed_in", None) is not PrintedIn.FACE
                or not _SPINE_HEADING.match(_label(total))):
            continue
        own = _row_values(total)
        if not own or not any(v != 0 for v in own.values()):
            continue
        stmt, page = statement_of(total), _page_of_row(total)

        def same_printing(row, total=total, stmt=stmt, page=page) -> bool:
            pr = _page_of_row(row)
            return (getattr(row, "printed_in", None) is PrintedIn.FACE
                    and statement_of(row) in (None, stmt) and pr is not None and page is not None
                    and abs(pr - page) <= 1
                    and not (printings and _another_printing(total, row, printings)))

        # TOTAL FIRST: no row of the section is bound above it in its printing.
        above = []
        for prev in reversed(ordered[:ti]):
            if not same_printing(prev):
                break
            above.append(prev)
        if any(section_by_key.get(r.canonical_key or "") == section
               and (r.confidence.method or "") not in ("residual", "") for r in above):
            continue
        block = []
        for nxt in ordered[ti + 1:]:
            if not same_printing(nxt) or _SPINE_HEADING.match(_label(nxt)):
                break
            if _row_values(nxt):
                block.append(nxt)
        if not block:
            continue
        roles: dict = {}
        for i, li in enumerate(block):
            level = _enum_level(_label(li))
            deeper = i + 1 < len(block) and _enum_level(_label(block[i + 1])) > level
            if deeper:
                roles[li.id] = "heading"
            elif _MINORITY_SHARE.search(_label(li)) and any(v != 0 for v in _row_values(li).values()):
                roles[li.id] = "minority"
            elif _ATTRIBUTION.search(_label(li)):
                roles[li.id] = "attribution"
            else:
                roles[li.id] = "leaf"
        parts = [_row_values(li) for li in block if roles[li.id] in ("leaf", "minority")]
        adds = bool(parts)
        for col, value in own.items():
            printed = [f[col] for f in parts if col in f]
            if (value != 0 and not printed) or sum(printed, Decimal(0)) != value:
                adds = False
                break
        if not adds:
            continue
        for li in block:
            out[li.id] = (section, roles[li.id])
    return out


def _total_first_sections(ordered: list, closes_of: dict, statement_of, printings) -> dict:
    """``{row id: section}`` — fix-all S5 (S5-08): A BALANCE SHEET THAT PRINTS EACH SECTION'S TOTAL
    ABOVE ITS ROWS puts the rows in the section of the total printed ABOVE them.

    A printing whose first figured row is a bound section total is total-first (`_closed_above`
    reads it so). There a row is placed by the bound section total printed above it, down to the
    next bound section total or statement total — but only where the arithmetic says so: in every
    column the total prints, the rows between add to it (within the filing's rounding), either all
    of them that are not printed subtotals, or a printed 'Subtotal' and the rows after it (held for
    sale). MEASURED on Turk Telekom 2025 (sheets 2-3): 'Total current assets' 115,153,435 over the
    current rows, 'Subtotal' 114,286,704 and 'Non-current assets classified as held for sale'
    866,731; the walk down to the next subtotal put prepayments, other current assets and the held
    for sale into non-current assets, and every current liability into non-current liabilities."""
    out: dict = {}
    rows = [li for li in ordered if getattr(li, "printed_in", None) is PrintedIn.FACE
            and (statement_of(li) or "") == "balance_sheet" and _row_values(li)
            and not _years_as_figures(li)]
    groups: list[list] = []
    for li in rows:
        if groups:
            last = groups[-1][-1]
            pa, pb = _page_of_row(last), _page_of_row(li)
            if (pa is not None and pb is not None and 0 <= pb - pa <= 1
                    and not (printings and _another_printing(last, li, printings))):
                groups[-1].append(li)
                continue
        groups.append([li])

    def bound(li) -> bool:
        return bool(li.canonical_key) and (li.confidence.method or "") not in ("residual", "")

    def subtotal_shaped(li) -> bool:
        # A printed subtotal by its caption, or by its role where no line claimed it: a line the
        # rulebook rolls up (Inventories over its stocks) is a part of the section, whatever role
        # the reader gave its row.
        return (_reads_as_total(li.source_label or "") is not None
                or (li.role in (LineRole.SUBTOTAL, LineRole.TOTAL) and not bound(li)))

    for group in groups:
        first = group[0]
        if not (bound(first) and (first.canonical_key or "") in closes_of):
            continue
        for i, total in enumerate(group):
            section = closes_of.get(total.canonical_key or "") if bound(total) else None
            if section is None:
                continue
            seg: list = []
            for li in group[i + 1:]:
                if (bound(li) and not li.canonical_key.startswith("engine_")
                        and ((li.canonical_key or "") in closes_of
                             or _reads_as_total(li.source_label or "") is not None
                             or li.role is LineRole.TOTAL)):
                    break                    # the next section total, or the statement's
                seg.append(li)
            if not seg:
                continue
            own = _row_values(total)
            plain = [_row_values(li) for li in seg if not subtotal_shaped(li)]
            ok = _run_adds_to(plain, own, tolerant=True) is not None if len(plain) >= 2 else False
            if not ok:
                last_sub = max((k for k, li in enumerate(seg) if subtotal_shaped(li)), default=None)
                if last_sub is not None:
                    tail = [_row_values(li) for li in seg[last_sub:]]
                    ok = len(tail) >= 2 and _run_adds_to(tail, own, tolerant=True) is not None
            if ok:
                for li in seg:
                    out[li.id] = section
    return out


def _last_digit(value: Decimal) -> Decimal:
    """One unit of the last digit a figure is printed to: 1 for 1,455, 0.01 for 4.64."""
    exponent = value.as_tuple().exponent
    return Decimal(1).scaleb(min(exponent, 0)) if isinstance(exponent, int) else Decimal(1)


def _run_adds_to(run: list[dict], own: dict, *, tolerant: bool) -> str | None:
    """Whether the run of rows adds to ``own``: ``"exact"``, ``"rounding"`` or None.

    fix-all S4 (S4-02). A PART PRINTING A NIL DASH IN A COLUMN COUNTS NIL THERE: Repsol 2025 (sheet 14)
    prints 'Investments in joint ventures and associates: (97) / (1)' over 'Valuation gains (94) /
    (1)' and 'Amounts transferred (3) / —', and the dash left the run one figure short in 2024, so the
    heading was swept beside its parts. At least two parts must print a figure in some column the
    total prints, and one such column must add EXACTLY to a figure that is not nil.

    A FILING ROUNDS EACH LINE, AND ITS SUBTOTAL CAN BE ONE OFF in a column (``tolerant``): OMV 2025
    (sheet 375) 'Equity of stockholders of the parent' 16,331 / 17,868 over 327, 1,985 / 1,986 and
    14,019 / 15,554 — exact in 2025, 17,867 in 2024 — was swept into Other Reserves beside the
    reserves it totals, and total equity came out at 38,897 against a printed 22,567. With one column
    exact, every other column may differ by one unit of its last printed digit, on a figure of ten
    units or more, for a run of three rows or more (the callers say which); never zero columns only."""
    exact = rounded = 0
    for col, value in own.items():
        printed = [f[col] for f in run if col in f]
        total = sum(printed, Decimal(0))
        if total == value:
            if value != 0 and len(printed) >= 2:
                exact += 1
            continue
        unit = _last_digit(value)
        if not tolerant or abs(total - value) > unit or abs(value) < 10 * unit:
            return None
        rounded += 1
    if not exact:
        return None
    return "rounding" if rounded else "exact"


# fix-all S4 (S4-03): THE IFRS-TAXONOMY NAME OF AN OCI BLOCK'S TOTAL — "Other comprehensive income
# (loss), before taxes, currency translation differences" — can follow a block of ONE row: LATAM 2025
# (sheet 6) prints the translation gain 218,543 and then that total of it, 218,543, and both were swept.
# The same holds for the tax of a block, "Income tax relating to other comprehensive income that will
# not be reclassified to income" 662, printed under the one tax row it totals (LATAM, the same page).
# Only these shapes may total a run of one row, only a run printed directly above it, and only a row
# the sweep would take on its own caption (a narrative row above is not counted).
_OCI_BLOCK_TOTAL = re.compile(
    r"^\W*other\s+comprehensive\s+(?:\(?(?:income|loss|expense)(?:e?s)?\)?\s*/?\s*)+,?\s*"
    r"(?:before|net\s+of|after)\s+(?:income\s+)?tax(?:es|ation)?\s*,\s*\S"
    r"|^\W*(?:total\s+)?income\s+tax(?:es)?\s+(?:relating|related)\s+to\s+(?:the\s+)?(?:components\s+of\s+)?"
    r"other\s+comprehensive\s+(?:income|loss)\s+(?:(?:that|which)\s+(?:will|may)\s+(?:not\s+)?be"
    r"|(?:not\s+)?to\s+be)\s+(?:subsequently\s+)?reclassified\b", re.IGNORECASE)


def _sums_of_the_rows_above(ordered: list, stops=lambda li: False, skip: frozenset = frozenset(),
                            found: dict | None = None) -> set:
    """Ids of face rows that are, in every column they print, exactly the sum of the run of rows
    printed directly above them on the same page — a subtotal whose caption does not say so.

    Welltower's 2024 balance sheet prints "Net real property owned", "Right of use assets, net",
    "Investments in sales-type leases, net", "Real estate loans receivable …" and then "Net real
    estate investments 43,851,677 / 38,775,913", their sum. No "Total" in the caption, so the sweep
    took it into the other non-current assets beside the rows it totals: 45,828,981 published
    against the 1,977,304 those rows hold. The arithmetic is the evidence, and it has to be the
    whole of it: two rows or more, the sum exact (`_run_adds_to`; a run of three rows or more may be
    off by the filing's rounding in a column). A row the reader already reads as a subtotal
    (`LineRole.SUBTOTAL`) is refused by its role.

    THE RUN STOPS AT A SECTION'S BOUND CLOSING TOTAL (``stops``): a subtotal adds the rows of its
    own section, never across the total that closes the section above it. ICL 2025's cash flow (p348) prints, from
    'Change in other receivables' (22) down across 'Net cash provided by operating activities'
    1,056 to 'Proceeds from divestiture' 1, a run that adds by chance to (9), the figure of the next
    row 'Payments from settlement of derivatives, net'. Taken for a subtotal, that row was left out
    of investing: (906) computed against (915) printed.

    fix-all S4 (S4-02): THE PARTS OF A HEADING PRINTED ABOVE THEM (``skip``, `_sums_of_the_rows_below`)
    are inside their heading's figure, and a subtotal of headings adds the headings: Repsol 2025
    (sheet 14) 'OCI - ITEMS RECLASSIFIABLE' (2,361) / 605 is 39 - 2,233 - 97 - 70, four headings each
    over its own parts, and was swept with them. ``found`` collects the rows matched only within
    rounding, for the log.
    """
    out: set = set()
    by_page: dict[int | None, list] = {}
    for li in ordered:
        by_page.setdefault(_page_of_row(li), []).append(li)
    for page, rows in by_page.items():
        if page is None:
            continue
        figures = [_row_values(li) for li in rows]
        for i, own in enumerate(figures):
            if not own or rows[i].id in skip:
                continue
            single = bool(_OCI_BLOCK_TOTAL.match(_label(rows[i])))
            run: list[dict] = []
            for start in range(i - 1, -1, -1):
                if rows[start].id in skip:
                    continue
                if not figures[start] or stops(rows[start]):
                    break
                run.insert(0, figures[start])
                if len(run) == 1:
                    if single and not _is_narrative_row(rows[start]) \
                            and all(run[0].get(col, Decimal(0)) == value
                                      for col, value in own.items()) \
                            and any(v != 0 for v in own.values()):
                        out.add(rows[i].id)
                        break
                    continue
                how = _run_adds_to(run, own, tolerant=len(run) >= 3)
                if how is not None:
                    out.add(rows[i].id)
                    if how == "rounding" and found is not None:
                        found[rows[i].id] = len(run)
                    break
    return out


def _parts_of_a_claimed_line(ordered: list, claimed_line=lambda li: False,
                             stops=lambda li: False) -> set:
    """Ids of UNCLAIMED face rows printed directly above or below a row a concept CLAIMED as a LINE,
    that add to it exactly in every column it prints — its printed parts. The mirror of
    `_sums_of_the_rows_above`: there the unclaimed row is the subtotal; here the subtotal is claimed,
    and its parts are money a line already holds.

    MEASURED on Toyota's 2026 20-F (sheet 163): 'Sales of products' 45,865,949 and 'Financial
    services' 4,819,003 print above 'Total sales revenues' 50,684,952, which binds the face's
    revenue part. Swept, both went into other operating expenses, and the operating profit shown was
    -46,918,736 against a printed 3,766,216 (review R7). Two rows or more, every one unclaimed and
    printing a figure, the sum exact (`_run_adds_to`, a nil dash counting nil). A section's closing
    total (``claimed_line`` says no) is not a line: the rows above it are the section's own rows,
    which the sweep must take.

    fix-all S4 (S4-04): A BOUND SUBTOTAL THAT ADDS LINES ONLY IS SUCH A LINE TOO (`_sums_of_lines`;
    never a margin, whose rows above are the previous margin and the section's own lines), and so
    is a template line whose row the reader read as a subtotal. BHP 2026 (sheet 131) prints 'Financial expenses'
    (2,059) and 'Financial income' 604 above 'Net finance costs' (1,455), which binds Net Interest
    Income(Expense); both were swept into Other Non-Operating Inc(Exp), and the finance costs were
    deducted twice from the profit before tax. AND THE PARTS CAN BE PRINTED BELOW the line: Dangote
    2024 (sheet 155) prints 'Acquisition of property, plant and equipment' (423,045), bound, over
    'Additions to property, plant and equipment' (413,777) and 'Change in non-current prepayments'
    (9,268); swept into Other investing cash flows, net investing came out at -1,257,822 against a
    printed -834,779. A run stops at the next claimed row, a bound total or a printed subtotal
    (``stops``): Lux Island Resorts 2025 (sheet 62) prints EBITDA, refused as a subtotal, and
    'Depreciation and amortisation' above the bound operating profit, which is their sum — the
    statement's own arithmetic, not a breakdown of the line.
    """
    out: set = set()
    by_page: dict[int | None, list] = {}
    for li in ordered:
        by_page.setdefault(_page_of_row(li), []).append(li)
    for page, rows in by_page.items():
        if page is None:
            continue
        figures = [_row_values(li) for li in rows]
        for i, own in enumerate(figures):
            if not own or not claimed_line(rows[i]):
                continue
            for start in range(i - 2, -1, -1):
                run = figures[start:i]
                if (any(not f for f in run) or rows[start].canonical_key or stops(rows[start])
                        or stops(rows[i - 1])):
                    break
                if _run_adds_to(run, own, tolerant=False) is not None:
                    out.update(r.id for r in rows[start:i])
                    break
            for end in range(i + 3, len(rows) + 1):
                run = figures[i + 1:end]
                if any(not f for f in run) or any(r.canonical_key or stops(r)
                                                  for r in rows[i + 1:end]):
                    break
                if _run_adds_to(run, own, tolerant=False) is not None:
                    out.update(r.id for r in rows[i + 1:end])
                    break
    return out


def _holds_a_set_line(li) -> bool:
    """Whether a row is bound to a line of the set (not a placeholder for an unread caption)."""
    key = li.canonical_key or ""
    return bool(key) and not key.startswith("engine_unclassified")


def _broken_down_rows(ordered: list) -> set:
    """Ids of face rows printed as a further line of a 其中 breakdown of a row the section counts."""
    by_id = {li.id: li for li in ordered}
    out: set = set()
    for li in ordered:
        parent = by_id.get(getattr(li, "parent_id", None))
        if parent is None or _CAS_SPINE_LINE.match(_label(parent)):
            continue
        if _ROMAN_SPINE_LINE.match(_label(parent)) and not _holds_a_set_line(parent):
            continue
        out.add(li.id)
    return out


# A per-share figure is a ratio in cents, not an amount: added into a section subtotal it is
# nonsense, and it is small enough that no rollup notices.
_PER_SHARE = re.compile(r"per share|per ordinary share|每股|hk cents|rmb cents", re.IGNORECASE)
# …AND THE COUNT OF SHARES IT IS DIVIDED BY. An IFRS income statement prints it under the EPS line —
# "Number of shares used in the calculation ('000)  29,322  29,322" — and it is a number of
# shares, not an amount of money. MEASURED on Vivo Energy Mauritius 2025 (p66): swept into the OCI
# residual, it turned other comprehensive loss (15,766) / (9,511) into +13,556 / +19,811. Share-count
# wording only: "Shares issued", a transaction in money on an equity statement, is not matched.
_SHARE_COUNT = re.compile(
    r"\bnumber\s+of\s+(?:ordinary\s+|equity\s+)?shares\b"
    r"|\bweighted\s+average\s+(?:number\s+of\s+)?(?:ordinary\s+|equity\s+)?shares\b"
    # lane C2: the count named by its kind as well — 'Number of weighted average ordinary shares
    # (in Ms)' and '... diluted shares (in Ms)' (Ryanair 2026, p273: 1,055.5 / 1,064.4 swept as euro
    # millions into Other Operating Expenses), 'Weighted average number of basic shares'.
    r"|\bnumber\s+of\s+(?:weighted\s+average\s+)?(?:(?:ordinary|equity|basic|diluted|common)\s+)+shares\b"
    r"|\bweighted\s+average\s+(?:number\s+of\s+)?(?:(?:ordinary|equity|basic|diluted|common)\s+)+shares\b"
    r"|\bshares\s+in\s+issue\b.*\(\s*(?:'|‘|’)?000\s*\)"
    r"|股份数|股數|股数", re.IGNORECASE)


# …AND THE EPS LINES PRINTED BY THEIR KIND ALONE. An Ind AS statement heads them "Earnings per equity
# share of face value of ₹10 each" and captions each line "Basic (Rs.)", "Diluted (in ₹)" — the
# heading is a caption-only line the reader keeps for no row, so the line itself says only basic or
# diluted, with the currency it is quoted in. MEASURED: swept into the OCI residual on IndiGo 2024/25
# (187.93 / 211.84 and 187.67 / 211.61, p233; the same on p153), Asian Paints 2025/26 (p183), JSW
# 2024/25 (p218) and Laurus Labs 2025/26 (p104). The whole caption must be the kind AND the
# bracketed unit it is quoted in (the ₹ glyph comes through as "`", "I" or "J" on some of these
# PDFs): a bare "Basic" is far too generic to veto on its own, and is read as a per-share figure
# only under a per-share heading (`_per_share_rows`).
_EPS_KIND_ONLY = re.compile(
    r"^\W*(?:basic|diluted)(?:\s*(?:and|&|/)\s*(?:basic|diluted))?\s*"
    r"\(\s*[^()\d]{1,16}\)\s*$", re.IGNORECASE)
_PER_EQUITY_SHARE = re.compile(r"per\s+equity\s+share", re.IGNORECASE)


# lane C2 — …AND THE OTHER FIGURES A PAGE PRINTS THAT ARE NOT MONEY: a count ("Number of stores",
# "Number of employees (in thousand FTEs)"), a price ("Share price at Euronext (€)"), a market value
# or a rate ("Year-end exchange rate (€ per $)"). MEASURED on Ahold Delhaize 2025 (p64, the
# five-year key-figures table read as a balance sheet): seven such rows swept into Other current
# assets, 41,738 of the 72,256 shown against 11,923 printed. A caption that OPENS on "number of",
# or names a headcount, a share price, a market capitalisation or a rate per a currency unit.
_NOT_AN_AMOUNT = re.compile(
    r"^\W*(?:(?:average|total)\s+)?number\s+of\b|\bheadcount\b|\bFTEs?\b|\bshare\s+price\b"
    r"|\bmarket\s+capitali[sz]ation|\bexchange\s+rates?\b[^()]*\([^()]*\bper\b",
    re.IGNORECASE)


# Stage S8 (cause I7) — …AND THE AUTHORISED CAPITAL. A balance sheet in the Indonesian or Thai form
# prints the shares the company MAY issue above the ones it has issued. Astra 2025 (sheet 427):
# '- Authorised - shares with par value of Rp50' 60,000,000,000 — a count of shares — was swept into
# Other Reserves and total equity came out at 60,000,040,000-odd against 290,812 printed. A caption
# that OPENS on authorised (after its dashes) names that memo, never a balance of equity.
_AUTHORISED_CAPITAL = re.compile(r"^\W*authori[sz]ed\b", re.IGNORECASE)


# fix-all S4 (S4-07) — …BUT THE ISSUED CAPITAL IS AN AMOUNT, whatever par-value wording is glued to its
# caption. Astra 2025 (sheet 427) prints the authorised description over the issued line, and the
# reader joins them: '- Authorised - shares with par value of Rp50 (full Rupiah) per share - Issued
# and fully paid -' 2,024 / 2,024. Its 'per share' and its opening 'Authorised' refused the share
# capital as a per-share figure, and total equity came out at 288,788 against a printed 290,812. A
# caption naming the ISSUED (paid-up) capital is the balance of share capital; a share count stays
# refused by its own wording (`_SHARE_COUNT`, `_NOT_AN_AMOUNT`).
_ISSUED_CAPITAL = re.compile(
    r"\bissued\s+and\s+(?:fully\s+)?paid\b|\bpaid[\s-]*up\s+(?:share\s+)?capital\b"
    r"|\bfully\s+paid[\s-]*up\b", re.IGNORECASE)


def _is_per_share_row(row) -> bool:
    label = _label(row)
    if _SHARE_COUNT.search(label) or _NOT_AN_AMOUNT.search(label):
        return True
    if _ISSUED_CAPITAL.search(label):
        return False
    return bool(_PER_SHARE.search(label) or _PER_EQUITY_SHARE.search(label)
                or _EPS_KIND_ONLY.match(label) or _AUTHORISED_CAPITAL.match(label))


# …AND THE REGISTERED CAPITAL PRINTED UNDER A HEADING THE READER DOES NOT KEEP. Delta Electronics
# (Thailand) 2025 prints 'Share capital / Registered / 12,590,000,000 ordinary shares of Baht 0.1
# each 1,259,000,000 / Issued and fully paid / 12,473,816,140 ordinary shares of Baht 0.1 each
# 1,247,381,614'. The two headings carry no figure and are dropped, so the two rows arrive side by
# side, and the registered one was swept into Other Reserves: total equity 97,985,906,680 against
# 96,726,906,680 printed — exactly 1,259,000,000 more. Two rows next to each other that name the
# same class of share at the same par value cannot both be issued capital; the one naming MORE
# shares, printed first, is the registered (authorised) capital.
_SHARES_OF_PAR = re.compile(
    r"^\W*([\d][\d,. ]*\d)\s+((?:ordinary|common|preference|preferred)\s+shares?\s+"
    r"(?:of|at|with\s+a\s+par\s+value\s+of)\s+.+?)\s*$", re.IGNORECASE)


def _registered_capital_rows(ordered: list) -> set:
    """Ids of face rows that print the registered (authorised) share capital beside the issued."""
    out: set = set()
    prev = None
    for li in ordered:
        if getattr(li, "printed_in", None) is not PrintedIn.FACE:
            continue
        m = _SHARES_OF_PAR.match(_label(li))
        if m and prev is not None:
            pm, prow = prev
            try:
                count, prev_count = (int(re.sub(r"\D", "", m.group(1))),
                                     int(re.sub(r"\D", "", pm.group(1))))
            except ValueError:
                count = prev_count = 0
            same_class = (re.sub(r"\s+", " ", m.group(2)).lower()
                          == re.sub(r"\s+", " ", pm.group(2)).lower())
            if (same_class and prev_count > count > 0
                    and _page_of_row(li) == _page_of_row(prow)):
                out.add(prow.id)
        prev = (m, li) if m else None
    return out
# "Note 12", "附註12", "(a)", "12", "" — a row whose caption identifies nothing at all.
#
# EVERY ALTERNATIVE IS REFERENCE-SHAPED. The single pattern this replaces made every part optional
# and ended in ``[\w.()]{0,3}``, so it matched ANY caption of three characters or fewer — and a
# three-letter caption can be a whole line of a statement. Measured on a real HK income statement,
# "Tax" was ruled out as "a caption that identifies nothing at all", so the tax line never reached
# the residual router and an analyst saw it as unmapped; "VAT" and "Fee" go the same way. A
# reference is a NUMBER or a bracketed letter, not an arbitrary short word.
_NOTE_REF_ONLY = re.compile(
    r"^\W*(?:notes?|附注|附註)\s*[\d.]*\s*[\w.()]{0,3}\W*$"   # "Note", "Note 12", "note 12(a)"
    r"|^\W*[\d.]+\s*[()\w]{0,3}\W*$"                         # "12", "12.", "12(a)"
    # "(a)", "(iv)", "(12)" — and "（一）", the same marker in CJK numerals, which a mainland
    # statement uses for its sub-levels and which arrives bare when the caption beside it is lost.
    r"|^\W*[(（]\s*[a-z0-9ivx一二三四五六七八九十]{1,3}\s*[)）]\W*$"
    # "七、70", "七、61" — a MAINLAND note reference, printed in the same form as the statement
    # spine and arriving as a row's whole label when the caption beside it is lost.
    # `row_reconstruct._CAS_STATEMENT_LINE` already refuses to read these as a subtotal ("A note
    # reference is not a subtotal of anything"); this is the same fact at the sweep.
    r"|^\W*[一二三四五六七八九十]+\s*[、,]\s*[\d.]+\W*$"
    r"|^\W*$",                                                # nothing at all
    re.IGNORECASE)
# The bare sub-captions of a per-share block. An HKEX income statement prints
#
#     LOSS PER SHARE
#        Basic                          (1.23)
#        Diluted                        (1.23)
#
# so the only row whose CAPTION says "per share" is the heading, which carries no value and is
# dropped as a header anyway. The two rows that carry the figures are captioned "Basic" and
# "Diluted" — matched by nothing, swept into whatever section was nearest, and a per-share figure in
# cents added into the tax charge moves profit for the year by a rounding error nobody can find. This
# is what put "loss per share" inside Total tax expense on a real filing.
#
# Matched only UNDER a per-share heading (see ``_per_share_rows``), never on the caption alone:
# "Basic" is too generic a word to veto a row on by itself.
# Bilingual, because an HKEX statement prints both halves on one row: the real filing this was
# found on reads "– Basic －基本" and "– Diluted －攤薄". Matching only the English left both rows
# unrecognised and swept, which is the whole defect. Either language alone also matches, so a
# Chinese-only or English-only filing is covered by the same pattern.
_PER_SHARE_WORD = r"(?:basic|diluted|基本|攤薄|摊薄|稀釋|稀释)"
_PER_SHARE_SUB = re.compile(
    rf"^\W*{_PER_SHARE_WORD}(?:\s*(?:and|/|,|&|－|-|—)?\s*{_PER_SHARE_WORD})*"
    rf"\s*(?:\([^)]*\)|（[^）]*）)?\W*$",
    re.IGNORECASE)


def _per_share_rows(ordered: list) -> set:
    """Row ids inside a per-share block: the heading, and the sub-captions beneath it.

    The block ends at the first row that is neither — a per-share heading scopes its own
    "Basic"/"Diluted" pair and nothing further down the page.
    """
    out: set = set()
    in_block = False
    for row in ordered:
        label = _label(row)
        if _PER_SHARE.search(label) and not _ISSUED_CAPITAL.search(label):
            in_block = True
            out.add(row.id)
            continue
        if in_block and _PER_SHARE_SUB.match(label):
            out.add(row.id)
            continue
        if label:
            in_block = False
    return out

# Prose arrives as a row because it carries a figure. Routed into a section it moves that
# section's subtotal by whatever the sentence happened to contain.
_NARRATIVE = re.compile(r"comprise|as follows|the following|如下|包括以下", re.IGNORECASE)
# fix-all S4 (S4-01) — "INCLUDED IN" NAMES WHERE A FIGURE IS, which a sentence does and a cash-flow
# line does too: BHP 2026 (sheet 133) prints 'Exploration and evaluation expenditure expensed and
# included in operating cash flows' 347 / 346 / 399 under investing, the add-back of the cost the
# operating section already deducted. Refused as prose, net investing cash flows came out at -13,043
# against a printed -12,011. Tested only on a row whose figures are NOT in the statement's columns.
_NARRATIVE_OFF_COLUMNS = re.compile(r"include[sd]? in", re.IGNORECASE)
_MAX_CAPTION_WORDS = 12
_MAX_CAPTION_HAN = 30


def _label(row) -> str:
    """The caption of a face row or of a note row — the eligibility tests apply to both."""
    return getattr(row, "source_label", None) or getattr(row, "raw_label", "") or ""


# A STATEMENT'S OWN COLUMNS are its period columns: a figure the reader placed under "current" or
# "prior". A figure it could only key positionally ("current_col1", "prior_col0") sits where no
# period heading is, which is where a signature block's membership numbers and a footnote's inline
# amounts land.
_STATEMENT_COLUMNS = frozenset({"current", "prior"})
# A 10-K STATEMENT PRINTS THREE YEARS, and the third is read as `col2`. Counted out, no 10-K
# income-statement or cash-flow row was ever in the statement's columns, so every caption past
# `_MAX_CAPTION_WORDS` was refused as a narrative row whatever its shape. Nike's FY2026 cash flow
# lost "(Increase) decrease in prepaid expenses, operating lease right-of-use assets and other
# current and non-current assets" (519 / -224 / -260) that way, with operating cash flow summing
# short of the printed 2,868. Set by the sweep for a 10-K only (`ctx.us_10k_filing`).
_TEN_K_STATEMENT_COLUMNS = frozenset({"current", "prior", "col2"})
_THREE_YEAR_FACES: ContextVar[bool] = ContextVar("three_year_faces", default=False)
# fix-all S4 (S4-01) — …AND ANY FACE PRINTS MORE THAN TWO COLUMNS WHEN ITS OWN LINES DO. A 20-F, an
# Australian or an Argentine annual report prints three years (BHP 2026 sheet 133, Pampa 2025 sheet
# 10, Nokia 2025 sheet 200, Ryanair 2026 sheet 274), and a Korean one prints its won figures beside a
# convenience translation into dollars (Samsung 2025 sheet 14: current / prior / current_col2 /
# prior_col3). None of their long-captioned rows was in the statement's columns, so each was refused
# as a narrative row whatever its shape: BHP lost 'Impairments of property, plant and equipment,
# financial assets and intangibles net of reversals' 2,406 from operating cash flow (19,372 against
# a printed 21,778), Samsung 'Net decrease (increase) in short-term financial assets at fair value
# through profit or loss' 11,163 from investing. A column is the statement's own when the page's
# BOUND rows print in it too — `_page_columns`, set by the sweep — which a signature block's numbers
# or a footnote's inline amounts never are.
_PAGE_COLUMNS: ContextVar[dict | None] = ContextVar("page_columns", default=None)


def _page_columns(ordered: list) -> dict[int, frozenset]:
    """``{page: period labels}`` the page's BOUND face rows print beside current and prior."""
    out: dict[int, set] = {}
    for li in ordered:
        key = getattr(li, "canonical_key", None) or ""
        if (getattr(li, "printed_in", None) is not PrintedIn.FACE or not key
                or key.startswith("engine_")
                or (getattr(li.confidence, "method", "") or "") == "residual"):
            continue
        labels = {getattr(ev, "period_label", None) for ev in (li.values or {}).values()
                  if getattr(ev, "value", None) is not None
                  and getattr(ev, "column_index", None) is None}
        page = _page_of_row(li)
        if page is not None and labels & _STATEMENT_COLUMNS:
            out.setdefault(page, set()).update(labels)
    return {page: frozenset(labels) for page, labels in out.items()}


def _in_statement_columns(row) -> bool:
    """Whether a FACE row carries its figures in the statement's own period columns, and only there."""
    if getattr(row, "printed_in", None) is not PrintedIn.FACE:
        return False
    values = getattr(row, "values", None) or {}
    labels = {getattr(ev, "period_label", None) for ev in values.values()
              if getattr(ev, "value", None) is not None}
    columns = _TEN_K_STATEMENT_COLUMNS if _THREE_YEAR_FACES.get() else _STATEMENT_COLUMNS
    if not labels:
        return False
    if labels <= columns:
        return True
    if not labels & _STATEMENT_COLUMNS:
        return False
    return labels - _STATEMENT_COLUMNS <= (_PAGE_COLUMNS.get() or {}).get(_page_of_row(row), frozenset())


def _totals_of_residuals(ctx, residual_keys: set[str]) -> dict[str, tuple[str, frozenset[str]]]:
    """``{residual: (the template total that sums it, every key that total reaches)}``.

    THE SECTION'S SUBTOTAL IS THE ONE THAT TOTALS ITS RESIDUAL. `rollups.reconcile_section` takes
    the highest-priority subtotal the section prints and every other concept scoped to it, which is
    right where the section prints one total. The US GAAP template ends its financing section with
    the cash roll-forward — the effect of exchange rates, the net change in cash, the opening
    balance — and the set ranks the net change in cash level with the financing total and after
    it, so the financing section was reconciled against the net change in cash with the exchange
    effect and the opening cash counted as financing lines. Every 10-K measured reported an
    unallocated gap in financing whatever its rows: Nike FY2026 "reported=99" — its net increase in
    cash — against dedicated 5,276; Alphabet, BlackRock, Walmart and Welltower the same.

    The template names the total a residual belongs to: the plain sum whose children include it —
    `cf_financing__cash_flows_from_finance_activities` for "Other financing activities". Only a
    plain sum, and only one: a difference, magnitudes or a total built from parts of a printed line
    are left to the section rule, as is a residual two totals claim. What it reaches is followed
    through the template's rollups, so a total built from intermediate subtotals reaches their
    lines (`structural_checks._rollup_reach` reads the same tree).
    """
    template = getattr(ctx, "template_def", None) or getattr(ctx, "template", None)
    if hasattr(template, "model_dump"):
        template = template.model_dump(mode="json")
    from app.services.rollups import calculated_nodes

    nodes = calculated_nodes(template or {})
    kids = {key: list((node.get("rollup") or {}).get("children") or [])
            for key, node in nodes.items()}

    def reach(key: str, seen: frozenset[str] = frozenset()) -> frozenset[str]:
        if key not in kids or key in seen:
            return frozenset({key})
        out: frozenset[str] = frozenset()
        for child in kids[key]:
            out |= reach(child, seen | {key})
        return out

    found: dict[str, list[str]] = {}
    for key, node in nodes.items():
        rollup = node.get("rollup") or {}
        if ((rollup.get("op") or "sum") != "sum" or rollup.get("cost_magnitude_children")
                or rollup.get("parts_of_printed") or rollup.get("reported_total_key")):
            continue
        for child in kids[key]:
            if child in residual_keys:
                found.setdefault(child, []).append(key)
    return {res: (totals[0], reach(totals[0])) for res, totals in found.items()
            if len(totals) == 1}


def _template_reach(ctx):
    """``key -> every key its template rollup reaches`` (a key with no rollup reaches itself)."""
    template = getattr(ctx, "template_def", None) or getattr(ctx, "template", None)
    if hasattr(template, "model_dump"):
        template = template.model_dump(mode="json")
    from app.services.rollups import calculated_nodes

    nodes = calculated_nodes(template or {})
    if not nodes:
        return None
    kids = {key: list((node.get("rollup") or {}).get("children") or [])
            for key, node in nodes.items()}
    memo: dict[str, frozenset[str]] = {}

    def reach(key: str, seen: frozenset[str] = frozenset()) -> frozenset[str]:
        if key in memo:
            return memo[key]
        if key not in kids or key in seen:
            return frozenset({key})
        out: frozenset[str] = frozenset({key})
        for child in kids[key]:
            out |= reach(child, seen | {key})
        memo[key] = out
        return out
    return reach


def _against_its_own_total(mem, own_total, values: dict, col, reach_of=None,
                           res_key: str | None = None) -> object:
    """The section to reconcile one column against — `mem`, unless the section rule would take a
    total other than the residual's own (`_totals_of_residuals`).

    Only then: where the section's closing subtotal IS the residual's total, as on every HKFRS and
    CAS face and on a 10-K's operating and investing sections, nothing changes. Where it is not —
    a 10-K's financing section, closed by the net change in cash — the section is reconciled
    against the residual's total and the members that total reaches, so the cash roll-forward's
    lines are not financing lines."""
    if own_total is None:
        return mem
    total, reached = own_total
    chosen = next((k for k in reversed(mem.subtotals)
                   if values.get(k, {}).get(col) is not None), None)
    if chosen is None or chosen == total:
        return mem
    if values.get(total, {}).get(col) is None:
        # fix-all r4 review F1 — A SUBTOTAL THAT DOES NOT TOTAL THE RESIDUAL IS NOT ITS SECTION'S
        # TOTAL. ICON's income and expenses sections hold several sibling subtotals and no closing
        # one: the section rule took the printed revenue (total operating income) as the income
        # section's total and the printed finance costs (interest) as the expenses', neither of
        # which sums Misc Income or Others, and reported a gap of revenue less other income
        # (IndiGo 2024-25 sheet 234: 775,076) on every ICON filing where the faces tie. Where the
        # residual's own total is not printed in this column and the subtotal the section rule
        # would take does not reach the residual, nothing printed checks the section: it is
        # itemised and unreconciled. Where it reaches it (an HKFRS or CAS section's closing total
        # over an intermediate one), the section rule stands.
        if reach_of is None or res_key is None or res_key in reach_of(chosen):
            return mem
        return SectionMembers(section=mem.section, statement=mem.statement, subtotals=[],
                              dedicated=[k for k in mem.dedicated if k in reached],
                              residuals=list(mem.residuals))
    return SectionMembers(section=mem.section, statement=mem.statement, subtotals=[total],
                          dedicated=[k for k in mem.dedicated if k in reached],
                          residuals=list(mem.residuals))


def _is_narrative_row(row) -> bool:
    """The eligibility list's "narrative row": prose that arrived as a row because it carried a figure.

    A ROW THAT CARRIES FIGURES IN THE STATEMENT'S OWN COLUMNS IS A ROW, WHATEVER ITS LENGTH. The
    word count was a proxy for prose, and on an HKFRS cash flow statement it is a poor one: a
    fair-value line names its instrument in full ("Fair value losses on financial assets at fair
    value through profit or loss", 13 words) and a property developer's working-capital line names
    both stocks it moves. MEASURED at c2e2daf, answer-free: Hon Kwok 2023/24 refused 'Decrease in
    properties held for sale under development and completed properties held for sale' 112,169 and
    'Fair value losses on financial assets at fair value through profit or loss' 488, so Net cash
    flows from operating activities published -25,663 against a printed 86,994; Far East Horizon
    2024 refused four operating rows (CFO 10,271,969 against 9,965,983) and three investing rows,
    'Purchase of items of property, plant and equipment, intangible assets and other long-term
    assets' (8,411,868) among them; Lai Sun 2024/25 three operating and two investing rows.

    So for such a row the length proves nothing, and prose is told by what makes a sentence — a
    finite verb, a cross-reference, a caption past any real caption's length
    (`caption_shape.prose_reasons`) — and by the phrase list, which applies to every row. A Han
    caption keeps its character budget: a mainland face prints no 31-character caption, and a run
    that long is captions the reader merged (688008: three investing captions on one row).
    """
    label = _label(row)
    if _NARRATIVE.search(label):
        return True
    if _NARRATIVE_OFF_COLUMNS.search(label) and not _in_statement_columns(row):
        return True
    han = len(re.findall(r"[㐀-鿿]", label))
    if han > _MAX_CAPTION_HAN:
        return True
    words = [w for w in re.split(r"\s+", label.strip()) if w]
    if len(words) <= _MAX_CAPTION_WORDS:
        return False
    if not _in_statement_columns(row):
        return True
    # fix-all S4 (S4-01): A ROW IN THE STATEMENT'S COLUMNS IS NOT PROSE FOR ITS LENGTH ALONE. The
    # Latin length budget is the sentence test for a span with nothing else to judge it by; a row
    # printing its figures under the statement's own period headings is judged by what makes a
    # sentence, a finite verb or a cross-reference. UCB 2025 (sheet 191) names its OCI tax lines in
    # full, '- Income tax relating to the components of other comprehensive Income to be reclassified
    # to profit or loss in subsequent periods' (50) / 30 at 132 characters; refused, total other
    # comprehensive income came out at (381) / 238 against a printed (441) / 268.
    return any(not reason.startswith("latin_chars") for reason in prose_reasons(label))


# Phrase in the framework's eligibility list -> the test it switches on. The row is the argument;
# ``role`` and the caption are all that is needed.
_PER_SHARE_PHRASE = "per-share figure"
# Like the per-share phrase, also answered from the ROW'S NEIGHBOURS: a further line of a 其中
# breakdown carries no marker of its own (see `_broken_down_rows`).
_OF_WHICH_PHRASE = "of which breakdown"
# AN ATTRIBUTION LINE SPLITS A FIGURE BY WHO OWNS IT, and only the income statement and the balance
# sheet print one: profit, total comprehensive income and equity, each "attributable to" the owners
# and the non-controlling interests. A cash flow statement splits nothing by owner — a cash-flow row
# naming the owners is a TRANSACTION with them, and the money it moves is in no other row.
# MEASURED ON PETROCHINA 2024 (IFRS): 'Dividends paid to owners of the Company' (82,360) / (78,982)
# was refused as an attribution caption, so Net cash flows used for financing activities published
# -93,349 against a printed -178,876. The test is therefore not run on a cash-flow row.
_ATTRIBUTION_PHRASE = "attribution caption"
# A ROW PRINTED UNDER AN ATTRIBUTION HEADING IS AN ATTRIBUTION LINE, whatever its own caption says.
# "Total comprehensive income attributable to:" over "Owners of the Company" and "Non-controlling
# interests": the owners' row says so in its caption, the other one does not (the pattern above
# wants "non-controlling interests:" with its colon, because a bare "Non-controlling interests" is
# also the balance sheet's equity LINE). MEASURED on Moroil 2025 (p68): 'Non-controlling interests'
# 2,518 / 2,864 was swept into the OCI residual, so other comprehensive income showed (1,970) /
# 60,016 against the (4,488) / 57,152 printed. Only a heading that splits a PROFIT or an INCOME by
# owner: "Equity attributable to owners of the Company" heads share capital and reserves, which are
# lines of their own.
_ATTRIBUTION_HEADING = re.compile(
    r"^\W*(?:total\s+)?(?:other\s+)?(?:comprehensive\s+)?"
    r"(?:profit|loss|income|earnings|\(loss\)|\(profit\)|result)[\w\s/()&,-]*attributable\s+to"
    r"|^\W*(?:total\s+)?comprehensive\s+(?:income|loss)[\w\s/()&,-]*attributable\s+to"
    r"|(?:净利润|綜合收益|综合收益|全面收益)[^，,]*归属|(?:净利润|綜合收益|综合收益|全面收益)[^，,]*歸屬",
    re.IGNORECASE)


def _is_attribution_row(row) -> bool:
    if _ATTRIBUTION.search(_label(row)):
        return True
    heads = [getattr(row, "group_hint", "") or "", getattr(row, "section_hint", "") or ""]
    return any(_ATTRIBUTION_HEADING.search(h) for h in heads if h)


_ATTRIBUTION_STATEMENTS_EXEMPT = frozenset({"cash_flow"})
# fix-all S5 (S5-05) — ON A BALANCE SHEET 'EQUITY ATTRIBUTABLE TO <OWNERS>' IS THE OWNERS' EQUITY, a
# component of total equity beside the non-controlling interests, not the split of a profit. Ahold
# Delhaize 2025 (sheet 213) prints 'Equity attributable to common shareholders' 14,195 / 15,454 as
# the whole of its equity, straight under 'Equity and liabilities': refused as an attribution
# caption, and read by position in the non-current liabilities its next printed total closes, it
# left total equity empty. Where the owners' equity is the subtotal of share capital and reserves
# printed above it, the sums-above test refuses it as the subtotal it is; a 'Total ...' caption is
# refused as a total.
_EQUITY_ATTRIBUTABLE = re.compile(
    r"^\W*(?:(?:share|stock)holders['’]?\s+)?equity\s+attributable\s+to\b", re.IGNORECASE)
_EXCLUSIONS: tuple[tuple[str, object], ...] = (
    ("section subtotal", lambda row: row.role is LineRole.SUBTOTAL),
    ("statement total", lambda row: row.role is LineRole.TOTAL),
    ("section header", lambda row: row.role in (LineRole.HEADER, LineRole.SPACER)),
    (_ATTRIBUTION_PHRASE, lambda row: _is_attribution_row(row)),
    (_PER_SHARE_PHRASE, _is_per_share_row),
    ("narrative row", _is_narrative_row),
    ("note-reference-only row", lambda row: bool(_NOTE_REF_ONLY.match(_label(row)))),
    (_OF_WHICH_PHRASE, lambda row: bool(_OF_WHICH.match(_label(row)))),
    ("sub-enumerated component", lambda row: bool(_CAS_SUB_ENUMERATED.match(_label(row)))),
    # A CAPTION THAT NAMES NOTHING, because the rest of it is printed where the reader could not
    # reach it. A mainland balance sheet's balancing total is the last line of its page and wraps:
    # 688008 prints 负债和所有者权益（或 with its figures and 股东权益）总计 as the first text of the
    # NEXT page. Swept, that put 12,218,911,386.38 into the current-assets residual — the whole
    # balance sheet inside a bucket meant for what is left over from one section of it.
    ("truncated caption", lambda row: opens_a_bracket_it_never_closes(_label(row))),
)

# Entry 5 of the framework's eligibility list, which needs the TARGET section and so cannot be a
# row-only test like the ones above: "the row's sign agrees with the section's sign_convention,
# where the section states one". Read the same way — delete the sentence and the veto goes.
_SIGN_AGREES = "sign agrees with the section"


# A CAPTION THAT READS AS A TOTAL IS A TOTAL, whatever role the reader gave its row.
#
# Entries "section subtotal" and "statement total" of the eligibility list are tested above by ROLE
# — the classifier's verdict — and say nothing on the run where the classifier missed one, which is
# the only run that reaches a bucket. The gap was closed one residual at a time (``exclude_hints``
# on Other Current / Non-Current Liabilities, Other Reserves, the three cash-flow residuals), and
# every caption the lists did not foresee went straight in. Measured at b1e309a, answer-free:
#
#   PetroChina IFRS  'CASH FLOWS GENERATED FROM OPERATIONS' 461,866 / 519,430 into Other non-cash
#                    adjustments, beside the working-capital rows it totals (the hint reads "cash
#                    generated from operations"); 'NET CASH FLOWS USED FOR INVESTING ACTIVITIES'
#                    into Other investing cash flows; once its CAS sheet is no longer read,
#                    'TOTAL EQUITY AND NON-CURRENT LIABILITIES' 2,115,434 into Other NCL and
#                    'NET CURRENT LIABILITIES' / 'TOTAL ASSETS LESS CURRENT LIABILITIES' into Other
#                    Reserves, whose hints name neither
#   China SCE        'Net cash flows from/(used in) investing activities' 4,044,304 into Other
#                    financing cash flows, and the cash at 'AT END OF YEAR' beside it
#   Grand Ming       'Operating (loss)/profit before working capital changes' into Other non-cash
#                    adjustments; 'Net cash used in investing activities' into Other investing
#   Hon Kwok         'Cash and cash equivalents as stated in the statement of cash flows' into
#                    Other financing cash flows
#
# So it is ONE RULE, on every residual of the balance sheet and the cash flow statement, in both
# scripts: each half of a bilingual caption is tested, Han folded to Simplified, the way
# ``exclude_hints`` are (see `_vetoed_by_never_sweep`). Every alternative names a total by its
# SHAPE — "total …", "net cash … activities", "… before working capital changes", 合计/总计/小计,
# …活动…现金流量净额 — never by a line's subject, so a component that merely mentions a total's
# words ("Net cash received from disposal of subsidiaries", 处置子公司…收到的现金净额) is untouched.
# The income statement keeps its own list on Other Operating Expenses, whose margins ("Gross
# profit", "Operating profit") are shaped like components and need the concept's own judgement.
_TOTAL_CAPTION_STATEMENTS = frozenset({"balance_sheet", "cash_flow"})
# The closing cash of a cash flow statement, by its caption — see where `closing` is built.
_CLOSING_CASH = re.compile(
    r"cash\s+and\s+cash\s+equivalents\s+(?:at|as\s+at)\s+(?:the\s+)?end\s+of\b"
    r"|^\W*at\s+(?:the\s+)?end\s+of\s+(?:the\s+)?(?:financial\s+)?(?:year|period)\b",
    re.IGNORECASE)
# The statements whose closing total cuts only the rows printed under it (see `_below_closing_total`).
_CLOSES_ON_ITS_OWN_PRINTING = frozenset({"cash_flow", "profit_and_loss"})
_TOTAL_CAPTION = re.compile(
    # "Total …", "TOTAL EQUITY AND NON-CURRENT LIABILITIES", "Sub-total of cash inflows"
    r"^\W*(?:sub[\s-]*)?totals?\b"
    # "Net current assets", "NET CURRENT (LIABILITIES)/ASSETS"
    r"|^\W*net\s+current\s*\(?\s*(?:assets|liabilities)\b"
    # "Net assets", "Net (liabilities)/assets" — the whole caption, not "net assets of a disposal group"
    r"|^\W*net\s*\(?\s*(?:assets|liabilities)\s*\)?(?:\s*/\s*\(?\s*(?:assets|liabilities)\s*\)?)?\W*$"
    # "Net cash flows from/(used in) investing activities", "Net cash used in investing activities"
    r"|^\W*net\s+cash\b.*\bactivities\b"
    # "Cash generated from operations", "CASH FLOWS GENERATED FROM OPERATIONS",
    # "Cash (used in)/generated from operations"
    r"|^\W*(?:net\s+)?cash(?:\s+flows?)?(?:[\s(/)]*(?:generated|used|from|in|by|absorbed|"
    r"utili[sz]ed))+[\s(/)]*operations\W*$"
    # "Operating (loss)/profit before working capital changes"
    r"|\bbefore\s+(?:(?:movements?|changes?)\s+in\s+)?working\s+capital\b"
    # "Net (decrease)/increase in cash and cash equivalents", and the same without "Net" (PetroChina
    # IFRS: "(Decrease)/increase in cash and cash equivalents" -76,524 into Other financing)
    r"|^\W*(?:net\s*)?\(?\s*(?:increase|decrease)\s*\)?(?:\s*/\s*\(?\s*(?:increase|decrease)\s*\)?)?"
    r"\s+in\s+cash\s+and\s+(?:cash\s+equivalents|bank\s+balances)\W*$"
    # …and the same change printed bare, as the middle line of a movement-in-cash block
    # ("Movement in cash and cash equivalents / At July 1, / Increase/(decrease) / At June 30,"):
    # Moroil 2025 (p69) swept its 12,091 / (27,903) into Other financing a second time. Both
    # directions are named, so a component "Increase in borrowings" is untouched.
    r"|^\W*(?:net\s*)?\(\s*(?:increase|decrease)\s*\)\s*/\s*(?:increase|decrease)\W*$"
    r"|^\W*(?:net\s*)?(?:increase|decrease)\s*/\s*\(\s*(?:increase|decrease)\s*\)\W*$"
    # lane C2 — the same totals in the other wordings the 50-country test met:
    # "Cash flows from operating activities – continuing operations" (Siemens 2025 p44), "Cash
    # flow from investment activities" (Jeronimo Martins 2025), "Cash inflows generated from
    # operations" (TSMC 2025 p11), "Net change(s) in cash", "Change in cash and cash equivalents",
    # "(Decrease) Increase in cash and cash equivalents" (Pampa 2025 p15), "Net increase in cash
    # ... before effect from currency translation" (Delta 2025 p286).
    r"|^\W*(?:net\s+)?cash\s+(?:flows?|(?:in|out)flows?)\s+(?:\(?\s*(?:from|used|in|generated|provided|by|for|absorbed|utili[sz]ed)\s*\)?[\s/]*)+(?:the\s+)?(?:operating|investing|investment|financing)\s+activities\b"
    r"|^\W*(?:net\s+)?cash\s+(?:in|out)flows?\s+(?:generated\s+|used\s+)?(?:from|in|by)\s+operations\W*$"
    # (review R7: not "Net change in cash flow hedges", an OCI component)
    r"|^\W*(?:net\s+)?(?:changes?|movements?)\s+in\s+cash\b(?!\s+(?:flows?|held|deposits?|collateral)\b)"
    # "Operating / Investing / Financing cash flows from continuing operations", printed above the
    # activity total that repeats it (Ahold Delhaize 2025 p.216: -3,581 swept into the investing
    # rows it totals, review R4), and "Operating cash flows before changes in operating assets and
    # liabilities" (the same page, 7,325)
    r"|^\W*(?:net\s+)?(?:operating|investing|investment|financing)\s+cash\s+flows?\s+(?:from|of|in)\s+(?:continuing|discontinued)\s+operations\W*$"
    r"|\bbefore\s+(?:(?:movements?|changes?)\s+in\s+)?operating\s+assets\s+and\s+liabilities\b"
    # …and the net change with ONE direction word and the formula it totals after it: Mukand
    # 2024-25 (sheet 181) prints 'Net (decrease) in cash and cash equivalents - [A+B+C]' (29.41) /
    # 11.65 under the financing total, and swept, it went into Other financing (the prior 11.65
    # into a financing total printed as (152.33)).
    r"|^\W*(?:net\s+)?\(?\s*(?:increase|decrease)\s*\)?(?:\s*(?:/\s*)?\(?\s*(?:increase|decrease)\s*\)?)?\s+in\s+cash\s+and\s+(?:cash\s+equivalents|bank\s+balances)\b(?!\s+(?:held|restricted|pledged|deposits?|collateral)\b)"
    r"|\bbefore\s+(?:the\s+)?effects?\s+(?:of|from)\s+(?:foreign\s+)?(?:exchange|currency)"
    # "Equity and non-current liabilities" (CLP 2025 p185), "Current and non-current liabilities"
    # (Petrobras 2025 p3): a sum of two sections, never a component of either
    r"|^\W*(?:total\s+)?equity\s+and\s+non[\s-]?current\s+liabilities\W*$"
    # A bare "Equity" / "Total shareholders' equity" carrying figures is the equity section's own
    # total, never one of its components (UCB 2025 p266: 'Equity' 9,162 swept into Other Reserves
    # beside the reserves it totals).
    # Only "Total ..." for a named holder: Equinor 2025 (p79) prints "Shareholders' equity" 40,424
    # beside its non-controlling interests 73 — the owners' part of total equity, not its total.
    r"|^\W*(?:total\s+(?:(?:share|stock)holders['’]?\s+|owners['’]?\s+)?)?equity\W*$"
    r"|^\W*(?:total\s+)?current\s+and\s+non[\s-]?current\s+(?:assets|liabilities)\W*$"
    # "Cash and cash equivalents at (the) beginning / end of the year", "… as stated in the
    # statement of cash flows", and the bare "AT END OF YEAR" a cash flow's last line is printed as
    r"|cash\s+and\s+cash\s+equivalents\s+(?:at|as\s+at)\s+(?:the\s+)?(?:beginning|end|start)\b"
    r"|cash\s+and\s+cash\s+equivalents\s+as\s+(?:stated|shown|reported)\b"
    r"|^\W*at\s+(?:the\s+)?(?:beginning|end|start)\s+of\s+(?:the\s+)?(?:year|period)\W*$"
    # 流动资产合计, 资产总计, 经营活动现金流入小计
    r"|合计|总计|小计"
    # 经营活动产生的现金流量净额, 投资活动所得╱（所用）现金流量净额, 投资活动所用现金净额
    r"|活动.*现金(?:流量)?\W*净(?:额|值)"
    # 经营所得现金 (cash generated from operations), 营运资金变动前的经营溢利
    r"|^\W*经营(?:业务)?[\W所得用产生之]*现金(?:流量)?(?:净额)?\W*$|营运资金变动前"
    # 现金及现金等价物净增加额, 现金及现金等价物增加╱（减少）净额, 期末现金及现金等价物余额
    r"|现金及现金等价物\W*(?:净(?:增加|减少)|(?:增加|减少).*净额)"
    r"|(?:期|年)\W*(?:初|末|终)\W*(?:之|的)?\W*现金及现金等价物"
    # 流动负债净额, 流动资产净值, 资产总值减流动负债, 资产净值, 权益总额
    r"|流动\W*(?:资产|负债)(?:\W*(?:资产|负债))?\W*净(?:额|值)"
    r"|资产(?:总值|总额)?\W*减\W*流动负债"
    r"|^\W*(?:资产净值|资产净额|净资产)"
    r"|(?:资产|负债|权益)\W*总(?:额|值)\W*$",
    re.IGNORECASE)


# lane C2 — THE OCI SECTION'S OWN SUBTOTALS, printed with figures: "Items that will not be
# reclassified to profit or loss" (Delta 2025 p282: -2,235,426,284 swept beside the item it
# totals), "Net other comprehensive income that may be reclassified ..." (CEZ 2025 p166), the OCI
# total itself. Tested on the OCI residual, whose section prints them between its items.
# fix-all S4 (S4-01, S4-03) — THE TAIL OF A BLOCK NAME is the destination and the timing of the
# reclassification ("to statement of income or to assets in subsequent periods", "from equity in
# subsequent periods", "(net of tax):") and nothing else: once the narrative test stopped refusing the
# long OCI rows of a three-year face, CEZ 2025 (sheet 166) 'Net other comprehensive income that may be
# reclassified to statement of income or to assets in subsequent periods' (709) / (8,163) would have
# been swept beside the items it totals. A tail of those words only, after a caption that opens with
# the subject ('Items', 'Other comprehensive income'): a component's name after it is a line.
_OCI_TAIL = (r"(?:[\s,:()\-–]+(?:to|into|in|from|or|and|the|consolidated|separate|profit|loss|income"
             r"|statements?|of|assets|equity|subsequent|subsequently|periods?|later|net|before|after"
             r"|tax|taxes|taxation|recycled|“recycled”|\"recycled\"))*[\s,:()\-–.“”\"]*$")
_OCI_SUBTOTAL_CAPTION = re.compile(
    r"^\W*(?:total\s+)?(?:net\s+)?(?:other\s+comprehensive\s+(?:income|loss|expense)s?\b.*\b)?"
    r"items?\s+(?:that\s+|which\s+)?(?:will|may|might|are|could|is)\b[\w\s,]*\breclassifi\w*"
    + _OCI_TAIL +
    # the same heading with its "Items" wrapped onto the line above (ORLEN 2025 sheet 4: 'that may be
    # reclassified subsequently to profit or loss' 2,488 swept beside the rows it totals). A caption
    # that OPENS with the wrapped clause is the block's own line whatever the reader glued after it:
    # ORLEN's 'that will not be reclassified subsequently to profit or loss fair value measurement of
    # investment property' (287) / (31) is the block total, 2,201 printed less the 2,488 of the other
    # block, and swept it took total other comprehensive income to 1,854 (fix-all S4)
    r"|^\W*(?:that|which)\s+(?:will|may|might|are|could)\b[\w\s,]*\breclassifi\w*\b.*$" +
    # (review R5) the block subtotal printed without "Items": "Other comprehensive income that will
    # not be reclassified to profit or loss" (Türk Telekom 2025 p.7, -346,507 over its items), "Other
    # comprehensive income (loss) reclassifiable to profit or loss" (Ahold Delhaize 2025), and (S4)
    # "... not to be reclassified from equity in subsequent periods" (CEZ 2025 p.166)
    r"|^\W*(?:total\s+)?(?:net\s+)?other\s+comprehensive\s+(?:\(?(?:income|loss|expense)s?\)?\s*/?\s*)+"
    r"(?:(?:that|which)\s+(?:will|may|might|are|could)\b[\w\s,]*\breclassifi\w*|(?:not\s+)?reclassifiable"
    r"|(?:not\s+)?to\s+be\s+(?:subsequently\s+)?reclassified)" + _OCI_TAIL +
    r"|^\W*(?:total\s+)?net\s+other\s+comprehensive\s+(?:income|loss|expense)"
    r"|^\W*total\s+other\s+comprehensive\s+(?:income|loss|expense)"
    r"|^\W*other\s+comprehensive\s+(?:\(?(?:income|loss|expense)\)?\s*/?\s*)+(?:for\s+the\s+(?:year|period))?(?:\s*,?\s*net\s+of\s+(?:income\s+)?tax(?:es)?)?\W*$"
    # fix-all S4 (S4-03): a block name wrapped over two lines whose second line is the row's caption —
    # Delta Electronics 2025 (sheet 282) 'Other comprehensive income to be reclassified / to profit
    # or loss in subsequent periods' (2,235,426,284), the one row above it repeated and both swept —
    # and the sum of the block totals printed before tax, LATAM 2025 (sheet 6) 'Other components of
    # other comprehensive income (loss), before taxes' 204,878, swept beside the blocks it adds.
    r"|^\W*to\s+profit\s+or\s+loss\s+in\s+subsequent\s+periods?" + _OCI_TAIL +
    r"|^\W*other\s+components\s+of\s+other\s+comprehensive\s+(?:\(?(?:income|loss|expense)s?\)?\s*/?\s*)+"
    r",?\s*(?:before|net\s+of|after)\s+(?:income\s+)?tax(?:es|ation)?\W*$",
    re.IGNORECASE)


# fix-all r3 lane B (review P4) — AN OCI BLOCK'S NAME PRINTED WITH THE FIGURE OF ITS ONE ITEM.
# `_OCI_SUBTOTAL_CAPTION` reads "Items that will not be reclassified to profit or loss" as the block's
# subtotal, and so Delta 2025 and Türk Telekom 2025 print it: the sum of the rows beneath it. Mukand
# 2024-25 standalone (sheet 120) prints it with the figure of the block's only item, the actuarial
# loss, and the tax on it under it: 'Items that will not be reclassified to Profit or Loss (6.98)',
# 'Deferred Tax 1.76', 'IX Total Comprehensive Income for the year 81.73'. Refused as a subtotal,
# the loss reached no line and other comprehensive income came to the tax alone.
#
# fix-all r3 review R1: THE LAYOUT DECIDES, never a printed total. A block name (it names a
# reclassification and opens on no "Total"/"Net") is an item where the rows printed under it, down
# to the next printed total on its page, are only the tax on it (each caption names a tax) — there is
# no item under it for it to total. Anywhere else it stays the block's subtotal: Türk Telekom and
# Delta print item rows under it, and so does ORLEN 2025 (sheet 4), whose 'that will not be
# reclassified ...' (287) is printed over three rows.
OCI_BLOCK_NAME_AS_ITEM_FLAG = "oci_block_name_read_as_its_item_by_layout"
# `normalize.ARITHMETIC_PARTS_FLAG`, named here so the sweep needs no import of that stage.
ARITHMETIC_PARTS_FLAG = "part_of_the_block_printed_over_its_total"
_OCI_BLOCK_OPENS_ON_TOTAL = re.compile(r"^\W*(?:total|net|sub-?\s*total)\b", re.IGNORECASE)
_TAX_ROW = re.compile(r"\btax(?:es|ation)?\b", re.IGNORECASE)


def _oci_block_name_is_an_item(li, ordered: list) -> bool:
    from app.stages.normalize import _reads_as_block_total, _slots

    label = _label(li)
    if not re.search(r"reclassif", label, re.IGNORECASE) or _OCI_BLOCK_OPENS_ON_TOTAL.match(label):
        return False
    page = _page_of_row(li)
    if page is None:
        return False
    rows = [r for r in ordered if getattr(r, "printed_in", None) is PrintedIn.FACE
            and _page_of_row(r) == page]
    if li not in rows:
        return False
    i = rows.index(li)
    closing = next((r for r in rows[i + 1:] if _slots(r) and _reads_as_block_total(r)), None)
    if closing is None:
        return False
    under = [r for r in rows[i + 1:rows.index(closing)] if _slots(r)]
    return bool(under) and all(_TAX_ROW.search(_label(r)) for r in under)


# (review R5) THE BOTTOM LINE A SEPARATE STATEMENT OF COMPREHENSIVE INCOME OPENS ON: "Net income for
# the year" (OMV Petrom 2025 p.215, 3,058.17), "Profit for the period" (Türk Telekom), "Profit for the
# year recognized in the income statement" (Nestlé 2025 p.7, 9,254). It carries the income
# statement's profit forward and is no component of other comprehensive income: swept, total OCI
# came out as profit plus OCI (Nestlé 5,300 against a printed -3,954).
_OCI_OPENING_PROFIT = re.compile(
    r"^\W*(?:net\s+)?(?:\(?\s*(?:profit|income|earnings|loss)\s*\)?\s*(?:/|and|or)?\s*)+"
    r"(?:\(?\s*(?:net\s+of\s+tax|after\s+tax)\s*\)?\s*)?for\s+the\s+(?:financial\s+)?(?:year|period)\b",
    re.IGNORECASE)


# fix-all S4 (S4-06) — THE DISCONTINUED OPERATIONS' SHARE OF A TOTAL is a part of that total. Siemens
# 2025 (sheet 44) closes each activity with three rows: '... – continuing operations' (-14,530), '... –
# discontinued operations' 3,216 and the bound '... – continuing and discontinued operations'
# (-11,314). The middle row reads as a total and was refused with the continuing one, so net cash
# used in investing activities was computed at -14,531. OMV 2025 (sheet 374) prints 'Other
# comprehensive income for the year, net of tax from discontinued operations' 9 / (8) the same way,
# between the continuing subtotal and the bound OCI total. A caption naming discontinued operations
# and not continuing ones, printed directly after a row naming continuing operations and directly
# before a bound total, is swept; the continuing subtotal stays refused.
_DISCONTINUED = re.compile(r"\bdiscontinued\s+operations?\b", re.IGNORECASE)
_CONTINUING = re.compile(r"\bcontinuing\b", re.IGNORECASE)


def _discontinued_part(idx: int, ordered: list, closers) -> bool:
    li = ordered[idx]
    label = _label(li)
    if not _DISCONTINUED.search(label) or _CONTINUING.search(label):
        return False
    page = _page_of_row(li)

    def neighbour(step: int):
        j = idx + step
        while 0 <= j < len(ordered):
            row = ordered[j]
            if (getattr(row, "printed_in", None) is PrintedIn.FACE and _page_of_row(row) == page
                    and _row_values(row)):
                return row
            if _page_of_row(row) not in (None, page):
                return None
            j += step
        return None

    above, below = neighbour(-1), neighbour(1)
    return (above is not None and below is not None
            and bool(_CONTINUING.search(_label(above))) and not _DISCONTINUED.search(_label(above))
            and (below.canonical_key or "") in closers)


def _reads_as_total(label: str) -> str | None:
    """The spelling of this caption that reads as a subtotal or total, or None.

    Each script's half of a bilingual caption, and each Han half folded to Simplified, is tested on
    its own, so "Net cash used in investing activities 投資活動所用現金淨額" is caught by either.
    """
    spellings = list(dict.fromkeys(
        t for seg in label_segments(label or "") for t in (seg, to_simplified(seg)) if t))
    return next((t for t in spellings if _TOTAL_CAPTION.search(t)), None)


# fix-all r4 review CR1 — A PRINTED PROFIT IS A TOTAL, NOT A PART, on the income statement of every
# template. The balance sheet and cash flow are guarded by caption (`_TOTAL_CAPTION`); the income
# statement relied on each set's own exclusions, so a set whose profit lines read few captions (ICON's
# CMA lines) swept a face's printed results into its leftover lines once it had P&L leftovers, and
# each was then added again inside its own formula: 'Gross Profit' 131,305,027 into Others (Lucky
# Cement 2026 sheet 288, its profit before tax -14,560,032 -> -139,318,859), 'Income before income
# taxes' and 'Net income' into Misc Income (Ahold Delhaize 2025 sheet 211), 'Operating income',
# 'Loss from operations', 'Net profit before minority interests', a loss per common share. A caption
# that opens on a result (refused from a leftover line inside the set's profit, `profit_parts`):
# gross, operating or net profit / loss / income / earnings (not followed by
# 'on', 'from', 'of' or 'in' other than 'from (continuing) operations': 'Net loss on disposal', 'Net
# income from equity-accounted investments' are parts), or profit / loss / income / earnings before,
# after, for the period or from operations; or a figure per common, ordinary or equity share.
_PL_RESULT_CAPTION = re.compile(
    r"^\W*(?:[ivxl]{1,6}\W+|[a-h]\W+|\d{1,2}\W+)?"
    r"(?:(?:gross|operating|net)\s+\(?(?:profit|loss|income|earnings)\)?"
    # fix-all r4 lane D: the preposition is looked for past the "/(loss)" spelling as well, which
    # the optional group below could otherwise give back: 'Net income/(loss) from equity accounted
    # investments' (Equinor 2025 sheet 77, OMV Petrom 2025 sheet 213) was refused as a printed result.
    r"(?!(?:\s*/\s*\(?(?:profit|loss|income|earnings)\)?)?(?:\s*\(\s*loss\s*\))?"
    r"\s+(?:on|from|of|in)\b(?!\s+(?:continuing\s+)?operations\b))"
    r"(?:\s*/\s*\(?(?:profit|loss|income|earnings)\)?)?(?:\s*\(\s*loss\s*\))?"
    r"(?!\s+(?:on|from|of|in)\b(?!\s+(?:continuing\s+)?operations\b))(?:\W|$)"
    r"|\(?(?:profit|loss|income|earnings)\)?(?:\s*/\s*\(?(?:profit|loss|income|earnings)\)?)?"
    r"(?:\s*\(\s*loss\s*\))?\s+(?:before|after|for\s+the\b|from\s+(?:continuing\s+)?operations))"
    r"|\bper\s+(?:common|ordinary|equity)\s+share\b",
    re.IGNORECASE)


def _reads_as_a_printed_result(label: str) -> str | None:
    """The spelling of this caption that reads as a printed profit (`_PL_RESULT_CAPTION`) or as an
    OCI block's own line (`_OCI_SUBTOTAL_CAPTION`), or None."""
    return next((t for seg in label_segments(label or "") for t in (seg, to_simplified(seg))
                 if t and (_PL_RESULT_CAPTION.search(t) or _OCI_SUBTOTAL_CAPTION.search(t))), None)


# A STATEMENT OF CHANGES IN EQUITY IS A MATRIX: its columns are equity components and its rows are
# movements, so `row_reconstruct` files every cell of a matrix row under a `column_index` and the
# component's header as its `period_label`. `map_ontology` refuses to bind such a row, because no
# consumer publishes a matrix column as a line's figure; the sweep took it anyway, and Lai Sun's
# standalone matrix (page index 350: 'At 1 August 2023', 'Loss for the year', 'Total comprehensive
# income/(expense) for the year' filed under "Retained profits", "Total") sat in Other Reserves as
# components of a balance-sheet bucket. It is the same refusal, at the sweep.
def _is_matrix_row(li) -> bool:
    values = list((getattr(li, "values", None) or {}).values())
    return bool(values) and all(getattr(ev, "column_index", None) is not None for ev in values)


# Phrase in the framework's ``prohibitions`` list -> the guard it switches on. Read the same way
# the review triggers are, and for the same reason: a prohibition the block stops stating stops
# being enforced, so the list is what a reviewer edits rather than a paragraph beside the code.
# Each needle is unique to its sentence, so no prohibition can switch on another one's guard.
_PROHIBITIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    # "Never a balancing plug." — audited on the finished residual (`_audit_prohibitions`).
    ("never_plug", ("plug",)),
    # "Never populated by alias, regex or embedding match."
    ("never_matched", ("alias",)),
    # "Never carries a value with no itemised components."
    ("never_unitemised", ("itemised component",)),
    # "Never absorbs a row a dedicated concept could have claimed but was not tested for."
    ("never_untested", ("dedicated concept",)),
    # "Never spans sections, statements, periods, entity scopes or units."
    ("never_spans", ("spans",)),
)

# The matchers prohibition 2 names. ``llm`` is deliberately not one of them: a model routing a
# leftover row into a section's Others is a judgement about the SECTION, not an alias match, and it
# is the plug audit that holds it to account for the figure it put there.
# "fuzzy" and "embedding" are here for RUNS ALREADY STORED: neither tier exists any more, and a
# row mapped by one before they were removed still records that method.
_MATCHED_METHODS = frozenset({"exact", "rule", "fuzzy", "embedding"})



def _read_prohibitions(lines) -> frozenset[str]:
    """The prohibitions the block states, as the ids of the guards they switch on."""
    out: set[str] = set()
    for raw in lines or []:
        text = str(raw).lower()
        out.update(name for name, needles in _PROHIBITIONS if all(n in text for n in needles))
    return frozenset(out)


@dataclass
class _Terms:
    """``residual_framework`` reduced to the switches the sweep runs on.

    Everything here is READ from the block. A term the block stops declaring stops applying — an
    eligibility phrase deleted from the list makes those rows eligible, a review trigger deleted
    stops firing — which is the only way the block can be the place a reviewer looks up what the
    pipeline does.
    """

    population: str = "sweep_only"
    after_dedicated: bool = True
    require_value: bool = True
    require_unclaimed: bool = True
    inside_section_only: bool = True
    exclusions: tuple[str, ...] = ()
    # Eligibility 5: the row's sign must agree with the section it would be swept into.
    sign_must_agree: bool = False
    cross_section: bool = False
    notes_as_source: bool = False
    plug_forbidden: bool = True
    derivation_forbidden: bool = True
    literal_others: tuple[str, ...] = ()
    itemise_required: bool = True
    component_fields: tuple[str, ...] = ()
    aggregation: str = "sum_of_components"
    rounding_unit: float = 1.0
    per_row_tolerance: bool = True
    gap_fact: str = ""
    gap_to_review: bool = False
    no_subtotal_unreconciled: bool = False
    triggers: dict[str, float] = field(default_factory=dict)
    prohibitions: frozenset[str] = frozenset()


def _number_in(text: str) -> float | None:
    m = re.search(r"(\d+(?:\.\d+)?)", text)
    return float(m.group(1)) if m else None


def _read_triggers(lines) -> dict[str, float]:
    """The declared review triggers, as ids with the threshold their sentence quotes.

    The thresholds are parsed out rather than duplicated in code: "5% of the subtotal" is the
    rulebook's number, and a reviewer who edits it to 3% has to see the engine fire at 3%.
    """
    out: dict[str, float] = {}
    for raw in lines or []:
        text = str(raw).lower()
        if "unallocated_gap" in text:
            out["unallocated_gap"] = 0.0
        elif "exclude_hints" in text:
            out["vetoed_dedicated_match"] = 0.0
        elif "sign" in text and "opposite" in text:
            out["sign_opposite_to_section"] = 0.0
        elif "component count" in text:
            out["component_count"] = _number_in(text) or 6.0
        elif "component" in text and "%" in text:
            out["component_share_of_subtotal"] = _number_in(text) or 2.0
        elif "residual" in text and "%" in text:
            out["residual_share_of_subtotal"] = _number_in(text) or 5.0
    return out


def _read_terms(fw) -> _Terms:
    sweep = fw.sweep
    elig = " ".join(sweep.eligibility or []).lower()
    recon = fw.reconciliation
    tol = (recon.tolerance or "").lower()
    on_failure = (recon.on_failure or "").lower()
    no_subtotal = (recon.sections_without_reported_subtotal or "").lower()
    return _Terms(
        population=fw.population or "sweep_only",
        after_dedicated="after all dedicated" in (sweep.runs or "").lower(),
        require_value="printed a value" in elig,
        require_unclaimed="no dedicated concept" in elig,
        # Eligibility 4, which is about the row's SECTION rather than its role: a row printed
        # inside another section is ineligible however similar its wording. Read separately from
        # ``cross_section`` because the two forbid different things — see `_sweep`.
        inside_section_only="printed inside this section" in elig,
        exclusions=tuple(phrase for phrase, _ in _EXCLUSIONS if phrase in elig),
        sign_must_agree=_SIGN_AGREES in elig,
        cross_section=bool(sweep.cross_section),
        notes_as_source=bool(sweep.notes_as_source),
        plug_forbidden="forbidden" in (sweep.plug_behaviour or "").lower(),
        derivation_forbidden="forbidden" in (sweep.derivation or "").lower(),
        literal_others=tuple(re.findall(r"'([^']+)'", sweep.literal_others_caption or "")),
        itemise_required=bool(fw.itemisation.required),
        component_fields=tuple(fw.itemisation.component_fields or []),
        aggregation=fw.itemisation.aggregation or "sum_of_components",
        rounding_unit=_number_in(tol) or 1.0,
        per_row_tolerance="per contributing row" in tol,
        gap_fact="unallocated_gap" if "unallocated_gap" in on_failure else "",
        gap_to_review="review" in on_failure,
        no_subtotal_unreconciled="unreconciled" in no_subtotal,
        triggers=_read_triggers(fw.review_triggers),
        prohibitions=_read_prohibitions(fw.prohibitions),
    )


@dataclass
class _Residual:
    """One residual concept and the terms it is swept under."""

    key: str
    section: str
    token: str | None
    statement: str | None
    population: str = "sweep_only"
    cross_section: bool = False
    itemise: bool = True
    may_source_from_note: bool = False
    section_sign: str | None = None
    # False where the rulebook's own terms leave this residual with no candidate set to sweep —
    # today, a concept scoped to more than one section (prohibition 5).
    sweepable: bool = True
    # ``never_sweep`` entries that name a concept, expanded to that concept's own captions, and the
    # prose entries kept as text (see `_vetoed_by_never_sweep`).
    never_keys: dict[str, str] = field(default_factory=dict)   # normalised caption -> key
    never_prose: tuple[str, ...] = ()
    exclude_patterns: tuple[str, ...] = ()
    conflicts: list[str] = field(default_factory=list)
    rows: list[LineItem] = field(default_factory=list)
    components: list[dict] = field(default_factory=list)
    triggers: list[str] = field(default_factory=list)


def _declared(policy, name: str) -> bool:
    """Whether the concept's own policy DECLARES this term, rather than inheriting the framework's.

    "Has a policy" cannot stand in for "overrides this term": every residual here declares a
    ``residual_policy``, so reading the attribute off the model hands back the SCHEMA default for
    anything the author left out, and the framework value would never govern a single concept —
    the opposite of one definition governing all 13.
    """
    return policy is not None and name in policy.model_fields_set


def _residuals(ontology, terms: _Terms) -> list[_Residual]:
    """Every ``exclusive_residual`` concept, with the framework's terms and its own overrides."""
    by_key = {m.canonical_key: m for m in ontology.mappings}
    # The SECTION's expected sign, which is what review trigger 5 names. A residual overrides it
    # with "either" on itself (its own sign genuinely is indeterminate), so reading the resolved
    # concept here would make that trigger unfireable.
    section_sign: dict[str, str] = {}
    for name, sd in (ontology.section_defaults or {}).items():
        for scope in (sd.section_scope or [name]):
            if sd.sign_convention:
                section_sign[scope] = sd.sign_convention

    out: list[_Residual] = []
    for m in ontology.mappings:
        if m.value_scope != "exclusive_residual":
            continue
        policy = m.residual_policy
        section = (policy.section_scope if policy and policy.section_scope
                   else (m.section_scope[0] if m.section_scope else ""))
        if not section:
            continue
        statement = m.statement.value if getattr(m.statement, "value", None) else m.statement
        res = _Residual(
            key=m.canonical_key, section=section,
            token=_token_of(section, m.canonical_key), statement=statement,
            # The framework's value is the DEFAULT each of these inherits; the concept's own policy
            # overrides it only where the author wrote the term down (`_declared`).
            population=(policy.population if _declared(policy, "population") and policy.population
                        else terms.population) or "sweep_only",
            cross_section=(bool(policy.cross_section) if _declared(policy, "cross_section")
                           else terms.cross_section),
            itemise=(bool(policy.itemise) if _declared(policy, "itemise")
                     else terms.itemise_required),
            section_sign=section_sign.get(section),
            exclude_patterns=tuple(m.exclude_hints or []),
        )
        # Prohibition 5, "never spans sections", and the clause ``candidate_set`` states as "the
        # residual's SINGLE section_scope value": a concept whose policy points at one section while
        # it inherits another has no candidate set, and taking the first of the two would sweep one
        # section's rows into the other section's bucket with both sections still tying.
        scopes = {s for s in (m.section_scope or []) if s}
        if policy and policy.section_scope:
            scopes.add(policy.section_scope)
        if len(scopes) > 1 and "never_spans" in terms.prohibitions:
            res.sweepable = False
            res.conflicts.append(f"spans_sections:{'/'.join(sorted(scopes))}")
        notes = (bool(policy.notes_as_source) if _declared(policy, "notes_as_source")
                 else terms.notes_as_source)
        # THE PERMISSION TERM IS GONE. It read
        # `permitted = m.note_use == "decomposition_allowed" or m.face_only is False`, on the
        # global rule "notes are evidence for a face amount, never an independent source of one,
        # unless note_use is decomposition_allowed". `note_use` is no longer a question —
        # decomposition is always allowed — so the first disjunct is now always true and the
        # expression collapses to True.
        #
        # IT WAS ALREADY EFFECTIVELY TRUE by the SECOND disjunct, which is why this changes nothing
        # measurable: all 394 items that declare `face_only` declare it FALSE, so `face_only is
        # False` already carried the permission for them. Whether the residual may read a note is
        # decided by `notes_as_source` — the framework's own declaration — and that is what is left.
        res.may_source_from_note = notes
        # `notes_as_source_without_note_use` CANNOT ARISE any more and is no longer appended: it
        # named the contradiction "this residual asks for the note and its section forbids it",
        # and a section can no longer forbid it.
        if policy and policy.plug and terms.plug_forbidden:
            res.conflicts.append("plug_forbidden_by_framework")
        if m.derivation and terms.derivation_forbidden:
            res.conflicts.append("derivation_forbidden_by_framework")
        if terms.itemise_required and not res.itemise:
            res.conflicts.append("itemisation_required_by_framework")
        for entry in m.never_sweep or []:
            target = by_key.get(entry)
            if target is None:
                res.never_prose = res.never_prose + (normalize_label(entry),)
                continue
            res.never_keys[normalize_label(target.label or entry)] = entry
            for alias in _every_caption(target):
                res.never_keys[normalize_label(alias)] = entry
        out.append(res)
    return out


def _section_sign(ontology, section: str) -> str | None:
    """The sign convention ``section_defaults`` states for a section scope, as `_residuals` reads it."""
    sign = None
    for name, sd in (ontology.section_defaults or {}).items():
        for scope in (sd.section_scope or [name]):
            if scope == section and sd.sign_convention:
                sign = sd.sign_convention
    return sign


def _token_of(section: str, canonical_key: str) -> str | None:
    """The banner token a section id names, falling back to the residual's own key.

    Both are tried because the two vocabularies are authored independently: a section id
    ("cf_s1_cash_flow_from_operating_activities") and a canonical key
    ("cf_cash_flow_from_operating_activities__others") must resolve to the same banner token, and
    when a rulebook renames a section the key is the one that still says what the section is.
    """
    return section_token_of_scope(section) or section_of_key(canonical_key)


def _sign_contradicts_section(res: _Residual, row) -> str | None:
    """The section's sign expectation this row would violate, or None.

    Only where the section states one: ``either`` sections (the cash flow's activities, whose
    lines genuinely go both ways) expect nothing and veto nothing. Only where the row is
    UNANIMOUS too — a row with a positive current year and a negative prior is a real movement,
    not a mis-section, and refusing it would drop a figure the statement needs.
    """
    want = res.section_sign
    if want not in ("positive_expected", "negative_expected"):
        return None
    figures = [v for ev in row.values.values()
               if (v := (ev.value if ev.value is not None else ev.value_raw)) is not None and v != 0]
    if not figures:
        return None
    if want == "positive_expected" and all(f < 0 for f in figures):
        return f"{res.section} expects positive"
    if want == "negative_expected" and all(f > 0 for f in figures):
        return f"{res.section} expects negative"
    return None


def _every_caption(concept) -> list[str]:
    """Every caption this concept is known by, in EVERY locale.

    ``OntologyMapping.aliases_for(None)`` returns ``aliases + aliases_i18n["en"]`` and nothing
    else. That is correct for MATCHING — the document's locale decides which wording may claim a
    row — and wrong for a VETO index: a row printed 其他应收款 names its dedicated concept exactly
    as surely as one printed "Other receivables", and a guard that cannot see the caption cannot
    protect the row. Prohibition 4 and ``never_sweep`` are both vetoes, so both take the union of
    every locale rather than the English anchor alone; the alternative was that a Simplified-Chinese
    filing — the filings this rulebook is written for — had no protection at all.
    """
    out = list(concept.aliases or [])
    for captions in (getattr(concept, "aliases_i18n", None) or {}).values():
        out.extend(captions or [])
    return list(dict.fromkeys(c for c in out if c))


# A ROW A RESIDUAL'S `exclude_hints` REFUSE AS A TOTAL, SWEPT BECAUSE IT IS ITS STATEMENT'S FIRST
# FIGURE — see `_opens_its_statement`.
OPENS_ITS_STATEMENT_FLAG = "residual_opens_its_statement"


def _opens_its_statement(idx: int, ordered: list, li, stmt: str | None, statement_of) -> bool:
    """Whether ``li`` is the first figure its statement prints on the face.

    An `exclude_hints` pattern refuses a caption because it names a TOTAL of rows the section
    prints above it — "Cash generated from operations" closes the reconciliation of profit to
    operating cash, and sweeping it as well would count that reconciliation twice. A statement that
    OPENS on that caption prints the reconciliation in a note instead, and the row is the only
    figure the face gives for it: refused, it left the operating section short by exactly its
    amount. MEASURED on Moroil 2025 (p69, reconciliation in note 32(a)): net cash from operating
    activities was rebuilt from the interest and tax lines alone, -28,301 / -31,175 against the
    188,838 / 168,271 printed; Phoenix Beverages 2025 (p131, note 31(a)) the same, -442,347 /
    -209,023 against 1,666,269 / 1,998,159. China SCE 1966, Lai Sun and BYD Electronic print the
    reconciliation on the face above the same caption, and it stays refused there.

    "First" is by printing order among the face rows that carry a figure: the nearest such row
    above it belongs to another statement, or there is none.

    fix-all r3 review P1 — A TOTAL THAT HEADS THE ROWS PRINTED UNDER IT is no such row: the rows
    printed beneath it carry its caption as their block heading (``section_hint``), so it totals
    them, printed above its parts. Kweichow Moutai 2025 (sheet 81) opens its consolidated income
    statement on 'I. Total operating revenue 172,054,171,890.91' over 'Including: Operating revenue'
    and 'Interest income'. While the column-heading line 'Items Note 2025 2024' was read as a row
    above it, the total was not the first figure; read as the heading it is, the total was swept
    as a part of Other operating expenses and profit before tax came to (57.4bn) against the
    114.8bn printed. Moroil's 'Cash generated from operations' heads no block of its own.
    """
    if getattr(li, "printed_in", None) is not PrintedIn.FACE or not stmt:
        return False
    own = " ".join((li.source_label or "").split()).casefold()
    nxt = next((r for r in ordered[idx + 1:]
                if getattr(r, "printed_in", None) is PrintedIn.FACE and _has_value(r)), None)
    if own and nxt is not None \
            and " ".join((getattr(nxt, "section_hint", None) or "").split()).casefold() == own:
        return False
    for prev in reversed(ordered[:idx]):
        if getattr(prev, "printed_in", None) is not PrintedIn.FACE or not _has_value(prev):
            continue
        return (statement_of(prev) or "") != stmt
    return True


def _years_as_figures(li) -> bool:
    """Every figure of the row is a whole year, and they are consecutive years: a column heading."""
    figs = []
    for ev in (li.values or {}).values():
        v = ev.value if ev.value is not None else ev.value_raw
        if v is None:
            continue
        try:
            d = Decimal(str(v))
        except Exception:  # noqa: BLE001
            return False
        if d != d.to_integral_value() or not 1990 <= d <= 2100:
            return False
        figs.append(int(d))
    # A YEAR REPEATED IN EVERY COLUMN IS MONEY (review R1). A heading line prints the years of its
    # columns, one per column, all different; the same figure in two columns is a money row that
    # happens to fall between 1990 and 2100 — Astra 2025 (p.428) prints its issued share capital as
    # 2,024 / 2,024 (Rp billion), and it was refused out of equity as "column years". A SINGLE year
    # stays refused: MEASURED on the 50 countries, every single-figure year row is a title read as
    # a figure — OMV 2025 p.374 'Consolidated Income Statement for' 2025 (swept, the operating
    # profit shown went from 3,109 to 5,134 against a printed 3,110), CNQ p.65 2024 into OCI.
    if not figs:
        return False
    if len(figs) == 1:
        return True
    years = sorted(set(figs))
    return len(years) == len(figs) and len(years) <= 4 and years[-1] - years[0] == len(years) - 1


def _vetoed_by_never_sweep(res: _Residual, label: str) -> str | None:
    """The ``never_sweep`` entry that rules this caption out, if any.

    Two kinds of entry. An entry naming a CONCEPT vetoes that concept's own captions: an unmapped
    row printed "Total current liabilities" would otherwise be swept into current liabilities'
    Others and double-count the entire section — the mapper normally claims it, and this is what
    happens on the run where it did not. That path carries the protection: 186 expanded caption
    vetoes across ``output_csv_hk_ontology.json``'s 11 residuals.

    An entry the loader could not resolve to a key is kept as PROSE and matched as a substring of
    the sentence, which is the strongest reading available without asking a model — but nothing in
    the shipped rulebook is shaped for it. All 12 prose entries on those 11 residuals are
    "printed in another section / another statement" sentences ("any row printed in the assets or
    liabilities sections", "any row printed on the face of the income statement"), and not one of
    them can fire on the face sweep, because it is only ever asked about the residual of the row's
    OWN resolved section: `_sweep` picks ``target`` by that section, ``cross_section`` is false on
    all 11, and eligibility 4 parses to ``inside_section_only == True``, so a row printed elsewhere
    is refused at that gate before it reaches here. (The note-sourcing pass asks the same question
    of a NOTE row, which has no resolved section — but a note caption is not a fragment of an
    English sentence about sections either.) The same holds for 13 of the 18 prose entries in
    ``hkfrs_hk_china_ontology.json``. So the prose branch is a fallback that must not misfire, not a
    load-bearing veto — which is why its gate is narrow.
    """
    norm = normalize_label(label)
    if not norm:
        return None
    # EACH SCRIPT'S HALF IS A CAPTION TOO. A bilingual HKEX caption prints the English and the
    # Chinese on one row, so a pattern anchored at both ends ("^(?:profit|loss) for the year$", the
    # OCI residual's own refusal of the income statement's bottom line) never matched "Loss for the
    # year 年內虧損": 佳明 swept its loss for the year into the OCI's Others. The halves are the ones
    # the mapper already matches aliases against (`mapping.label_segments`), Han folded to Simplified
    # so a pattern written once covers both scripts.
    spellings = list(dict.fromkeys(
        t for seg in label_segments(label) for t in (seg, to_simplified(seg)) if t))
    for pattern in res.exclude_patterns:
        if any(re.search(pattern, text, re.IGNORECASE) for text in spellings):
            return f"exclude_hints:{pattern}"
    if norm in res.never_keys:
        return res.never_keys[norm]
    # Two tokens minimum, so a one-word caption cannot collide with any sentence containing it.
    #
    # THE GATE DID NOT SAY THAT. It read ``>= 2 or len(norm) >= 4``, and the ``or`` admitted exactly
    # the one-word captions the sentence above excludes — any word of four characters printed inside
    # one of those section sentences. Measured on this rulebook's 12 prose entries: a bare "Cash"
    # row resolved to the investing section was vetoed by "the net cash flow from operating
    # activities subtotal", and "Total", "Equity", "Assets", "Other" and "Income" collided the same
    # way, 14 collisions in all, plus 1 of the 503 single-token captions the ontology itself knows.
    # A sentence that names a SECTION cannot be what refuses a one-word row, and a wrong veto is not
    # cheap: the row is flagged ineligible instead of swept, so its figure leaves the section and the
    # subtotal stops tying. Both clauses must hold.
    if len(norm.split()) >= 2 and len(norm) >= 4:
        for prose in res.never_prose:
            if norm in prose:
                return prose
    elif norm in res.never_prose:
        # A caption that IS the whole entry is not a collision — there is no sentence containing it.
        # This is the exact match the ``never_keys`` path makes when an entry resolves to a concept,
        # so a one-word entry still refuses its own one word and nothing else.
        return norm
    return None


_Captions = dict[str, dict[str, tuple[str, tuple[str, ...]]]]


def _dedicated_captions(ontology, members: dict) -> _Captions:
    """Per section, the exact captions its DEDICATED concepts answer to — prohibition 4's index.

    Exact normalised captions only, and only the section's ``dedicated`` concepts. A caption that IS
    a dedicated concept's label or alias is a row that concept would have claimed had it been asked,
    so absorbing it means the sweep ran on a row nobody tested. Anything looser would refuse rows on
    a resemblance, which is the mapper's job and not a prohibition's.

    THE SUBTOTALS ARE NOT COVERED HERE. On the balance sheet and the cash flow statement a caption
    shaped like a total is refused by `_TOTAL_CAPTION` before this index is asked; what follows is
    still true of the income statement. This said they were — "not its
    subtotals, which the eligibility list and ``never_sweep`` already refuse" — and neither half
    holds. The eligibility list refuses a subtotal by ROLE (``_EXCLUSIONS``: ``row.role is
    LineRole.SUBTOTAL``), which is the classifier's verdict, so it says nothing about the run where
    the classifier missed it — the only run any of this matters on. And ``never_sweep`` names
    subtotals one at a time: measured on ``output_csv_hk_ontology.json``, 56 of the 169 deduped
    subtotal captions carry no caption-level guard of any kind (41 of the 154 in the 11 sections
    that actually have a residual bucket). Widening the index to subtotals is NOT the fix — a
    subtotal caption in the index would refuse the row prohibition 4 exists to send to review, and
    the sweep would lose the residual's own "Total other ..." captions with it. The gap is real and
    it belongs to ``never_sweep`` authoring, so it is recorded here rather than papered over.
    """
    by_key = {m.canonical_key: m for m in ontology.mappings}
    out: _Captions = {}
    for section, mem in members.items():
        idx: dict[str, tuple[str, tuple[str, ...]]] = {}
        for key in mem.dedicated:
            concept = by_key.get(key)
            if concept is None:
                continue
            entry = (key, tuple(concept.exclude_hints or []))
            for caption in [concept.label or "", *_every_caption(concept)]:
                norm = normalize_label(caption)
                if norm:
                    idx.setdefault(norm, entry)
        out[section] = idx
    return out


def _untested_dedicated(captions: _Captions, section: str, label: str) -> str | None:
    """The dedicated concept whose own caption this row is printed with, if any.

    A Schedule III face numbers its lines ("II. Other income"), and the numbering is no part of the
    caption: compared with it, f1's Ind AS run swept "II. Other income" into the other-operating-
    expenses residual although it is `is_pl__other_operating_income`'s own caption.
    """
    norm = normalize_label(strip_face_numbering(label))
    found = captions.get(section, {}).get(norm) if norm else None
    if found is None:
        return None
    key, hints = found
    # A concept whose ``exclude_hints`` veto this caption WAS evaluated and refused it. That is
    # review trigger 4's business — recorded on the component — not a row nobody tested.
    if any(re.search(hint, label.lower()) for hint in hints):
        return None
    return key


def _col(ev: ExtractedValue) -> str:
    return f"{ev.basis.value}|{ev.period_label or ''}"


def _row_values(li) -> dict[str, Decimal]:
    out: dict[str, Decimal] = {}
    for ev in li.values.values():
        val = ev.value if ev.value is not None else ev.value_raw
        if val is not None:
            out[_col(ev)] = val
    return out


def _column_to_review(ctx, li, text: str, col: str) -> None:
    """Send the figure of column `col` ('<basis>|<period>') of `li` to review for `text` (a gap or a
    plug the section's reconciliation found in that column). The text is already on the row, as it
    always was: a breadcrumb, which is not review.

    THE GAP NAMES ITS COLUMN, SO THE REVIEW GOES ON THAT SLOT: the text and `REVIEW_FLAG` on the
    figure of that column, and no bare review flag on the row — a row flag means every slot, and
    a standalone subtotal row is not in doubt because the consolidated section has a gap. A row
    with no figure in that column gets no review from it.

    ON THE WHOLE-PDF ROUTE'S COPY OF THE RULES' READING (`ctx.rules_copy`,
    `services.whole_pdf_rules.rules_published_rows`) the text goes on the slot and nothing goes to
    review: the gap describes the rules' itemisation, not the figures the output holds, and
    `whole_pdf_rules.review_beside_a_difference` asks the output's own check of that section and
    column instead."""
    copy = getattr(ctx, "rules_copy", False)
    for ev in li.values.values():
        if _col(ev) != col:
            continue
        for flag in (text,) if copy else (text, REVIEW_FLAG):
            if flag not in ev.confidence.flags:
                ev.confidence.flags.append(flag)


def _fact_id(spec: str, doc: DocumentModel, li, ev: ExtractedValue, where: str) -> str:
    """``global_rules.source_fact_id`` composed for one value, in the authored order.

    The composition is the rulebook's ("document_id|entity_scope|period|currency|unit|page|
    table_or_note|source_row_id"), not this module's: a fact id that leaves out the period or the
    entity scope cannot distinguish the four columns a statement prints.
    """
    unit = doc.unit_context
    parts = {
        "document_id": str(doc.id),
        "entity_scope": ev.basis.value,
        "period": ev.period_label or "",
        "currency": ev.unit_ctx.currency or (unit.currency if unit else ""),
        "unit": ev.unit_ctx.units_label or (unit.units_label if unit else "") or "as_reported",
        "page": ("" if ev.provenance is None or ev.provenance.page_index is None
                 else str(ev.provenance.page_index)),
        "table_or_note": where,
        "source_row_id": str(li.id),
    }
    if not spec:
        return str(li.id)
    return "|".join(parts.get(p.strip(), "") for p in spec.split("|"))


def _semantic_score(norm: str, alias_norm: str) -> float:
    """Coverage-weighted similarity, deliberately the same shape as ``mapping._alias_similarity``.

    Used ONLY to decide whether a swept component looked like a dedicated concept that
    ``exclude_hints`` vetoed — review trigger 4. It never populates anything, so a divergence from
    the mapper's own scorer can cost a flag, never a figure.
    """
    from rapidfuzz import fuzz

    tokens = alias_norm.split()
    if not tokens or not norm:
        return 0.0
    caption = norm.split()
    hit = sum(1 for t in tokens if any(t == c or fuzz.ratio(t, c) >= 80 for c in caption))
    coverage = hit / len(tokens)
    return (fuzz.token_sort_ratio(norm, alias_norm) / 100.0) * (0.4 + 0.6 * coverage)


def _rejected_candidates(ontology, section: str, label: str, threshold: float) -> list[dict]:
    """Dedicated concepts in this section that the caption scored against and lost.

    Only the vetoed ones are recorded: a concept whose ``exclude_hints`` fired on a caption that
    otherwise matched it is the one rejection a reviewer has to see, because it is the difference
    between "no concept covers this row" and "a concept covers this row and was told not to".
    """
    norm = normalize_label(label)
    out: list[dict] = []
    for m in ontology.mappings:
        if (not m.section_scope or m.section_scope[0] != section
                or m.value_scope == "exclusive_residual" or not m.exclude_hints):
            continue
        best = max((_semantic_score(norm, normalize_label(a)) for a in m.aliases_for(None)),
                   default=0.0)
        if best < threshold:
            continue
        text = label.lower()
        hit = next((ex for ex in m.exclude_hints if re.search(ex, text)), None)
        if hit:
            out.append({"canonical_key": m.canonical_key, "score": round(best, 3),
                        "reason": f"exclude_hints:{hit}"})
    return out


def _component(terms: _Terms, ontology, doc: DocumentModel, li, res: _Residual, *,
               where: str, threshold: float) -> dict:
    """One itemised component, carrying exactly the fields ``itemisation.component_fields`` names.

    ``value``, ``sign_as_reported`` and ``source_fact_id`` are keyed by (basis, period): one row
    carries a figure per column, and collapsing them to a scalar would silently publish one column
    as though it were the row. The label and the reported sign are RETAINED — the row is never
    relabelled "Others", which is the whole difference between an itemised residual and a bucket.
    """
    values = {c: str(v) for c, v in _row_values(li).items()}
    signs: dict[str, str] = {}
    fact_ids: dict[str, str] = {}
    for ev in li.values.values():
        raw = ev.value_raw if ev.value_raw is not None else ev.value
        if raw is None:
            continue
        signs[_col(ev)] = "negative" if raw < 0 else "positive" if raw > 0 else "zero"
        fact_ids[_col(ev)] = _fact_id(
            getattr(ontology.global_rules, "source_fact_id", "") or "", doc, li, ev, where)
    available = {
        "source_row_label": li.source_label,
        "source_row_label_normalised": normalize_label(li.source_label or ""),
        "source_row_locale": doc.locale or ontology.locale or "",
        "value": values,
        "sign_as_reported": signs,
        "source_fact_id": fact_ids,
        "rejected_candidates": _rejected_candidates(ontology, res.section, li.source_label or "",
                                                    threshold),
    }
    fields = terms.component_fields or tuple(available)
    out = {name: available[name] for name in fields if name in available}
    out["source"] = where
    return out


def _by_canonical_key(doc: DocumentModel) -> tuple[dict[str, dict[str, float]],
                                                   dict[str, list]]:
    """Per concept, the figure the DOCUMENT publishes for it per column, and the rows behind it.

    PUBLISHES, so a RESTATEMENT does not add to a column the statements already fill — the rule
    `periods.summable` applies for the grid. An equity-matrix closing balance of a line the balance
    sheet also prints is that line printed a second time; adding it doubled 佳明's share capital
    and China SCE 1966's non-controlling interests inside the equity section's reconciliation.
    """
    from app.services.equity_matrix import TRANSPOSED_FLAG

    def restated(ev) -> bool:
        return TRANSPOSED_FLAG in tuple(ev.confidence.flags or ())

    printed = {(li.canonical_key, _col(ev)) for li in doc.line_items if li.canonical_key
               for ev in li.values.values()
               if (ev.value is not None or ev.value_raw is not None) and not restated(ev)}
    from app.core.models.enums import LineRole

    totals: dict[str, dict[str, float]] = {}
    rows: dict[str, list] = {}
    # A TOTAL PRINTED TWICE IS ONE TOTAL. A CAS cash-flow statement prints 经营活动产生的现金流量净额
    # on its face and again at the foot of the supplement's indirect reconciliation, and both rows
    # carry the section's subtotal key: added, the section's "reported" figure was twice what the
    # filing prints — 四创电子 2024 reported=489,391,672.80 against a printed 244,695,836.40 — and
    # every cash-flow section showed an unallocated gap of the size of the total itself. A line
    # (not a total) printed twice can be two amounts and is still added.
    totalled: set[tuple[str, str]] = set()
    for li in doc.line_items:
        if not li.canonical_key:
            continue
        rows.setdefault(li.canonical_key, []).append(li)
        slot = totals.setdefault(li.canonical_key, {})
        dropped = {_col(ev) for ev in li.values.values()
                   if restated(ev) and (li.canonical_key, _col(ev)) in printed}
        is_total = getattr(li, "role", None) in (LineRole.TOTAL, LineRole.SUBTOTAL)
        for col, val in _row_values(li).items():
            if col in dropped:
                continue
            if is_total:
                if (li.canonical_key, col) in totalled:
                    continue
                totalled.add((li.canonical_key, col))
            slot[col] = slot.get(col, 0.0) + float(val)
    return totals, rows


def _note_refs(li) -> list[str]:
    """The note numbers a face row cites (same reading as ``stages.link_notes``, which has not
    run yet at this point in the pipeline — the links it builds are not available here)."""
    nums = [n for ref in li.note_refs for n in ref.numbers if n]
    if not nums and li.note_number:
        nums.append(li.note_number)
    return list(dict.fromkeys(nums))


# --- where a swept row was printed ---------------------------------------------------------------


_CONTINUED = re.compile(r"\(?\s*(?:continued|cont[’']?d|contd)\s*\)?|[（(]\s*续\s*[)）]|续表", re.IGNORECASE)


def _title_key(title) -> str:
    """A page's matched statement title, as "is this the same printed statement" needs it: the
    words only, without a '(continued)' marker, a date or a figure."""
    t = _CONTINUED.sub(" ", str(title or ""))
    t = re.sub(r"[\d,.;:/()（）\-–—]+", " ", t)
    return " ".join(t.lower().split())


def _printings(doc: DocumentModel) -> dict[int, tuple[str, float | None]]:
    """``{page index: (title key, title y)}`` for every page whose classifier matched a statement
    title — and where on the page it was printed (``matched_title_y``, 0 at the top), because a
    title printed part-way down a page opens its statement THERE: the rows above it are the end of
    the statement printed on the pages before (a mainland filing ends its consolidated balance sheet
    and opens the company's on one page)."""
    out: dict[int, tuple[str, float | None]] = {}
    for p in doc.pages or []:
        ev = getattr(p, "evidence", None) or {}
        key = _title_key(ev.get("matched_title"))
        if key:
            try:
                y = float(ev.get("matched_title_y"))
            except (TypeError, ValueError):
                y = None
            out[p.index] = (key, y)
    return out


def _below_title(li) -> str:
    """The second statement a row is printed under on its own page (`periods.BELOW_CLOSING_TITLE_FLAG`)."""
    from app.services.periods import BELOW_CLOSING_TITLE_FLAG

    return next((str(f) for f in li.confidence.flags
                 if str(f).startswith(f"{BELOW_CLOSING_TITLE_FLAG}:")), "")


def _row_y(li) -> float | None:
    for ev in (getattr(li, "values", None) or {}).values():
        prov = getattr(ev, "provenance", None)
        box = getattr(prov, "label_bbox", None) or getattr(prov, "bbox", None)
        y = getattr(box, "y0", None) if box is not None else None
        if y is not None:
            return float(y)
    return None


#: How many pages back a page with no title of its own may continue a printed statement.
_CONTINUES_FOR = 4


def _printing_of(li, printings: dict) -> str:
    """The printed statement a face row sits in, as a title key: the title printed above it on its
    own page, or — on a page with no title, or above the page's title — the title of the nearest
    page before it that has one. "" when nothing says."""
    page = _page_of_row(li)
    if page is None:
        return ""
    under = _below_title(li)
    if under:
        return "below:" + _title_key(under.split(":", 1)[-1])
    entry = printings.get(page)
    if entry is not None:
        key, title_y = entry
        y = _row_y(li)
        if title_y is None or y is None or y >= title_y - 0.005:
            return key
    for q in range(page - 1, max(-1, page - 1 - _CONTINUES_FOR), -1):
        if q in printings:
            return printings[q][0]
    return ""


def _another_printing(a, b, printings: dict) -> bool:
    """Whether face row ``b`` is printed in ANOTHER statement than face row ``a``: the two sit under
    different statement titles (`_printing_of`). A walk from one row to the other has left the
    statement the row was printed in."""
    if _page_of_row(a) is None or _page_of_row(b) is None:
        return False
    ka, kb = _printing_of(a, printings), _printing_of(b, printings)
    return bool(ka) and bool(kb) and ka != kb


def _section_totals(ctx, members: dict) -> dict[str, str]:
    """``{key: section}`` for each subtotal of a section that the template prints as a TOTAL
    (``role: total``) — the equity section closes on "Total equity" even though the rulebook lists
    a later subtotal ('Equity & Reserves') as its last."""
    template = getattr(ctx, "template_def", None) or getattr(ctx, "template", None)
    if hasattr(template, "model_dump"):
        template = template.model_dump(mode="json")
    roles: dict[str, str] = {}

    def walk(o):
        if isinstance(o, dict):
            if o.get("canonical_key") and o.get("role"):
                roles[str(o["canonical_key"])] = str(o["role"])
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(template or {})
    return {k: section for section, mem in members.items() for k in mem.subtotals
            if roles.get(k) == "total"}


def _template_roles(ctx) -> dict[str, str]:
    """``{canonical_key: role}`` the template declares (`rollups.node_roles`)."""
    template = getattr(ctx, "template_def", None) or getattr(ctx, "template", None)
    if hasattr(template, "model_dump"):
        template = template.model_dump(mode="json")
    from app.services.rollups import node_roles

    try:
        return node_roles(template or {})
    except Exception:  # noqa: BLE001
        return {}


def _sums_of_lines(ctx) -> frozenset[str]:
    """The template's calculated nodes whose rollup adds LINES only — no child is itself a computed
    node: Net Interest Income(Expense) over the interest lines, Inventories over its stocks. A
    margin (operating profit over gross profit and the operating lines) is not one (fix-all S4)."""
    template = getattr(ctx, "template_def", None) or getattr(ctx, "template", None)
    if hasattr(template, "model_dump"):
        template = template.model_dump(mode="json")
    from app.services.rollups import calculated_nodes

    try:
        nodes = calculated_nodes(template or {})
    except Exception:  # noqa: BLE001
        return frozenset()
    return frozenset(key for key, node in nodes.items()
                     if (node.get("rollup") or {}).get("children")
                     and not any(child in nodes for child in node["rollup"]["children"]))


def _income_lines_of(ctx, key: str) -> frozenset[str]:
    """The lines the template adds into ``key`` directly at their printed sign — its rollup's
    children that are neither a calculated node (a margin) nor a cost spent as a magnitude."""
    template = getattr(ctx, "template_def", None) or getattr(ctx, "template", None)
    if hasattr(template, "model_dump"):
        template = template.model_dump(mode="json")
    from app.services.rollups import calculated_nodes

    try:
        nodes = calculated_nodes(template or {})
    except Exception:  # noqa: BLE001
        return frozenset()
    rollup = (nodes.get(key) or {}).get("rollup") or {}
    costs = set(rollup.get("cost_magnitude_children") or ())
    return frozenset(c for c in rollup.get("children") or ()
                     if c not in costs and (nodes.get(c) or {}).get("role", "line") == "line")


#: The methods by which a matcher binds a row to a line by its caption.
_CAPTION_METHODS = frozenset({"exact", "rule", "regex", "fuzzy", "embedding"})


def _banners_closed_by_an_unbound_total(ordered: list, statement_of, printings,
                                        closable: frozenset | None = None) -> dict:
    """fix-all r4 lane B — A PRINTED TOTAL CLOSES ITS BANNER, BOUND OR NOT.

    ``{row id: banner tokens}`` for the income-statement face rows printed below an unbound row
    reading as a total (`_reads_as_total`) that was read under the same banner, in the same
    printing (same statement, its page or the next, no new statement title between). The banner
    is sticky (``row_reconstruct`` carries it down the page), and where the template has no line
    for the printed total ('Total expenses' on ICON, whose operating expenses are a CMA formula)
    nothing said the section had ended: HCLTech 2025-26 standalone (sheet 299) prints 'Total
    expenses 40,531', 'III Profit before exceptional items and tax 16,705', 'IV Exceptional items',
    'One time impact of New labour codes 948' and '... (BAPA) 5,733', 'V Profit before tax 10,024',
    all under the carried 'II Expenses' banner, and the two exceptional rows were placed in the
    expenses. Below such a total the banner places nothing and the printing's structure decides
    (the bound profit before tax: the part of the statement with no leftover, so review). A bound
    closing total already spends its banner (``closed_at``).

    fix-all r4 review CR2 — ONLY A TOTAL OF THE BANNER'S OWN SECTION CLOSES IT: the total's caption,
    read as a banner (`section_of_banner`), names the banner's section ('Total expenses' under 'II
    Expenses'). Any unbound total closing any banner moved six rows of a real Asian Paints page on
    the HK template (sheet 232, read under one garbled banner 'REVENUE FROM OPERATIONS PROFIT
    ATTRIBUTABLE TO'): 'Total Income (I)' closed it and the EBITDA, an EPS figure and four charges
    fell into the HK other operating expenses. …AND ONLY A BANNER THAT PLACES ROWS IN A LEFTOVER LINE
    (``closable``: the banner tokens of the sections the set sweeps): a banner of a section with no
    leftover places nothing to stop, and closing it handed the rows to the structure signals, which
    put MediaTek 2025's 'Net income before income tax' and 'Income tax expense', printed under its
    closed 'Non-operating income and expenses' banner, into the Ind AS other comprehensive income."""
    out: dict = {}
    state: dict[str, tuple] = {}            # statement -> (last row, spent tokens)
    for li in ordered:
        if getattr(li, "printed_in", None) is not PrintedIn.FACE:
            continue
        stmt = statement_of(li) or ""
        if stmt != "profit_and_loss":
            continue
        prev = state.get(stmt)
        spent: frozenset = frozenset()
        if prev is not None:
            at, spent = prev
            pa, pb = _page_of_row(at), _page_of_row(li)
            if (pa is not None and pb is not None
                    and (pb - pa > 1 or pb < pa or _another_printing(at, li, printings))):
                spent = frozenset()
        if spent:
            out[li.id] = spent
        token = section_of_row(li)
        if (token and _row_values(li)
                and (not li.canonical_key or li.canonical_key.startswith("engine_"))
                and _reads_as_total(li.source_label or "") is not None
                and section_of_banner(li.source_label or "") == token
                and (closable is None or token in closable)
                # A total printed as its own banner HEADS its block, its parts printed under it
                # (Kweichow Moutai 2024 'I. Total operating revenue', then 'Including: Operating
                # revenue', 'Interest income'): it opens the section, it does not close it.
                and normalize_label(getattr(li, "section_hint", None) or "")
                != normalize_label(li.source_label or "")):
            spent = spent | {token}
        if _page_of_row(li) is not None:
            state[stmt] = (li, spent)
    return out


def rebind_totals_to_the_scope_their_block_covers(doc: DocumentModel, ctx) -> int:
    """fix-all r4 lane B — A PRINTED TOTAL CHECKS THE SCOPE ITS BLOCK COVERS.

    Two template totals can add the same parts but one: the US GAAP template's 'Total operating
    expenses' (research and development, selling, general and administrative ...) and 'Total costs
    and expenses' (the same and the cost of revenue). A 10-K's caption does not say which one it
    prints; its block does. Madrigal Pharmaceuticals 2025 (sheet 6) prints 'Operating expenses:',
    'Cost of sales 56,148 / 6,233', 'Research and development', 'Selling, general and
    administrative', then 'Total operating expenses 1,258,500 / 678,008': the printed total holds
    the cost of sales, so it is the figure of total costs and expenses and checks that formula;
    total operating expenses is its formula, unchecked there. NVIDIA, Apple: the same caption over
    a block of operating expenses only, under the gross profit, stays where it is.

    The block of a row bound by caption to a total (a template node of role subtotal or total, the
    row's caption reading as a total): the rows printed above it in the same printing
    (same statement, its page or the one before), back to a row bound to another total or to a
    bound row that is a part of neither total. Where the block holds two of the total's children
    and a bound part that is not one, and the smallest other total of the template whose children
    hold the row's total's children and every bound part of the block is bound to no row of that
    printing, the row is bound to that total (`binding_moved`). The layout decides, never a figure; each total
    stays its formula."""
    from app.services.rollups import calculated_nodes

    template = getattr(ctx, "template_def", None) or getattr(ctx, "template", None)
    if hasattr(template, "model_dump"):
        template = template.model_dump(mode="json")
    try:
        nodes = calculated_nodes(template or {})
    except Exception:  # noqa: BLE001
        return 0
    # Only the template's TOTALS (role subtotal or total) that add their children: a line that
    # carries a cascade of its own parts (the HK template's research and development) is no total.
    sums = {k: frozenset((n.get("rollup") or {}).get("children") or ())
            for k, n in nodes.items()
            if ((n.get("rollup") or {}).get("op") or "sum") == "sum"
            and str(n.get("role") or "") in ("subtotal", "total")}
    wider = {k: [w for w in sums if w != k and kids and kids < sums[w]] for k, kids in sums.items()}
    if not any(wider.values()):
        return 0
    _, statement_of = _statement_map(doc)
    printings = _printings(doc) or {}
    face = sorted((li for li in doc.line_items if li.printed_in is PrintedIn.FACE),
                  key=lambda li: li.ordinal)

    def bound(r) -> bool:
        return bool(r.canonical_key) and (r.confidence.method or "") not in ("", "residual")

    def same_printing(a, b) -> bool:
        pa, pb = _page_of_row(a), _page_of_row(b)
        return (statement_of(a) == statement_of(b) and pa is not None and pb is not None
                and 0 <= pa - pb <= 1 and not _another_printing(a, b, printings))

    n = 0
    for i, total in enumerate(face):
        key = total.canonical_key or ""
        if (not wider.get(key) or (total.confidence.method or "") not in _CAPTION_METHODS
                or not _row_values(total) or _reads_as_total(total.source_label or "") is None):
            continue
        reach = sums[key].union(*(sums[w] for w in wider[key]))
        parts: set = set()
        for prev in reversed(face[:i]):
            if not same_printing(total, prev):
                break
            if not _row_values(prev) or not bound(prev):
                continue
            pk = prev.canonical_key or ""
            if pk in nodes or pk not in reach:
                break
            parts.add(pk)
        # The block is the total's own: two of its parts at least, and one that is not.
        if not parts - sums[key] or len(parts & sums[key]) < 2:
            continue
        fits = [w for w in wider[key] if parts <= sums[w]
                and not any((r.canonical_key or "") == w and bound(r) and same_printing(total, r)
                            for r in face if r is not total)]
        if not fits:
            continue
        to = min(fits, key=lambda w: len(sums[w]))
        total.confidence.flags.append(
            f"binding_moved:{key} -> {to} (its block holds {', '.join(sorted(parts - sums[key]))})")
        total.canonical_key = to
        n += 1
    if n:
        ctx.log(f"residual:totals_bound_to_the_scope_their_block_covers moved={n}")
    return n


def _income_lines_below_the_operating_profit(ordered: list, cut_of: dict, cuts: list, ctx) -> int:
    """fix-all S5 (S5-02) — AN OPERATING INCOME LINE BOUND BY CAPTION BELOW THE BOUND OPERATING PROFIT
    is not inside it. A row printed after the bound operating profit (`position_cuts`) that a
    matcher bound by its caption to a line the template adds into the operating profit at its
    printed sign (other operating income, grants, rents) is the filing's non-operating item: it
    goes to the cut's own line (Other Non-Operating Inc(Exp)), still inside profit before tax.
    MEASURED on MediaTek 2025 (sheet 9): 'Other income' 5,944,689, printed after 'Operating income'
    103,469,695 beside interest income and the finance costs, bound Other Operating Income and the
    computed operating profit came to 109,414,384; Moroil 2025 'Other income' 6,366 the same."""
    n = 0
    for cut in cuts:
        if not cut.after or not cut.residual:
            continue
        lines: set = set()
        for after in cut.after:
            lines |= _income_lines_of(ctx, after)
        if not lines:
            continue
        for li in ordered:
            if (cut_of.get(li.id) is not cut or (li.canonical_key or "") not in lines
                    or (li.confidence.method or "") not in _CAPTION_METHODS
                    or getattr(li, "printed_in", None) is not PrintedIn.FACE):
                continue
            li.confidence.flags.append(f"binding_moved:{li.canonical_key} printed below "
                                       f"{cut.after[0]}")
            li.confidence.flags.append(f"residual_printed_below:{cut.after[0]}")
            li.canonical_key = cut.residual
            n += 1
    if n:
        ctx.log(f"residual:income_lines_below_the_operating_profit moved={n}")
    return n


def _sibling_sections(ctx, closes_of: dict) -> dict[str, tuple[str, ...]]:
    """``{section: the other sections that add to the same total}``, read off the template: the
    sections whose CLOSING subtotals are ALL the children of one rollup (total assets = non-current
    assets + current assets) are the two halves of one side of the statement."""
    template = getattr(ctx, "template_def", None) or getattr(ctx, "template", None)
    if hasattr(template, "model_dump"):
        template = template.model_dump(mode="json")
    from app.services.rollups import calculated_nodes

    out: dict[str, set] = {}
    for _key, node in calculated_nodes(template or {}).items():
        # fix-all r3 lane C: A DIFFERENCE IS NOT TWO HALVES. ICON's net working capital is current
        # assets less current liabilities (`op: diff`); read as halves of one side, a row printed
        # after 'Total Current Assets' was placed in the current liabilities — Mukand 2024-25's
        # '3 Asset Held For Sale 7.57' (sheet 177), swept into other current liabilities. Only a
        # rollup that adds its children joins its sections.
        if ((node.get("rollup") or {}).get("op") or "sum") != "sum":
            continue
        children = list((node.get("rollup") or {}).get("children") or [])
        kids = [closes_of[k] for k in children if k in closes_of]
        # EVERY child a section's closing total: the two halves of one side (total assets). The
        # closing cash adds the opening cash and the exchange effect to the activity totals — a
        # roll-forward, not halves — so a row after the financing total is not operating.
        if len(kids) >= 2 and len(kids) == len(children):
            for k in kids:
                out.setdefault(k, set()).update(x for x in kids if x != k)
    return {k: tuple(sorted(v)) for k, v in out.items()}


@dataclass
class _Cut:
    """``residual_framework.sweep.position_cuts`` entry: a section's unclaimed rows printed BELOW
    a bound row of one of ``after`` (same statement printing) belong to ``residual``, or to no
    residual at all when ``residual`` is empty (review, with ``reason``)."""

    section: str
    after: tuple[str, ...] = ()
    residual: str = ""
    reason: str = ""
    # fix-all S5 (S5-01): a cut that ENDS at a bound row (``before``) — see
    # `_rows_above_a_bound_total`. ``opening`` is the line the block's first row goes to when it is
    # positive and no row of that line is bound in the block (the revenue).
    before: tuple[str, ...] = ()
    opening: str = ""


def _read_cuts(framework) -> list[_Cut]:
    sweep = getattr(framework, "sweep", None)
    out: list[_Cut] = []
    for c in getattr(sweep, "position_cuts", None) or []:
        get = (c.get if isinstance(c, dict) else lambda k, d=None, _c=c: getattr(_c, k, d))
        after = tuple(get("after") or ())
        before = tuple(get("before") or ())
        if get("section") and (after or before):
            out.append(_Cut(section=str(get("section")), after=after,
                            residual=str(get("residual") or ""), reason=str(get("reason") or ""),
                            before=before, opening=str(get("opening") or "")))
    return out


def _itemise_rows_below_the_cuts(ctx, cut_res: dict) -> None:
    """fix-all r4 review F3 — A ROW A CUT SENT TO A LINE IS ITEMISED ON THAT LINE.

    The rows swept below a cut (`position_cuts`) go to the cut's line, but the itemisation the run
    keeps (``ctx.residual_itemisation``, the drill-down of an Others line) listed only the rows of
    the section's own sweep, so the line's figure could not be traced to its rows: Laurus Labs
    2025-26 'Finance income (6.57)', printed among the charges below the EBITDA (sheet 137), is in
    the other expenses, and the itemisation of the other expenses named only 'Other expenses'. Each
    cut's components join the entry of the line that holds them (one is added where the section's
    sweep has none), marked ``below_cut``; the reconciliation is the section's, unchanged."""
    report = list(getattr(ctx, "residual_itemisation", None) or [])
    added = False
    for res in cut_res.values():
        if not res.components:
            continue
        entry = next((e for e in report if e.get("residual") == res.key), None)
        if entry is None:
            entry = {"residual": res.key, "section": res.section, "statement": res.statement,
                     "components": [], "conflicts": [], "reconciliation": [],
                     "review_triggers": []}
            report.append(entry)
        entry["components"] = list(entry.get("components") or []) + [
            {**c, "below_cut": True} for c in res.components]
        added = True
    if added:
        ctx.residual_itemisation = report


def _cut_of_rows(ordered: list, cuts: list[_Cut], statement_of, printings) -> dict:
    """``{row id: cut}``: for each row, the LAST cut whose ``after`` row is printed above it in the
    same statement printing, on its own page or the page before (a statement continued onto the
    next page). The ``after`` row must be BOUND by a matcher, never swept: a printed operating
    profit is the filing's own word on where operating items end."""
    if not cuts:
        return {}
    marks = {k: cut for cut in cuts for k in cut.after}
    out: dict = {}
    last: dict[str, tuple] = {}          # statement -> (cut, row it was printed at)
    for li in ordered:
        if getattr(li, "printed_in", None) is not PrintedIn.FACE:
            continue
        stmt = statement_of(li) or ""
        held = last.get(stmt)
        if held is not None:
            cut, at = held
            pa, pb = _page_of_row(at), _page_of_row(li)
            if (pa is None or pb is None or pb - pa > 1 or pb < pa
                    or _another_printing(at, li, printings)):
                last.pop(stmt, None)
                held = None
        cut = marks.get(li.canonical_key or "")
        if cut is not None and (li.confidence.method or "") not in ("residual", ""):
            last[stmt] = (cut, li)
            continue
        if held is not None:
            out[li.id] = held[0]
    return out


def _rows_above_a_bound_total(ordered: list, cuts: list[_Cut], by_section: dict, statement_of,
                              printings, ctx) -> int:
    """fix-all S5 (S5-01) — ROWS PRINTED ABOVE A BOUND GROSS PROFIT ARE ITS PARTS, NOT OPERATING COSTS.

    A ``position_cuts`` entry with ``before`` ends at a bound row (the printed gross profit). The
    rows printed above it in the same printing — back to the statement's start, or to an earlier
    bound row of any cut — that the sweep put into the section's own residual (other operating
    expenses) are moved, but only where the arithmetic proves the block: in every column the
    gross profit prints, the bound rows of the block plus the swept rows add to it EXACTLY. Then a
    swept row printed negative in every column is a cost of sales (``residual``), and the block's
    first figured row, printed positive, is the revenue (``opening``) when no row of that line is
    bound in the block. Any other swept row stays where the sweep put it.

    MEASURED: MediaTek 2025 (sheet 9) 'Operating costs' (312,885,741) between 'Net sales' and 'Gross
    profit' was swept into other operating expenses, so cost of sales was unread and the gross
    profit and every total below it were left empty; Delta Electronics (Thailand) 2025 (sheet 281)
    'Cost of services'; Jeronimo Martins 2025 (sheet 76) 'Sales and services rendered' 35,991, with
    no revenue alias; Nornickel 2025 (sheet 138) 'Cost of metal sales' and 'Cost of other sales'.
    A face that prints no gross profit (nature of expense) has no such block."""
    n = 0
    stops = {k for cut in cuts for k in (*cut.after, *cut.before)}
    for cut in cuts:
        main = by_section.get(cut.section)
        if not cut.before or not cut.residual or main is None:
            continue
        swept_ids = {id(li) for li in main.rows}
        for gi, total in enumerate(ordered):
            if ((total.canonical_key or "") not in cut.before
                    or (total.confidence.method or "") in ("residual", "")
                    or getattr(total, "printed_in", None) is not PrintedIn.FACE):
                continue
            own = _row_values(total)
            if not own:
                continue
            stmt, page = statement_of(total), _page_of_row(total)
            block: list = []
            for prev in reversed(ordered[:gi]):
                if getattr(prev, "printed_in", None) is not PrintedIn.FACE:
                    continue
                pp = _page_of_row(prev)
                if (statement_of(prev) not in (None, stmt) or pp is None or page is None
                        or pp > page or page - pp > 1
                        or (printings and _another_printing(total, prev, printings))):
                    break
                if (prev.canonical_key or "") in stops and (prev.confidence.method or "") not in (
                        "residual", ""):
                    break
                block.append(prev)
            block.reverse()
            bound = [li for li in block if li.canonical_key
                     and not li.canonical_key.startswith("engine_")
                     and (li.confidence.method or "") not in ("residual", "")]
            swept = [li for li in block if id(li) in swept_ids]
            if not swept:
                continue
            run = [_row_values(li) for li in bound + swept]
            if _run_adds_to(run, own, tolerant=False) != "exact":
                continue
            figured = [li for li in block if any(v != 0 for v in _row_values(li).values())]
            opening_bound = any((li.canonical_key or "") == cut.opening for li in bound)
            for li in swept:
                vals = [v for v in _row_values(li).values() if v != 0]
                if not vals:
                    continue
                if all(v < 0 for v in vals):
                    key = cut.residual
                elif (cut.opening and not opening_bound and figured and figured[0] is li
                      and all(v > 0 for v in vals)):
                    key = cut.opening
                else:
                    continue
                main.rows = [r for r in main.rows if r is not li]
                label, values = li.source_label, {c: str(v) for c, v in _row_values(li).items()}
                main.components = [c for c in main.components
                                   if not (c.get("source_row_label") == label
                                           and c.get("value") == values)]
                li.canonical_key = key
                li.confidence.flags.append(f"residual_printed_above:{total.canonical_key}")
                n += 1
    if n:
        ctx.log(f"residual:rows_above_a_bound_total moved={n}")
    return n


#: fix-all S5 (S5-07): the printed total of an income-and-expense face's INCOME block — 'INCOME',
#: 'Total income (I)', 'III Total income (I + II)', 'Total revenues and other income' — its Schedule
#: III number and its bracketed formula aside.
#: The bracketed aside is a formula or a number ('(I)', '(I + II)'), never the other side of the
#: face: Petrobras 2025 (sheet 3) totals its block of operating EXPENSES as 'Income (expenses)'
#: -91,128, and read as an income total it moved exploration costs, impairment losses and other
#: income and expenses onto the income line (review R3).
_INCOME_BLOCK_TOTAL = re.compile(
    r"^\W*(?:total\s+)?(?:incomes?|revenues?(?:\s+and\s+(?:other\s+)?income)?)\W*"
    r"(?:[(（](?![^)）]*(?:expens|cost|loss|charge|支出|费用|費用|损失|損失))[^)）]*[)）]\W*)?$",
    re.IGNORECASE)
#: The line an income row the sweep took for an operating cost goes to.
_OTHER_INCOME_LINE = "is_pl__other_operating_income"
#: The flag on a row placed by `_rows_of_an_income_block`, followed by the block total's caption.
INCOME_BLOCK_FLAG = "residual_printed_in_income_block:"
#: …unless its caption names revenue or sales, which is the revenue the face prints row by row
#: (Asian Paints 2025-26 sheet 232: 'Revenue from Sale of Products', '... of Services', 'Other
#: Operating Revenue' above 'Total Income (I)', which Schedule III adds into revenue from
#: operations). It goes to the face's revenue part, so Sales(Revenues) reads it by its cascade and
#: Other Operating Income keeps the printed 'Other Income' alone. 'Other revenue' and 'Other
#: income and revenues' are other income, as the HK set's own aliases have them.
_REVENUE_ROW = re.compile(r"\b(?:revenues?|sales?|turnover)\b", re.IGNORECASE)
_OTHER_NOT_REVENUE = re.compile(r"^\W*other\s+(?!operating\s+revenues?\b)", re.IGNORECASE)
_FACE_REVENUE_PART = "sub__face_principal_revenue"


def _rows_of_an_income_block(ordered: list, by_section: dict, statement_of, printings, ctx,
                             revenue_key: str | None = None) -> int:
    """fix-all S5 (S5-07) — AN INCOME ROW OF AN INCOME-AND-EXPENSE FACE IS NOT AN OPERATING COST.

    A face that prints its income block and totals it ('INCOME', 'Total income (I)') before its
    expenses heading says by layout that the rows above that total are income. A row of that block
    the sweep put into the income statement's own residual (other operating expenses, spent as a
    cost on a face that prints its costs unsigned) is moved to other operating income — only where
    the block's bound rows and those rows add EXACTLY to the printed total in every column it
    prints. MEASURED on ICTSI 2025 (sheet 96): 'Foreign exchange gain' 25,438,893 and 'Equity in
    net income of joint ventures' 3,358,873, printed above 'INCOME' 3,336,755,466, were charged as
    costs and profit before tax came out 57.6m short; Asian Paints 2025-26 (sheet 232) 'Revenue from
    Sale of Products', '... of Services' and 'Other Operating Revenue' above 'Total Income (I)'."""
    main = by_section.get("is_pl")
    if main is None:
        return 0
    swept_ids = {id(li) for li in main.rows}
    n = 0
    for ti, total in enumerate(ordered):
        if (getattr(total, "printed_in", None) is not PrintedIn.FACE
                or (statement_of(total) or "") != "profit_and_loss"
                or id(total) in swept_ids
                or not _INCOME_BLOCK_TOTAL.match(strip_face_numbering(_label(total)))):
            continue
        own = _row_values(total)
        if not own:
            continue
        page = _page_of_row(total)
        block: list = []
        for prev in reversed(ordered[:ti]):
            pp = _page_of_row(prev)
            if (getattr(prev, "printed_in", None) is not PrintedIn.FACE
                    or statement_of(prev) not in (None, "profit_and_loss")
                    or pp is None or page is None or pp > page or page - pp > 1
                    or (printings and _another_printing(total, prev, printings))):
                break
            if prev.role in (LineRole.SUBTOTAL, LineRole.TOTAL) and _row_values(prev):
                break
            block.append(prev)
        bound = [li for li in block if li.canonical_key
                 and not li.canonical_key.startswith("engine_")
                 and (li.confidence.method or "") not in ("residual", "")]
        swept = [li for li in block if id(li) in swept_ids]
        if not swept or _run_adds_to([_row_values(li) for li in bound + swept], own,
                                     tolerant=True) is None:
            continue
        for li in swept:
            main.rows = [r for r in main.rows if r is not li]
            label, values = li.source_label, {c: str(v) for c, v in _row_values(li).items()}
            main.components = [c for c in main.components
                               if not (c.get("source_row_label") == label
                                       and c.get("value") == values)]
            caption = strip_face_numbering(_label(li))
            li.canonical_key = (revenue_key if revenue_key and _REVENUE_ROW.search(caption)
                                and not _OTHER_NOT_REVENUE.match(caption) else _OTHER_INCOME_LINE)
            li.confidence.flags.append(f"{INCOME_BLOCK_FLAG}{_label(total)[:40]}")
            n += 1
    if n:
        ctx.log(f"residual:rows_of_an_income_block moved={n}")
    return n


#: The tax-charge lines a caption shape binds (``regex_hints``): they are printed between the
#: profit before tax and the profit for the year, never below the profit.
_TAX_CHARGE_LINES = frozenset({"is_pl__current_income_taxes", "is_pl__deferred_income_taxes_nc"})
_PROFIT_FOR_THE_YEAR = frozenset({"is_pl__profit_loss_bef_extraord_items", "is_pl__profit_for_the_year"})


def _release_tax_lines_below_the_profit(ordered: list, cut_of: dict, ctx) -> int:
    """A ROW BOUND TO A TAX-CHARGE LINE BY ITS CAPTION'S SHAPE BUT PRINTED BELOW THE BOUND PROFIT FOR
    THE YEAR is the tax effect of the other comprehensive income, not the profit's tax charge.
    MEASURED on Square Pharmaceuticals 2024-25 (pp110, 158, the company's combined statement): the
    OCI's own 'Deferred Tax (Expense)/Income' 40,624,230 matched the deferred-tax line's shape and
    left the OCI, which then missed it (OCI and tax checks pass -> fail). Such a binding is released
    and the row is placed by the sweep like any other unclaimed row."""
    n = 0
    for li in ordered:
        if (li.canonical_key or "") not in _TAX_CHARGE_LINES:
            continue
        if (li.confidence.method or "") not in ("rule", "regex"):
            continue
        cut = cut_of.get(li.id)
        if cut is None or not (set(cut.after) & _PROFIT_FOR_THE_YEAR):
            continue
        li.confidence.flags.append(f"binding_released:{li.canonical_key} printed below the profit "
                                   "for the year")
        li.canonical_key = None
        li.confidence.method = None
        n += 1
    if n:
        ctx.log(f"residual:tax_line_below_the_profit_released={n}")
    return n


def _sums_of_the_rows_below(ordered: list, is_total=lambda li: False,
                            found: dict | None = None) -> dict:
    """``{parent row id: [part row ids]}``: a face row printed FIRST with its parts directly below
    it — 'Acquisition of property, plant and equipment (423,045)' over 'Additions (413,777)' and
    'Change in prepayments (9,268)' — is, in every column it prints, the sum of a run of two rows or
    more printed directly beneath it on the same page. The mirror of `_sums_of_the_rows_above`; the
    arithmetic is the whole evidence (`_run_adds_to`: a nil dash counts nil, a run of three rows or
    more may be off by the filing's rounding in a column).

    fix-all S4 (S4-02): UP TO TWELVE PARTS. Toyota's 20-F (sheet 167) prints 'Changes in operating
    assets and liabilities, and other (976,558) / (2,815,549)' over eight working-capital rows; the
    window stopped at six, so the heading was swept with its parts and net cash from operating
    activities came out at 4,496,360 against a printed 5,472,920.

    A HEADING PRINTED WITH ITS FIGURE ABOVE TWO PARTS may be one off too: OMV 2025 (sheet 374)
    'Currency translation differences' (1,180) / 510 over (1,196) / 550 and 17 / (40) — exact in
    2024, (1,179) in 2025 — was swept beside both parts. The figure printed first, over the rows it
    breaks down, is the shape's own evidence; the sums-above test keeps three rows for rounding."""
    out: dict = {}
    by_page: dict[int | None, list] = {}
    for li in ordered:
        by_page.setdefault(_page_of_row(li), []).append(li)
    for page, rows in by_page.items():
        if page is None:
            continue
        figures = [_row_values(li) for li in rows]
        for i, own in enumerate(figures):
            # A SUBTOTAL IS NEVER A PARENT HERE, NOR A PART: 'Gross profit' is the sum of the
            # selling expenses and the operating profit printed under it on a face that prints its
            # costs unsigned (Samsung 2025 p8), which is the statement's arithmetic, not a breakdown.
            if not own or not any(v != 0 for v in own.values()) or is_total(rows[i]):
                continue
            for end in range(i + 3, min(len(rows), i + 13) + 1):
                run = figures[i + 1:end]
                if any(not f or not set(f) <= set(own) for f in run) or is_total(rows[end - 1]):
                    break
                how = _run_adds_to(run, own, tolerant=True)
                if how is not None:
                    out[rows[i].id] = [li.id for li in rows[i + 1:end]]
                    if how == "rounding" and found is not None:
                        found[rows[i].id] = len(run)
                    break
    return out


class ResidualStage:
    name = "residual"

    def run(self, doc: DocumentModel, ctx: PipelineContext) -> DocumentModel:
        ontology = getattr(ctx, "ontology", None)
        framework = getattr(ontology, "residual_framework", None) if ontology is not None else None
        # Stage S8: a balance sheet printing its liabilities in brackets is oriented BEFORE the
        # sweep, which otherwise refuses every unbound liability row as contradicting its section
        # (`normalize.orient_liabilities_printed_negative`).
        from app.stages.normalize import (mark_numbered_lists_printed_over_their_total,
                                          orient_deducted_cash_flow_blocks,
                                          orient_liabilities_printed_negative)
        orient_liabilities_printed_negative(doc, ctx)
        # fix-all r3 lane B: and so is a cash flow's block printed unsigned under a deducting
        # heading, by that heading (review R1); the rows of the block printed over its total are
        # marked parts of it for the sweep below (`normalize.ARITHMETIC_PARTS_FLAG`).
        orient_deducted_cash_flow_blocks(doc, ctx)
        # fix-all r4 lane A: and so are the rows of a numbered list printed directly over a total.
        mark_numbered_lists_printed_over_their_total(doc, ctx)
        # fix-all r4 lane B: a printed total checks the total whose parts its block holds.
        rebind_totals_to_the_scope_their_block_covers(doc, ctx)
        if framework is not None and doc.line_items:
            token = _THREE_YEAR_FACES.set(bool(getattr(ctx, "us_10k_filing", False)))
            columns = _PAGE_COLUMNS.set(_page_columns(doc.line_items))
            try:
                return self._sweep(doc, ctx, ontology, framework)
            finally:
                _PAGE_COLUMNS.reset(columns)
                _THREE_YEAR_FACES.reset(token)
        return self._route_by_template(doc, ctx)

    # --- the v2 sweep ------------------------------------------------------------------------
    def _sweep(self, doc: DocumentModel, ctx: PipelineContext, ontology,
               framework) -> DocumentModel:
        terms = _read_terms(framework)
        residuals = _residuals(ontology, terms)
        # ``population: sweep_only`` is what makes this stage the only way in. A residual declaring
        # anything else is not swept — it is populated by whatever that declaration names.
        sweep_only = [r for r in residuals if r.population == "sweep_only" and r.sweepable]
        # ONE SECTION, ONE BUCKET — the clause ``candidate_set`` states as "the residual's SINGLE
        # section_scope value", read from the other end. Two buckets claiming one section is the same
        # contradiction prohibition 5 forbids, arrived at from two concepts instead of one, and
        # ``{r.section: r for r in usable}`` used to settle it by POSITION IN THE RULEBOOK FILE: the
        # later concept won, the earlier one vanished with nothing logged, and re-ordering the
        # ``mappings`` array — which is presentation, not meaning — silently moved a section's rows
        # into a different bucket. Neither bucket sweeps the contested section now, and both say why.
        contested: dict[str, list[_Residual]] = {}
        for r in sweep_only:
            contested.setdefault(r.section, []).append(r)
        for section, claimants in contested.items():
            if len(claimants) < 2:
                continue
            keys = [c.key for c in claimants]
            for c in claimants:
                others = ",".join(k for k in keys if k != c.key)
                c.sweepable = False
                c.conflicts.append(f"section_contested_by:{others}")
        # Recomputed, not filtered in place: a contested bucket must be out of the note sourcing, the
        # cross-section rescue and the reconciliation too, not merely out of the section map.
        usable = [r for r in sweep_only if r.sweepable]
        by_section = {r.section: r for r in usable}
        by_key = {r.key: r for r in usable}
        for r in residuals:
            if r.conflicts:
                ctx.log(f"residual:rulebook_conflict({r.key}):{','.join(r.conflicts)}")
            if r.population != "sweep_only":
                ctx.log(f"residual:not_swept({r.key}):population={r.population}")
            elif not r.sweepable:
                ctx.log(f"residual:not_swept({r.key}):no single section to sweep")
        if not by_section:
            ctx.log("residual:skipped(no sweepable residual concepts)")
            return doc
        if terms.aggregation != "sum_of_components":
            # The only aggregation this stage implements. Saying so is the point: a rulebook asking
            # for something else must not be quietly served sums instead.
            ctx.log(f"residual:unsupported_aggregation({terms.aggregation});"
                    " components are summed")

        # ``sweep.runs``: after every dedicated concept in the section has been resolved. Sweeping
        # before mapping would absorb rows a dedicated concept was never asked about — prohibition
        # 4, and the one mistake that cannot be seen afterwards, since the section still ties.
        if terms.after_dedicated and not (getattr(ctx, "mapping_strategy", "")
                                          or any(li.confidence.method for li in doc.line_items)):
            ctx.log("residual:skipped(sweep runs after dedicated concepts are resolved; "
                    "no mapping has run)")
            return doc

        members = section_members(ontology)
        section_by_key = {m.canonical_key: m.section_scope[0] for m in ontology.mappings
                          if m.section_scope}
        # A LINE ALSO SCOPED TO AN ATTRIBUTION SPLIT IS PLACED THERE, NOT BY ITS FIRST SECTION.
        # Profit for the year is the owners' share: a P&L line (`is_pl` first, so the template's
        # sections are unchanged) whose row is printed in the attribution tail, after the other
        # comprehensive income. As an `is_pl` subtotal it closed the income statement at that row
        # and pulled the rows above it — the total comprehensive income, a banner row — into the
        # P&L's Others; as the previous mapped row it pulled the rows below it there too. For
        # placement it stands where it is printed: in the split, whose rows no bucket absorbs.
        split_scoped = {m.canonical_key: s for m in ontology.mappings
                        for s in list(m.section_scope or ())[1:]
                        if section_token_of_scope(s) in _SPLIT_TOKENS}
        if split_scoped:
            for mem in members.values():
                mem.subtotals = [k for k in mem.subtotals if k not in split_scoped]
                mem.dedicated = [k for k in mem.dedicated if k not in split_scoped]
            section_by_key.update(split_scoped)
        subtotal_of = {k: sec for sec, mem in members.items() for k in mem.subtotals}
        threshold = ctx.settings.extraction.evidence_floor
        captions = _dedicated_captions(ontology, members)
        _, statement_of = _statement_map(doc)

        # Every section a row can be printed INSIDE, with the banner token and statement that place
        # it. Sections with no residual of their own are in here too: eligibility 4 needs to know
        # that a row was printed inside one, which is not the same answer as "no section resolved".
        # The ``*_top_level`` scopes are not sections at all — they hold the statement's own totals,
        # which no row is printed "inside".
        placeable: dict[str, tuple[str | None, str | None]] = {}
        for section, mem in members.items():
            if section.endswith("top_level"):
                continue
            res = by_section.get(section)
            placeable[section] = ((res.token if res else section_token_of_scope(section)),
                                  (res.statement if res else mem.statement))
        placeable_all = dict(placeable)
        # …and with eligibility 4 deleted from the list, the signals walk PAST a section that has no
        # bucket to the nearest one that has — which is what this stage did before it read entry 4.
        if not terms.inside_section_only:
            placeable = {s: v for s, v in placeable.items() if s in by_section}

        # Prohibition 2, "never populated by alias, regex or embedding match": a residual is locked
        # out of the mapper's index by ``alias_matching: disabled``, and a concept that omits that
        # field unlocks the most attractive caption in the rulebook — "Others" fuzzes against almost
        # anything short. A row that arrives already claimed for a residual by one of those matchers
        # is released here, so the only way into a bucket is still the sweep, and the row is offered
        # to the section's dedicated concepts' terms rather than sitting in Others un-itemised.
        # Which bucket each released row matched EXACTLY, so the sweep can tell a printed Others
        # line returning to its own bucket (`REPORTED_OTHER`) from a leftover swept there.
        matched_own: dict = {}
        if "never_matched" in terms.prohibitions:
            residual_keys = {r.key for r in residuals}
            for li in doc.line_items:
                method = li.confidence.method or ""
                if li.canonical_key in residual_keys and method in _MATCHED_METHODS:
                    ctx.log(f"residual:released({li.canonical_key}):"
                            f"{method} match on {li.source_label!r}")
                    if method == "exact":
                        matched_own[li.id] = li.canonical_key
                    li.canonical_key = None
                    li.confidence.method = None
                    li.confidence.flags.append(f"residual_alias_populated:{method}")

        # A statement ends at its closing total ("Cash and cash equivalents at end of year",
        # "Total equity and liabilities"). Whatever is printed below that is narrative — the note on
        # what cash equivalents comprise, a signature block — and it arrives as rows because it
        # carries figures. The rulebook's statement-level totals are the ``*_top_level`` sections.
        statement_totals = {k for sec, mem in members.items() if sec.endswith("top_level")
                            for k in (mem.subtotals + mem.dedicated)}
        closing: dict[str, int] = {}
        for li in doc.line_items:
            if li.canonical_key in statement_totals:
                stmt = statement_of(li) or ""
                closing[stmt] = max(closing.get(stmt, li.ordinal), li.ordinal)
        # A CASH FLOW STATEMENT WHOSE CLOSING CASH BOUND NOTHING still closes on it: the caption
        # says what it is ("AT END OF YEAR", "Cash and cash equivalents at end of year"). Only when
        # no statement total closed it — a bound one is the statement's own word on where it ends.
        # MEASURED on China SCE 2024 (answer-free): 'AT END OF YEAR' 3,932,025 binds nothing, and
        # once a long row in the statement's columns is a row whatever its length, the
        # reconciliation printed beneath it — 'Less: Non-pledged time deposits with original
        # maturity over three months when acquired' (952,500) — was swept into Other financing
        # cash flows, which a closed statement does not allow.
        if "cash_flow" not in closing:
            ends = [li.ordinal for li in doc.line_items
                    if (statement_of(li) or "") == "cash_flow" and _has_value(li)
                    and _CLOSING_CASH.search(_label(li))]
            if ends:
                closing["cash_flow"] = min(ends)
        # A STATEMENT TOTAL IS NOT ALWAYS THE LAST LINE. An HKFRS statement of financial position
        # prints "Total assets" after the assets and only then the liabilities, the net-assets line
        # and the equity (BYD Electronic 2024: 'Total assets 資產總值', then current liabilities).
        # Closing the statement at "Total assets" made every liability and equity row below it
        # "narrative": none was swept, so current liabilities' Others lost 'Trade and bills payables',
        # 'Tax payable' and the rest while the section's own subtotal was still to come. A section
        # whose subtotal is printed below the statement total is still being printed, so the
        # statement ends no earlier than the last subtotal of any of its sections — PRINTED ON ITS
        # OWN PAGES.
        # A section subtotal many pages further on belongs to another printing of the statement
        # (PetroChina prints a CAS balance sheet on p.126 and the IFRS one on p.227), so the run of
        # pages may only continue onto the page that follows.
        if closing:
            section_closers = {k: mem.statement for mem in members.values()
                               for k in mem.subtotals}
            by_ordinal = {li.ordinal: li for li in doc.line_items}
            for stmt in list(closing):
                end_page = _page_of_row(by_ordinal.get(closing[stmt]))
                for li in sorted(doc.line_items, key=lambda r: r.ordinal):
                    if (li.ordinal <= closing[stmt] or (statement_of(li) or "") != stmt
                            or section_closers.get(li.canonical_key or "") != stmt):
                        continue
                    page = _page_of_row(li)
                    if end_page is None or page is None or page > end_page + 1:
                        break
                    closing[stmt], end_page = li.ordinal, page
        # FOR THE CASH FLOW STATEMENT, BELOW THE CLOSING TOTAL MEANS ON ITS PAGE, or on the page the
        # statement runs on to. A mainland filing prints its indirect-method reconciliation (补充资料)
        # as a note long after the face's closing cash, and the run reads it as the cash flow
        # statement: it is a second printing that FEEDS the indirect lines, not narrative. Once
        # 'Cash and cash equivalents at end of the year' closed the cash flow statement (it is
        # `cf_top_level`, as total assets is `bs_top_level`), every unbound supplement row was cut
        # as narrative — 河钢 000709's 投资损失 -649,740,308.49 left the operating cash flow. The
        # balance sheet keeps the unbounded cut: a balance sheet printed a hundred pages on is the
        # other statement set, and its rows must not reopen the first
        # (`test_a_section_subtotal_many_pages_on_is_another_printing`).
        closing_page: dict[str, int | None] = {
            stmt: _page_of_row(next((li for li in doc.line_items if li.ordinal == end), None))
            for stmt, end in closing.items()}

        # …AND, FOR A CASH FLOW, BELOW ITS OWN PRINTING'S CLOSING CASH. `closing` keeps one position
        # per statement — the LAST closing total anywhere — so where a later page prints a second
        # cash flow (the company's own, or a second statement set), the rows printed under the
        # group's closing cash on ITS page were not below anything. MEASURED on Ryanair 2026
        # (p.277): 'Interest income received' 81.0 / 135.9, 'Interest expense paid' (51.0) / (69.7)
        # — a memo under "Included in the cash flows from operating activities…" — and the page
        # footer 'RYANAIR' 277 were swept into Other financing cash flows, and net cash from
        # financing activities and the closing cash came out wrong. A row is below the closing cash
        # printed above it on its own page in its own basis.
        _cf_closers: dict[int, list[tuple[int, set]]] = {}
        for _row in doc.line_items:
            if (_row.canonical_key == "cf_financing__end_of_period_cash_and_cash_equiv"
                    and (statement_of(_row) or "") == "cash_flow"):
                _pg = _page_of_row(_row)
                if _pg is not None:
                    _cf_closers.setdefault(_pg, []).append(
                        (_row.ordinal, {str(getattr(ev.basis, "value", ev.basis))
                                        for ev in (_row.values or {}).values()}))

        _by_ordinal_all = {li.ordinal: li for li in doc.line_items}

        def _below_own_closing_cash(li) -> bool:
            pg = _page_of_row(li)
            if pg is None or pg not in _cf_closers:
                return False
            bases = {str(getattr(ev.basis, "value", ev.basis)) for ev in (li.values or {}).values()}
            return any(o < li.ordinal and (bases & b) for o, b in _cf_closers[pg])

        def _below_closing_total(li, stmt: str | None) -> bool:
            if (stmt or "") == "cash_flow" and _below_own_closing_cash(li):
                return True
            end = closing.get(stmt or "")
            if end is None or li.ordinal <= end:
                return False
            if (stmt or "") not in _CLOSES_ON_ITS_OWN_PRINTING:
                return True
            end_page, page = closing_page.get(stmt or ""), _page_of_row(li)
            # INTEGRATION (D's TCI part x the residual): the income statement's closing total
            # (now the bound total comprehensive income) cuts the rows of ITS OWN printing, not the
            # statement of changes in equity printed after it, whose retained-profits movements
            # the rulebook reads in the profit-and-loss statement.
            if (stmt or "") == "profit_and_loss" and printings:
                end_row = _by_ordinal_all.get(closing.get(stmt or ""))
                if end_row is not None and _another_printing(end_row, li, printings):
                    return False
            return end_page is None or page is None or page <= end_page + 1

        ordered = sorted(doc.line_items, key=lambda li: li.ordinal)
        # The position at which each section's CLOSING subtotal is printed. A banner naming a
        # section that has already closed above this row is spent — see `_section_of_row`.
        #
        # THE CLOSING SUBTOTAL, NOT ANY ROLLUP INSIDE THE SECTION. `subtotal_of` is every concept
        # the rulebook marks `unit_of_account: subtotal`, and most of those roll up their OWN
        # components in the middle of a section rather than ending it: `bs_ca__inventories`,
        # `bs_ca__net_trade_receivables`, `bs_nca__gross_fixed_assets`, the P&L's nine
        # intermediate margins. Taking the first of them closed the section at its first rollup.
        #
        # MEASURED ON 佳明集團 2025/26, whose balance sheet prints no "Total current assets" at
        # all. "Inventories of properties" is the third current asset printed and maps to
        # `bs_ca__inventories`, so current assets was recorded as closing there — and every row
        # below it, "Current tax assets" and a derivative among them, had its own CURRENT ASSETS
        # banner discarded as spent. Signal 2 then answered with the first section subtotal
        # anywhere below, three sections away: the two rows were swept into the EQUITY residual.
        #
        # `services.rollups.section_members` already sorts a section's subtotals by ascending
        # `match_priority` so that "the section's CLOSING subtotal is last" — its own words. This
        # reads that order instead of flattening it away.
        closes_of = {mem.subtotals[-1]: section for section, mem in members.items()
                     if mem.subtotals}
        closed_at: dict[str, int] = {}
        # …AND IT CLOSES FOR THE BASIS IT IS PRINTED IN. A filing that prints its separate and its
        # consolidated statements (Lucky Cement 2026: the company's balance sheet, then the
        # group's) closes 'Current assets' in the first; that spent the group's CURRENT ASSETS
        # banner too, and its stores, stock-in-trade and short-term investments (338,298,606) were
        # swept into the group's non-current assets. Every closing position is kept with its bases.
        closed_bases: dict[str, list[tuple[int, frozenset]]] = {}
        for position, row in enumerate(ordered):
            section = closes_of.get(row.canonical_key or "")
            if section is not None and section not in closed_at:
                closed_at[section] = position
            if section is not None:
                closed_bases.setdefault(section, []).append((position, _bases_of(row)))
        # The balance-sheet rows past their own section's total, before any grand total — see
        # `_section_of_row`.
        past_total = _rows_past_their_total(doc)
        per_share = (_per_share_rows(ordered) | _registered_capital_rows(ordered)
                     if _PER_SHARE_PHRASE in terms.exclusions else set())
        broken_down = (_broken_down_rows(ordered) if _OF_WHICH_PHRASE in terms.exclusions
                       else set())

        # lane C2 — WHERE A ROW WAS PRINTED decides more than its banner. `printings` tells one
        # printed statement from the next (a page titled for another statement); `closed_above`
        # holds, per row, the sections whose own closing total is printed above it in the same
        # printing; `cut_of` the position cut it is printed under (`position_cuts`).
        printings = _printings(doc)
        siblings = _sibling_sections(ctx, closes_of)
        closers = {**_section_totals(ctx, members), **closes_of}
        closed_above = self._closed_above(ordered, closers, statement_of, printings or {})
        cuts = _read_cuts(framework)
        cut_of = _cut_of_rows(ordered, cuts, statement_of, printings or {})
        # fix-all r4 review CR1: the leftover lines inside this set's profit (the template's reach
        # of the lines it names for its profit roles), where a printed result is never a part.
        from app.stages.normalize import sign_keys
        reach = _template_reach(ctx)
        profit_parts = (frozenset().union(*(reach(k) for k in (*sign_keys(ctx, "profit_before_tax"),
                                                                *sign_keys(ctx, "profit_for_the_year"))))
                        if reach is not None else frozenset())
        spent_banners = _banners_closed_by_an_unbound_total(
            ordered, statement_of, printings or {},
            closable=frozenset(tok for sec, (tok, _st) in placeable_all.items()
                               if sec in by_section and tok))
        _release_tax_lines_below_the_profit(ordered, cut_of, ctx)
        # A bound line is moved to a cut's line only by a cut of a section with a leftover of its
        # own (the HK operating profit): a cut of a section with none moves unclaimed rows only.
        _income_lines_below_the_operating_profit(
            ordered, cut_of, [c for c in cuts if c.section in by_section], ctx)
        cut_res: dict[str, _Residual] = {}
        for cut in cuts:
            main = by_section.get(cut.section)
            concept = next((m for m in ontology.mappings if m.canonical_key == cut.residual), None)
            if not cut.residual or cut.residual in cut_res:
                continue
            if concept is None:
                ctx.log(f"residual:position_cut_ignored({cut.section}:{cut.residual}): "
                        "no such concept")
                continue
            if main is None:
                # fix-all r3 lane E — A CUT OF A SECTION WITH NO LEFTOVER OF ITS OWN. An Ind AS face
                # prints its profits after the expense total, in a part of the statement with no
                # others line (`is_pl`), and the rows between two of its profits are the line the
                # cut names: 'Finance income (6.57)' among the charges below EBITDA (Laurus Labs
                # 2025-26, sheet 137) is an expense, the rows under an 'Exceptional items' heading
                # below the profit before exceptional items (HCLTech 2025-26, sheet 299) are the
                # exceptional items. Swept under the framework's terms, the section's sign and the
                # cut line's own exclusions.
                if cut.section not in placeable_all:
                    ctx.log(f"residual:position_cut_ignored({cut.section}:{cut.residual}): "
                            "no such section")
                    continue
                cut_res[cut.residual] = _Residual(
                    key=cut.residual, section=cut.section,
                    token=placeable_all[cut.section][0], statement=placeable_all[cut.section][1],
                    itemise=terms.itemise_required, section_sign=_section_sign(ontology, cut.section),
                    exclude_patterns=tuple(concept.exclude_hints or []))
                continue
            # The cut's bucket is swept under its section's terms: the same vetoes (no subtotal of
            # the section is swept below the cut either) and the same sign expectation.
            cut_res[cut.residual] = _Residual(
                key=cut.residual, section=cut.section, token=main.token, statement=main.statement,
                itemise=main.itemise, section_sign=main.section_sign,
                never_keys=dict(main.never_keys), never_prose=main.never_prose,
                exclude_patterns=main.exclude_patterns)
        totals_keys = set(subtotal_of) | statement_totals

        def _is_total(li) -> bool:
            return (li.role in (LineRole.SUBTOTAL, LineRole.TOTAL)
                    or (li.canonical_key or "") in totals_keys
                    or _reads_as_total(li.source_label or "") is not None)

        face_rows = [li for li in ordered if getattr(li, "printed_in", None) is PrintedIn.FACE]
        rounded: dict = {}
        parts_below = (_sums_of_the_rows_below(face_rows, _is_total, found=rounded)
                       if "section subtotal" in terms.exclusions else {})
        part_of = {pid: parent for parent, kids in parts_below.items() for pid in kids}
        # A run of rows a subtotal adds stops at a section's bound total (`_sums_of_the_rows_above`);
        # the parts of a heading printed above them are inside the heading's figure (fix-all S4).
        sums_above = (_sums_of_the_rows_above(
            face_rows, stops=lambda r: (r.canonical_key or "") in closers,
            skip=frozenset(part_of), found=rounded)
            if "section subtotal" in terms.exclusions else set())
        by_id = {li.id: li for li in ordered}
        for rid, n in rounded.items():
            if rid in by_id:
                ctx.log(f"residual:subtotal_within_rounding({_label(by_id[rid])[:60]!r}, parts={n})")
        # The printed parts of a row a concept claimed as a LINE (`_parts_of_a_claimed_line`): a
        # template line, or a bound subtotal that does not close its section (fix-all S4).
        line_roles = _template_roles(ctx)
        sums_of_lines = _sums_of_lines(ctx)
        parts_of_claimed = (_parts_of_a_claimed_line(
            face_rows,
            claimed_line=lambda r: bool(r.canonical_key)
            and (r.confidence.method or "") != "residual"
            and not r.canonical_key.startswith("engine_")
            and r.canonical_key not in statement_totals and r.canonical_key not in closers
            and (r.canonical_key in sums_of_lines
                 or (r.canonical_key not in totals_keys
                     and line_roles.get(r.canonical_key) not in ("subtotal", "total", "header"))),
            stops=lambda r: ((r.canonical_key or "") in closers or _is_total(r)
                             or r.id in sums_above or r.id in parts_below))
            if _OF_WHICH_PHRASE in terms.exclusions else set())

        numbered = _numbered_blocks(ordered, closes_of, section_by_key, statement_of,
                                    printings or {})
        total_first = _total_first_sections(ordered, closes_of, statement_of, printings or {})
        profit_figures = [_row_values(r) for r in ordered
                          if (r.canonical_key or "") in _PROFIT_FOR_THE_YEAR
                          and (r.confidence.method or "") not in ("residual", "")]
        swept = ineligible = unresolved = 0
        for idx, li in enumerate(ordered):
            if terms.require_unclaimed and li.canonical_key:
                continue
            if terms.require_value and not _has_value(li):
                continue
            if any(str(f).startswith(SET_NOT_READ_FLAG) for f in li.confidence.flags):
                # Printed in the statement set the template does not read
                # (`face_context.unread_set_pages`): no section of THIS statement holds it.
                ineligible += 1
                li.confidence.flags.append("residual_ineligible:another statement set")
                continue
            if _is_matrix_row(li):
                ineligible += 1
                li.confidence.flags.append("residual_ineligible:matrix column row")
                continue
            if ("prints_the_sum_of_two_section_totals" in li.confidence.flags
                    and _reads_as_total(li.source_label or "") is None):
                # `map_ontology.balance_sheet_sections_by_position`: total liabilities by another
                # caption ('Current and non-current liabilities', Petrobras 2025 p.3) — no row of a
                # section, and swept it put 805,802 into equity. A caption that reads as a total
                # is refused below, under the reason that names it.
                ineligible += 1
                li.confidence.flags.append("residual_ineligible:sum of two section totals")
                continue
            if ("section_from_its_printed_total:Other comprehensive income" in li.confidence.flags
                    and _reads_as_total(li.source_label or "") is not None
                    and not _discontinued_part(idx, ordered, closers)):
                # A SUBTOTAL INSIDE A SEPARATE STATEMENT OF COMPREHENSIVE INCOME
                # (`map_ontology.separate_oci_statement_rows`). The caption-total refusal below is
                # for the balance sheet and the cash flow only, so once these rows are read in the
                # OCI section their block totals were swept beside the items they total. MEASURED on
                # OMV 2025 (p.374): 'Total of items that may be reclassified' (1,187) / 511, 'Total
                # of items that will not be reclassified' 83 / (7) and 'Total income taxes relating
                # to components of other comprehensive income' were added to the items, and Total
                # Other Comprehensive Income came out at (3,402) against (1,099) printed.
                ineligible += 1
                li.confidence.flags.append("residual_ineligible:total caption in the OCI statement")
                continue
            if _years_as_figures(li):
                # A COLUMN-HEADING LINE READ AS FIGURES ("(EUR millions) Notes 2025 2024", LVMH 2025
                # p.342) carries the column years, not money. Once the statement's activity totals
                # bind, the sweep's next-subtotal signal placed it in the operating section and
                # added 2,025 / 2,024 to net cash from operating activities.
                ineligible += 1
                li.confidence.flags.append("residual_ineligible:column years read as figures")
                continue
            stmt = statement_of(li)
            in_block = numbered.get(li.id)
            lifted: frozenset = frozenset()
            if in_block is not None and in_block[1] in ("leaf", "minority"):
                # A leaf of a proven numbered block (`_numbered_blocks`) is a part whatever its
                # enumeration, its breakdown parent or its caption's length say.
                # Kaishan 2024 (sheet 123) prints the block's last leaf as '7.其他' 66,587,011.81,
                # which the note-reference test took for a bare note number and a caption.
                lifted = frozenset({"sub-enumerated component", "narrative row", _OF_WHICH_PHRASE,
                                    "note-reference-only row"}
                                   | ({_ATTRIBUTION_PHRASE} if in_block[1] == "minority"
                                      else frozenset()))
            if ARITHMETIC_PARTS_FLAG in li.confidence.flags:
                # fix-all r3 lane B — A ROW OF THE BLOCK PRINTED OVER ITS TOTAL is a part of that
                # total (`normalize.orient_deducted_cash_flow_blocks`, review R1: by the layout)
                # whatever its enumeration: Mukand 2024-25 (sheet 122) numbers every cash-flow row
                # '(1) Sale of Fixed Assets', '(1) Acquisition of Fixed Assets', which the mainland
                # sub-enumeration test refused, and the HK investing total came to 0.35.
                lifted = lifted | {"sub-enumerated component"}
            if li.id in matched_own:
                # A PRINTED 'OTHERS' LINE RETURNING TO ITS OWN BUCKET (an exact match on the
                # residual's caption, released above) is that line, whatever list label it is
                # printed with. Mukand 2024-25 (standalone, sheet 119) numbers its Schedule III
                # lines '(5) Other Non-Current Assets' 39.39 and '(3) Other Current Assets' 114.52;
                # the bracketed number read as a CAS sub-enumeration, both were refused, and the
                # assets' totals (formulas) came out 39.39 and 114.52 short.
                lifted = lifted | {"sub-enumerated component"}
            # Membership of a per-share BLOCK is tested at the per-share position in the ordering,
            # not after every other phrase: a bare "基本" is two characters, so the
            # note-reference-only catch-all matches it too, and a per-share row sent to review as an
            # unreadable caption tells the analyst to go and read a caption that was perfectly clear.
            # It is the same exclusion either way, so this only decides which reason is reported.
            reason = next((phrase for phrase, test in _EXCLUSIONS
                           if phrase in terms.exclusions and phrase not in lifted
                           and not (phrase == _ATTRIBUTION_PHRASE
                                    and ((stmt or "") in _ATTRIBUTION_STATEMENTS_EXEMPT
                                         or ((stmt or "") == "balance_sheet"
                                             and _EQUITY_ATTRIBUTABLE.match(_label(li)))))
                           and (test(li)
                                or (phrase == _PER_SHARE_PHRASE and li.id in per_share)
                                or (phrase == _OF_WHICH_PHRASE and li.id in broken_down))),
                          None)
            if reason is None and in_block is not None and in_block[1] == "heading":
                reason = "section subtotal"
            if reason is None and li.id in sums_above and not lifted:
                reason = "section subtotal"
            # lane C2 — A PARENT PRINTED ABOVE ITS PARTS (`_sums_of_the_rows_below`): the parent
            # is refused as the subtotal it is, and where a concept CLAIMED the parent, its parts
            # are the breakdown of a row the section already counts.
            if reason is None and li.id in parts_below:
                reason = "section subtotal"
            if (reason is None and li.id in part_of and not lifted
                    and (by_id.get(part_of[li.id]) is not None
                         and by_id[part_of[li.id]].canonical_key)):
                reason = _OF_WHICH_PHRASE if _OF_WHICH_PHRASE in terms.exclusions else None
            if reason is None and li.id in parts_of_claimed and not lifted:
                reason = _OF_WHICH_PHRASE
            if reason is None and "narrative row" in terms.exclusions and not lifted:
                if _below_closing_total(li, stmt):
                    reason = "narrative row"
            if reason is not None:
                # Not swept and not silent: the rulebook's ``unbound_row_policy`` says an
                # ineligible row is still emitted for review rather than dropped into a bucket.
                ineligible += 1
                li.confidence.flags.append(f"residual_ineligible:{reason}")
                continue

            attribution_section = None
            if _ATTRIBUTION_LINE.search(li.source_label or ""):
                attribution_section = self._section_of_row(
                    idx, ordered, li, placeable_all, section_by_key,
                    subtotal_of, stmt, statement_of, closed_at, past_total, closed_bases)

            if in_block is None and li.id in total_first and total_first[li.id] in placeable:
                in_block = (total_first[li.id], "placed")
            if (in_block is None and (stmt or "") == "balance_sheet"
                    and _EQUITY_ATTRIBUTABLE.match(_label(li))):
                # The owners' equity is printed in the equity section, whichever total follows it.
                equity = [s for s, (tok, st) in placeable.items()
                          if tok == "equity" and st in (None, "balance_sheet")]
                if len(equity) == 1:
                    in_block = (equity[0], "leaf")
            section = (in_block[0] if in_block is not None else
                       self._section_of_row(idx, ordered, li, placeable, section_by_key,
                                            subtotal_of, stmt, statement_of, closed_at, past_total,
                                            closed_bases,
                                            printings=printings, closed_above=closed_above,
                                            siblings=siblings,
                                            spent_banners=spent_banners.get(li.id)))
            target = by_section.get(section or "")
            own = by_key.get(matched_own.get(li.id) or "")
            if (own is not None and target is not own
                    and (not own.statement or not stmt or own.statement == stmt)):
                # fix-all r3 lane E — A PRINTED 'OTHERS' LINE IS ITS OWN LINE WHEREVER THE POSITION
                # SIGNALS PLACE IT. Its caption matched the bucket exactly, inside the bucket's
                # sections (the mapper's gate), and that is stronger evidence than the walk to the
                # next bound subtotal. Chemplast Sanmar 2024-25 (consolidated, sheet 220) glues the
                # 'Expenses' heading onto 'Total Income', so no income total is bound: 'Other
                # income' 47.05 walked down to 'Total expenses', was refused there by other
                # expenses' own exclusions, and total income lost it.
                li.confidence.flags.append(f"residual_returned_to_its_own_line:{own.key}")
                target, section = own, own.section
            # INTEGRATION: A RETAINED-PROFITS MOVEMENT THAT RESTATES THE YEAR'S PROFIT is not an
            # other adjustment: the line's formula already adds the profit for the year.
            if (target is not None and getattr(target, "key", "") == "is_retained__other_adj_to_retained_profits"):
                from app.services.row_reconstruct import _RESTATED_BOTTOM_LINE as _RBL
                from app.services.mapping import normalize_label as _nl
                if _RBL.match(_nl(li.source_label or "")) or re.match(r"^(?:total\s+)?comprehensive\s+(?:income|loss|expense)", _nl(li.source_label or "")):
                    ineligible += 1
                    li.confidence.flags.append("residual_ineligible:restates the profit for the year")
                    continue
            # lane C2 — A ROW PRINTED BELOW ITS SECTION'S POSITION CUT (`position_cuts`): an
            # income-statement row printed after the bound operating profit is not an operating
            # item, whatever its caption; after the bound profit before tax it is part of the tax
            # charge, which no residual holds.
            cut = cut_of.get(li.id)
            if (cut is not None and target is None and section == cut.section
                    and cut.section not in by_section):
                # The cut of a section with no leftover of its own (see `cut_res` above).
                if cut.residual in cut_res:
                    target = cut_res[cut.residual]
                    li.confidence.flags.append(f"residual_printed_below:{cut.after[0]}")
                else:
                    ineligible += 1
                    li.confidence.flags.append(
                        f"residual_ineligible:printed below {cut.after[0]}"
                        + (f" ({cut.reason})" if cut.reason else ""))
                    continue
            elif (cut is not None and target is not None and section == cut.section
                    and target is by_section.get(cut.section)):
                if cut.residual in cut_res:
                    target = cut_res[cut.residual]
                    li.confidence.flags.append(f"residual_printed_below:{cut.after[0]}")
                else:
                    ineligible += 1
                    li.confidence.flags.append(
                        f"residual_ineligible:printed below {cut.after[0]}"
                        + (f" ({cut.reason})" if cut.reason else ""))
                    continue
            if target is not None and target.statement and stmt and target.statement != stmt:
                target = None
            if (target is None and section and section not in by_section
                    and terms.inside_section_only):
                # Eligibility 4: the row WAS printed inside a section — one that has no residual of
                # its own. Walking on to the nearest section that does have one is the cross-section
                # rescue the list forbids under another name, and it is how a row printed under
                # "Profit attributable to owners of the parent" ends up inside the tax charge.
                ineligible += 1
                li.confidence.flags.append(
                    f"residual_ineligible:printed in another section({section})")
                continue
            if (target is None and section and section not in by_section
                    and _ATTRIBUTION_LINE.search(li.source_label or "")):
                # Attribution lines are statement-tail decompositions, not operating buckets.
                # If their own section has no residual bucket, they stay unresolved for review.
                ineligible += 1
                li.confidence.flags.append(
                    f"residual_ineligible:attribution section({section})")
                continue
            if (target is None and attribution_section
                    and attribution_section not in by_section):
                ineligible += 1
                li.confidence.flags.append(
                    f"residual_ineligible:attribution section({attribution_section})")
                continue
            if target is None:
                # ``cross_section: false`` — no rescue, however similar the wording. A residual
                # whose own policy sets it true may claim a row from elsewhere in its statement.
                rescue = [r for r in usable if r.cross_section
                          and (not stmt or r.statement == stmt)]
                target = rescue[0] if len(rescue) == 1 else None
            if target is None:
                # lane C2 — A ROW PLACED NOWHERE THAT READS AS A TOTAL SAYS SO: once a row printed
                # after its section's closing total is placed nowhere (`_closed_above`), the
                # caption test after placement is never reached for 'Net (decrease)/increase in
                # cash' printed after the financing total, and a reviewer should read the caption's
                # reason, not "no section".
                late_total = (_reads_as_total(li.source_label or "")
                              if ("section subtotal" in terms.exclusions
                                  and (stmt or "") in _TOTAL_CAPTION_STATEMENTS
                                  and not _opens_its_statement(idx, ordered, li, stmt,
                                                               statement_of))
                              else None)
                if late_total is not None:
                    ineligible += 1
                    li.confidence.flags.append(
                        f"residual_ineligible:total caption({late_total[:60]})")
                    continue
                unresolved += 1
                li.confidence.flags.append("residual_section_unresolved")
                continue

            veto = _vetoed_by_never_sweep(target, li.source_label or "")
            if veto is not None and _discontinued_part(idx, ordered, closers):
                li.confidence.flags.append(f"residual_discontinued_part:{veto}")
                veto = None
            opens_statement = False
            if (veto is not None and veto.startswith("exclude_hints:")
                    and _opens_its_statement(idx, ordered, li, stmt, statement_of)):
                # A TOTAL'S CAPTION THAT OPENS ITS STATEMENT TOTALS NOTHING PRINTED ABOVE IT — see
                # `_opens_its_statement`. It is swept as the component it is on this face.
                li.confidence.flags.append(f"{OPENS_ITS_STATEMENT_FLAG}:{veto}")
                veto = None
                opens_statement = True
            if veto is not None:
                ineligible += 1
                li.confidence.flags.append(f"residual_never_sweep:{veto}")
                continue

            # The profit a separate OCI statement opens on is refused even where it opens the
            # statement (`_OCI_OPENING_PROFIT`): that is where it is printed.
            if (target.token == "other_comprehensive_income"
                    and any(_OCI_OPENING_PROFIT.search(t)
                            for seg in label_segments(li.source_label or "")
                            for t in (seg, to_simplified(seg)) if t)):
                ineligible += 1
                li.confidence.flags.append(
                    "residual_ineligible:profit for the year carried into the OCI statement")
                continue
            # fix-all S5 (S5-06): …AND SO IS A ROW OF THE OCI SECTION WHOSE FIGURES ARE THE BOUND
            # PROFIT FOR THE YEAR, in every column it prints (same basis and period), whatever its
            # caption. Grupo Bimbo 2025 (sheet 13) opens its statement of comprehensive income with
            # 'Consolidated net profit $' 12,946 / 14,043, the profit bound on sheet 12; swept into
            # Other Equity & Reserves Adj it made total OCI 1,901 / 27,857 against -11,045 / 13,814.
            if target.token == "other_comprehensive_income":
                own = _row_values(li)
                if own and any(v != 0 for v in own.values()) and any(
                        all(p.get(c) == v for c, v in own.items()) for p in profit_figures):
                    ineligible += 1
                    li.confidence.flags.append(
                        "residual_ineligible:profit for the year carried into the OCI statement")
                    continue
            discontinued = _discontinued_part(idx, ordered, closers)
            if ("section subtotal" in terms.exclusions and not discontinued
                    and target.token == "other_comprehensive_income" and not opens_statement):
                oci_total = next((t for seg in label_segments(li.source_label or "")
                                  for t in (seg, to_simplified(seg))
                                  if t and _OCI_SUBTOTAL_CAPTION.search(t)), None)
                if oci_total is not None and _oci_block_name_is_an_item(li, ordered):
                    li.confidence.flags.append(OCI_BLOCK_NAME_AS_ITEM_FLAG)
                    oci_total = None
                if oci_total is not None:
                    ineligible += 1
                    li.confidence.flags.append(
                        f"residual_ineligible:total caption({oci_total[:60]})")
                    continue

            if ("section subtotal" in terms.exclusions and not discontinued and not opens_statement
                    and (target.statement or stmt) == "profit_and_loss"
                    and target.token != "other_comprehensive_income"
                    # Only a leftover inside the profit: a retained-profits roll-forward takes the
                    # year's profit and its other comprehensive income as parts (the HK set's other
                    # adjustments to retained profits, Phoenix Beverages 2025 'Other comprehensive
                    # income/(loss) for the year' 72,569).
                    and target.key in profit_parts):
                result = _reads_as_a_printed_result(li.source_label or "")
                if result is not None:
                    ineligible += 1
                    li.confidence.flags.append(f"residual_ineligible:printed result({result[:60]})")
                    continue

            if ("section subtotal" in terms.exclusions
                    and (target.statement or stmt) in _TOTAL_CAPTION_STATEMENTS):
                total_caption = _reads_as_total(li.source_label or "")
                # lane C2: the same exemption the rulebook's own vetoes get — a total caption that
                # OPENS its statement totals nothing printed above it (CLP 2025 p187: 'Net cash
                # inflow from operations' 26,258 is the first figure of its cash flow, the
                # reconciliation is in a note).
                if (total_caption is not None and not opens_statement
                        and _opens_its_statement(idx, ordered, li, stmt, statement_of)):
                    li.confidence.flags.append(f"{OPENS_ITS_STATEMENT_FLAG}:total caption")
                    total_caption = None
                if total_caption is not None and discontinued:
                    li.confidence.flags.append("residual_discontinued_part:total caption")
                    total_caption = None
                if total_caption is not None and not opens_statement:
                    # Eligibility 3 read off the CAPTION — see `_TOTAL_CAPTION`. After the
                    # residual's own `never_sweep`, so a veto the rulebook names is still the one
                    # reported; this catches every total it does not name.
                    ineligible += 1
                    li.confidence.flags.append(
                        f"residual_ineligible:total caption({total_caption[:60]})")
                    continue

            wrong_way = (_sign_contradicts_section(target, li) if terms.sign_must_agree else None)
            if wrong_way is not None:
                # Review trigger 5 — "residual sign is opposite to the section's sign_convention" —
                # applied to the ROW before it is absorbed rather than to the bucket's total after.
                #
                # Measured on a real HKEX filing: a stale banner put cost of sales in the INCOME
                # section, whose sign_convention is positive_expected, and an 814,645 COST swept into
                # "Other income items". Total income came out at 32,097 against revenue of 868,375
                # and every total below it inherited the error. Checking the finished bucket cannot
                # prevent that — by then the figure is in the statement, and the trigger fires on a
                # number the analyst is already reading.
                #
                # A row whose sign contradicts the section it would be swept into is evidence that
                # the SECTION is wrong, not that the amount is. So it goes to review with its own
                # reason, which is the outcome the framework prefers everywhere else: no figure is
                # better than a plausible wrong one.
                ineligible += 1
                li.confidence.flags.append(f"residual_sign_contradicts_section:{wrong_way}")
                continue

            # Prohibition 4: this caption IS a dedicated concept of the section, so the concept
            # would have claimed the row had it been asked. Absorbing it instead leaves the section
            # tying while a named figure is filed as unexplained remainder.
            # …UNLESS THE MAPPER ALREADY TESTED IT and refused the concept by where the row is
            # printed (`MapOntologyStage._non_operating_above_the_operating_profit`): the caption
            # is that concept's, and the row is still not that concept's money.
            untested = (_untested_dedicated(captions, target.section, li.source_label or "")
                        if "never_untested" in terms.prohibitions
                        and not any(f.startswith(_REFUSED_BY_POSITION)
                                    for f in li.confidence.flags) else None)
            if untested is not None:
                ineligible += 1
                li.confidence.flags.append(f"residual_dedicated_not_tested:{untested}")
                ctx.log(f"residual:not_absorbed({target.key}):{li.source_label!r} is "
                        f"{untested}'s own caption")
                continue

            own_score = li.confidence.mapping
            self._claim(li, target)
            reported_other = matched_own.get(li.id) == target.key
            if reported_other:
                li.confidence.flags.append(REPORTED_OTHER)
                # fix-all r4 review CR3 — A PRINTED ROW RETURNING TO ITS OWN LINE KEEPS ITS
                # CAPTION'S SCORE. It was released only because a leftover line is filled by the
                # sweep (prohibition 2); its caption is the line's own, exactly, so it is not a
                # routed row in doubt. ICON's 'Other income' and 'Other expenses' (Asian Paints,
                # Chemplast, HUL, IndiGo) went from exact 1.0 to 0.5 and into review once their
                # lines sweep the P&L's leftovers.
                if own_score is not None:
                    li.confidence.mapping = max(li.confidence.mapping or 0.0, own_score)
            if target.itemise:
                target.components.append(
                    {**_component(terms, ontology, doc, li, target, where="face",
                                  threshold=threshold),
                     **({REPORTED_OTHER: True} if reported_other else {})})
            if normalize_label(li.source_label or "") in {normalize_label(c)
                                                          for c in terms.literal_others}:
                # A row captioned "Others" is one unmapped face row and nothing more: no privileged
                # treatment, no dedicated concept, and its own label kept.
                li.confidence.flags.append("residual_literal_others_caption")
            swept += 1

        _rows_above_a_bound_total(ordered, cuts, by_section, statement_of, printings or {}, ctx)
        _rows_of_an_income_block(ordered, by_section, statement_of, printings or {}, ctx,
                                 revenue_key=(_FACE_REVENUE_PART
                                              if _FACE_REVENUE_PART in section_by_key else None))
        for res in cut_res.values():
            if res.rows:
                ctx.log(f"residual:itemised_below_cut({res.key}) components={len(res.components)} "
                        f"rows={len(res.rows)}")
        swept += self._sweep_notes(doc, ctx, ontology, terms, usable, section_by_key, threshold,
                                   captions)
        self._audit_prohibitions(ctx, terms, usable, doc)
        self._reconcile(doc, ctx, ontology, terms, usable, members)
        _itemise_rows_below_the_cuts(ctx, cut_res)

        ctx.log(f"residual:swept={swept} ineligible={ineligible} section_unresolved={unresolved} "
                f"unmapped_remaining={sum(1 for li in doc.line_items if not li.canonical_key)}")
        return doc

    @staticmethod
    def _claim(li: LineItem, res: _Residual) -> None:
        li.canonical_key = res.key
        li.confidence.mapping = min(li.confidence.mapping or 0.5, 0.5)
        li.confidence.method = "residual"
        li.confidence.flags.append(f"alloc:{FALLBACK_ALLOC}")
        # Routed, not identified — it stays visible in review so an analyst can promote it
        # to a specific concept (or add an alias) rather than accept the bucket.
        li.confidence.flags.append("residual_combined")
        res.rows.append(li)

    @staticmethod
    def _section_of_row(idx: int, ordered: list, li, placeable: dict, section_by_key: dict,
                        subtotal_of: dict, statement: str | None, statement_of,
                        closed_at: dict[str, int],
                        past_total: frozenset[int] = frozenset(),
                        closed_bases: dict[str, list[tuple[int, frozenset]]] | None = None,
                        printings: dict[int, str] | None = None,
                        closed_above: dict | None = None,
                        siblings: dict | None = None,
                        spent_banners: frozenset | None = None) -> str | None:
        """The rulebook section a row was printed inside, by the three signals in the docstring.

        ``placeable`` is every section a row can be printed inside — including the ones with no
        residual — because the question here is where the row WAS printed, not which bucket would
        accept it. Answering with the nearest section that happens to have a bucket is what
        eligibility 4 forbids, and the caller is the one that applies it.

        Every signal stops at the statement boundary. A row at the foot of the balance sheet must
        not be placed by the income statement's first subtotal: the structure of a different
        statement says nothing about where this row was printed.

        A BANNER THE STATEMENT HAS ALREADY CLOSED is not used, and ``closed_at`` is what says so.
        ``section_hint`` is STICKY — ``row_reconstruct`` carries the last recognised heading down the
        page until another replaces it — so a filing whose next heading is not recognised (printed
        with a figure on the same line, or as a running header on a continuation page) leaves every
        row below it wearing the previous section's banner. Signal 1 then answered with a section the
        row is demonstrably not in, and did it FIRST, so the accounting structure that contradicted it
        was never consulted: measured on a real HKEX filing, current assets swept into the
        non-current-asset bucket under a stale "NON-CURRENT ASSETS" banner.

        A section's own subtotal is the end of it. Once ``Total non-current assets`` is above this
        row, no banner can put the row back inside that section, and the structure below decides.

        A ROW PAST ITS OWN SECTION'S TOTAL STOPS AT THE NEXT BANNER. A balance-sheet row read under
        a banner whose section closed at its OWN total above it, with no grand total since
        (``past_total``, `face_context.banners_past_their_total`), is in the section printed after
        that one — and a row printed above a section's banner is not inside it. So its walk down
        stops at a recognised banner of a different section read afresh below it, and the structure
        above decides. MEASURED on a 10-K layout that prints no "Total liabilities": 'Long-term
        finance lease obligations' and 'Deferred income taxes and other', under the "Current
        liabilities" banner carried past "Total current liabilities", were placed by the next
        subtotal below them — "Total shareholders' equity", printed after an "Equity:" banner — and
        swept into the equity leftover. Any other row walks down as before, across banners: a row
        after a GRAND total is past the side it was carried from (PetroChina's CAS sheet prints
        "Total liabilities" and then its equity rows under the carried non-current banner, the
        equity heading glued to the first caption and only "Equity attributable to equity holders"
        read as a banner, above the equity subtotal they are part of), and a row read under no
        recognised banner — an income statement's, a continuation page's — has no structure but
        the subtotal its section runs up to.
        """
        # fix-all S5 (S5-03): THE SECTION CAPTION MAPPING READ THE ROW IN (`mapping.section_of_row`:
        # the section in force, then the banner). Press Metal 2025 (sheet 312) prints its two 'Loans
        # and borrowings' rows under no liabilities banner the reader kept; the position pass read
        # them in non-current and current liabilities by the totals that close their blocks, and
        # the sweep, reading the bare banner, put 3,103,670 / 1,013,982 into equity's Other Reserves.
        token = section_of_row(li)
        # fix-all r4 lane B: a banner the printing closed with a total no line binds
        # (`_banners_closed_by_an_unbound_total`) places nothing below that total.
        if token and token in (spent_banners or ()):
            token = None
        if token:
            for section, (sec_token, sec_stmt) in placeable.items():
                if sec_token != token or (statement and sec_stmt != statement):
                    continue
                if closed_at.get(section, len(ordered)) < idx:
                    own = _bases_of(li)
                    # Per basis on the balance sheet and the cash flow only. On an income statement
                    # the banner a company statement carries is too often its own title's second
                    # line: Astra International 2025 (p.564) heads the company's statement
                    # 'STATEMENTS OF PROFIT OR LOSS AND / OTHER COMPREHENSIVE INCOME', every row of
                    # it was read under the OCI banner, and kept standing per basis it swept the
                    # company's revenue and costs into other comprehensive income (19,925 against
                    # the 39 printed).
                    if (closed_bases is None or not own
                            or sec_stmt not in ("balance_sheet", "cash_flow") or any(
                                pos < idx and (not bases or bases & own)
                                for pos, bases in closed_bases.get(section, ()))):
                        break               # spent: fall through to the structure below
                return section
        stops_at_a_banner = token is not None and id(li) in past_total
        # A ROW IN ANOTHER BASIS IS ANOTHER STATEMENT. The company's balance sheet printed after
        # the group's (or a value-added table read as a balance sheet before them, Lucky Cement
        # 2026) is not the structure this row was printed in: once the company's 'NON-CURRENT
        # ASSETS' 174,367,302 bound, the group's wealth-distribution rows walked down to it and
        # were swept into the group's non-current assets.
        # …BUT ONLY ON ANOTHER PAGE. A face that prints the group's and the company's columns side
        # by side has rows with figures in one of them only: Lux Island Resorts 2025 (p.62) prints
        # 'Fair value gain on investment property' and '(Impairment)/reversal of impairment of
        # investment in subsidiaries' (338,228) for the company alone, between rows printed for
        # the group alone. Stopped at those, the company's rows reached no section and fell out of
        # its operating profit. Two statements of different bases are printed on different pages.
        own_bases = _bases_of(li)
        own_page = _page_of_row(li)

        def _other_basis(row) -> bool:
            theirs = _bases_of(row)
            return (bool(own_bases) and bool(theirs) and not (own_bases & theirs)
                    and _page_of_row(row) != own_page)

        # fix-all S5 (S5-10): A BALANCE-SHEET SECTION REACHED BY POSITION ENDS AT A TOTAL-SHAPED ROW
        # no line bound. Ecopetrol 2025 (sheet 9) prints in Spanish, which the set does not read,
        # and only 'Goodwill' bound: every row below 'Total activos no corrientes' and 'Total
        # activos' — the liabilities and the equity — walked up to it and was swept into Other
        # non-current assets (365,224 against 230,692 printed). A printed total the walk passes is
        # the end of whatever section the bound row is in.
        def _unbound_total(row) -> bool:
            return ((statement or "") == "balance_sheet" and bool(_row_values(row))
                    and (not row.canonical_key or row.canonical_key.startswith("engine_"))
                    and _reads_as_total(row.source_label or "") is not None)

        above = li
        for nxt in ordered[idx + 1:]:
            if statement and statement_of(nxt) not in (None, statement):
                break
            if _other_basis(nxt):
                break
            if _unbound_total(nxt):
                break
            # lane C2: nor across into another printed statement (CEZ 2025: the income
            # statement's rows walked to the OCI total on the statement of comprehensive income).
            if printings is not None and _another_printing(li, nxt, printings):
                break
            if (stops_at_a_banner and nxt.section_hint
                    and nxt.section_hint != above.section_hint
                    and section_of_banner(nxt.section_hint) not in (None, token)):
                break                       # a new section begins above any subtotal below it
            above = nxt
            section = subtotal_of.get(nxt.canonical_key or "")
            if section is None:
                continue
            if section in placeable:
                return section
            # A STATEMENT total ("Total assets") reached before any section subtotal: this row's own
            # section printed none, so the answer is the section above it, not the one below.
            break
        for prev in reversed(ordered[:idx]):
            if statement and statement_of(prev) not in (None, statement):
                break
            if _other_basis(prev):
                break
            if printings is not None and _another_printing(li, prev, printings):
                break
            if _unbound_total(prev):
                break
            section = section_by_key.get(prev.canonical_key or "")
            if section and section in placeable:
                # lane C2: A ROW PRINTED AFTER ITS SECTION'S OWN CLOSING TOTAL IS NOT IN IT. The
                # effect of exchange rates, the net change and the opening cash printed after
                # 'Net cash used in financing activities' are the statement's roll-forward, not
                # financing flows.
                if closed_above is not None and section in closed_above.get(li.id, ()):
                    # ...BUT ON THE SAME SIDE OF ITS STATEMENT IT IS IN THE OTHER SECTION THAT ADDS
                    # TO THE SAME TOTAL (`_sibling_sections`), when exactly one has not closed: a
                    # 10-K prints 'Property and equipment, net' and 'Operating lease assets' after
                    # 'Total current assets' and no non-current total (NVIDIA 2026 p140).
                    open_ = [s for s in (siblings or {}).get(section, ())
                             if s in placeable and s not in closed_above.get(li.id, ())]
                    return open_[0] if len(open_) == 1 else None
                return section
        return None

    @staticmethod
    def _closed_above(ordered: list, closes_of: dict, statement_of, printings) -> dict:
        """``{row id: sections closed above it}`` — the sections whose CLOSING subtotal is bound on
        a row printed above this one in the same printed statement (same statement, pages in a
        run, no new statement title between)."""
        out: dict = {}
        # statement -> (last row seen, closed sections, whether this printing heads its sections)
        state: dict[str, tuple] = {}
        for li in ordered:
            stmt = statement_of(li) or ""
            prev = state.get(stmt)
            closed: frozenset = frozenset()
            heads = None
            if prev is not None:
                at, closed, heads = prev
                pa, pb = _page_of_row(at), _page_of_row(li)
                if (pa is not None and pb is not None
                        and (pb - pa > 1 or pb < pa or _another_printing(at, li, printings))):
                    closed, heads = frozenset(), None
            out[li.id] = closed
            section = closes_of.get(li.canonical_key or "")
            bound = section is not None and (li.confidence.method or "") != "residual"
            if heads is None and _row_values(li):
                # A PRINTING WHOSE FIRST FIGURED ROW IS A SECTION'S TOTAL prints each section's
                # total ABOVE its rows (the same test `map_ontology` makes before it reads sections
                # by their totals): there a total opens its block and closes nothing. MEASURED on
                # Turk Telekom 2025 (p.2): 'Total current assets' 115,153,435 is the first figured
                # row and 'Total non-current assets' 311,505,169 is printed over the non-current
                # rows; read as closing totals, machinery, licences and the deferred tax asset were
                # left unplaced and total assets came to 229,781,000-odd against 426,658,604.
                # Balance sheet and cash flow only, as in `map_ontology`: an income statement's
                # first figured row is its revenue, never a section's closing total.
                heads = bound and stmt in ("balance_sheet", "cash_flow")
            if bound and not heads:
                closed = closed | {section}
            if _page_of_row(li) is not None:
                state[stmt] = (li, closed, heads)
        return out

    def _sweep_notes(self, doc: DocumentModel, ctx: PipelineContext, ontology, terms: _Terms,
                     usable: list[_Residual], section_by_key: dict, threshold: float,
                     captions: _Captions) -> int:
        """Sweep a cited note's unclaimed rows into the one residual whose section permits it.

        The framework's ``notes_as_source`` is false, and ``face_only``/``note_use`` say why: a note
        is evidence for a face amount, not an independent source of one. The shipped rulebook
        overrides that NOWHERE — the tax note used to, and lost its residual when the tax bucket was
        removed — so this runs only for a rulebook that turns it on, and then only for the note
        tables the section's own rows cite: a note nobody cites is not part of this section.
        """
        sourcing = [r for r in usable if r.may_source_from_note]
        if not sourcing or not doc.notes:
            return 0
        added = 0
        next_ordinal = max((li.ordinal for li in doc.line_items), default=0) + 1
        for res in sourcing:
            cited = {str(n) for li in doc.line_items
                     if section_by_key.get(li.canonical_key or "") == res.section
                     for n in _note_refs(li)}
            for table in doc.notes:
                if str(table.note_number) not in cited:
                    continue
                for item in table.items:
                    if item.canonical_key or not _has_value(item):
                        continue
                    if any(phrase in terms.exclusions and test(item)
                           for phrase, test in _EXCLUSIONS
                           if phrase in ("section subtotal", "statement total", "section header",
                                         "narrative row", "note-reference-only row")):
                        continue
                    label = getattr(item, "raw_label", "") or ""
                    veto = _vetoed_by_never_sweep(res, label)
                    if veto is not None:
                        ctx.log(f"residual:note_row_vetoed({res.key}):{veto}")
                        continue
                    # Prohibition 4 again, and it bites harder in a note: the note's own breakdown
                    # lines are exactly the section's dedicated concepts ("Current tax", "Deferred
                    # tax"), and absorbing one of those into Others would double the charge — the
                    # face row for it is already loaded.
                    if "never_untested" in terms.prohibitions:
                        untested = _untested_dedicated(captions, res.section, label)
                        if untested is not None:
                            ctx.log(f"residual:not_absorbed({res.key}):note row {label!r} is "
                                    f"{untested}'s own caption")
                            continue
                    row = LineItem(source_label=label, canonical_key=res.key,
                                   ordinal=next_ordinal, note_number=str(table.note_number))
                    next_ordinal += 1
                    for ev in item.values.values():
                        row.set_value(ev.model_copy(deep=True))
                    self._claim(row, res)
                    # Never mistakable for a printed face row: the component records the note it
                    # came from, and so does the row a reviewer opens.
                    row.confidence.flags.append(f"residual_note_sourced:{table.note_number}")
                    doc.line_items.append(row)
                    if res.itemise:
                        res.components.append(
                            _component(terms, ontology, doc, row, res,
                                       where=f"note:{table.note_number}", threshold=threshold))
                    added += 1
        if added:
            ctx.log(f"residual:note_sourced_components={added}")
        return added

    @staticmethod
    def _audit_prohibitions(ctx: PipelineContext, terms: _Terms, usable: list[_Residual],
                            doc: DocumentModel) -> None:
        """The two prohibitions that are about the FINISHED residual rather than one row.

        Prohibitions 1 and 3 are the ones the sweep cannot check while it runs. A residual only
        holds a figure it did not sweep because something else wrote its key onto a row — the LLM
        gap-closer, a stored correction, a rerun — and the sweep skips claimed rows by design, so it
        never sees it. Neither failure shows anywhere else: the section's printed subtotal has no
        opinion about whether the bucket under it is itemised, so a residual publishing a figure
        with nothing behind it reads exactly like one that swept it.
        """
        if not {"never_plug", "never_unitemised"} & terms.prohibitions:
            return
        published, rows_by_key = _by_canonical_key(doc)
        for res in usable:
            swept: dict[str, float] = {}
            for li in res.rows:
                for col, val in _row_values(li).items():
                    swept[col] = swept.get(col, 0.0) + float(val)

            if "never_unitemised" in terms.prohibitions and res.rows and not res.components:
                for li in res.rows:
                    li.confidence.flags.append(f"residual_value_without_components:{res.section}")
                    li.confidence.mapping = min(li.confidence.mapping or 0.4, 0.4)
                ctx.log(f"residual:value_without_components({res.key}) rows={len(res.rows)}")
            if "never_plug" not in terms.prohibitions:
                continue
            # The rows carrying this key that the sweep did not take are where the unaccounted
            # figure is, so they are what a reviewer has to be sent to.
            taken = {li.id for li in res.rows}
            unsourced = [li for li in rows_by_key.get(res.key, []) if li.id not in taken]
            for col, total in sorted(published.get(res.key, {}).items()):
                diff = total - swept.get(col, 0.0)
                if abs(diff) <= terms.rounding_unit:
                    continue
                flag = f"residual_plug_suspected:{res.section}:{col}={diff:.0f}"
                for li in unsourced or res.rows:
                    li.confidence.flags.append(flag)
                    _column_to_review(ctx, li, flag, col)
                ctx.log(f"residual:{flag} published={total} itemised={swept.get(col, 0.0)}")

    def _reconcile(self, doc: DocumentModel, ctx: PipelineContext, ontology, terms: _Terms,
                   usable: list[_Residual], members: dict) -> None:
        """``reported_section_subtotal − Σ(dedicated) − Σ(residual components) = 0``, per column.

        A break is never closed here. The framework says so twice — never adjust the residual, never
        adjust a dedicated concept — because both would produce a section that ties while carrying a
        figure nobody printed. The difference is emitted as an ``unallocated_gap`` and the section
        goes to review.
        """
        values, rows_by_key = _by_canonical_key(doc)
        totalled_by = _totals_of_residuals(ctx, {res.key for res in usable})
        reach_of = _template_reach(ctx)
        report: list[dict] = []
        for res in usable:
            mem = members.get(res.section)
            if mem is None or not (res.rows or res.components):
                continue
            own_total = totalled_by.get(res.key)
            columns = sorted({col for li in res.rows for col in _row_values(li)})
            entry = {"residual": res.key, "section": res.section, "statement": res.statement,
                     "components": res.components, "conflicts": res.conflicts,
                     "reconciliation": [], "review_triggers": res.triggers}
            for col in columns:
                comps = [float(v) for li in res.rows
                         for c, v in _row_values(li).items() if c == col]
                recon = reconcile_section(
                    _against_its_own_total(mem, own_total, values, col, reach_of, res.key),
                    lambda k, _c=col: values.get(k, {}).get(_c), comps,
                    rounding_unit=terms.rounding_unit, per_row_tolerance=terms.per_row_tolerance)
                entry["reconciliation"].append({
                    "column": col, "subtotal_key": recon.subtotal_key, "reported": recon.reported,
                    "dedicated": recon.dedicated_total, "residual": recon.residual_total,
                    "diff": recon.diff, "tolerance": recon.tolerance, "status": recon.status,
                    "components": recon.components,
                })
                self._apply_triggers(ctx, terms, res, recon, comps, col,
                                     rows_by_key.get(recon.subtotal_key, []))
            report.append(entry)
        if report:
            # Kept on the context (which is persisted as the run's log/record) so the itemisation
            # and its arithmetic are auditable rather than implied by the rows.
            ctx.residual_itemisation = report
            for entry in report:
                ctx.log(f"residual:itemised({entry['residual']}) "
                        f"components={len(entry['components'])} "
                        + " ".join(f"{r['column']}:{r['status']}"
                                   for r in entry["reconciliation"])
                        + (f" triggers={','.join(entry['review_triggers'])}"
                           if entry["review_triggers"] else ""))

    @staticmethod
    def _apply_triggers(ctx: PipelineContext, terms: _Terms, res: _Residual, recon, comps,
                        col: str, subtotal_rows: list) -> None:
        """Fire the declared review triggers for one column, on the rows a reviewer will open."""
        fired: list[str] = []
        reported = abs(recon.reported) if recon.reported is not None else None
        residual_total = sum(comps) if comps else 0.0

        pct = terms.triggers.get("residual_share_of_subtotal")
        if pct is not None and reported and abs(residual_total) > reported * pct / 100.0:
            fired.append(f"residual_share_of_subtotal>{pct:g}%")
        pct = terms.triggers.get("component_share_of_subtotal")
        if pct is not None and reported and any(abs(v) > reported * pct / 100.0 for v in comps):
            fired.append(f"component_share_of_subtotal>{pct:g}%")
        limit = terms.triggers.get("component_count")
        if limit is not None and len(res.components) > limit:
            fired.append(f"component_count>{limit:g}")
        if ("vetoed_dedicated_match" in terms.triggers
                and any(c.get("rejected_candidates") for c in res.components)):
            fired.append("vetoed_dedicated_match")
        want = res.section_sign
        if "sign_opposite_to_section" in terms.triggers and want and residual_total:
            if ((want == "positive_expected" and residual_total < 0)
                    or (want == "negative_expected" and residual_total > 0)):
                fired.append(f"sign_opposite_to_section:{want}")
        if recon.status == "unallocated_gap" and "unallocated_gap" in terms.triggers:
            fired.append("unallocated_gap")

        if recon.status == "unallocated_gap" and terms.gap_fact:
            gap = f"{terms.gap_fact}:{res.section}:{col}={recon.diff:.0f}"
            for li in res.rows:
                li.confidence.flags.append(gap)
            for li in subtotal_rows:
                li.confidence.flags.append(gap)
                if terms.gap_to_review:
                    # The subtotal row is the section's own claim about itself, and it is
                    # high-confidence until something contradicts it. Without this the gap would
                    # be recorded against the residual only and the section would still read as
                    # auto-approvable.
                    _column_to_review(ctx, li, gap, col)
            ctx.log(f"residual:{gap} reported={recon.reported} dedicated={recon.dedicated_total}"
                    f" residual={recon.residual_total} tolerance={recon.tolerance}")
        elif recon.status == "no_reported_subtotal" and terms.no_subtotal_unreconciled:
            # Itemised, but nothing printed to check it against: lower confidence, and say why.
            # A printed row on its own line by its own caption (`REPORTED_OTHER`) keeps its score.
            for li in res.rows:
                li.confidence.flags.append(f"residual_unreconciled:{res.section}")
                if REPORTED_OTHER not in li.confidence.flags:
                    li.confidence.mapping = min(li.confidence.mapping or 0.4, 0.4)

        for name in fired:
            flag = f"residual_review:{name}"
            if flag not in res.triggers:
                res.triggers.append(flag)
            for li in res.rows:
                if flag not in li.confidence.flags:
                    li.confidence.flags.append(flag)

    # --- the pre-v2 path, unchanged ------------------------------------------------------------
    def _route_by_template(self, doc: DocumentModel, ctx: PipelineContext) -> DocumentModel:
        template = getattr(ctx, "template_def", None) or getattr(ctx, "template", None)
        if hasattr(template, "model_dump"):
            template = template.model_dump(mode="json")
        sections = _sections_from_template(template or {})
        if not sections or not doc.line_items:
            ctx.log("residual:skipped(no template sections or no line items)")
            return doc

        _, statement_of = _statement_map(doc)

        # A statement ends at its closing total; see the v2 path for why anything below it is
        # narrative. Statement-level totals are the template's section-level nodes: canonical keys
        # with no "__" section namespace.
        closing: dict[str, int] = {}
        for st in (template or {}).get("statements", []):
            keys = {sec.get("canonical_key") for sec in st.get("sections", [])
                    if sec.get("canonical_key") and "__" not in sec["canonical_key"]}
            last = max((li.ordinal for li in doc.line_items if li.canonical_key in keys),
                       default=None)
            if last is not None:
                closing[st.get("type", "")] = last

        ordered = sorted(doc.line_items, key=lambda li: li.ordinal)
        routed = skipped_after_end = 0
        for idx, li in enumerate(ordered):
            # ``doc.line_items`` is the FACE of the statements; note detail lives in
            # ``doc.notes`` as NoteItems, so there is nothing to exclude on that basis here.
            # (Do not filter on ``note_number``: reconstruction sets it on a face row that
            # merely CITES a note, which is most of them.)
            if li.canonical_key:
                continue
            if li.role in (LineRole.SUBTOTAL, LineRole.TOTAL) or not _has_value(li):
                continue
            stmt = statement_of(li)
            secs = sections.get(stmt or "")
            if not secs:
                continue
            end = closing.get(stmt or "")
            if end is not None and li.ordinal > end:
                skipped_after_end += 1
                continue
            by_token = {tok: others for tok, _, others in secs}
            subtotal_to_token = {sub: tok for tok, sub, _ in secs if sub}

            target = None
            # 1. the banner printed above this row
            if li.section_hint:
                tok = section_of_banner(li.section_hint)
                if tok and tok in by_token:
                    target = by_token[tok]
            # 2. the next section subtotal below it — a section runs up to its subtotal
            if target is None:
                for nxt in ordered[idx + 1:]:
                    tok = subtotal_to_token.get(nxt.canonical_key or "")
                    if tok:
                        target = by_token.get(tok)
                        break
            # 3. a trailing row after the last subtotal keeps the section above it
            if target is None:
                for prev in reversed(ordered[:idx]):
                    tok = section_of_key(prev.canonical_key or "")
                    if tok and tok in by_token:
                        target = by_token[tok]
                        break
            if target is None:
                continue

            li.canonical_key = target
            li.confidence.mapping = min(li.confidence.mapping or 0.5, 0.5)
            li.confidence.method = "residual"
            li.confidence.flags.append(f"alloc:{FALLBACK_ALLOC}")
            # Routed, not identified — it stays visible in review so an analyst can promote it
            # to a specific concept (or add an alias) rather than accept the bucket.
            li.confidence.flags.append("residual_combined")
            routed += 1

        ctx.log(f"residual:routed={routed} after_statement_end={skipped_after_end} "
                f"unmapped_remaining={sum(1 for li in doc.line_items if not li.canonical_key)}")
        return doc
