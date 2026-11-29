"""Export renderers — formatted Excel (.xlsx) and JSON.

Excel is produced with openpyxl: a statement-shaped workbook (one sheet per statement in
the template, with sections / subtotals / totals, consolidated + standalone columns, a
confidence column and note references) plus Note details / Ratios / Disclosures sheets.
Values are written as literals with their source cell/page recorded; subtotal and total
rows are styled and, for the demo workbook, carry the template's figures.
"""
from __future__ import annotations

import io
import json
import re
from collections import Counter

from app.sample.demo import CONF_PCT
from app.services.periods import CURRENT, PRIOR, concept_value, split_current_prior, summable
from app.services.review_lines import is_statement_line
from app.services.review_state import shown_score

# ── TEXT A WORKBOOK CAN HOLD ──────────────────────────────────────────────────────────────────────
#
# THE CONTROL CHARACTERS AN .XLSX CANNOT STORE. A PDF's text layer maps some glyphs to C0 control
# codes (a bullet drawn from a symbol font comes out as BEL, \x07; a tab leader as BACKSPACE, \x08),
# and a disclosure snippet or a caption lifted from that text carries them into the export.
# openpyxl refuses such a string in a CELL (IllegalCharacterError: the whole default download was an
# HTTP 500 on 7 of the 50 country filings — ae, au, cz, fr, gb, ru, se, every one from a disclosure
# snippet) and writes it unchecked into a COMMENT, which leaves a workbook Excel calls corrupt. The
# set is openpyxl's own ILLEGAL_CHARACTERS_RE (\x00-\x08, \x0b, \x0c, \x0e-\x1f); tab, line feed and
# carriage return are legal and kept. Each is replaced by a space: it stood between two words.
_XL_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def xl_text(value):
    """`value` with the characters a workbook cannot hold replaced by a space; non-text unchanged."""
    return _XL_ILLEGAL.sub(" ", value) if isinstance(value, str) else value


