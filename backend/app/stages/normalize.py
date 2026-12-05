"""Sign & unit normalization stage — and what the rulebook expects the fact to be.

Produces the sign-normalized ``ExtractedValue.value`` from the printed ``value_raw`` using
signals the printed magnitude alone doesn't carry:

* ``Less:`` / ``Add:`` label cues — a line prefixed "Less:" is a deduction (negative);
  "Add:" is an addition (positive).
* the ontology's ``sign_rule.flip_if_label_matches`` regexes for the mapped concept — the
  ontology author's targeted sign corrections.

The printed-sign tier (parentheses / trailing minus) is already decoded into ``value_raw``
by ``services.numbers`` at extraction; this stage layers the label-driven corrections on top.
Values with no applicable cue keep ``value == value_raw``.

WHERE PARENTHESES ARE DECIDED, and why the global switch is reported rather than honoured.
``parse_number`` reads the LOCALE's ``number_format.negative`` (``["paren", "minus"]``), which is
the live switch and the right altitude for it: parentheses-as-negative is a convention of how a
filing is printed. ``global_rules.paren_means_negative`` is a second copy of the same switch that
the parser never sees, and it cannot be honoured after the fact — only the signed magnitude
survives extraction, so nothing downstream could tell "(600)" from "-600" in order to undo one
and not the other. The duplicate switch that pretended otherwise has been removed from
``GlobalRules``: parentheses are decided by ``number_format_by_locale`` alone, at the one point
where the printed text is still in hand.

Once a value is normalised, two v2 declarations say what the resulting FACT is supposed to look
like, and both are checked here because this is the stage that finishes the number:

* ``sign_convention`` (``positive_expected`` / ``negative_expected`` / ``either``) is an
  EXPECTATION, not a transformation — the rulebook says so in as many words: "a concept whose
  sign_convention is positive_expected or negative_expected but whose loaded value carries the
  opposite sign is a review trigger, not an auto-correction". So a figure arriving with the wrong
  sign is flagged and its sign confidence drops; the value is left exactly as reported.
  ``sign_rule`` keeps doing the normalising — the two are different jobs on purpose, since a
  concept can legitimately want a targeted flip AND an expected sign.

  ONE EXCEPTION, and the rulebook states it as a separate rule beside that one:
  ``sign_convention.unsigned_source`` — "where a filing prints expenses as unsigned positives in a
  by-nature list, negate on load and set sign_normalised: true on the fact so the transformation is
  auditable". That is a different claim about a different thing. The expectation sentence is about
  ONE row disagreeing with its siblings, which is a mis-mapping and must not be papered over by a
  flip. This one is about a whole statement's expenses being printed without signs, which is a house
  style with no row to suspect — and leaving it alone is not neutral, because the template's
  subtotals are signed sums (``pl_gross_profit = sum(revenue, cost_of_goods_sold)``), so every
  subtotal on such a filing comes out wrong and every ratio built on one with it.
  ``_negate_unsigned_expenses`` implements it, and the test that separates the two cases is
  unanimity across the statement — see that method and ``_UNSIGNED_COHORT_MIN``.

* ``temporality`` (instant / duration) and ``unit_of_account`` (balance / flow / subtotal) say
  whether the concept is a position at a date or a movement over a period. The balance-sheet
  non-controlling-interests BALANCE and the profit-attribution FLOW share their caption exactly,
  and the filing prints them in different statements; a caption match alone will happily file the
  P&L figure on the balance sheet, where it is individually plausible and every subtotal still
  ties. The two are different facts, so the figure is NOT merged into the concept: the row keeps
  its value and provenance and loses the concept, which puts it in the review queue instead of on
  the balance sheet. The statement each temporality belongs to is read from the rulebook too — an
  ontology that declares its balance-sheet sections ``duration`` gets no such finding.
"""
from __future__ import annotations

import re
from decimal import Decimal

from app.core.models import DocumentModel
from app.core.models.enums import LineRole, PrintedIn
from app.core.models.line_item import UnitContext
from app.core.stage import PipelineContext
from app.schemas.line_items import SIGN_KEY_DEFAULTS
from app.services.buckets import statement_resolver

# A DEDUCTION CUE, and only that. "Less:" / "Less " / "Deduct" opening the caption, or "less:" as a
# word inside it ("Gross amount less: impairment"). It used to match "Less than one year" (a
# maturity bucket, which a note row of a maturity table is) and "Unless:" / "Doubtless:", and the
# match negates the figure.
#
# NOT INSIDE A BRACKETED SIGN NOTE. An English CAS face says how a line is signed in brackets after
# its caption — Moutai 2025 (p80) "III. Operating profit (or less: losses)", "V. Net profit (or less:
# net loss)" — and the "less:" there is not a deduction: the three profits were read as negatives.
_LESS = re.compile(r"^\s*(?:less|deduct)\b(?!\s+than\b)|\bless\s*:(?![^()]*\))", re.IGNORECASE)
_ADD = re.compile(r"^\s*add\b|add:", re.IGNORECASE)


def _prints_both_signs(li) -> bool:
    """Whether a row prints a figure in parentheses in one column and a bare one in another.

    ON A FORM 10-K THAT ROW IS SIGNED AS PRINTED, whatever its caption opens on. A US statement
    prints every figure with the sign it adds with, and a "Less:" in front of it is narrative: a
    10-K's statement of comprehensive income prints "Less: reclassification adjustment for net
    (gains) losses included in net income" with the reclassification's own sign, and the block's net
    change is the change plus it as printed. Alphabet 2025, available-for-sale securities: change
    1,344 / (116) / 1,146, reclassification 1,168 / 782 / (169), net change 2,512 / 666 / 977 —
    and the cash flow hedges (214) / (166) / 164 against a net change of (46) / 609 / (615). The
    "Less:" rule's -|figure| turned 1,168, 782 and 164 negative, so two of the six net changes no
    longer added up. A row whose every figure is positive is still a deduction the caption names,
    and one whose every figure is negative is unchanged by -|figure|; only a row printing both signs
    proves the signs are its own.

    fix-all r4 lane A: ON EVERY FILING, not only a 10-K. The test is the row's own layout — one
    column bracketed, the other bare — never a printed total, and a magnitude row (every figure
    unsigned) is still deducted. Mukand 2024-25 standalone cash flow (sheet 122) prints 'Cash Flow
    from Operations 159.77 / 93.58', then 'Less : Direct taxes paid (net of refunds) 8.65 / (2.37)':
    a net refund in 2024-25 and a payment in 2023-24, each with its own sign. The cue's -|figure|
    made both a payment. Of the 51 runs of the round-4 kit only that row and Alphabet's two
    reclassifications print both signs under a "Less:"/"Add:" cue.
    """
    raws = [ev.value_raw for ev in li.values.values() if ev.value_raw is not None]
    return any(r < 0 for r in raws) and any(r > 0 for r in raws)


# "Amounts in ₹ crore", "(RMB'000)", "in thousands of USD", "figures in HK$ million" …
_UNIT_SCALE = {"thousand": Decimal(1_000), "lakh": Decimal(100_000), "lac": Decimal(100_000),
               "ten thousand": Decimal(10_000),
               "million": Decimal(1_000_000), "mn": Decimal(1_000_000),
               "hundred million": Decimal(100_000_000),
               "crore": Decimal(10_000_000), "cr": Decimal(10_000_000),
               "billion": Decimal(1_000_000_000), "bn": Decimal(1_000_000_000)}
# Most real filings never spell the scale out: the statement column head simply reads
# "RMB'000" / "HK$’000" / "人民幣千元". Those idioms ARE the declaration, so they are matched
# alongside the spelled-out words — including the curly apostrophe, which is what a PDF text
# layer almost always yields. Patterns are tried in order at the leftmost match, so the longer
# idiom wins where two overlap ('000,000 over '000, 百萬 over 萬).
_SCALE_PATTERNS = [
    (re.compile(r"(?<![\d.])['’`]0{3}[,.]0{3}"), "million"),        # RMB'000,000
    (re.compile(r"(?<![\d.])['’`]0{3}"), "thousand"),               # RMB'000, HK$’000, ₹'000
    (re.compile(r"百萬|百万"), "million"),
    (re.compile(r"千元"), "thousand"),        # 人民幣千元 — bare 千 is too weak to trust
    # …and a bare 亿/万 is weaker still, so the same caution has to apply to them. These used to
    # match ANYWHERE in the scanned text, and Chinese narrative prose is full of them — a business
    # review reading "营业收入10.5亿元" is not a units declaration. Measured on a 210-page CSRC
    # filing whose statements are presented in plain 元: detection returned scale_factor
    # 100,000,000 ("hundred million") from the front matter, i.e. every figure in the document
    # declared 100-million-fold too large. A units declaration writes the 元: 单位：万元,
    # 人民币亿元. The explicit 单位/金额单位 prefix is honoured without it, because that phrasing
    # IS the declaration and leaves no room for doubt.
    # What separates a DECLARATION from a MEASUREMENT is a figure in front of the unit: "单位：亿元"
    # and "人民币亿元" declare the whole statement's scale, while "营业收入10.5亿元" is a sentence
    # about one number. Requiring 元 was not enough on its own — narrative prose writes 元 as
    # readily as a column head does.
    #
    # A single-character lookbehind is not enough either, and that is what a PDF text layer
    # punishes: it breaks these strings apart, so the same sentence arrives as "营业收入 10.5 亿元"
    # and the character before 亿 is a SPACE. `_NO_FIGURE_BEFORE` therefore looks back past
    # whitespace for a digit, and is applied to these two entries only — see `_scan_scale`. The
    # '000 patterns above keep their own inline guard, since "'000" cannot be spaced apart.
    (re.compile(r"(?:億|亿)元|(?:金额|金額)?单位\s*[:：]\s*(?:億|亿)"), "hundred million"),
    (re.compile(r"(?:萬|万)元|(?:金额|金額)?单位\s*[:：]\s*(?:萬|万)"), "ten thousand"),
    (re.compile(r"\b(thousands?|lakhs?|lacs?|millions?|mn|crores?|cr|billions?|bn)\b",
                re.IGNORECASE), None),                              # label taken from the match
]
# MATCHED IN LIST ORDER (see the `next(...)` below), not by position in the text — so every
# COMPOUND currency name has to precede the bare 元 at the end. 港元, 日元, 美元 and 新台币 all
# contain 元, and a PRC filing that declares only "单位：元" has nothing else to go on.
#
# That bare 元 is why this list needed touching: a CSRC filing states its unit as 元 or 人民币元,
# and with no entry for it detection returned currency "" — the front end then had no currency to
# show at all, so a ¥254,937,045 balance rendered as a bare number on screen. HKD came through on
# an HKEX filing because "HK$" is unmissable; RMB did not, because the character it hangs on was
# absent from this table.
# "RUPEES" IS A DECLARATION TOO. Laurus Labs states every face's unit as "(All amounts in Crore Rupees
# …)" and prints ₹ only where its font maps it (the EPS caption on some pages, "(`)" on others), so a
# scan reaching the standalone face first read crores with no currency, and every request said
# "crores (x10,000,000), currency not stated" over figures the filing says are rupees.
#
# A RUPEE IS NOT ALWAYS INDIAN. Mauritius, Sri Lanka, Pakistan, Nepal and the Seychelles print their
# figures in rupees too, and say so the same way — "Rs'000", "Rupees" — so "rs." and "rupee" name a
# rupee (`_RUPEE`), and which one is decided by the country the document is about
# (`_resolve_rupee`). MEASURED on Vivo Energy Mauritius 2025: every statement is headed "Rs’000",
# which set the scale and no currency at all ("normalize:units=thousand/unknown_ccy"); declared as
# a fixed INR it would have stamped Mauritian rupees Indian. "₹" and "INR" are the Indian rupee
# whatever the document is about, and so are "MUR" and "Mauritian rupees" the Mauritian one —
# Phoenix Beverages and Gamma Civic head their statements "MUR '000" and "MUR".
_RUPEE = "rupee"
_CCY = [("₹", "INR"), ("inr", "INR"), ("mauritian rupee", "MUR"), ("mur", "MUR"),
        ("rs.", _RUPEE), ("rs'000", _RUPEE), ("rupee", _RUPEE),
        ("hk$", "HKD"), ("hkd", "HKD"), ("港幣", "HKD"), ("港币", "HKD"), ("港元", "HKD"),
        ("rmb", "CNY"), ("cny", "CNY"), ("人民幣", "CNY"), ("人民币", "CNY"),
        ("us$", "USD"), ("usd", "USD"), ("美元", "USD"),
        ("新台幣", "TWD"), ("新台币", "TWD"), ("日圓", "JPY"), ("日元", "JPY"),
        ("歐元", "EUR"), ("欧元", "EUR"),
        ("$", "USD"), ("€", "EUR"), ("eur", "EUR"), ("£", "GBP"), ("gbp", "GBP"),
        # LAST, and only after every compound above has had its chance: on a Chinese filing a
        # lone 元 or ¥ means renminbi.
        ("¥", "CNY"), ("元", "CNY")]


# A LATIN CURRENCY CODE IS A WORD OF ITS OWN. Matched as a bare substring, "rs." was found in
# "years.", "others." and "officers.", and because the table is tried in its own order, every filing
# whose scanned pages printed such a word read as rupees before "$" was ever tried: Alphabet's 2025
# 10-K came out "million/INR", and its EPS was stamped "INR per share". The same held for "eur" in
# "entrepreneur" and "inr" inside any word. Symbols ("$", "₹", "hk$") and Han tokens stand as they are.
_LATIN_TOKEN = re.compile(r"^[a-z.]+$")
# …in the singular or the plural: Laurus Labs declares "(All amounts in Crore Rupees …)".
# "Rs’000" is the rupee's units idiom, set like "RMB'000" with either apostrophe. Spelled out
# because a bare "rs" followed by an apostrophe is the end of "shareholders' equity".
_RUPEE_THOUSANDS = re.compile(r"(?<![a-z])rs\s?['’‘`]\s?0{3}")
_CCY_RX = [(_RUPEE_THOUSANDS if tok == "rs'000"
            else re.compile(rf"(?<![a-z]){re.escape(tok)}{'' if tok.endswith('.') else 's?'}(?![a-z])")
            if _LATIN_TOKEN.match(tok) else None, tok, code) for tok, code in _CCY]
# The countries whose currency is called the rupee, each by how a document names it. The Indian
# rupee is the default: a rupee filing that names none of them is read as it always was.
_RUPEE_COUNTRIES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("MUR", re.compile(r"(?<![a-z])mauriti(?:us|an)(?![a-z])")),
    ("LKR", re.compile(r"(?<![a-z])sri\s+lanka")),
    ("PKR", re.compile(r"(?<![a-z])pakistan")),
    ("NPR", re.compile(r"(?<![a-z])nepal")),
    ("SCR", re.compile(r"(?<![a-z])seychell")),
    # "Indian Ocean" names a sea, not India: all 16 of Phoenix Beverages' "India" hits are the
    # ocean, and an island filing that names the ocean as often as its own country tied to INR.
    ("INR", re.compile(r"(?<![a-z])india(?:n)?(?![a-z])(?!\s+ocean)")),
)


def _currency_in(text: str, document: str | None = None) -> str | None:
    """The first currency of `_CCY`, in the table's order, that `text` names.

    Which rupee a "Rs" or "rupees" is, is the DOCUMENT's question, not the page's: ``document`` is
    the whole document's lower-cased text (`_resolve_rupee`), and without it a rupee is India's,
    as it always was."""
    code = next((code for rx, tok, code in _CCY_RX
                 if (rx.search(text) if rx is not None else tok in text)), None)
    if code == _RUPEE:
        return _resolve_rupee(document) if document else "INR"
    return code


def _names_indian_rupee(text: str) -> bool:
    """Whether `text` names the Indian rupee itself ("₹", "INR"), not merely a rupee."""
    return "₹" in text or bool(re.search(r"(?<![a-z])inr(?![a-z])", text))


def _resolve_rupee(document: str) -> str:
    """Which rupee a document's "Rs" is: the rupee country it names most often, else India's.

    Counted over the WHOLE document, because the statement faces name no country and a cover is
    often a picture (Vivo's is). Most often, not at all: an Indian group names its Mauritian
    holding company in a list of subsidiaries, and a Mauritian company names India among its
    markets, and neither changes whose rupees the statements are printed in. Measured on the test
    filings: the five Mauritian reports name Mauritius 110 to 255 times and India at most 16; every
    Indian report names India far more often than any other rupee country.
    """
    counts = {code: len(rx.findall(document)) for code, rx in _RUPEE_COUNTRIES}
    best = max(counts, key=lambda c: (counts[c], c == "INR"))
    return best if counts[best] else "INR"


# A figure standing in front of the unit, across any amount of whitespace the text layer inserted.
# "10.5 亿元" is a measurement; "单位： 亿元" is a declaration.
_NO_FIGURE_BEFORE = re.compile(r"[\d.]\s*$")
# The CJK amount-unit entries, by label — the only ones the guard applies to.
_FIGURE_SENSITIVE = {"hundred million", "ten thousand"}
# A SCALE WORD THAT COUNTS SOMETHING IS NOT A UNIT. "connections with millions of consumers" on
# Asian Paints' cover declared the whole filing in millions, scanned ahead of the faces that print
# "(₹ in Crores)", so every request said 'INR millions (x1,000,000)' over figures in crores — 10x
# low for anyone who trusted it. "in thousands of US dollars" and "millions of rupees" ARE
# declarations, so a word followed by "of" is refused only when what follows is not a currency.
_COUNT_OF = re.compile(r"\s+of\s+(?!(?:the\s+)?(?:indian\s+|hong\s+kong\s+|us\s+|u\.s\.\s+|"
                       r"new\s+taiwan\s+)?(?:rupees?|rs\b|inr|₹|dollars?|usd|us\$|hk\$|hkd|"
                       r"renminbi|rmb|cny|yuan|euros?|eur|pounds?|gbp|yen|jpy)\b)[a-z]")
_SPELLED_SCALES = {"thousand", "lakh", "lac", "million", "mn", "crore", "cr", "billion", "bn"}


# A SPELLED SCALE IN THE FRONT MATTER IS A DECLARATION ONLY IN A DECLARATION'S FORM: straight after
# a currency or after "in" — "(₹ in crores)", "Amounts in ₹ crore", "Indian Rupees in Crores",
# "(In millions, except per share data)", "HK$ million". The front matter is the cover and its
# facing page, and a cover is written to be read, not to declare a unit:
#   Hindustan Unilever 2024-25   "Aspire: unlocking a billion aspirations"
#   JSW Steel 2024-25            "his life was an inspirational journey leading millions to …"
#   Chemplast Sanmar 2024-25     "Market capitalisation as on March 31, 2025 : ` 6,878.56 crores"
# Each was scanned ahead of the statement faces and ended the search: HUL read "billion" and JSW
# "million" over figures every face prints in ₹ crores — a hundred- and a ten-fold error in the
# unit every request and export is told — and Chemplast read its crores off a market
# capitalisation, so its currency, which the faces state as "Indian Rupees", was never read.
_DECLARED_BEFORE = re.compile(
    r"(?:\bin|₹|`|\brs\.?|\binr|\brupees?|hk\$|\bhkd|\brmb|\bcny|us\$|\busd|\$|€|\beur|£|\bgbp)"
    r"\s*[('’]?\s*$", re.IGNORECASE)


