"""Computing the template's calculated lines, and the rulebook's section arithmetic.

A template marks each line `extracted` (read off the document) or `calculated` — a subtotal,
a total, a net figure — declared with a `rollup {op, children}` naming exactly which lines feed
it. This module evaluates those declarations.

A v2 ontology states the same kind of arithmetic from the other side: not "this node is the sum of
those nodes" but "this SECTION must account for every row printed under it"
(``residual_framework.reconciliation``). :func:`section_members` and :func:`reconcile_section`
evaluate that identity, and they live here rather than in the residual stage so there is one module
that knows how a total is built from its parts — the two must not disagree about what counts as a
contributor.

Why the computed figure is the one that gets shown: a subtotal read off the page is a fourth
opinion, alongside the lines it is meant to be the sum of. When they disagree, showing the
printed one puts a number on the face that its own components contradict, and every total above
it inherits the contradiction. Showing the computed one makes the spread internally consistent by
construction — and turns the disagreement into a finding, which is what the review queue is for.

The printed figure is never discarded. It is what the divergence is measured against.

Evaluation is dependency-ordered because rollups nest: a statement total rolls up section
subtotals which roll up their own lines. A cycle (a template that declares A from B and B from A)
is reported rather than recursed into.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

#: A figure read out of captions the face already carries — shown on its line, not added into its
#: section. Written by a `carved_from_face` cascade rung (`stages.note_sourced`); read here and by
#: the structural checks.
CARVED_FROM_FACE = "carved_from_face"

#: A figure printed BELOW the row of the line named after the colon, in its own printing and column
#: (`stages.normalize.mark_parts_printed_below_their_anchor`): what `Rollup.counted_above` and
#: `Rollup.added_below` read to count a part in the total the layout puts it in.
PRINTED_BELOW = "printed_below:"

#: A carved figure the face SETTLED: the face row that printed the money inside its caption — a
#: residual catch-all such as 长期应付款 — handed the whole of it to this line
#: (`stages.note_sourced._settle_against_the_face`), so the line is now the money's only home and is
#: added into its section like any other. Without it the money was counted nowhere: taken off the
#: face row and, still carved, left out of the line's section too.
SETTLED_FROM_FACE = "settled_from_face"
#: A figure printed as a 其中 / of-which row under the row of the subtotal it is a part of, as
#: `f"{OF_WHICH_FLAG}:<subtotal key>"` on the value (`map_ontology._mark_breakdowns_of_their_own_total`).
#: Information only: such a row is one of the subtotal's sub line items, and the subtotal is computed
#: from them like any other parts (see :func:`evaluate`).
OF_WHICH_FLAG = "of_which_of"

#: A CAS face caption's own sign note SAYING A LOSS IS PRINTED WITH A MINUS: 信用减值损失（损失以“-”号填列）,
#: 资产减值损失（损失以“-” 号填列）. Such a line is printed SIGNED — a loss negative, a reversal positive —
#: and the rollup follows the printed sign instead of spending the figure as a cost magnitude. See
#: `prints_loss_with_minus` and ``signed`` in :func:`evaluate`.
_LOSS_PRINTED_WITH_MINUS = re.compile(
    r"[（(][^（()）]{0,8}(?:损失|亏损|損失|虧損)[^（()）]{0,6}以\s*[\"“”'‘’「」]?\s*[-－−—–]\s*"
    r"[\"“”'‘’「」]?\s*[号號]\s*填\s*列")
#: …AND THE SAME NOTE IN AN ENGLISH CAS FACE. A mainland filing translated into English prints the
#: note in one of two shapes: the minus spelled out — 'Credit impairment losses (losses are listed
#: with "-")', '(loss is indicated by "-")' — or as the deduction it stands for — Kweichow Moutai 2025
#: (p81) 'Investment income (or less: losses)', 'IV. Profit before tax (or less: total loss)'.
#: Either says the line is printed SIGNED, a loss negative, as the Chinese note does.
_LOSS_PRINTED_WITH_MINUS_EN = re.compile(
    r"[(（][^()（）]{0,30}\blos(?:s|ses)\b[^()（）]{0,30}?[\"“”'‘’]\s*[-－−—–]\s*[\"“”'‘’]\s*[)）]"
    r"|[(（]\s*or\s+less\s*[:：]\s*[^()（）]{0,20}\blos(?:s|ses)\b\s*[)）]",
    re.IGNORECASE)

#: A FACE ROW PRINTED INSIDE AN "ADD:" BLOCK of a CAS income statement, on the values of a line the
#: template spends as a cost magnitude (`stages.normalize.mark_rows_printed_signed_in_an_add_block`).
#: The block's lead says how its rows are printed: every row under "Add: Other income" (加：其他收益)
#: is ADDED as printed, a loss with a minus, up to the next "Less:" row or printed subtotal. So a
#: credit-impairment row there is printed signed even where its English caption drops the note
#: that says so (Kweichow Moutai 2025, p81: 'Credit impairment loss 17,234,379.37 / -23,248,436.03').
PRINTED_SIGNED_FLAG = "printed_signed_in_an_add_block"


def prints_loss_with_minus(label: str | None) -> bool:
    """Whether a printed caption says its own losses are printed with a minus sign (CAS, in
    Chinese or in its English translation)."""
    text = label or ""
    return bool(_LOSS_PRINTED_WITH_MINUS.search(text) or _LOSS_PRINTED_WITH_MINUS_EN.search(text))


def printed_signed(label: str | None, flags) -> bool:
    """Whether one face figure is printed SIGNED: its caption says so (`prints_loss_with_minus`)
    or the block it is printed in does (`PRINTED_SIGNED_FLAG`)."""
    return prints_loss_with_minus(label) or PRINTED_SIGNED_FLAG in (flags or ())


#: How far a printed line may differ from its disclosed parts and still be taken to contain them.
_PARTS_TOLERANCE = 1.0

# Ops a template may declare. `diff` is "first term minus the rest" — how a net figure is
# written (net current assets = current assets − current liabilities).
SUM = "sum"
DIFF = "diff"

# --- WHAT A FORMULA WITH NO COMPLETE VALUE SHOWS: the two user decisions, kept in ONE place -------
#
# The rule: a total or subtotal SHOWS the value its formula computes from its parts, and the
# printed figure is only the CHECK on it. Two cases have no computed value, and these switches say
# what the grid, the export and the KPIs then show. Every surface asks `withheld()`, so changing a
# switch here changes all of them together.
#
# U1 — A FORMULA MISSING A PART IT NEEDS (`Rollup.required_children`): "empty" publishes the line
# empty, with a card naming the missing part, the partial sum and the printed check; "partial"
# publishes the partial sum (the card still says the formula is incomplete).
INCOMPLETE_FORMULA_SHOWS = "empty"
# U2 — A TOTAL OR SUBTOTAL WHOSE FORMULA READ NO PART (role "subtotal"/"total", not one whose own
# printed figure is a term of its formula): "empty" publishes it empty, with a card giving the
# printed figure as its check; "printed" shows the printed figure, as before. A LINE (role "line")
# that read no part keeps its own printed figure under either setting: that is reading the line —
# and so does a subtotal the template marks `printed_alone_is_the_line` (the one-line tax charge).
UNREAD_TOTAL_SHOWS = "empty"
WEIGHTED = "weighted_sum"


@dataclass
class Component:
    """One input to a calculated line, and the figure it contributed."""
    canonical_key: str
    label: str
    value: float | None
    sign: int = 1
    # Whether the figure was read as a MAGNITUDE rather than a signed amount — see
    # ``cost_magnitude_children`` on the rollup. Carried rather than folded into ``value``
    # because the two answer different questions: ``value`` is what the source said, and
    # ``contribution`` is what the arithmetic did with it.
    as_magnitude: bool = False

    @property
    def contribution(self) -> float | None:
        """The figure as it ENTERED the total, before the formula's own sign is applied.

        For a magnitude member the amount is taken absolute and spent as a cost, so the total
        moves DOWN by it wherever it sits — in a flat sum of negative cost lines and in a
        residual that subtracts it from a reported parent alike. Pre-multiplying by ``sign``
        is what makes those two agree: the caller applies ``sign`` either way.
        """
        if self.value is None:
            return None
        return -abs(self.value) * self.sign if self.as_magnitude else self.value


@dataclass
class Calculated:
    """One calculated line's evaluation for a single (basis, period)."""
    canonical_key: str
    op: str
    components: list[Component] = field(default_factory=list)
    value: float | None = None
    # False when NO component had a figure, so there was nothing to compute from. Distinct from
    # a computed zero, and the difference matters: one is a gap, the other is an answer.
    computable: bool = False
    cycle: bool = False
    # REQUIRED PARTS WITH NO FIGURE (``Rollup.required_children``). Non-empty means the formula
    # has no complete value: the partial sum is kept here for the check card and the parents
    # that do not require this line, but it is never published as the line's figure, and neither
    # is the printed figure in its place — the printed figure is what the formula is checked
    # against, not a substitute for it.
    missing_required: list[str] = field(default_factory=list)
    # The formula that produced ``value``: "primary", or "fallback" where the filing does not
    # print the layout the primary formula reads (``Rollup.fallback_children``).
    formula_used: str = "primary"
    # A TOTAL OR SUBTOTAL WHOSE FORMULA READ NO PART: none of its children has a figure, so there is
    # no computed value, only the printed one — the check, with nothing to check (U2).
    no_part_read: bool = False

    @property
    def complete(self) -> bool:
        return self.computable and not self.missing_required

    @property
    def formula(self) -> str:
        """The arithmetic as written, e.g. "12,800 + 2,150 + 3,410" or "19,564 − 8,120"."""
        joiner = " − " if self.op == DIFF else " + "
        parts = []
        for i, c in enumerate(self.components):
            figure = c.contribution
            if figure is None:
                parts.append("—")
            else:
                parts.append(f"{abs(figure):,.0f}" if i or figure >= 0 else f"({abs(figure):,.0f})")
        return joiner.join(parts)