def xl_clean(obj):
    """A copy of `obj` (dicts, lists, tuples, strings) with every string passed through `xl_text`.

    Applied ONCE at the entry of each workbook builder, to everything the builder is handed —
    rows, disclosures, note details, the narrative, the file name — so no cell and no comment
    written below can carry a character the file format refuses, whichever field it came from."""
    if isinstance(obj, str):
        return xl_text(obj)
    if isinstance(obj, dict):
        return {k: xl_clean(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [xl_clean(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(xl_clean(v) for v in obj)
    return obj


# ── WHAT THE FIGURES ARE IN ────────────────────────────────────────────────────────────────────
#
# EVERY DOWNLOAD SAYS WHAT UNIT ITS FIGURES ARE IN, AND SAYS SO WHEN IT DOES NOT KNOW. The workbook
# used to print "Amounts in {currency} {scale}" only when a scale was detected and to print nothing
# at all otherwise (9 of 50 country filings), and "Amounts in million" with no currency read exactly
# like a complete statement of the unit (13 of 50). The CSV, the flat workbook and the JSON carried
# no unit at all. Detection is not this module's (`stages.normalize`); stating what was and was not
# detected, and where it was read, is.
_UNITS_TR = {
    "Amounts in": {"zh": "金额单位：", "ar": "المبالغ بـ", "fr": "Montants en"},
    "currency not detected": {"zh": "未识别币种", "ar": "العملة غير محددة",
                              "fr": "devise non détectée"},
    "no scale was detected: the figures are as printed": {
        "zh": "未识别数量单位：数字按报表列示", "ar": "لم يُحدد المقياس: الأرقام كما طُبعت",
        "fr": "aucune échelle détectée : montants tels qu'imprimés"},
    "Units not detected: the figures are as the filing prints them.": {
        "zh": "未识别金额单位：数字按报表列示。",
        "ar": "لم تُحدد الوحدات: الأرقام كما يطبعها المستند.",
        "fr": "Unités non détectées : les montants sont tels que le document les imprime."},
    "as read on": {"zh": "读自", "ar": "كما قُرئت في", "fr": "lu en"},
    "converted from": {"zh": "换算自", "ar": "محوّلة من", "fr": "converti depuis"},
}


_PLAIN_UNITS = {"units", "unit", "ones", "absolute", "as reported"}


def units_caption(source_units: dict | None, target: str | None = None, *, locale: str = "en",
                  page_label: str | None = None) -> tuple[str, bool]:
    """``(text, complete)``: the line every download states its unit with.

    `complete` is False when the currency or the scale was not detected — the workbook prints the
    line in amber then. `target` is the unit the reader asked the figures in (`units_scale`);
    `page_label` names the page the unit was read on, so a reader can check it against the paper.
    """
    def L(s: str) -> str:
        return _UNITS_TR.get(s, {}).get(locale, s)

    src = source_units or {}
    ccy = str(src.get("currency") or "").strip()
    scale = str(src.get("units_label") or "").strip()
    _factor, shown = units_scale(src, target)
    shown = str(shown or "").strip()
    # A STATED SCALE OF ONE ("单位：元", "(Expressed in RMB Yuan)", "Amount in Taka") is a complete
    # units line — the currency alone. Detection records it as `units_label` "units" (lane E's
    # `_statement_unit` already tells it apart from no declaration at all).
    stated = scale
    if scale.lower() in _PLAIN_UNITS:
        scale = "-"
        shown = "" if shown.lower() in _PLAIN_UNITS else shown
    if not ccy and not scale:
        return L("Units not detected: the figures are as the filing prints them."), False
    missing = []
    if not ccy:
        missing.append(L("currency not detected"))
    if not scale:
        missing.append(L("no scale was detected: the figures are as printed"))
    text = " ".join(x for x in (L("Amounts in"), ccy, shown or scale) if x and x != "-")
    if target and scale and shown and shown != scale:
        # The "-" only suppresses the scale word in the caption's own unit; a conversion names
        # the unit it converted from (review R3: "converted from -" on every CAS filing).
        text += f" ({L('converted from')} {' '.join(x for x in (ccy, stated) if x)})" \
            if scale == "-" else f" ({L('converted from')} {scale})"
    if missing:
        text += " — " + "; ".join(missing)
    if page_label and (ccy or scale):
        text += f" ({L('as read on')} {page_label})"
    return text, not missing


def units_block(source_units: dict | None, target: str | None = None,
                page_label: str | None = None) -> dict:
    """The unit as the JSON export carries it: what was detected, what the figures are written in."""
    src = source_units or {}
    factor, shown = units_scale(src, target)
    text, complete = units_caption(src, target, page_label=page_label)
    return {"currency": src.get("currency") or None, "scale_detected": src.get("units_label") or None,
            "scale_factor_detected": src.get("scale_factor"), "written_in": shown or None,
            "conversion_factor": factor, "read_on": page_label, "complete": complete,
            "caption": text}


# ── THE PRINTED FIGURE IS THE CHECK ON THE COMPUTED ONE ───────────────────────────────────────────
#
# A total or subtotal the template computes keeps the value its formula computes from its parts;
# what the filing printed for it is the CHECK (the user's rule — never shown in its place). Every
# download carries the check beside the figure, from this one evaluation, so no two of them can
# disagree about which totals hold: the statement workbook in a Check column and on the cell, the
# flat workbook and the CSV beside the printed row, the JSON as a list.
CHECK_AGREES, CHECK_DIFFERS = "agrees", "differs"
# APART BY NO MORE THAN THE PRINTED ROUNDING: one printed step per row that feeds the total, the
# allowance the structural checks give (`rollups.check_status`). Not marked, and not counted as a
# figure that agrees exactly.
CHECK_ROUNDING = "agrees_within_rounding"
CHECK_NOT_PRINTED, CHECK_INCOMPLETE = "not_printed", "incomplete"
# A TOTAL OR SUBTOTAL WHOSE FORMULA READ NO PART (U2, `rollups.withheld` "unread"): published
# empty, and the printed figure is carried as its check with nothing computed to hold it against.
CHECK_UNREAD = "unread"
# The statuses whose cell is marked (fill + comment): the printed figure contradicts the computed
# one, or there is no computed figure to show.
CHECK_MARKED = ("differs", "incomplete", "unread")


def calculated_checks(template_def: dict | None, rows: list[dict], bases: list[str] | None = None,
                      locale: str = "en") -> list[dict]:
    """One entry per calculated template line and (basis, period) with a computed figure:
    the computed value and its formula, the printed figure, the difference and the status
    (`agrees`, `differs`, `not_printed`; `incomplete` where the formula lacks a part it needs —
    `rollups.Calculated.missing_required`, where the rollups carry it; `unread` for a total whose
    formula read no part but whose printed figure exists, `rollups.withheld`). A line an analyst
    answered is settled and is not checked."""
    if not template_def:
        return []
    from app.services.periods import printed_check
    from app.services.rollups import check_status, evaluate_rows, node_roles, withheld

    roles = node_roles(template_def)
    by_key: dict[str, list[dict]] = {}
    for r in rows:
        if r.get("canonical_key"):
            by_key.setdefault(r["canonical_key"], []).append(r)
    out: list[dict] = []
    for b in bases or _bases_present(rows):
        for p in (CURRENT, PRIOR):
            for key, c in evaluate_rows(template_def, rows, b, p, locale).items():
                group = by_key.get(key) or []
                if any(r.get("edited") for r in group):
                    continue
                # ONE printing of the total is its check (`periods.printed_check`).
                printed = printed_check(group, b, p, roles.get(key)) if group else None
                if not c.computable or c.value is None or withheld(c) == "unread":
                    if printed is not None and withheld(c) == "unread":
                        out.append({"canonical_key": key, "basis": b, "period": p,
                                    "computed": None, "formula": None, "printed": printed,
                                    "difference": None, "status": CHECK_UNREAD,
                                    "missing_parts": []})
                    continue
                missing = list(getattr(c, "missing_required", None) or [])
                if missing:
                    status = CHECK_INCOMPLETE
                elif printed is None:
                    status = CHECK_NOT_PRINTED
                else:
                    status = check_status(c, printed)
                out.append({"canonical_key": key, "basis": b, "period": p,
                            "computed": c.value, "formula": c.formula, "printed": printed,
                            "difference": (None if printed is None else printed - c.value),
                            "status": status, "missing_parts": missing})
    return out


def _check_text(c: dict, slot: str = "") -> str:
    """One check as a reader of a cell or a column reads it."""
    head = f"{slot}: " if slot else ""
    if c["status"] == CHECK_AGREES:
        return f"{head}printed {c['printed']:,.0f} agrees with the computed figure"
    if c["status"] == CHECK_ROUNDING:
        return (f"{head}printed {c['printed']:,.0f} agrees with the computed figure "
                f"{c['computed']:,.0f} within the printed rounding")
    if c["status"] == CHECK_DIFFERS:
        return (f"{head}CHECK FAILS — computed {c['computed']:,.0f}, printed {c['printed']:,.0f} "
                f"(difference {c['difference']:,.0f})")
    if c["status"] == CHECK_INCOMPLETE:
        return (f"{head}not computed — the formula is missing "
                f"{', '.join(c.get('missing_parts') or ['a part'])}")
    if c["status"] == CHECK_UNREAD:
        return (f"{head}not computed — none of the parts this total adds has a figure; "
                f"printed {c['printed']:,.0f}")
    return f"{head}computed {c['computed']:,.0f}; the filing prints no figure to check it against"


def checks_by_slot(checks: list[dict] | None) -> dict[tuple[str, str, str], dict]:
    return {(c["canonical_key"], c["basis"], c["period"]): c for c in (checks or [])}


# ── WHICH FIGURES ARE IN REVIEW, IN EVERY DOWNLOAD ───────────────────────────────────────────────
_REVIEW_FILL = "F8CBAD"          # a figure in review (the check's own fill is `_CHECK_FILL`)
_CHECK_FILL = "FFE699"           # a computed figure the printed one contradicts


def _in_review(v: dict | None) -> bool:
    return bool((v or {}).get("in_review"))


def _review_why(v: dict) -> str:
    return ", ".join(str(w) for w in (v.get("review_reasons") or ())) or "in review"

# Statement titles for the formatted export, localized like the rest of the app. Line-item
# labels come from the TEMPLATE's label_i18n, so the export is fully template-driven.
_STMT_TITLE = {
    "balance_sheet": {"en": "Balance Sheet", "zh": "资产负债表", "ar": "الميزانية العمومية",
                      "fr": "Bilan"},
    "profit_and_loss": {"en": "Profit & Loss", "zh": "利润表", "ar": "الأرباح والخسائر",
                        "fr": "Compte de résultat"},
    "cash_flow": {"en": "Cash Flow", "zh": "现金流量表", "ar": "التدفقات النقدية",
                  "fr": "Flux de trésorerie"},
}
_STMT_SHEET = {"balance_sheet": "Balance Sheet", "profit_and_loss": "Profit & Loss",
               "cash_flow": "Cash Flow"}
_BASIS_LABEL = {
    "consolidated": {"en": "Consolidated", "zh": "合并", "ar": "موحّد", "fr": "Consolidé"},
    "standalone": {"en": "Standalone", "zh": "单独", "ar": "مستقل", "fr": "Individuel"},
}
_COL = {
    "Line item": {"zh": "项目", "ar": "البند", "fr": "Poste"},
    "Note": {"zh": "附注", "ar": "إيضاح", "fr": "Note"},
    "Current": {"zh": "本期", "ar": "الحالية", "fr": "Actuel"},
    "Prior": {"zh": "上期", "ar": "السابقة", "fr": "Précédent"},
    "Conf": {"zh": "置信度", "ar": "الثقة", "fr": "Conf."},
    "Source": {"zh": "来源", "ar": "المصدر", "fr": "Source"},
    "Value": {"zh": "金额", "ar": "القيمة", "fr": "Montant"},
}


def _col(term: str, locale: str) -> str:
    return term if locale == "en" else _COL.get(term, {}).get(locale, term)


# The validation banner's vocabulary. A sheet that says nothing was checked has to say it in the
# reader's language, or the one warning on the workbook is the one line they cannot read.
_EXPORT_TR = {
    "Validation status is unknown for this export.": {
        "zh": "本次导出的校验状态未知。", "ar": "حالة التحقق غير معروفة لهذا التصدير.",
        "fr": "Le statut de validation est inconnu pour cet export."},
    "No template relations were checked on this filing.": {
        "zh": "本报表未执行任何模板关系校验。",
        "ar": "لم يتم التحقق من أي علاقات في القالب لهذا الملف.",
        "fr": "Aucune relation du modèle n'a été vérifiée sur ce dépôt."},
    "A blocking rule could not be enforced on this filing.": {
        "zh": "本报表存在无法执行的阻断性规则。",
        "ar": "تعذّر تطبيق قاعدة مانعة على هذا الملف.",
        "fr": "Une règle bloquante n'a pu être appliquée à ce dépôt."},
    "The template declares no relations for this filing, so none was checked.": {
        "zh": "模板未为本报表声明任何关系，因此未做校验。",
        "ar": "لا يعلن القالب أي علاقات لهذا الملف، فلم يتم التحقق من شيء.",
        "fr": "Le modèle ne déclare aucune relation pour ce dépôt : rien n'a été vérifié."},
    "No template relation could be evaluated — nothing here is validated.": {
        "zh": "没有任何模板关系可被评估——此处内容均未经校验。",
        "ar": "لم يكن بالإمكان تقييم أي علاقة في القالب — لا شيء هنا مُتحقَّق منه.",
        "fr": "Aucune relation du modèle n'a pu être évaluée — rien ici n'est validé."},
    "of": {"zh": "/", "ar": "من", "fr": "sur"},
    "relations checked did not hold; see the review queue.": {
        "zh": "项已校验的关系不成立；请见审核队列。",
        "ar": "علاقة تم التحقق منها لم تتحقق؛ راجع قائمة المراجعة.",
        "fr": "relations vérifiées ne tiennent pas ; voir la file de revue."},
    "relations could be checked; the rest were not evaluable.": {
        "zh": "项关系可被校验；其余无法评估。",
        "ar": "علاقة أمكن التحقق منها؛ الباقي غير قابل للتقييم.",
        "fr": "relations ont pu être vérifiées ; les autres n'étaient pas évaluables."},
    # A pass that rested on lines taken as nil (coverage's `passed_assumed_zero`).
    "relations held only with lines the filing does not print taken as zero.": {
        "zh": "项关系仅在将报表未列报的项目按零计时成立。",
        "ar": "علاقة لم تصح إلا بعدّ البنود التي لا يطبعها المستند صفرًا.",
        "fr": "relations ne tiennent qu'en comptant nuls les postes que le document n'imprime pas."},
    "relations checked held.": {
        "zh": "项已校验的关系成立。", "ar": "علاقة تم التحقق منها وتحققت.",
        "fr": "relations vérifiées tiennent."},
    "Validation": {"zh": "校验", "ar": "التحقق", "fr": "Validation"},
    # The pages a run did not read (services/unread_pages.py), named in the caption.
    "page was not read:": {"zh": "页未读取：", "ar": "صفحة لم تُقرأ:",
                           "fr": "page n'a pas été lue :"},
    "pages were not read:": {"zh": "页未读取：", "ar": "صفحات لم تُقرأ:",
                             "fr": "pages n'ont pas été lues :"},
    "left out of the page selection": {"zh": "已从页面选择中排除",
                                       "ar": "مستبعدة من اختيار الصفحات",
                                       "fr": "exclue de la sélection de pages"},
    "its section is switched off": {"zh": "所属部分已关闭", "ar": "قسمها موقوف",
                                    "fr": "sa section est désactivée"},
    "scanned and OCR is off": {"zh": "扫描页，OCR 已关闭", "ar": "ممسوحة ضوئيًا وOCR مُعطّل",
                               "fr": "numérisée et l'OCR est désactivé"},
    "scanned and no OCR engine is set up": {"zh": "扫描页，未配置 OCR 引擎",
                                            "ar": "ممسوحة ضوئيًا ولا يوجد محرك OCR مُعدّ",
                                            "fr": "numérisée et aucun moteur OCR n'est configuré"},
    "and {n} more": {"zh": "等另外 {n} 页", "ar": "و{n} أخرى", "fr": "et {n} autres"},
}

# Why a page was not read, as the caption says it. `scanned_no_ocr` splits on whether OCR is
# switched off or no engine is set up, because the remedy differs.
_UNREAD_REASON = {
    "out_of_scope": "left out of the page selection",
    "section_off": "its section is switched off",
    ("scanned_no_ocr", "off"): "scanned and OCR is off",
    ("scanned_no_ocr", "none"): "scanned and no OCR engine is set up",
}
_UNREAD_PAGES_LISTED = 8


def unread_caption(unread: list[dict] | None, locale: str = "en") -> str | None:
    """One sentence naming the pages a run did not read, grouped by why — or None when it read
    every page it meant to. "3 pages were not read: p.41, p.42 scanned and OCR is off; p.7 left out
    of the page selection." A long list names the first pages of each reason and counts the rest."""
    from app.services.unread_pages import page_label

    entries = [e for e in (unread or []) if isinstance(e, dict)]
    if not entries:
        return None

    def L(s: str) -> str:
        return _EXPORT_TR.get(s, {}).get(locale, s)

    groups: dict[str, list[str]] = {}
    for e in entries:
        reason = str(e.get("reason") or "")
        phrase = _UNREAD_REASON.get(reason) or _UNREAD_REASON.get(
            (reason, str(e.get("ocr") or "none"))) or reason
        groups.setdefault(phrase, []).append(page_label(e))
    clauses = []
    for phrase, pages in groups.items():
        listed = ", ".join(pages[:_UNREAD_PAGES_LISTED])
        rest = len(pages) - _UNREAD_PAGES_LISTED
        if rest > 0:
            listed += " " + L("and {n} more").replace("{n}", str(rest))
        clauses.append(f"{listed} {L(phrase)}")
    head = L("page was not read:") if len(entries) == 1 else L("pages were not read:")
    return f"{len(entries)} {head} " + "; ".join(clauses) + "."


def _prov_str(prov: dict | None) -> str:
    """The source citation written into the workbook and the JSON — the same string the screen
    shows, from the same field, deliberately.

    It names the folio PRINTED on the page when the filing printed one, falling back to the sheet
    position. An exported citation travels further than an on-screen one: it is read by someone who
    has the PDF and not the app, so the only number that helps them is the one on the paper. Kept
    character-for-character identical to ``api.routes.documents._prov_label`` — a workbook that
    cites a page differently from the screen it was exported from is a support call.
    """
    if not prov:
        return ""
    if prov.get("source_kind") == "spreadsheet" and prov.get("sheet"):
        return f"{prov['sheet']}!{prov.get('cell', '')}"
    folio = prov.get("printed_page")
    if folio:
        return f"p.{folio}"
    return f"p.{(prov.get('page_index', 0) or 0) + 1}"


# AN EXCEL COMMENT HOLDS 32,767 CHARACTERS. A related-party chapter quoted whole can pass that, so
# the comment is cut here and says so; the JSON export carries the disclosure uncut.
_COMMENT_MAX = 30000


def disclosure_text(row: dict | None) -> str | None:
    """A line's disclosure as a reader of the export sees it (see `services.line_disclosure`):
    every amount its figure was added up from — period, category, caption, note and page — then
    the note text itself, quoted as the filing prints it. None for a row that carries none."""
    disclosure = (row or {}).get("disclosure") or {}
    items = disclosure.get("items") or []
    notes = disclosure.get("notes") or []
    if not items and not notes:
        return None
    out: list[str] = []
    if items:
        out.append(f"Added up from {len(items)} amount{'s' if len(items) != 1 else ''}:")
        for it in items:
            where = ", ".join(x for x in (
                f"note {it['note']}" if it.get("note") else "", _prov_str(it.get("provenance"))) if x)
            caption = " — " + " · ".join(x for x in (it.get("group"), it.get("caption")) if x) \
                if (it.get("group") or it.get("caption")) else ""
            out.append(f"{str(it.get('period') or '').title()} · {it.get('category')}{caption}"
                       f"{f' ({where})' if where else ''}: {it.get('amount')}")
    if notes:
        out.append("")
        out.append("As the filing prints it:")
        for n in notes:
            pages = ", ".join(f"p.{p + 1}" for p in (n.get("pages") or []))
            head = " ".join(x for x in (n.get("note") or "", n.get("title") or "") if x)
            out.append(f"[{head}{f' · {pages}' if pages else ''}] {n.get('text') or ''}"
                       f"{' …' if n.get('truncated') else ''}")
    text = "\n".join(out)
    return text if len(text) <= _COMMENT_MAX else text[:_COMMENT_MAX] + " … (cut; the JSON export carries it whole)"


def _netting_block(rows: list[dict], netting_rules: list | None) -> list[dict]:
    if not netting_rules:
        return []
    from app.services.netting import compute_netting

    cur = compute_netting(rows, netting_rules, basis="consolidated", period="current")
    prior = compute_netting(rows, netting_rules, basis="consolidated", period="prior")
    out = []
    for key, c in cur.items():
        out.append({**c, "prior_net": prior.get(key, {}).get("net")})
    return out


def build_rows_json(rows: list[dict], *, filename: str, disclosures: list[dict] | None = None,
                    note_details: list[dict] | None = None, reconciliation: list[dict] | None = None,
                    locale: str = "en", credit_narrative: dict | None = None,
                    netting_rules: list | None = None, coverage: dict | None = None,
                    template_def: dict | None = None, units: dict | None = None,
                    checks: list[dict] | None = None) -> bytes:
    """JSON export of a REAL extraction: every line item with its mapping, confidence, any
    edited formula, and the exact source location of each value (sheet/cell or page/bbox),
    plus a derived-analysis block (ratios / disclosures / credit) and the note detail +
    reconciliation — so the JSON carries the same information the UI and the Excel show."""
    from app.services.derived import build_credit_analysis, compute_ratios, localize_disclosures

    from app.services.rollups import node_labels

    labels = node_labels(template_def, locale) if template_def else {}
    disc = localize_disclosures(disclosures or [], locale)
    credit = build_credit_analysis(rows, disc, locale=locale)
    if credit_narrative and credit_narrative.get("text"):
        credit = {**credit, "narrative": credit_narrative}

    payload = {
        "source_document": filename,
        # WHAT THE FIGURES ARE IN — the currency and scale detected, what they are written in, and
        # whether either was not detected (`units_block`). A machine reader had no unit at all.
        "units": units,
        "line_item_count": len(rows),
        "line_items": [
            {
                "source_label": r.get("source_label"),
                "canonical_key": r.get("canonical_key"),
                "note": r.get("note"),
                "mapping_method": r.get("mapping_method"),
                # The line's one score as a row-level reader shows it: its weakest figure's where
                # a figure carries its own (`services.review_state.shown_score`).
                "mapping_confidence": shown_score(r),
                "flags": r.get("flags") or [],
                "formula": r.get("formula"),
                "edited": bool(r.get("edited")),
                # What a sum of note transactions was added up from, and the note text quoted.
                **({"disclosure": r["disclosure"]} if r.get("disclosure") else {}),
                # WHICH FIGURES ARE IN REVIEW, per slot, and whether the caption itself is in
                # doubt (every slot) — `services.review_state.annotate`, where the rows carry it.
                **({"review_slots": r.get("review_slots") or [],
                    "review_row": bool(r.get("review_row"))} if "review_slots" in r else {}),
                "values": [
                    {"period": v.get("period_label"), "basis": v.get("basis"),
                     "value": v.get("value"), "source": _prov_str(v.get("provenance")),
                     # What a figure that is not money is in — "USD per share", "shares
                     # (thousands)" — where the document's units would mislabel it.
                     **({"measure": v["measure"], "unit": v.get("unit")} if not_money(v) else {}),
                     **({"in_review": bool(v.get("in_review")),
                         "review_reasons": list(v.get("review_reasons") or [])}
                        if "in_review" in v else {})}
                    for v in (r.get("values") or [])
                ],
            }
            for r in rows
        ],
        "analysis": {
            "ratios": [{"key": x["key"], "label": x["label"], "category": x.get("category"),
                        "value": x["value"], "display": x["display"], "available": x["available"]}
                       for x in compute_ratios(rows, locale=locale, template_def=template_def)],
            "disclosures": disc,
            "credit": credit,
            # Face-line containment netting (target line net of contained lines) + the formula.
            "netting": _netting_block(rows, netting_rules),
        },
        # THE PRINTED FIGURE AS THE CHECK ON EVERY COMPUTED TOTAL (`calculated_checks`): the
        # template line's computed value, its formula, what the filing printed and the difference.
        # The line items above are the rows as printed; this is what the template computes.
        "calculated_lines": [{**c, "label": labels.get(c["canonical_key"]) or c["canonical_key"]}
                             for c in (checks or [])],
        "note_details": note_details or [],
        "reconciliation": reconciliation or [],
        # What these figures were verified against, verbatim from the report the review screen is
        # served — a machine-readable consumer must be able to tell a validated extraction from one
        # where no relation could be evaluated, which it could not before.
        "validation": {
            "coverage": coverage,
            "caption": (lambda b: None if b is None else {"text": b[0], "severe": b[1]})(
                validation_caption(coverage, locale)),
        },
    }
    return json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")


# A FIGURE THAT IS NOT MONEY IS NOT CONVERTED. `units_scale` turns the document's MONEY scale into
# the requested one, and every builder below used to apply it to every figure — so earnings per
# share printed $6.12 under "(In millions, except per-share amounts)" went out as 6,120,000 in
# absolute units, and a share count in thousands was multiplied by the money scale too. A served
# figure that measures something else says so (`routes.extractions._measure_fields`: "measure" and
# "unit"), and it is written as printed, at the precision it was printed, with its unit beside it.
_NOT_MONEY = ("per_share", "shares")
# A per-share amount keeps its cents; the sheets' money format rounds to the unit.
PER_SHARE_FORMAT = "#,##0.00##;(#,##0.00##)"


def not_money(v: dict | None) -> bool:
    """Whether a served figure measures something no money scale converts."""
    return (v or {}).get("measure") in _NOT_MONEY


def measured_lines(rows: list[dict]) -> dict[str, tuple[str, str]]:
    """``{canonical_key: (measure, unit)}`` for every line whose served figures are not money."""
    out: dict[str, tuple[str, str]] = {}
    for r in rows:
        key = r.get("canonical_key")
        for v in (r.get("values") or []):
            if key and key not in out and not_money(v):
                out[key] = (str(v["measure"]), str(v.get("unit") or v["measure"]))
    return out


def unit_note(unit: str) -> str:
    """A unit as a row label carries it: "(USD per share)", "(shares, thousands)"."""
    return f"({unit.replace(' (', ', ').rstrip(')')})" if unit else ""


_TARGET_UNIT_SCALE = {"absolute": 1.0, "thousands": 1e3, "lakh": 1e5, "lakhs": 1e5,
                      "millions": 1e6, "million": 1e6, "crore": 1e7, "crores": 1e7,
                      "billions": 1e9, "billion": 1e9}


def units_scale(source_units: dict | None, target: str | None) -> tuple[float, str | None]:
    """Factor to present source-unit figures in `target` units, and the label to show.

    Only converts when the source scale was actually detected AND a target is requested — we
    never guess a scale for an undeclared document (that would silently corrupt figures)."""
    label = (source_units or {}).get("units_label")
    if not source_units or not target:
        return 1.0, label
    try:
        src = float(source_units.get("scale_factor") or 1.0)
    except (TypeError, ValueError):
        src = 1.0
    # A SCALE OF ONE CONVERTS ONLY WHEN IT WAS STATED. Detection records a stated scale of one
    # ("单位：元", "(Unit: Baht)") as the label "units" (`normalize._detect_units`, decision U9); a
    # filing that names a currency and no scale carries factor 1 and no label, and that 1 is not a
    # scale anyone read — converting it to thousands would be the guess this function refuses.
    if not label and src == 1.0:
        return 1.0, label
    tgt = _TARGET_UNIT_SCALE.get(target.lower(), 1.0)
    return (src / tgt if tgt else 1.0), target


def _primary_basis(rows: list[dict]) -> str:
    """The basis the plain Current / Prior columns carry: consolidated where the run has it, else
    the one basis it has (a company that prints only its own accounts)."""
    return _bases_present(rows)[0]


def _two_slots(values: list[dict], basis: str) -> tuple[dict | None, dict | None, list[dict]]:
    """``(current, prior, rest)`` for one row's figures of one basis.

    `split_current_prior` asks for values "already filtered to a single basis", and the flat
    workbook used to hand it every value of the row: a company-only figure landed in the group's
    Current column (28 of the 50 country filings, up to 257 cells a filing). Filtered here. And
    a figure whose column is neither the current nor the prior one — an equity matrix's component
    column, a third year, a column named by a heading that is not a period — is NOT promoted into
    Current by position: it is returned in `rest`, which the sheet lists under its own heading."""
    vals = [v for v in values if (v.get("basis") or "consolidated") == basis]
    named = [v for v in vals if str(v.get("period_label") or "").strip().lower() in (CURRENT, PRIOR)]
    positional = [v for v in vals if re.fullmatch(r"col[01]", str(v.get("period_label") or ""))]
    if named:
        cur, pri = split_current_prior(named)
    elif positional and len(positional) == len(vals):
        cur, pri = split_current_prior(positional)
    else:
        cur = pri = None
    shown = {id(cur), id(pri)}
    return cur, pri, [v for v in vals if id(v) not in shown]


def build_rows_xlsx(rows: list[dict], *, filename: str, scale: float = 1.0,
                    units_text: str | None = None, validation: str | None = None,
                    checks: list[dict] | None = None) -> bytes:
    """Excel export of a REAL extraction — one row per extracted line item, with mapping,
    confidence, and the source cell/page of the first value for traceability.

    THE COLUMNS A READER PARSES DO NOT MOVE: # .. Source as before. Current and Prior carry the
    PRIMARY basis only (`_primary_basis`); what the old sheet put there by mistake is now under its
    own heading AFTER Source — the company's figures ("Standalone current", "Standalone prior"),
    the figures of any other column ("Other columns", with each column's heading), the printed-vs-
    computed check of a calculated line ("Check") — each only where the filing has one. An "About"
    sheet states the units, the validation status and how many figures are in review."""
    import openpyxl
    from openpyxl.comments import Comment
    from openpyxl.styles import PatternFill

    rows = xl_clean(rows)
    filename = xl_text(filename)

    def _sc(v, served=None):
        # A per-share amount or a share count is written exactly as an unconverted figure is.
        if not_money(served):
            return v
        n = _num(v)
        return round(n * scale) if (n is not None and scale != 1.0) else v

    primary = _primary_basis(rows)
    others = [b for b in _bases_present(rows) if b != primary]
    other_label = {b: _BASIS_LABEL.get(b, {}).get("en", b) for b in others}
    split = [{b: _two_slots(r.get("values") or [], b) for b in [primary, *others]} for r in rows]
    any_rest = any(rest for sp in split for (_c, _p, rest) in sp.values())
    by_slot = checks_by_slot(checks)
    checked_keys = {k for (k, _b, _p) in by_slot}

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Extraction"
    headers = ["#", "Line item", "Note", "Mapped to", "Method", "Confidence",
               "Current", "Prior", "Formula", "Source"]
    for b in others:
        headers += [f"{other_label[b]} current", f"{other_label[b]} prior"]
    if any_rest:
        headers.append("Other columns")
    with_check = bool(checked_keys & {r.get("canonical_key") for r in rows})
    if with_check:
        headers.append("Check")
    ws.append(headers)
    formula_col = headers.index("Formula") + 1
    current_col = headers.index("Current") + 1
    review_fill = PatternFill("solid", fgColor=_REVIEW_FILL)
    in_review = 0
    for i, r in enumerate(rows, start=1):
        values = r.get("values") or []
        sp = split[i - 1]
        cur_v, prior_v, _rest = sp[primary]
        conf = shown_score(r)
        line = [
            i,
            r.get("source_label", ""),
            r.get("note") or "",
            r.get("canonical_key") or "",
            r.get("mapping_method") or "",
            f"{round(conf * 100)}%" if isinstance(conf, (int, float)) else "",
            _sc((cur_v or {}).get("value"), cur_v), _sc((prior_v or {}).get("value"), prior_v),
            r.get("formula") or "",                       # edited-item formula, if any
            _prov_str(values[0].get("provenance")) if values else "",
        ]
        cells = [(current_col, cur_v), (current_col + 1, prior_v)]
        for b in others:
            c2, p2, _ = sp[b]
            cells += [(len(line) + 1, c2), (len(line) + 2, p2)]
            line += [_sc((c2 or {}).get("value"), c2), _sc((p2 or {}).get("value"), p2)]
        if any_rest:
            rest = [v for (_c, _p, more) in sp.values() for v in more]
            doubtful = [v for v in rest if _in_review(v)]
            if doubtful:
                cells.append((len(line) + 1, doubtful[0]))
            line.append("; ".join(
                f"{(other_label.get(v.get('basis')) + ' ') if v.get('basis') in other_label else ''}"
                f"{v.get('period_display') or v.get('period_label') or ''}: {v.get('value')}"
                for v in rest))
        if with_check:
            key = r.get("canonical_key")
            line.append(" · ".join(
                _check_text(c, _col("Current" if p == CURRENT else "Prior", "en"))
                for p in (CURRENT, PRIOR) if (c := by_slot.get((key, primary, p)))))
        ws.append(line)
        # A FIGURE IN REVIEW SAYS SO ON ITS OWN CELL, as a comment, so the columns a downstream
        # reader parses do not move (`services.review_state.annotate`, where the rows carry it).
        for col, served in cells:
            if _in_review(served):
                in_review += 1
                cell = ws.cell(ws.max_row, col)
                cell.comment = Comment(_in_review_text(served), "FinExtract")
                cell.fill = review_fill
        # The formula is carried for AUDIT, as the analyst typed it — it is not a live cell.
        # openpyxl promotes any string starting with "=" to a real formula, and this one's
        # references are canonical line-item keys resolved server-side (services/formula.py), not
        # cell addresses, so Excel opened the workbook showing #NAME? exactly where an audit trail
        # was intended. Forcing the string type keeps the expression readable.
        ws.cell(row=ws.max_row, column=formula_col).data_type = "s"
    ws.freeze_panes = "A2"
    for col, width in zip("ABCDEFGHIJ", (5, 34, 8, 28, 12, 11, 14, 14, 18, 16)):
        ws.column_dimensions[col].width = width

    # WHAT THE SHEET'S FIGURES ARE IN AND WHAT WAS CHECKED, on a sheet of its own so the
    # extraction sheet's first row stays its header.
    about = wb.create_sheet("About")
    total_review = sum(1 for r in rows for v in (r.get("values") or []) if _in_review(v))
    differs = sum(1 for c in (checks or []) if c["status"] == CHECK_DIFFERS)
    for k, v in (("Source document", filename), ("Units", units_text or ""),
                 ("Validation", validation or ""),
                 ("Figures in review", f"{total_review} (marked on their cells: {in_review})"),
                 ("Computed totals the printed figure contradicts", str(differs)),
                 ("Current / Prior", f"the {primary} figures"
                  + (f"; the {', '.join(others)} figures are in their own columns" if others else ""))):
        about.append([k, v])
    about.column_dimensions["A"].width = 44
    about.column_dimensions["B"].width = 90
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Flat CSV — the whole extraction on a single sheet, a row per line item and a
# column per figure. As narrow as "Line item, Value" for a filing that printed
# one column of figures; wider, with the periods (and both bases) as headings,
# for one that printed more.
# ---------------------------------------------------------------------------

# Leading characters that Excel, LibreOffice and Google Sheets EXECUTE instead of displaying.
# Every caption in this file is text lifted out of an uploaded document, so a filing that prints a
# row beginning "=cmd|..." would run on the machine of whoever opens the download. The workbook
# path already carries this hazard — ``build_rows_xlsx`` forces its formula column to a string
# type because openpyxl promotes a leading "=" to a live formula — but a CSV has no cell type to
# force, so the only defence at this layer is the leading apostrophe. Those applications read it
# as "the rest is literal text", and it is VISIBLE: a reader can see the caption was guarded,
# rather than silently reading a mangled one as the filing's own words.
_SPREADSHEET_LEAD = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(text: str) -> str:
    return "'" + text if text.startswith(_SPREADSHEET_LEAD) else text


def _csv_figure(raw, scale: float):
    """The figure as the file should carry it: verbatim, or converted to the requested units.

    Verbatim when no conversion was asked for. ``_num`` would turn the extracted "1200" into
    1200.0 and the file would read "1200.0" — the same number restated to a precision the filing
    never printed, in the one export whose readers are other programs. A value that is not a
    number at all is still carried rather than dropped; the flat workbook does the same.
    """
    if raw is None:
        return ""
    n = _num(raw)
    if n is None:
        return _csv_safe(str(raw))
    return round(n * scale) if scale != 1.0 else str(raw)


# Which basis column comes first. Consolidated leads because it is the default reading of a filing
# and the view every screen opens on; anything a future extractor labels neither sorts after both,
# by name, so the column order is total rather than arbitrary.
_BASIS_ORDER = {"consolidated": 0, "standalone": 1}


def _slot_key(v: dict) -> tuple[str, str]:
    """What makes one value column one column: the basis it was printed under, and the period."""
    return ((v.get("basis") or "consolidated"), str(v.get("period_label") or ""))


def _csv_columns(rows: list[dict]) -> list[tuple[tuple[str, str], dict]]:
    """The value columns this file needs, in the order they belong in, each with a value that
    carries its heading.

    Grouped by basis, and WITHIN a basis in the order the columns were first read — which is the
    order they were printed, because a row's values are appended left to right as the row is read.
    Taking the order off the page rather than sorting the period labels is what keeps a matrix
    statement's component columns ("Retained profits", "Translation reserve") in their printed
    order, and what stops ``col10`` sorting in front of ``col3``. ``sorted`` is stable, so the
    basis grouping is applied over that order without disturbing it.

    THE HEADING IS THE COLUMN'S, NOT ITS FIRST ROW'S (`_slot_headings`): the value carried here is
    the first one read, for its order; the heading is decided over all of the column's figures.
    """
    first: dict[tuple[str, str], dict] = {}
    for r in rows:
        for v in (r.get("values") or []):
            first.setdefault(_slot_key(v), v)
    return sorted(first.items(), key=lambda kv: (_BASIS_ORDER.get(kv[0][0], 2), kv[0][0]))


_YEAR = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)")
#: A heading longer than this is a sentence read off the page, not a column heading.
_HEADING_MAX = 40


def _slot_headings(rows: list[dict]) -> dict[tuple[str, str], str]:
    """The printed heading of each value column, decided over ALL of the column's figures.

    It was the FIRST figure's `period_display`, so one row read with a wrong heading labelled the
    whole column: on 21 of the 50 country filings the CSV's columns were headed by a title
    sentence, a list of dates or the same year twice ("2025 (1)", "2025 (2)"). Now:

    * the heading the most figures of the column carry, a figure on a statement face counting
      twice a note figure's (the face is what the column is), an empty heading not voting;
    * a heading that is a sentence — longer than a column heading, or naming more than one year —
      is cut to its one year, or dropped when it names several;
    * the current and prior columns of a basis must name two periods, the current the later:
      when the headings read collide, or run backwards, neither is believed and both are headed by
      their position, "Current" and "Prior" — the slot is known even where the printed date is not.
    """
    votes: dict[tuple[str, str], Counter] = {}
    for r in rows:
        weight = 2 if str(r.get("printed_in") or "") == "face" else 1
        for v in (r.get("values") or []):
            disp = str(v.get("period_display") or "").strip()
            if disp:
                votes.setdefault(_slot_key(v), Counter())[disp] += weight
    out: dict[tuple[str, str], str] = {}
    for slot, c in votes.items():
        heading = c.most_common(1)[0][0]
        years = sorted(set(_YEAR.findall(heading)))
        if len(years) > 1:
            continue
        if len(heading) > _HEADING_MAX:
            if not years:
                continue
            heading = years[0]
        out[slot] = heading
    for basis in {b for (b, _l) in out}:
        cur, pri = out.get((basis, CURRENT)), out.get((basis, PRIOR))
        if cur is None or pri is None:
            continue
        yc, yp = _YEAR.findall(cur), _YEAR.findall(pri)
        if cur == pri or (yc and yp and int(yc[0]) <= int(yp[0])):
            out.pop((basis, CURRENT))
            out.pop((basis, PRIOR))
    return out


def _csv_headers(cols: list[tuple[tuple[str, str], dict]], locale: str,
                 headings: dict[tuple[str, str], str] | None = None) -> list[str]:
    """One heading per value column.

    A filing that printed a single column of figures gets the plain "Value": there is nothing to
    tell apart, and naming the period there would put a heading on every ordinary two-column file
    for the benefit of nobody. Past that, the heading is the period — and the basis as well, but
    only when the file carries both, for the same reason.
    """
    if len(cols) <= 1:
        return [_col("Value", locale)]
    with_basis = len({basis for (basis, _), _ in cols}) > 1
    names = []
    for (basis, label), v in cols:
        if headings is not None:
            period = str(headings.get((basis, label)) or label or "").strip()
        else:
            period = str(v.get("period_display") or v.get("period_label") or "").strip()
        # `current` / `prior` are POSITIONAL TOKENS the extractor writes when the filing printed no
        # date it could resolve (services/periods.py), not words anyone wrote. Sent through the
        # column vocabulary they become the same headings the flat workbook uses — "Current" and
        # "Prior", and 本期 / 上期 for a zh reader — instead of a lowercase internal name standing
        # untranslated in a file whose headings are its only prose. A resolved date wins over both.
        period = _col(period.title(), locale) if period in (CURRENT, PRIOR) else period
        if with_basis:
            shown = _BASIS_LABEL.get(basis, {}).get(locale) or basis
            period = f"{shown} {period}".strip()
        names.append(period or _col("Value", locale))
    # Two columns under one heading is not a cosmetic problem: most readers of a CSV keep exactly
    # one of them, so a collision is silently LOST DATA in a file whose whole purpose is to be
    # loaded by something. The printed position is what always distinguishes them.
    return [f"{n} ({i})" if names.count(n) > 1 else n for i, n in enumerate(names, start=1)]


def build_rows_csv(rows: list[dict], *, locale: str = "en", scale: float = 1.0,
                   units_text: str | None = None, checks: list[dict] | None = None) -> bytes:
    """The whole extraction as a single sheet: one row per line item, one column per figure.

    Deliberately the plainest artifact this module produces — no sections, no subtotal styling, no
    note, confidence or provenance column — because its readers are other programs: pasted into a
    model, loaded by pandas, diffed against last quarter. Anyone who wants the audit trail has the
    flat workbook and the JSON, both of which carry it.

    THE SHEET IS AS WIDE AS THE FILING IS. A statement printing one column of figures comes out as
    the two columns "Line item, Value". One printing two years comes out as three columns, headed
    by the years. One printing Group and Company as well comes out with a column per pair, headed
    by both. So the shape follows the document instead of the document being flattened into a
    fixed shape — which is the whole reason not to name the period inside the caption: a caption is
    the filing's own words, an analyst joins and greps on it, and "Revenue (2023)" is not a caption
    any filing printed.

    ONE ROW PER PRINTED LINE, never merged by caption. Two different sections legitimately print
    "Total", and adding those together because they read alike would fabricate a figure. A line
    with no figure under a given column leaves that cell empty, which is what the filing did.

    THREE THINGS RIDE BESIDE THE FIGURES, never inside a value column: the unit in the first
    heading ("Line item [EUR million]", `units_text`); an "In review" column naming the columns of
    the row whose figure is in review; a "Check" column, for a row on a calculated template line,
    giving the computed figure the printed one checks (`calculated_checks`). Each is added only
    when the file has something to put in it, so an ordinary file keeps its shape.
    """
    import csv

    cols = _csv_columns(rows)
    headings = _slot_headings(rows)
    # `or [None]` for a run that extracted no figure at all: the header still promises a Value
    # column, so every row has to carry the cell. A row shorter than the header is what turns a
    # readable file into a parse error three thousand lines in.
    keys = [k for k, _ in cols] or [None]
    heads = _csv_headers(cols, locale, headings)
    head_of = dict(zip(keys, heads))
    with_review = any(_in_review(v) for r in rows for v in (r.get("values") or []))
    by_slot = checks_by_slot(checks)
    with_check = bool({k for (k, _b, _p) in by_slot} & {r.get("canonical_key") for r in rows})
    buf = io.StringIO(newline="")
    out = csv.writer(buf, lineterminator="\r\n")
    first = _col("Line item", locale) + (f" [{units_text}]" if units_text else "")
    out.writerow([first, *heads, *(["In review"] if with_review else []),
                  *(["Check"] if with_check else [])])
    for r in rows:
        by_slot_v = {_slot_key(v): v for v in (r.get("values") or [])}
        label = str(r.get("source_label") or r.get("canonical_key") or "")
        # A per-share amount or a share count is carried as printed whatever units were asked for
        # (`not_money`).
        line = [_csv_safe(label),
                *(_csv_figure((by_slot_v.get(k) or {}).get("value"),
                              1.0 if not_money(by_slot_v.get(k)) else scale) for k in keys)]
        if with_review:
            line.append(_csv_safe("; ".join(head_of.get(k, "") for k in keys
                                            if _in_review(by_slot_v.get(k)))))
        if with_check:
            key = r.get("canonical_key")
            line.append(_csv_safe(" · ".join(
                _check_text(c, head_of.get(k, k[1])) for k in keys if k is not None
                if (c := by_slot.get((key, *k))) and by_slot_v.get(k) is not None)))
        out.writerow(line)
    # utf-8-SIG: the byte-order mark is what makes Excel open the file as UTF-8. Without it Excel
    # on Windows reads a CSV as the system code page, so a Chinese, Arabic or French caption — this
    # product supports all three — arrives as mojibake in the export whose whole content is
    # captions. Every CSV reader that matters skips the mark.
    return buf.getvalue().encode("utf-8-sig")


def build_statements_csv(statements: dict, *, locale: str = "en") -> bytes:
    """The same sheet for the seeded sample project, whose figures live in a statement-shaped dict
    rather than extracted rows. Three columns, because the sample prints two years.

    Section and sub-head rows are left out: they are the sheet's STRUCTURE, and this file's
    contract is line items and figures.
    """
    import csv

    buf = io.StringIO(newline="")
    out = csv.writer(buf, lineterminator="\r\n")
    out.writerow([_col("Line item", locale), "FY25", "FY24"])
    for st in statements.values():
        for r in st["rows"]:
            if r.get("kind") in ("section", "subhead"):
                continue
            out.writerow([_csv_safe(str(r.get("label") or "")),
                          _csv_figure(r.get("v1"), 1.0), _csv_figure(r.get("v2"), 1.0)])
    return buf.getvalue().encode("utf-8-sig")


# ---------------------------------------------------------------------------
# Formatted statement export — mirrors the TEMPLATE's structure (sections,
# subtotals, totals, ordering, localized labels) with consolidated + standalone
# side by side. Driven entirely by the template, so any template of the same
# schema produces the same high-quality output.
# ---------------------------------------------------------------------------
def _label(node: dict, locale: str) -> str:
    return (node.get("label_i18n") or {}).get(locale) or node.get("label") or node.get("canonical_key") or ""


def _cell_value(group, basis: str, period: str):
    """The figure for one concept in one (basis, period) — read through the same resolver the
    statement view and the accounting checks use, so the workbook cannot disagree with the
    screen: the SUM when several printed lines map to the concept, or the analyst's manual
    value when one replaced it."""
    if not group:
        return None
    rows = [r for r in (group if isinstance(group, list) else [group]) if r]
    return concept_value(rows, basis, period)


def _contribution_note(group: list[dict], basis: str, period: str) -> str | None:
    """The audit trail for a combined figure: every contributing caption with its own amount and
    the page it was printed on. A combined figure matches no single line in the document, so
    without this the workbook shows a number the reader cannot find anywhere.

    A line the total does NOT add is labelled as such. The total is deduplicated
    (``periods.summable``: a fact printed on the face and restated in a note is one fact), so
    listing every caption as an addend would print a column that does not sum to its own total —
    and in a workbook, unlike on screen, there is nothing to click to find out why.
    """
    if not group or len(group) <= 1:
        return None
    counted = {id(row) for row, _ in summable(group, basis, period)}
    lines = [f"Combined from {len(group)} printed lines:"]
    for row in group:
        amount = _cell_value([row], basis, period)
        vals = row.get("values") or []
        where = _prov_str(vals[0].get("provenance")) if vals else ""
        shown = "—" if amount is None else f"{amount:,.0f}"
        same_fact = "" if id(row) in counted else "  (same fact printed above — not added)"
        lines.append(f"  {row.get('source_label') or ''} = {shown}"
                     + (f"  [{where}]" if where else "") + same_fact)
    total = _cell_value(group, basis, period)
    lines.append(f"  Total = {'—' if total is None else f'{total:,.0f}'}")
    return "\n".join(lines)


def _num(s):
    if s is None:
        return None
    try:
        return float(str(s).replace(",", ""))
    except ValueError:
        return None


def _bases_present(rows: list[dict]) -> list[str]:
    found = {(v.get("basis") or "consolidated") for r in rows for v in (r.get("values") or [])}
    return [b for b in ("consolidated", "standalone") if b in found] or ["consolidated"]


def validation_caption(coverage: dict | None, locale: str = "en") -> tuple[str, bool] | None:
    """What this workbook's figures were actually verified against — or None when everything held.

    A filing whose template relations could not be evaluated used to export as a workbook
    indistinguishable from a fully validated one: the numbers look the same, the formatting is the
    same, and nothing on the sheet says the arithmetic behind them was never checked. That is the
    export equivalent of reading "3 relations passed" as "the statement is verified", which the
    coverage contract exists to prevent on screen.

    Every figure here is read from the coverage report the review screen is served — no second
    computation, so the sheet and the queue cannot disagree. `severe` marks the cases where nothing
    was verified, or a BLOCKING rule could not be enforced, as opposed to a partial check.
    """
    def L(s: str) -> str:
        return _EXPORT_TR.get(s, {}).get(locale, s)

    if coverage is None:
        # The flat row layout, or a run stored before coverage existed. Silence here would be the
        # defect: an absent report is not a clean one.
        return L("Validation status is unknown for this export."), True
    # The pages the run did not read are named whatever else the caption says: a statement on
    # them was not checked, and a reader of the workbook has no other way to learn it.
    unread = unread_caption(coverage.get("unread_pages"), locale)
    if not coverage.get("available"):
        head = str(coverage.get("reason_label")
                   or L("No template relations were checked on this filing."))
        return (f"{head} {unread}" if unread else head), True

    agg = coverage.get("aggregate") or {}
    status = str(agg.get("status") or "")
    passed, failed = int(agg.get("passed") or 0), int(agg.get("failed") or 0)
    assumed = int(agg.get("passed_assumed_zero") or 0)
    evaluated, declarable = int(agg.get("evaluated") or 0), int(agg.get("declarable") or 0)
    unenforceable = [a for a in (coverage.get("alarms") or [])
                     if a.get("code") == "BLOCKING_RULE_UNENFORCEABLE"]

    parts: list[str] = []
    severe = False
    if unenforceable:
        parts.append(L("A blocking rule could not be enforced on this filing."))
        severe = True
    if status == "ABSENT" or declarable == 0:
        parts.append(L("The template declares no relations for this filing, so none was checked."))
        severe = True
    elif status == "UNVALIDATED" or evaluated == 0:
        parts.append(L("No template relation could be evaluated — nothing here is validated."))
        severe = True
    elif status == "FAILED":
        parts.append(f"{failed} {L('of')} {evaluated} "
                     f"{L('relations checked did not hold; see the review queue.')}")
        severe = True
    elif status == "PARTIAL":
        # Partly verified for either of two reasons, and each is said only when it is true: some
        # relations could not run, and some held only on lines taken as zero.
        if evaluated < declarable:
            parts.append(f"{evaluated} {L('of')} {declarable} "
                         f"{L('relations could be checked; the rest were not evaluable.')}")
        if assumed:
            held_on_zeros = L("relations held only with lines the filing does not print taken "
                              "as zero.")
            parts.append(f"{assumed} {L('of')} {passed} {held_on_zeros}")
    elif status == "PASSED" and not unenforceable:
        # Every declarable relation ran and held; a page the run did not read is still named.
        return (unread, False) if unread else None
    else:
        parts.append(f"{passed} {L('of')} {evaluated} {L('relations checked held.')}")
    if unread:
        parts.append(unread)
    return " ".join(parts), severe


def build_statement_workbook(rows: list[dict], template_def: dict, *, locale: str = "en",
                             filename: str = "", disclosures: list[dict] | None = None,
                             note_details: list[dict] | None = None,
                             reconciliation: list[dict] | None = None,
                             include: set[str] | None = None,
                             scale: float = 1.0, units_caption: str | None = None,
                             credit_narrative: dict | None = None,
                             coverage: dict | None = None,
                             line_item_set=None, units_complete: bool = True,
                             statement_pages: dict[str, list[str]] | None = None,
                             sections_off: set[str] | None = None) -> bytes:
    """A formatted, statement-shaped workbook: one sheet per statement in the template, with
    its sections / subtotals / totals, localized line labels, and consolidated + standalone
    columns side by side, plus Note details / Ratios / Disclosures sheets. Purely
    template-driven — the same code renders any template."""
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    # Everything this builder writes, cleaned once of the characters a workbook cannot hold.
    rows, disclosures, note_details, reconciliation, credit_narrative = xl_clean(
        (rows, disclosures, note_details, reconciliation, credit_narrative))
    filename, units_caption = xl_text(filename), xl_text(units_caption)

    # What these figures were verified against, derived once from the report the review screen is
    # served. None means every declarable relation ran and held, and the sheet needs no warning.
    banner = validation_caption(coverage, locale)

    # Grouped, not overwritten. Several printed lines legitimately share one concept — three
    # depreciation lines, two tax payments, a section's residual "Others" bucket — and keeping
    # only the last silently dropped the rest from the exported statement.
    by_key: dict[str, list[dict]] = {}
    for r in rows:
        if r.get("canonical_key"):
            by_key.setdefault(r["canonical_key"], []).append(r)
    bases = _bases_present(rows)
    # The lines whose figures are per-share amounts or share counts: written as printed, in their
    # own unit, under a caption that states the money one (`not_money`).
    measured = measured_lines(rows)

    # The template's CALCULATED lines, evaluated from their components — the same evaluation the
    # statement view uses, so the workbook and the screen cannot show a different subtotal. What
    # the document printed goes into the cell's comment instead of the cell: a subtotal that
    # contradicts its own components is a finding, not the figure to hand to a reader.
    from app.services.rollups import evaluate_rows

    calc = {(b, p): evaluate_rows(template_def, rows, b, p, locale)
            for b in bases for p in ("current", "prior")}
    # THE PRINTED FIGURE AS THE CHECK, one evaluation for the cells, the Check column and the count.
    by_check = checks_by_slot(calculated_checks(template_def, rows, bases, locale))

    ink = "1f2937"
    section_fill = PatternFill("solid", fgColor="EEF1F6")
    total_fill = PatternFill("solid", fgColor="E7ECF5")
    band_fill = PatternFill("solid", fgColor="243044")
    thin_top = Border(top=Side(style="thin", color="9AA4B2"))
    dbl_top = Border(top=Side(style="double", color="6B7686"))
    right = Alignment(horizontal="right")
    num_fmt = "#,##0;(#,##0)"

    # Column layout: Line item | Note | [basis × (Current, Prior)] | Conf | Source | Check
    period_cols = [(b, p) for b in bases for p in ("current", "prior")]
    n_val = len(period_cols)
    first_val = 3                                   # col C
    conf_col = first_val + n_val
    src_col = conf_col + 1
    check_col = src_col + 1
    last_col = check_col

    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    # THE LINE ITEMS SHEET IS BUILT FIRST AND MOVED LAST.
    #
    # First because the statement sheets REFERENCE it: `_emit_nodes` writes `='Line Items'!D12`
    # in place of its own copy of a figure, and it cannot write an address it does not yet know.
    # Moved to the end afterwards so the workbook a reader opens still begins with the statements
    # it always began with — the request was that the existing sheets stay as they are and gain a
    # link, not that they move over for a new one.
    from app.services.export_line_items import SHEET as LINE_ITEMS_SHEET
    from app.services.export_line_items import build_line_items_sheet

    links: dict = {}
    if line_item_set is not None:
        links = build_line_items_sheet(
            wb, line_item_set, rows, period_cols=period_cols, locale=locale, scale=scale,
            num_fmt=num_fmt, units_caption=units_caption)

    from app.services.mapping import normalize_statement
    from app.services.statements import ACTIVE_STATEMENTS

    statements = [s for s in template_def.get("statements", [])
                  if normalize_statement(str(s.get("type") or "")) in ACTIVE_STATEMENTS]

    any_sheet = False
    for stmt in statements:
        stype = stmt.get("type")
        # The FULL template is written out — every section and every line item, in template
        # order — with extracted values filled in and the rest left blank. The download is a
        # complete, template-shaped statement, not just the lines we happened to find.
        any_sheet = True
        ws = wb.create_sheet(_STMT_SHEET.get(stype, stype)[:31])

        ws.cell(1, 1, filename).font = Font(size=9, color="8A94A6")
        ws.cell(2, 1, _STMT_TITLE.get(stype, {}).get(locale, stype)).font = Font(bold=True, size=13, color=ink)
        nxt = 3
        if units_caption:
            # In amber when the currency or the scale was not detected (`units_caption`).
            ws.cell(nxt, 1, units_caption).font = Font(
                size=9, italic=True, bold=not units_complete,
                color="6B7280" if units_complete else "B54708")
            nxt += 1
        # WHAT THIS SHEET HOLDS, said above it and written once the lines are out (`stats`): how
        # many of the template's lines carry a figure, how many figures are in review, how many
        # computed totals the printed figure contradicts. A sheet with NO figure says why, in red:
        # a template-shaped sheet of empty cells looked exactly like a complete statement.
        status_row = nxt
        nxt += 1
        if banner:
            # Above the figures, not on a sheet of its own: a reader who opens the balance sheet and
            # scrolls has to pass it. A workbook whose arithmetic was never checked looked exactly
            # like one that was, and this is the only line that says otherwise.
            text, severe = banner
            cell = ws.cell(nxt, 1, f"⚠ {_EXPORT_TR.get('Validation', {}).get(locale, 'Validation')}"
                                   f": {text}")
            cell.font = Font(bold=True, size=9, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="B42318" if severe else "B54708")
            cell.alignment = Alignment(vertical="center", wrap_text=False)
            nxt += 1

        # Header band (basis groups, then column names).
        hb, hc = nxt, nxt + 1
        ws.cell(hb, 1, filename and "" or "")
        for idx, b in enumerate(bases):
            c0 = first_val + idx * 2
            cell = ws.cell(hb, c0, _BASIS_LABEL[b][locale] if b in _BASIS_LABEL else b)
            cell.font = Font(bold=True, color="FFFFFF"); cell.alignment = Alignment(horizontal="center")
            cell.fill = band_fill
            ws.merge_cells(start_row=hb, start_column=c0, end_row=hb, end_column=c0 + 1)
            ws.cell(hb, c0 + 1).fill = band_fill
        for col, name in [(1, "Line item"), (2, "Note"), (conf_col, "Conf"), (src_col, "Source"),
                          (check_col, "Check")]:
            hcell = ws.cell(hc, col, _col(name, locale)); hcell.font = Font(bold=True, size=9, color="5A6472")
        for (b, p) in period_cols:
            ci = first_val + period_cols.index((b, p))
            hcell = ws.cell(hc, ci, _col("Current" if p == "current" else "Prior", locale))
            hcell.font = Font(bold=True, size=9, color="5A6472"); hcell.alignment = right

        r = hc + 1
        stats = Counter()
        r = _emit_nodes(ws, stmt.get("sections", []), by_key, period_cols, first_val, conf_col,
                        src_col, locale, r, section_fill, total_fill, thin_top, dbl_top, right,
                        num_fmt, ink, scale, calc, links, measured,
                        check_col=check_col, by_check=by_check, stats=stats)
        _write_sheet_status(ws, status_row, stats, stype, locale,
                            (statement_pages or {}).get(stype),
                            stype in set(sections_off or ()))

        ws.freeze_panes = ws.cell(hc + 1, 1)
        ws.column_dimensions["A"].width = 46
        ws.column_dimensions["B"].width = 7
        for i in range(n_val):
            ws.column_dimensions[get_column_letter(first_val + i)].width = 14
        ws.column_dimensions[get_column_letter(conf_col)].width = 7
        ws.column_dimensions[get_column_letter(src_col)].width = 16
        ws.column_dimensions[get_column_letter(check_col)].width = 40

    if not any_sheet:                                # nothing extracted → a friendly stub sheet
        ws = wb.create_sheet("Extraction")
        ws.cell(1, 1, "No extracted line items for this document.")

    # The template travels through so a template-declared KPI catalog reaches the Ratios sheet;
    # without it the sheet would show the built-in catalog for a template that declares its own.
    _add_analysis_sheets(wb, rows, disclosures or [], note_details or [], locale,
                         reconciliation or [], include, credit_narrative,
                         template_def=template_def)

    # EVERY FIGURE IN REVIEW, one row each, on a sheet of its own — the ones on a template line
    # are also marked on their cells; this list holds the rest too (a row on no template line, an
    # internal part), which no statement sheet can show.
    _add_review_sheet(wb, rows)

    if LINE_ITEMS_SHEET in wb.sheetnames:
        wb.move_sheet(LINE_ITEMS_SHEET, offset=len(wb.sheetnames))

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _recon_by_note(reconciliation: list[dict]) -> dict[str, dict]:
    """First (consolidated/current-preferred) reconciliation entry per note number."""
    out: dict[str, dict] = {}
    for e in sorted(reconciliation, key=lambda e: (e.get("basis") != "consolidated",
                                                    e.get("period_label") != "current")):
        out.setdefault(str(e.get("note_number")), e)
    return out


def _add_analysis_sheets(wb, rows: list[dict], disclosures: list[dict],
                         note_details: list[dict], locale: str,
                         reconciliation: list[dict] | None = None,
                         include: set[str] | None = None,
                         credit_narrative: dict | None = None,
                         template_def: dict | None = None) -> None:
    """Note details / Ratios / Disclosures / Credit Analysis sheets, each gated by the Include
    set (all on when include is None). ``credit_narrative`` is the optional stored LLM narrative
    (``run.result['credit_narrative']``) — folded into the Credit Analysis sheet when present."""
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    from app.services.derived import build_credit_analysis, compute_ratios, localize_disclosures

    def on(key: str) -> bool:
        return include is None or key in include

    recon = _recon_by_note(reconciliation or [])
    disclosures = localize_disclosures(disclosures, locale)

    head_font = Font(bold=True, color="FFFFFF")
    head_fill = PatternFill("solid", fgColor="243044")
    wrap = Alignment(wrap_text=True, vertical="top")

    def _header(ws, names, widths):
        for i, (n, w) in enumerate(zip(names, widths), start=1):
            c = ws.cell(1, i, n); c.font = head_font; c.fill = head_fill
            ws.column_dimensions[chr(64 + i)].width = w
        ws.freeze_panes = "A2"

    num_fmt = "#,##0;(#,##0)"
    right = Alignment(horizontal="right")

    # Note details — the extracted breakdown tables behind the face figures, laid out
    # note by note: each note's title on its own row, then its sub-items beneath it, with
    # current + prior columns. Note 1 (and its detail), then Note 2, and so on.
    ws = wb.create_sheet("Note details")
    _header(ws, [_col("Note", locale), _col("Current", locale), _col("Prior", locale)],
            [52, 16, 16])
    ws.cell(1, 2).alignment = right
    ws.cell(1, 3).alignment = right
    note_fill = PatternFill("solid", fgColor="EEF1F6")
    note_border = Border(top=Side(style="thin", color="9AA4B2"))
    ink = "1f2937"
    ri = 2

    def _note_sort_key(note):
        # Chapter first — a mainland note number is "七、9" and a bare int() on it raises, so
        # every one of them used to fall to the string branch and sort after (and among)
        # themselves lexically. See api.routes.documents._note_sort_key_str.
        from app.services.notes_extract import split_note_number

        chapter, number = split_note_number(note.get("no"))
        try:
            return (chapter, 0, int((number or "").strip()), "")
        except (TypeError, ValueError):
            return (chapter, 1, 0, str(number or ""))

    for note in sorted(note_details, key=_note_sort_key):
        title = note.get("title") or ""
        heading = f"Note {note.get('no')}" + (f" — {title}" if title else "")
        hc = ws.cell(ri, 1, heading); hc.font = Font(bold=True, color=ink)
        for col in (1, 2, 3):
            cell = ws.cell(ri, col)
            cell.fill = note_fill
            cell.border = note_border
        ri += 1
        for row in note.get("rows", []):
            vals = row.get("values") or []
            cur_v, prior_v = split_current_prior(vals)
            cur, prior = cur_v or {}, prior_v or {}
            lab = ws.cell(ri, 1, row.get("label", "")); lab.alignment = Alignment(indent=1)
            c = ws.cell(ri, 2, _num(cur.get("value"))); c.number_format = num_fmt; c.alignment = right
            c = ws.cell(ri, 3, _num(prior.get("value"))); c.number_format = num_fmt; c.alignment = right
            ri += 1
        e = recon.get(str(note.get("no")))               # note→face reconciliation (§20)
        if e is not None:
            from app.services.reconcile import tie_status

            status = tie_status(e)
            resid = _num(e.get("residual")) or 0
            if status == "unconfirmed":
                # Saying "does NOT tie" about an analysis or segment note reads as an error in
                # the filing; it only means the note is not a breakdown of that figure.
                txt = ("Reconciliation: this note is not a breakdown of the face figure it is "
                       "cited from, so no tie is asserted.")
            else:
                tie = ("ties to the face figure" if status == "tied"
                       else "does NOT tie to the face figure")
                txt = f"Reconciliation: note total {tie} (residual {resid:,.0f})."
            rc = ws.cell(ri, 1, txt)
            rc.font = Font(italic=True, size=9,
                           color=("2E7D52" if status == "tied"
                                  else "8A8F98" if status == "unconfirmed" else "C0362C"))
            ws.merge_cells(start_row=ri, start_column=1, end_row=ri, end_column=3)
            ri += 1
        ri += 1                                          # blank spacer row between notes
    if ri == 2:
        ws.cell(2, 1, "No note detail tables were parsed for this document.")

    # Ratios — grouped by category (Liquidity / Leverage / Coverage / Efficiency /
    # Profitability), a category header row before each block. Credit metrics lead.
    ws = wb.create_sheet("Ratios")
    _header(ws, ["Ratio", "Value", "Formula"], [34, 12, 60])
    cat_fill = PatternFill("solid", fgColor="EEF1F6")
    ri = 2
    last_cat = None
    for r in compute_ratios(rows, locale=locale, template_def=template_def):
        cat = r.get("category") or ""
        if cat != last_cat:
            hc = ws.cell(ri, 1, cat); hc.font = Font(bold=True, color="1f2937")
            for c in (1, 2, 3):
                ws.cell(ri, c).fill = cat_fill
            last_cat = cat
            ri += 1
        ws.cell(ri, 1, r["label"]).alignment = Alignment(indent=1)
        ws.cell(ri, 2, r["display"]).alignment = right
        ws.cell(ri, 3, r["formula"]).font = Font(size=9, color="6B7280")
        ri += 1

    # Disclosures
    ws = wb.create_sheet("Disclosures")
    # AMOUNT IS ITS OWN COLUMN. The working emitted below states a figure per type and per
    # unclassified matter, and those have to land under a heading that says "amount" and in cells
    # a reader can select and add — putting them in the Page column would have been a lie about
    # what the number is. The main rows fill it wherever the pipeline quantified the disclosure.
    _header(ws, ["Disclosure", "Present", "Page", "Amount", "Where found"],
            [34, 10, 8, 18, 62])
    ri = 2
    for d in disclosures:
        ws.cell(ri, 1, d.get("label", ""))
        ws.cell(ri, 2, "Yes" if d.get("present") else "No")
        ws.cell(ri, 3, d.get("page") or "")
        _disclosure_amount(ws, ri, d.get("amount"), num_fmt, right)
        ws.cell(ri, 5, d.get("snippet", "")).alignment = wrap
        ri += 1
        # THE WORKING BEHIND A QUANTIFIED DISCLOSURE. Only contingent liabilities carries one
        # today, attached to the entry by the disclosure stage's own explanation. Written as
        # indented rows UNDER the disclosure rather than as new columns, because it is a variable
        # number of lines per matter type and per unclassified paragraph — and a "Where found"
        # snippet is a location, not an account of the figure. A sheet showing 118,754,500 with no
        # statement of what it is made of cannot be reviewed.
        ri = _emit_disclosure_reading(ws, d, ri)
        ri = _emit_disclosure_working(ws, d, ri, wrap, num_fmt, right)
    summary_row = ri + 1
    found = sum(bool(d.get("present")) for d in disclosures)
    ws.cell(summary_row, 1, "Disclosure checks found")
    ws.cell(summary_row, 2, f"{found} of {len(disclosures)}")

    # Credit Analysis — the deterministic credit view (stance + rating factors from the
    # extracted ratios + report signals), plus the LLM narrative if one was generated.
    credit = build_credit_analysis(rows, disclosures, locale=locale)
    ws = wb.create_sheet("Credit Analysis")
    _header(ws, ["Credit analysis", "Value", "Rating"], [46, 18, 14])
    ws.cell(1, 2).alignment = right
    cat_fill2 = PatternFill("solid", fgColor="EEF1F6")
    ink2 = "1f2937"
    ri = 2
    sc = ws.cell(ri, 1, "Overall stance"); sc.font = Font(bold=True, color=ink2)
    ws.cell(ri, 3, credit.get("stance_label", "")).font = Font(bold=True, color=ink2)
    ri += 1
    ws.cell(ri, 1, credit.get("summary", "")).alignment = wrap
    ws.merge_cells(start_row=ri, start_column=1, end_row=ri, end_column=3)
    ri += 2
    if credit_narrative and credit_narrative.get("text"):
        model = credit_narrative.get("model") or ""
        hc = ws.cell(ri, 1, f"Narrative{f' — {model}' if model else ''}")
        hc.font = Font(bold=True, color=ink2)
        for c in (1, 2, 3):
            ws.cell(ri, c).fill = cat_fill2
        ri += 1
        nc = ws.cell(ri, 1, credit_narrative["text"]); nc.alignment = wrap
        ws.merge_cells(start_row=ri, start_column=1, end_row=ri, end_column=3)
        ws.row_dimensions[ri].height = 84
        ri += 2
    # Rating factors
    fh = ws.cell(ri, 1, "Rating factors"); fh.font = Font(bold=True, color=ink2)
    for c in (1, 2, 3):
        ws.cell(ri, c).fill = cat_fill2
    ri += 1
    for f in credit.get("factors", []):
        ws.cell(ri, 1, f"{f.get('category', '')} · {f.get('label', '')}").alignment = Alignment(indent=1)
        ws.cell(ri, 2, f.get("display", "")).alignment = right
        ws.cell(ri, 3, f.get("tone_label", ""))
        ri += 1
    # Report signals (narrative flags)
    ri += 1
    gh = ws.cell(ri, 1, "Report signals"); gh.font = Font(bold=True, color=ink2)
    for c in (1, 2, 3):
        ws.cell(ri, c).fill = cat_fill2
    ri += 1
    flags = credit.get("flags", [])
    if not flags:
        ws.cell(ri, 1, "No adverse narrative signals found in the report.").font = Font(
            italic=True, size=9, color="6B7280")
    else:
        for fl in flags:
            lab = fl.get("label", "") + (f" (p.{fl['page']})" if fl.get("page") else "")
            ws.cell(ri, 1, lab).alignment = Alignment(indent=1)
            ws.cell(ri, 2, fl.get("severity", ""))
            ws.cell(ri, 3, fl.get("implication", "")).alignment = wrap
            ri += 1

    # Honor the Include selection: drop any analysis sheet the caller didn't ask for.
    for key, name in (("note_details", "Note details"), ("ratios", "Ratios"),
                      ("disclosures", "Disclosures"), ("credit", "Credit Analysis")):
        if not on(key) and name in wb.sheetnames:
            wb.remove(wb[name])


def _disclosure_amount(ws, row: int, value, num_fmt, right) -> None:
    """The Amount cell of the Disclosures sheet, NUMERIC wherever the value really is one.

    Written as a float and not as formatted text, because the whole point of a per-type breakdown
    is that a reader can select the type rows and check they come to the total on the concept's
    own line. A non-numeric value (or none) leaves the cell alone.
    """
    if value is None or value == "":
        return
    try:
        cell = ws.cell(row, 4, float(value))
        cell.number_format = num_fmt
    except (TypeError, ValueError):
        cell = ws.cell(row, 4, str(value))
    cell.alignment = right


def _emit_disclosure_reading(ws, d: dict, ri: int) -> int:
    """Indented rows with the model's checked reading of the topic (services.disclosure_reading):
    what the filing discloses, then each point with its page and the words it quotes.

    The amount of a point stays in the text, as printed: it is the filing's string ("HK$'000
    1,234"), not a figure the run computed, and the Amount column holds only computed figures.
    Returns the next free row; an entry without a reading is untouched.
    """
    from openpyxl.styles import Alignment, Font

    reading = d.get("reading")
    if not isinstance(reading, dict) or not reading.get("status"):
        return ri
    indent1 = Alignment(indent=1, wrap_text=True, vertical="top")
    indent2 = Alignment(indent=2, wrap_text=True, vertical="top")
    grey = Font(size=9, color="6B7280")
    c = ws.cell(ri, 1, f"Read: {reading.get('status_label') or reading['status']}")
    c.alignment = indent1
    c.font = Font(bold=True, size=9, color="374151")
    ws.cell(ri, 5, reading.get("summary") or "").alignment = Alignment(wrap_text=True,
                                                                       vertical="top")
    ri += 1
    for pt in reading.get("points") or ():
        ws.cell(ri, 1, pt.get("text") or "").alignment = indent2
        ws.cell(ri, 3, pt.get("page") or "")
        amount = " ".join(x for x in (pt.get("currency") or "", pt.get("amount") or "") if x)
        quote = f"\u201c{pt.get('quote') or ''}\u201d"
        c = ws.cell(ri, 5, f"{amount} · {quote}" if amount else quote)
        c.font = grey
        c.alignment = Alignment(wrap_text=True, vertical="top")
        ri += 1
    return ri


def _emit_disclosure_working(ws, d: dict, ri: int, wrap, num_fmt, right) -> int:
    """Indented rows stating HOW a quantified disclosure's figure was arrived at.

    Three things, in the order a reader needs them: the sentence saying what the note discloses,
    the exposure summed per type, and one line per paragraph that fits no type. The currency goes
    in the "Where found" text beside each figure rather than into the Amount cell, which stays
    numeric — and where a breakdown spans two currencies the concept's own row publishes NO total
    (MULTIPLE_CURRENCIES_NOT_AGGREGATED), so these rows are then the only figures there are.

    Returns the next free row. Emits nothing and returns `ri` unchanged when the disclosure
    carries no working, so an ordinary presence-scan entry is untouched.
    """
    from openpyxl.styles import Alignment, Font

    indent1 = Alignment(indent=1)
    indent2 = Alignment(indent=2, wrap_text=True, vertical="top")
    grey = Font(size=9, color="6B7280")
    bold_grey = Font(bold=True, size=9, color="6B7280")
    breakdown = d.get("breakdown") or []
    statements = d.get("statements") or []
    explanation = (d.get("explanation") or "").strip()
    if not breakdown and not statements and not explanation:
        return ri

    def _detail(row: int, currency, *bits: str) -> None:
        text = " · ".join(x for x in (str(currency) if currency else "", *bits) if x)
        if text:
            ws.cell(row, 5, text).font = grey

    if explanation:
        c = ws.cell(ri, 1, explanation)
        c.alignment = indent2
        c.font = grey
        ws.merge_cells(start_row=ri, start_column=1, end_row=ri, end_column=5)
        ri += 1
    if breakdown:
        h = ws.cell(ri, 1, "Exposure by type")
        h.font = bold_grey
        h.alignment = indent1
        ri += 1
        for g in breakdown:
            n = g.get("item_count")
            pages = g.get("source_pages") or []
            ws.cell(ri, 1, str(g.get("type") or "")).alignment = indent1
            _disclosure_amount(ws, ri, g.get("amount"), num_fmt, right)
            _detail(ri, g.get("currency"),
                    f"{n} disclosed item{'s' if isinstance(n, int) and n != 1 else ''}" if n else "",
                    f"p.{', p.'.join(str(p) for p in pages)}" if pages else "")
            ri += 1
    if statements:
        h = ws.cell(ri, 1, "Matters not classified to a type")
        h.font = bold_grey
        h.alignment = indent1
        ri += 1
        for s in statements:
            ws.cell(ri, 1, str(s.get("statement") or "")).alignment = indent2
            _disclosure_amount(ws, ri, s.get("amount"), num_fmt, right)
            note, page = s.get("source_note"), s.get("page")
            _detail(ri, s.get("currency"), f"note {note}" if note else "",
                    f"p.{page}" if page else "")
            ri += 1

    # ── EVERY CONTINGENT LIABILITY, ONE BY ONE, AND WHAT THEY COME TO ─────────────────────────
    #
    # The two sections above are both REDUCTIONS: one sums the exposure per type, the other keeps
    # only the matters that fit no type. An item that WAS classified therefore appeared nowhere on
    # its own, and a reader checking a corporate-guarantee subtotal against the page it cites had
    # nothing to check it against. This is the detail table §6.5 refers to.
    #
    # IN THE WORKBOOK AND NOT ONLY ON THE SCREEN. The Disclosures sheet is where a credit reader
    # actually works, so a table that exists only in the UI is a table most readers never see.
    items = d.get("items") or []
    totals = d.get("item_totals") or []
    if items:
        h = ws.cell(ri, 1, "All contingent liabilities disclosed")
        h.font = bold_grey
        h.alignment = indent1
        ri += 1
        for it in items:
            label = str(it.get("description") or "")
            kind = str(it.get("classification") or "")
            # THE TYPE TRAVELS WITH THE ITEM, because the same description can be classified
            # differently depending on the instrument language beside it, and the reader is being
            # asked to check exactly that judgement.
            ws.cell(ri, 1, f"{label} — {kind}" if kind else label).alignment = indent2
            _disclosure_amount(ws, ri, it.get("amount"), num_fmt, right)
            note, page = it.get("note_number"), it.get("page")
            _detail(ri, it.get("currency"),
                    str(it.get("counterparty") or ""),
                    f"note {note}" if note else "",
                    f"p.{page}" if page else "",
                    # A RESTATEMENT IS MARKED RATHER THAN HIDDEN: it is excluded from the total
                    # below, and a reader who could not see it would not know whether the filing
                    # disclosed the exposure once or twice.
                    "restates another note — excluded from the total"
                    if it.get("duplicate_of") else "")
            ri += 1
        for t in totals:
            n, unpriced = t.get("item_count"), t.get("unpriced")
            dup = t.get("duplicates_excluded")
            # THE LABEL SAYS WHICH KIND OF SUBTOTAL THIS IS. A group where nothing was priced
            # carries no amount at all, and calling that row "Total disclosed" beside an empty
            # Amount cell reads as a total of nought — the opposite of "not disclosed".
            priced = t.get("amount") is not None
            ws.cell(ri, 1, "Total disclosed" if priced
                    else "Disclosed without an amount").font = bold_grey
            ws.cell(ri, 1).alignment = indent1
            _disclosure_amount(ws, ri, t.get("amount"), num_fmt, right)
            # WHAT THE TOTAL DOES NOT INCLUDE, beside it. A sum over eight items where three
            # disclosed no amount is not a total of the exposure, and a reader who cannot see that
            # is misled by arithmetic that is itself correct.
            _detail(ri, t.get("currency"),
                    f"{n} item{'s' if isinstance(n, int) and n != 1 else ''}" if n else "",
                    f"{unpriced} with no amount disclosed" if unpriced else "",
                    f"{dup} restatement{'s' if isinstance(dup, int) and dup != 1 else ''} "
                    f"excluded" if dup else "")
            ri += 1
    return ri




def _emit_nodes(ws, nodes, by_key, period_cols, first_val, conf_col, src_col, locale, r,
                section_fill, total_fill, thin_top, dbl_top, right, num_fmt, ink, scale=1.0,
                calc=None, links=None, measured=None, *, check_col=None, by_check=None,
                stats=None):
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment, Font, PatternFill

    stats = stats if stats is not None else Counter()

    for node in nodes:
        role = node.get("role")
        key = node.get("canonical_key")
        group = by_key.get(key) or []
        row = group[0] if group else None
        label = _label(node, locale)
        # A PER-SHARE AMOUNT OR A SHARE COUNT, under a caption stating the money unit: its label
        # says its own, its figure is not converted, and a per-share amount keeps its cents.
        measure, unit = (measured or {}).get(key, (None, ""))
        if measure:
            label = f"{label} {unit_note(unit)}"
        line_scale = 1.0 if measure else scale
        line_fmt = PER_SHARE_FORMAT if measure == "per_share" else num_fmt

        # A node that carries no figure: a section heading, or a `LineRole.SPACER` gap. Asked with the
        # same predicate `routes.templates` asks for its tree walk and its `line_items` count, so the
        # workbook's rows and the Template screen's lines cannot disagree about what a line is.
        # Tested as `== "header"`, a spacer fell through to the figure branch below and was written
        # out as a ROW — a label, a note cell, a value cell per period and a canonical_key `by_key`
        # would happily attach an extracted figure to: a blank line in the filing exported as a line
        # item of the spread. (`documents._template_skeleton`, which the review grid walks, still
        # branches on "has keyed children" rather than on role, so a spacer would reach that grid as
        # a line and disagree with this sheet. No shipped template declares one, and that walk is not
        # this module's to reconcile.)
        if not is_statement_line(node):
            if role == "header":
                hc = ws.cell(r, 1, label)
                hc.font = Font(bold=True, color=ink)
                for c in range(1, src_col + 1):
                    ws.cell(r, c).fill = section_fill
            r += 1                     # a spacer leaves its row empty — the gap IS what it declares
            # Emit EVERY child (all line items in the template), extracted or not.
            for child in node.get("children", []):
                r = _emit_nodes(ws, [child], by_key, period_cols, first_val, conf_col, src_col,
                                locale, r, section_fill, total_fill, thin_top, dbl_top, right,
                                num_fmt, ink, scale, calc, links, measured, check_col=check_col,
                                by_check=by_check, stats=stats)
            continue

        is_bold = role in ("subtotal", "total")
        lab = ws.cell(r, 1, label)
        lab.font = Font(bold=is_bold, color=ink)
        lab.alignment = Alignment(indent=0 if is_bold else 1)
        ws.cell(r, 2, (row or {}).get("note") or "")

        calc_notes: list[str] = []
        marked: list[tuple] = []            # (cell, fill colour, comment text) — applied last
        check_texts: list[str] = []
        any_figure = False
        stats["lines"] += 1
        for (b, p) in period_cols:
            ci = first_val + period_cols.index((b, p))
            printed = _cell_value(group, b, p)
            computed = ((calc or {}).get((b, p), {}) or {}).get(key)
            check = (by_check or {}).get((key, b, p))
            from app.services.rollups import withheld
            why = withheld(computed) if not (row or {}).get("edited") else None
            if computed is not None and group:
                # A computed line's printed figure is its CHECK: one printing of it, as the
                # check column reads it (`periods.printed_check`). A line with nothing to compute
                # from still shows the sum of the rows it is printed in (the else branch below).
                from app.services.periods import printed_check
                check_figure = printed_check(group, b, p, role)
            else:
                check_figure = printed
            if why == "unread":
                # A TOTAL THAT READ NO PART (U2): the cell is left empty, and the printed figure
                # is written beside it as the check, not put in its place.
                val = None
                label_p = _col("Current" if p == "current" else "Prior", locale)
                if check_figure is not None:
                    calc_notes.append(f"{label_p}: not computed — none of the parts this total "
                                      f"adds has a figure; the document printed "
                                      f"{check_figure:,.0f}.")
            elif why == "incomplete":
                # (lane D) THE FORMULA IS MISSING A PART IT NEEDS: the cell is left empty — neither
                # the partial sum nor the printed figure, which is the check, not a substitute.
                val = None
                label_p = _col("Current" if p == "current" else "Prior", locale)
                labels = {comp.canonical_key: comp.label for comp in computed.components}
                missing = ", ".join(" or ".join(labels.get(k, k) for k in m.split(" | "))
                                    for m in computed.missing_required)
                calc_notes.append(
                    f"{label_p}: not computed — the formula needs {missing}, which has "
                    f"no figure. The parts read come to {computed.value:,.0f}"
                    + (f"; the document printed {check_figure:,.0f}."
                       if check_figure is not None else "."))
            elif computed is not None and computed.computable and not (row or {}).get("edited"):
                # A calculated line carries its computed figure. The printed one is recorded in
                # the comment, and named as a difference when it disagrees.
                val = computed.value
                label_p = _col("Current" if p == "current" else "Prior", locale)
                bits = [f"{label_p}: computed {val:,.0f} = {computed.formula}"]
                from app.services.rollups import check_status
                standing = check_status(computed, check_figure)
                if standing == "agrees_within_rounding":
                    bits.append(f"agrees with the printed {check_figure:,.0f} within the printed "
                                f"rounding")
                elif check_figure is not None and standing == "differs":
                    bits.append(f"document printed {check_figure:,.0f} "
                                f"(difference {check_figure - val:,.0f})")
                elif check_figure is not None:
                    bits.append(f"agrees with the printed {check_figure:,.0f}")
                else:
                    bits.append("the document did not print this subtotal")
                calc_notes.append(" · ".join(bits))
            else:
                val = printed
                if computed is not None and not computed.computable and printed is not None:
                    calc_notes.append(f"{_col('Current' if p == 'current' else 'Prior', locale)}: "
                                      f"printed {printed:,.0f}; none of this line's components "
                                      f"were extracted, so it could not be recomputed")
            if val is not None and line_scale != 1.0:
                val = round(val * line_scale)

            cell = ws.cell(r, ci, val)
            cell.number_format = line_fmt
            any_figure = any_figure or val is not None
            # (lane F) THE CELL ITSELF SAYS WHAT IS IN DOUBT, not only the label's comment: a figure
            # of the line in review for this column, and a computed total its printed figure
            # contradicts, or that its formula could not complete (lane D).
            slot = _col("Current" if p == "current" else "Prior", locale)
            if len(period_cols) > 2:
                slot = f"{_BASIS_LABEL.get(b, {}).get(locale, b)} {slot}"
            notes_here = []
            doubtful = [v for x in group for v in (x.get("values") or ())
                        if _in_review(v) and (v.get("basis") or "consolidated") == b
                        and v.get("period_label") == p]
            fill = None
            if doubtful and val is not None:
                stats["in_review"] += 1
                notes_here.append("In review: " + "; ".join(dict.fromkeys(
                    _review_why(v) for v in doubtful)))
                fill = _REVIEW_FILL
            if check is not None and check["status"] in CHECK_MARKED:
                stats["check_" + check["status"]] += 1
                notes_here.append(_check_text(check, slot))
                fill = _CHECK_FILL
            if check is not None:
                check_texts.append(("✓ " if check["status"] == CHECK_AGREES else
                                    "≈ " if check["status"] == CHECK_ROUNDING else
                                    "✗ " if check["status"] == CHECK_DIFFERS else "")
                                   + _check_text(check, slot))
            if notes_here:
                marked.append((cell, fill, "\n".join(notes_here)))

            # LINKED TO THE LINE ITEMS SHEET AS A HYPERLINK, KEEPING THE FIGURE IN THE CELL.
            #
            # A CELL REFERENCE WAS TRIED FIRST AND IS WRONG HERE. `='Line Items'!E256` traces
            # beautifully and empties the cell of its number: openpyxl, pandas, and anything else
            # reading the file without evaluating it sees the formula string. Measured, the first
            # thing that broke was `test_units.test_export_applies_unit_conversion`, which asserts
            # the unit-converted 1,204,000 is visible on the Balance Sheet — it was, and then it
            # was a formula. Every programmatic consumer of this export would have read the same
            # way, and the brief was that these sheets stay as they are AND gain a link, which a
            # reference cannot do because it replaces what it links from.
            #
            # So the figure stays and the traceback rides alongside it. Clicking the cell jumps to
            # this line's row on the Line Items sheet, where its sub-lines and the note rows it was
            # assembled from are listed with their own pages.
            ref = (links or {}).get((key, b, p))
            if ref is not None and val is not None:
                address, theirs = ref
                # Only where the two sheets agree about the figure. This sheet writes the COMPUTED
                # value for a calculated node and the Line Items sheet reports the extracted row;
                # where they differ, the difference is the finding in this cell's own comment, and
                # a link inviting the reader to "trace back" to a different number is worse than
                # no link.
                if theirs is not None and abs(float(theirs) - float(val)) <= 0.5:
                    cell.hyperlink = f"#{address}"
            cell.alignment = right
            if is_bold:
                cell.font = Font(bold=True)

        if row is not None:
            confs = [c for x in group if isinstance(c := shown_score(x), (int, float))]
            conf = min(confs) if confs else None
            ws.cell(r, conf_col, f"{round(conf * 100)}%" if conf is not None else "")
            # Every page a contributing line came from, so the source column stays truthful for
            # a combined figure instead of naming only the first.
            # One entry per PLACE, not per label. Deduping on the label was safe only while the
            # label was the sheet number, which is unique per page by construction; a printed folio
            # is not, because a page whose footer could not be read falls back to its sheet position
            # and can collide with another page's folio. That would drop a real source silently.
            srcs: dict[tuple, str] = {}
            for x in group:
                vals = x.get("values") or []
                prov = vals[0].get("provenance") if vals else None
                where = _prov_str(prov)
                if where:
                    srcs.setdefault(
                        ((prov or {}).get("source_kind"), (prov or {}).get("page_index"),
                         (prov or {}).get("sheet"), (prov or {}).get("cell")), where)
            ws.cell(r, src_col, " · ".join(srcs.values()))
            notes = []
            # Edited items carry their formula into the workbook as a cell note (the value is
            # the applied result; the formula is preserved for audit).
            if row.get("edited") and row.get("formula"):
                notes.append(f"Edited · formula: {row['formula']}")
            for slot, meta in sorted((row.get("edit_comments") or {}).items()):
                if (meta or {}).get("text"):
                    who = f" — {meta['by']}" if meta.get("by") else ""
                    when = f" ({meta['at']})" if meta.get("at") else ""
                    notes.append(f"Edit note [{slot}]{who}{when}: {meta['text']}")
            trace = _contribution_note(group, *period_cols[0]) if period_cols else None
            if trace:
                notes.append(trace)
            quoted = disclosure_text(row)
            if quoted:
                notes.append(quoted)
            # Which of the line's figures are in review, per slot, and why.
            notes += _review_notes(group)
            notes += calc_notes
            if notes:
                from openpyxl.comments import Comment
                lab.comment = Comment("\n\n".join(notes), "FinExtract")
        elif calc_notes:
            # A calculated line the document never printed has no extracted row of its own, so
            # this is the only place its arithmetic can be recorded.
            from openpyxl.comments import Comment
            lab.comment = Comment("\n\n".join(calc_notes), "FinExtract")

        if any_figure:
            stats["with_figure"] += 1
        if check_col and check_texts:
            cc = ws.cell(r, check_col, " · ".join(check_texts))
            cc.font = Font(size=9, color="B42318" if any(t.startswith("✗") for t in check_texts)
                           else "6B7280")
        last = check_col or src_col
        if role == "subtotal":
            for c in range(1, last + 1):
                ws.cell(r, c).border = thin_top
        elif role == "total":
            for c in range(1, last + 1):
                ws.cell(r, c).border = dbl_top
                ws.cell(r, c).fill = total_fill
        # MARKED LAST, so a total's row fill does not hide the cell's own colour.
        for cell, fill, text in marked:
            cell.comment = Comment(text, "FinExtract")
            if fill:
                cell.fill = PatternFill("solid", fgColor=fill)
        r += 1
    return r


_STMT_WORDS = {"balance_sheet": "balance sheet", "profit_and_loss": "income statement",
               "cash_flow": "cash flow statement"}


def _write_sheet_status(ws, row: int, stats: Counter, stype: str, locale: str,
                        pages: list[str] | None, switched_off: bool) -> None:
    """The line under a statement sheet's title saying what the sheet holds — and, for a sheet
    with no figure at all, why (in red): its section switched off on Page Scope, no page read as
    the statement, or the pages read as it giving no figure a line of the template."""
    from openpyxl.styles import Font

    lines, filled = stats.get("lines", 0), stats.get("with_figure", 0)
    words = _STMT_WORDS.get(stype, stype.replace("_", " "))
    if filled == 0:
        if switched_off:
            why = "its section is switched off on Page Scope"
        elif not pages:
            why = f"no page of the filing was read as the {words}"
        else:
            listed = ", ".join(pages[:8]) + (f" and {len(pages) - 8} more" if len(pages) > 8 else "")
            why = (f"{listed} {'was' if len(pages) == 1 else 'were'} read as the {words}, but no "
                   f"figure on {'it' if len(pages) == 1 else 'them'} reached a line of this template")
        cell = ws.cell(row, 1, f"No figure of this statement was read: {why}. The lines below "
                               f"are the template's, all empty.")
        cell.font = Font(bold=True, size=9, color="B42318")
        return
    bits = [f"Figures on {filled} of {lines} lines"]
    if stats.get("in_review"):
        bits.append(f"{stats['in_review']} in review (orange)")
    if stats.get("check_differs"):
        bits.append(f"{stats['check_differs']} computed total(s) the printed figure contradicts "
                    f"(yellow; see the Check column)")
    if stats.get("check_incomplete"):
        bits.append(f"{stats['check_incomplete']} total(s) not computed: a part is missing")
    if stats.get("check_unread"):
        bits.append(f"{stats['check_unread']} total(s) not computed: none of their parts was read "
                    f"(the printed figure is the check)")
    ws.cell(row, 1, " · ".join(bits) + ".").font = Font(size=9, color="6B7280")


def _add_review_sheet(wb, rows: list[dict]) -> None:
    """An "In review" sheet: every figure `review_state.annotate` marked, one row each, with its
    line, caption, column, figure, page and reasons. Nothing is added when no figure is in review."""
    from openpyxl.styles import Font, PatternFill

    found = [(r, v) for r in rows for v in (r.get("values") or ()) if _in_review(v)]
    if not found:
        return
    ws = wb.create_sheet("In review")
    head = ["Mapped to", "Line item", "Basis", "Period", "Figure", "Source", "Why"]
    ws.append(head)
    for i in range(1, len(head) + 1):
        c = ws.cell(1, i)
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="243044")
    for r, v in found:
        ws.append([r.get("canonical_key") or "", r.get("source_label") or "",
                   v.get("basis") or "consolidated",
                   v.get("period_display") or v.get("period_label") or "",
                   _num(v.get("value")) if _num(v.get("value")) is not None else v.get("value"),
                   _prov_str(v.get("provenance")), _review_why(v)])
    ws.freeze_panes = "A2"
    for col, width in zip("ABCDEFG", (40, 40, 13, 16, 16, 10, 60)):
        ws.column_dimensions[col].width = width


def _in_review_text(value: dict) -> str:
    """"In review: <reasons>" for a served value `services.review_state.annotate` marked."""
    why = ", ".join(str(w) for w in (value.get("review_reasons") or ()))
    return f"In review: {why}" if why else "In review"


def _review_notes(group: list[dict]) -> list[str]:
    """One "In review [basis/period]: <reasons>" line per figure of the line that is in review."""
    out: list[str] = []
    for x in group:
        for v in x.get("values") or ():
            if isinstance(v, dict) and v.get("in_review"):
                why = ", ".join(str(w) for w in (v.get("review_reasons") or ()))
                line = f"In review [{v.get('basis')}/{v.get('period_label')}]" + (
                    f": {why}" if why else "")
                if line not in out:
                    out.append(line)
    return out


def _apply_units(v, scale: float):
    if v is None:
        return None
    return round(v * scale)


def build_json(statements: dict, notes_index: list, note_detail: dict, *,
               basis: str = "consolidated", currency: str = "INR", units: str = "crore") -> bytes:
    payload = {
        "entity": "Reliance Industries Ltd",
        "period": "FY2024-25",
        "dataset": basis,
        "units": f"{currency}_{units}".lower(),
        "statements": {},
        "notes": [],
    }
    for key, st in statements.items():
        rows = []
        for r in st["rows"]:
            if r.get("kind") in ("section", "subhead"):
                continue
            rows.append({
                "item": r["label"],
                "value": r.get("v1"),
                "value_prior": r.get("v2"),
                "note_ref": r.get("note"),
                "confidence": (CONF_PCT.get(r.get("conf"), None) or 0) / 100 if r.get("conf") else None,
                "kind": r.get("kind", "item"),
            })
        payload["statements"][key] = rows
    for n in notes_index:
        entry = {"note": n["no"], "title": n["title"]}
        if n["no"] in note_detail:
            entry["reconciliation"] = note_detail[n["no"]]["reconciliation"]
        payload["notes"].append(entry)
    return json.dumps(payload, indent=2).encode("utf-8")


def build_xlsx(statements: dict, notes_index: list, note_detail: dict, *,
               basis: str = "consolidated", currency: str = "INR", units: str = "crore",
               include: dict | None = None) -> bytes:
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill

    include = include or {}
    wb = openpyxl.Workbook()
    header_fill = PatternFill("solid", fgColor="217346")
    header_font = Font(color="FFFFFF", bold=True)
    total_font = Font(bold=True)

    first = True
    for key, st in statements.items():
        ws = wb.active if first else wb.create_sheet()
        ws.title = st["label"][:31]
        first = False

        cols = ["#", "Line item", "FY25", "FY24", "Note"]
        if include.get("confidence", True):
            cols.append("Conf.")
        ws.append(cols)
        for ci, _ in enumerate(cols, start=1):
            c = ws.cell(row=1, column=ci)
            c.fill = header_fill
            c.font = header_font
            c.alignment = Alignment(horizontal="left" if ci <= 2 else "right")

        n = 0
        for r in st["rows"]:
            kind = r.get("kind", "item")
            if kind in ("section", "subhead"):
                ws.append(["", r["label"]])
                ws.cell(row=ws.max_row, column=2).font = total_font
                continue
            n += 1
            conf_pct = CONF_PCT.get(r.get("conf")) if r.get("conf") else None
            row = [n, r["label"], r.get("v1"), r.get("v2"), r.get("note", "")]
            if include.get("confidence", True):
                row.append(f"{conf_pct}%" if conf_pct else "ƒ")
            ws.append(row)
            if kind in ("subtotal", "total"):
                for ci in range(1, len(cols) + 1):
                    ws.cell(row=ws.max_row, column=ci).font = total_font

        widths = [5, 42, 12, 12, 8, 8]
        for ci, w in enumerate(widths[:len(cols)], start=1):
            ws.column_dimensions[openpyxl.utils.get_column_letter(ci)].width = w

    # Separate All-notes sheet.
    if include.get("notes_sheet", True):
        ws = wb.create_sheet("All notes")
        ws.append(["Note", "Particulars", "FY25", "FY24"])
        for ci in range(1, 5):
            ws.cell(row=1, column=ci).fill = header_fill
            ws.cell(row=1, column=ci).font = header_font
        for n in notes_index:
            detail = note_detail.get(n["no"])
            if detail:
                for dr in detail["rows"]:
                    ws.append([f"N{n['no']}", dr["label"], dr.get("v1"), dr.get("v2")])
            else:
                ws.append([f"N{n['no']}", n["title"], "", ""])
        ws.column_dimensions["B"].width = 48

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