def _scan_scale(text: str, *, front_matter: bool = False) -> str | None:
    """The scale label declared in `text`, preferring the earliest declaration in reading order.

    A CJK unit is accepted only where no figure precedes it. Without that, one sentence of a
    business review ("营业收入 10.5 亿元") declared an entire filing to be presented in
    hundred-millions — measured on a CSRC filing whose statements are in plain 元, which came out
    carrying scale_factor 100,000,000.

    In the FRONT MATTER a spelled scale counts only in a declaration's form (`_DECLARED_BEFORE`).
    """
    best: tuple[int, str] | None = None
    for rx, label in _SCALE_PATTERNS:
        for m in rx.finditer(text):
            word = (label or m.group(1).rstrip("s")).lower()
            # `finditer`, not `search`, because the FIRST occurrence may be a measurement while a
            # real declaration follows it — taking only the first would hide the true one.
            if word in _FIGURE_SENSITIVE and _NO_FIGURE_BEFORE.search(text[:m.start()]):
                continue
            if word in _SPELLED_SCALES and label is None and _COUNT_OF.match(text, m.end()):
                continue
            if (front_matter and word in _SPELLED_SCALES and label is None
                    and not _DECLARED_BEFORE.search(text[max(0, m.start() - 24):m.start()])):
                continue
            if best is None or m.start() < best[0]:
                best = (m.start(), word)
            break
    return best[1] if best else None


# ── THE STATEMENTS' OWN UNITS DECLARATION, DECIDED BY THE STATEMENTS ─────────────────────────
#
# The rulebook says it in one sentence (`scope_selection.units_and_currency.rule`): "Resolve
# currency and scale from the statement header, not the cover page". The scan this replaces read
# the front matter and then the face pages IN PAGE ORDER, and the first chunk that printed ANY
# scale word anywhere ended it, with the first currency of a fixed table found anywhere on the
# pages before it. Measured on one annual report from each of the 50 largest economies, at the
# Mauritius head (7e6b46b), the units line was right on 14 of 50 exports:
#
#   * A PAGE TAKEN AS A FACE DECIDED FOR THE STATEMENTS. ADNOC Gas (ae) prints USD'000 over every
#     statement and "US$ million" over the CFO's table on sheet 17, which came first: every figure
#     was labelled a thousand times too large. Edita (eg, full EGP) read "billion" from "EGP 9.5
#     billion" in its MD&A; Delta Thailand (th, "(Unit: Baht)") read "million" from a note headed
#     "(Unit: Million Baht)" that also named "INR 339 million" — THB came out INR.
#   * A DECLARATION WITH NO SCALE WORD DID NOT COUNT. "(Unit: Baht)", "Amount in Taka", a column
#     head "EGP" say the figures are in units; the scan walked past them.
#   * THE COMPACT FORMS WERE NOT A SCALE: "€M" (Ryanair), "EURm" (Nokia), "ThUS$" (LATAM),
#     "US$(000)" (Buenaventura), "MSEK" (Atlas Copco), "Rm" (Sasol), "S$ Mil" (Singtel).
#   * THE CURRENCY WAS THE FIRST OF EIGHT IN TABLE ORDER, ANYWHERE ON THE PAGE. "$" sits before
#     "€", so a euro filing whose first scanned page printed "$/bbl" (Eni) or "€ per $" (Ahold) was
#     USD; CHF, CAD, BRL, MXN, KRW, SEK, DKK, PLN, ZAR and fifteen more were not known at all, and
#     "In millions of CHF" was refused as a COUNT ("millions of <not a currency>").
#
# SO THE STATEMENTS DECIDE, BY MAJORITY. Every resolved face page casts one vote: the first units
# declaration it prints (`_page_units`) — a scale phrase in a declaration's form (no figure in front
# of it or straight after it: "(€ million)", "In millions of CHF", "RMB’000", "S$ Mil", "€M"), or,
# with no scale word on the page, an explicit currency-only declaration ("(Unit: Baht)", "Amount in
# Taka", "(Expressed in RMB Yuan)", a column head that is only "EGP"), which is a scale of one. The
# scale carried by the most pages wins, ties to the earliest; a page declaring nothing abstains,
# because a statement's continuation page and a filing that states its rounding once in note 1
# ("rounded off to the nearest thousand") are common and are not evidence of units. The currency is
# the one named INSIDE the declarations, by the same majority; a bare "$", "dollars", "¥" or "元"
# is the dollar / yen-or-yuan a page names beside it ("$’000" under "(Expressed in Hong Kong
# dollars)" is HKD), else the US dollar / renminbi as before; only where no declaration names one
# does the old first-currency-seen rule apply. The front matter is read only when no face page
# declares a scale — the cover is not the statement header.
#
# A CURRENCY TOKEN COUNTS ONLY INSIDE A DECLARATION. The vocabulary below knows sixty currencies,
# and several of their tokens are words or names ("CLP" is Hong Kong's power company, "RM", "TL",
# "Rp", "won", "rand"): they are read beside a scale word or in a declaration's own phrase, never
# anywhere on a page. ISO codes beyond the eight the old table knew are read in capitals only, as
# filings print them ("TRY", "PEN", "RON" are words in lower case).

_NO_LETTER_BEFORE = r"(?<![A-Za-z])"
_NO_LETTER_AFTER = r"(?![A-Za-z])"
# The ambiguous tokens: which currency they mean is the page's (or the document's) question.
_AMBIG_DOLLAR, _AMBIG_YUAN = "$", "元"
_DOLLARS = frozenset({"USD", "HKD", "TWD", "SGD", "AUD", "NZD", "CAD"})
_HAN_DOLLAR_OR_YUAN = frozenset({"CNY", "HKD", "TWD", "JPY", "USD"})
_UPPER_CODES = (
    "USD EUR GBP JPY CNY RMB HKD TWD SGD AUD NZD CAD CHF SEK NOK DKK ISK PLN CZK HUF RON BGN TRY RUB "
    "KZT UAH ILS AED SAR QAR KWD BHD OMR EGP MAD NGN KES ZAR GHS INR PKR LKR BDT NPR MUR SCR IDR MYR "
    "THB VND PHP KRW BRL MXN ARS CLP COP PEN UYU").split()
# (pattern, code, case-insensitive). Longest and most specific first; a code of "$" / "元" /
# _RUPEE is resolved later. Matched on the line AS PRINTED.
_CCY_VOCAB_SRC: list[tuple[str, str, bool]] = [
    # named dollars and the X$ forms, before the bare dollar
    (r"hong\s+kong\s+dollars?|" + _NO_LETTER_BEFORE + r"hk\$", "HKD", True),
    (r"new\s+taiwan\s+dollars?|" + _NO_LETTER_BEFORE + r"nt\$", "TWD", True),
    (r"singapore\s+dollars?|" + _NO_LETTER_BEFORE + r"sg?\$", "SGD", True),
    (r"australian\s+dollars?|" + _NO_LETTER_BEFORE + r"au?\$", "AUD", True),
    (r"canadian\s+dollars?|" + _NO_LETTER_BEFORE + r"ca?\$", "CAD", True),
    (r"new\s+zealand\s+dollars?|" + _NO_LETTER_BEFORE + r"nz\$", "NZD", True),
    (r"(?:u\.\s?s\.|united\s+states|us|american)\s*dollars?|" + _NO_LETTER_BEFORE
     + r"u\.?s\.?\s?\$", "USD", True),
    (_NO_LETTER_BEFORE + r"r\$|brazilian\s+rea(?:l|is)|" + _NO_LETTER_BEFORE + r"reais"
     + _NO_LETTER_AFTER, "BRL", True),
    (r"mexican\s+pesos?", "MXN", True), (r"chilean\s+pesos?", "CLP", True),
    (r"colombian\s+pesos?|pesos\s+colombianos", "COP", True), (r"argentine\s+pesos?", "ARS", True),
    (r"philippine\s+pesos?|₱", "PHP", True),
    (r"swiss\s+francs?", "CHF", True), (r"swedish\s+kron(?:a|or)", "SEK", True),
    (r"norwegian\s+kron(?:e|er)", "NOK", True), (r"danish\s+kron(?:e|er)", "DKK", True),
    (r"(?:polish\s+)?zlot(?:y|ys|ych)|" + _NO_LETTER_BEFORE + r"zł", "PLN", True),
    (r"czech\s+korun(?:a|y)|" + _NO_LETTER_BEFORE + r"kč", "CZK", True),
    (r"(?:hungarian\s+)?forints?", "HUF", True), (r"romanian\s+le(?:u|i)", "RON", True),
    (r"turkish\s+lir(?:a|as)|₺", "TRY", True),
    (r"(?:russian\s+)?(?:roubles?|rubles?)|₽", "RUB", True), (r"tenge|₸", "KZT", True),
    (r"(?:israeli\s+)?(?:new\s+)?shekels?|₪", "ILS", True),
    (r"(?:uae\s+|emirati\s+)?dirhams?", "AED", True),
    (r"qatari\s+riyals?", "QAR", True), (r"(?:saudi\s+)?riyals?", "SAR", True),
    (r"egyptian\s+pounds?", "EGP", True), (r"naira|₦", "NGN", True),
    (r"(?:south\s+african\s+)?" + _NO_LETTER_BEFORE + r"rand" + _NO_LETTER_AFTER, "ZAR", True),
    (r"pakistani\s+rupees?", "PKR", True), (r"sri\s+lankan\s+rupees?", "LKR", True),
    (r"indian\s+rupees?|₹", "INR", True), (r"mauritian\s+rupees?", "MUR", True),
    (r"rupiah", "IDR", True), (r"ringgit", "MYR", True), (r"(?:thai\s+)?baht|฿", "THB", True),
    (r"taka", "BDT", True), (r"(?:vietnamese\s+)?" + _NO_LETTER_BEFORE + r"dong" + _NO_LETTER_AFTER
                             + r"|₫", "VND", True),
    (r"korean\s+won|₩", "KRW", True), (r"(?:nuevos\s+)?soles", "PEN", True),
    (r"(?:japanese\s+)?" + _NO_LETTER_BEFORE + r"yen" + _NO_LETTER_AFTER + r"|日圓|日元|円", "JPY", True),
    (r"renminbi|rmb\s+yuan|" + _NO_LETTER_BEFORE + r"yuan" + _NO_LETTER_AFTER
     + r"|人民幣|人民币", "CNY", True),
    (r"港幣|港币|港元", "HKD", True), (r"新台幣|新台币", "TWD", True), (r"美元", "USD", True),
    (r"歐元|欧元|" + _NO_LETTER_BEFORE + r"euros?" + _NO_LETTER_AFTER + r"|€", "EUR", True),
    (r"pounds?\s+sterling|" + _NO_LETTER_BEFORE + r"sterling|£|英鎊|英镑", "GBP", True),
    # capitals the filing prints (and the eight the old table read in any case)
    (_NO_LETTER_BEFORE + r"(?:usd|eur|gbp|hkd|rmb|cny|inr)" + _NO_LETTER_AFTER, "", True),
    (_NO_LETTER_BEFORE + "(?:" + "|".join(_UPPER_CODES) + ")" + _NO_LETTER_AFTER, "", False),
    (_NO_LETTER_BEFORE + r"RM" + _NO_LETTER_AFTER, "MYR", False),
    (_NO_LETTER_BEFORE + r"Rp" + _NO_LETTER_AFTER, "IDR", False),
    (_NO_LETTER_BEFORE + r"TL" + _NO_LETTER_AFTER, "TRY", False),
    (_NO_LETTER_BEFORE + r"Tk\.?" + _NO_LETTER_AFTER, "BDT", False),
    # a rupee: which one is the document's question (`_resolve_rupee`)
    (_NO_LETTER_BEFORE + r"(?:rupees?|rs\.?)" + _NO_LETTER_AFTER, _RUPEE, True),
    # LAST: the ambiguous dollar, yen-or-yuan
    (_NO_LETTER_BEFORE + r"dollars?" + _NO_LETTER_AFTER, _AMBIG_DOLLAR, True),
    (_NO_LETTER_BEFORE + r"\$", _AMBIG_DOLLAR, True),
    (r"¥|元", _AMBIG_YUAN, True),
]
_CCY_VOCAB: list[tuple[re.Pattern[str], str]] = [
    (re.compile(p, re.IGNORECASE if ci else 0), code) for p, code, ci in _CCY_VOCAB_SRC]
_CCY_ANY = re.compile("|".join(f"(?:{p})" if ci else f"(?-i:{p})" for p, _c, ci in _CCY_VOCAB_SRC),
                      re.IGNORECASE)


def _ccy_code(token: str) -> str:
    """The code a matched currency token names ("" codes are the ISO code as printed)."""
    for rx, code in _CCY_VOCAB:
        m = rx.fullmatch(token)
        if m:
            if code:
                return code
            up = token.upper()
            return "CNY" if up == "RMB" else up
    return ""


def _currencies(line: str) -> list[tuple[int, int, str]]:
    """Every currency token on a line: (start, end, code), leftmost-longest."""
    return [(m.start(), m.end(), _ccy_code(m.group(0))) for m in _CCY_ANY.finditer(line)
            if m.group(0).strip()]


# THE SCALE, AS A DECLARATION PRINTS IT. Each pattern yields its scale label and, for the compact
# forms that carry it, the currency glued to it ("€M", "EURm", "ThUS$", "MSEK", "Rm").
_CCY_PREFIX = (r"(?:US\$|HK\$|NT\$|S\$|A\$|C\$|R\$|\$|€|£|¥|USD|EUR|GBP|CHF|SEK|NOK|DKK|PLN|CZK|"
               r"HUF|RON|TRY|ZAR|RMB|HKD|SGD|AUD|CAD|NZD|INR)")
_DECL_SCALES: list[tuple[re.Pattern[str], str | None, bool]] = [
    # (pattern, label or None for "from group 'w'", currency is in group 'c')
    (re.compile(r"(?<![\d.])['’`]0{3}[,.]0{3}"), "million", False),
    (re.compile(r"(?<![\d.,])['’`‘]\s?0{3}(?!\d)"), "thousand", False),
    (re.compile(r"(?P<c>" + _CCY_PREFIX + r")\s?\(0{3}\)"), "thousand", True),
    (re.compile(_NO_LETTER_BEFORE + r"(?P<c>" + _CCY_PREFIX + r")\s?(?P<w>m|M|mn|MN|Mn|mio|Mio|"
                r"mil|Mil|MIL|bn|Bn|BN)" + _NO_LETTER_AFTER), None, True),
    (re.compile(_NO_LETTER_BEFORE + r"(?P<w>M|Th|T)(?P<c>US\$|USD|EUR|SEK|NOK|DKK|CHF|€|R\$)"
                + _NO_LETTER_AFTER), None, True),
    (re.compile(_NO_LETTER_BEFORE + r"(?P<c>R)(?P<w>m|bn)" + _NO_LETTER_AFTER), None, True),
    (re.compile(r"百萬|百万"), "million", False),
    (re.compile(r"千元"), "thousand", False),
    (re.compile(r"(?:億|亿)元|(?:金额|金額)?单位\s*[:：]\s*(?:億|亿)"), "hundred million", False),
    (re.compile(r"(?:萬|万)元|(?:金额|金額)?单位\s*[:：]\s*(?:萬|万)"), "ten thousand", False),
    (re.compile(r"(?i:miles\s+de\s+millones)"), "billion", False),
    (re.compile(r"(?i:" + _NO_LETTER_BEFORE + r"(?P<w>thousands?|lakhs?|lacs?|millions?|mn|crores?|"
                r"cr|billions?|bn|millones|milhões|miles|milhares|miliaran|jutaan|ribuan))"
                r"(?=[A-Z]{3}(?![A-Za-z])|(?![A-Za-z]))"), None, False),
]
# Tokens that name a currency only glued to a scale ("Rm", "Rbn": rand millions / billions).
_COMPACT_ONLY = {"R": "ZAR"}
_DECL_WORD = {"thousand": "thousand", "thousands": "thousand", "th": "thousand", "t": "thousand",
              "miles": "thousand", "milhares": "thousand", "ribuan": "thousand",
              "lakh": "lakh", "lakhs": "lakh", "lac": "lac", "lacs": "lac",
              "million": "million", "millions": "million", "mn": "million", "m": "million",
              "mio": "million", "mil": "million", "millones": "million", "milhões": "million",
              "jutaan": "million", "crore": "crore", "crores": "crore", "cr": "crore",
              "billion": "billion", "billions": "billion", "bn": "billion", "miliaran": "billion"}
# (Each label is a key of `_UNIT_SCALE`; the abbreviations are written out, so the export says
# "Amounts in RON million", not "… mn".)
# A figure in front of the scale ("€ 449 million", "CHF 0.3 billion") or straight after the whole
# phrase ("MSEK 202 454") makes it a measurement. A year is not a figure: header lines print
# "2025 €m".
_FIGURE_END = re.compile(r"(?<![\d'’`‘])(\d[\d,.   ]*)\s*[(\[]?\s*$")
_FIGURE_START = re.compile(r"^\s*[)\]]?\s*[-–(]?\s*(\d[\d,.  ]*)")
_YEAR = re.compile(r"^(?:19|20)\d\d$")
# A scale counting something that is not money ("Weighted average number of shares (million)",
# "Number of employees (in thousand FTEs)"); "except per share data" is a declaration's own rider.
_NOT_MONEY = re.compile(r"(?i)\b(?:shares|employees|headcount|ftes?|tonnes|tons|barrels|boe|"
                        r"subscribers|customers|passengers|stores|kwh|mwh|gwh|litres|liters)\b")
_EXCEPT = re.compile(r"(?i)\bexcept\b")
# Currency-only declarations: a scale of one, stated.
_UNITS_ONLY = re.compile(
    r"(?i)(?:\bunits?\s*[:：]|\bamounts?\s+in\b|\bexpressed\s+in\b(?:\s+terms\s+of\s+(?:the\s+)?"
    r"purchasing\s+power\s+of)?|\bmonetary\s+unit\s*[:：]|\bcurrency\s*[:：]|单位\s*[:：]|"
    r"單位\s*[:：]|币种\s*[:：]|幣種\s*[:：]|以)\s*\(?\s*$")
_PER_SHARE = re.compile(r"(?i)per\s+share|每股")


def _is_figure(m: re.Match | None) -> bool:
    """A number that is not a run of years ("2025 2024" heads the columns, it measures nothing)."""
    if m is None:
        return False
    tokens = [t for t in re.split(r"[\s\u00a0\u202f]+", m.group(1).strip()) if t]
    return bool(tokens) and not all(_YEAR.match(t) for t in tokens)