def withheld(c: "Calculated | None") -> str | None:
    """Why a calculated line is published EMPTY, or None where it shows a figure.

    "incomplete": the formula is missing a part it needs (U1, `INCOMPLETE_FORMULA_SHOWS`).
    "unread": a total or subtotal whose formula read no part (U2, `UNREAD_TOTAL_SHOWS`).
    The one test the grid, the export, the KPIs and the review cards all ask, so they cannot
    disagree about which lines are empty. An analyst's answer outranks it (callers test that first).
    """
    if c is None or c.cycle:
        return None
    if c.missing_required and INCOMPLETE_FORMULA_SHOWS == "empty":
        return "incomplete"
    if c.no_part_read and UNREAD_TOTAL_SHOWS == "empty":
        return "unread"
    return None


@dataclass
class SectionMembers:
    """The concepts a v2 rulebook prints under one ``section_scope`` id, split by their role.

    ``unit_of_account`` is what splits them, and it is why the split is not "the key looks like a
    total": a section may print TWO subtotals (cash generated from operations, then net cash from
    operating activities) and neither is a contributor to the other — adding an intermediate
    subtotal into the section's own sum counts every line above it a second time.
    """

    section: str
    statement: str | None = None
    # Subtotals in ascending ``match_priority``, so the section's CLOSING subtotal is last: the
    # rulebook ranks the long specific caption above the intermediate one it contains.
    subtotals: list[str] = field(default_factory=list)
    dedicated: list[str] = field(default_factory=list)
    residuals: list[str] = field(default_factory=list)


def section_members(ontology) -> dict[str, SectionMembers]:
    """Per ``section_scope`` id, the concepts printed under it.

    Reads the RESOLVED ontology: ``section_scope``, ``statement`` and ``unit_of_account`` are
    authored on ``section_defaults`` and reach a concept through ``inherits``, so an unresolved
    definition yields no sections at all rather than a partial answer.
    """
    out: dict[str, SectionMembers] = {}
    for m in getattr(ontology, "mappings", []) or []:
        if not m.section_scope:
            continue
        section = m.section_scope[0]
        entry = out.get(section)
        if entry is None:
            statement = m.statement.value if getattr(m.statement, "value", None) else m.statement
            entry = out[section] = SectionMembers(section=section, statement=statement)
        if m.unit_of_account == "subtotal":
            entry.subtotals.append(m.canonical_key)
        elif m.value_scope == "exclusive_residual":
            entry.residuals.append(m.canonical_key)
        else:
            entry.dedicated.append(m.canonical_key)
    priority = {m.canonical_key: (m.match_priority or 0) for m in getattr(ontology, "mappings", [])}
    for entry in out.values():
        entry.subtotals.sort(key=lambda k: priority.get(k, 0))
    return out


@dataclass
class SectionRecon:
    """One section's reconciliation for one (basis, period).

    ``status`` separates the three outcomes the framework distinguishes: ``tied``,
    ``unallocated_gap`` (the section does not account for its own printed rows), and
    ``no_reported_subtotal`` (nothing to reconcile against — itemised, but unverified).
    """

    section: str
    subtotal_key: str = ""
    reported: float | None = None
    dedicated_total: float | None = None
    residual_total: float | None = None
    contributors: int = 0
    components: int = 0
    tolerance: float = 0.0
    diff: float | None = None
    status: str = "no_reported_subtotal"