def _of_not_money(line: str, end: int) -> bool:
    """"millions of consumers": a scale followed by "of" and no currency counts something."""
    m = re.match(r"\s+of\s+(?:the\s+)?", line[end:], re.IGNORECASE)
    if not m:
        return False
    rest = line[end + m.end():]
    first = _CCY_ANY.match(rest) or _CCY_ANY.match(re.sub(r"^[A-Za-z]+\s+", "", rest, count=1))
    return first is None


def _line_scale(line: str) -> tuple[int, str, str | None] | None:
    """The first scale DECLARED on a line: (position, label, currency code or None)."""
    found: list[tuple[int, int, str, str | None]] = []     # (start, -length, label, currency)
    for rx, label, has_ccy in _DECL_SCALES:
        for m in rx.finditer(line):
            word = label or _DECL_WORD.get((m.group("w") or "").lower(), "")
            if not word:
                continue
            start, end = m.start(), m.end()
            if _is_figure(_FIGURE_END.search(line[:start])) or _is_figure(
                    _FIGURE_START.match(line[end:])):
                continue
            if word in _FIGURE_SENSITIVE and _NO_FIGURE_BEFORE.search(line[:start]):
                continue
            if label is None and not has_ccy and _of_not_money(line, end):
                continue
            ccy = (_ccy_code(m.group("c")) or _COMPACT_ONLY.get(m.group("c"), "")) \
                if has_ccy else None
            if ccy is None and _NOT_MONEY.search(line) and not _currencies(line) \
                    and not _EXCEPT.search(line[:(_NOT_MONEY.search(line).start())]):
                continue
            if ccy is None and label is None:
                glued = re.match(r"[A-Z]{3}(?![A-Za-z])", line[end:])     # "ThousandTHB"
                ccy = glued.group(0) if glued and glued.group(0) in _UPPER_CODES else None
            if ccy is None:
                near = [(abs((s if s >= end else e) - (end if s >= end else start)), c)
                        for s, e, c in _currencies(line)]
                near = [n for n in near if n[0] <= 40]
                ccy = min(near)[1] if near else None
            found.append((start, -(end - start), word, ccy))
            break
    if not found:
        return None
    start, _neg, word, ccy = min(found, key=lambda f: (f[0], f[1]))
    return start, word, ccy


def _line_units_only(line: str) -> str | None:
    """The currency of a currency-only declaration on a line ("(Unit: Baht)", "Amount in Taka",
    a column head that is only "EGP"), or None. A bare symbol is never one: "$" alone on a line is
    the sign a US statement prints in its first row."""
    if _PER_SHARE.search(line):
        return None
    for s, e, code in _currencies(line):
        if _UNITS_ONLY.search(line[:s]):
            return code
    stripped = line.strip().strip("()（）")
    ccys = _currencies(stripped)
    if len(ccys) == 1 and ccys[0][0] == 0 and ccys[0][1] == len(stripped) \
            and ccys[0][2] not in (_AMBIG_DOLLAR, _AMBIG_YUAN) and len(stripped) >= 2 \
            and not re.fullmatch(r"[$€£¥₹₦₩₱₫฿₪₺₸₽]", stripped):
        return ccys[0][2]
    return None


def _named_on_page(text: str, ambiguous: str) -> str | None:
    """The named currency a page prints beside a bare "$" / "元": the commonest of its family."""
    family = _DOLLARS if ambiguous == _AMBIG_DOLLAR else _HAN_DOLLAR_OR_YUAN
    counts: dict[str, int] = {}
    for _s, _e, code in _currencies(text):
        if code in family:
            counts[code] = counts.get(code, 0) + 1
    return max(counts, key=lambda c: counts[c]) if counts else None


def _page_units(text: str) -> tuple[str | None, str | None]:
    """One face page's vote: (scale label, or "units" for a stated scale of one; currency)."""
    scale: str | None = None
    ccy: str | None = None
    units_ccy: str | None = None
    for line in text.splitlines():
        if not line.strip():
            continue
        got = _line_scale(line)
        only = _line_units_only(line)
        if only and units_ccy is None:
            units_ccy = only
        if got is not None:
            if scale is None:
                scale = got[1]
            if ccy is None and got[2]:
                ccy = got[2]
            if scale is not None and ccy is not None:
                break
    if scale is None and units_ccy is not None:
        scale = "units"
    ccy = ccy or units_ccy
    if ccy in (_AMBIG_DOLLAR, _AMBIG_YUAN):
        ccy = _named_on_page(text, ccy) or ccy
    return scale, ccy


def _majority(votes: list[tuple[int, str]]) -> str | None:
    """The value carried by the most votes, ties to the one voted first."""
    count: dict[str, int] = {}
    first: dict[str, int] = {}
    for order, value in votes:
        count[value] = count.get(value, 0) + 1
        first.setdefault(value, order)
    return min(count, key=lambda v: (-count[v], first[v])) if count else None


# How many resolved faces vote: every statement of a group annual report and its company-only
# twin, bounded so a document mis-classified as faces end to end cannot become a full-text scan.
_MAX_FACE_VOTES = 40

#: THE SWITCH FOR USER DECISION U9 — the label a stated scale of one is recorded with. Set it to
#: None to record a stated scale of one as no declaration at all (the behaviour before U9).
from app.services.units import UNITS_WORD as STATED_SCALE_OF_ONE_LABEL  # noqa: E402


def _detect_units(ctx: PipelineContext, fmt: str, doc: DocumentModel | None = None
                  ) -> UnitContext | None:
    """The currency and scale the STATEMENTS declare, by majority over the resolved face pages.

    See the block comment above for the rule and what it replaced. Returns None when nothing is
    declared anywhere — the caller then treats values as reported rather than guessing a scale.

    A FACE PAGE WHOSE STATEMENT NEVER RESOLVED DOES NOT VOTE: `services.pdf_extract` refuses those
    pages when it chooses what to reconstruct, and a page not trusted to yield a ROW is not trusted
    to declare the units every row is read in. Where no face resolved a statement, the unresolved
    faces vote instead — absence of a signal means "unconstrained", never "nothing is allowed"
    (the convention `pdf_extract` applies to its own target set).

    THE FRONT MATTER IS THE FALLBACK, read only when no face page declares a scale, and there only
    in a declaration's form (`_scan_scale(front_matter=True)`, `_DECLARED_BEFORE`): a cover is
    written to be read ("unlocking a billion aspirations"), not to declare a unit.
    """
    from app.services.derived import document_text
    from app.services.statements import ACTIVE_STATEMENTS

    try:
        pages = document_text(ctx.raw_bytes or b"", fmt)
    except Exception:  # noqa: BLE001
        return None
    by_index = dict(pages)
    faces = doc.face_pages() if doc is not None else []
    resolved = [p for p in faces if str(getattr(p, "statement", "") or "") in ACTIVE_STATEMENTS]
    voters = [(p.index, by_index.get(p.index, "")) for p in (resolved or faces)[:_MAX_FACE_VOTES]]
    whole: list[str] = []          # the document's text, read only if a rupee is named

    def _document() -> str:
        if not whole:
            whole.append(" ".join(t for _, t in pages).lower())
        return whole[0]

    def _final(code: str | None) -> str:
        if code == _RUPEE:
            return _resolve_rupee(_document())
        if code == _AMBIG_DOLLAR:
            return "USD"
        if code == _AMBIG_YUAN:
            return "CNY"
        return code or ""

    scale_votes: list[tuple[int, str]] = []
    ccy_votes: dict[str, list[tuple[int, str]]] = {}
    first_page: dict[str, int] = {}
    for order, (index, text) in enumerate(voters):
        scale, ccy = _page_units(text)
        if scale is not None:
            scale_votes.append((order, scale))
            first_page.setdefault(scale, index)
        if ccy is not None:
            ccy_votes.setdefault(scale or "", []).append((order, ccy))
    scale = _majority(scale_votes)

    # The currency: named inside the winning declarations, else inside any page's.
    named = (_majority(ccy_votes.get(scale or "", []))
             or _majority([v for vs in ccy_votes.values() for v in vs]))
    if named in (_AMBIG_DOLLAR, _AMBIG_YUAN):
        family = _DOLLARS if named == _AMBIG_DOLLAR else _HAN_DOLLAR_OR_YUAN
        resolved_named = _majority([v for vs in ccy_votes.values() for v in vs if v[1] in family])
        named = resolved_named or named
    currency = _final(named) if named else None

    if scale is None:
        # No face page declares a scale: the front matter, in a declaration's form.
        front = " ".join(t for _, t in pages[:2]).lower()
        word = _scan_scale(front, front_matter=True) if front else None
        if word is not None:
            ccy = currency or _legacy_currency([front] + [t.lower() for _, t in voters],
                                               _document)
            return UnitContext(currency=ccy or "", units_label=word,
                               scale_factor=_UNIT_SCALE.get(word, Decimal(1)),
                               source_bbox_page=None)
    if currency is None:
        front = " ".join(t for _, t in pages[:2]).lower()
        currency = _legacy_currency([front] + [t.lower() for _, t in voters], _document)
    if scale == "units" and STATED_SCALE_OF_ONE_LABEL:
        # A STATED SCALE OF ONE IS A DETECTED UNIT (user decision U9): "单位：元", "(Expressed in
        # RMB Yuan)", "(Unit: Baht)", "Amount in Taka" say the figures are in units, which is not
        # the same as a filing that says nothing. It is recorded as the label "units" (the word
        # `row_reconstruct` already stamps on a 单位：元 row, `units.UNITS_WORD`), so the downloads
        # can say "Amounts in CNY" and convert to a unit the reader picks, where a filing with no
        # declaration stays unconverted. The currency may be unknown: the scale is still read.
        return UnitContext(currency=currency or "", scale_factor=Decimal(1),
                           units_label=STATED_SCALE_OF_ONE_LABEL,
                           source_bbox_page=first_page.get(scale))
    if scale is None or scale == "units":
        if not currency:
            return None
        # A currency with no declared scale: figures are as reported, scale 1, no label — the
        # scale was not READ, so nothing downstream may treat it as one (`units.scale_declared`).
        return UnitContext(currency=currency, scale_factor=Decimal(1), units_label=None)
    return UnitContext(currency=currency or "", units_label=scale,
                       scale_factor=_UNIT_SCALE.get(scale, Decimal(1)),
                       source_bbox_page=first_page.get(scale))


def _legacy_currency(chunks: list[str], document) -> str | None:
    """The first currency of the old table seen in scan order — where no declaration names one."""
    for text in chunks:
        if not text:
            continue
        code = _currency_in(text)
        if code == "INR" and not _names_indian_rupee(text):
            code = _currency_in(text, document())
        if code:
            return code
    return None


_SIGN_EXPECTED = ("positive_expected", "negative_expected")

# ``global_rules.sign_convention.unsigned_source``: "Where a filing prints expenses as unsigned
# positives in a by-nature list, negate on load and set sign_normalised: true on the fact so the
# transformation is auditable." Matched on the instruction rather than the whole sentence, so an
# author may reword the explanation; delete the instruction and the transformation goes with it,
# which is the only way the sentence can be read as a specification.
_NEGATE_ON_LOAD = "negate on load"
# The row-level flag, one per line item however many columns were flipped.
_NORMALISED_FLAG = "sign_normalised:unsigned_source"
# A CAS cash-flow block: 经营活动现金流入小计 opens the operating outflows, 经营活动现金流出小计 closes them.
_CAS_FLOW_SUBTOTAL = re.compile(r"(经营|投资|筹资)活动现金流(入|出)小计")
# The same layout printed in English (Moutai 2025, p84: "Subtotal of cash inflows from operating
# activities"), and the net line of an activity in both scripts.
_CAS_FLOW_SUBTOTAL_EN = re.compile(
    r"^\W*subtotal\s+of\s+cash\s+(in|out)flows?\s+(?:from|of|used\s+in|for)?\s*"
    r"(operating|investing|financing)\s+activities\b", re.IGNORECASE)
_CAS_NET_FLOW = re.compile(r"(经营|投资|筹资)活动产生的现金流量净额")
_CAS_NET_FLOW_EN = re.compile(
    r"^\W*net\s+cash\s+flows?\s+(?:from|used\s+in|generated\s+from|(?:from|used\s+in)\s*/\s*"
    r"(?:from|used\s+in))?\s*(?:operating|investing|financing)\s+activities\b", re.IGNORECASE)
# A breakdown row inside a block: 其中 / "Including:" / "Of which:". Shown, not added again.
_BREAKDOWN_ROW = re.compile(r"^\W*(?:其中|including\b|of\s+which\b)", re.IGNORECASE)
_ACTIVITIES = {"经营": "operating", "投资": "investing", "筹资": "financing"}


def _activity_of(word: str) -> str:
    return _ACTIVITIES.get(word, (word or "").lower())
_CAS_OUTFLOW_FLAG = "sign_normalised:cas_outflow"
# A label or template rule that changed a figure's sign: `sign_rule:less`, `:add`, `:flip` (the
# ontology's `sign_rule.flip_if_label_matches`) or `:natural_negative` (a template line marked
# `sign: natural_negative`, the contra lines).
_SIGN_RULE_FLAG = "sign_rule"

# How many DISTINCT expense concepts must agree before an all-positive cohort is read as the
# filing's presentation rather than as mis-mapped rows.
#
# This is the number that keeps ``unsigned_source`` from swallowing ``validation`` — the sentence
# beside it, which says the opposite for the individual case: "a concept whose sign_convention is
# positive_expected or negative_expected but whose loaded value carries the opposite sign is a
# review trigger, NOT an auto-correction". Both are true, of different things. One expense row
# positive among negative siblings is the mis-mapped row that sentence is about, and flipping it
# would hide the defect behind a plausible figure. Every expense on the statement positive is not a
# row at all, it is a house style, and there is no sibling to suspect.
#
# Three, because the competing explanation has to be three independent mapping errors that all
# happen to fall the same way — far less likely than one presentation convention. Distinct
# CONCEPTS, not values: three rows summing into one "Others" bucket is one signal, not three.
_UNSIGNED_COHORT_MIN = 3


def _negate_on_load_declared(ontology) -> bool:
    """Whether the rulebook asks for an unsigned expense list to be negated as it loads."""
    rules = getattr(ontology, "global_rules", None)
    sentence = str((getattr(rules, "sign_convention", None) or {}).get("unsigned_source") or "")
    return _NEGATE_ON_LOAD in sentence.lower()


def _statement_shape(ontology) -> dict[str, tuple[str | None, frozenset[str]]]:
    """Per statement, the ``temporality`` and the units of account its concepts declare.

    Derived from the rulebook rather than stated here, because "the balance sheet is instant" is a
    fact about the rulebook's sections, not about this module: a v1 definition declares neither and
    gets no expectation at all, and one that changed its mind would change the finding.

    Only a UNANIMOUS temporality is used. A statement whose concepts disagree cannot say anything
    about a row printed on it, and guessing from a majority would flag the minority as wrong.
    ``subtotal`` is left out of the unit set — a subtotal is neither a balance nor a flow, so it
    would otherwise look foreign on every statement it appears on.
    """
    temporal: dict[str, set[str]] = {}
    units: dict[str, set[str]] = {}
    for m in getattr(ontology, "mappings", []) or []:
        statement = getattr(m.statement, "value", None) or m.statement
        if not statement:
            continue
        if m.temporality:
            temporal.setdefault(statement, set()).add(m.temporality)
        if m.unit_of_account and m.unit_of_account != "subtotal":
            units.setdefault(statement, set()).add(m.unit_of_account)
    return {st: (next(iter(temporal[st])) if len(temporal.get(st, ())) == 1 else None,
                 frozenset(units.get(st, ())))
            for st in set(temporal) | set(units)}


def _natural_negative_keys(template_def: dict | None) -> set[str]:
    """The template lines whose arithmetic values are negative contra-assets."""
    pending = [section for statement in (template_def or {}).get("statements", [])
               for section in statement.get("sections", [])]
    keys: set[str] = set()
    while pending:
        node = pending.pop()
        if node.get("sign") == "natural_negative" and node.get("canonical_key"):
            keys.add(node["canonical_key"])
        pending.extend(node.get("children") or [])
    return keys


def orient_balance_sheet_contras(doc: DocumentModel, ctx: PipelineContext, *, by: str) -> int:
    """Store a balance-sheet contra line's figure as the deduction it is, for a figure written AFTER
    `normalize` ran — by the model route or a note-sourced cascade (`note_sourced._write`), which
    put the figure on the row as the page printed it.

    `normalize` negates a contra line (`sign: natural_negative`) so that the parent the template
    sums it into deducts it. The two stages that run after it never did, so a CAS allowance cited
    off its note's 坏账准备 column — printed unsigned — went out positive and Net Trade Receivables
    ADDED it: measured on 湖北能源 000883, 5,404,636,192.20 + 409,601,688.47 = 5,814,237,880.67
    against a printed 4,995,034,503.73, and the same on every CAS filing of the corpus.

    ONLY THE BALANCE SHEET'S contra lines, and every positive figure on them. None of them is ever
    a positive balance, so there is no printed sign to keep; a P&L contra line is different — a
    net credit printed under an unsigned expense keeps its sign (`NormalizeStage.run`) — and is
    left to that stage. Not gated on `sign_normalised`: `note_sourced._write` replaces the figure
    of a slot `normalize` had already oriented, and the flag stays set on the object.
    """
    template = getattr(ctx, "template_def", None) or getattr(ctx, "template", None)
    if hasattr(template, "model_dump"):
        template = template.model_dump(mode="json")
    from app.services.rollups import balance_sheet_deductions
    keys = balance_sheet_deductions(template)
    changed = 0
    for li in doc.line_items:
        if li.canonical_key not in keys:
            continue
        for ev in (li.values or {}).values():
            if ev.value is None or ev.value <= 0:
                continue
            ev.value = -abs(ev.value)
            ev.sign_normalised = True
            for flag in (f"{_SIGN_RULE_FLAG}:natural_negative", "sign_normalised"):
                if flag not in ev.confidence.flags:
                    ev.confidence.flags.append(flag)
                if flag not in li.confidence.flags:
                    li.confidence.flags.append(flag)
            changed += 1
    if changed:
        ctx.log(f"{by}:balance_sheet_contras_oriented={changed}")
    return changed


_LIABILITY_SECTIONS = frozenset({"current_liabilities", "non_current_liabilities"})
_LIABILITY_TOTALS = ("bs_cl__total_current_liabilities", "bs_ncl__total_non_current_liabilities")
_TOTAL_LIABILITIES = "bs_cl__total_liabilities"
_TOTAL_ASSETS = "bs_ca__total_assets"
_TOTAL_EQUITY = "bs_equity__total_equity_and_reserves"
_NET_ASSETS = re.compile(r"^\W*net\s+assets\W*$", re.IGNORECASE)
LIABILITIES_PRINTED_NEGATIVE_FLAG = "liabilities_printed_negative"


def sign_keys(ctx, role: str) -> tuple[str, ...]:
    """The keys the sign rules of this module read for ``role``, from the ACTIVE line-item set.

    Each rule below names the lines its proof reads: the profit before tax, the tax charge, the
    liabilities totals. Those names are the Hong Kong set's (`SIGN_KEY_DEFAULTS`), and another set
    calls its lines otherwise (Ind AS 'Total equity' is bs_equity__total_equity; ICON's total
    assets is bs_icon__total_assets), so a rule never acted there. A set names its own lines in
    `LineItemSet.sign_keys`; a role it does not name keeps the Hong Kong keys, which is how every
    set read before, and a set that names a block must name every role whose Hong Kong keys it does
    not carry (refused at load otherwise). A set names keys for a role only where the rule's premise
    holds for its own formulas, and an empty list where it does not: the tax rule reads which way
    the profit takes the tax from the template's formula (`tax_in_profit`), and the inventory and
    exceptional-items rules, which assume the Hong Kong signs of those lines, are named empty by a
    set that keeps them as printed (Ind AS).
    """
    declared = getattr(getattr(ctx, "line_items", None), "sign_keys", None) or {}
    if role in declared:
        return tuple(declared[role])
    return SIGN_KEY_DEFAULTS[role]


def tax_in_profit(ctx) -> str | None:
    """How the active template's profit for the year takes the tax charge: "added" (the Hong Kong
    'Profit(Loss) Bef Extraord Items' = profit before tax + Total Income Tax, so a charge is stored
    negative), "subtracted" (ICON's 'Net Profit / Loss (12 - 13)' = PBT - Provision for taxes, a
    charge stored positive), or None where neither the template nor the set says.

    Read from the formula of the `profit_for_the_year` role's line: the child that is, or adds up
    to, a tax line is subtracted where the rollup is a difference and the child is not its first,
    or where the rollup spends it as a magnitude (`cost_magnitude_children`); otherwise added. A
    template that computes no such formula (Ind AS prints its profit) leaves it to the set's own
    `LineItemSet.tax_in_profit`.
    """
    from app.services.rollups import calculated_nodes

    template = getattr(ctx, "template_def", None) or getattr(ctx, "template", None)
    if hasattr(template, "model_dump"):
        template = template.model_dump(mode="json")
    nodes = calculated_nodes(template or {})
    tax = (set(sign_keys(ctx, "tax_total")) | set(sign_keys(ctx, "tax_block_parts"))
           | set(sign_keys(ctx, "tax_charge")))

    def holds_tax(key: str, seen: frozenset = frozenset()) -> bool:
        if key in tax:
            return True
        node = nodes.get(key)
        if node is None or key in seen:
            return False
        return any(holds_tax(c, seen | {key}) for c in (node.get("rollup") or {}).get("children") or ())

    if tax:
        for key in sign_keys(ctx, "profit_for_the_year"):
            rollup = (nodes.get(key) or {}).get("rollup") or {}
            children = list(rollup.get("children") or ())
            for i, child in enumerate(children):
                if not holds_tax(child):
                    continue
                if (rollup.get("op") == "diff" and i > 0) or child in set(
                        rollup.get("cost_magnitude_children") or ()):
                    return "subtracted"
                return "added"
    declared = getattr(getattr(ctx, "line_items", None), "tax_in_profit", None)
    return declared if declared in ("added", "subtracted") else None


def orient_liabilities_printed_negative(doc: DocumentModel, ctx: PipelineContext) -> int:
    """A balance sheet that prints its liabilities in brackets is read as liabilities.

    Stage S8 (cause liabilities-printed-negative-kept-negative). AstraZeneca 2025 (p128) prints
    every liability as a deduction — 'Trade and other payables (25,280)', 'Current liabilities
    (30,617)', 'Total liabilities (65,355)' — and then 'Net assets 48,719', which is total assets
    114,074 plus those negative liabilities. The section's rows were kept negative: the residual
    refused them as contradicting the section, so current and non-current liabilities came out as
    negative partial sums ((26,348) against a printed 30,617).

    A FORMULA TEST, NOT A CAPTION TEST. For one balance-sheet page and basis, every figure of every
    row read in a liability section is negative — the section totals included, at least one of
    them printed — AND the page's own arithmetic says they are deductions: net assets (or total
    equity) = total assets + total liabilities as printed, in every slot all three print (at least
    one). Then every figure of those rows is negated on load (``value_raw`` keeps the print). An
    HKEX face printing 'Net current liabilities' prints one negative NET line, not a section of
    negatives, and never reaches the test.
    """
    from app.services.mapping import section_of_row

    liability_totals = sign_keys(ctx, "liability_totals")
    total_liabilities = set(sign_keys(ctx, "total_liabilities"))
    total_assets = set(sign_keys(ctx, "total_assets"))
    total_equity = set(sign_keys(ctx, "total_equity"))

    def _page(li):
        for ev in (li.values or {}).values():
            page = getattr(getattr(ev, "provenance", None), "page_index", None)
            if page is not None:
                return int(page)
        return None

    def _basis(ev) -> str:
        return str(getattr(ev.basis, "value", ev.basis))

    groups: dict[tuple, dict] = {}
    for li in doc.line_items:
        if li.printed_in is not PrintedIn.FACE:
            continue
        page = _page(li)
        if page is None:
            continue
        for ev in (li.values or {}).values():
            if ev.value is None or ev.sign_normalised:
                continue
            g = groups.setdefault((page, _basis(ev)), {"liab": {}, "slots": {}})
            slot = ev.period_label or ""
            key = li.canonical_key or ""
            name = ("ta" if key in total_assets else "tl" if key in total_liabilities
                    else "te" if key in total_equity
                    else "na" if _NET_ASSETS.match(li.source_label or "") else None)
            if name not in ("ta", "te", "na") and (
                    section_of_row(li) in _LIABILITY_SECTIONS or key in liability_totals
                    or key in total_liabilities):
                g["liab"].setdefault(id(li), (li, []))[1].append(ev)
            if name is None and key in liability_totals:
                name = key
            if name is not None:
                g["slots"].setdefault(slot, {}).setdefault(name, ev.value)
    changed = 0
    for (page, basis), g in groups.items():
        rows = list(g["liab"].values())
        if len(rows) < 3:
            continue
        figures = [ev.value for _li, evs in rows for ev in evs]
        if not figures or any(v >= 0 for v in figures):
            continue
        if not any((li.canonical_key or "") in (*liability_totals, *total_liabilities)
                   for li, _evs in rows):
            continue
        proved = 0
        refuted = False
        for slot, s in g["slots"].items():
            ta = s.get("ta")
            tl = s.get("tl")
            if tl is None and liability_totals and all(k in s for k in liability_totals):
                tl = sum((s[k] for k in liability_totals), Decimal(0))
            net = s.get("na", s.get("te"))
            if ta is None or tl is None or net is None:
                continue
            if tl < 0 and ta + tl == net:
                proved += 1
            else:
                refuted = True
        if not proved or refuted:
            continue
        for li, evs in rows:
            for ev in evs:
                ev.value = -ev.value
                ev.sign_normalised = True
                for flag in (f"{_SIGN_RULE_FLAG}:{LIABILITIES_PRINTED_NEGATIVE_FLAG}",
                             "sign_normalised"):
                    if flag not in ev.confidence.flags:
                        ev.confidence.flags.append(flag)
                    if flag not in li.confidence.flags:
                        li.confidence.flags.append(flag)
                changed += 1
        ctx.log(f"normalize:liabilities_printed_negative page={page} basis={basis} "
                f"rows={len(rows)}")
    return changed + _orient_current_liabilities_by_net_current(doc, ctx)


_NET_CURRENT = re.compile(
    r"^\W*net\s+current\s+\(?(?:liabilit(?:y|ies)|assets?)\)?"
    r"(?:\s*/\s*\(?(?:liabilit(?:y|ies)|assets?)\)?)?\W*$", re.IGNORECASE)
_TOTAL_CURRENT_ASSETS = "bs_ca__total_current_assets"


def _orient_current_liabilities_by_net_current(doc: DocumentModel, ctx: PipelineContext) -> int:
    """A net-assets balance sheet whose current liabilities are printed in brackets.

    The second proof for `orient_liabilities_printed_negative`. CLP 2025 (p167) prints no total
    assets and no liabilities total: its current liabilities are six bracketed rows and an
    uncaptioned bracketed subtotal (38,414) / (44,804), and then "Net current liabilities
    (15,576) / (17,965)", which is current assets 22,838 / 26,839 plus those rows. The rows were
    refused by the sweep as contradicting the section, and the current liabilities were empty.

    A FORMULA TEST, NOT A CAPTION TEST. On one balance-sheet page and basis: every figure of every
    row read in the current-liabilities section is negative, and current assets (the bound total)
    plus those rows — the section's own subtotal left out — equals the printed net current line, in
    every slot that prints all of them (at least one). Then the section's rows are negated on load
    (``value_raw`` keeps the print).
    """
    from app.services.mapping import section_of_row
    from app.services.row_reconstruct import FACE_SECTION_TOTAL_FLAG

    total_current_assets = set(sign_keys(ctx, "total_current_assets"))
    groups: dict[tuple, dict] = {}
    for li in doc.line_items:
        if li.printed_in is not PrintedIn.FACE:
            continue
        for ev in (li.values or {}).values():
            page = getattr(getattr(ev, "provenance", None), "page_index", None)
            if page is None or ev.value is None:
                continue
            basis = str(getattr(ev.basis, "value", ev.basis))
            g = groups.setdefault((int(page), basis), {"cl": {}, "ca": {}, "net": {}})
            slot = ev.period_label or ""
            if li.canonical_key in total_current_assets:
                g["ca"].setdefault(slot, ev.value)
            elif _NET_CURRENT.match(li.source_label or ""):
                g["net"].setdefault(slot, ev.value)
            elif section_of_row(li) == "current_liabilities":
                g["cl"].setdefault(id(li), (li, []))[1].append(ev)
    changed = 0
    for (page, basis), g in groups.items():
        rows = list(g["cl"].values())
        if len(rows) < 2 or not g["ca"] or not g["net"]:
            continue
        evs = [ev for _li, e in rows for ev in e]
        if any(ev.value >= 0 or ev.sign_normalised for ev in evs):
            continue
        parts = [(li, e) for li, e in rows
                 if FACE_SECTION_TOTAL_FLAG not in li.confidence.flags
                 and li.role is LineRole.LINE]
        proved = 0
        refuted = False
        for slot, net in g["net"].items():
            ca = g["ca"].get(slot)
            if ca is None:
                continue
            cl = sum((ev.value for _li, e in parts for ev in e if (ev.period_label or "") == slot),
                     Decimal(0))
            if cl < 0 and abs(ca + cl - net) <= Decimal("1.5"):
                proved += 1
            else:
                refuted = True
        if not proved or refuted:
            continue
        for li, e in rows:
            for ev in e:
                ev.value = -ev.value
                ev.sign_normalised = True
                for flag in (f"{_SIGN_RULE_FLAG}:{LIABILITIES_PRINTED_NEGATIVE_FLAG}",
                             "sign_normalised"):
                    if flag not in ev.confidence.flags:
                        ev.confidence.flags.append(flag)
                    if flag not in li.confidence.flags:
                        li.confidence.flags.append(flag)
                changed += 1
        ctx.log(f"normalize:current_liabilities_printed_negative page={page} basis={basis} "
                f"rows={len(rows)} (current assets + the rows = the printed net current line)")
    return changed