def reconcile_section(members: SectionMembers, value_of, components: list[float], *,
                      rounding_unit: float = 1.0, per_row_tolerance: bool = True) -> SectionRecon:
    """Evaluate ``reported_section_subtotal − Σ(dedicated) − Σ(residual components) = 0``.

    ``value_of(key)`` gives the figure the document supplies for a concept in this column (None
    where the concept is absent). ``components`` are the residual's swept component values —
    passed in rather than looked up, because the identity is stated over the COMPONENTS: a residual
    that carried a value with no components behind it is the plug the framework forbids, and it
    would tie here while proving nothing.

    The residual is never solved for. A break is reported as a difference, not absorbed.
    """
    reported = None
    subtotal_key = ""
    # The section's closing subtotal is the highest-priority one that the document actually
    # printed; an intermediate subtotal is not the section's total.
    for key in reversed(members.subtotals):
        val = value_of(key)
        if val is not None:
            reported, subtotal_key = val, key
            break

    dedicated_total: float | None = None
    contributors = 0
    for key in members.dedicated:
        val = value_of(key)
        if val is None:
            continue
        contributors += 1
        dedicated_total = val if dedicated_total is None else dedicated_total + val

    residual_total = sum(components) if components else None
    recon = SectionRecon(
        section=members.section, subtotal_key=subtotal_key, reported=reported,
        dedicated_total=dedicated_total, residual_total=residual_total,
        contributors=contributors, components=len(components),
    )
    # "one rounding unit per contributing row": every row that feeds the identity may have been
    # rounded independently, so the allowance grows with the number of rows, not with the figure.
    rows = contributors + len(components) + (1 if subtotal_key else 0)
    recon.tolerance = rounding_unit * (rows if per_row_tolerance else 1)
    if reported is None:
        return recon
    recon.diff = reported - (dedicated_total or 0.0) - (residual_total or 0.0)
    recon.status = "tied" if abs(recon.diff) <= recon.tolerance else "unallocated_gap"
    return recon


def balance_sheet_deductions(template_def: dict | None) -> set[str]:
    """The `natural_negative` lines of the template's BALANCE SHEET: a contra-asset or a deduction
    from equity — an allowance, accumulated depreciation or amortisation, treasury shares — which
    no filing prints as anything but a deduction from the line beside it."""
    pending = [section for statement in (template_def or {}).get("statements", [])
               if statement.get("type") == "balance_sheet"
               for section in statement.get("sections", [])]
    keys: set[str] = set()
    while pending:
        node = pending.pop()
        if node.get("sign") == "natural_negative" and node.get("canonical_key"):
            keys.add(node["canonical_key"])
        pending.extend(node.get("children") or [])
    return keys


def calculated_nodes(template_def: dict | None) -> dict[str, dict]:
    """canonical_key → the node, for every template line that declares a rollup."""
    out: dict[str, dict] = {}
    for stmt in (template_def or {}).get("statements", []):
        for sec in stmt.get("sections") or []:
            for node in [sec, *(sec.get("children") or [])]:
                key = node.get("canonical_key")
                # `rollup` is PRESENT and null on every non-calculated node once the template has
                # been through Pydantic, so `get("rollup", {})` hands back None, not the default.
                rollup = node.get("rollup") or {}
                if key and (rollup.get("children") or rollup.get("reported_total_key")):
                    out[key] = node
    return out


def node_roles(template_def: dict | None) -> dict[str, str]:
    """canonical_key -> the ROLE the template declares for it ("line"/"subtotal"/"total"/"header").

    The template is the only thing that knows a caption is a subtotal. A filing does not mark them:
    "Gross profit", "LOSS FROM OPERATING ACTIVITIES", "LOSS BEFORE TAX" and "LOSS FOR THE YEAR" are
    printed exactly like the lines they total, so a reader of the PAGE cannot tell, and every one of
    them reached the pipeline as ``LineRole.LINE``. The template declares each of them a total, and
    that verdict has two consequences a line does not get: its figure is the sum of its children
    rather than a reading of the page, and it is never swept into a section residual.
    """
    out: dict[str, str] = {}
    for stmt in (template_def or {}).get("statements", []):
        for sec in stmt.get("sections") or []:
            for node in [sec, *(sec.get("children") or [])]:
                key, role = node.get("canonical_key"), node.get("role")
                if key and role:
                    out[key] = role
    return out


def node_labels(template_def: dict | None, locale: str = "en") -> dict[str, str]:
    """canonical_key → the template's label for it, so a component can be named."""
    out: dict[str, str] = {}
    for stmt in (template_def or {}).get("statements", []):
        for sec in stmt.get("sections") or []:
            for node in [sec, *(sec.get("children") or [])]:
                key = node.get("canonical_key")
                if key:
                    out[key] = (node.get("label_i18n") or {}).get(locale) or node.get("label") \
                        or key
    return out


def _readers(rows: list[dict], basis: str, period: str, netted: dict[str, float] | None):
    """``(reported, overridden)`` over a run's rows — the two callbacks :func:`evaluate` needs.

    ``netted`` restates a component's figure under a netting rule and is applied HERE, before any
    rollup reads it: a subtotal computed from the un-netted component no longer equals the
    components printed beneath it, and the spread would contradict itself on its own face.
    """
    from app.services.periods import concept_value, edited_for

    groups: dict[str, list[dict]] = {}
    for r in rows:
        key = r.get("canonical_key")
        if key:
            groups.setdefault(key, []).append(r)

    def reported(key: str):
        if netted and key in netted:
            return netted[key]
        return concept_value(groups.get(key, []), basis, period)

    def overridden(key: str) -> bool:
        return any(edited_for(x, basis, period) for x in groups.get(key, []))

    def carved(key: str) -> bool:
        """The figure was read out of captions the face already carries — see
        ``CascadeRung.carved_from_face``. Shown on its line; not added into a total again."""
        return any(CARVED_FROM_FACE in ((v.get("confidence") or {}).get("flags") or ())
                   for x in groups.get(key, []) for v in x.get("values") or ()
                   if v.get("basis") == basis and v.get("period_label") == period)

    def swept(key: str) -> bool:
        """The figure is the sum of face rows the residual sweep put here, each at its printed sign
        — see `SWEPT_SIGN` in :func:`evaluate`. An analyst's answer is not a sweep."""
        figured = [x for x in groups.get(key, [])
                   if any(v.get("basis") == basis and v.get("period_label") == period
                          and v.get("value") is not None for v in x.get("values") or ())]
        return (bool(figured) and not overridden(key)
                and all(x.get("mapping_method") == "residual" for x in figured))

    def signed(key: str) -> bool:
        """The figure is printed SIGNED by the filing: every row that gives it in this column is a
        face row whose caption says a loss is printed with a minus (`prints_loss_with_minus`), or
        whose figure here is printed inside an "Add:" block (`PRINTED_SIGNED_FLAG`). An analyst's
        answer is a figure, not a printing, and is not."""
        figured = [x for x in groups.get(key, [])
                   if any(v.get("basis") == basis and v.get("period_label") == period
                          and v.get("value") is not None for v in x.get("values") or ())]

        def in_column(x) -> list:
            return [v for v in x.get("values") or ()
                    if v.get("basis") == basis and v.get("period_label") == period
                    and v.get("value") is not None]

        return (bool(figured) and not overridden(key)
                and all(x.get("printed_in") == "face"
                        and (prints_loss_with_minus(x.get("source_label"))
                             or all(PRINTED_SIGNED_FLAG in ((v.get("confidence") or {}).get("flags")
                                                            or ()) for v in in_column(x)))
                        for x in figured))

    return groups, reported, overridden, carved, swept, signed