class NormalizeStage:
    name = "normalize"

    def run(self, doc: DocumentModel, ctx: PipelineContext) -> DocumentModel:
        # Source units/currency ("Amounts in ₹ crore") — recorded so the UI/export can convert
        # to a chosen presentation unit knowing the base (and never guessing when undeclared).
        detected = _detect_units(ctx, doc.fmt.value, doc)
        if detected is not None:
            doc.unit_context = detected
            ctx.log(f"normalize:units={detected.units_label or 'as_reported'}"
                    f"/{detected.currency or 'unknown_ccy'}")

        ontology = getattr(ctx, "ontology", None)
        sign_by_key: dict[str, list] = {}
        expected_sign: dict[str, str] = {}
        temporality: dict[str, str] = {}
        unit_of_account: dict[str, str] = {}
        # BOTH ATTRIBUTE NAMES, and the model shape as well as the dict — the same four lines
        # `residual`, `gap_closing`, `map_ontology` and `contingent_liabilities` already use.
        # `services.documents._context` sets `ctx.template` and nothing has ever set
        # `ctx.template_def`, so reading only the latter made `_natural_negative_keys` return the
        # empty set on EVERY run: the 13 lines the template marks `sign: natural_negative` were
        # never negated, and each one is summed (`op: "sum"`) into a parent that therefore ADDED a
        # deduction. On 澜起科技 688008 库存股 published +427,557,874.81, so the statement screen
        # showed total equity 12,251,621,314.53 against a printed 11,396,505,564.91 and a balancing
        # total of 13,074,027,136.00 against a printed 12,218,911,386.38 — both out by exactly
        # twice the treasury holding, in both periods.
        template = getattr(ctx, "template_def", None) or getattr(ctx, "template", None)
        if hasattr(template, "model_dump"):
            template = template.model_dump(mode="json")
        natural_negative = _natural_negative_keys(template)
        # LINES DECLARED A MAGNITUDE (`sign_rule.convention: natural_positive`): a figure that can
        # only be positive whatever the face's sign does in that place. Laurus Labs prints "Finance
        # income (6.57)" in the block it deducts from EBITDA (depreciation, finance income, finance
        # costs), so the row arrives -6.57 in the expense block's convention; ICON's interest
        # received is income, stored positive, and at -6.57 profit before tax came out 13.14 short.
        # Opt-in per line, so the expectation check below still flags every other wrong sign.
        magnitude_keys: set[str] = set()
        if ontology is not None:
            for m in getattr(ontology, "mappings", []) or []:
                pats = getattr(getattr(m, "sign_rule", None), "flip_if_label_matches", None) or []
                if pats:
                    sign_by_key[m.canonical_key] = [re.compile(p, re.IGNORECASE) for p in pats]
                convention = getattr(getattr(m, "sign_rule", None), "convention", None)
                if str(getattr(convention, "value", convention) or "") == "natural_positive":
                    magnitude_keys.add(m.canonical_key)
                if m.sign_convention in _SIGN_EXPECTED:
                    expected_sign[m.canonical_key] = m.sign_convention
                if m.temporality:
                    temporality[m.canonical_key] = m.temporality
                if m.unit_of_account:
                    unit_of_account[m.canonical_key] = m.unit_of_account

        # THE ROWS PRINTED AS AN UNSIGNED EXPENSE, by their own caption's flip rule: a CAS 财务费用 is
        # printed positive when it is a charge. A contra line printed as a 其中 breakdown of one of
        # them (`LineItem.parent_id`) is printed in the SAME convention — positive is a charge, and a
        # minus is a credit — so its printed sign is read, not discarded. See `contra` below.
        unsigned_expense_rows = {
            li.id for li in doc.line_items
            if any(rx.search(li.source_label or "") for rx in sign_by_key.get(li.canonical_key or "", []))}

        changed = 0
        signed_as_printed = 0
        for li in doc.line_items:
            label = li.source_label or ""
            less = bool(_LESS.search(label))
            add = bool(_ADD.search(label))
            if (less or add) and _prints_both_signs(li):
                # A ROW PRINTING BOTH SIGNS IS SIGNED AS PRINTED — see `_prints_both_signs`.
                less = add = False
                signed_as_printed += 1
            flips = sign_by_key.get(li.canonical_key or "", [])
            flip = any(rx.search(label) for rx in flips)
            contra = li.canonical_key in natural_negative
            magnitude = li.canonical_key in magnitude_keys
            if not (less or add or flip or contra or magnitude):
                continue
            for ev in li.values.values():
                raw = ev.value_raw
                if raw is None:
                    continue
                if ev.sign_normalised:
                    # ALREADY ORIENTED BY AN UPSTREAM DECISION, so re-deriving it from ``value_raw``
                    # would undo that decision silently. The note→face split publishes a component
                    # whose ``value_raw`` is the NOTE's figure and whose ``value`` carries the
                    # FACE's convention, and it only publishes at all once the components account
                    # for the aggregate in every column. Those rows keep the note row's caption, so
                    # a note that prints "Add: Mainland China" or "Less: ..." reached this pass and
                    # recomputed the figure back to the note's sign — leaving the children summing
                    # to the wrong total against a parent whose canonical key the split had already
                    # cleared, so nothing re-checked it, while ``sign_normalised`` and
                    # ``split_sign_flipped`` still claimed the flip had happened. The flag exists to
                    # say "the engine has settled this number's sign"; honouring it here is what
                    # makes that true.
                    continue
                v = raw
                rules: list[str] = []
                if less:
                    v = -abs(raw)
                    rules.append("less")
                elif add:
                    v = abs(raw)
                    rules.append("add")
                if flip:
                    v = -v
                    rules.append("flip")
                if contra and getattr(li, "parent_id", None) in unsigned_expense_rows:
                    # A BREAKDOWN OF AN UNSIGNED EXPENSE keeps its printed sign, negated: -|raw|
                    # would read a printed credit as a charge. MEASURED on 301577 (美信科技): 财务费用
                    # -8,093,311.01, 其中：利息费用 -9,816.85 — interest after capitalisation is a
                    # net credit — and -|raw| charged it, profit before tax 19,633.70 short. A
                    # printed charge (positive) comes out -raw = -|raw| exactly as before.
                    v = -raw
                    rules = (["natural_negative", "as_printed_under_unsigned_expense"]
                             if raw < 0 else ["natural_negative"])
                elif contra:
                    v = -abs(raw)
                    rules = ["natural_negative"]
                elif magnitude:
                    v = abs(raw)
                    rules = ["natural_positive"]
                if v != ev.value:
                    ev.value = v
                    # EVERY RULE THAT CHANGED THE FIGURE SAYS SO, on the value and on the row —
                    # before, only the template's contra lines set `sign_normalised` and none of the
                    # four named itself, so a negated figure was told from a printed negative only
                    # by comparing it with `value_raw`.
                    ev.sign_normalised = True
                    for flag in [*(f"{_SIGN_RULE_FLAG}:{r}" for r in rules), "sign_normalised"]:
                        if flag not in ev.confidence.flags:
                            ev.confidence.flags.append(flag)
                        if flag not in li.confidence.flags:
                            li.confidence.flags.append(flag)
                    changed += 1

        ctx.log(f"normalize:sign_adjusted={changed}")
        if signed_as_printed:
            ctx.log(f"normalize:prefix_rows_signed_as_printed={signed_as_printed} (a "
                    f"'Less:'/'Add:' row printing both signs keeps them)")
        # The "Less:" cue above is checked against its block's printed arithmetic (review P3).
        _sign_less_rows_as_their_block_adds(doc, ctx)
        self._negate_unsigned_cas_outflows(doc, ctx)
        orient_deducted_cash_flow_blocks(doc, ctx)
        mark_numbered_lists_printed_over_their_total(doc, ctx)
        # AFTER the per-row adjustments above, so a "less:" prefix or a sign_rule flip has already
        # had its say and the cohort is judged on finished figures. BEFORE `_check_expectations`, so
        # a statement this negates is not then reported as carrying the wrong sign — the whole point
        # is that it no longer does.
        if _negate_on_load_declared(ontology):
            self._negate_unsigned_expenses(doc, ctx, expected_sign)
        self._orient_tax_by_bottom_line(doc, ctx)
        orient_non_operating_rows_by_their_layout(doc, ctx)
        _negate_swept_costs_below_the_cut(doc, ctx)
        # BEFORE the subtotal proof, so the proof adds the inventory change as the formulas will.
        _orient_inventory_change_among_unsigned_costs(doc, ctx)
        _orient_exceptional_items_by_printed_profits(doc, ctx)
        mark_parts_printed_below_their_anchor(doc, ctx)
        mark_rows_printed_signed_in_an_add_block(doc, ctx)
        # AFTER the swept costs are oriented: the proof adds the rows as the formulas will.
        _orient_rows_between_printed_subtotals(doc, ctx)
        _orient_nci_by_owners_line(doc, ctx)
        self._check_expectations(doc, ctx, ontology, expected_sign, temporality, unit_of_account)
        # A PER-SHARE AMOUNT OR A SHARE COUNT IS NOT IN THE STATEMENT'S MONEY SCALE, whatever the
        # page's header gave the row (`services.units.stamp_measures`). Here for the rows the
        # caption match bound — after `_check_expectations`, which may unbind one — so the request
        # the model is sent already states their unit; `LineItemLlmStage` repeats it for the
        # figures the model's citations put on a line (and the printed rows they cite), and
        # `AssembleComponentsStage` once more after every route has written. A no-op for a set
        # whose lines declare no measure.
        from app.services.units import stamp_measures

        stamp_measures(doc, getattr(ctx, "line_items", None), raw=getattr(ctx, "raw_bytes", None),
                       log=ctx.log)
        return doc

    @staticmethod
    def _negate_unsigned_cas_outflows(doc: DocumentModel, ctx: PipelineContext) -> int:
        """Negate a CAS cash-flow outflow block that the filing printed unsigned.

        The CSRC layout prints each activity as an inflow block closed by 经营/投资/筹资活动现金流入
        小计 and an outflow block closed by the matching 现金流出小计, every figure a positive
        magnitude. The template's activity totals are SUMS of signed lines, so an unsigned outflow
        was ADDED: 000709's financing total computed to +259.7bn against a printed -2.9bn. Three
        operating captions carried a flip by caption; investing and financing carried none.

        The block is the evidence, not the caption: every row the layout prints between the inflow
        subtotal and the outflow subtotal is an outflow, whatever it is called — 支付其他与筹资活动
        有关的现金 and the 其中 rows included. ``value_raw`` keeps what the page printed;
        ``sign_normalised`` records the flip.

        THE ARITHMETIC DECIDES FIRST. Where the block's rows (its 其中 / "Including:" breakdowns
        left out) add up to the printed outflow subtotal in every column, and that subtotal is
        printed as a positive magnitude, every row of the block is
        an outflow and is negated as printed — a row printed negative becomes positive. Moutai 2025
        prints the layout in English (p84-85: "Subtotal of cash outflows from operating activities")
        with every outflow unsigned and two net decreases in brackets ("Net increase of loans to
        others (900,000,000.00)"), and its financing activity prints no inflow block at all, so the
        outflow block opens after the investing total. Only where no subtotal proves the block is
        the old unanimity rule used: one negative printed figure means the filing signs its
        outflows, and the block is left alone.
        """
        statement_of = statement_resolver(doc)
        # [opened by an inflow subtotal?, activity, members, closing subtotal row]
        blocks: list[list] = []
        current: list | None = None
        for li in doc.line_items:
            if statement_of(li) not in (None, "cash_flow"):
                continue
            label = re.sub(r"\s+", "", li.source_label or "")
            hit = _CAS_FLOW_SUBTOTAL.search(label)
            en = _CAS_FLOW_SUBTOTAL_EN.search(li.source_label or "")
            if hit or en:
                activity = _activity_of(hit.group(1) if hit else en.group(2))
                inflow = (hit.group(2) == "入") if hit else en.group(1).lower() == "in"
                if inflow:
                    current = [True, activity, [], None]
                    blocks.append(current)
                elif current is not None and (current[1] in (activity, None)):
                    current[3] = li
                    current = None
                continue
            net = _CAS_NET_FLOW.search(label) or _CAS_NET_FLOW_EN.search(li.source_label or "")
            if net:
                # A net-cash line closes the activity; the rows after it, up to an outflow
                # subtotal, are an outflow block only if the arithmetic proves it.
                current = [False, None, [], None]
                blocks.append(current)
                continue
            if current is not None:
                current[2].append(li)

        def raw(ev):
            return ev.value_raw if ev.value_raw is not None else ev.value

        def proved(members, subtotal) -> bool:
            if subtotal is None or not members:
                return False
            totals = {(str(getattr(ev.basis, "value", ev.basis)), ev.period_label or ""): raw(ev)
                      for ev in subtotal.values.values() if raw(ev) not in (None, 0)}
            # An outflow subtotal printed negative says the filing signs its outflows itself.
            if not totals or any(v < 0 for v in totals.values()):
                return False
            sums: dict = {}
            for li in members:
                if _BREAKDOWN_ROW.match(li.source_label or ""):
                    continue
                for ev in li.values.values():
                    if raw(ev) is None:
                        continue
                    slot = (str(getattr(ev.basis, "value", ev.basis)), ev.period_label or "")
                    sums[slot] = sums.get(slot, Decimal(0)) + Decimal(str(raw(ev)))
            return all(slot in sums and abs(sums[slot] - Decimal(str(v))) <= Decimal("0.015")
                       for slot, v in totals.items())

        negated = 0
        for opened_by_inflow, _activity, members, subtotal in blocks:
            values = [ev for li in members for ev in li.values.values()
                      if raw(ev) not in (None, 0)]
            if not values:
                continue
            if proved(members, subtotal):
                by_arithmetic = True
            elif opened_by_inflow and all(raw(ev) > 0 for ev in values):
                by_arithmetic = False
            else:
                continue
            for li in members:
                for ev in li.values.values():
                    r = raw(ev)
                    if r in (None, 0):
                        continue
                    ev.value = -r if by_arithmetic else -abs(r)
                    ev.sign_normalised = True
                    if _CAS_OUTFLOW_FLAG not in ev.confidence.flags:
                        ev.confidence.flags.append(_CAS_OUTFLOW_FLAG)
                    negated += 1
                if _CAS_OUTFLOW_FLAG not in li.confidence.flags:
                    li.confidence.flags.append(_CAS_OUTFLOW_FLAG)
        if negated:
            ctx.log(f"normalize:cas_outflows negated={negated} value(s) in {len(blocks)} block(s)")
        return negated

    @staticmethod
    def _orient_tax_by_bottom_line(doc: DocumentModel, ctx: PipelineContext) -> int:
        """Store an unsigned income-tax charge as the negative the formula needs, where the face's
        own bottom lines prove it is deducted.

        The template builds the profit for the year as profit before tax PLUS the tax line, so the
        line has to hold a charge as a negative figure. A face that prints the charge unsigned and
        deducts it by layout (Toyota 2026 20-F: "Income before income taxes 4,795,460 / Provision
        for income taxes 1,252,079 / Net income 3,543,381"; Samsung 2025) kept the plus sign: the
        sign rule flips only the CAS caption 所得税费用, and the statement-wide unsigned-cost rule
        needs three mapped expense lines. The three printed figures decide it, per column: where
        profit before tax LESS the tax equals the printed profit, and profit before tax PLUS it
        does not, the charge is stored negative. A credit (PBT + tax = profit) and a charge already
        printed negative are left as printed; so is a figure another rule has already oriented.
        """
        keys_pbt = set(sign_keys(ctx, "profit_before_tax"))
        keys_tax = set(sign_keys(ctx, "tax_charge"))
        keys_net = set(sign_keys(ctx, "profit_for_the_year"))
        keys_total = set(sign_keys(ctx, "tax_total"))

        def face_slots(keys):
            out: dict = {}
            for li in doc.line_items:
                if li.canonical_key not in keys or li.printed_in is not PrintedIn.FACE:
                    continue
                for ev in li.values.values():
                    if ev.value is None:
                        continue
                    slot = (getattr(ev.basis, "value", ev.basis), ev.period_label or "")
                    out.setdefault(slot, []).append((li, ev))
            return out

        pbt, tax, net = face_slots(keys_pbt), face_slots(keys_tax), face_slots(keys_net)
        parts = face_slots(set(sign_keys(ctx, "tax_block_parts")))
        if tax_in_profit(ctx) == "subtracted":
            return NormalizeStage._orient_tax_subtracted(pbt, net, face_slots(keys_total), parts, ctx)
        flipped = 0
        for slot, taxes in tax.items():
            if slot not in pbt or slot not in net:
                continue
            # A TAX BLOCK THAT PRINTS ITS OWN TOTAL (review P3): Asian Paints 2025-26 (sheet 232)
            # prints 'Current Tax 1,523.02', 'Short/(Excess) tax provision for earlier years 27.05',
            # 'Deferred Tax 58.68', 'Total tax expense 1,608.75', all unsigned, between 'PROFIT
            # BEFORE TAX 6,003.44' and 'PROFIT AFTER TAX 4,394.69'. The printed total decides the
            # block's sign as the one tax row decides it below, and its parts, printed on its page
            # in the same convention, take the same turn: each part's printed sign is kept relative
            # to the total (an excess provision printed (13.39) reduces the charge).
            totals = [(li, ev) for li, ev in taxes if li.canonical_key in keys_total]
            block: list = []
            if len(taxes) != 1:
                if len(totals) != 1:
                    continue
                li, ev = totals[0]
                here = _page_of(ev)
                block = [(pl, pe) for pl, pe in parts.get(slot, ())
                         if pl is not li and _page_of(pe) == here and here is not None
                         and (not pe.sign_normalised or _only_contra_normalised(pe))]
                taxes = totals
            li, ev = taxes[0]
            t = Decimal(str(ev.value))
            if t <= 0 or ev.sign_normalised:
                continue
            p_vals = {Decimal(str(e.value)) for _l, e in pbt[slot]}
            n_vals = {Decimal(str(e.value)) for _l, e in net[slot]}
            if len(p_vals) != 1 or len(n_vals) != 1:
                continue
            p, n = next(iter(p_vals)), next(iter(n_vals))
            tol = max(Decimal("1.5"), abs(n) * Decimal("0.0005"))
            if abs(p - t - n) <= tol and abs(p + t - n) > tol:
                ev.value = -t
                ev.sign_normalised = True
                ev.confidence.flags.append("tax_oriented_by_bottom_line")
                if "tax_oriented_by_bottom_line" not in li.confidence.flags:
                    li.confidence.flags.append("tax_oriented_by_bottom_line")
                flipped += 1
                for pl, pe in block:
                    # From the print: a part the contra rule stored as -|figure| (Prior Year Tax
                    # Adj(-)) is turned from what the page printed, so an over-provision printed
                    # as a credit (JSW Steel 2024-25 'Tax impact for earlier years' (218)) reduces
                    # the charge.
                    printed = pe.value_raw if pe.value_raw is not None else pe.value
                    pe.value = -(printed if _only_contra_normalised(pe) else pe.value)
                    pe.sign_normalised = True
                    pe.confidence.flags.append("tax_oriented_by_bottom_line")
                    if "tax_oriented_by_bottom_line" not in pl.confidence.flags:
                        pl.confidence.flags.append("tax_oriented_by_bottom_line")
                    flipped += 1
        if flipped:
            ctx.log(f"normalize:tax_oriented_by_bottom_line={flipped} (profit before tax less the "
                    f"unsigned tax equals the printed profit)")
        return flipped

    @staticmethod
    def _orient_tax_subtracted(pbt: dict, net: dict, totals: dict, parts: dict,
                               ctx: PipelineContext) -> int:
        """The tax rule where the profit's formula SUBTRACTS the tax charge (`tax_in_profit`).

        ICON computes 'Net Profit / Loss (12 - 13)' as profit before tax LESS 'Provision for
        taxes', so a charge is stored POSITIVE and a credit negative; Ind AS defines its tax lines
        the same way ('Deferred tax ... a credit is negative'). A face that prints its charge in
        brackets, as a deduction — Hindustan Unilever 2024-25 (sheet 144): 'Profit before tax
        14,300', 'Current tax (3,525)', 'Deferred tax (131)', 'PROFIT FOR THE YEAR (A) 10,644' — kept
        the brackets, and ICON's profit after tax, a formula, came to 17,534 against the printed
        10,644. Chemplast Sanmar prints a tax CREDIT unsigned under a loss ('Deferred tax 58.71',
        (169.07) before and (110.36) after): stored +58.71, it was read as a charge.

        The block is the slot's printed tax total with the tax parts on its page, or, with no
        total printed, the tax parts alone; T is the total, or the parts' sum. Per column: where
        profit before tax PLUS T as stored equals the printed profit, and LESS T does not, every
        figure of the block is negated (``value_raw`` keeps the print). The profit stays the
        formula's value; its printed figure is only the proof. A block already oriented by another
        rule, or with no printed profit on both sides of it, is left as printed."""
        flipped = 0
        for slot in sorted(set(totals) | set(parts), key=str):
            if slot not in pbt or slot not in net:
                continue
            tot = totals.get(slot, [])
            if len(tot) > 1:
                continue
            if tot:
                li, ev = tot[0]
                here = _page_of(ev)
                block = [(li, ev)] + [(pl, pe) for pl, pe in parts.get(slot, ())
                                      if pl is not li and here is not None and _page_of(pe) == here]
                t = Decimal(str(ev.value))
            else:
                block = list(parts.get(slot, ()))
                if not block or len({_page_of(pe) for _pl, pe in block}) != 1:
                    continue
                t = sum((Decimal(str(pe.value)) for _pl, pe in block), Decimal(0))
            if t == 0 or any(pe.sign_normalised and not _only_contra_normalised(pe)
                             for _pl, pe in block):
                continue
            p_vals = {Decimal(str(e.value)) for _l, e in pbt[slot]}
            n_vals = {Decimal(str(e.value)) for _l, e in net[slot]}
            if len(p_vals) != 1 or len(n_vals) != 1:
                continue
            p, n = next(iter(p_vals)), next(iter(n_vals))
            tol = max(Decimal("1.5"), abs(n) * Decimal("0.0005"))
            if not (abs(p + t - n) <= tol and abs(p - t - n) > tol):
                continue
            for pl, pe in block:
                pe.value = -pe.value
                pe.sign_normalised = True
                pe.confidence.flags.append("tax_oriented_by_bottom_line")
                if "tax_oriented_by_bottom_line" not in pl.confidence.flags:
                    pl.confidence.flags.append("tax_oriented_by_bottom_line")
                flipped += 1
        if flipped:
            ctx.log(f"normalize:tax_oriented_by_bottom_line={flipped} (the profit's formula "
                    f"subtracts the tax: profit before tax plus the tax as printed equals the "
                    f"printed profit)")
        return flipped

    @staticmethod
    def _negate_unsigned_expenses(doc: DocumentModel, ctx: PipelineContext,
                                  expected_sign: dict[str, str]) -> int:
        """Negate a statement's expenses where the filing printed all of them unsigned.

        ``global_rules.sign_convention.unsigned_source``. The one place this pipeline changes the
        sign of a reported figure, so what licenses it matters:

        * The decision is per STATEMENT, because printing costs unsigned is a presentational choice
          a filing makes for a statement — not per row (which is the mis-mapping case the
          ``validation`` sentence governs) and not per column (one filing does not print this year's
          costs in parentheses and last year's without).
        * The cohort must be UNANIMOUS. A single negative among the positives means the filing does
          use signs, and the positives are then rows to look at rather than a convention to follow.
          The same reasoning ``_statement_shape`` applies to temporality: a statement whose concepts
          disagree cannot say anything about a row printed on it.
        * The cohort must be ``_UNSIGNED_COHORT_MIN`` distinct concepts wide. See that constant.

        What it does NOT touch: ``positive_expected`` concepts (the rule speaks only of expenses and
        outflows), ``either`` concepts (subtotals, working-capital movements, fair-value changes — the
        rulebook says "retain the reported sign; never coerce"), and ``value_raw``, which keeps what
        the page printed so the flip can be audited against it.
        """
        # Asks the ROW before the page it was printed on. A mainland filing prints its
        # statements back to back and a boundary lands mid-page, so a cohort gathered by page
        # index mixes a balance sheet's rows in with the income statement's — and this cohort
        # decides which figures get their sign flipped. See `buckets.statement_resolver`.
        statement_of = statement_resolver(doc)

        cohorts: dict[str, list[tuple[object, object, Decimal]]] = {}
        for li in doc.line_items:
            if expected_sign.get(li.canonical_key or "") != "negative_expected":
                continue
            statement = statement_of(li)
            if statement is None:
                continue
            for ev in li.values.values():
                figure = ev.value if ev.value is not None else ev.value_raw
                if figure is None or figure == 0:
                    continue
                if ev.sign_normalised:
                    # Out of the cohort entirely, not merely spared the negation. A value an
                    # upstream stage has already oriented says nothing about how the FILING prints
                    # its expenses, which is the only question the unanimity test asks — and a
                    # split-published component is oriented to the face while its ``value_raw``
                    # still holds the note's sign, so counting it would let the note's presentation
                    # vote on the statement's.
                    continue
                cohorts.setdefault(statement, []).append((li, ev, figure))

        negated = 0
        for statement, members in sorted(cohorts.items()):
            concepts = {li.canonical_key for li, _ev, _v in members}
            if not all(figure > 0 for _li, _ev, figure in members):
                continue                    # the filing uses signs; `validation` governs each row
            if len(concepts) < _UNSIGNED_COHORT_MIN:
                # Logged rather than silent: "we saw two positive expenses and left them alone" is a
                # decision a reviewer chasing a failing subtotal needs to be able to find.
                ctx.log(f"normalize:unsigned_source({statement}) not applied — "
                        f"{len(concepts)} concept(s), below the {_UNSIGNED_COHORT_MIN} needed")
                continue
            for li, ev, figure in members:
                ev.value = -figure
                ev.sign_normalised = True
                ev.confidence.flags.append(f"{_NORMALISED_FLAG}:{statement}")
                if _NORMALISED_FLAG not in li.confidence.flags:
                    li.confidence.flags.append(_NORMALISED_FLAG)
            negated += len(members)
            ctx.log(f"normalize:unsigned_source({statement}) negated={len(members)} value(s) "
                    f"across {len(concepts)} concept(s): {sorted(concepts)[:4]}")
        return negated


    @staticmethod
    def _check_expectations(doc: DocumentModel, ctx: PipelineContext, ontology,
                            expected_sign: dict[str, str], temporality: dict[str, str],
                            unit_of_account: dict[str, str]) -> None:
        """Compare each finished figure with what its concept says it should be.

        Nothing here changes a number. The sign check records a finding; the balance-versus-flow
        check unfiles the row, which removes a WRONG figure rather than producing one — the value,
        the label and the provenance all stay on the row for the reviewer who has to place it.
        """
        if ontology is None:
            return
        shape = _statement_shape(ontology)
        statement_of = statement_resolver(doc)
        wrong_sign = confused = 0
        for li in doc.line_items:
            key = li.canonical_key
            if not key:
                continue

            want = expected_sign.get(key)
            if want:
                for ev in li.values.values():
                    val = ev.value if ev.value is not None else ev.value_raw
                    if val is None or val == 0:
                        continue
                    if (want == "positive_expected" and val > 0) or (
                            want == "negative_expected" and val < 0):
                        continue
                    # Flagged, never flipped: the opposite sign usually means the row is on the
                    # wrong concept, and flipping it would hide that behind a plausible figure
                    # while the template's subtotal identities quietly stopped meaning anything.
                    ev.confidence.sign = min(ev.confidence.sign, 0.35)
                    ev.confidence.flags.append(f"sign_opposite_to_expected:{want}")
                    flag = f"sign_opposite_to_expected:{key}"
                    if flag not in li.confidence.flags:
                        li.confidence.flags.append(flag)
                    wrong_sign += 1

            statement = statement_of(li)
            expect = shape.get(statement or "")
            if expect is None:
                continue
            want_temporality, want_units = expect
            got_temporality = temporality.get(key)
            got_unit = unit_of_account.get(key)
            reasons = []
            if want_temporality and got_temporality and got_temporality != want_temporality:
                reasons.append(f"temporality:{got_temporality}!={want_temporality}")
            # A subtotal is neither a balance nor a flow, so it is not compared on units.
            if want_units and got_unit and got_unit != "subtotal" and got_unit not in want_units:
                reasons.append(f"unit_of_account:{got_unit}!={'/'.join(sorted(want_units))}")
            if not reasons:
                continue
            li.canonical_key = None
            li.confidence.mapping = min(li.confidence.mapping or 0.3, 0.3)
            li.confidence.flags.append(f"balance_flow_confusion:{key}:{','.join(reasons)}")
            li.confidence.flags.append("low_mapping_confidence")
            confused += 1
            ctx.log(f"normalize:balance_flow_confusion {key} on {statement}"
                    f" ({';'.join(reasons)}) row={li.source_label!r}")
        if wrong_sign or confused:
            ctx.log(f"normalize:sign_unexpected={wrong_sign} balance_flow_confusion={confused}")


#: lane C2 — the flag `stages.residual` puts on a row it swept by printed position into the
#: below-the-cut residual (`residual_framework.sweep.position_cuts`), e.g. Other Non-Operating
#: Inc(Exp) for a row printed after the bound operating profit.
_SWEPT_BELOW_CUT = "residual_printed_below:"
#: A caption that names a COST and nothing that could be income: "Financial expense", "Other
#: non-operating expense", "Finance costs", "Impairment loss on ...". "(loss)/gain", "income and
#: expense", "net" figures are either-way rows and keep their printed sign.
_COST_WORDS = re.compile(r"\b(?:expenses?|costs?|charges?|losses?)\b", re.IGNORECASE)
_EITHER_WORDS = re.compile(r"\b(?:income|gains?|profits?|revenues?|net|credits?|reversals?)\b|/|\(\s*loss",
                           re.IGNORECASE)


def _cost_magnitude_keys(ctx) -> frozenset:
    """The template's cost lines that are spent as MAGNITUDES (``cost_magnitude_children``)."""
    template = getattr(ctx, "template_def", None) or getattr(ctx, "template", None)
    if hasattr(template, "model_dump"):
        template = template.model_dump(mode="json")
    out: set = set()

    def walk(o):
        if isinstance(o, dict):
            out.update((o.get("rollup") or {}).get("cost_magnitude_children") or ())
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(template or {})
    return frozenset(out)


# The printed subtotals of an income statement, top to bottom, that bound a run of rows.
_PL_SUBTOTALS = ("is_pl__gross_profit", "is_pl__net_operating_profit",
                 "is_pl__profit_loss_before_tax", "is_pl__profit_loss_bef_extraord_items")
# The tax-charge lines between the profit before tax and the profit for the year.
_TAX_CHARGES = frozenset({"is_pl__total_income_tax", "is_pl__current_income_taxes",
                          "is_pl__deferred_income_taxes_nc", "is_pl__earlier_years_tax"})
ORIENTED_BETWEEN_SUBTOTALS_FLAG = "oriented_between_printed_subtotals"
_REVENUE_LINES = frozenset({"sub__face_principal_revenue", "is_pl__sales_revenues"})


def _orient_rows_between_printed_subtotals(doc: DocumentModel, ctx: PipelineContext) -> int:
    """Rows printed between two printed subtotals whose sign the printed arithmetic contradicts.

    Two shapes, one proof. CNQ 2025 (p64) prints its costs unsigned and its tax in two rows:
    "Earnings before taxes 13,241", "Current income tax expense 1,911", "Deferred income tax
    expense 510", "Net earnings 10,820" — `_orient_tax_by_bottom_line` reads one tax row only, so
    both stayed positive and the profit came to 15,662. ICL 2025 (p343) prints its costs positive
    and its income rows in brackets as deductions from them: "Other income (38)", "Finance income
    (159)" — kept negative, the operating profit came to 504 against the 580 printed.

    Per statement page and column, for two consecutive printed subtotals A and B and the bound
    line rows between them: each row counts as the formulas count it (a cost line the template
    spends as a magnitude, `cost_magnitude_children`, by its size; every other line as stored).
    The CANDIDATES are the rows whose sign can be the face's layout rather than the figure's: a
    tax charge stored positive, and a row printed in brackets that is not such a cost. Where B
    equals A plus the rows with every candidate's sign turned — and not as stored — in every
    column that prints A and B (at least one), the candidates are negated (``value_raw`` keeps the
    print). The subtotals stay the formulas' values; their printed figures are only the proof.
    """
    from itertools import pairwise

    from app.services.buckets import statement_resolver

    statement_of = statement_resolver(doc)
    costs = _cost_magnitude_keys(ctx)
    pl_subtotals = set(sign_keys(ctx, "pl_subtotals"))
    tax_lines = set(sign_keys(ctx, "tax_lines"))
    revenue_lines = set(sign_keys(ctx, "revenue_lines"))
    pages: dict = {}
    for li in doc.line_items:
        if li.printed_in is not PrintedIn.FACE or not li.canonical_key:
            continue
        if statement_of(li) != "profit_and_loss":
            continue
        page = next((_page_of(ev) for ev in li.values.values() if _page_of(ev) is not None), None)
        if page is not None:
            pages.setdefault(page, []).append(li)

    def slots(li) -> dict:
        return {_col_of(ev): ev for ev in li.values.values()
                if ev.value is not None and getattr(ev, "column_index", None) is None}

    changed = 0
    for page, rows in pages.items():
        rows.sort(key=lambda li: li.ordinal)
        marks = [i for i, li in enumerate(rows) if li.canonical_key in pl_subtotals]
        pairs = list(pairwise(marks))
        # …AND FROM THE HEAD OF THE STATEMENT TO ITS FIRST PRINTED SUBTOTAL, where the page opens
        # on the revenue: an Ind AS face prints no gross or operating profit, only the profit
        # before tax. Chemplast Sanmar 2024-25 (p220) prints 'Changes in inventories ... (165.54)'
        # under 'Expenses', where a bracket is a stock increase that REDUCES the costs; added as
        # printed, the profit before tax came to (500.15) against the (169.07) printed.
        if marks and any(li.canonical_key in revenue_lines for li in rows[:marks[0]]):
            pairs.insert(0, (None, marks[0]))
        for a, b in pairs:
            top, bottom = (rows[a] if a is not None else None), rows[b]
            between = [li for li in rows[(a + 1 if a is not None else 0):b]
                       if li.role is LineRole.LINE and li.canonical_key not in pl_subtotals
                       and not li.canonical_key.startswith("engine_")]
            if not between:
                continue
            candidates: list = []
            for li in between:
                for col, ev in slots(li).items():
                    raw = ev.value_raw if ev.value_raw is not None else ev.value
                    if ev.sign_normalised:
                        continue
                    if ((li.canonical_key in tax_lines and ev.value > 0)
                            or (li.canonical_key not in costs and ev.value < 0 and raw < 0)):
                        candidates.append((li, col, ev))
            if not candidates:
                continue
            flip = {(id(li), col) for li, col, _ev in candidates}
            top_s, bottom_s = (slots(top) if top is not None else None), slots(bottom)
            proved, refuted = 0, False
            for col, bev in bottom_s.items():
                tev = top_s.get(col) if top_s is not None else None
                if top_s is not None and tev is None:
                    continue
                as_is = turned = Decimal(str(tev.value)) if tev is not None else Decimal(0)
                for li in between:
                    ev = slots(li).get(col)
                    if ev is None:
                        continue
                    v = Decimal(str(ev.value))
                    v = -abs(v) if li.canonical_key in costs else v
                    as_is += v
                    turned += -v if (id(li), col) in flip else v
                want = Decimal(str(bev.value))
                tol = max(Decimal("1.5"), abs(want) * Decimal("0.0005"))
                ok_as, ok_turned = abs(as_is - want) <= tol, abs(turned - want) <= tol
                if ok_turned and not ok_as:
                    proved += 1
                elif not (ok_as and ok_turned):
                    refuted = True
            if not proved or refuted:
                continue
            for li, _col, ev in candidates:
                ev.value = -ev.value
                ev.sign_normalised = True
                ev.confidence.flags.append(ORIENTED_BETWEEN_SUBTOTALS_FLAG)
                if ORIENTED_BETWEEN_SUBTOTALS_FLAG not in li.confidence.flags:
                    li.confidence.flags.append(ORIENTED_BETWEEN_SUBTOTALS_FLAG)
                changed += 1
            ctx.log(f"normalize:oriented_between_printed_subtotals page={page} "
                    f"{top.canonical_key if top is not None else 'head'}->{bottom.canonical_key} rows="
                    + ", ".join(sorted({(li.source_label or '')[:30] for li, _c, _e in candidates})))
    return changed


def _only_contra_normalised(ev) -> bool:
    """Whether the one rule that turned this figure is the template's contra convention."""
    rules = [f for f in ev.confidence.flags if f.startswith(f"{_SIGN_RULE_FLAG}:")]
    return bool(ev.sign_normalised and rules == [f"{_SIGN_RULE_FLAG}:natural_negative"]
                and len([f for f in ev.confidence.flags if f != "sign_normalised"]) == 1)


_NON_OPERATING_LINE = "is_pl__other_non_operating_inc_exp"
EXCEPTIONAL_ORIENTED_FLAG = "exceptional_items_oriented_by_printed_profits"
#: The Schedule III profit printed above the exceptional items: 'V Profit before exceptional items
#: and tax (III-IV)' (JSW Steel), 'PROFIT BEFORE EXCEPTIONAL ITEMS AND TAX' (Asian Paints).
_BEFORE_EXCEPTIONAL = re.compile(
    r"^\W*(?:[IVX]{1,5}\s*[.)]?\s+)?(?:profit|loss|earnings?|\(?(?:profit|loss)\)?\s*/\s*\(?(?:profit|loss)\)?)"
    r"\s+before\s+exceptional\s+items?\b", re.IGNORECASE)


def mark_parts_printed_below_their_anchor(doc: DocumentModel, ctx: PipelineContext) -> int:
    """fix-all r3 lane E — WHERE A PART IS PRINTED, for the formulas that count it where it is.

    A template rollup may count a part only where it is printed above another line's row
    (`Rollup.counted_above`) and add it elsewhere where it is printed below (`Rollup.added_below`):
    the share of associates is inside the profit before tax on most Ind AS faces and after the tax
    on Laurus Labs 2025-26 consolidated (sheet 137: 'IV. Profit before tax' 1,181.88, the tax,
    'VI. Profit for the year before share ...' 889.85, 'VII. Share of profit/(loss) from
    associates and joint ventures, net of tax' 0.29, 'VIII. Profit for the year after share ...'
    890.14). Each figure of such a part printed after a row bound to its anchor — the same basis,
    on the anchor's page or the next — carries `rollups.PRINTED_BELOW` + the anchor. A layout
    decides it, never a figure.

    fix-all r4 lane A — …AND WHERE THE ANCHOR'S PRINTED TOTAL IS BOUND TO NO LINE, the total row
    printed directly over the part, on a page and basis where no row is bound to the anchor.
    Mukand 2024-25 standalone balance sheet (sheet 119) closes its
    current assets on 'Total (B) 2,690.22 / 2,357.54', which names no section and binds no line,
    and prints '(C) Assets Held for Sale 7.57 / 23.24' as a block of its own under it, then
    'Total - Assets'. With no row bound to total current assets the part was counted inside it:
    2,697.79 / 2,380.78. A part's figure is printed below its anchor also where the face row
    printed directly above it (same page and basis) reads as a block total
    (`_reads_as_block_total`) and is bound to no line, every row of the anchor's other parts on
    that page and basis is printed above that row, and the next row printed under the part is
    not another such total (which would be the anchor's own, with the part inside it). Where the
    anchor's row is bound, its position alone decides: Hindustan Unilever 2024-25 (sheet 143)
    prints an uncaptioned subtotal of the current assets, then 'Assets held for sale 23 / 12',
    then 'Total - Current assets (B)', which counts it."""
    from app.services.rollups import PRINTED_BELOW, calculated_nodes

    template = getattr(ctx, "template_def", None) or getattr(ctx, "template", None)
    if hasattr(template, "model_dump"):
        template = template.model_dump(mode="json")
    try:
        nodes = calculated_nodes(template or {})
    except Exception:  # noqa: BLE001
        return 0
    pairs = {(child, anchor) for node in nodes.values()
             for field in ("counted_above", "added_below")
             for child, anchor in (((node.get("rollup") or {}).get(field)) or {}).items()}
    if not pairs:
        return 0
    marked = 0
    face = sorted((li for li in doc.line_items if li.printed_in is PrintedIn.FACE),
                  key=lambda li: li.ordinal)
    for key, anchor in sorted(pairs):
        anchors = [li for li in doc.line_items if li.canonical_key == anchor
                   and li.printed_in is PrintedIn.FACE
                   and (li.confidence.method or "") not in ("", "residual")]
        siblings = set(((nodes.get(anchor) or {}).get("rollup") or {}).get("children") or ()) \
            - {key}
        for li in doc.line_items:
            if li.canonical_key != key or li.printed_in is not PrintedIn.FACE:
                continue
            for ev in li.values.values():
                page = _page_of(ev)
                if page is None or ev.value is None:
                    continue
                if any(_page_of(aev) is not None and str(aev.basis) == str(ev.basis)
                       and (_page_of(aev) == page and a.ordinal < li.ordinal
                            or _page_of(aev) == page - 1)
                       for a in anchors for aev in a.values.values()) \
                        or (not any(_page_of(aev) == page and str(aev.basis) == str(ev.basis)
                                    for a in anchors for aev in a.values.values())
                            and _under_an_unbound_total(face, li, ev, siblings)):
                    flag = PRINTED_BELOW + anchor
                    if flag not in ev.confidence.flags:
                        ev.confidence.flags.append(flag)
                        marked += 1
    if marked:
        ctx.log(f"normalize:parts_printed_below_their_anchor marked={marked}")
    return marked


def _bound_to_no_line(li) -> bool:
    return not li.canonical_key or "engine_unclassified_face" in li.confidence.flags


def _under_an_unbound_total(face: list, part, ev, siblings: set) -> bool:
    """Whether ``part``'s figure ``ev`` is printed directly under a block total bound to no line,
    which closes the block of the part's siblings (`mark_parts_printed_below_their_anchor`)."""
    page, basis = _page_of(ev), str(ev.basis)

    def figure_rows():
        for li in face:
            if any(_page_of(x) == page and str(x.basis) == basis and x.value is not None
                   for x in li.values.values() if getattr(x, "column_index", None) is None):
                yield li
    rows = list(figure_rows())
    if part not in rows:
        return False
    i = rows.index(part)
    if i == 0:
        return False
    above = rows[i - 1]
    if not (_bound_to_no_line(above) and _reads_as_block_total(above)):
        return False
    if i + 1 < len(rows) and _bound_to_no_line(rows[i + 1]) and _reads_as_block_total(rows[i + 1]):
        return False
    return (any(r.canonical_key in siblings for r in rows[:i - 1])
            and not any(r.canonical_key in siblings for r in rows[i:]))


def _orient_exceptional_items_by_printed_profits(doc: DocumentModel, ctx: PipelineContext) -> int:
    """review P3 — EXCEPTIONAL ITEMS PRINTED AS A DEDUCTION BETWEEN TWO PRINTED PROFITS.

    A Schedule III face prints 'V Profit before exceptional items and tax (III-IV)', then 'VI
    Exceptional items' unsigned, then 'VII Profit before tax (V-VI)': the row is deducted by its
    place, and kept positive it was added. JSW Steel 2024-25 standalone (sheet 218) prints 1,304;
    Asian Paints 2025-26 (sheet 232) 'PROFIT BEFORE EXCEPTIONAL ITEMS AND TAX 6,161.05',
    'Exceptional Items 157.61', 'PROFIT BEFORE TAX 6,003.44'.

    Per page and column: where the rows bound to the non-operating line between the printed profit
    before exceptional items and the row bound to profit before tax are the only bound rows there,
    and the lower profit is the upper one LESS them and not plus them in every column that prints
    both (at least one), they are negated (``value_raw`` keeps the print). The profits stay the
    formulas' values; their printed figures are only the proof. Each figure is negated as printed,
    so an exceptional GAIN printed in brackets under 'V-VI' (JSW Steel 2024-25 consolidated, prior
    year: 12,791 - (589) = 13,380) comes out positive. A row that adds as printed is left as it is."""
    from app.services.buckets import statement_resolver

    statement_of = statement_resolver(doc)
    pbt_keys = set(sign_keys(ctx, "profit_before_tax"))
    exceptional = set(sign_keys(ctx, "exceptional_line"))
    pages: dict = {}
    for li in doc.line_items:
        if li.printed_in is not PrintedIn.FACE or statement_of(li) != "profit_and_loss":
            continue
        page = next((_page_of(ev) for ev in li.values.values() if _page_of(ev) is not None), None)
        if page is not None:
            pages.setdefault(page, []).append(li)

    def slots(li) -> dict:
        return {_col_of(ev): ev for ev in li.values.values() if ev.value is not None}

    changed = 0
    for page, rows in pages.items():
        rows.sort(key=lambda li: li.ordinal)
        for b, bottom in enumerate(rows):
            if bottom.canonical_key not in pbt_keys:
                continue
            a = next((i for i in range(b - 1, -1, -1)
                      if _BEFORE_EXCEPTIONAL.match(rows[i].source_label or "")), None)
            if a is None:
                continue
            between = [li for li in rows[a + 1:b] if li.canonical_key
                       and not li.canonical_key.startswith("engine_")]
            if not between or any(li.canonical_key not in exceptional for li in between):
                continue
            top_s, bottom_s = slots(rows[a]), slots(bottom)
            proved, refuted = 0, False
            for col, bev in bottom_s.items():
                tev = top_s.get(col)
                if tev is None:
                    continue
                figures = [slots(li).get(col) for li in between]
                figures = [ev for ev in figures if ev is not None]
                top, want = Decimal(str(tev.value)), Decimal(str(bev.value))
                tol = max(Decimal("1.5"), abs(want) * Decimal("0.0005"))
                if not figures:
                    # fix-all r3 lane E — A COLUMN WITH NO EXCEPTIONAL ITEM proves nothing either
                    # way where its two profits are the same figure: HCLTech 2025-26 (standalone,
                    # sheet 299) prints its two exceptional rows in the current year only, and the
                    # prior year's 'III' and 'V' are both 16,474. It refuted the current year's
                    # proof (16,705 - 948 - 5,733 = 10,024).
                    if abs(top - want) > tol:
                        refuted = True
                    continue
                if any(ev.sign_normalised for ev in figures):
                    refuted = True
                    continue
                total = sum((Decimal(str(ev.value)) for ev in figures), Decimal(0))
                less, plus = abs(top - total - want) <= tol, abs(top + total - want) <= tol
                if less and not plus:
                    proved += 1
                elif not plus:
                    refuted = True
            if not proved or refuted:
                continue
            for li in between:
                for ev in li.values.values():
                    if ev.value is None or ev.sign_normalised:
                        continue
                    ev.value = -ev.value
                    ev.sign_normalised = True
                    ev.confidence.flags.append(EXCEPTIONAL_ORIENTED_FLAG)
                    changed += 1
                if EXCEPTIONAL_ORIENTED_FLAG not in li.confidence.flags:
                    li.confidence.flags.append(EXCEPTIONAL_ORIENTED_FLAG)
            ctx.log(f"normalize:exceptional_items_oriented page={page} rows="
                    + ", ".join((li.source_label or "")[:30] for li in between))
    return changed