def below_reader(rows: list[dict], basis: str, period: str):
    """``(key, anchor) -> bool``: every figure the key has in this column is printed below the
    anchor's row (`PRINTED_BELOW`). An analyst's answer is a figure, not a printing, and is not."""
    groups: dict[str, list[dict]] = {}
    for r in rows:
        if r.get("canonical_key"):
            groups.setdefault(r["canonical_key"], []).append(r)

    def below(key: str, anchor: str) -> bool:
        figured = [v for x in groups.get(key, []) for v in x.get("values") or ()
                   if v.get("basis") == basis and v.get("period_label") == period
                   and v.get("value") is not None]
        return bool(figured) and all(
            PRINTED_BELOW + anchor in ((v.get("confidence") or {}).get("flags") or ())
            for v in figured)

    return below


def below_part_reader(rows: list[dict], basis: str, period: str):
    """``(key, anchor) -> float | None``: the part of the key's figure in this column that is
    printed below the anchor's row (`PRINTED_BELOW`), where some of its figures are and some are not
    (fix-all r3 review R2): a line the sweep added rows to beneath the anchor, as Laurus Labs 2025-26
    prints 'Finance income (6.57)' under its EBITDA and the sweep puts it in Other expenses beside
    the printed row above. None where no figure, or every figure, is below."""
    groups: dict[str, list[dict]] = {}
    for r in rows:
        if r.get("canonical_key"):
            groups.setdefault(r["canonical_key"], []).append(r)

    def part(key: str, anchor: str) -> float | None:
        figured = [v for x in groups.get(key, []) for v in x.get("values") or ()
                   if v.get("basis") == basis and v.get("period_label") == period
                   and v.get("value") is not None]
        flag = PRINTED_BELOW + anchor
        under = [v for v in figured if flag in ((v.get("confidence") or {}).get("flags") or ())]
        if not under or len(under) == len(figured):
            return None
        return float(sum(float(v["value"]) for v in under))

    return part


def evaluate_rows(template_def: dict | None, rows: list[dict], basis: str, period: str,
                  locale: str = "en",
                  netted: dict[str, float] | None = None) -> dict[str, "Calculated"]:
    """Evaluate the calculated lines directly from a run's extracted rows.

    The single entry point for the statement API, the Excel export and the KPI layer, so none of
    the three can disagree with the others about what a subtotal is. Inputs are read through
    ``periods.concept_value``, which means a component's manual correction flows straight into
    every subtotal above it.
    """
    groups, reported, overridden, carved, swept, signed = _readers(rows, basis, period, netted)
    return _assembled_is_read(evaluate(template_def, reported, labels=node_labels(template_def, locale),
                                       overridden=overridden, carved=carved, swept=swept,
                                       signed=signed, below=below_reader(rows, basis, period),
                                       below_part=below_part_reader(rows, basis, period),
                                       nil=_printed_nil(rows, basis, period),
                                       nil_total=_printed_nil_total(rows, basis, period)),
                              groups, basis, period)


def _printed_nil(rows: list[dict], basis: str, period: str):
    """``key -> bool``: the line has a figure in ANOTHER basis's column for this period, and that
    statement prints the two bases side by side (a face page carries both bases' figures for lines
    of the same statement) — so the column this basis shows against the line is a dash.

    A company column that prints "–" against Revenue (an investment holding company: Lux Island
    Resorts 2025, p.123, the group 10,555,607 and the company nil) leaves no figure for the
    company's revenue, and a formula that REQUIRES revenue (`Rollup.required_children`) then read
    it as missing: the company's operating profit 307,618, right, went empty. A dash is a printed
    nil, so the required part is present at nil. A company statement printed on pages of its own
    shares no page with the group's, and is not read this way.
    """
    def stmt(key: str) -> str:
        return key.split("__", 1)[0] if "__" in key else ""

    shared: dict[str, dict[str, set]] = {}      # statement prefix -> basis -> face pages
    other: set[str] = set()
    for r in rows:
        key = r.get("canonical_key") or ""
        for v in r.get("values") or ():
            if str(v.get("period_label") or "") != period or v.get("value") in (None, ""):
                continue
            if v.get("basis") != basis:
                other.add(key)
            page = (v.get("provenance") or {}).get("page_index")
            if page is not None and r.get("printed_in") in (None, "face") and stmt(key):
                shared.setdefault(stmt(key), {}).setdefault(
                    "here" if v.get("basis") == basis else "there", set()).add(page)
    side_by_side = {k for k, d in shared.items() if d.get("here", set()) & d.get("there", set())}
    return lambda key: key in other and stmt(key) in side_by_side


def _printed_nil_total(rows: list[dict], basis: str, period: str):
    """``key -> bool`` for a TOTAL OF NIL PARTS (`evaluate`, ``nil_total``): the line has a figure
    in another basis's column for this period on a face page where some other line prints both
    bases' figures side by side - so this basis shows a dash against it. Unlike `_printed_nil` the
    page need not print a figure of the same statement for this basis: Delta Electronics 2025 prints
    '-' against every OCI row of the company's 2024 column (p282), its profit above them. Used only
    to make a total of such parts 0, never to settle a required part."""
    both: set = set()                     # face pages with a row printing both bases' figures
    there: dict[str, set] = {}            # key -> face pages where another basis prints it
    mine: set = set()                     # keys with a figure in this basis/period
    for r in rows:
        if r.get("printed_in") not in (None, "face"):
            continue
        key = r.get("canonical_key") or ""
        here_pages: set = set()
        there_pages: set = set()
        for v in r.get("values") or ():
            if str(v.get("period_label") or "") != period or v.get("value") in (None, ""):
                continue
            page = (v.get("provenance") or {}).get("page_index")
            if page is None:
                continue
            (here_pages if v.get("basis") == basis else there_pages).add(page)
        both |= here_pages & there_pages
        if here_pages:
            mine.add(key)
        elif key and there_pages:
            there.setdefault(key, set()).update(there_pages)
    return lambda key: key not in mine and bool(there.get(key, set()) & both)


def _assembled_is_read(calc: dict, groups: dict, basis: str, period: str) -> dict:
    """A total a SERVICE ASSEMBLED from printed rows has read its parts (U2 does not empty it).

    A model's sum of the face rows it cited (`combine: component`), a note cascade's sum of note
    lines: the figure is computed from the rows the filing prints, only not through the template's
    own children. That is a formula over parts, not a printed total shown in place of one; a
    citation of ONE printed row taken whole is not (`documents._reads_one_printed_figure`).
    """
    slot = f"{basis}:{period}"
    for key, c in calc.items():
        if not c.no_part_read:
            continue
        for r in groups.get(key, ()):
            trail = (r.get("derivation") or {}).get(slot)
            if not isinstance(trail, dict):
                continue
            cited = str(trail.get("method") or "").startswith(("line_item_llm:", "whole_pdf:"))
            combine = str(trail.get("combine") or "")
            one_row = cited and (combine == "whole"
                                 or (not combine and str(trail.get("op") or "first") != "sum"))
            if not one_row:
                c.no_part_read = False
                break
    return calc