_INVENTORY_CHANGE_LINE = "is_pl__changes_in_inventories_incr_dcr"
INVENTORY_CHANGE_AS_COST_FLAG = "inventory_change_printed_as_a_cost"
# A caption that names the increase first ('Increase/(decrease) in inventories') states its own
# sign and is kept as printed.
_INCREASE_FIRST = re.compile(r"^\W*increase\b", re.IGNORECASE)


def _orient_inventory_change_among_unsigned_costs(doc: DocumentModel, ctx: PipelineContext) -> int:
    """review P2 — A CHANGE IN INVENTORIES PRINTED AMONG UNSIGNED COSTS IS PRINTED AS A COST.

    The line is increase-positive and the template adds it into gross profit as stored. A face
    that prints its costs unsigned and puts the inventory change among them (Schedule III:
    'Expenses / Cost of materials consumed / Purchases of stock-in-trade / Changes in inventories
    ... / Employee benefits expense ...') prints it as a cost too: a positive figure is a stock
    DECREASE, a figure in brackets an increase. HUL 2024-25 (sheet 185) prints (153) / (11); kept
    as printed, profit before tax came to 14,109 / 13,904 against 14,415 / 13,926, two times the
    row short. Where the row is printed BETWEEN two rows bound to cost lines the template spends as
    magnitudes on its own page, and every such row on that page prints positive, the row is negated
    (``value_raw`` keeps the print). A by-nature IFRS face that prints the change right after its
    revenue, above its costs, is not touched."""
    costs = _cost_magnitude_keys(ctx)
    inventory_change = set(sign_keys(ctx, "inventory_change"))
    by_page: dict = {}
    for li in doc.line_items:
        if li.printed_in is not PrintedIn.FACE or not li.canonical_key:
            continue
        page = next((_page_of(ev) for ev in li.values.values() if _page_of(ev) is not None), None)
        if page is not None:
            by_page.setdefault(page, []).append(li)
    changed = 0
    for page, rows in by_page.items():
        changes = [li for li in rows if li.canonical_key in inventory_change
                   and not _INCREASE_FIRST.match(li.source_label or "")]
        if not changes:
            continue
        cost_rows = [li for li in rows if li.canonical_key in costs]
        printed = [ev.value_raw if ev.value_raw is not None else ev.value
                   for li in cost_rows for ev in li.values.values() if ev.value is not None]
        if len(cost_rows) < 2 or not printed or any(v < 0 for v in printed):
            continue
        low = min(li.ordinal for li in cost_rows)
        high = max(li.ordinal for li in cost_rows)
        for li in changes:
            if not low < li.ordinal < high:
                continue
            turned = 0
            for ev in li.values.values():
                if ev.value is None or ev.sign_normalised:
                    continue
                ev.value = -ev.value
                ev.sign_normalised = True
                ev.confidence.flags.append(INVENTORY_CHANGE_AS_COST_FLAG)
                turned += 1
            if turned:
                li.confidence.flags.append(INVENTORY_CHANGE_AS_COST_FLAG)
                changed += turned
                ctx.log(f"normalize:inventory_change_printed_as_a_cost page={page} "
                        f"{(li.source_label or '')[:40]!r} slots={turned}")
    return changed


# ── fix-all r3 review CC1: the non-operating rows of an income statement, signed by its layout ─────
NON_OPERATING_CHARGE_FLAG = "non_operating_row_printed_as_a_charge"
#: A caption's direction words: what a positive figure printed against it is.
_CHARGE_WORD = r"(?:expenses?|loss(?:es)?|costs?|charges?)"
_INCOME_WORD = r"(?:income|gains?|earnings|revenues?)"
# A TWO-WAY CAPTION names both directions and brackets the one a bracketed figure is: 'Other
# (gains) and losses', 'Other (income) expense, net', 'Loss (gain) on extinguishment of debt' print a
# charge positive; 'Other income (expense), net', 'Gain (loss) on ...' print an income positive.
_TWO_WAY_CHARGE_LED = re.compile(
    rf"(?i)\(\s*{_INCOME_WORD}\s*\)\s*(?:and\s+|/\s*)?{_CHARGE_WORD}\b|\b{_CHARGE_WORD}\s*(?:/\s*)?\(\s*{_INCOME_WORD}\s*\)")
_TWO_WAY_INCOME_LED = re.compile(
    rf"(?i)\(\s*{_CHARGE_WORD}\s*\)\s*(?:and\s+|/\s*)?{_INCOME_WORD}\b|\b{_INCOME_WORD}\s*(?:/\s*)?\(\s*{_CHARGE_WORD}\s*\)")
_ONE_WAY_CHARGE = re.compile(rf"(?i)\b{_CHARGE_WORD}\b")
_ONE_WAY_INCOME = re.compile(rf"(?i)\b{_INCOME_WORD}\b")
# A NET INTEREST ROW: 'Interest, net', 'Interest expense, net', 'Net interest expense' — nothing else
# in the caption ('Net interest expense on defined benefit pension plans' is a row of its own).
_NET_INTEREST_ROW = re.compile(
    r"(?i)^\W*(?:net\s+interest(?:\s+(?:expense|income|costs?|charges?))?"
    r"|interest(?:\s+(?:expense|income|costs?|charges?))?\s*,?\s+net)\W*$")
_INTEREST_ROW = re.compile(r"(?i)^\W*interest\b")


def _caption_direction(label: str) -> tuple[str | None, bool]:
    """``(direction, two_way)`` of a non-operating caption: "charge" or "income" (what a positive
    figure printed against it is) or None, and whether the caption names both directions."""
    if _TWO_WAY_CHARGE_LED.search(label):
        return "charge", True
    if _TWO_WAY_INCOME_LED.search(label):
        return "income", True
    charge, income = bool(_ONE_WAY_CHARGE.search(label)), bool(_ONE_WAY_INCOME.search(label))
    if charge != income:
        return ("charge" if charge else "income"), False
    return None, False


def orient_non_operating_rows_by_their_layout(doc: DocumentModel, ctx: PipelineContext) -> int:
    """review CC1 — THE NON-OPERATING ROWS ARE STORED WITH THE SIGN THEIR INCOME ADDS WITH.

    The US GAAP template computes 'Total other income (expense)' as interest income + interest
    expense + other income and expense, each as stored, and income before income taxes as operating
    income plus that total. A 10-K prints that block in one of two layouts. NVIDIA 2026 (sheet 138)
    signs it as income: 'Interest income 2,300', 'Interest expense (259)', 'Other income, net
    9,022'. Walmart 2025 (sheet 54) prints it as charges: 'Interest income (483)', 'Interest, net
    2,245', 'Other (gains) and losses 794', under 'Operating income 29,348' and above 'Income before
    income taxes 26,309'. Kept as printed, Walmart's formula added the charges: income before taxes
    31,904, net income 25,752.

    THE LAYOUT DECIDES, never a printed total (`sign_keys` role ``non_operating_parts``, the rows
    the formula adds at their income sign):

    * a TWO-WAY caption says itself which direction a positive figure is ('Other (gains) and
      losses', 'Other (income) expense, net': a charge; 'Other income (expense), net': an income);
    * the block's other rows follow the block's layout, read from its captions: a charge caption
      printed positive, an income caption printed in brackets or a two-way caption led by a charge
      prints the block as charges; a charge caption printed in brackets, an income caption printed
      positive or a two-way caption led by an income prints it as income. A block printed as
      charges has every figure negated (``value_raw`` keeps the print), so a bracketed income adds.
      A block with no sign of either, or with both, is left as printed.

    AND A NET INTEREST ROW HOLDS THE INTEREST ROWS PRINTED ABOVE IT. Walmart prints 'Interest:' over
    'Debt 2,249', 'Finance lease 479', 'Interest income (483)' and their net, 'Interest, net 2,245'.
    The interest line then holds the net, so the interest income printed above it in the block is
    already inside it: its figure is shown on its line and not added again (`CARVED_FROM_FACE`).
    """
    from app.services.rollups import CARVED_FROM_FACE

    keys = set(sign_keys(ctx, "non_operating_parts"))
    if not keys:
        return 0
    changed = 0
    for (page, stmt), rows in _face_pages(doc, ("profit_and_loss",)).items():
        block = [li for li in rows if li.canonical_key in keys and _slots(li)]
        if not block:
            continue
        for basis in sorted({b for li in block for (b, _p) in _slots(li)}):
            votes = {"charge": 0, "income": 0}
            for li in block:
                direction, two_way = _caption_direction(li.source_label or "")
                if direction is None:
                    continue
                if two_way:
                    votes["charge" if direction == "charge" else "income"] += 1
                    continue
                for (b, _p), ev in _slots(li).items():
                    raw = ev.value_raw if ev.value_raw is not None else ev.value
                    if b != basis or raw is None or raw == 0:
                        continue
                    printed_positive = raw > 0
                    as_charges = printed_positive == (direction == "charge")
                    votes["charge" if as_charges else "income"] += 1
            as_charges = votes["charge"] > 0 and votes["income"] == 0
            for li in block:
                direction, two_way = _caption_direction(li.source_label or "")
                negate = (direction == "charge") if two_way else as_charges
                if not negate:
                    continue
                turned = 0
                for (b, _p), ev in _slots(li).items():
                    if b != basis or ev.sign_normalised or ev.value == 0:
                        continue
                    ev.value = -ev.value
                    ev.sign_normalised = True
                    ev.confidence.flags.append(NON_OPERATING_CHARGE_FLAG)
                    turned += 1
                if turned:
                    changed += turned
                    if NON_OPERATING_CHARGE_FLAG not in li.confidence.flags:
                        li.confidence.flags.append(NON_OPERATING_CHARGE_FLAG)
            if as_charges:
                ctx.log(f"normalize:non_operating_block_printed_as_charges page={page} "
                        f"basis={basis} rows={len(block)}")
        # The net interest row and the interest rows printed above it, inside its block.
        for li in block:
            if not _NET_INTEREST_ROW.match(li.source_label or ""):
                continue
            i = rows.index(li)
            for above in reversed(rows[:i]):
                bound = above.canonical_key and not above.canonical_key.startswith("engine_")
                if _reads_as_block_total(above) or (bound and above.canonical_key not in keys):
                    break
                if above.canonical_key in keys and above.canonical_key != li.canonical_key \
                        and _INTEREST_ROW.match(above.source_label or "") \
                        and not _NET_INTEREST_ROW.match(above.source_label or ""):
                    for ev in _slots(above).values():
                        if CARVED_FROM_FACE not in ev.confidence.flags:
                            ev.confidence.flags.append(CARVED_FROM_FACE)
                    ctx.log(f"normalize:interest_row_inside_its_net_row page={page} "
                            f"{(above.source_label or '')[:40]!r} -> {(li.source_label or '')[:40]!r}")
    return changed


# ── fix-all r3 lane B, review R1: signs decided by the layout of the block ──────────────────────
LESS_AS_PRINTED_FLAG = "less_tax_row_signed_against_its_items"
DEDUCTED_BLOCK_FLAG = "deducted_block_oriented_by_its_heading"
ARITHMETIC_PARTS_FLAG = "part_of_the_block_printed_over_its_total"
# A PRINTED TOTAL a block closes on: its role says so, or its caption opens on "Total", "Net" or
# "Subtotal" (after a roman or lettered number, with or without its point). 'Total Other
# Comprehensive Income (net)', 'Net Cash Inflow from Operating Activities', 'IX Total Comprehensive
# Income for the year'.
_BLOCK_TOTAL_CAPTION = re.compile(
    r"^\W*(?:(?:[ivxlc]{1,5}|[a-h])(?:\s*[.)]\s*|\s+))?(?:total|net|sub-?\s*total)\b", re.IGNORECASE)
# A HEADING THAT DEDUCTS the rows under it: "Deduct :", "Less:", "Deduct Outflow", "Outflows".
_DEDUCTING_HEADING = re.compile(r"^\W*(?:less|deduct)\b|\boutflows?\b", re.IGNORECASE)


def _slots(li) -> dict:
    """The row's figures by (basis, period), leaving out the columns of a matrix."""
    return {_col_of(ev): ev for ev in li.values.values()
            if ev.value is not None and getattr(ev, "column_index", None) is None}


def _tolerance(figures) -> Decimal:
    """Half a unit of the printed precision: 0.015 for figures printed with decimals, 1.5 for
    whole numbers (a sum of rounded figures)."""
    return (Decimal("0.015") if any(Decimal(str(f)) != Decimal(str(f)).to_integral_value()
                                    for f in figures) else Decimal("1.5"))


def _face_pages(doc: DocumentModel, statements: tuple | None = None) -> dict:
    """Face rows by (page, statement), in printed order."""
    statement_of = statement_resolver(doc)
    pages: dict = {}
    for li in doc.line_items:
        if li.printed_in is not PrintedIn.FACE:
            continue
        stmt = statement_of(li)
        if statements is not None and stmt not in statements:
            continue
        page = next((_page_of(ev) for ev in li.values.values() if _page_of(ev) is not None), None)
        if page is not None:
            pages.setdefault((page, stmt), []).append(li)
    for rows in pages.values():
        rows.sort(key=lambda li: li.ordinal)
    return pages


def _reads_as_block_total(li) -> bool:
    return li.role in (LineRole.SUBTOTAL, LineRole.TOTAL) or bool(
        _BLOCK_TOTAL_CAPTION.match(li.source_label or ""))


_TAX_CAPTION = re.compile(r"\btax(?:es|ation)?\b", re.IGNORECASE)


def _sign_less_rows_as_their_block_adds(doc: DocumentModel, ctx: PipelineContext) -> int:
    """review P3 — A "LESS:" TAX ROW UNDER THE ITEMS IT IS THE TAX ON is signed against them.

    The "Less:" cue stores -|figure|: the row is deducted from the rows above it. A tax printed under
    the items it is the tax ON reduces their size, whichever way they go: on a gain it is a charge,
    on a loss a credit. Mukand 2024-25 consolidated (sheet 178) prints '(i) Actuarial Gain on
    Employee defined benefit funds (6.98)' and under it 'Less : Deferred Tax Expense 1.76': the item
    is a loss, so the tax on it is a credit of 1.76, and the cue's -1.76 made other comprehensive
    income (8.74) where the face prints (5.22).

    fix-all r3 review R1: THE LAYOUT DECIDES, never a printed total. In the other comprehensive
    income — printed below the profit for the year (`sign_keys` role ``profit_for_the_year``) on
    the income statement's page — a "Less:" row whose caption names a tax takes the sign opposite
    to the items printed directly above it (the rows back to the previous printed total or block
    total, the same basis and column): where they add to a loss, the tax is stored +|figure|.
    Anywhere else the cue stands (a row printing both signs keeps its own, `_prints_both_signs`).
    """
    changed = 0
    bottom_line = set(sign_keys(ctx, "profit_for_the_year"))
    for (page, _stmt), rows in _face_pages(doc, ("profit_and_loss",)).items():
        for i, li in enumerate(rows):
            if not _TAX_CAPTION.search(li.source_label or ""):
                continue
            if not any(r.canonical_key in bottom_line for r in rows[:i]):
                continue
            cued = {col: ev for col, ev in _slots(li).items()
                    if f"{_SIGN_RULE_FLAG}:less" in ev.confidence.flags
                    and ev.value_raw is not None and ev.value != ev.value_raw}
            if not cued:
                continue
            items = []
            for above in reversed(rows[:i]):
                if _reads_as_block_total(above) or _TAX_CAPTION.search(above.source_label or ""):
                    break
                items.append(above)
            if not items:
                continue
            turned = 0
            for col, ev in cued.items():
                figures = [_slots(r).get(col) for r in items]
                total = sum((Decimal(str(f.value)) for f in figures if f is not None), Decimal(0))
                if not any(f is not None for f in figures) or total >= 0:
                    continue
                # The figure is the printed size again, with the sign of a tax on a loss; the sign
                # stays settled (``sign_normalised``), now by the items it is printed under.
                ev.value = abs(ev.value_raw)
                ev.confidence.flags = [f for f in ev.confidence.flags
                                       if f != f"{_SIGN_RULE_FLAG}:less"]
                ev.confidence.flags.append(LESS_AS_PRINTED_FLAG)
                turned += 1
            if not turned:
                continue
            if LESS_AS_PRINTED_FLAG not in li.confidence.flags:
                li.confidence.flags.append(LESS_AS_PRINTED_FLAG)
            changed += turned
            ctx.log(f"normalize:less_tax_row_signed_against_its_items page={page} "
                    f"{(li.source_label or '')[:40]!r} items={len(items)}")
    return changed