def figures_as_shown(template_def: dict | None, rows: list[dict], basis: str, period: str,
                     locale: str = "en",
                     netted: dict[str, float] | None = None,
                     withheld_keys: set | None = None) -> dict[str, float]:
    """Every concept's figure AS THE GRID SHOWS IT, for one (basis, period).

    ``withheld_keys``, when given, collects the calculated lines the grid publishes EMPTY
    (`withheld`), so a caller that falls back to printed rows for keys absent here (the KPI layer)
    can tell "empty on the face" from "not a calculated line" and leave the input empty.

    Precedence per period, the same three tests the Workspace row builder applies: an analyst's
    MANUAL value outranks the arithmetic, then the COMPUTED figure where the template says the line
    is made of others and they were extracted, then the PRINTED figure for a line with nothing to
    compute from.

    WHY THIS EXISTS, and it is the whole point. Everything that reasons about a filing's numbers has
    to reason about the same numbers. The statement grid and the export already shared one resolver;
    the KPI layer did not — it read printed figures only (``derived._value`` →
    ``periods.concept_value``). So a calculated line the filing does not print had a figure on screen
    and none in the ratios: with the income statement's operating profit gaining a formula, the grid
    showed a computed EBIT while EBIT interest coverage, EBIT margin and EBITDA all reported the
    input missing. One quantity, two answers, and no screen that could show them disagreeing.

    Per period on purpose. An analyst who corrects the current column has said nothing about last
    year, and a period whose components were not extracted is not made computable by the other
    period's being so.
    """
    groups, reported, overridden, carved, swept, signed = _readers(rows, basis, period, netted)
    calc = _assembled_is_read(
        evaluate(template_def, reported, labels=node_labels(template_def, locale),
                 overridden=overridden, carved=carved, swept=swept, signed=signed,
                 below=below_reader(rows, basis, period),
                 below_part=below_part_reader(rows, basis, period),
                 nil=_printed_nil(rows, basis, period),
                 nil_total=_printed_nil_total(rows, basis, period)),
        groups, basis, period)
    out: dict[str, float] = {}
    for key in groups:
        value = reported(key)
        if value is not None:
            out[key] = float(value)
    for key, c in calc.items():
        # An answered line is settled; the arithmetic does not get to overrule it.
        if overridden(key):
            continue
        if withheld(c):
            # NO COMPLETE VALUE: neither a partial sum nor the printed figure is shown. The printed
            # figure is the check on the formula, and the card says what the formula is missing
            # (`documents._calculated_checks`).
            out.pop(key, None)
            if withheld_keys is not None:
                withheld_keys.add(key)
            continue
        if c.computable:
            out[key] = float(c.value)
    return out


def swept_lines(rows: list[dict], basis: str, period: str) -> set[str]:
    """The concepts whose figure in this (basis, period) is the residual sweep's alone: every row
    giving it there was put on the line because no other line claimed it, and no analyst has
    answered for it — the `swept` reader `evaluate` is given (see `_readers`)."""
    groups, _reported, _overridden, _carved, swept, _signed = _readers(rows, basis, period, None)
    return {key for key in groups if swept(key)}


def _order(nodes: dict[str, dict]) -> tuple[list[str], set[str]]:
    """Calculated keys in dependency order, plus the keys caught in a cycle.

    A total that rolls up subtotals has to be evaluated after them, or it sums the printed
    figures it was supposed to replace.
    """
    order: list[str] = []
    state: dict[str, int] = {}          # 1 = visiting, 2 = done
    cyclic: set[str] = set()

    def visit(key: str, path: tuple[str, ...]) -> None:
        if state.get(key) == 2:
            return
        if state.get(key) == 1:
            cyclic.update(path[path.index(key):] if key in path else (key,))
            return
        state[key] = 1
        ro = nodes[key].get("rollup") or {}
        for child in [*(ro.get("children") or []), *(ro.get("fallback_children") or [])]:
            if child in nodes:
                visit(child, path + (key,))
        state[key] = 2
        order.append(key)

    for key in nodes:
        visit(key, ())
    return order, cyclic


def _printed_decimals(values) -> int:
    """The decimal places the printed figures carry (at most 4): 2 for 822,405,821.47, 0 for 64,711."""
    best = 0
    for v in values:
        if v is None:
            continue
        try:
            text = f"{float(v):.6f}".rstrip("0")
        except (TypeError, ValueError):
            continue
        if "." in text:
            best = max(best, min(4, len(text.split(".", 1)[1])))
    return best


def check_status(calc: "Calculated", printed: float | None) -> str | None:
    """How a computed figure stands against the figure the filing printed for the line.

    "agrees": equal to the printed precision. "agrees_within_rounding": apart by no more than one
    printed rounding step per row that feeds it (each part and the printed total itself, as the
    structural checks allow: `structural_checks._check`, `tol_per_row`) — never less than the half
    unit the downloads always allowed. "differs": further apart than that. None with no printed
    figure. ONE rule for every surface that shows the check, so a download cannot mark CHECK FAILS
    on a total its structural check passes (review G2: OMV's operating profit 3,109 against a
    printed 3,110, its ten parts each rounded).
    """
    if printed is None or calc is None or calc.value is None:
        return None
    values = [printed, *(c.value for c in calc.components)]
    step = 10.0 ** -_printed_decimals(values)
    diff = abs(float(printed) - float(calc.value))
    if diff <= step / 2:
        return "agrees"
    rows = 1 + sum(1 for c in calc.components if c.value is not None)
    if diff <= max(rows * step, 0.5) + 1e-9:
        return "agrees_within_rounding" if diff > 0.5 else "agrees"
    return "differs"


def _missing_required(rollup: dict, figure, out: dict, reported, overridden,
                      nil=None) -> list[str]:
    """The required parts of a rollup (``Rollup.required_children``) with no complete figure.

    A part is missing when it has no figure, or when it is itself a calculated line that is
    incomplete — unless an analyst answered for it, which settles it. A part listed in
    ``required_when_printed`` is required only where the filing prints one of its evidence keys.
    """
    required = rollup.get("required_children") or []
    when = rollup.get("required_when_printed") or {}
    missing: list[str] = []
    for entry in required:
        group = list(entry) if isinstance(entry, (list, tuple)) else [entry]
        evidence = [k for g in group for k in (when.get(g) or ())]
        if evidence and all(reported(k) is None for k in evidence):
            continue
        present = False
        for k in group:
            if figure(k) is None:
                # PRINTED NIL: the row is printed, this basis's column a dash (`_printed_nil`).
                if nil is not None and nil(k):
                    present = True
                    break
                continue
            sub = out.get(k)
            if (sub is not None and sub.missing_required
                    and not (overridden is not None and overridden(k))):
                continue
            present = True
            break
        if not present:
            missing.append(" | ".join(group))
    return missing