def orient_deducted_cash_flow_blocks(doc: DocumentModel, ctx: PipelineContext) -> int:
    """(1) — A CASH FLOW BLOCK PRINTED UNSIGNED UNDER A DEDUCTING HEADING is deducted.

    Mukand 2024-25 standalone (sheets 122-123) prints each activity as an "Inflow" block and a
    "Deduct Outflow" block, every figure unsigned: '(1) Sale of Fixed Assets 20.27', '(2) Dividends
    received 0.35', then under 'Deduct Outflow' '(1) Acquisition of Fixed Assets 125.19', '(2)
    Acquisition of Investments 17.76', and 'Net Cash (Outflow) / Inflow from Investing Activities
    (122.33)'. Added as printed, investing came to 163.57. The operating activities print 'Deduct :'
    over 'Investment Income 0.35' and 'Surplus / (Loss) on sale of assets - (net) 4.05 / (0.47)'
    above 'Operating Profit before Working Capital changes 298.49 / 278.19'.

    fix-all r3 review R1: THE LAYOUT DECIDES, never a printed total. The rows a heading cueing a
    deduction (`_DEDUCTING_HEADING`, read from `group_hint`) heads in a cash flow statement are
    turned — each printed figure negated, so a bracketed loss under 'Deduct' adds — where the block
    is printed unsigned: not every figure in it is printed negative (a block printed in brackets
    already carries its sign). The printed total under it is only the check. A block another rule
    has already oriented is left alone, so the pass may run twice: `stages.residual` runs it BEFORE
    the sweep, as it orients a balance sheet's bracketed liabilities, and this stage again.

    THE ROWS OF THE PRINTED BLOCK ARE PARTS of the total printed under it (`ARITHMETIC_PARTS_FLAG`):
    the rows from the previous printed total (or the head of the page) down to the end of the
    deducted block — the receipts above it and the payments in it. The sweep then takes them
    whatever their enumeration says — Mukand numbers each row '(1)', '(2)', which the mainland
    sub-enumeration test (`residual._CAS_SUB_ENUMERATED`) refused, so on the HK template investing
    came to the dividends alone (0.35).
    """
    changed = 0
    for (page, _stmt), rows in _face_pages(doc, ("cash_flow",)).items():
        i = 0
        while i < len(rows):
            head = rows[i].group_hint or ""
            if not head or not _DEDUCTING_HEADING.search(head):
                i += 1
                continue
            k = i
            while k + 1 < len(rows) and (rows[k + 1].group_hint or "") == head:
                k += 1
            block = rows[i:k + 1]
            printed = [ev.value_raw if ev.value_raw is not None else ev.value
                       for li in block for ev in _slots(li).values()]
            printed = [v for v in printed if v]
            if (not printed or all(v < 0 for v in printed)
                    or any(ev.sign_normalised for li in block for ev in _slots(li).values())):
                i = k + 1
                continue
            j = i
            while j > 0 and not _reads_as_block_total(rows[j - 1]):
                j -= 1
            for li in rows[j:k + 1]:
                if _slots(li) and not _reads_as_block_total(li) \
                        and ARITHMETIC_PARTS_FLAG not in li.confidence.flags:
                    li.confidence.flags.append(ARITHMETIC_PARTS_FLAG)
            for li in block:
                for ev in _slots(li).values():
                    if ev.value == 0:
                        continue
                    ev.value = -ev.value
                    ev.sign_normalised = True
                    ev.confidence.flags.append(DEDUCTED_BLOCK_FLAG)
                    changed += 1
                if DEDUCTED_BLOCK_FLAG not in li.confidence.flags:
                    li.confidence.flags.append(DEDUCTED_BLOCK_FLAG)
            ctx.log(f"normalize:deducted_block_oriented page={page} {head[:30]!r} rows={len(block)}")
            i = k + 1
    return changed


# fix-all r4 lane C: AN "ADD:" BLOCK OF AN INCOME STATEMENT IS PRINTED SIGNED. Its lead row opens
# on "Add:" / "Plus:" / 加：; the block runs to the next "Less:" / 减： row, a numbered line ("III.",
# 三、) or a printed total.
_ADD_BLOCK_LEAD = re.compile(r"^\W*(?:add|plus)\s*[:：]|^\W*加\s*[:：]", re.IGNORECASE)
_LESS_BLOCK_LEAD = re.compile(r"^\W*(?:less|deduct)\s*[:：]|^\W*减\s*[:：]", re.IGNORECASE)
_NUMBERED_FACE_LINE = re.compile(r"^\s*(?:[IVX]{1,5}\s*\.|[一二三四五六七八九十]+\s*[、.])")
# The printed total an "Add:" block closes on, by its caption: "Total ..." or "Subtotal ...", never
# "Net ...". A CAS face prints 'Net exposure hedging gains' (净敞口套期收益) INSIDE the block, and an
# English translation may open its fair-value row on "Net gains ..." too (review R2).
_ADD_BLOCK_TOTAL_CAPTION = re.compile(
    r"^\W*(?:(?:[ivxlc]{1,5}|[a-h])(?:\s*[.)]\s*|\s+))?(?:total|sub-?\s*total)\b", re.IGNORECASE)


def mark_rows_printed_signed_in_an_add_block(doc: DocumentModel, ctx: PipelineContext) -> int:
    """fix-all r4 lane C — A COST ROW PRINTED IN AN "ADD:" BLOCK IS PRINTED SIGNED.

    A CAS income statement adds a block of rows to its operating costs: "Add: Other income",
    investment income, fair-value gains, CREDIT and ASSET IMPAIRMENT, gains on disposal, up to
    "III. Operating profit". Every row of it is added as printed, a loss with a minus; the Chinese
    face says so on each caption (信用减值损失（损失以"－"号填列）, read by
    `rollups.prints_loss_with_minus`). An English translation may drop that note and keep only
    the block: Kweichow Moutai 2025 (p81) prints 'Credit impairment loss 17,234,379.37 /
    -23,248,436.03' under 'Add: Other income' — a reversal in 2025, a loss in 2024. The template
    spends the bad-debt line as a cost magnitude (`cost_magnitude_children`), so the 2025 reversal
    was charged as a loss: profit before tax 34,468,758.74 short (company: 344,490.00).

    THE LAYOUT DECIDES, never a printed total. On an income statement face, a row whose caption
    opens on "Add:" (加：) opens the block, and the block holds the rows after it up to a row that
    opens on "Less:" (减：), a numbered line or a printed total (its role, or a caption opening on
    "Total" / "Subtotal": `_ADD_BLOCK_TOTAL_CAPTION`). A caption opening on "Net" does NOT close
    it: the CAS order prints 净敞口套期收益 'Net exposure hedging gains' and the fair-value gains
    inside the block, above the impairment rows. The figures, as printed, of the rows in it bound
    to a line the template spends as a cost magnitude are marked `rollups.PRINTED_SIGNED_FLAG`:
    the formulas then follow the printed sign for them, as they do for a caption that carries the
    note. A figure a sign rule already turned (`sign_normalised`) is not printed as it stands, and
    is left alone.

    A PAGE BREAK DOES NOT CLOSE THE BLOCK. 河钢股份 000709's consolidated income statement prints
    加：其他收益 at the foot of one page and 信用减值损失 at the top of the next. The block runs on
    from the last row of a page to the first row of the NEXT page of the same statement, while
    the rows carry the same bases; a page that is not the next one, or a row of another basis,
    closes it.
    """
    from app.services.rollups import PRINTED_SIGNED_FLAG

    costs = _cost_magnitude_keys(ctx)
    if not costs:
        return 0
    marked = 0
    by_statement: dict = {}
    for (page, stmt), rows in _face_pages(doc, ("profit_and_loss",)).items():
        by_statement.setdefault(stmt, []).append((page, rows))
    for pages in by_statement.values():
        open_block = False
        last_page, last_bases = None, None
        for page, rows in sorted(pages, key=lambda pr: pr[0]):
            if last_page is not None and page != last_page + 1:
                open_block = False
            last_page = page
            for li in rows:
                self_bases = {basis for basis, _period in _slots(li)}
                if self_bases and last_bases is not None and self_bases != last_bases:
                    open_block = False
                if self_bases:
                    last_bases = self_bases
                open_block = _add_block_step(li, open_block)
                if not open_block or li.canonical_key not in costs:
                    continue
                marked += _mark_printed_signed(li, PRINTED_SIGNED_FLAG, ctx, page)
    return marked


def _add_block_step(li, open_block: bool) -> bool:
    """Whether the "Add:" block is open AT this row: a Less:/减： lead, a numbered face line or a
    printed total closes it, and an Add:/加： lead opens it."""
    label = li.source_label or ""
    if (_LESS_BLOCK_LEAD.match(label) or _NUMBERED_FACE_LINE.match(label)
            or li.role in (LineRole.SUBTOTAL, LineRole.TOTAL)
            or _ADD_BLOCK_TOTAL_CAPTION.match(label)):
        open_block = False
    if _ADD_BLOCK_LEAD.match(label):
        open_block = True
    return open_block


def _mark_printed_signed(li, flag: str, ctx, page) -> int:
    """Mark the row's figures as printed (those no sign rule turned) printed signed."""
    turned = 0
    for ev in _slots(li).values():
        if ev.sign_normalised or ev.value_raw is None or ev.value != ev.value_raw:
            continue
        if flag not in ev.confidence.flags:
            ev.confidence.flags.append(flag)
            turned += 1
    if turned:
        if flag not in li.confidence.flags:
            li.confidence.flags.append(flag)
        ctx.log(f"normalize:row_printed_signed_in_an_add_block page={page} "
                f"{(li.source_label or '')[:40]!r} -> {li.canonical_key}")
    return turned


# A ROW'S PRINTED LIST NUMBER: '(1) Depreciation', '(13) Increase/(Decrease) in ...', '1. ...', '1) ...'.
_LIST_NUMBER = re.compile(r"^\W*?(?:\(\s*(\d{1,2})\s*\)|(\d{1,2})\s*[.)])\s*\S")


def _list_number(li) -> int | None:
    m = _LIST_NUMBER.match(li.source_label or "")
    return int(m.group(1) or m.group(2)) if m else None


def mark_numbered_lists_printed_over_their_total(doc: DocumentModel, ctx: PipelineContext) -> int:
    """fix-all r4 lane A — A NUMBERED LIST PRINTED DIRECTLY OVER A TOTAL holds that total's parts.

    Mukand 2024-25 standalone cash flow (sheet 122) prints its working-capital changes as a list
    '(1) (Increase)/Decrease in Trade Receivables 94.54 / (17.11)' … '(13) Increase/(Decrease) in
    Others Financial Liabilities Non Current - / 0.12', and straight under the last item 'Net
    Working Capital changes (138.72) / (184.61)'. The mainland sub-enumeration test of the sweep
    (`residual._CAS_SUB_ENUMERATED`) read '(2)' … '(13)' as breakdowns of a row above and refused
    the nine rows no matcher bound, so the operating cash flow (a formula) left them out: 133.72 /
    21.37 against 168.42 / 91.21 printed on the Ind AS set.

    THE LAYOUT DECIDES, never the printed total. On a cash flow face, a run of rows with figures
    numbered (1), (2), … (n), n ≥ 2, that starts at its first item, counts up by one with no row
    between, and is followed directly by a printed total (`_reads_as_block_total`) is the list of
    that total's parts: each row is marked `ARITHMETIC_PARTS_FLAG`, which the sweep reads as a
    part whatever its enumeration. A list under a numbered head, which does not open on (1) or
    runs into a row that is not its next number, is left to the sub-enumeration test.
    """
    marked = 0
    for (page, _stmt), rows in _face_pages(doc, ("cash_flow",)).items():
        rows = [li for li in rows if _slots(li)]
        i = 0
        while i < len(rows):
            if _list_number(rows[i]) != 1:
                i += 1
                continue
            k = i
            while k + 1 < len(rows) and _list_number(rows[k + 1]) == _list_number(rows[k]) + 1:
                k += 1
            closing = rows[k + 1] if k + 1 < len(rows) else None
            if k > i and closing is not None and _list_number(closing) is None \
                    and _reads_as_block_total(closing):
                for li in rows[i:k + 1]:
                    if ARITHMETIC_PARTS_FLAG not in li.confidence.flags:
                        li.confidence.flags.append(ARITHMETIC_PARTS_FLAG)
                        marked += 1
                ctx.log(f"normalize:numbered_list_over_its_total page={page} items={k - i + 1} "
                        f"total={(closing.source_label or '')[:40]!r}")
            i = k + 1
    return marked


_NCI_LINE = "is_pl__minority_interests_pl"
_PROFIT_LINE = "is_pl__profit_loss_bef_extraord_items"
_PER_SHARE_ROW = re.compile(r"per\s+(?:ordinary\s+|equity\s+)?share|\beps\b", re.IGNORECASE)
# THE HONG KONG SET'S LINES FOR EACH ROLE THE SIGN RULES READ — the default of `sign_keys`, and the
# whole of it for a set that names none. The roles and their keys are `line_items.SIGN_KEY_ROLES`
# and `line_items.SIGN_KEY_DEFAULTS`, where a set's block is checked against them at load.
_OWNERS_ROW = re.compile(
    r"\b(?:group\s+share|owners?\b|equity\s+holders|(?:share|stock)holders\s+of|parent\b)",
    re.IGNORECASE)


def _orient_nci_by_owners_line(doc: DocumentModel, ctx: PipelineContext) -> int:
    """The non-controlling interests' share, oriented by the owners' line printed beside it.

    The sign rule flips the share by its caption, which is right where the face prints the share
    unsigned under 'Attributable to' (Toyota 2026: 137,664 becomes -137,664, and the profit plus it
    is the owners' share). LVMH 2025 (p337) prints it as a DEDUCTION instead — 'Net profit 11,222',
    'Minority interests (344)', 'Net profit, Group share 10,878' — and the flip made it +344.

    The printed owners' row decides, per column: where the profit for the year plus the share AS
    PRINTED is the owners' row within three rows of it, and the profit plus the flipped share is
    not, the share keeps its printed sign. No owners' row, or no proof, leaves the flip as it is.
    """
    by_page: dict = {}
    for li in doc.line_items:
        if li.printed_in is not PrintedIn.FACE:
            continue
        page = next((_page_of(ev) for ev in li.values.values() if _page_of(ev) is not None), None)
        if page is not None:
            by_page.setdefault(page, []).append(li)
    nci_share = set(sign_keys(ctx, "nci_share"))
    profit_keys = set(sign_keys(ctx, "profit_for_the_year"))
    profit: dict = {}
    for li in doc.line_items:
        if li.canonical_key in profit_keys and li.printed_in is PrintedIn.FACE:
            for ev in li.values.values():
                if ev.value is not None:
                    profit.setdefault(_col_of(ev), set()).add(Decimal(str(ev.value)))
    changed = 0
    for page, rows in by_page.items():
        rows.sort(key=lambda li: li.ordinal)
        for i, li in enumerate(rows):
            if li.canonical_key not in nci_share:
                continue
            near = [r for r in rows[max(0, i - 3):i + 4]
                    if r is not li and r.canonical_key not in nci_share
                    and _OWNERS_ROW.search(r.source_label or "")
                    and not _PER_SHARE_ROW.search(r.source_label or "")]
            if len(near) != 1:
                continue
            owners = {_col_of(ev): Decimal(str(ev.value)) for ev in near[0].values.values()
                      if ev.value is not None}
            flips = []
            refuted = False
            for ev in li.values.values():
                if ev.value is None or ev.value_raw is None:
                    continue
                if f"{_SIGN_RULE_FLAG}:flip" not in ev.confidence.flags:
                    continue
                col = _col_of(ev)
                p = profit.get(col)
                o = owners.get(col)
                if not p or len(p) != 1 or o is None:
                    continue
                pv, raw = next(iter(p)), Decimal(str(ev.value_raw))
                tol = max(Decimal("1.5"), abs(o) * Decimal("0.0005"))
                if abs(pv + raw - o) <= tol and abs(pv - raw - o) > tol:
                    flips.append(ev)
                elif abs(pv - raw - o) > tol:
                    refuted = True
            if refuted or not flips:
                continue
            for ev in flips:
                ev.value = ev.value_raw
                ev.confidence.flags.append("nci_oriented_by_owners_line")
                changed += 1
            li.confidence.flags.append("nci_oriented_by_owners_line")
            ctx.log(f"normalize:nci_oriented_by_owners_line page={page} "
                    f"{(li.source_label or '')[:30]!r} by {(near[0].source_label or '')[:30]!r}")
    return changed


def _negate_swept_costs_below_the_cut(doc: DocumentModel, ctx: PipelineContext) -> int:
    """lane C2 — A COST PRINTED UNSIGNED IS A COST WHEREVER THE SWEEP PUTS IT.

    The template spends the operating costs as magnitudes (``cost_magnitude_children``), so a face
    that prints its costs unsigned is right above the operating profit. Below it the residual's
    position cut (`residual_framework.sweep.position_cuts`) puts an unclaimed row into an
    either-signed line (Other Non-Operating Inc(Exp)), which adds at the printed sign — and an
    unsigned cost there adds. MEASURED on Samsung Electronics 2025 (sheet 8, every figure printed
    unsigned): 'Other non-operating expense' 1,575,901 and 'Financial expense' 11,733,764 added into
    profit before tax, 76,100,801 against the 49,481,471 printed.

    The face's own convention decides, per statement printing and column: where the cost lines a
    matcher bound there (cost of sales, selling, administrative ...) are ALL printed positive, a
    swept row below the cut whose caption names only a cost is negated. A row
    that could be income keeps its sign."""
    from app.services.buckets import statement_resolver

    costs = _cost_magnitude_keys(ctx)
    swept = [li for li in doc.line_items
             if any(str(f).startswith(_SWEPT_BELOW_CUT) for f in li.confidence.flags)]
    if not costs or not swept:
        return 0
    statement_of = statement_resolver(doc)
    signs: dict[tuple, list] = {}
    for li in doc.line_items:
        if li.canonical_key not in costs or (li.confidence.method or "") in ("residual", ""):
            continue
        for ev in li.values.values():
            if ev.value is not None and ev.value != 0:
                signs.setdefault((statement_of(li), _page_of(ev), _col_of(ev)), []).append(ev.value)
    n = 0
    for li in swept:
        label = li.source_label or ""
        if not _COST_WORDS.search(label) or _EITHER_WORDS.search(label):
            continue
        stmt = statement_of(li)
        for ev in li.values.values():
            if ev.value is None or ev.value <= 0 or ev.sign_normalised:
                continue
            seen = signs.get((stmt, _page_of(ev), _col_of(ev))) or []
            if not seen or not all(v > 0 for v in seen):
                continue
            ev.value = -ev.value
            ev.sign_normalised = True
            ev.confidence.flags.append(f"{_NORMALISED_FLAG}:cost_swept_below_the_cut")
            n += 1
            if _NORMALISED_FLAG not in li.confidence.flags:
                li.confidence.flags.append(_NORMALISED_FLAG)
    if n:
        ctx.log(f"normalize:unsigned_cost_below_the_cut negated={n} value(s)")
    return n


def _page_of(ev):
    return getattr(getattr(ev, "provenance", None), "page_index", None)


def _col_of(ev):
    return (str(getattr(ev, "basis", "") or ""), str(getattr(ev, "period_label", "") or ""))