def evaluate(template_def: dict | None, reported, *, labels: dict[str, str] | None = None,
             prefer_calculated: bool = True, overridden=None,
             carved=None, swept=None, signed=None, nil=None,
             nil_total=None, below=None, below_part=None) -> dict[str, Calculated]:
    """Evaluate every calculated line for one (basis, period).

    ``reported(key)`` returns the figure the DOCUMENT gives for a canonical key — the extracted
    value, or an analyst's manual override where there is one. ``prefer_calculated`` decides what
    a nested rollup sees when it reaches another calculated line: True feeds it the computed
    figure (so the whole tree is consistent with the leaves), False feeds it the printed one
    (which is what a reported-vs-computed comparison has to measure against).
    """
    nodes = calculated_nodes(template_def)
    names = labels or node_labels(template_def)
    order, cyclic = _order(nodes)
    deductions = balance_sheet_deductions(template_def)
    out: dict[str, Calculated] = {}

    def figure(key: str) -> float | None:
        # A line an analyst has answered for is settled: their value is what the grid shows, so it
        # is what every total above it must be built from. Preferring the computation there would
        # accept the override on the line itself and ignore it one row up — the spread would show
        # a subtotal that its own components contradict.
        if overridden is not None and overridden(key):
            return reported(key)
        if prefer_calculated and key in out and out[key].computable:
            return out[key].value
        # A TOTAL THAT READ NO PART (U2) is published empty, but its PARENT still reads the printed
        # figure as that part's figure: the parent's formula has read a part. Measured the other way
        # (the part counted nil), a parent with no required parts became a WRONG partial sum — an
        # operating profit of -9,250 against 40,750 where the gross profit is printed alone.
        return reported(key)

    for key in order:
        rollup = nodes[key].get("rollup") or {}
        op = str(rollup.get("op") or SUM).lower()
        calc = Calculated(canonical_key=key, op=op, cycle=key in cyclic)
        if calc.cycle:
            out[key] = calc
            continue
        reported_total_key = rollup.get("reported_total_key")
        reported_total = reported(reported_total_key) if reported_total_key else None
        reported_total_op = str(rollup.get("reported_total_op") or SUM).lower()
        total: float | None = reported_total
        children = rollup.get("children") or []
        if rollup.get("use_reported_total_components") and reported_total_key in nodes:
            children = [child for child in (nodes[reported_total_key].get("rollup") or {})
                        .get("children") or [] if child != key]
        # THE SECOND LAYOUT'S FORMULA. Where the filing prints none of the parts the primary
        # formula is anchored on, the line is computed from the fallback parts instead.
        fallback = rollup.get("fallback_children") or []
        anchors = rollup.get("fallback_when_absent") or []
        evidence = rollup.get("fallback_when_present") or []
        if (fallback and anchors and all(figure(a) is None for a in anchors)
                and (not evidence or any(figure(e) is not None for e in evidence))
                and any(figure(c) is not None for c in fallback)):
            children = list(fallback)
            op = str(rollup.get("fallback_op") or SUM).lower()
            calc.op = op
            calc.formula_used = "fallback"

        # MEMBERS WHOSE FIGURE IS A MAGNITUDE, not a signed amount. Every cost line in this
        # statement arrives negative because that is how the filing prints it and how `normalize`
        # reads it — but a line a SERVICE computes is written after `normalize` and carries the
        # magnitude it was assembled from. In a flat `sum` those two conventions cannot both be
        # right: a positive cost adds where its siblings subtract, so the total moves by twice
        # the figure. Declared per rollup, so the same concept can be a magnitude in a `sum` of
        # costs and stay untouched in the residual rollups that subtract it from a reported total.
        magnitude = set(rollup.get("cost_magnitude_children") or [])
        # A SWEPT RESIDUAL IS A SIGNED SUM, on a filing that prints its costs signed. The P&L's
        # Other Operating Expenses is a magnitude member, and on a mainland face — costs printed
        # unsigned — that is right for it as for its siblings. But on an HKEX face its figure is the
        # sum of every swept row at its PRINTED sign: costs in parentheses AND the gains swept beside
        # them. Where the gains win, the sum is positive, and spending it as a magnitude took it off
        # the total instead of adding it — twice the figure. MEASURED on Hon Kwok 2023/24 (prior
        # year): Others 91,059 (a 98,973 fair-value gain and a 26,979 share of an associate's
        # profit, less 34,893 of other expenses) entered the profit before tax as -91,059. The
        # filing's own costs say which convention holds: the members a concept claimed (not swept,
        # not carved) are all printed negative, so the swept sum keeps its sign.
        if swept is not None and magnitude:
            claimed = [figure(c) for c in children if c in magnitude and not swept(c)
                       and not (carved is not None and carved(c))]
            claimed = [v for v in claimed if v]
            if claimed and all(v < 0 for v in claimed):
                magnitude = {c for c in magnitude if not swept(c)}
        # A LINE THE FILING PRINTS SIGNED IS NOT A MAGNITUDE. A CAS face prints its costs unsigned
        # (销售费用 106,148,504.70), and for those spending the magnitude is right. But it prints its
        # impairment lines SIGNED and says so in the caption — 信用减值损失（损失以“-”号填列）: a loss is
        # negative and a REVERSAL is positive. Spent as a magnitude, a reversal was charged as a
        # loss, moving the total by twice the figure. MEASURED: 688008 prior 信用减值损失 +143,860.44
        # (profit before tax 287,720.88 short), 000709 current +27,075,719.69 (54,151,439.38), 301577
        # prior +2,593,872.42 (5,187,744.84). A printed loss enters at its printed (negative) sign,
        # which is what the magnitude rule gave it too, so only the reversal moves.
        if signed is not None and magnitude:
            magnitude = {c for c in magnitude if not signed(c)}
        counted_above = rollup.get("counted_above") or {}
        # How each part entered this total, per unit of its figure (+1 or -1): what a part printed
        # below it as its anchor is entered by (`added_below`).
        direction: dict[str, int] = {}
        for i, child in enumerate(children):
            # A FIGURE ALREADY INSIDE ITS SIBLINGS is not added again — in a sum or in a residual's
            # deductions alike. See ``CascadeRung.carved_from_face``.
            if carved is not None and carved(child):
                continue
            # A PART THE LAYOUT PRINTS BELOW THIS TOTAL is not inside it (`Rollup.counted_above`).
            if below is not None and child in counted_above and below(child, counted_above[child]):
                continue
            # In a `diff`, the first term is added and the rest subtracted.
            sign = -1 if reported_total is not None and reported_total_op == DIFF \
                else -1 if (op == DIFF and i > 0) else 1
            val = figure(child)
            # …AND ONLY ITS FIGURES PRINTED ABOVE, where some are printed below (`below_part`).
            if (val is not None and below_part is not None and child in counted_above):
                under = below_part(child, counted_above[child])
                if under is not None:
                    val = val - under
            component = Component(canonical_key=child, label=names.get(child, child),
                                  value=val, sign=sign, as_magnitude=child in magnitude)
            calc.components.append(component)
            # The absolute amount FIRST, then the sign the formula gives it, so a charge that
            # arrives as a magnitude is spent rather than credited back.
            contribution = component.contribution
            if contribution is not None:
                total = (sign * contribution if total is None
                         else total + sign * contribution)
                if val:
                    direction[child] = 1 if sign * contribution / val > 0 else -1
        # …AND IT IS INSIDE THE TOTAL THAT NAMES IT IN `added_below`, which adds it at its sign.
        # A cost the rollup spends as a magnitude (`cost_magnitude_children`) is spent here too
        # (fix-all r3 review R4); anything else is added at its sign, in a `diff` as in a `sum`.
        # fix-all r4 review R1: A PART OF ONE OF THIS TOTAL'S OWN PARTS (its anchor) ENTERS AS THE
        # ANCHOR DOES: it was printed under the anchor's row instead of inside it, so it is the
        # same kind of figure, spent or added the way the anchor's figure is. A credit printed
        # among the charges below the total expenses (Laurus Labs 2025-26 'Finance income (6.57)',
        # swept into the other expenses at its printed sign) reduces the charges as it would have
        # inside the total expenses, where spending it as a magnitude would charge it.
        for extra, anchor in (rollup.get("added_below") or {}).items():
            if below is None:
                continue
            if below(extra, anchor):
                val = figure(extra)
            else:
                val = below_part(extra, anchor) if below_part is not None else None
                if val is None:
                    continue
            sign = 1
            if anchor in direction:
                component = Component(canonical_key=extra, label=names.get(extra, extra),
                                      value=val, sign=direction[anchor], as_magnitude=False)
                calc.components.append(component)
                if component.contribution is not None:
                    total = (component.sign * component.contribution if total is None
                             else total + component.sign * component.contribution)
                continue
            component = Component(canonical_key=extra, label=names.get(extra, extra),
                                  value=val, sign=sign, as_magnitude=extra in magnitude)
            calc.components.append(component)
            if component.contribution is not None:
                total = (sign * component.contribution if total is None
                         else total + sign * component.contribution)
        # A TOTAL WHOSE PARTS ARE ALL PRINTED NIL IS NIL. The formula read no figure, but the
        # filing prints its parts - a dash in this column (`_printed_nil`) - so the formula's value
        # is 0, not "no part read". Delta Electronics 2025 prints '-' against every OCI row of the
        # company's 2024 column (p282), Dangote Cement 2024 against the company's OCI rows (p151):
        # each total OCI was published empty where the filing prints nil. Only where the total
        # itself is printed nil in this column as well (no figure here, one in the other basis).
        nil_read = False
        # The total itself is printed nil too: no figure in this column, a figure in another.
        if (total is None and not reported_total_key and nil_total is not None
                and calc.components and reported(key) is None and nil_total(key)
                and all(c.value is None for c in calc.components)
                and any(nil_total(c.canonical_key) for c in calc.components)):
            total, nil_read = 0.0, True
        # A RESIDUAL AGAINST A PRINTED FIGURE IS ROUNDED TO THE PRINTED PRECISION. Printed closing
        # cash less a roll-forward of figures printed to the cent is a whole number of cents; the
        # float arithmetic left -1.7e-07 on 688008 where the cash flow ties to the cent.
        if total is not None and reported_total is not None:
            total = round(total, _printed_decimals(
                [reported_total, *(c.value for c in calc.components)]))
            if not total:
                total = abs(total)          # a tie is 0, not "-0"
        calc.value = total
        # THE TOTAL OR SUBTOTAL THAT READ NO PART (U2). Not a line (reading a line IS its printed
        # figure), and not a line whose own printed figure is a term of its formula (Inventories:
        # printed inventories less the parts printed beside them).
        if (nodes[key].get("role") in ("subtotal", "total") and reported_total_key != key
                and not rollup.get("printed_alone_is_the_line") and not nil_read
                and children and all(comp.value is None for comp in calc.components)):
            calc.no_part_read = True
        # THE PARTS THE FORMULA IS DEFINED BY (``Rollup.required_children``). Asked only of a
        # formula that read at least one part: where nothing was read, nothing is computed, and
        # a line the filing prints as one figure is that figure (a total liabilities printed with
        # no section read under it is not a partial sum).
        calc.missing_required = (_missing_required(rollup, figure, out, reported, overridden, nil)
                                 if total is not None else [])
        # A PART THAT IS ITSELF INCOMPLETE MAKES THIS LINE INCOMPLETE (U1, review G1/F3). The part
        # is published empty, so its partial sum is not a figure any total may be built on — not
        # only a parent that lists it as required. MEASURED on the d5f3a1a runs: MediaTek's gross
        # profit lacks its cost of sales and its partial sum (revenue alone, 595,965,682) entered
        # the operating profit shown, 109,414,384 against a printed 103,469,695; Nornickel's the
        # same, 17,701 against 3,938. The parent is now empty too, and its card names the part
        # the chain is missing.
        if INCOMPLETE_FORMULA_SHOWS == "empty" and total is not None:
            for comp in calc.components:
                sub = out.get(comp.canonical_key)
                if (comp.value is None or sub is None or not sub.missing_required
                        or (overridden is not None and overridden(comp.canonical_key))):
                    continue
                for m in sub.missing_required:
                    if m not in calc.missing_required:
                        calc.missing_required.append(m)
        # A parent-minus-components residual is not valid when one of its declared deductions is
        # absent. Missing disclosure is not zero unless the source explicitly says so. Where the
        # rollup NAMES its required parts, those are the ones that must be present: the others are
        # nil where the filing does not print them (a statement with no exchange-rate line).
        requires_complete = reported_total is not None or nodes[key].get("role") == "line"
        if requires_complete and rollup.get("required_children"):
            complete = not calc.missing_required
        else:
            complete = not requires_complete or all(component.value is not None
                                  for component in calc.components)
        calc.computable = total is not None and complete
        # A RESIDUAL AGAINST ANOTHER LINE'S PRINTED FIGURE HAS NO VALUE WHERE THAT FIGURE IS NOT
        # PRINTED. Without the anchor the arithmetic falls back to adding the parts, and that is
        # a different line: the unexplained adjustment to cash became the computed closing cash.
        if reported_total_key and reported_total_key != key and reported_total is None:
            calc.computable = False
        # A SECTION'S CATCH-ALL IS NEVER THE SECTION'S PRINTED TOTAL LESS ITS OTHER LINES. That plug
        # (`use_reported_total_components`) would make the section total equal its printed figure
        # by construction and hide the check the printed figure is for; the catch-all is the sum of
        # the printed rows swept into it, each a part (`stages.residual`). Measured: on the 86
        # stored runs the plug computed in no slot (it needs every other line of the section), so
        # this guard moves nothing and keeps it that way.
        if rollup.get("use_reported_total_components"):
            calc.computable = False
        # A LINE THAT IS ITS OWN PRINTED FIGURE LESS ITS PARTS (`reported_total_key` is the line,
        # `reported_total_op: diff`) HAS NOTHING TO COMPUTE WHERE THE FILING PRINTS NO FIGURE FOR IT.
        # The parts are then lines of their own, and the "sum" left over is not this line: Cash
        # Equivalents is "printed cash equivalents less pledged deposits", and with no cash
        # equivalents printed it became the pledged deposits themselves — counted a second time in
        # total current assets, and taken out of Cash in Hand and at Banks a second time as well.
        # MEASURED on 佳明 2025/26 (p63): pledged deposits 135,199 became Cash Equivalents 135,199
        # and Cash in Hand and at Banks -246,103 (24,295 printed); China SCE 2023 (p103) the same
        # with restricted cash 1,564,401; BYD Electronic 2024 by its pledged deposits 50. A SUBTOTAL
        # keeps the sum of its parts — 1966 prints no inventories line, and Inventories is its
        # properties under development plus completed properties for sale.
        if (calc.computable and reported_total is None and reported_total_key == key
                and reported_total_op == DIFF and nodes[key].get("role") == "line"):
            calc.computable = False
        # …AND A BALANCE-SHEET LINE ITS PARTS TAKE BELOW ZERO IS NOT ITS FIGURE. A balance is not
        # negative; a diff that makes it so has subtracted parts the printed row does not hold.
        # MEASURED on Far East Horizon 2024 (p174): current restricted deposits 1,100,401 less the
        # non-current restricted deposits printed on a row of their own came to -8,507,714. The
        # printed figure stands, as a cascade rung computing below zero is refused.
        if (calc.computable and reported_total is not None and reported_total_key == key
                and reported_total_op == DIFF and nodes[key].get("role") == "line"
                and key.startswith(("bs_ca__", "bs_nca__", "bs_cl__", "bs_ncl__"))
                and float(reported_total) > 0 and float(total) < 0):
            calc.computable = False
        # A BALANCE-SHEET SUBTOTAL OF DEDUCTIONS ALONE IS NOT ITS FIGURE. Net Trade Receivables is
        # gross + allowance, and where the gross is not disclosed the allowance alone is not the
        # net receivable — it was published as one once the allowance was answered and the gross
        # was not: -81 on Grand Ming, -3,068 on PetroChina, -1,637,436 on Far East Horizon. Where
        # the template gives a subtotal a base and NONE of its base children is disclosed, the
        # subtotal is not computed, and the figure the filing (or the model) gives it stands. Only
        # the balance sheet's deductions: on the P&L an expense alone is a figure.
        if calc.computable and op == SUM and reported_total is None:
            bases = [c for c in calc.components if c.canonical_key not in deductions]
            if (bases and len(bases) < len(calc.components)
                    and all(c.value is None for c in bases)):
                calc.computable = False
        # A LINE WHOSE PARTS ARE ONLY PARTLY DISCLOSED — net fixed assets, the one plain rollup on a
        # `line` (gross fixed assets + accumulated depreciation). A face that prints net figures
        # discloses no accumulated depreciation, so the line was never computable; and what it fell
        # back to lost the parts printed beside it. Each face line is a separate figure, so:
        #
        #   * the line is not printed, but parts are (1966 prints its fixed assets only by class):
        #     the line is the sum of the parts disclosed;
        #   * the line is printed AND parts are printed as lines of their own (a mainland 固定资产,
        #     with 在建工程 and 使用权资产 below it): the line is the printed figure plus those
        #     parts — unless they already add up to it, in which case the printed figure stands.
        #
        # MEASURED: 000709 non-current assets 175.5bn against a printed 203.7bn, short by exactly
        # 在建工程 + 使用权资产 (28.25bn); 688008, 300319 and 1966 short by their gross figure too.
        #
        # NOT FOR A LINE WHOSE PARTS ARE INSIDE ITS PRINTED FIGURE (`parts_of_printed`). A 10-K's
        # comprehensive-income block prints its net change AND the change and reclassification it
        # is made of, so a part beside it is not a figure of its own to add: with one part unread,
        # the printed net change stands and the line is not computed. Added to it, Apple FY2025's
        # hedges read 637 + 849 = 1,486 against a printed 637, and every total above them moved.
        if (not calc.computable and total is not None and reported_total is None
                and nodes[key].get("role") == "line" and not reported_total_key
                and not rollup.get("parts_of_printed")):
            own = reported(key)
            if own is None:
                calc.value, calc.computable = total, True
            elif abs(float(own) - float(total)) > _PARTS_TOLERANCE:
                calc.value, calc.computable = float(own) + float(total), True
                calc.components.insert(0, Component(canonical_key=key,
                                                    label=names.get(key, key) + " (printed)",
                                                    value=float(own)))
        # A TOTAL WHOSE ONLY PARTS READ ARE NIL, WHERE ITS PRINTED FIGURE IS NOT, READ NO PART (U2,
        # review R6). A nil part read beside parts that were not read is not the formula's value:
        # UCB 2025 (p.192) reads only its non-controlling interests, printed 0, and total equity
        # showed 0 against a printed 10,867. It is published empty with the printed figure as its
        # check, exactly as a total none of whose parts has a figure.
        if (nodes[key].get("role") in ("subtotal", "total") and not reported_total_key
                and not rollup.get("printed_alone_is_the_line") and not calc.no_part_read
                and calc.components
                and all(not comp.value for comp in calc.components)
                and any(comp.value is not None for comp in calc.components)
                and not (overridden is not None and any(overridden(comp.canonical_key)
                                                        for comp in calc.components))):
            own = reported(key)
            if own is not None and abs(float(own)) > _PARTS_TOLERANCE:
                calc.no_part_read = True
                calc.computable = False
                calc.missing_required = []
        # A SUBTOTAL WHOSE PARTS READ ARE THE ROWS PRINTED UNDER ITS OWN ROW IS COMPUTED FROM THEM
        # (fix-all r4, the user's answer: "it has to be computed from its sub line items if there
        # are sub line items"). 688008's parent company prints 财务费用 42,877,347.66 and under it
        # 其中：利息费用 2,488.81 and 利息收入 39,890,021.63: Net Interest is their formula,
        # 39,887,532.82, and the printed 财务费用 is its check. It is never left empty because its
        # parts are 其中 rows, never replaced by its printed figure, and never decided by comparing
        # the two (review R4). The rest of the printed row is everything in it beyond its 其中 rows,
        # whatever its kind; where no page breaks it out it is read by no line, so the totals above
        # miss print by it and their checks say so. It can be large: 000709's parent company
        # leaves 1,244,789,651.61 outside every line, 75% of its printed PBT. No parent-company
        # note splits it; the consolidated note puts the consolidated rest mostly in 其他
        # (1,605,313,780.85, against exchange differences of -2,817,711.08), a row the
        # consolidated column files inside Net Interest. Taking the rest as a part would be the
        # subtotal's printed figure less its parts, the plug the rulebook forbids
        # (`residual_framework.sweep.plug_behaviour`). The rows stay flagged (`OF_WHICH_FLAG`) as
        # information; no figure reads the flag.
        out[key] = calc
    for key in cyclic:
        if key in out:
            out[key].cycle = True
    return out
