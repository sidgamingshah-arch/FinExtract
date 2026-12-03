"""Page-classification stage (face / notes / other).

Two properties matter for real annual reports, and the second is why this is a DECODE rather than a
scan. A filing runs narrative → the statement faces → the notes → back-matter, so a page's kind is
mostly settled by where it sits; but the local evidence on a page is noisy in both directions. Note
pages quote face phrases in prose ("12. Financial assets at fair value through profit or loss"), the
auditor's report lists every statement it audited in bold, and the contents page prints all of their
titles with leader dots. Judging each page alone therefore over-produces faces, and judging by
position alone cannot recover from one bad guess.

So: per-page evidence becomes an EMISSION score, document order becomes TRANSITION costs, and a
Viterbi decode picks the sequence that best explains the whole filing. One page's strong title can no
longer flip the rest of the document, and — unlike the fixed region walk this replaces — the notes
region is no longer one-way. That mattered: HK filings routinely print the Company-only statement of
financial position AFTER the consolidated notes, past note 40, and a one-way walk classified it as a
note forever. `NOTES → FACE` is now merely expensive, so a genuine face title there can win.

The lexicon carries two tiers per statement. STRONG patterns are self-anchoring — the phrase alone
identifies a statement face. WEAK patterns are generic and need an English structural anchor
elsewhere on the line, because "profit or loss" on its own is also a note-heading fragment. Chinese
patterns are all STRONG: they are multi-character and specific, so they need no anchor, and they must
NOT be end-anchored — a continuation page titled 綜合權益變動表(續) and a bilingual one-line title
both fail an end-of-line anchor.
"""
from __future__ import annotations

import io
import itertools
import re
from dataclasses import dataclass, field

from app.core.models import DocumentModel, PageKind
from app.core.models.enums import DocFormat
from app.core.stage import PipelineContext

# ---------------------------------------------------------------- lexicons ---
#
# Per-character classes ([資资]) collapse Traditional, Simplified and the mixed-script typesetting HK
# filings sometimes produce into one pattern each.

_EN_ANCHOR = re.compile(
    r"statements?\s+of|balance\s+sheets?|income\s+statements?"
    r"|profit\s+and\s+loss\s+accounts?", re.I)

# (name, STRONG patterns, WEAK patterns)
_STATEMENTS: list[tuple[str, list[str], list[str]]] = [
    ("changes_in_equity", [
        r"statements?\s+of\s+changes\s+in\s+[a-z'’\s]{0,28}equity",
        r"statements?\s+of\s+(?:shareholders|owners|stockholders|equity\s+holders)"
        r"'?’?\s*equity",
        r"statements?\s+of\s+changes\s+in\s+net\s+assets",
        # "Equity statement" (Novo Nordisk, sheet 85) and "Statement of equity". The first only as
        # the whole line, or before its date: a join of column headings ("Equity" / "statement of"
        # / "Additional", Ahold Delhaize sheet 214) spells it too.
        r"^\s*(?:consolidated\s+|group\s+|company\s+|parent\s+company\s+)?equity\s+statements?"
        r"\s*(?:$|(?:at|for|as)\b|[(–—-])",
        r"statements?\s+of\s+equity\b",
        r"[權权]益[變变][動动][報报]?表",
        # SPANISH AND PORTUGUESE TITLES (Ecopetrol prints only Spanish ones: no page of it was a
        # face). Strong, like the Han ones: multi-word and specific.
        r"estados?\s+(?:consolidados?\s+)?de\s+(?:cambios|variaciones)\s+en\s+el\s+patrimonio",
        r"demonstra[çc](?:ão|ões|ao|oes)\s+(?:consolidadas?\s+)?das?\s+muta[çc](?:ão|ões|ao|oes)"
        r"\s+do\s+patrim[ôo]nio",
    ], [
        r"changes\s+in\s+[a-z'’\s]{0,28}equity",
    ]),

    ("cash_flow", [
        r"statements?\s+of\s+cash\s?flows?",
        r"cash\s?flows?\s+statements?",
        r"[現现]金流[量動动][報报]?表",
        r"estados?\s+(?:consolidados?\s+)?de\s+flujos?\s+de\s+efectivo",
        r"demonstra[çc](?:ão|ões|ao|oes)\s+(?:consolidadas?\s+)?dos?\s+fluxos?\s+de\s+caixa",
    ], [
        r"cash\s?flows?",
    ]),

    ("balance_sheet", [
        r"statements?\s+of\s+financial\s+(?:position|condition)",
        r"balance\s+sheets?",
        r"statements?\s+of\s+assets\s+and\s+liabilities",
        r"[資资][產产][負负][債债][報报]?表",
        r"[財财][務务][狀状][況况][報报]?表",
        r"estados?\s+(?:consolidados?\s+)?de\s+situaci[óo]n\s+financiera",
        r"\bbalance\s+general\b",
        r"balan[çc]os?\s+patrimoniais?",
        r"laporan\s+posisi\s+keuangan",
    ], [
        r"financial\s+position",
    ]),

    # Not preferred by list order — by MATCH LENGTH at the topmost y (see _resolve_statement), so
    # "…OF PROFIT OR LOSS AND OTHER COMPREHENSIVE INCOME" beats a bare comprehensive-income hit.
    ("comprehensive_income", [
        r"statements?\s+of\s+(?:other\s+)?comprehensive\s+(?:income|loss|expenses?"
        r"|gains?\s+and\s+losses)",
        # The old IAS 1 name, still Spain's: "Statement of recognized income and expense".
        r"statements?\s+of\s+recogni[sz]ed\s+income\s+and\s+expenses?",
        r"(?:其他)?全面(?:收益|收入|[虧亏][損损])[報报]?表",
        r"其他[綜综]合收益[報报]?表",
        r"estados?\s+(?:consolidados?\s+)?de\s+(?:otros\s+)?resultados?\s+integral(?:es)?",
        r"demonstra[çc](?:ão|ões|ao|oes)\s+(?:consolidadas?\s+)?dos?\s+resultados?\s+abrangentes?",
    ], [
        r"(?:other\s+)?comprehensive\s+(?:income|loss)",
    ]),

    ("profit_and_loss", [
        r"statements?\s+of\s+profit\s+(?:or|and|&)\s+loss(?:es)?",
        # Ch.18A biotech and other pre-revenue issuers title this "STATEMENTS OF LOSS"; the old
        # lexicon required the word "profit" and so resolved those filings to nothing.
        r"statements?\s+of\s+(?:loss|profit|income|earnings|operations)(?:es|s)?\b",
        r"income\s+statements?",
        r"profit\s+and\s+loss\s+accounts?",                 # legacy HK GAAP
        r"[損损]益[表報报賬帳账]",
        r"[利][潤润][報报]?表",
        r"[虧亏][損损][報报]?表",
        r"收益[報报]?表",
        r"[經经][營营][業业][績绩][報报]?表",
        r"estados?\s+(?:consolidados?\s+)?de\s+(?:ganancias\s+y\s+p[ée]rdidas|resultados)",
        r"demonstra[çc](?:ão|ões|ao|oes)\s+(?:consolidadas?\s+)?dos?\s+resultados?",
    ], [
        r"profit\s+(?:or|and|&)\s+loss(?:es)?",
    ]),
]

# 綜合收益表 vs 综合收益表: Traditional HK usage is 綜合 = consolidated and 全面收益 = comprehensive
# income, so 綜合收益表 is the income statement. PRC Simplified usage is 合并 = consolidated and
# 综合收益 = comprehensive income. Both land on profit_and_loss here because the bare 收益表 pattern
# is SHORTER than 全面收益表, so a genuine comprehensive-income page still wins on match length. A
# Simplified CAS filing with a separate 综合收益表 page is therefore tagged profit_and_loss, and is
# flagged in page.evidence["title_ambig"] rather than silently decided.
_ZH_CI_AMBIG = re.compile(r"[綜综]合收益[報报]?表")

# Single-statement presentation: one page carrying P&L and OCI together, including the all-loss form.
_OCI_COMBINED = re.compile(
    r"\b(?:profit\s+(?:or|and|&)\s+loss(?:es)?|loss(?:es)?|income|operations)\b"
    r"[^\n]{0,24}\band\s+other\s+comprehensive\s+(?:income|loss)\b"
    r"|[損损]益及其他(?:全面|[綜综]合)(?:收益|[虧亏][損损])"
    r"|[虧亏][損损]及其他(?:全面|[綜综]合)(?:收益|[虧亏][損损])"
    r"|收益及其他全面收益", re.I)

# A title candidate is disqualified outright by any of these. Positive matching alone cannot separate
# a face title from a note heading, a contents line or auditor prose quoting the same words — and the
# contents page is the expensive case, because its titles used to start the face region early and
# hand pages of front matter to the extractor as statements.
_TITLE_NEGATIVE = re.compile(
    r"notes?\s+to\s+the\b|notes?\s+to\s+(?:consolidated|financial)\b"
    r"|notes\s+forming\s+part\s+of"
    r"|附\s*[註注]"
    r"|\.{3,}|·{3,}|…"                                                   # contents leader dots
    r"|\bpages?\s+\d+|\bset\s+out\s+(?:on|in)\b|\brefer(?:\s+to)?\b"
    r"|\bin\s+our\s+opinion\b|\bwe\s+have\s+audited\b|\bas\s+described\s+in\b"
    r"|\breconciliation\s+of\b|\bextract(?:ed|s)?\s+from\b|\bsummar(?:y|ised)\b"
    r"|\bpro\s+forma\b|[備备]考"
    r"|\bunaudited\s+supplementary\b"
    r"|[載载][於于]|[見见]\s*[附第]|[第]\s*\d+\s*[頁页]"
    # A statement NAME inside a longer note heading is not that statement. 资产负债表日后事项
    # is "events AFTER the balance sheet date" — the standard CAS subsequent-events note —
    # and it contains 资产负债表 verbatim, so it resolved as a balance-sheet FACE title. On the
    # measured filing that made PDF page 196 (printed 197) a face page: 39 lines of pure
    # litigation prose plus the guarantee and letter-of-credit totals, no table. Face pages
    # never become notes, so 0 of 190 notes and 0 of 284 line items carried that disclosure
    # and ¥118,754,500 of contingent liabilities was reachable only by sweeping the raw text.
    #
    # Disqualified lexically rather than by counting figures on the page: a numeric-density
    # test cannot tell this page from a legitimate one whose statement title sits low under a
    # finished table (合并利润表 beneath the balance sheet's closing 负债合计, which is the
    # standard PRC layout and is pinned by
    # test_a_chinese_statement_title_below_a_completed_table_is_recognised). The words differ;
    # the shapes do not.
    r"|[資资][產产][負负][債债][表报][日]?[後后][事][項项]|[日][後后][事][項项]"
    #
    # TWO MORE SHAPES OF THE SAME SWALLOWING, measured on a 287-page CAS filing (10972689):
    #
    #   78、现金流量表项目          note 78, "cash flow statement ITEMS" — PDF p.227. It matched
    #                            现金流量表 STRONG at 0.95 and carried pp.228-230 as continuations.
    #   资产负债表日存在的重要承诺    "significant commitments existing AT the balance sheet DATE"
    #                            — PDF p.268, read as a balance-sheet face.
    #
    # A statement name with 项目 after it names that statement's LINE ITEMS, which is what a CAS
    # filing calls the note decomposing them — 合并财务报表项目注释 heads the whole notes block. And
    # 资产负债表日 is a DATE: whatever follows, the heading is about the date, so this generalises
    # the 日后事项 arm above rather than sitting beside it as a second special case.
    #
    # THE DATE ARM REQUIRES A NON-DIGIT AFTER 日, which is what keeps it off a real title. A PRC
    # balance sheet heads its page 合并资产负债表 with 2024年12月31日 under it, and
    # `_title_candidates` joins adjacent lines into one candidate — so the text tested here really
    # can be "合并资产负债表 2024年12月31日". There 日 ends the candidate and the lookahead fails;
    # in 资产负债表日存在 and 资产负债表日后事项 a Han character follows and it matches.
    #
    # BOTH ARMS ONLY EVER REFUSE A TITLE. They cannot admit a page the lexicon did not already
    # match, which is why they are shipped while the numbered-heading widening they were developed
    # alongside is not: that one changes `PageFeat.note_heading` on every page of every filing and
    # moved 6,605 of 13,772 figures across six CAS filings, including a tenfold collapse in
    # 3bfe0c0e's gross profit. Measured separately, these two move nothing.
    r"|(?:[資资][產产][負负][債债]|[利][潤润]|[損损]益|[現现]金流[量動动]|[權权]益[變变][動动]"
    r"|[財财][務务][報报])[報报]?表\s*[項项]目"
    r"|[資资][產产][負负][債债][表报]\s*日(?=[^\d\s])"
    r"|^\s*(?:contents|index|目[錄录])\s*$"
    #
    # THE LATIN MIRROR OF THE 项目 ARM. A statement's name followed by "information", "items",
    # "specifications", "details" or "disclosures" names a NOTE about that statement, as
    # 现金流量表项目 does: "32. CASH FLOW STATEMENT INFORMATION" (OMV Petrom note 32, sheets
    # 283-285), "4.7 Cash flow statement specifications" (Novo Nordisk, sheet 105), "Consolidated
    # Statement of Comprehensive Income disclosures" (AstraZeneca, sheet 168). So do a note's own
    # framings of it: "61. Supplementary information to the cash flow statement" (Moutai note 61),
    # "23. Note to cash flow statement" (Ryanair note 23), "NOTE 34 - STATEMENT OF CASH FLOWS"
    # (LATAM), the reconciliation line a note table ends on ("Per income statement", Sasol) and
    # the sub-headings that place a
    # figure IN a statement ("Recognized in the income statement", "Amounts recognized in the cash
    # flow statement", "Presentation in the statement of cash flows", Nokia and Ahold Delhaize).
    # Like the arms above they only ever REFUSE a title. A section number of two levels is NOT
    # one: BHP titles its statements "1.1 Consolidated Income Statement" … "1.5 …" and UCB "2.1
    # Consolidated income statement" … "2.5 …", as Square numbers a policy note "3.19 Statement of
    # Cash Flows" — the number says nothing; where the page is (`_second_printings_are_not_faces`)
    # does.
    r"|(?:statements?|sheets?|accounts?|flows?)\s+(?:information|items|specifications?|details"
    r"|disclosures?)\b"
    r"|\bsupplementary\s+information\s+(?:to|on)\b"
    r"|\bnotes?\s+(?:to|on)\s+(?:the\s+)?(?:consolidated\s+)?(?:cash|income|balance|statements?)\b"
    r"|^\s*note\s+\d|^\s*disclosures?\b"
    r"|^\s*per\s+(?:the\s+)?(?:consolidated\s+)?(?:income|statements?|balance|cash)\b"
    r"|\brecogni[sz]ed\s+in\b|\bpresentation\s+in\s+the\b"
    # …and the discussions OF a statement a management report heads its pages with: "COMMENTS ON
    # THE CONSOLIDATED INCOME STATEMENT" (LVMH, sheets 319-322), "Off balance sheet arrangements"
    # (Equinor, sheet 32), "Off-balance sheet commitments" (LVMH note 7.5), "Strong balance
    # sheet" (ADNOC Gas, sheet 17).
    r"|\bcomments?\s+on\b|\boff[\s-]+balance\b|^\s*strong\b"
    # …and a statement OF ANOTHER ENTITY, which a note prints in the statement's own form: "Statement
    # of Comprehensive Income from discontinued operations" (OMV, IFRS 5 note, sheet 396), "Statement
    # of comprehensive income – material associates" (sheet 427), "Statement of cash flows of
    # subgroups with material NCI" (IFRS 12, sheet 442). The reporting entity's own statement never
    # names a part of the group, an associate, a sub-group or a disposal group in its title.
    r"|\b(?:from|of)\s+(?:the\s+)?discontinued\s+operations?\b"
    r"|\bmaterial\s+(?:associates?|joint\s+ventures?|non[-\s]?controlling\s+interests?|nci)\b"
    r"|\bsub-?groups?\b|\bdisposal\s+groups?\b|\bclosed\s+group\b"
    r"|[–—-]\s*(?:material\s+)?(?:associates?|joint\s+ventures?|subsidiar(?:y|ies))\b"
    # A CONTENTS LINE ends in its page number ("Consolidated Balance Sheets 63", CNQ) or a page
    # range ("Consolidated statement of financial position 100-103", Türk Telekom).
    # Not a date's day: "… as at 31" with its month on the next line is still a title.
    r"|(?<![\d,.])(?<!\bat)(?<!\bon)(?<!\bof)(?<!\bto)(?<!ended)(?<!ending)"
    r"\s\d{1,3}(?:\s*[-–]\s*\d{1,3})?\s*$", re.I)

# A STATEMENT THE TEMPLATE DOES NOT READ, printed beside the ones it does: Petrobras' Statement of
# Added Value (DVA, sheet 7), which Brazil requires. Untitled to the lexicon, it was carried as a
# continuation of the equity statement before it. Its page is read as no statement at all.
_NOT_A_TEMPLATE_STATEMENT = re.compile(
    r"\bstatements?\s+of\s+(?:value\s+)?added\s+value\b|\bvalue\s+added\s+statements?\b"
    r"|\bdemonstra[çc](?:ão|ões|ao|oes)\s+(?:consolidadas?\s+)?do\s+valor\s+adicionado\b"
    # (review R3) A RECONCILIATION OF A SEGMENT OR ALTERNATIVE MEASURE TO THE STATEMENTS is no
    # statement: Repsol 2025's "Appendix II: Segment reporting and reconciliation with IFRS-EU
    # financial statements" (sheet 129) prints "Income statement figures" by adjusted measure, and
    # read as a face its rows went into the consolidated income statement (PBT -1,820 against 2,817)
    r"|\bsegment\s+(?:reporting|information)\s+and\s+reconciliation\b"
    r"|\breconciliation\s+(?:with|to)\s+(?:the\s+)?(?:ifrs[\w-]*\s+)?financial\s+statements\b", re.I)

# A CONTENTS PAGE, by its own heading: "Table of Contents" (CNQ sheet 57, Repsol sheet 12), a bare
# "Contents". Read on the title zone, where a page prints its heading; such a page is front matter
# whatever statement names it lists (`_features`).
_CONTENTS_HEADING = re.compile(
    r"^\s*(?:table\s+of\s+)?contents\s*$|^\s*(?:index|目[錄录]|sommaire|índice|indice)\s*$"
    r"|\btable\s+of\s+contents\b", re.I)

# Statement-ish but unresolved. Logged onto the document so lexicon coverage is measurable instead of
# guessed: a filing whose titles are all recognised and one whose titles are all missed both look
# like silence otherwise.
_TITLE_HINT = re.compile(
    r"statements?\b|balance\s+sheet|account\b|[報报]?表\s*[（(]?\s*$|[報报]表", re.I)

_NOTES_BASIS = (r"(?:consolidated|unconsolidated|standalone|separate|parent\s+company(?:[’'`]?s)?"
                r"|company(?:[’'`]?s)?)")
_NOTES_BANNER = [
    # "Notes ON (the) consolidated financial statements" (Eni, sheet 293) and the singular
    # "statement" (LVMH's running header "Notes to the consolidated financial statement").
    # …and the parent's own: "Notes to the Parent Company financial statements" (Atlas Copco,
    # sheets 152-162, whose note tables are headed "Consolidated balance sheet").
    # …and both bases at once: "Notes to the consolidated and separate financial statements"
    # (Dangote, sheets 156-229), which was read only where a page also printed "material
    # accounting policies".
    rf"notes?\s+(?:to|on)\s+(?:the\s+)?(?:{_NOTES_BASIS}\s+(?:and\s+{_NOTES_BASIS}\s+)?)?"
    r"financial\s+statements?\b",
    r"notes?\s+to\s+(?:the\s+)?accounts",            # legacy HK GAAP
    # "Notes forming part of the accounts", and Mukand's "Notes Forming Part of Consolidated
    # Financial Statements" (sheets 219-235), with no article.
    r"notes\s+forming\s+part\s+of\s+(?:the\b|(?:consolidated|standalone|separate)\s+financial)",
    r"(?:material|significant)\s+accounting\s+polic",
    r"[財财][務务][報报]?表?附\s*[註注]",
    r"[合併合并綜综]+[財财][務务][報报]表附\s*[註注]",
    r"(?:重要|主要)[會会][計计]政策",
]
# THE NOTES' RUNNING HEADER, the part of the banner a filing prints on page after page of its notes
# — not the accounting-policy heading, which is printed once (`_notes_end_where_their_header_ends`).
_NOTES_HEADER = [_NOTES_BANNER[0], _NOTES_BANNER[1], _NOTES_BANNER[2], _NOTES_BANNER[4],
                 _NOTES_BANNER[5]]

_BACKMATTER = re.compile(
    r"five[\s-]?year\s+(?:financial\s+)?summary|financial\s+(?:summary|highlights)"
    r"|[五][年][財财][務务][摘概][要要]|[財财][務务][摘概][要要]", re.I)

# THE SECTIONS AN ANNUAL REPORT PRINTS AFTER ITS NOTES, by the heading or running header their pages
# carry: Siemens' Sustainability Statement, Compensation Report and Corporate Governance Statement
# (sheets 142-214, 264-297, 321-334), Air Astana's GRI and SASB indexes and glossary. NOTES ->
# NOTES is free and nothing else ended the notes, so they were read as notes. NOT an emission like
# `_BACKMATTER`: an integrated report prints the same sections BEFORE its statements too (Moroil's
# Corporate Governance Report, sheets 16-57), and there a back-matter state pulled the decode into
# POST and made the untitled pages after the highlights (11-14) faces. So these only END a notes run
# that has started (`_late_backmatter_ends_the_notes`). Read on the title zone.
_LATE_BACKMATTER = re.compile(
    r"\bsustainability\s+(?:statement|report)\b|\b(?:remuneration|compensation)\s+report\b"
    r"|\bcorporate\s+governance\s+(?:statement|report)\b|\b(?:gri|sasb|tcfd)\s+(?:content\s+)?index\b"
    r"|^\s*glossary\b|\bglossary\s+of\s+terms\b|\bshareholder\s+information\b"
    r"|\bindependent\s+(?:limited\s+)?assurance\s+report\b", re.I | re.M)

# …AND THE OTHER SECTIONS A REPORT PRINTS AFTER ITS NOTES, measured on the 50 country filings
# (`late_backmatter`; kept apart from `_LATE_BACKMATTER`, which also tells a navigation tab):
# the supplementary oil and gas information, which says it is unaudited (Petrobras sheet 124, CNQ
# 103, Eni 401, OMV 484; a note's "Supplemental information on statement of cash flows" does not), the
# auditors' reports (LVMH 451, CNQ 57), the statement of value added (Dangote 230), the pattern of
# shareholding (Pakistan, sheet 362), the list of properties and the proxy form (Press Metal 412,
# 432), the four-, five- and ten-year summaries (Atlas Copco 171, LVMH 445, CLP 243), the
# exhibits of a 20-F (Toyota 246), the sustainability notes and climate disclosures (Ahold
# Delhaize 289, Singtel 242), the contacts (Edita 119, OMV Petrom 297). Not "Corporate
# information", "Additional information", "Other information" or "Registered office": a note is
# headed so too (note 1 of ICTSI, sheet 101; Teva 429; Eni 394; Repsol's "OTHER INFORMATION",
# sheet 87, over note 27). Each is a section's own heading, so only
# a heading-shaped line of the title zone is read: a note's prose that refers the reader to "the
# Sustainability Statement chapter" (OMV Petrom sheet 218) is no heading.
_AFTER_THE_NOTES = re.compile(
    r"\b(?:supplement(?:al|ary)|oil\s*(?:and|&)\s*gas)\b[^\n]{0,80}\(unaudited\)"
    r"|\b(?:independent\s+)?(?:statutory\s+)?auditors?[’'`]?s?[’'`]?\s+(?:special\s+)?report\b"
    # …and the report's title the other way round: "Report of Independent Registered Public
    # Accounting Firm" (CNQ sheet 57), "Report of the Independent Auditor(s)".
    r"|\breport\s+of\s+(?:the\s+)?independent\s+(?:auditors?|registered\s+public)\b"
    r"|\bstatements?\s+of\s+(?:added\s+value|value\s+added)\b|\bvalue\s+added\s+statement\b"
    r"|\bpattern\s+of\s+shareholding\b|\banalysis\s+of\s+shareholdings?\b|\bform\s+aoc[\s-]?1\b"
    r"|\blist\s+of\s+(?:group\s+|major\s+)?properties\b|\bproxy\s+form\b"
    r"|\bnotice\s+of\s+(?:the\s+)?annual\s+general\s+meeting\b"
    r"|\b(?:four|five|six|ten)[\s-]years?\s+(?:(?:financial|key)\s+)?(?:summary|review|record|in\s+summary)\b"
    r"|\bresults\s+over\s+the\s+(?:last\s+)?(?:five|ten)\b"
    r"|\bdirectors\s+and\s+other\s+information\b|^\s*corporate\s+governance\s*$"
    r"|\bcontacts?\s+(?:information|details|and\s+disclaimer)\b|^\s*(?:ir|investor\s+relations)\s+contacts?\b"
    r"|\bclimate[\s-]related\s+(?:financial\s+)?disclosures\b"
    r"|\bsustainability\s+(?:notes|statements|information)\b|^\s*item\s+19\b|\bindex\s+to\s+exhibits?\b"
    r"|\bconsolidated\s+entity\s+disclosure\s+statement\b|\bproposed\s+appropriation\b"
    r"|\bpayments\s+to\s+governments\b|\bschedule\s+ii\b.*\bvaluation\b", re.I | re.M)

# THE FILER'S NAME IS NOT A SCOPE MARKER, and it is printed where one would be. ``_title_candidates``
# joins the issuer-name line onto the statement title so a title split over two lines is matched as
# one, which means the text a scope is read from is routinely
# "SUNRISE DEVELOPMENT COMPANY LIMITED BALANCE SHEET" — carrying both "Company" and "Group" for
# reasons that say nothing about whose figures the page presents. A corporate suffix AFTER the token
# is what separates a name from a marker: "… Company Limited" names the filer, "… of the Company"
# names the entity. The stakes are asymmetric now that this verdict decides a basis — a name read as
# a marker moves a whole filing's figures to the wrong entity, while a marker read as a name only
# leaves the page on the consolidated default — so the guard is applied to BOTH sides.
_CORP_SUFFIX = (r"(?:limited|ltd\.?|plc|inc\.?|incorporated|corporation|corp\.?|holdings?|group"
                r"|company|companies|pte|llc|llp|s\.?a\.?|n\.?v\.?|a\.?g\.?)")

# Scope. Consolidated is tested FIRST, because "…of the Company and its subsidiaries" contains the
# word Company and must not be read as the company-only statement.
_SCOPE_CONSOL = re.compile(
    rf"\bconsolidated\b|\bgroup\b(?!\s+{_CORP_SUFFIX}\b)|[合][併并]"
    # the consolidation word of the Spanish, Portuguese and Indonesian titles the lexicon reads
    r"|\bconsolidad[oa]s?\b|\bkonsolidasi(?:an)?\b", re.I)
_SCOPE_COMPANY = re.compile(
    rf"\bcompany\b(?!\s+{_CORP_SUFFIX}\b)|\bthe\s+bank\b(?!\s+{_CORP_SUFFIX}\b)"
    r"|\bparent\b|\bstandalone\b|\bunconsolidated\b"
    # IFRS's "separate financial statements" are the parent's own (IAS 27): Lux Island Resorts 2025
    # titles the company's equity statement "SEPARATE STATEMENT OF CHANGES IN EQUITY" (sheet 64,
    # printed 126). It was read as the company's only while front-matter pages latched the notes
    # walk (`repeat_after_notes`); once those pages were no longer notes it kept no entity, and
    # the company's figures took the consolidated default. "Consolidated and separate" is still
    # consolidated: that test runs first.
    r"|\bseparate\b"
    r"|[母][公][司]|[本][公][司]", re.I)
# 綜合 vs 综合. Traditional HK usage is 綜合 = consolidated (the comment on ``_ZH_CI_AMBIG`` above says
# so), and 綜合損益及其他全面收益表 — the commonest Traditional face title there is — is the GROUP's.
# Refusing it as a consolidation marker because a comprehensive-income token follows answers the
# STATEMENT question in the SCOPE test, and on a bilingual filing whose Chinese statements repeat the
# English ones past the notes it labelled the Group's figures as the Company's. The lookahead is
# kept for the PRC Simplified form, where 综合 really does mean comprehensive and 合并 is consolidated.
_ZH_CONSOL_AMBIG = re.compile(r"綜合|综合(?!收益|[損损]益|全面|[虧亏][損损])")

# Prose pages that discuss the statements without being one.
_NARRATIVE = re.compile(
    r"\bin\s+our\s+opinion\b|\bwe\s+have\s+audited\b"
    # …but not a statement's footer that only REFERS to the auditor's report: Lux Island Resorts
    # 2025 prints "Independent Auditor's report on pages 116 to 121." under every statement, and on
    # a half short enough for it to fall in the first 1,500 characters (the comprehensive income,
    # p124) the statement was read as the auditor's report.
    # The lookahead also takes the possessive after the s ("Independent Auditors' Report – pages
    # 136 to 141.", Singtel's footer under every statement: its income statement, idx 143, 1,168
    # characters long, was read as the auditor's report and its title thrown away).
    r"|\bindependent\s+auditor(?![’'`]?s?[’'`]?\s+report\s*(?:is\s+)?(?:set\s+out\s+)?(?:on\s+)?"
    r"[-–—:,]?\s*pages?\b)"
    # …and the apostrophe a typeset report prints: Gamma Civic 2024's "DIRECTORS’ REPORT" (p75)
    # missed the straight one, and its figures-in-prose made the page a profit-or-loss face.
    r"|\bdirectors[’'`]?\s+report\b|\bkey\s+audit\s+matters?\b|\bbasis\s+for\s+opinion\b"
    r"|[核][數数][師师][報报][告告]|[董][事][會会][報报][告告]|[獨独][立][核][數数][師师]", re.I)

# THE SECTION OF THE REPORT THIS PAGE IS IN, as its own running header names it.
#
# An integrated annual report is built out of named sections and prints the section's name at the
# top of every page of it. That header is the one piece of evidence that separates a statement
# title from a discussion OF a statement, and nothing was reading it.
#
# MEASURED on Asian Paints' Integrated Annual Report 2025-26, 293 pages of which about 110 are
# financial. Page 40 is the Management Discussion and Analysis' ten-year review, and its table
# carries the mid-page heading "INCOME STATEMENT" — a perfect match for the P&L pattern, covering
# the whole of its own line, so `_mid_page_statement` resolved it and the page arrived with a
# STRONG TITLE worth +6 to the face state. Page 42 did the same with "Strong balance sheet
# supporting".
#
# WHAT THAT COST IS NOT ONE PAGE, AND THAT IS WHY IT MATTERS. `(_FACE, _PRE)` costs 8.0 — front
# matter may become a face but a face may not become front matter again — while `(_FACE, _NOTES)`
# is free and `(_NOTES, _NOTES)` is free. So once page 40 latched a face, the 140 pages of ESG,
# value-creation, governance and statutory narrative that follow it could only be NOTES, and their
# prose became bindable note rows: 220 of 293 pages came out NOTES, and "Read more at Page"
# published a figure onto `bs_nca__other_non_current_assets`.
#
# TESTED AGAINST THE TITLE ZONE ONLY, not the body text, because that is where a running header
# is; the body of a genuine note may discuss management's analysis without being part of it.
# "Financial Statements" is deliberately ABSENT — it is the header the real statements carry, and
# pages 180-183 of that filing print it.
#
# INERT ON A FILING WITH NO SUCH HEADERS, which is the whole shipped corpus: an HKEX annual report
# does not label its pages this way, so nothing matches and no page moves. Where an HKEX filing
# DOES carry a Management Discussion and Analysis section, calling those pages narrative is correct
# — they are not statements either.
_REPORT_SECTION = re.compile(
    r"management\s+discussion\s+and\s+analysis"
    r"|business\s+responsibility\s+and\s+sustainability\s+report|\bbrsr\b"
    r"|report\s+on\s+corporate\s+governance|corporate\s+governance\s+report"
    r"|board'?s\s+report|corporate\s+overview|statutory\s+reports?"
    r"|notice\s+of\s+(?:the\s+)?annual\s+general\s+meeting"
    r"|value\s+(?:proposition|creation\s+model)"
    # THE IFRS INTEGRATED REPORT'S OWN SECTION NAMES, as their running headers print them: the
    # Strategic report (Nornickel's tab strip on every page, AstraZeneca),
    # "Management report" (Eni, OMV), "CFO's statement" (ADNOC Gas, sheet 17), "The year in review"
    # (Atlas Copco, sheets 16-18), "Business and financial review" (LVMH's URD, sheets 319-322).
    # "Financial review" is NOT here: an HKEX report heads its MD&A so, but it heads nothing the
    # statements are printed under either, and the reference filings were measured without it.
    r"|\bstrategic\s+report\b|\bmanagement\s+report\b"
    r"|\b(?:cfo|chief\s+financial\s+officer)[’'`]?s\s+(?:statement|review|report)\b"
    r"|\b(?:the\s+)?year\s+in\s+review\b|\bbusiness\s+and\s+financial\s+review\b"
    r"|\boperating\s+and\s+financial\s+review\b|\badministration\s+report\b"
    # UCB's MD&A, "Business Performance Review continued" over "1.12. Statement of financial
    # position" (sheet 188) and "1.13. Cash flow statement" (189), the page before its statements.
    r"|\bbusiness\s+(?:performance\s+)?review\b", re.I)

# A SECTION TAB STRIP IS NAVIGATION, NOT THE SECTION THE PAGE IS IN. An Indian integrated report
# prints, across the top of every page, the names of ALL its sections side by side — "Corporate
# Overview | Strategic Review | Conducting Business Responsibly | Statutory Reports | Financial
# Statements" — and highlights the current one. `_REPORT_SECTION` read "Corporate Overview" and
# "Statutory Reports" in that strip as the page's own running header, so every page of Laurus Labs'
# 2025-26 report was narrative: its balance sheets, statements of profit and loss and cash flows
# (PDF pages 105 and 138 among them) were never faces, and no request carried a statement row.
#
# What makes it a strip and not a header is that it is a ROW OF TABS: at least `_NAV_MIN_TABS`
# separate short lines on one baseline, no figure in any of them, one of them a report section. A
# running header that names its section is one line. The tabs are dropped from the lines the page is
# read from, so they neither flag the page narrative nor take the title zone's places.
_NAV_MIN_TABS = 3
_NAV_TAB_CHARS = 40
_NAV_ROW_TOL = 3.0      # points: the tabs of one strip share a baseline
_NAV_TOP_LINES = 16     # the strip is in the page's top band


def _navigation_strip(lines: list[dict]) -> set[int]:
    """`id`s of the lines that are the tabs of a section navigation strip, or an empty set."""
    top = lines[:_NAV_TOP_LINES]
    out: set[int] = set()
    for line in top:
        # A TAB NAMING THE DIRECTORS' REPORT counts as a section tab too. OMV's annual report
        # prints "Shareholders | Directors’ Report | Governance | Financial Statements | Further
        # Information" across the top of every page, its statements' included; once `_NARRATIVE`
        # read the typeset apostrophe ("Directors’ Report"), that strip made every page of the
        # filing narrative and no statement page was a face (sheets 373-378).
        if id(line) in out or not (_REPORT_SECTION.search(line["text"])
                                   or _NARRATIVE.search(line["text"])
                                   or _BACKMATTER.search(line["text"])
                                   or _LATE_BACKMATTER.search(line["text"])):
            continue
        y = float(line.get("y", 0.0))
        tabs = [other for other in top
                if abs(float(other.get("y", 0.0)) - y) <= _NAV_ROW_TOL
                and len(other["text"].strip()) <= _NAV_TAB_CHARS
                and not re.search(r"\d", other["text"])]
        if len(tabs) >= _NAV_MIN_TABS:
            out.update(id(tab) for tab in tabs)
    out.update(_navigation_column(lines))
    return out


# …AND A TAB COLUMN DOWN THE PAGE'S EDGE is one too. Nokia prints its report's sections one under
# another at the right edge of every page — "Contents" / "Business overview" / "Corporate
# governance" / "Board review" / "Financial statements" / "Other information" (sheet 199, x=881,
# 12 pt, 26 pt apart) — beside its consolidated income statement, and read as the title zone's
# lines they made the statement a contents page and a business overview. A column of at least
# `_NAV_COLUMN_MIN` short lines, no figure in or beside any of them, one left edge and one type
# size, evenly stacked, one of them a section name, is navigation wherever it stands.
_NAV_COLUMN_MIN = 4
_NAV_COLUMN_X_TOL = 2.0


def _labels_a_figure(line: dict, lines: list[dict], tol: float = 1.5) -> bool:
    """Whether a figure stands to the RIGHT of this line on its baseline — the line is a row's
    caption. A figure to its left is the table the margin column is printed beside."""
    y, x1 = float(line.get("y", 0.0)), float(line.get("x1", 0.0))
    return any(other is not line and abs(float(other.get("y", 0.0)) - y) <= tol
               and float(other.get("x0", 0.0)) >= x1 and _AMOUNT_LINE.search(other.get("text") or "")
               for other in lines)


def _navigation_column(lines: list[dict]) -> set[int]:
    if not lines or "x0" not in lines[0]:
        return set()
    short = [l for l in lines
             if len((l.get("text") or "").strip()) <= _NAV_TAB_CHARS
             and not re.search(r"\d", l.get("text") or "") and l.get("size")]
    out: set[int] = set()
    seen: set[int] = set()
    for line in short:
        if id(line) in seen or not (_REPORT_SECTION.search(line["text"])
                                    or _BACKMATTER.search(line["text"])
                                    or _LATE_BACKMATTER.search(line["text"])
                                    or _CONTENTS_HEADING.search(line["text"])):
            continue
        size = float(line["size"])
        col = sorted((l for l in short
                      if abs(float(l["x0"]) - float(line["x0"])) <= _NAV_COLUMN_X_TOL
                      and abs(float(l["size"]) - size) <= 0.5),
                     key=lambda l: float(l.get("y", 0.0)))
        seen.update(id(l) for l in col)
        # the stretch of the column that holds `line`, each entry within 3.5 sizes of the last
        k = col.index(line)
        lo = hi = k
        while lo > 0 and float(col[lo]["y"]) - float(col[lo - 1]["y"]) <= 3.5 * size:
            lo -= 1
        while hi + 1 < len(col) and float(col[hi + 1]["y"]) - float(col[hi]["y"]) <= 3.5 * size:
            hi += 1
        run = col[lo:hi + 1]
        if len(run) < _NAV_COLUMN_MIN or any(_labels_a_figure(l, lines) for l in run):
            continue
        if any(_resolve_statement([dict(l)])[0] for l in run):
            continue                         # a statement's own title is never a tab
        out.update(id(l) for l in run)
    return out


def _without_navigation(lines: list[dict], width: float, height: float,
                        boxes: list[tuple[float, float, float, float]]) -> list[dict]:
    """The page's lines without its navigation, found in ONE pass.

    Two readers find navigation: the page's own tab strip and tab column (`_navigation_strip`)
    and the lines printed at the same place on many pages (`pdf_extract.navigation_template`,
    given here as page-relative `boxes`). The strip is looked for on the page's FULL lines, and
    both sets are then dropped together. With the repeated lines taken out first, a strip's one
    remaining tab ("Strategic Report", AstraZeneca 2025 sheet 126) no longer made a strip, read as
    a running header naming a management report (`_REPORT_SECTION`), and every statement page of
    the filing became narrative (gb 16 faces -> 0, be 6 -> 0)."""
    if not width or not height:
        return lines
    strip = _navigation_strip(lines)
    return [l for l in lines if id(l) not in strip and ("x0" not in l or not any(
        abs(l["x0"] / width - b[0]) < 1e-6 and abs(l["y"] / height - b[1]) < 1e-6
        for b in boxes))]


# The notes section opens at note 1 even when a filing omits the banner.
_NOTE_ONE = re.compile(r"(?m)^\s*(?:note\s*)?1[.)、]?\s+[A-Za-z一-鿿]{2,}")
# A numbered note heading, e.g. "14. Cash and cash equivalents" / "14 现金及现金等价物". Not a
# period caption: "52 weeks ended" heads every column of Ahold Delhaize's statements (sheets
# 211-215, 280-281), and read as a note heading above the parent's "Income statement" it made the
# title a caption inside a note (`_under_a_note_heading`) and the page notes.
_NUMBERED_HEADING = re.compile(
    r"(?m)^\s*(?:note\s*)?\d{1,2}[.)、]?\s+(?!(?:weeks?|months?)\b)[A-Za-z一-鿿]{2,}")
# A NUMBERED NOTE HEADING IN THE CJK FORM — "10、存货", "78、现金流量表项目", "20、投资性房地产".
#
# WHY IT IS A SEPARATE PATTERN AND NOT AN ARM OF `_NUMBERED_HEADING`. That one requires WHITESPACE
# after the number, and CJK typesetting puts none after an ideographic comma, so no numbered note
# heading in a PRC CAS filing matches it — `PageFeat.note_heading` was False on every one of them,
# costing the emission both halves of its note evidence (+2.5 for NOTES, -3.0 against FACE). What
# remained was the numeric-density point, FACE +1.0 against NOTES +0.5, so FACE won each page by
# 0.5; and with `(_FACE, _FACE)` free and `(_NOTES, _FACE)` at 3.0 the decode had no reason to
# leave. Measured on a 287-page Shenzhen filing: 119 of 287 pages came out FACE, including a
# 93-page unbroken run through the notes, every page of it at 0.45-0.53 confidence because no title
# matched on any of them. A face page never becomes a note, so those disclosures were unreachable.
#
# RELAXING THE LATIN ARM INSTEAD IS WHAT MUST NOT BE DONE, and it was measured too. `_features`
# sets `note_heading` from a `.search()` over the WHOLE page text, so anything that pattern gains it
# gains on every page of every filing: "1 January 2024", "31 December 2024" and every
# three-digit-then-word line on an untitled STATEMENT page would read as a note heading. Swept, that
# moved 7,419 of 14,018 figures across seven filings and took turnover on one from 408,721,552 to
# 820,695,961.
#
# SO THIS ONE IS POSITION-BOUNDED, and that is the whole safety of it: it is asked only of the
# page's opening lines, through `_opens_with_zh_note_heading`, never of the page's body. A
# statement's face page opens with its title and its column headings; "10、存货" at the top of a
# page is a note heading and nothing else. The Latin behaviour is unchanged, byte for byte.
_ZH_NUMBERED_HEADING = re.compile(r"^\s*(?:note\s*)?\d{1,3}[.、)]\s*[一-鿿]{2,}")

# A page's repeating running header, skipped so a title is read from the page's own heading.
_RUNNING_HEADER = re.compile(r"annual report|interim report|年報|年度報告|中期報告", re.I)
_NUM_TOKEN = re.compile(r"\(?-?[\d,]+\.?\d*\)?")
# A line carrying a printed AMOUNT — a figure with thousands separators, or one set to two
# decimals. Deliberately not "a line containing a number": every page prints its own folio
# ("154 / 256"), its report year and its period captions, and none of those is a statement line.
# What this decides is whether a statement is still running ABOVE a title printed part-way down a
# page, which is a question about content and not about how far down the title sits — see
# ``PageFeat.amounts_above_title``.
# …AND THOUSANDS GROUPED WITH A SPACE, as Phoenix Beverages prints every figure ("207 446",
# "(757 040)"). Not seen, a row label beside such figures was no table row: its pension note (sheet
# 96, printed 190) "Liability in the statements of financial position 207 446 …" was read as a
# balance-sheet title part-way down the page, and both halves became balance-sheet faces.
# ...and with a NO-BREAK space, as UCB sets every figure of its statements ("1\u00a0558"): its
# balance sheet's title half-way down the comprehensive-income column (sheet 191) had no amount
# above it by this test, so it was not seen as a second statement on the page.
_AMOUNT_LINE = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d{2}(?!\d)"
                          r"|(?<![\d,.])\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?![\d,.])")
# A split title runs to two or three short lines; beyond that a "run" of heading-shaped lines is
# the title plus the top of the table.
_JOIN_MAX_LINES = 3
_JOIN_MAX_CHARS = 90

# A statement face never titles three different statements; a contents page does.
_MAX_DISTINCT_TITLES = 3
# Which of the resolved names the rest of the pipeline understands. `comprehensive_income` is folded
# into profit_and_loss for page.statement because ontology mapping scopes candidate concepts by this
# value and no template declares a separate OCI statement — a page tagged with a statement the
# template does not carry would reject every concept on it. The finer label is kept in evidence.
_STATEMENT_ALIAS = {"comprehensive_income": "profit_and_loss"}


# A line that ENDS on a figure of three or more digits that is not a year: an unformatted amount, as
# a statement in thousands prints one ("Revenue 500"). The committee minutes' meeting counts (7) and
# dates (2024 年04 月) are neither.
# …and not the end of a page RANGE: "100-103" on a contents page is a page number (Türk Telekom,
# sheet 1), and it kept that page a face.
_FIGURE_AT_END = re.compile(r"(?<![\d,.\-–])\(?-?\d{3,}\)?\s*$")
_YEAR_AT_END = re.compile(r"(?<!\d)(?:19|20)\d\d\s*$")


# A FIGURE GROUPED WITH DOTS, the continental style: "115.153.435" (Türk Telekom's every figure,
# sheets 2-9). Two dot groups or more, or one with a decimal comma after it ("1.093,45"): a single
# "1.093" may be a decimal, and is left to the tests above. Asked only by the no-amounts test — not
# knowing it, every Türk Telekom statement page but two was dropped as printing no amount.
_DOT_GROUPED = re.compile(r"(?<![\d,.])\d{1,3}(?:\.\d{3}){2,}(?:,\d+)?(?![\d.])"
                          r"|(?<![\d,.])\d{1,3}\.\d{3},\d{1,2}(?![\d.,])")


def _prints_a_figure(text: str) -> bool:
    return bool(_AMOUNT_LINE.search(text) or _DOT_GROUPED.search(text)
                or (_FIGURE_AT_END.search(text) and not _YEAR_AT_END.search(text)))


def _drop_runs_without_figures(pages: list, cache: list, log=None) -> int:
    """A run of FACE pages that prints no amount anywhere is not a statement. Returns pages dropped.

    A statement's title is followed by its figures, on its own page or on the next. 000685's
    corporate-governance pages print the audit committee's minutes in a narrow table, and one cell
    wraps 资产负债表 / 日期后事项 — so a line reads "资产负债表" exactly, the page was titled a balance
    sheet, and the two pages after it continued it. Not one of the three prints an amount; their
    "rows" were the committee's names, meeting counts and dates ('审计委员会' with a figure of 7),
    and every one was mapped to other current assets. The test is the whole RUN, never one page:
    Changjiang titles its balance sheet at the foot of page 127 and prints its figures overleaf.
    """
    dropped = 0
    i = 0
    while i < len(pages):
        if pages[i].kind is not PageKind.FACE:
            i += 1
            continue
        j = i
        while (j + 1 < len(pages) and pages[j + 1].kind is PageKind.FACE
               and pages[j + 1].index == pages[j].index + 1
               and (pages[j + 1].statement or None) == (pages[i].statement or None)
               and not (pages[j + 1].evidence or {}).get("matched_title")):
            j += 1
        # …WITH A STATEMENT OR WITHOUT ONE. A run that names no statement is not read, but it is
        # still a face on Page Scope and in the whole-PDF plan's statements-alone part: ICL's
        # image-only cover of its financial statements (sheet 337), Dangote's share-capital
        # history (sheet 234).
        if not any(
                _prints_a_figure(line["text"]) for k in range(i, j + 1) for line in cache[k][0]):
            for k in range(i, j + 1):
                page = pages[k]
                page.kind = PageKind.OTHER
                page.statement = None
                page.scope = None
                if isinstance(page.evidence, dict):
                    page.evidence["dropped_face"] = "no_amounts_in_run"
                dropped += 1
            if log is not None:
                log(f"classify:pages={pages[i].index}-{pages[j].index}:not_a_face(no_amounts)")
        i = j + 1
    return dropped


_ENDS_IN_A_FIGURE = re.compile(r"[\d)\]\-–—]\s*$")
_HAN_CHAR = re.compile(r"[\u3400-\u9fff]")


def _blank_or_prose(lines: list[dict], page_h: float) -> str | None:
    """``"blank"`` for a page that prints next to nothing and no amount, ``"prose"`` for one that
    is running text, else None. The folio is not counted."""
    texts = [line["text"].strip() for line in lines
             if line["text"].strip() and _folio_line(line, page_h) is None]
    amounts = [t for t in texts if _AMOUNT_LINE.search(t) or _DOT_GROUPED.search(t)]
    if (len(texts) <= 12 and sum(len(t) for t in texts) < 300 and not amounts
            and sum(1 for t in texts if _prints_a_figure(t)) <= 1):
        return "blank"
    # A ROW ends in its figure ("Trade receivables 12,345 11,234", or the figure alone); a sentence
    # may carry one inside it ("… for S$1.93 billion in May 2025.") and is still prose.
    rows = [t for t in texts if _prints_a_figure(t) and _ENDS_IN_A_FIGURE.search(t)]
    if not texts or len(rows) > 0.05 * len(texts):
        return None
    long = sum(1 for t in texts if not _ENDS_IN_A_FIGURE.search(t)
               and (len(t) >= 30 or len(_HAN_CHAR.findall(t)) >= 20))
    return "prose" if long >= 0.5 * len(texts) else None


def _running_text_share(lines: list[dict]) -> float:
    """The share of a page's characters printed in lines of running text — a line as long as a
    paragraph's (25 Han characters, or 80 others) that does not end in a figure. A table's cells
    and captions are short; the notes' first page ("三、公司基本情况 … 本公司于2004 年5 月27 日在
    上海市成立", 688008 sheet 164) is paragraphs, though it prints a date or a capital figure."""
    total = long = 0
    for line in lines:
        t = (line.get("text") or "").strip()
        total += len(t)
        if (len(_HAN_CHAR.findall(t)) >= 25 or len(t) >= 80) and not _ENDS_IN_A_FIGURE.search(t):
            long += len(t)
    return long / total if total else 0.0


def _a_run_ends_where_its_figures_end(pages: list, cache: list, spreads: dict | None = None,
                                      log=None, notes_from: int | None = None) -> int:
    """The pages a FACE run carries past its last figures are not the statement's. Returns how many.

    An untitled page after a statement inherits it (the per-page loop's `current`), and that is
    right for its continuation sheets. It is wrong for what a filing prints after the statement:
    a page left blank, the back cover (Astra sheet 569, whose telephone number "5084 3888" was read
    as parent financing cash flows), the accounting-policy prose that opens the parent's notes
    (AstraZeneca 200-201), the "general information" note (Repsol 18), the footnotes printed under
    a repeated title (Singtel 153-154). A continuation prints figures; these print none, or only
    running text. Read from the end of the run backwards, so a run is cut only at its tail: a
    titled page without figures whose figures are overleaf (Changjiang 127) keeps them, and a
    page that prints its title is never blank. A blank page becomes other; a prose page the notes
    when the notes follow it, other when they do not — or when it is printed before the first page
    of the notes the face pages name (`_notes_end_where_their_page_range_ends`)."""
    spreads = spreads or {}
    cut = 0
    i, n = 0, len(pages)
    while i < n:
        if pages[i].kind is not PageKind.FACE:
            i += 1
            continue
        j = i
        while (j + 1 < n and pages[j + 1].kind is PageKind.FACE
               and pages[j + 1].index == pages[j].index + 1
               and (pages[j + 1].statement or None) == (pages[i].statement or None)):
            j += 1
        k = j
        while k > i and pages[k].index not in spreads:
            how = _blank_or_prose(*cache[k])
            if how is None:
                break
            page = pages[k]
            # A PAGE THAT PRINTS THE STATEMENT'S OWN TITLE IS ITS PAGE, however little is on it: a
            # "Balance Sheet (continued)" page with one row "Sundry widgets held pending resale 560"
            # is that statement's last page, not a blank one. A blank page, a back cover and the
            # prose after a statement print no title. (Prose under a repeated title is still cut:
            # Singtel's footnotes, sheets 153-154, print the cash flow's title over them.)
            if how == "blank" and isinstance(page.evidence, dict) \
                    and page.evidence.get("matched_title"):
                break
            follows = pages[k + 1] if k + 1 < n else None
            notes_next = (follows is not None and follows.kind is PageKind.NOTES
                          and follows.index == page.index + 1)
            before_range = notes_from is not None and page.index < notes_from
            page.kind = (PageKind.NOTES if how == "prose" and notes_next and not before_range
                         else PageKind.OTHER)
            page.statement = None
            page.scope = None
            page.scope_columns = []
            if isinstance(page.evidence, dict):
                page.evidence["ended_face"] = how
                page.evidence.pop("scope_reason", None)
            cut += 1
            if log is not None:
                log(f"classify:page={page.index}:face_run_ended({how}->{page.kind.value})")
            k -= 1
        i = j + 1
    return cut


@dataclass
class PageFeat:
    """One page's local evidence, before the decode weighs it against its neighbours."""

    index: int = 0
    title_lines: list[str] = field(default_factory=list)
    statement: str | None = None
    oci_combined: bool = False
    title_ambig: bool = False
    matched_title: str | None = None
    matched_title_y: float | None = None
    # Whether a statement is still RUNNING above this page's title: an amount is printed above it.
    # The evidence that a page carries the tail of one statement and the head of the next, which
    # is what lets `pdf_extract` read the two halves as the statements they belong to.
    amounts_above_title: bool = False
    # A SECOND exact title printed BELOW the first one, with a statement's figures between them —
    # the page ends in a different statement (or a different entity's statement) from the one it
    # opened with. See `_closing_statement`.
    closing_statement: str | None = None
    closing_title: str | None = None
    closing_title_y: float | None = None
    unmapped: list[str] = field(default_factory=list)
    strong_title: bool = False
    narrative: bool = False
    notes_banner: bool = False
    note_heading: bool = False
    note_one: bool = False
    backmatter: bool = False
    numeric_density: float = 0.0
    # A contents page: headed so, or naming three statements or more (`_features`).
    contents: bool = False
    # A contents page of a set of statements: two rows or more naming a statement beside a page
    # number, no amount (`_a_statements_contents_page`); or a list of page references.
    statement_contents: bool = False
    # The page's printed folio as a number, when it prints one (`_printed_folio`).
    folio: int | None = None
    # The title zone's first lines as running-header keys, digits folded (`_header_key`).
    header_keys: tuple = ()
    # The page's body lines (folio left out) as keys, and which of them are long (`_bare_pages`).
    body_keys: tuple = ()
    long_body_keys: tuple = ()
    # A section that follows the notes names itself here (`_LATE_BACKMATTER`, `_AFTER_THE_NOTES`).
    late_backmatter: bool = False
    # The notes' running header is printed on this page (`_NOTES_HEADER`).
    notes_header: bool = False
    # Whether the notes' banner is printed above a later section's heading on a page that prints
    # both (`_late_backmatter_ends_the_notes`).
    banner_first: bool = True
    # The numbers of the note headings printed on this page, in reading order (`_note_numbers`).
    note_numbers: list[int] = field(default_factory=list)
    # The appendix this page is headed by ("appendix i", "attachment 1"), and the appendices its
    # text refers to (`_appendix_heading`, `_appendices_cited`).
    appendix: str | None = None
    cites: list[str] = field(default_factory=list)
    # A page that prints next to nothing: a blank page, a back cover (`_blank_or_prose`).
    blank: bool = False
    scope: str | None = None
    scope_columns: list[str] = field(default_factory=list)
    # Which rule of `_scope_of` gave ``scope`` ("title", "band", "heading", "entity_head",
    # "title_block", "header", "footer"), None when none did.
    scope_rule: str | None = None
    # "L" / "R" for a half of a 2-up spread sheet (`_spread_units`), "" for a whole page — so a
    # log line names the sheet AND the half, not a position in the list of printed pages.
    side: str = ""


def _unit_label(f) -> str:
    """How the log names a printed page: its sheet's 0-based index, plus L / R on a spread sheet.

    Positions in the list of printed pages are not page numbers once a spread is split: on Vivo
    Energy Mauritius "notes_before_face=[2..54]" were half-pages 2-54, sheets 2-31, and
    "first_face=59" was sheet 34's left half; both halves of a sheet logged one "page=34"."""
    return f"{getattr(f, 'index', '?')}{getattr(f, 'side', '') or ''}"


def _unit_labels(path: list, feats: list | None) -> list[str]:
    """`_unit_label` of every entry of `path`, or its position where no features are given."""
    if feats and len(feats) == len(path):
        return [_unit_label(f) for f in feats]
    return [str(i) for i in range(len(path))]


def _looks_like_heading(line: str) -> bool:
    """A statement title is a short heading line, not a sentence. Auditor prose such as "We audited
    the statement of profit or loss …" mentions face phrases but is long and ends like a sentence."""
    s = line.strip()
    if not s or len(s) > 110:
        return False
    if s.endswith((".", ";", ":", ",", "。", "，", "、", "；", "：")):
        return False
    # At most ONE figure. A title may carry a year; a data row carries a caption and its amounts
    # ("Revenue   Note 5   45,230"), and those rows were being joined onto the title above them —
    # the classification stayed right but `matched_title` came out as the title plus half the table,
    # which is the evidence a reader checks and the text scope resolution reads.
    if len(_NUM_TOKEN.findall(s)) > 1:
        return False
    return sum(ch.isdigit() for ch in s) <= 8


def _title_zone(lines: list[dict], limit: int = 8) -> list[dict]:
    """The page's heading lines: the first few non-empty ones, minus the leading page number and the
    repeating running header, which sit above a real title."""
    out: list[dict] = []
    for line in lines:
        s = line["text"].strip()
        if not s or re.fullmatch(r"\d{1,4}", s) or _RUNNING_HEADER.search(s):
            continue
        out.append(line)
        if len(out) >= limit:
            break
    return out


def _title_candidates(lines: list[dict], *, every_start: bool = False) -> list[dict]:
    """Heading-like lines, plus joins of consecutive heading-like lines so a title split across two
    lines ("CONSOLIDATED STATEMENT OF" / "CASH FLOWS") is matched as one.

    ``every_start`` also joins from each later line of a run — see `joined_from_every_line`. Asked
    for only where the ordinary candidates named no statement (`_features`), so a page whose title
    was read keeps the title it had."""
    cands = [dict(c) for c in lines if _looks_like_heading(c["text"])]

    def joined(run: list[dict]) -> None:
        """Join a run, but only as far as a TITLE plausibly runs.

        A genuinely split title is short ("CONSOLIDATED STATEMENT OF" / "CASH FLOWS"). Joining a
        whole run unbounded swept the first data rows onto the end of the title, because a row
        carrying one figure is heading-shaped by every other measure — so the cap is on the join,
        not on the line.
        """
        if len(run) < 2:
            return
        text = run[0]["text"]
        for nxt in run[1:_JOIN_MAX_LINES]:
            candidate = f"{text} {nxt['text']}"
            if len(candidate) > _JOIN_MAX_CHARS:
                break
            text = candidate
        if text != run[0]["text"]:
            cands.append({**run[0], "text": text})

    def joined_from_every_line(run: list[dict]) -> None:
        """A title split over lines may START part-way down a run of heading-shaped lines.

        Lux Island Resorts 2025 heads every statement under its issuer line, on three lines:
        "LUX ISLAND RESORTS LTD AND ITS SUBSIDIARIES" / "CONSOLIDATED AND SEPARATE STATEMENTS" /
        "OF FINANCIAL POSITION" (sheets 62-64). Joined only from the run's first line, the join
        reached the 90-character cap at "… SUBSIDIARIES CONSOLIDATED AND SEPARATE STATEMENTS" and
        no candidate held "STATEMENTS OF FINANCIAL POSITION": the balance sheet (p122), the profit
        or loss (p123), the comprehensive income (p124) and the cash flow (p127) were no faces.
        Each join is still capped (`joined`). Only when asked (``every_start``): a join that starts
        on a heading line ABOVE the title (a navigation tab, the issuer's name) is topmost and would
        displace a title the page's ordinary candidates already read."""
        for start in range(len(run) - 1 if every_start else min(1, len(run) - 1)):
            joined(run[start:])

    run: list[dict] = []
    for line in lines:
        if _looks_like_heading(line["text"]):
            run.append(line)
        else:
            joined_from_every_line(run)
            run = []
    joined_from_every_line(run)
    return cands


# A STATEMENT TITLE PRINTED WITH ITS DATE ON THE SAME LINE, which an Indian annual report does as a
# matter of course: "Standalone Balance Sheet as at 31 March 2025", "Statement of Profit and Loss for
# the year ended 31st March, 2025", "Balance Sheet as at March 31, 2025". The date gives the line two
# numbers, so `_looks_like_heading` refuses it and the page was never a face. What follows the title
# is a date phrase and nothing else, so the line is offered again WITHOUT it — the title and only the
# title, still subject to every test a title is. The text a candidate came from is kept, because
# the title's position on the page is found by that text.
#
# OFFERED ON EVERY FILING, and it was an Indian filing's only (`services.regime`). An IFRS filing
# prints its titles the same way: Vivo Energy Mauritius' annual report 2025 heads all four
# statements "STATEMENT OF PROFIT OR LOSS FOR THE YEAR ENDED 31 DECEMBER 2025", "STATEMENT OF
# FINANCIAL POSITION AS AT 31 DECEMBER 2025" and so on, and with the cut kept to India the filing
# had no statement page at all: 0 face pages, 77 rows all read from the notes, 49 of 49 checks
# skipped. Measured on the 19 HKEX and mainland test filings (the five references among them): no
# page verdict, title or figure moves with the cut on — no title there carries its date — so only a
# filing that does print one moves.
_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
          r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
# THE YEAR IS OPTIONAL, and further years may follow. A 20-F titles its income statement "for the
# Year Ended December 31" (ICL, sheet 343: 'Statements of Income' was 0.31 of that line, under the
# 0.35 floor), Repsol "for the years ending December 31, 2025 and 2024" and "at December 31, 2025
# and 2024", Moutai "as of December 31, 2025", Nornickel "for the years ended 31 december 2025, 2024
# and 2023". Only a date phrase is cut, so what is left is still tested as a title.
_TITLE_DATE = (rf"(?:\d{{1,2}}(?:st|nd|rd|th)?[\s.,\-/]*{_MONTH}(?:[\s.,\-/]*\d{{4}})?"
               rf"|{_MONTH}[\s.]+\d{{1,2}}(?:st|nd|rd|th)?(?:[\s.,]*\d{{4}})?"
               r"|\d{1,2}[./-]\d{1,2}[./-]\d{2,4})")
_TITLE_MORE_DATES = rf"(?:\s*(?:,|and|&)\s*(?:{_TITLE_DATE}|\d{{4}}))*"
_TITLE_DATE_TAIL = re.compile(
    r"^(?P<title>.+?)[\s,]+(?:as\s+(?:at|on|of)|for\s+the\s+(?:financial\s+)?(?:years?|periods?"
    r"|quarters?|half[\s-]?years?|(?:\d{1,2}|fifty[\s-]two|fifty[\s-]three)\s+weeks)"
    r"\s+(?:ended|ending)|(?:years?|periods?)\s+(?:ended|ending)|ended|ending|at|on)\s+"
    + _TITLE_DATE + _TITLE_MORE_DATES + r"\s*\.?\s*$", re.IGNORECASE)


def _without_date_tail(text: str) -> str | None:
    """The title part of a heading line that ends in its own date phrase, or None."""
    m = _TITLE_DATE_TAIL.match((text or "").strip())
    if not m:
        return None
    title = m.group("title").strip(" ,-–—:")
    return title if title and _looks_like_heading(title) else None


# A STATEMENT'S LATER PAGE SAYS IT CONTINUES, after its date: "Consolidated statement of changes in
# equity for the year ended December 31, 2025 (continued)" (Moutai, sheets 91 and 95, the 2024
# blocks). The date tail is cut only where it ends the line, so the marker after it kept the line
# from being a title and the page was read as notes. The marker is cut first, then the date.
_CONTINUED_TAIL = re.compile(
    r"[\s,]*[(（\[]?\s*(?:continued|cont[’'`]?d|contd)\.?\s*[)）\]]?\s*$|\s*[（(]\s*[续續]\s*[)）]\s*$",
    re.I)


def _without_continued(text: str) -> str:
    """The line without a trailing "(continued)" / "(cont'd)" / "（续）" marker."""
    return _CONTINUED_TAIL.sub("", text or "").strip()


def _dated_title_candidates(lines: list[dict]) -> list[dict]:
    """The lines of `lines` that are a title followed by its date, offered as the title alone —
    and a title followed by a continued marker, with or without a date before it."""
    out = []
    for line in lines:
        text = line["text"].strip()
        if len(text) > 160 or text.endswith((";", ",")):
            continue
        bare = _without_continued(text)
        title = _without_date_tail(bare) or (
            bare if bare != text and _looks_like_heading(bare) else None)
        if title:
            out.append({**line, "text": title, "printed_as": text})
    return out


def _on_a_figure_row(line: dict, lines: list[dict], tol: float = 1.5) -> bool:
    """Whether a line is the LABEL of a table row: another line on the same baseline carries a figure.

    A statement title printed part-way down a page stands on a row of its own. A notes table's row
    label that names a statement does not: f1 page 12 is the borrowings, lease and deferred-tax
    notes, and its row "Charged to the Statement of Profit and Loss | 98.55 | 76.30" in the
    deferred-tax movement resolved as a profit-and-loss title, so the page became a P&L face (and
    its numbered note headings, suppressed by the strong title, counted for nothing).
    """
    y = float(line.get("y", 0.0))
    return any(other is not line and abs(float(other.get("y", 0.0)) - y) <= tol
               and _AMOUNT_LINE.search(other.get("text") or "")
               for other in lines)


# A LINE OF PROSE THAT HAPPENS TO NAME A STATEMENT. A policy note set in narrow columns breaks its
# sentences into short lines, and a fragment such as "in the Consolidated Statement of Profit and
# Loss" or "Consolidated Statement of Profit and Loss and" is heading-shaped by every other test. Read
# below the title zone, those made Asian Paints' accounting-policy pages (PDF pp237-240) profit and
# loss faces, and their useful-life table ("Factory Buildings 30 60") was sent as statement rows. A
# title does not begin in lower case, does not end on a function word, and does not cite a standard
# ("Ind AS 7 - Statement of Cash Flows"). Asked only of mid-page and closing titles: the title zone is
# where a page prints its own heading, and its tests are unchanged.
_DANGLING_WORD = re.compile(r"\b(?:and|of|at|to|in|the|or|for|on|by|with|from|under)\s*$")
_STANDARD_CITED = re.compile(r"\b(?:Ind\s*AS|IAS|IFRS|HKAS|HKFRS)\s*\d", re.I)


_SENTENCE_BREAK = re.compile(r"[a-z]\.\s+[A-Z][a-z]")
# "Note 18 : Income Taxes (Contd.)" — a note's own heading, in the explicit "Note <n>" form.
_NOTE_N_HEADING = re.compile(r"^\s*note\s+\d{1,3}[A-Z]?\s*[:.\-–—]", re.I)
# …AND A NOTE'S HEADING IN THE OTHER HOUSE STYLES, as a continuation page prints it above the
# captions of its tables: "36 Deed of Cross Guarantee continued" (BHP, sheet 187, over the Closed
# Group's "Consolidated Balance Sheet"), "24. JOINT VENTURES (Cont'd)" (Singtel, idx 202-203, over
# the joint ventures' "Statement of comprehensive income"), "36. Corporate income tax (continued)"
# (Vinhomes, over a deferred-tax column heading "Consolidated balance sheet"). A numbered heading
# that SAYS it continues is a note's, never a statement's: a statement's continuation page
# repeats its own title, not a number.
_NOTE_CONTINUED = re.compile(
    r"^\s*(?:note\s+)?\d{1,3}(?:\.\d{1,2})*[.)]?\s+[A-Za-z].{0,90}?[\s(\[]*"
    r"(?:continued|cont[’'`]?d|contd)\.?\s*[)\]]?\s*$", re.I)


# …but a CHAPTER of the report numbered the same way is not a note: BHP heads its statement pages
# "1 Consolidated Financial Statements continued" over "1.4 Consolidated Cash Flow Statement"
# (sheet 133). A continued heading naming the financial statements, and not their notes, is the
# statements' own chapter.
_STATEMENTS_CHAPTER = re.compile(r"^(?!.*\bnotes?\b).*\bfinancial\s+statements?\b", re.I)


def _note_heading_line(text: str) -> bool:
    """A note's own heading in any of the forms above: "Note 18 :", "36 … continued"."""
    return bool(_NOTE_N_HEADING.match(text)
                or (_NOTE_CONTINUED.match(text) and not _STATEMENTS_CHAPTER.search(text)))


def _prose_fragment(text: str) -> bool:
    """Whether a heading-shaped line is a piece of a sentence rather than a title."""
    s = (text or "").strip()
    return bool(s) and (s[0].islower() or bool(_DANGLING_WORD.search(s))
                        or bool(_STANDARD_CITED.search(s)) or bool(_SENTENCE_BREAK.search(s)))


def _under_a_note_heading(zone: list[dict], title: str | None, printed_as: dict) -> bool:
    """Whether the title zone prints a "Note <n> :" heading ABOVE the matched title — the title is
    then a caption inside that note. A note whose own heading IS the title is not this case."""
    if not title:
        return False
    located = printed_as.get(title, title)
    rows = {round(float(line.get("y", 0.0)), 1): text for line in zone
            for y, text in _rows_of([l for l in zone
                                     if abs(float(l.get("y", 0.0)) - float(line.get("y", 0.0)))
                                     <= 1.5])}
    for line in zone:
        text = line["text"].strip()
        if text == located or located.startswith(text) or text.startswith(located):
            return False
        row = rows.get(round(float(line.get("y", 0.0)), 1), "").strip()
        if _note_heading_line(text) or _note_heading_line(row):
            return True
        # …OR A NOTE'S NUMBERED HEADING IN ANY FORM above the title: Nestlé's parent notes open
        # "1. Accounting policies" over the policy paragraph "Income statement" (sheet 124). The
        # report's numbered chapter of the statements ("1 Consolidated Financial Statements
        # continued", BHP) is not a note's, and a date ("31 December 2025") is no numbered heading.
        # The notes' banner is not asked: a mainland filing prints 财务附注中报表的单位为：元 ("the
        # unit of the statements in the notes is the yuan") over its first statement's title.
        # A HEADING, and not the page's running header: "12 Integrated Report 2025" is a folio and
        # the report's name, "31 Desember 2025" and "31 de diciembre de 2025" a date in another
        # language — each prints two numbers, which a note's heading does not
        # (`_looks_like_heading`).
        if (_NUMBERED_HEADING.match(text) and not _STATEMENTS_CHAPTER.search(text)
                and not re.match(rf"^\s*\d{{1,2}}\s+{_MONTH}\b", text, re.I)
                and _looks_like_heading(text) and not _RUNNING_HEADER.search(text)
                and not _statement_names([{"text": text}])):
            return True
    return False


def _mid_page_statement(lines: list[dict], title_zone: list[dict], *, dated_titles: bool = True
                        ) -> tuple[str | None, bool, str | None, bool]:
    """Find an exact statement title that starts below a completed table on the same page.

    "EXACT" IS ENFORCED HERE AND WAS ONLY STATED. This path considers every heading-shaped line
    ANYWHERE below the title zone, which is far more text than the title zone offers, so the
    coverage floor that keeps a sentence from being read as a title has to be higher here than the
    0.35 `_TITLE_COVERAGE` calibrated for a printed title band.

    MEASURED: Asian Paints' page 42 is value-creation narrative whose line "Strong balance sheet
    supporting" gave "balance sheet" 13 of 30 characters — 0.43, comfortably over 0.35 — so the
    page resolved a balance-sheet title and latched a face in the middle of the front matter. At
    `_MID_PAGE_TITLE_COVERAGE` it does not, while a real mid-page title ("STATEMENT OF PROFIT AND
    LOSS" below a finished balance sheet, which is the case this function exists for) covers
    essentially all of its line.
    """
    zone_ids = {id(line) for line in title_zone}
    candidates = [dict(line) for line in lines if id(line) not in zone_ids
                  and _looks_like_heading(line["text"]) and not _on_a_figure_row(line, lines)
                  and not _prose_fragment(line["text"]) and not _a_column_heading(line, lines)]
    if dated_titles:
        candidates += _dated_title_candidates([line for line in lines if id(line) not in zone_ids
                                               and not _on_a_figure_row(line, lines)
                                               and not _prose_fragment(line["text"])
                                               and not _a_column_heading(line, lines)])
    return _resolve_statement(candidates, coverage=_MID_PAGE_TITLE_COVERAGE)


def _a_column_heading(line: dict, lines: list[dict], tol: float = 1.5) -> bool:
    """Whether a line part-way down a page is a COLUMN HEADING of a table rather than a title.

    A statement's title stands on a row of its own and its own column headings come under it. A
    table's heading cell that names a statement does neither: the SEC schedules of ICTSI head a
    column "Amount Shown in the Balance Sheet" (sheet 172, a cell in a row of six) or "… in Related
    Balance Sheet" (sheets 177 and 180, the last line of a cell under a row of two), and BHP's
    lease note prints "Income statement" as a row heading under its "2026 2025 2024 / US$M"
    headings (sheet 168). So a line is a column heading when three other cells share its row, or
    when the row just above it holds two cells or more and no amount — the heading band it ends —
    and the row just below it already prints figures. A mainland title under the signatures of
    the statement before it (公司负责人 / 主管会计工作负责人 / 会计机构负责人, Hubei Energy sheet
    109) is followed by its own unit line and column headings, and stays a title. A line printed
    sideways is not asked: its height on the page is not a row (HCLTech's equity statement, sheet
    376, is titled up the left edge beside its column headings)."""
    if int(line.get("rot") or 0) not in (0, 360):
        return False
    y = float(line.get("y", 0.0))

    def row_at(at: float) -> list[dict]:
        return [o for o in lines if abs(float(o.get("y", 0.0)) - at) <= tol
                and (o.get("text") or "").strip()]

    if len(row_at(y)) - 1 >= 3:
        return True
    texts = [o for o in lines if (o.get("text") or "").strip()]
    above = [float(o.get("y", 0.0)) for o in texts if float(o.get("y", 0.0)) < y - tol]
    below = [float(o.get("y", 0.0)) for o in texts if float(o.get("y", 0.0)) > y + tol]
    if not above or not below:
        return False
    band, nxt = row_at(max(above)), row_at(min(below))
    # A TITLE THAT ENDS THE STATEMENT BEFORE IT on the same page follows that statement's last row,
    # which may print figures `_AMOUNT_LINE` does not see — the earnings per share ("Basic earnings
    # per share (cents) | 45.2 | 41.0") — and is set larger than the rows under it. Both together
    # make it a title: a heading band prints no figure (Sasol's joint-venture note sets its
    # "Statement of financial position" larger under "for the year ended 30 June | Rm | Rm", sheet
    # 76), and a row heading in a note's table is set in the table's size (BHP's lease note heads
    # its "Cash flow statement" rows under "Interest on lease liabilities | 194 | 169 | 181",
    # sheet 168).
    size = float(line.get("size") or 0.0)
    larger = bool(size) and all(size > float(o.get("size") or size) + 0.5 for o in nxt)
    if larger and any(_a_figure_cell(o["text"]) for o in band):
        return False
    return (len(band) >= 2 and y - max(above) <= 3.0 * max(size, 6.0)
            and not any(_AMOUNT_LINE.search(o["text"]) for o in band)
            and any(_prints_a_figure(o["text"]) for o in nxt))


_FIGURE_CELL = re.compile(r"\(?[-–]?\d+(?:[.,]\d+)*\)?%?")


def _a_figure_cell(text: str) -> bool:
    """Whether a cell prints figures and nothing else, a year apart: "45.2", "(12) 7"."""
    tokens = (text or "").split()
    return bool(tokens) and all(_FIGURE_CELL.fullmatch(t) for t in tokens) and not all(
        re.fullmatch(r"(?:19|20)\d\d", t) for t in tokens)


def _closing_statement(lines: list[dict], title_zone: list[dict], title_y: float | None, *,
                       dated_titles: bool = True
                       ) -> tuple[str | None, str | None, float | None]:
    """The LAST exact statement title printed below this page's own title, as
    ``(statement, title, y)`` — only when a statement's figures are printed between the two.

    WHY THE PAGE'S FIRST TITLE IS NOT ENOUGH. A mainland filing prints its statements in numbered
    pairs and a short pair fits on one page: 河钢股份 000709 page 88 opens with 5、合并现金流量表 and
    prints 6、母公司现金流量表 at y=0.77, with the parent company's statement running on to the top of
    page 89. The mid-page title was only ever looked for when the TOP of the page named nothing, so
    page 88 recorded the Group's title alone, the run the next page continues was taken to be the
    Group's, and page 89's company rows above 7、合并所有者权益变动表 were filed CONSOLIDATED — the
    published consolidated operating cash flow was 13,718,703,924.02, the Group's printed
    9,678,206,759.05 plus the company's 4,040,497,164.97, and the same for investing, financing and
    closing cash in both years.

    The rows ON the page are not this function's concern — `row_reconstruct` already switches the
    basis at a mainland statement title part-way down a page (`_title_entity_basis`). What it decides
    is what the page hands ON: the statement, and the entity, that is still running when it ends.

    The same strict floor `_mid_page_statement` applies, because this reads the same region of the
    page; and a title with no figures between it and the page's own title is not a second statement
    but the first one's title printed twice.

    A CLOSING TITLE PRINTED WITH ITS DATE is offered without it, as the page's own title is
    (`_dated_title_candidates`). Vivo Energy Mauritius prints its statement of comprehensive income
    under the statement of profit or loss on printed page 66 — "STATEMENT OF COMPREHENSIVE INCOME
    FOR THE YEAR ENDED 31 DECEMBER 2025" at y=0.58 — and opens it by restating "Profit for the year
    529,539 / 516,510". Unseen, the second statement was the first one's tail, the restatement was a
    second bottom line on the same page, and the published profit was 1,059,078 / 1,033,020.
    """
    if title_y is None:
        return None, None, None
    zone_ids = {id(line) for line in title_zone}
    region = [line for line in lines if id(line) not in zone_ids
              and float(line.get("y", 0.0)) > title_y
              and not _on_a_figure_row(line, lines) and not _prose_fragment(line["text"])]
    below = [line for line in region if _looks_like_heading(line["text"])]
    if dated_titles:
        below += _dated_title_candidates(region)
    for cand in sorted(below, key=lambda line: float(line.get("y", 0.0)), reverse=True):
        name, _combined, title, _ambig = _resolve_statement([dict(cand)],
                                                            coverage=_MID_PAGE_TITLE_COVERAGE)
        if not name:
            continue
        y = float(cand.get("y", 0.0))
        if any(title_y < float(line.get("y", 0.0)) < y and _AMOUNT_LINE.search(line["text"])
               for line in lines):
            return name, title, y
        return None, None, None
    return None, None, None


def _title_scope(title: str | None) -> str | None:
    """The entity a statement TITLE names on its own — the title half of `_scope_of`, with neither
    the column-header band nor the past-the-notes inference."""
    if not title:
        return None
    if _SCOPE_CONSOL.search(title) or _ZH_CONSOL_AMBIG.search(title):
        return "consolidated"
    if _SCOPE_COMPANY.search(title):
        return "company"
    return None


# THE FLAG A FACE PAGE CARRIES (on ``classification_evidence``, beside ``user_override``) when its
# title names one entity and the column-header band names both. The band wins in `_scope_of` — it
# is the HKEX Group | Company layout — so the page is read as "mixed", and a reader has to be able
# to see that a title said otherwise: a company name with "Group" in it puts that word in the band.
SCOPE_CONFLICT_FLAG = "scope_conflict"


def _scope_reason(resolved: str | None, title: str | None,
                  band: list[str], rule: str | None = None) -> tuple[dict | None, dict | None]:
    """Why `_scope_of` gave a face page ``resolved``, and the title-band conflict if there is one.

    ``scope_reason`` on ``PageSource.evidence`` is ``{"entity", "rule", ...}``: ``title`` (with the
    title), ``band`` (a Group and a Company column side by side), ``repeat_after_notes`` (an
    untitled-entity statement past the notes re-presenting one already shown as the Group's), and,
    set by the caller, ``carried`` (``from_page``), ``supplement_in_notes`` (``chapter``),
    ``indian_title_without_consolidated``, ``reclaimed`` (``from_page``), ``corrected`` and
    ``unresolved`` (``why``). Recorded from the same inputs the decision was made from, so the line
    Page Scope shows cannot drift from the verdict. None when nothing resolved here — the caller's
    own rules decide those pages.
    """
    named = _title_scope(title)
    conflict = None
    if resolved == "mixed":
        if named is not None:
            conflict = {"title": named, "band": sorted(band)}
        return {"rule": "band", "band": sorted(band), "title": title}, conflict
    if resolved is None:
        return None, None
    if named == resolved:
        return {"rule": "title", "title": title}, None
    # The rule `_scope_of` says decided it — a parent heading, an entity column heading, the basis
    # printed outside the title — and only otherwise the past-the-notes re-presentation.
    if rule and rule not in ("title", "band"):
        return {"rule": rule, "title": title}, None
    return {"rule": "repeat_after_notes", "title": title}, None


# THE CASH-FLOW SUPPLEMENT, which a mainland filing prints AS A NOTE. 现金流量表补充资料 is the
# indirect-method reconciliation of the Group's operating cash flow, and the classifier reads it as a
# cash-flow face page on purpose (see `_TITLE_QUALIFIER`): it is the only place a CAS filing prints
# the `cf_oper_indirect__*` lines. But it is a note of the chapter it sits in, not a statement, and
# two things follow that a statement page does not have:
#
#   * its ENTITY is the chapter's. It sits in 七、合并财务报表项目注释 on all three mainland reference
#     filings, so it is the Group's — while the past-the-notes rule in `_scope_of` called it the
#     Company's, because it "re-presents" a statement already shown as consolidated. 688008's
#     standalone operating cash flow was published as 1,904,623,231.54: the company's printed
#     213,301,725.40 plus the Group's 1,691,321,506.14 from the supplement.
#   * its EXTENT is the reconciliation's. It is titled part-way down a page of other notes, and its
#     reconciliation closes at 经营活动产生的现金流量净额 — what follows is the note's other tables
#     (non-cash activities, the cash movement, the composition of cash) and then the next note. Read
#     as a face, every one of those rows became a cash-flow row: 688008's cash composition
#     (现金的期末余额 6,698,931,684.67, 可随时用于支付的银行存款 6,651,096,406.08) was filed on
#     `cf_financing__other_financing_cash_flows`, and 300319's foreign-currency table after it.
_CF_SUPPLEMENT_TITLE = re.compile(r"补充资料|補充資料")
_CF_SUPPLEMENT_CLOSE = re.compile(r"^\s*(?:经营活动产生的现金流量净额|經營活動產生的現金流量淨額)")
# …AND THE SAME CAPTION WRAPPED IN ITS CELL: 000685 prints "经营活动产生的现金流量" over "净额", so
# the closing row matched nothing, the extent was left unknown, and the supplement kept the
# past-the-notes entity — the Company's — with the page of 七、78 before it read as its face.
_CF_SUPPLEMENT_CLOSE_HEAD = re.compile(r"^\s*(?:经营活动产生的现金流量|經營活動產生的現金流量)\s*$")
_CF_SUPPLEMENT_CLOSE_TAIL = re.compile(r"^\s*(?:净额|淨額)")


def _supplement_close(lines: list[dict], floor: float) -> dict | None:
    """The line that closes a cash-flow supplement's reconciliation below ``floor``: its
    经营活动产生的现金流量净额 caption, or the second line of that caption wrapped in two."""
    for n, line in enumerate(lines):
        if float(line.get("y", 0.0)) <= floor:
            continue
        if _CF_SUPPLEMENT_CLOSE.match(line["text"]):
            return line
        if _CF_SUPPLEMENT_CLOSE_HEAD.match(line["text"]):
            tail = next((x for x in lines[n + 1:n + 4] if _CF_SUPPLEMENT_CLOSE_TAIL.match(x["text"])),
                        None)
            if tail is not None:
                return tail
    return None
# A notes chapter about the statements' line items — 七、合并财务报表项目注释 for the Group's,
# 十九、母公司财务报表主要项目注释 for the company's. Matched on a ROW (688008 prints the numeral
# and the title as two lines at one height).
_STATEMENT_NOTES_CHAPTER = re.compile(
    r"^\s*[一二三四五六七八九十]{1,3}\s*[、.．]\s*(?P<entity>.{0,8}?)"
    r"(?:财务报表|財務報表|会计报表|會計報表)(?:主要)?项目(?:注释|附注|註釋|附註)\s*$")


def _rows_of(lines: list[dict], tol: float = 1.5) -> list[tuple[float, str]]:
    """Lines printed at one height joined into one row, top-down, as ``(y, text)``."""
    rows: list[tuple[float, list[str]]] = []
    for line in lines:
        y = float(line.get("y", 0.0))
        if rows and abs(rows[-1][0] - y) <= tol:
            rows[-1][1].append(line["text"])
        else:
            rows.append((y, [line["text"]]))
    return [(y, " ".join(t.strip() for t in texts)) for y, texts in rows]


def _statement_notes_chapter(lines: list[dict], below_y: float | None = None) -> str | None:
    """The entity of the LAST statement-notes chapter heading on these lines — ``"company"`` for the
    parent company's, ``"consolidated"`` for the Group's — or None when none is printed. ``below_y``
    (in the lines' own units) limits the search to headings printed above that height."""
    found: str | None = None
    for y, text in _rows_of(lines):
        if below_y is not None and y >= below_y:
            break
        m = _STATEMENT_NOTES_CHAPTER.match(text)
        if m:
            found = "company" if _SCOPE_COMPANY.search(m.group("entity") or "") else "consolidated"
    return found


def _cf_supplement_extent(path: list[str], feats: list, cache: list, *, log=None
                          ) -> tuple[list[str], dict[int, dict]]:
    """Bound each cash-flow supplement printed in the notes to its own reconciliation.

    Returns the corrected path and, per page POSITION, the evidence `pdf_extract` reads the page
    with: ``supplement`` on the page the supplement is titled on, ``notes_above_title`` when another
    note's figures are printed above that title, and ``face_ends_at_y`` (a page fraction) on the
    page its reconciliation closes on.

    A FACE run counts as a supplement run only when it sits inside the notes (some page before it is
    NOTES) and its first titled page is a cash-flow title naming 补充资料. Untitled pages of the
    run BEFORE that title are notes — a supplement's run begins at its title, and the decode put
    them in FACE on figure density alone (000709 page 160, note 55's tables). Untitled pages AFTER
    the page the reconciliation closes on are notes for the same reason (300319 page 171: the cash
    composition and note 59's foreign-currency table). When the closing row is not found the run is
    left exactly as it was: the extent is unknown, and a guess would drop real lines.

    Nothing outside the notes region is touched, so no statement face — and nothing on a filing
    that prints no supplement, which is every HKFRS one — can move.
    """
    out = list(path)
    extent: dict[int, dict] = {}
    if not feats or len(feats) != len(path) or len(cache) != len(path):
        return out, extent
    first_notes = next((i for i, s in enumerate(path) if s == _NOTES), None)
    if first_notes is None:
        return out, extent
    i = first_notes + 1
    while i < len(path):
        if path[i] != _FACE:
            i += 1
            continue
        j = i
        while j + 1 < len(path) and path[j + 1] == _FACE:
            j += 1
        titled = [k for k in range(i, j + 1) if feats[k].matched_title is not None]
        head = titled[0] if titled else None
        if (head is not None
                and _STATEMENT_ALIAS.get(feats[head].statement or "", feats[head].statement)
                == "cash_flow"
                and _CF_SUPPLEMENT_TITLE.search(feats[head].matched_title or "")):
            close_at: tuple[int, float | None] | None = None
            for k in range(head, j + 1):
                if k > head and feats[k].matched_title is not None:
                    break                        # another statement's title: the run is not ours
                lines, height = cache[k]
                floor = (feats[k].matched_title_y or 0.0) * (height or 1.0) if k == head else -1.0
                hit = _supplement_close(lines, floor)
                if hit is None:
                    continue
                hy = float(hit.get("y", 0.0))
                tol = 0.006 * (height or 1.0)
                nxt = min((float(line.get("y", 0.0)) for line in lines
                           if float(line.get("y", 0.0)) > hy + tol), default=None)
                close_at = (k, (nxt / height) if (nxt is not None and height) else None)
                break
            # THE RUN BEGINS AT ITS TITLE whether or not its close is found: an untitled page
            # before the title is a note of the chapter (000685 page index 243, note 七、78's
            # 支付的其他与经营活动有关的现金), and the close only bounds the pages after it.
            if close_at is None and head > i:
                for k in range(i, head):
                    out[k] = _NOTES
                if log:
                    log(f"classify:cf_supplement=page{_unit_label(feats[head])}(close_unread,"
                        f"to_notes=[{', '.join(_unit_label(feats[k]) for k in range(i, head))}])")
            if close_at is not None:
                extent[head] = {"supplement": True,
                                "notes_above_title": bool(feats[head].amounts_above_title)}
                k_close, end_y = close_at
                extent.setdefault(k_close, {})["face_ends_at_y"] = end_y
                before = list(range(i, head))
                after: list[int] = []
                for k in range(k_close + 1, j + 1):
                    if feats[k].matched_title is not None:
                        break                    # a statement titled of its own: not the supplement's
                    after.append(k)
                for k in before + after:
                    out[k] = _NOTES
                if log:
                    log(f"classify:cf_supplement=page{_unit_label(feats[head])}"
                        f"(closes_on={_unit_label(feats[k_close])},face_ends_at_y={end_y},"
                        f"notes_above_title={extent[head]['notes_above_title']},"
                        f"to_notes=[{', '.join(_unit_label(feats[k]) for k in before + after)}])")
        i = j + 1
    return out, extent


def _anchored(t: str) -> bool:
    """English structural anchor. Chinese patterns are self-anchoring — deliberately NO end-of-line
    anchor, which rejected every continuation page titled 綜合權益變動表(續) and every bilingual
    one-line title."""
    return bool(_EN_ANCHOR.search(t))


# How much of a title candidate the statement's name has to BE, for the candidate to count as that
# statement's title. A note's prose refers to the statement it belongs to — "These items are included
# in “cost of sales” in the consolidated statement of profit or loss" — and the title pattern matches
# perfectly inside that sentence. Nothing else the classifier has separates the two: the sentence is
# heading-shaped by every other measure, ``_TITLE_NEGATIVE`` only knows note HEADINGS, and the false
# title then erases the evidence against itself (the page's own numbered note heading is ignored once
# a strong title is found). What does separate them is proportion. A printed title IS the statement's
# name, plus at most a qualifier and its translation; a sentence that merely names the statement is
# mostly other words.
#
# 0.35, measured against two real HKEX filings: the lowest genuine title in either covers 0.52 — a
# one-line bilingual "CONSOLIDATED STATEMENT OF CASH FLOWS 綜合現金流量表" — and no page that resolved
# a statement before resolves a different one now. The three prose sentences that were being served
# as face profit-and-loss pages are far below it.
_TITLE_COVERAGE = 0.35


# THE SAME QUESTION ASKED OF A MID-PAGE LINE, where the answer has to be stricter.
# `_TITLE_COVERAGE` is calibrated for the printed TITLE BAND — a handful of lines at the top of the
# page, where a statement's name appearing at all is already strong evidence. `_mid_page_statement`
# considers every heading-shaped line anywhere below that band, which is most of the page, so the
# same floor admits sentence fragments: Asian Paints' "Strong balance sheet supporting" gives
# "balance sheet" 0.43 of its line and latched a face in the front matter. A genuine mid-page title
# is the statement's name and nothing else, so it covers essentially all of its line.
_MID_PAGE_TITLE_COVERAGE = 0.70


# WHAT A STATEMENT'S TITLE IS MADE OF BESIDES ITS NAME, and must therefore not count against it.
#
# MEASURED, AND IT IS WHY THE STRICTER MID-PAGE FLOOR NEEDS THIS BESIDE IT. At 0.70 against the raw
# line, 河钢股份 000709 lost its balance sheet: a CAS filing prints each statement's title MID-PAGE,
# ENUMERATED and QUALIFIED by basis — "1、合并资产负债表" covers 0.56, "2、母公司资产负债表" 0.50,
# "3、合并利润表" 0.43 — so pages 81-86 resolved no statement, the first face moved from 81 to 87,
# and the run went from 505 figures and 32 checked relations to 292 and none. Those are exact
# titles. The enumerator names the statement's position in the report and the qualifier names
# which entity's statement it is; neither makes the line a sentence.
#
# A BILINGUAL TITLE IS THE SAME TITLE TWICE, so it is measured in the script the match is in: an
# HKEX title "CONSOLIDATED STATEMENT OF CASH FLOWS 綜合現金流量表" is 0.52 of its raw line (the
# title-band test records this) and would fail the mid-page floor in exactly the same way.
#
# What is NOT stripped is what the floor exists to refuse: "Strong balance sheet supporting" has no
# enumerator, no qualifier and one script, so it stays at 0.43 and stays refused.
_TITLE_ENUMERATOR = re.compile(
    r"^\s*(?:[（(]?\s*(?:\d{1,2}|[一二三四五六七八九十]{1,3}|[ivxIVX]{1,4}|[A-Za-z])\s*[)）]?\s*[、.．:：)]"
    r"|[（(]\s*(?:\d{1,2}|[一二三四五六七八九十]{1,3})\s*[)）])\s*")
# THREE KINDS OF WORD IN IT, each measured on the corpus rather than supposed:
#   * WHOSE STATEMENT — 合并/母公司/Consolidated/Company. 000709's "1、合并资产负债表".
#   * WHOSE EQUITY — 所有者/股东. 000709's "7、合并所有者权益变动表": the pattern names 权益变动表,
#     so "owners'" counted against a title that is exactly the statement's name (0.625).
#   * ITS SUPPLEMENTARY SCHEDULE — 补充资料. "现金流量表补充资料" is the one place a CAS filing prints
#     the indirect-method reconciliation, which the run reads as the cash-flow statement and which
#     is what fills `cf_oper_indirect__*`: refusing it cost 688008 and 000709 their indirect-method
#     lines (29 and 126 figures), where the title band's 0.35 floor had always admitted it.
_TITLE_QUALIFIER = re.compile(
    r"合并|合併|母公司|本公司|本集团|本集團|集团|集團|公司|所有者|股东|股東"
    r"|补充资料|補充資料"
    r"|（\s*续\s*）|（\s*續\s*）|\(\s*continued\s*\)"
    r"|\bsupplementary\s+information\b"
    r"|\b(?:consolidated|standalone|separate|company|group|parent|the)\b", re.I)
_LATIN_TEXT = re.compile(r"[A-Za-z][A-Za-z\s,&'’()/-]*")
_HAN_TEXT = re.compile(r"[\u3001\u3400-\u9fff（）()]+")


def _title_body(match: str, text: str) -> str:
    """The part of a title line a statement's NAME has to cover: the enumerator stripped, only the
    script the match is written in, and the basis qualifiers removed."""
    body = _TITLE_ENUMERATOR.sub("", text or "", count=1)
    has_latin, has_han = bool(re.search(r"[A-Za-z]", body)), bool(re.search(r"[\u3400-\u9fff]", body))
    if has_latin and has_han:
        script = _HAN_TEXT if re.search(r"[\u3400-\u9fff]", match or "") else _LATIN_TEXT
        body = " ".join(run.strip() for run in script.findall(body) if run.strip())
    body = _TITLE_QUALIFIER.sub(" ", body)
    return re.sub(r"\s+", " ", body).strip()


def _covers_title(match: str, text: str, coverage: float | None = None) -> bool:
    """Is ``match`` most of ``text`` — i.e. is this line the statement's name rather than a
    sentence that happens to contain it?

    With the default floor the RAW line is the denominator, exactly as the title band was
    calibrated. Only the stricter mid-page floor measures the title's BODY (`_title_body`), because
    that floor is the one a CAS filing's enumerated, qualified titles fell under."""
    if coverage is None:
        return len(match) / max(len(text), 1) >= _TITLE_COVERAGE
    body = _title_body(match, text)
    named = _TITLE_QUALIFIER.sub(" ", match or "")
    named = re.sub(r"\s+", " ", named).strip() or (match or "")
    return len(named) / max(len(body), 1) >= coverage


# A SUMMARY OF A STATEMENT IS NOT THE STATEMENT. A filing's Financial Highlights page prints
# "SUMMARY OF STATEMENT OF PROFIT OR LOSS" / "損益表摘要" over a two-year extract with a % change
# column, and that title matches the P&L pattern exactly — so the page arrived carrying a STRONG
# title, which is worth +6 to the face state against the -4 that ``_BACKMATTER`` takes off it.
#
# Nothing else could catch it. The highlights page sits in FRONT matter, and the state that exists
# for summaries (POST) is reachable only at a cost of 6.0 from PRE, because back matter does not
# come before the statements. So the decode's real choice was PRE or FACE, and the strong title won.
#
# Measured on the China SCE 2023 filing: its highlights page was read as a P&L face page and
# published EIGHT rows, three of which mapped — revenue, gross profit, and profit attributable to
# owners — each colliding on its canonical key with the same concept read from the real P&L twenty
# pages later, at different figures. The % change column landed as a third period.
#
# The qualifier is refused in either language and in either position: English puts it before
# ("summary of …"), Chinese after ("損益表摘要").
_SUMMARY_TITLE = re.compile(
    r"\bsummar(?:y|ies)\b|\bhighlights?\b|\bextract(?:ed|s)?\s+from\b|\bat\s+a\s+glance\b"
    # …AND THE OTHER WORDS A REPORT PUTS ON A STATEMENT IT REPEATS: the American "summarized"
    # (OMV "Consolidated Income Statement (summarized)", Eni "SUMMARIZED GROUP BALANCE SHEET", OMV
    # Petrom "Summarized consolidated statement of financial position"), "summarised", "Analysis
    # of" (Lucky Cement's six-year "ANALYSIS OF STATEMENT OF FINANCIAL POSITION"), the multi-year
    # forms ("Balance sheet and other information" under Ahold Delhaize's "Multiple-year
    # overview"), "Last Year's / This Year's" (CLP's "at a Glance" spread) and a note's "From the
    # consolidated income statement" (Nokia). "Condensed" is NOT one: an interim report's
    # statements are condensed and are the statements.
    r"|\bsummari[sz]ed\b|\banalysis\s+of\b|\b(?:horizontal|vertical)\s+analysis\b"
    r"|\b(?:multi|multiple|five|ten|six|\d{1,2})[\s-]+years?\b|\boverview\b"
    r"|\band\s+other\s+information\b|\b(?:last|this|previous)\s+year[’'`]?s\b"
    r"|^\s*from\s+the\b|\breclassified\b"
    r"|[摘概][要要]|[概][覽览]", re.I)
# A PAGE THAT IS A SUMMARY, by the heading its title zone prints: "FINANCIAL HIGHLIGHTS & RATIOS",
# "BALANCE SHEET STATUS AT A GLANCE", "FIVE-YEAR SUMMARY". The statement names printed below such a
# heading are the summary's sections, not statements: Lux Island Resorts 2025 sheet 17 (printed
# 32-33) prints "STATEMENT OF PROFIT OR LOSS" over five years of highlights and "CONSOLIDATED
# STATEMENT OF CASH FLOW" in an infographic, and both halves were read as faces — profit for the
# year (12,363,502) and total current liabilities 18,951,378 came from them. Read on the title zone
# only, where a page prints its own heading.
_SUMMARY_PAGE = re.compile(
    r"\bfinancial\s+highlights\b|\bat\s+a\s+glance\b|\bfinancial\s+summary\b"
    r"|\b(?:five|ten|5|10)[\s-]+years?\s+(?:financial\s+)?(?:summary|review|record|highlights)\b"
    r"|\bkey\s+financial\s+(?:figures|highlights|indicators)\b"
    # The same headings as the multi-year review pages print them: Ahold Delhaize's
    # "Multiple-year overview", CLP's "Five-year Summary", stc's "Summary of … for the past five
    # fiscal years" and "Highlights of … operating results", Lucky Cement's "Horizontal and
    # vertical analysis", and the "Key figures" / "Financial key figures" tables of a board review.
    r"|\b(?:multi|multiple)[\s-]+years?\s+(?:overview|summary|review)\b"
    r"|\b(?:five|ten|six)[\s-]+years?\s+(?:financial\s+)?(?:summary|overview|review)\b"
    r"|\bpast\s+(?:five|ten|six|\d{1,2})\s+(?:fiscal\s+|financial\s+)?years\b"
    r"|^\s*highlights\s+of\b|\bhorizontal\s+and\s+vertical\s+analysis\b"
    r"|^\s*(?:financial\s+)?key\s+figures\b", re.I)


def _resolve_statement(cands: list[dict], *, coverage: float | None = None
                       ) -> tuple[str | None, bool, str | None, bool]:
    """(statement, oci_combined, matched_title, ambiguous).

    ``coverage`` overrides the `_covers_title` floor. Defaulted so the title-band path and the
    worksheet path keep exactly the floor they were calibrated with, and only
    :func:`_mid_page_statement` asks for a stricter one.

    POSITION first, then match length — never list order. Pages genuinely carry two candidates (an
    equity-statement tail above a cash-flow title; P&L above OCI), and longest-match-at-topmost-y is
    what picks the right one. Reverting to list order reintroduces the equity-tail bug.

    A match only counts if it is most of the candidate line (:func:`_covers_title`), which is what
    keeps a note's prose from being read as the statement it refers to.
    """
    hits: list[tuple[float, int, str, str]] = []
    names: set[str] = set()
    for c in cands:
        t = c["text"]
        if _TITLE_NEGATIVE.search(t):        # note heading / contents line / auditor prose
            continue
        if _SUMMARY_TITLE.search(t):         # a summary OF a statement is not the statement
            continue
        low = t.lower()
        best: tuple[int, str] | None = None
        for name, strong, weak in _STATEMENTS:
            for p in strong:
                m = re.search(p, low) or re.search(p, t)
                if m and _covers_title(m.group(0), t, coverage) and (best is None
                                                           or len(m.group(0)) > best[0]):
                    best = (len(m.group(0)), name)
            # ``anchored`` on the candidate itself, for text whose CONTEXT is the anchor. The
            # English-anchor test exists because a page's prose says "cash flows" constantly, so a
            # weak pattern alone would classify an auditor's paragraph; a worksheet TAB NAME is not
            # prose but a deliberate label of what the sheet holds, and "Cash Flow" on a tab means
            # exactly one thing. Page candidates never set it, so nothing about the page path moves.
            if c.get("anchored") or _anchored(t):
                for p in weak:
                    m = re.search(p, low) or re.search(p, t)
                    if m and _covers_title(m.group(0), t, coverage) and (best is None
                                                              or len(m.group(0)) > best[0]):
                        best = (len(m.group(0)), name)
        if best:
            hits.append((c.get("y", 0.0), -best[0], best[1], t))
            names.add(best[1])

    if not hits:
        return None, False, None, False
    if len(names) >= _MAX_DISTINCT_TITLES:   # a contents/index page lists them all at once
        return None, False, None, False

    hits.sort(key=lambda h: (h[0], h[1]))
    _, _, name, title = hits[0]
    combined = bool(_OCI_COMBINED.search(title))
    if combined:
        name = "profit_and_loss"
    ambig = bool(_ZH_CI_AMBIG.search(title)) and not combined
    return name, combined, title, ambig


# How many leading rows of a worksheet are read looking for its title, and how many text cells are
# taken from them. A statement title sits at the top of the sheet, above the column headings; reading
# further only offers the decode data rows to mistake for a heading.
_SHEET_TITLE_ROWS = 15
_SHEET_TITLE_CELLS = 12


def statement_of_sheet(sheet_name: str, cell_texts: list[str]) -> tuple[str | None, str | None]:
    """``(statement, matched_title)`` for one worksheet, or ``(None, None)``.

    The title vocabulary is NOT restated here. A worksheet's title is the same phrase as a printed
    page's — "Consolidated statement of financial position", 綜合財務狀況表 — so the candidates go
    through ``_title_candidates`` and ``_resolve_statement`` exactly as a page's lines do, and every
    rule they carry comes along: the strong/weak patterns per statement, the negative filter that
    rejects note headings and contents lines, the two-line join, the OCI-combined collapse, and the
    contents-page guard that refuses a sheet listing every statement at once.

    The line dicts are synthesised the way ``_page_lines`` synthesises them for a page whose spans
    cannot be read — ``y`` is an ordinal, not a coordinate — because ordering is all
    ``_resolve_statement`` needs from it.

    The SHEET NAME is offered first, at the topmost ordinal, so it wins a position tie against a
    title inside the sheet. It is the more reliable statement of what a sheet IS: a tab called
    "Balance Sheet" says so deliberately, whereas the first rows of a sheet may carry the entity name
    or a prior statement's tail. A name that matches nothing contributes no candidate at all, so an
    unhelpful "Sheet1" costs nothing.
    """
    lines: list[dict] = [{"text": (sheet_name or "").strip(), "y": -1.0, "size": 0.0,
                          "bold": False, "anchored": True}]
    for i, text in enumerate(cell_texts[:_SHEET_TITLE_CELLS]):
        if text and text.strip():
            lines.append({"text": text.strip(), "y": float(i), "size": 0.0, "bold": False})
    lines = [line for line in lines if line["text"]]
    if not lines:
        return None, None
    statement, _combined, matched, _ambig = _resolve_statement(_title_candidates(lines))
    return (_STATEMENT_ALIAS.get(statement or "", statement), matched)


def sheet_title_cells(sheet) -> list[str]:
    """The text cells of a worksheet's leading rows, in reading order — the input above."""
    out: list[str] = []
    for row in sheet.iter_rows(min_row=1, max_row=_SHEET_TITLE_ROWS, values_only=True):
        for value in row:
            if isinstance(value, str) and value.strip():
                out.append(value.strip())
    return out


def _scope_of(title: str | None, lines: list[dict], page_h: float,
              repeat_after_notes: bool = False, why: dict | None = None
              ) -> tuple[str | None, list[str]]:
    """Scope from the title, plus column-header scope when a Group and a Company column sit side by
    side on one face page — routine in HK balance sheets, and the reason scope_columns exists."""
    scope = None
    if title:
        if _SCOPE_CONSOL.search(title) or _ZH_CONSOL_AMBIG.search(title):
            scope = "consolidated"
        elif _SCOPE_COMPANY.search(title):
            scope = "company"
        elif repeat_after_notes:
            # A face page printed past the notes, RE-PRESENTING a statement this filing has already
            # shown as the Group's and carrying no consolidation token of its own, is the Company's:
            # HK filings print it there, past note 40, titled only "Statement of financial position".
            #
            # THE RE-PRESENTATION IS THE EVIDENCE, not the page position, and the caller owns it.
            # Position alone is the ``seen_notes`` latch, which one front-matter line can set — a
            # registered-office address matches ``_NOTE_ONE`` — after which every face page in a
            # filing that titles its statements "Balance Sheet" would be read as the Company's and
            # the whole document would come out standalone. Requiring a Group presentation of the
            # SAME statement first is what the defect actually looks like (pp.348-349 repeat p.187,
            # which is why the spread summed them) and it refuses that latch, because a first
            # occurrence has nothing to repeat.
            scope = "company"
    # THE BAND IS THE COLUMN HEADINGS, which print no figure: "Group" | "Company", "The Group" |
    # "The Company", 本集團 | 本公司. A row CAPTION in the band is not one — AstraZeneca's Company
    # balance sheet (sheet 198) prints "Debtors - amounts owed by Group undertakings | 17 …" in its
    # top 42%, so the page was read "mixed" against its own title and the Company's cash was added
    # to the Group's. A caption is the line its figures stand beside (`_on_a_figure_row`). The
    # columns the page records are still read off the whole band, as they always were; what the
    # headings alone decide is whether the band OVERRULES a title that names one entity.
    #
    # NOR IS A HEADING THAT NAMES AN ENTITY'S OWNERS one of its columns: "Attributable to owners of
    # the Company" over the Group's equity columns (Press Metal sheets 314-315), "Equity attributable
    # to the parent company" (Repsol sheet 16), nor the filer's name ("Delta Electronics (Thailand)
    # Public Company Limited", sheet 283) — `_ENTITY_REFERENCE` and the corporate suffix leave them
    # out. And "Consolidated" | "Parent Company" (Petrobras, sheets 4-5), "Consolidated financial
    # statements" | "Separate financial statements" (Delta, sheets 281-282) are column headings as
    # much as "Group" | "Company" are (`_entity_column`).
    in_band = [l for l in lines if l.get("y", 0.0) <= 0.42 * (page_h or 1.0)
               and not _ends_an_owner_reference(l, lines)]
    band = " ".join(_ENTITY_REFERENCE.sub(" ", l["text"]) for l in in_band)
    top = [l for l in in_band
           if not _AMOUNT_LINE.search(l.get("text") or "") and not _on_a_figure_row(l, lines)
           and not _beside_a_small_figure(l, lines)]
    heads = " ".join(_ENTITY_REFERENCE.sub(" ", l["text"]) for l in top)
    columns = {_entity_column(l.get("text") or "") for l in top} - {None}
    cols = [c for c, rx in (("consolidated", _BAND_GROUP), ("company", _BAND_COMPANY))
            if rx.search(band) or c in columns]
    head_cols = [c for c, rx in (("consolidated", _BAND_GROUP), ("company", _BAND_COMPANY))
                 if rx.search(heads) or c in columns]
    # THE PARENT COMPANY'S OWN STATEMENTS SAY SO IN THEIR HEADING, not in their title: "Parent
    # company financial statements" over a bare "Balance sheet" (Ahold Delhaize, sheets 280-281),
    # "Financial statements, Parent Company" (Atlas Copco, sheet 150), "Financial statements of the
    # parent company" (Novo Nordisk, sheet 124). Asked only when the title names no entity, and it
    # outranks a band that names both only when the two are not column headings side by side —
    # Atlas Copco's "Atlas Copco Group" and "Parent company" are its section sidebar.
    # Only a TITLED page, and only its heading lines: Moutai's consolidated balance sheet ends on a
    # page whose first row is "Total equity attributable to the parent company | 244,637,811,032.18"
    # (sheet 75), a caption on a figure row. The heading lines are the title zone and what is
    # printed above the title — the running header too, where Novo Nordisk's breadcrumb says
    # "Financial statements / Financial statements of the parent company" (sheet 125).
    header = _header_lines(title, lines, page_h) if title is not None else []
    heading = (None if scope is not None or title is None else
               "company" if _PARENT_HEADING.search(" ".join(
                   _ENTITY_REFERENCE.sub(" ", l["text"]) for l in header))
               else None)
    rule = "title" if scope is not None and not repeat_after_notes else (
        "repeat_after_notes" if scope is not None else None)
    if len(cols) == 2 and (scope is None or (len(head_cols) == 2 and _side_by_side(top))):
        # A TITLE THAT NAMES ONE ENTITY keeps it unless the band prints the two entities as two
        # columns side by side: Dangote's "Consolidated statement of changes in equity" prints
        # "Group" over the table and "Company" in the wrapped heading "Attributable to owners of
        # the Company" below it (sheet 153), one entity and not two columns.
        if heading == "company" and not _side_by_side(top):
            _why(why, "heading")
            return "company", ["company"]
        scope, rule = "mixed", "band"
    elif heading is not None:
        scope, rule = heading, "heading"
    elif scope is None and title and len(head_cols) == 1 and len(cols) == 1 and any(
            (_ENTITY_HEAD.fullmatch((l.get("text") or "").strip())
             or _entity_column(l.get("text") or "")) and _heads_its_row(l, lines)
            for l in top):
        # …and a band naming ONE entity, by a column heading of its own ("Company" over the
        # Company's equity statement, Press Metal sheet 316), names the page's. On a row of its
        # own or heading its row: "Tax No. | Company | Assets | Liabilities" heads a table of
        # subsidiaries (LATAM note 1, sheet 12), and its "Company" is the column of their names.
        scope, rule = cols[0], "entity_head"
        # …UNLESS THE OTHER ENTITY HEADS A BLOCK LOWER ON THE SAME PAGE: Moroil prints the Group's
        # equity statement and the Company's one above the other, "THE GROUP" at the top and "THE
        # COMPANY" half-way down (sheet 68), below the band this reads. The page is both.
        other = "company" if scope == "consolidated" else "consolidated"
        if any(l.get("y", 0.0) > 0.42 * (page_h or 1.0)
               and _ENTITY_HEAD.fullmatch((l.get("text") or "").strip())
               and _entity_kind(l.get("text") or "") == other and _heads_its_row(l, lines)
               and not _on_a_figure_row(l, lines) for l in lines):
            _why(why, "band")
            return "mixed", ["consolidated", "company"]
    if scope is None and title and len(cols) == 1 and len(head_cols) == 1:
        # …or a column heading naming that one entity, wrapped over lines with "total" in the
        # same column: "Total / consolidated / equity" over Petrobras's equity statement (sheet 6).
        # `_heads_its_row` refuses its middle line, because the other headings ("Profit Reserves",
        # "earnings") sit on its baseline; stacked with "total" it is the total column's heading.
        for l in top:
            if _entity_column(l.get("text") or "") != cols[0]:
                continue
            size = float(l.get("size") or 9.0)
            stack = [o for o in top if _x_overlap(o, l)
                     and abs(float(o.get("y", 0.0)) - float(l.get("y", 0.0))) <= 2.5 * size]
            if any(re.search(r"\btotal\b", o.get("text") or "", re.I) for o in stack):
                scope, rule = cols[0], "stacked_heading"
                break
    if scope is None and title:
        # …or a block heading with its year ANYWHERE on the page: Singtel turns its Group equity
        # statement sideways and heads each year's block "Group - 2026" (sheets 147-148), which the
        # reading order puts at the foot. With the year it is a block's heading and nothing else.
        entities = {"consolidated" if re.match(r"\s*(?:the\s+)?group", l["text"], re.I)
                    else "company"
                    for l in lines if _YEAR_BLOCK.fullmatch((l.get("text") or "").strip())
                    and not _on_a_figure_row(l, lines)}
        if len(entities) == 1:
            scope, rule = entities.pop(), "entity_head"
    if scope is None and title and not repeat_after_notes:
        # THE BASIS PRINTED OUTSIDE THE TITLE (see `_basis_outside_the_title`).
        scope, where = _basis_outside_the_title(title, lines, page_h, header)
        rule = where if scope else None
    _why(why, rule)
    return scope, cols


# The rules of `_basis_outside_the_title`.
_OUTSIDE_RULES = ("title_block", "header", "footer")


def _why(why: dict | None, rule: str | None) -> None:
    if why is not None:
        why["rule"] = rule


# A heading naming an entity's OWNERS or a holding, not the entity whose statement it is.
_ENTITY_REFERENCE = re.compile(
    r"\b(?:attributable\s+to|owners?\s+of|(?:equity\s+|share|stock)?holders\s+of|members\s+of"
    r"|dividends?\s+(?:paid\s+)?to|investments?\s+in)\s+(?:the\s+)?(?:owners\s+of\s+(?:the\s+)?)?"
    r"(?:parent(?:\s+company)?|company|bank|group)\b", re.I)
# The corporate suffix of a filer's name, without "Group" and "Company": "Group    Company" on one
# line is the two column headings.
_NAME_SUFFIX = (r"(?:limited|ltd\.?|plc|inc\.?|incorporated|corporation|corp\.?|holdings?"
                r"|pte|llc|llp|s\.?a\.?|n\.?v\.?|a\.?g\.?)")
_BAND_GROUP = re.compile(rf"\bgroup\b(?!\s+{_NAME_SUFFIX}\b)|[本][集][團团]", re.I)
_BAND_COMPANY = re.compile(
    rf"\bcompany\b(?!\s+{_NAME_SUFFIX}\b)|\bbank\b(?!\s+{_NAME_SUFFIX}\b)|[本][公][司]", re.I)
# A column heading that names an entity in the words a statement's basis is printed in.
_ENTITY_COLUMN = re.compile(
    r"(?:the\s+)?(?:(?P<g>group|consolidated(?:\s+financial\s+statements)?)"
    r"|(?P<c>company|bank|parent(?:\s+company)?|separate(?:\s+financial\s+statements)?))"
    r"(?:\s*[-–—]\s*(?:19|20)\d{2})?", re.I)
_YEAR_BLOCK = re.compile(
    r"(?:the\s+)?(?:group|company|bank|parent(?:\s+company)?)\s*[-–—]\s*(?:19|20)\d{2}", re.I)


def _ends_an_owner_reference(line: dict, lines: list[dict]) -> bool:
    """Whether this line is the last line of a heading WRAPPED over its column that names an
    entity's owners: "attributable to" / "owners of" / "the Company" (Delta sheet 283), "for the" /
    "period" / "attributable" / "to the" / "parent" (Repsol sheet 16)."""
    text = (line.get("text") or "").strip()
    if not text or "x0" not in line or not (_BAND_GROUP.search(text) or _BAND_COMPANY.search(text)
                                            or _entity_column(text)):
        return False
    size = float(line.get("size") or 0.0) or 8.0
    parts, last = [text], line
    for other in sorted((l for l in lines if float(l.get("y", 0.0)) < float(line.get("y", 0.0))
                         and _x_overlap(line, l)),
                        key=lambda l: -float(l.get("y", 0.0))):
        if float(last.get("y", 0.0)) - float(other.get("y", 0.0)) > 3.5 * size:
            break
        parts.insert(0, (other.get("text") or "").strip())
        last = other
        if len(parts) > 4:
            break
    joined = " ".join(parts)
    return any(m.end() > len(joined) - len(text) for m in _ENTITY_REFERENCE.finditer(joined))


def _heads_its_row(line: dict, lines: list[dict], tol: float = 1.5) -> bool:
    """Whether nothing but another entity's heading is printed LEFT of this line on its baseline:
    a row of its own ("Company - 2026"), or the stub column's heading over the row captions
    ("Company | Note | Share capital | …", Press Metal sheet 316)."""
    y, x0 = float(line.get("y", 0.0)), float(line.get("x0", 0.0))
    return not any(other is not line and abs(float(other.get("y", 0.0)) - y) <= tol
                   and float(other.get("x0", 0.0)) < x0
                   and (other.get("text") or "").strip()
                   and not _entity_column(other.get("text") or "")
                   for other in lines)


def _entity_column(text: str) -> str | None:
    """"consolidated" / "company" for a line that is an entity's column heading and nothing else."""
    m = _ENTITY_COLUMN.fullmatch((text or "").strip())
    if not m:
        return None
    return "consolidated" if m.group("g") else "company"


def _title_line(title: str, lines: list[dict]) -> dict | None:
    """The printed line the matched title was read from: the line that is the title, else the
    longest line the title holds (a title joined from two lines), else the shortest line that holds
    it (a title printed with its date) — not a breadcrumb that ends in the title's name."""
    t = (title or "").strip()
    held = [l for l in lines if len((l.get("text") or "").strip()) >= 4
            and (l.get("text") or "").strip() in t]
    if held:
        return max(held, key=lambda l: len(l["text"].strip()))
    holding = [l for l in lines if t and t in (l.get("text") or "")]
    return min(holding, key=lambda l: len(l["text"])) if holding else None


# Header lines are read above the title, or in the page's top band when the title is not found.
_HEADER_BAND = 0.16


def _header_lines(title: str | None, lines: list[dict], page_h: float) -> list[dict]:
    """The page's heading lines over its title: the title zone and every line printed above the
    title (the running header, a breadcrumb, the issuer's name), no figure row among them."""
    hit = _title_line(title, lines) if title else None
    limit = (float(hit["y"]) if hit is not None
             else _HEADER_BAND * (page_h or 1.0))
    zone = _title_zone(lines)
    ids = {id(l) for l in zone}
    out = [l for l in lines if (id(l) in ids or float(l.get("y", 0.0)) < limit)
           and not _AMOUNT_LINE.search(l.get("text") or "") and not _on_a_figure_row(l, lines)]
    return out


# THE BASIS PRINTED OUTSIDE THE TITLE. Many filings title a statement "Income statement" or
# "Balance sheet" and print whose it is elsewhere on the page:
#   * on the title's other line, set as one block with it — "Consolidated" over "balance sheet"
#     (Ahold Delhaize sheet 213), "LAPORAN POSISI KEUANGAN" over "KONSOLIDASIAN" (Astra 426-427);
#   * in the heading over the title — the breadcrumb "Financial statements / Consolidated financial
#     statements / Income statement" (Novo Nordisk 82-85), the issuer "Repsol, S.A. and investees
#     comprising the Repsol Group" (Repsol 13-17), "PT ASTRA INTERNATIONAL Tbk DAN ENTITAS
#     ANAK/AND SUBSIDIARIES";
#   * in the footer — "The notes on pages 30 to 117 are an integral part of these Consolidated
#     Financial Statements" (Sasol 24, 26, 28).
# Each names the Group. Asked only when the title, the column band, a parent heading and an entity
# column heading named none, and never for a statement re-presented past the notes (the caller's
# `repeat_after_notes`): that one is the Company's, whatever the report's running header says. A
# line about the notes ("Notes to the consolidated financial statements") names no statement's
# basis and is not read.
_CONSOL_HEADING = re.compile(
    rf"\bconsolidated\b|\bkonsolidasi(?:an)?\b|\bconsolidad[oa]s?\b|[合][併并]"
    rf"|\bgroup\b(?!\s+{_CORP_SUFFIX}\b)|\band\s+(?:its\s+)?subsidiaries\b|\bentitas\s+anak\b", re.I)
_CONSOL_FOOTER = re.compile(
    r"\bpart\s+of\s+(?:these|the)\s+consolidated\s+financial\s+statements\b", re.I)


def _basis_outside_the_title(title: str, lines: list[dict], page_h: float,
                             header: list[dict]) -> tuple[str | None, str | None]:
    """("consolidated", where) when the page names the Group outside its title, else (None, None)."""
    hit = _title_line(title, lines)
    if hit is not None and hit.get("size") and "x0" in hit:
        size = float(hit["size"])
        block = [l for l in lines if l is not hit and l.get("size")
                 and abs(float(l["size"]) - size) <= _BLOCK_SIZE_TOL * size and _x_overlap(hit, l)
                 and abs(float(l.get("y", 0.0)) - float(hit["y"])) <= _BLOCK_GAP * size
                 and not _on_a_figure_row(l, lines)]
        if _title_scope(" ".join(l["text"] for l in block)) == "consolidated":
            return "consolidated", "title_block"
    named = [l["text"] for l in header if not re.search(r"\bnotes?\b", l["text"], re.I)]
    if any(_CONSOL_HEADING.search(_ENTITY_REFERENCE.sub(" ", t)) for t in named) and not any(
            _SCOPE_COMPANY.search(_ENTITY_REFERENCE.sub(" ", t)) and not _CONSOL_HEADING.search(t)
            for t in named):
        return "consolidated", "header"
    if any(_CONSOL_FOOTER.search(l.get("text") or "") for l in lines):
        return "consolidated", "footer"
    return None, None


# A FIGURE TOO SMALL FOR `_AMOUNT_LINE`: "(20)", "176", "5", "—". Nokia's Parent Company statement
# of cash flows (sheet 267, printed 267) prints "Group contributions, net | (20) | —" in its top
# 42%, and with no grouped figure beside it the caption read as a "Group" column heading: the page
# went "mixed" against its own title, and once its two tables were read apart (`page_spread.
# page_split`) the parent's opening and closing cash were filed as the Group's (fi opening cash
# 6,623 / 6,234 -> 11,044 / 10,282). Up to three digits, so a year heading ("2025") is never one.
_SMALL_FIGURE = re.compile(r"^\(?[-–]?\d{1,3}(?:[.,]\d{1,2})?\)?$|^[—–-]$")


def _beside_a_small_figure(line: dict, lines: list[dict], tol: float = 1.5) -> bool:
    """Whether a small figure (`_SMALL_FIGURE`) stands to the RIGHT of this line on its baseline —
    the line is a row's caption, not a column heading. Needs the lines' x positions."""
    if "x1" not in line:
        return False
    y, x1 = float(line.get("y", 0.0)), float(line["x1"])
    return any(other is not line and "x0" in other
               and abs(float(other.get("y", 0.0)) - y) <= tol and float(other["x0"]) >= x1
               and _SMALL_FIGURE.match((other.get("text") or "").strip())
               for other in lines)


_PARENT_HEADING = re.compile(
    r"\bparent\s+company\b|\bfinancial\s+statements\s+of\s+the\s+(?:parent\s+)?company\b"
    r"|\b(?:separate|standalone|unconsolidated|non[\s-]consolidated)\s+financial\s+statements\b"
    r"|\bstatutory\s+(?:financial\s+statements|accounts)\s+of\b"
    # (review R3) "ENTITAS INDUK SAJA/PARENT ENTITY ONLY" over Astra 2025's supplementary parent
    # statements (sheets 562-563)
    r"|\bparent\s+entity\b|\bentitas\s+induk\b", re.I)
# A column heading that is an entity and nothing else — or an entity and the year its block is for:
# Singtel's Company statement of changes in equity heads each year's block "Company - 2025"
# (sheet 150, printed 149).
_ENTITY_HEAD = re.compile(
    r"(?:(?:the\s+)?(?:group|company|bank|parent(?:\s+company)?)|[本][集][團团]|[本][公][司])"
    r"(?:\s*[-–—]\s*(?:19|20)\d{2})?", re.I)


def _entity_kind(text: str) -> str:
    """"consolidated" for a heading naming the Group, else "company" (`_ENTITY_HEAD`'s words)."""
    return "consolidated" if re.match(r"\s*(?:the\s+)?group\b|\s*[本][集][團团]", text, re.I) \
        else "company"


def _side_by_side(top: list[dict], tol: float = 3.0) -> bool:
    """Whether a Group heading and a Company heading stand on one baseline — two columns."""
    groups = [l for l in top if re.search(r"\bgroup\b|[本][集][團团]", l["text"], re.I)
              or _entity_column(l["text"]) == "consolidated"]
    companies = [l for l in top if re.search(r"\bcompany\b|\bbank\b|[本][公][司]", l["text"], re.I)
                 or _entity_column(l["text"]) == "company"]
    return any(abs(float(g.get("y", 0.0)) - float(c.get("y", 0.0))) <= tol
               for g in groups for c in companies if g is not c)


# A line that is nothing but a page number, with the brackets or dashes some filings print
# around it: "12", "(12)", "- 12 -".
_FOLIO = re.compile(r"^[-–—(\[]?\s*(\d{1,4})\s*[-–—)\]]?$")
# How far into the page a folio can sit, as a fraction of the page height. Deliberately tight: the
# folio is printed in the margin, and the band immediately inside it holds the column headings of
# every statement — a top band of 0.10 would collect "2025" from the header of a balance sheet.
_FOLIO_BAND = 0.07


# MORE FOLIO FORMS, each measured in the 50-country test where the bare number found none:
# "73 / 194" (China, Poland: the page of the total), "F-4" (Japan's F-pages), and the number set
# apart at either end of the running foot or head by two or more spaces ("Financial Report    273",
# Thailand; "182            Dangote Cement Plc Annual Report and Accounts 2024", Nigeria). A single
# space does not set a number apart: "12 Leases" at the top of a note is its heading.
_FOLIO_OF_TOTAL = re.compile(r"^(?:.*\D[\s\u00a0]{2,})?(\d{1,4})\s*[/／]\s*\d{1,4}$")
_FOLIO_SET_APART = re.compile(r"^(\d{1,4})[\s\u00a0]{2,}\D.*$|^.*\D[\s\u00a0]{2,}(\d{1,4})$")
_FOLIO_LETTERED = re.compile(r"^([A-Za-z]{1,2})\s?[-–]\s?(\d{1,3})$")


def _folio_line(line: dict, page_h: float) -> tuple[int, float, str] | None:
    """``(zone, edge, folio)`` when this line is a folio printed in the page's margin, else None:
    zone 0 the bottom margin, 1 the top, ``edge`` its distance from that edge."""
    if not page_h:
        return None
    text = line["text"].strip()
    m = _FOLIO.match(text) or _FOLIO_OF_TOTAL.match(text) or _FOLIO_SET_APART.match(text)
    if not m:
        lettered = _FOLIO_LETTERED.match(text)
        if lettered:
            y = float(line.get("y", 0.0)) / page_h
            folio = f"{lettered.group(1).upper()}-{lettered.group(2)}"
            if y >= 1.0 - _FOLIO_BAND:
                return 0, 1.0 - y, folio
            return (1, y, folio) if y <= _FOLIO_BAND else None
    if not m and "|" in text:
        # A FOLIO SET INSIDE THE FOOTER: "66 | Mauritius Oil Refineries Ltd and its Subsidiaries |
        # Annual Report 2025" on a left page, "… | Annual Report 2025 | 67" on a right one. Moroil
        # 2025 prints every folio so, and no page had one: 0 of 133 pages, 0 of 308 cited values.
        # Only the first or the last segment, and only a bare number there.
        segments = [seg.strip() for seg in text.split("|")]
        m = _FOLIO.match(segments[0]) or _FOLIO.match(segments[-1])
    if not m:
        return None
    folio = next((g for g in m.groups() if g), None) if m.groups() else m.group(0)
    if not folio:
        return None
    if re.fullmatch(r"(?:19|20)\d\d", folio):
        return None
    y = float(line.get("y", 0.0)) / page_h
    if y >= 1.0 - _FOLIO_BAND:
        return 0, 1.0 - y, folio            # bottom margin: where a folio normally sits
    if y <= _FOLIO_BAND:
        return 1, y, folio
    return None


_NOTE_REFERENCE = re.compile(r"^\d{1,3}(?:\s*[-–]\s*\d{1,3})?$")
# An amount as a statement's figure columns print it: a decimal point or a thousands separator,
# bracketed or not. A bare integer (a folio, a count, a useful life in years) is not one.
_AMOUNT_TEXT = re.compile(r"^[(（-]?\d{1,3}(?:,\d{3})*(?:\.\d+)?[)）]?$")


def _note_reference_line(line: dict, lines: list[dict], tol: float = 1.5) -> bool:
    """Whether a line is only a note number (or a range of them) printed in a row's note column: a
    line on the same baseline that carries words starts to its left, no other bare number shares
    the baseline (a row of several is a row of figures, which this does not judge), and the page
    prints amounts in columns to its RIGHT — a note column stands between the captions and the
    figures. A lone number that is the rightmost thing on its table is that row's figure, not a
    reference: Changjiang Pharma 2024 (sheet 173) prints the useful lives '土地使用权  50',
    '专利权  20', '软件  5' in a one-column table, and taken as references they left that notes
    page no note evidence, so the decode read sheets 145-182 (the company's equity statement and 33
    notes pages) as other matter. See `_features`.

    …AND IT STANDS OUTSIDE EVERY FIGURE COLUMN. A number set in the x-span of an amount printed on
    the rows around it is that column's figure — a lone count under '450,000.00' ('境内会计师事务所审计
    年限  4', Hyperstrong 2024 sheet 112), or the last digit of an amount wrapped onto the next line
    of a narrow equity-statement column ('1,108,589.8' / '5', sheets 146 and 150) — and taken for a
    reference it was dropped from the page's text, and sheet 152 lost its statement. A note column
    stands apart from the figure columns, so Mukand's '1' and '2 - 53' still are references."""
    if "x0" not in line or not _NOTE_REFERENCE.match(line["text"].strip()):
        return False
    y, x0 = float(line.get("y", 0.0)), float(line["x0"])
    x1 = float(line.get("x1", x0))
    row = [other for other in lines if other is not line and "x0" in other
           and abs(float(other.get("y", 0.0)) - y) <= tol]
    if any(_NOTE_REFERENCE.match((other.get("text") or "").strip()) for other in row):
        return False
    if not any(float(other["x0"]) < x0 - tol
               and re.search(r"[A-Za-z一-鿿]{2,}", other.get("text") or "") for other in row):
        return False
    amounts = [other for other in lines if other is not line and "x0" in other
               and _AMOUNT_TEXT.match((other.get("text") or "").strip())
               and re.search(r"[.,]", other.get("text") or "")]
    # The rows around it: within three line heights above or below.
    near = 3.0 * max(float(line.get("size") or 0.0), 8.0)
    if any(abs(float(other.get("y", 0.0)) - y) <= near
           and float(other["x0"]) <= x1 + tol and float(other.get("x1", other["x0"])) >= x0 - tol
           for other in amounts):
        return False
    return any(float(other["x0"]) > x1 + tol for other in amounts)


def _printed_folio(lines: list[dict], page_h: float) -> str | None:
    """The page's own printed page number, if it prints one.

    Read from the margins only, bottom preferred, because that is where a folio is set and because
    the further in the search reaches the more of the statement it can mistake for one. A year is
    never a folio — an annual report has no page 2025 — and that one exclusion is what keeps a
    column heading in the top margin from being read as the page number.
    """
    if not page_h:
        return None
    best: tuple[int, float, str] | None = None
    for line in lines:
        hit = _folio_line(line, page_h)
        if hit is not None and (best is None or hit[:2] < best[:2]):
            best = hit
    return best[2] if best else None


# How many of a page's own opening lines count as "the top". A statement continuation puts its
# folio, running header and column band there — six lines covers "191 | Annual Report … | 2025 |
# 2024 | Notes | HK$'000 | HK$'000" — and a note puts its numbered heading first.
_TOP_LINES = 7

# AN APPENDIX TO THE NOTES, by its label: "Appendix I: Corporate structure of the Group" (Repsol
# sheet 98), "Attachment 1" over MediaTek's table of financing provided to others (sheet 124),
# "Annex 2". A roman numeral may carry a letter ("Appendix IA" is part of Appendix I).
_APPENDIX_WORD = r"(?:appendix|annex|attachment)"
_APPENDIX_LABEL = re.compile(rf"\b(?i:{_APPENDIX_WORD})\s+([IVXL]{{1,5}}|\d{{1,2}})([A-Z])?\b")
_APPENDIX_HEADING = re.compile(
    rf"^\s*(?i:({_APPENDIX_WORD}))\s+([IVXL]{{1,5}}|\d{{1,2}})([A-Z])?(?:\s*[:.\-–—]\s*\S.*|\s*\.?)$")
# Where an appendix prints its label: the page's top band.
_APPENDIX_BAND = 0.3


def _appendix_key(word: str, numeral: str) -> str:
    return f"{word.lower()} {numeral.upper()}"


def _appendix_heading(lines: list[dict], page_h: float) -> str | None:
    """The appendix label this page is headed by, in its top band, else None."""
    for line in lines:
        if float(line.get("y", 0.0)) > _APPENDIX_BAND * (page_h or 1.0):
            continue
        text = (line.get("text") or "").strip()
        m = _APPENDIX_HEADING.match(text) if len(text) <= 120 else None
        if m and not _on_a_figure_row(line, lines):
            return _appendix_key(m.group(1), m.group(2))
    return None


# An appendix of ANOTHER document: "see Appendix II of the 2025 consolidated Management Report"
# (Repsol sheet 30) names the management report's appendix, not one of the notes'.
_OF_ANOTHER_REPORT = re.compile(
    r"\s*(?:of|to|in)\s+(?:the\s+)?[^.;\n]{0,40}?\b(?:report|review|statement\s+of\s+non[\s-]"
    r"financial)\b", re.I)


def _appendices_cited(text: str) -> list[str]:
    """The appendix labels a page's text names ("see Appendix IA" names Appendix I), not an
    appendix of another report (`_OF_ANOTHER_REPORT`)."""
    out = set()
    for m in _APPENDIX_LABEL.finditer(text or ""):
        if _OF_ANOTHER_REPORT.match(text, m.end()):
            continue
        word = re.match(r"\w+", text[m.start():]).group(0)
        out.add(_appendix_key(word, m.group(1)))
    return sorted(out)
_LIST_NUMBER = re.compile(r"^\s*(\d{1,2})[.)、]\s*\S")


def _list_numbers(lines: list[dict]) -> list[int | None]:
    """The leading item number of each line ("4. Provision …" -> 4), None where it has none."""
    out: list[int | None] = []
    for line in lines:
        m = _LIST_NUMBER.match(line.get("text") or "")
        out.append(int(m.group(1)) if m else None)
    return out


def _in_a_numbered_list(k: int, numbers: list[int | None]) -> bool:
    """Whether line ``k`` is an item of a numbered list: the next numbered line is the next number,
    or the one before it the number before, with at most one unnumbered line between (a wrapped
    caption)."""
    n = numbers[k]
    if n is None:
        return False
    for step, want in ((1, n + 1), (-1, n - 1)):
        j, gap = k + step, 0
        while 0 <= j < len(numbers) and numbers[j] is None and gap < 2:
            j, gap = j + step, gap + 1
        if 0 <= j < len(numbers) and numbers[j] == want:
            return True
    return False


# A NOTE'S NUMBER, as its heading prints it: "5. Revenue", "Note 12 Leases", "2.13. Capital" (the
# note is 2), "13 Provisions", or "5." on a line of its own beside its title (ICTSI). A
# heading-shaped line, not a figure row, a date or a period.
_NOTE_NUMBER = re.compile(
    r"^\s*(?:note\s+)?(\d{1,2})(?:\.\d{1,2})*(?:[.):]?\s+(?:[–—-]\s*)?[A-Z\u3400-\u9fff]|\.\s*$)")


def _note_numbers(lines: list[dict], page_h: float) -> list[int]:
    """The note numbers this page's headings print, in reading order — see `_NOTE_NUMBER`."""
    out: list[int] = []
    for line in lines:
        text = (line.get("text") or "").strip()
        m = _NOTE_NUMBER.match(text)
        if (not m or _DATE_LINE.match(text) or _folio_line(line, page_h) is not None
                or re.match(rf"^\s*\d{{1,2}}\s+(?:{_MONTH}|weeks?|months?|years?)\b", text, re.I)
                or not _looks_like_heading(text) or _on_a_figure_row(line, lines)):
            continue
        out.append(int(m.group(1)))
    return out


def _opens_with_note_heading(lines: list[dict]) -> bool:
    """Whether a page OPENS as a note: a numbered note heading among its first lines.

    Not anywhere on the page. A statement's continuation page is full of note REFERENCES ("6(d)")
    and of rows that begin with a figure, and asking whether the page contains a numbered heading
    somewhere answers a different question than whether it starts one.
    """
    seen = 0
    numbers = _list_numbers(lines)
    for k, line in enumerate(lines):
        text = (line.get("text") or "").strip()
        if not text or _RUNNING_HEADER.search(text):
            continue
        # A COLUMN'S DATE IS NOT A NOTE NUMBER: "31 December" over each figure column of a balance
        # sheet reads as `_NUMBERED_HEADING` (a number and a word). Air Astana's equity-and-
        # liabilities table, the right half of sheet 119, opens with it twice, and was read as a
        # note.
        if (_NUMBERED_HEADING.match(text) and not _DATE_LINE.match(text)
                and not (_AMOUNT_LINE.search(text) or _on_a_figure_row(line, lines))):
            # A NUMBERED LIST IS A STATEMENT'S ROWS, not a note's heading: a CAS income statement
            # continues on a page that opens "4. Provision for credit impairment …" / "5. Cash flow
            # hedging reserve" / "6. Translation reserve" (Moutai sheet 83). A note's heading is
            # followed by its text or its table, never at once by the next number.
            if _in_a_numbered_list(k, numbers):
                seen += 1
                continue
            # A NUMBERED ROW THAT PRINTS ITS FIGURES IS A STATEMENT'S ROW, not a note's heading
            # (lane A, numbered-captions-read-as-note-headings) ...
            if any(_NUMBERED_HEADING.match((other.get("text") or "").strip())
                   and (_AMOUNT_LINE.search(other.get("text") or "")
                        or _on_a_figure_row(other, lines))
                   for other in lines[:_TOP_LINES * 2]):
                # …and a numbered line with no figure among numbered rows that print theirs is one
                # of those rows, nil this year (Moutai sheet 81).
                seen += 1
                continue
            return True
        seen += 1
        if seen >= _TOP_LINES:
            return False
    return False


# A line that is only a date: "31 December", "31 December 2025", "31 Dec. 2025", "December 31, 2025".
_DATE_LINE = re.compile(
    r"^\s*(?:\d{1,2}(?:st|nd|rd|th)?\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
    r"(?:,?\s+(?:19|20)\d{2})?|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+"
    r"\d{1,2}(?:st|nd|rd|th)?(?:,?\s+(?:19|20)\d{2})?)\s*$", re.I)


def _opens_with_zh_note_heading(lines: list[dict]) -> bool:
    """Whether a page OPENS with a CJK numbered note heading — see `_ZH_NUMBERED_HEADING`.

    The same top-zone rule `_opens_with_note_heading` applies, and for the same reason its docstring
    gives: a statement's continuation page is full of note REFERENCES and of rows beginning with a
    figure, so asking whether the page CONTAINS such a heading somewhere answers a different
    question than whether it starts one.
    """
    seen = 0
    for line in lines:
        text = (line.get("text") or "").strip()
        if not text or _RUNNING_HEADER.search(text):
            continue
        if _ZH_NUMBERED_HEADING.match(text):
            return True
        seen += 1
        if seen >= _TOP_LINES:
            return False
    return False


# A US 10-K's NOTES RUN TO THEIR LAST NOTE, AND NO FURTHER. Two reading rules, both switched on only
# when `services.regime.is_us_10k_filing` says so (`_features(us_10k=...)`), because the HKEX,
# mainland and Indian corpus was measured without them and does not print either shape.
#
# 1. A 10-K HEADS A NOTE "Note 6 – Consolidated Financial Statement Details" (Apple) or
#    "Note 15.    Information about Segments" (Alphabet). Neither is a `_NUMBERED_HEADING`: that
#    pattern is case-sensitive, so its "note" never matches "Note", and it wants whitespace after
#    the number, not a dash. So `note_heading` never fired on a 10-K's own note headings, and a
#    notes page carried no evidence but its figure density. Measured on Apple's FY2025 10-K:
#    pages 40-50 — Notes 4 (continued) to 13, property, plant and equipment, the financial statement
#    details, income taxes, leases, debt, equity, share-based compensation, commitments, segments —
#    were decoded OTHER. A prose page scores PRE +1.0 against NOTES 0.0, and eleven of them paid
#    NOTES -> PRE's 10.0 once and were out of the notes. No request could be shown any of them.
#    The pattern needs the WORD "Note", a number and a separator before the title, so the 7,419
#    figures that relaxing `_NUMBERED_HEADING` once moved (its comment above) are not in reach of it.
#
# 2. THE BACK OF A 10-K — Items 9 to 16, Parts III and IV, the signatures, the exhibits filed with it
#    — is not a note, and a page that OPENS with one of those headings says so. Measured: Alphabet's
#    pages 89-98 (Item 9 to the signature block) were NOTES, because NOTES -> PRE costs 10.0 and ten
#    prose pages only just pay it; Apple's exhibits (21.1 subsidiaries, 23.1 consent, the 31.1 / 31.2
#    / 32.1 certifications) were NOTES too, because a certification's numbered paragraphs ("2. Based
#    on my knowledge, …") read as numbered note headings. The page is read as narrative, as an
#    auditor's report is. Asked of the page's opening lines only, as `_opens_with_note_heading`
#    is: a note that cites "Exhibit 10.1" or "Part II, Item 8" in its body is still a note, and a
#    10-K that prints its statements on F-pages after Part IV still reaches them — the rule is
#    about the page carrying the heading, not about what follows it.
_US_10K_NOTE_HEADING = re.compile(r"^\s*note\s+\d{1,3}[A-Z]?\s*[.:–—\-]\s*[A-Za-z]", re.I)
_US_10K_BACK_PART = re.compile(
    r"^\s*(?:item\s+(?:9[a-c]?|1[0-6])\s*[.:]"
    r"|part\s+(?:iii|iv)\b"
    r"|signatures?\s*$"
    r"|exhibit\s+\d{1,3}(?:\.\d{1,3})?\s*$)", re.I)


def _opens_a_10k_back_part(lines: list[dict]) -> bool:
    """Whether a page OPENS with a heading of a 10-K's back part — see `_US_10K_BACK_PART`. The same
    opening-lines window `_opens_with_note_heading` reads, for the same reason."""
    seen = 0
    for line in lines:
        text = (line.get("text") or "").strip()
        if not text:
            continue
        if _US_10K_BACK_PART.match(text):
            return True
        seen += 1
        if seen >= _TOP_LINES:
            return False
    return False




def _page_lines(page) -> tuple[list[dict], float]:
    """Lines as (text, y, size, bold), top-down. Read from the span dict rather than plain text
    because a title's position and weight are evidence the decode uses."""
    from app.services.pdf_extract import _dir_rotation, unshift_spans

    height = float(getattr(page.rect, "height", 0.0) or 0.0)
    try:
        data = page.get_text("dict")
    except Exception:  # noqa: BLE001 — a damaged page still yields plain text below
        data = None
    lines: list[dict] = []
    if data:
        # a font whose codes are shifted by 29 is read decoded (`pdf_extract.unshift_spans`)
        unshift_spans((sp for block in data.get("blocks", []) for line in block.get("lines", [])
                       for sp in line.get("spans") or []), page)
        for block in data.get("blocks", []):
            for line in block.get("lines", []):
                spans = line.get("spans") or []
                text = "".join(s.get("text", "") for s in spans).strip()
                if not text:
                    continue
                size = max((float(s.get("size", 0.0)) for s in spans), default=0.0)
                bold = any("bold" in str(s.get("font", "")).lower() for s in spans)
                box = line.get("bbox", (0, 0, 0, 0))
                # x, the line's far edge and its writing direction are kept so a 2-up spread can
                # be read one printed page at a time (`_spread_units`), a half printed sideways
                # in its own reading frame; nothing else reads them.
                lines.append({"text": text, "y": float(box[1]), "size": size, "bold": bold,
                              "x0": float(box[0]), "x1": float(box[2]), "y1": float(box[3]),
                              "rot": _dir_rotation(line.get("dir")),
                              "chars": sum(len(s.get("text", "")) for s in spans)})
        lines.sort(key=lambda l: l["y"])
        # A PAGE READ UPRIGHT DOES NOT READ ITS SIDEWAYS MARGIN TEXT — the stamp, ribbon or tab
        # strip `pdf_extract.in_side_margin` describes. Singtel's right-edge tab "Overview" fell
        # between the two lines of a statement title and the title matched no statement.
        width = float(getattr(page.rect, "width", 0.0) or 0.0)
        from app.services.pdf_extract import in_side_margin, margin_only_sideways

        if _half_rotation(lines) == 0 and width and margin_only_sideways(
                [((l["x0"], l["y"], l["x1"], l["y1"]), int(l["rot"] or 0), int(l["chars"] or 0))
                 for l in lines], width):
            lines = [line for line in lines
                     if not (line["rot"] not in (0, 360) and width
                             and in_side_margin((line["x0"], line["y"], line["x1"], line["y1"]),
                                                width))]
    if not lines:
        raw = page.get_text("text") or ""
        lines = [{"text": s.strip(), "y": float(i), "size": 0.0, "bold": False}
                 for i, s in enumerate(raw.splitlines()) if s.strip()]
    return lines, height


# A TITLE SET AS A TYPOGRAPHIC BLOCK — two to four lines of one type size, one under the other in
# one column — is one title, whatever is printed BESIDE it. `_page_lines` orders a page's lines by
# height alone, so the lines of another column fall between a block's lines and break every join
# `_title_candidates` makes: Ahold Delhaize prints "Consolidated" / "income statement" in a left
# margin column with "52 weeks ended" / "December 28," between them at the right (sheets 211-215:
# no P&L, OCI, equity or cash-flow page was a face); Grupo Bimbo prints "Consolidated Statements
# of" / "Financial Position" with a margin banner's "INTEGRATED" / "ANNUAL" / "REPORT" between them
# (sheets 11-14); Astra prints the English title right-aligned beside the Indonesian one (sheet
# 426); Nornickel puts its date on the title's second line ("… income statement for" / "the years
# ended 31 december 2025, 2024 and 2023", sheets 138-141), which leaves the first line a sentence
# fragment. A block starts on a title-zone line set bold or larger than the page's body text, and
# takes the lines below it that share its column (they overlap it across the page) and its size,
# each starting within `_BLOCK_GAP` sizes of the last; every prefix of it is offered, and its date
# phrase is cut (`_without_date_tail`). Asked only where no other candidate named a statement.
_BLOCK_MAX_LINES = 4
_BLOCK_MAX_CHARS = 160
_BLOCK_TOP = 0.40
_BLOCK_GAP = 2.2
_BLOCK_SIZE_TOL = 0.12


def _x_overlap(a: dict, b: dict) -> bool:
    """Whether two lines share a column: they overlap across the page by half the shorter one."""
    try:
        ax0, ax1, bx0, bx1 = (float(a["x0"]), float(a["x1"]), float(b["x0"]), float(b["x1"]))
    except (KeyError, TypeError, ValueError):
        return False
    shorter = min(ax1 - ax0, bx1 - bx0)
    return shorter > 0 and min(ax1, bx1) - max(ax0, bx0) >= 0.5 * shorter


def _block_title_candidates(zone: list[dict], lines: list[dict], page_h: float) -> list[dict]:
    """The title-block joins of a page (see `_BLOCK_MAX_LINES`), as candidates whose
    ``printed_as`` is the block's first line — the line that locates the title on the page."""
    if not zone or "x0" not in zone[0]:
        return []
    sizes = sorted(float(l.get("size") or 0.0) for l in lines if l.get("size"))
    if not sizes:
        return []
    body = sizes[len(sizes) // 2]
    top = (page_h or 0.0) * _BLOCK_TOP
    out: list[dict] = []
    for start in zone:
        size = float(start.get("size") or 0.0)
        if not size or not _looks_like_heading(start["text"]):
            continue
        if not (start.get("bold") or size >= 1.15 * body):
            continue
        parts, last = [start], start
        for nxt in lines:
            y = float(nxt.get("y", 0.0))
            if nxt is start or y <= float(last.get("y", 0.0)):
                continue
            if top and y > top:
                break
            if not _x_overlap(start, nxt):
                continue                      # another column, printed beside the block
            nsize = float(nxt.get("size") or 0.0)
            if (abs(nsize - size) > _BLOCK_SIZE_TOL * size
                    or y - float(last.get("y", 0.0)) > _BLOCK_GAP * size):
                break
            parts.append(nxt)
            last = nxt
            if len(parts) >= _BLOCK_MAX_LINES:
                break
        # Every prefix, and every run that starts on a later line of the block: a block can be a
        # section heading over the title. Ahold Delhaize sets "Parent company" / "financial
        # statements" / "Income statement" as one block (sheet 280), and the whole block is too
        # long for the statement's name to cover, so the parent's income statement was read as
        # notes. The heading above stays the page's (`_PARENT_HEADING` reads it).
        for s in range(len(parts)):
            for n in range(s + (2 if s == 0 else 1), len(parts) + 1):
                text = " ".join(part["text"].strip() for part in parts[s:n])
                if len(text) > _BLOCK_MAX_CHARS:
                    break
                title = _without_date_tail(text)
                if title:
                    out.append({**parts[s], "text": title, "printed_as": parts[s]["text"]})
                elif _looks_like_heading(text):
                    out.append({**parts[s], "text": text, "printed_as": parts[s]["text"]})
    return out


def _zone_rows(zone: list[dict]) -> list[str]:
    """The title zone's lines printed at one height joined into one row — "24." and "JOINT
    VENTURES (Cont'd)" are two lines of one heading (Singtel idx 202)."""
    ordered = sorted(zone, key=lambda line: float(line.get("y", 0.0)))
    return [text for _y, text in _rows_of(ordered)]


def _a_notes_page_heading(zone: list[dict], lines: list[dict], page_h: float) -> bool:
    """Whether a page's heading says it is a note: a note's own heading in the title zone, a page
    that OPENS with a numbered note heading ("8. FINANCIAL AND OPERATING RESULTS", Orlen sheet 33)
    or the notes' running header, also when it is set over two lines with a margin tab between
    ("NOTES TO THE" / "Overview" / "FINANCIAL STATEMENTS", Singtel). A statement's name part-way
    down such a page heads a table of that note, not a statement."""
    rows = _zone_rows(zone)
    if any(_note_heading_line(row.strip()) for row in rows):
        return True
    if _opens_with_note_heading(lines) or any(_NUMBERED_HEADING.match(row) for row in rows[:3]):
        return True
    texts = [" ".join(rows)] + [c["text"] for c in _block_title_candidates(zone, lines, page_h)]
    return any(re.search(p, t, re.I) for p in _NOTES_BANNER for t in texts)


_PAGE_REFERENCE = re.compile(r"^\d{1,3}$")
_CONTENTS_ROWS = 6


def _a_list_of_page_references(lines: list[dict], tol: float = 1.5) -> bool:
    """Whether the page is a list of entries with their page numbers and prints no amount — a
    contents page without the word "Contents". Nestlé's parent accounts open with one (sheet 121):
    "197 | Income statement for the year ended", "198 | Balance sheet as at December 31, 2025",
    "199 | Notes to the annual accounts", "1. Accounting policies" … A statement prints amounts,
    and its rows are a caption and two figures or more, not an entry and one page number."""
    if any(_AMOUNT_LINE.search(l["text"]) or _DOT_GROUPED.search(l["text"]) for l in lines):
        return False
    rows: list[list[str]] = []
    last_y: float | None = None
    for line in sorted(lines, key=lambda l: float(l.get("y", 0.0))):
        y = float(line.get("y", 0.0))
        if last_y is not None and abs(y - last_y) <= tol and rows:
            rows[-1].append(line["text"].strip())
        else:
            rows.append([line["text"].strip()])
        last_y = y
    listed = sum(1 for row in rows if len(row) == 2
                 and sum(bool(_PAGE_REFERENCE.match(c)) for c in row) == 1
                 and any(len(re.findall(r"[A-Za-z\u3400-\u9fff]", c)) >= 3 for c in row))
    return listed >= _CONTENTS_ROWS


def _statement_names(cands: list[dict], coverage: float | None = None) -> set[str]:
    """Every statement any one of ``cands`` names on its own (the contents-page count)."""
    names: set[str] = set()
    for cand in cands:
        name, _combined, _title, _ambig = _resolve_statement([cand], coverage=coverage)
        if name:
            names.add(_STATEMENT_ALIAS.get(name, name))
    return names


def _features(index: int, lines: list[dict], page_h: float, text: str, *,
              dated_titles: bool = True, us_10k: bool = False) -> PageFeat:
    f = PageFeat(index=index)
    printed = lines                        # every line, as `text` joins them
    nav = _navigation_strip(lines)
    if nav:
        lines = [line for line in lines if id(line) not in nav]
    zone = _title_zone(lines)
    f.title_lines = [l["text"] for l in zone]
    cands = _title_candidates(zone)
    if dated_titles:
        cands += _dated_title_candidates(zone)
    # A dated candidate's text is the title alone; the line it was printed as is what locates it.
    printed_as = {c["text"]: c["printed_as"] for c in cands if c.get("printed_as")}

    # Not a piece of a sentence (`_prose_fragment`), nor a line printed under a note's own heading:
    # read one printed page at a time, a note set in narrow columns offers its prose and its table
    # captions to the title zone — "Statement of Profit and Loss. The amortised", or "Balance Sheet"
    # heading a deferred-tax table under "Note 18 : Income Taxes (Contd.)" on Asian Paints.
    cands = [c for c in cands if not _prose_fragment(c["text"])]
    f.statement, f.oci_combined, title, f.title_ambig = _resolve_statement(cands)
    if f.statement is None:
        # A TITLE SPLIT OVER LINES UNDER A HEADING LINE OF ITS OWN — see `_title_candidates`.
        later = [c for c in _title_candidates(zone, every_start=True)
                 if not _prose_fragment(c["text"])]
        f.statement, f.oci_combined, title, f.title_ambig = _resolve_statement(later)
    if f.statement is None:
        # A TITLE SET AS A BLOCK IN ITS OWN COLUMN — see `_BLOCK_MAX_LINES`. Asked after the joins
        # from every line of a run, which join lines in height order whatever column they are in,
        # so a title another column's lines fall between is read only here.
        block = [c for c in _block_title_candidates(zone, lines, page_h)
                 if not _prose_fragment(c["text"])]
        printed_as.update({c["text"]: c["printed_as"] for c in block})
        f.statement, f.oci_combined, title, f.title_ambig = _resolve_statement(block)
    if f.statement is not None and _under_a_note_heading(zone, title, printed_as):
        f.statement, title = None, None
    if f.statement is None:
        f.statement, f.oci_combined, title, f.title_ambig = _mid_page_statement(
            lines, zone, dated_titles=dated_titles)
        if f.statement is not None and _a_notes_page_heading(zone, lines, page_h):
            # below a "Note <n> :" heading, a statement's name is a caption inside the note
            f.statement, title = None, None
        if dated_titles and title is not None and title not in printed_as:
            printed_as.update({c["text"]: c["printed_as"] for c in _dated_title_candidates(lines)})
    # A CONTENTS PAGE NAMES EVERY STATEMENT, and the guard in `_resolve_statement` counted them per
    # call: once in the title zone, once below it. CNQ's contents (sheet 57) listed three in its
    # zone and two below it, and the two passed; Türk Telekom's (sheet 1) had one in its zone. So
    # the names are counted over the whole page, and a page headed "Table of Contents" is front
    # matter whatever it lists.
    # The heading alone is not enough: a 10-K prints a "Table of Contents" link at the top of every
    # page, its statements' too. A page headed so is a contents page when it lists two statements
    # or more, or prints no amount at all (its numbers are page numbers).
    names = (_statement_names(cands + [dict(l) for l in lines if _looks_like_heading(l["text"])],
                              coverage=_MID_PAGE_TITLE_COVERAGE)
             if f.statement is not None or any(_CONTENTS_HEADING.search(l["text"]) for l in zone)
             else set())
    headed = any(_CONTENTS_HEADING.search(l["text"]) for l in zone)
    f.contents = bool((headed and (len(names) >= 2
                                   or not any(_AMOUNT_LINE.search(l["text"]) for l in lines)))
                      or (f.statement is not None and len(names) >= _MAX_DISTINCT_TITLES)
                      or (f.statement is not None and _a_list_of_page_references(lines)))
    if f.contents:
        f.statement, title = None, None
    joined = " ".join(f.title_lines)
    # `_REPORT_SECTION` against the TITLE ZONE alone — a running header is printed there, and a
    # genuine note's body may discuss management's analysis without belonging to that section.
    # The page's own words, the navigation tabs left out (`_navigation_strip`): a tab naming the
    # Directors' Report is on every page of the filing, its statements' too.
    prose = text if not nav else "\n".join(line["text"] for line in lines)
    f.narrative = bool(_NARRATIVE.search(joined) or _NARRATIVE.search(prose[:1500])
                       or _REPORT_SECTION.search(joined) or _SUMMARY_PAGE.search(joined)
                       or f.contents or _NOT_A_TEMPLATE_STATEMENT.search(joined)
                       # a 10-K's Items 9-16, Parts III-IV, signatures and exhibits
                       or (us_10k and _opens_a_10k_back_part(lines)))
    if f.narrative:
        # The auditor's report names every statement it audited, in bold, in the top band; a
        # management discussion prints the name of every statement it discusses.
        f.statement, title = None, None
    f.matched_title = title
    if title is not None and page_h:
        located = printed_as.get(title, title)
        hit = next((line for line in lines if line["text"].strip() == located), None)
        if hit is not None:
            f.matched_title_y = float(hit["y"]) / page_h
            # Anything with an AMOUNT above the title belongs to the statement that was running
            # before it. Page chrome is excluded by `_AMOUNT_LINE` itself rather than by a second
            # running-header test: the folio, the report year and the period caption all carry
            # digits and none of them carries a figure.
            f.amounts_above_title = any(
                _printed_before(line, hit) and _AMOUNT_LINE.search(line["text"])
                for line in lines)
            # …and whether the page ENDS in another one. Asked of every titled page, top-zone or
            # mid-page alike, because both can be followed by a second statement's title.
            name, closing, closing_y = _closing_statement(lines, zone, float(hit["y"]),
                                                          dated_titles=dated_titles)
            if name:
                f.closing_statement, f.closing_title = name, closing
                f.closing_title_y = closing_y / page_h
    f.strong_title = f.statement is not None

    # …also when the banner is set over two lines with a margin tab between them ("NOTES TO THE" /
    # "Overview" / "FINANCIAL STATEMENTS", Singtel's notes): the title-block join reads it whole.
    # NOT A SENTENCE THAT CITES THE NOTES: "… in accordance with Note 4. and Note 5. of the Notes
    # to the Consolidated Financial Statements" (ČEZ's EU taxonomy annex, sheet 433) is prose about
    # the notes, printed in a title zone (`_A_CITATION`).
    # …NOR A LINE THAT POINTS TO THE NOTES BY THEIR NUMBERS: Mukand's statements close with
    # "Notes forming part of Consolidated Financial Statements  2 - 53" in the note column, a
    # reference under the last row (sheet 181, the cash flow's second page), not a notes banner.
    f.notes_banner = any(not _A_CITATION.search(t[:m.start()][-40:])
                         and not _A_NOTE_RANGE.match(t[m.end():])
                         for p in _NOTES_BANNER
                         for t in [joined] + [c["text"] for c in
                                              _block_title_candidates(zone, lines, page_h)]
                         for m in re.finditer(p, t, re.I))
    # THE FOLIO IS NOT A NOTE NUMBER. `_NUMBERED_HEADING` is searched over the page's text with its
    # lines joined, so a folio printed on a line of its own and followed by the running footer
    # read as one: "66\nVIVO ENERGY MAURITIUS LIMITED" is "66 VIVO…" to the pattern, and it fired
    # on 103 of Vivo's 105 printed pages, the only match on 48 of them — +2.5 to NOTES and -3.0 to
    # FACE on the cover and the strategic report. The margin folio (`_folio_line`) is left out of
    # the text the two note tests read, and nothing else is: the pattern itself is unchanged (see
    # `_ZH_NUMBERED_HEADING` for why widening or narrowing it is not done lightly).
    #
    # MEASURED OVER THE 31 TEST FILINGS, rules only, against the same code without it. No page
    # verdict of the five reference filings moves, and no figure moves but IndiGo's. What does,
    # every page of it one that was notes (or other) on this match:
    #   IndiGo — its report pages (sheets 49-132) are no longer notes, so sheet 49 (printed 47), an
    #     MD&A page with a "Balance sheet" heading, is no longer the standalone balance sheet ahead
    #     of them, and the year "2024" in a sentence there is no longer read into other non-current
    #     assets: total non-current assets 654,343 and total assets 1,159,139, as the standalone
    #     balance sheet prints them (sheet 152), and its non-current-assets check passes.
    #   Hindustan Unilever (23 sheets, printed 32-102) and Gamma Civic (sheets 40-42) — front
    #     matter no longer notes; Gamma's sheet 46 right half (printed 91), the six columns of the
    #     group equity statement carried across the fold, continues that statement.
    #   Phoenix Beverages — the cover is no longer a face. The left half of the five-year summary
    #     (sheet 29, printed 56) becomes a face naming no statement, the sheet's verdict is its
    #     first face half's, and so the summary is no longer read as the profit or loss. A side
    #     effect, not a reading that a summary is no statement (see `_merge_spread_units`).
    #   Lai Sun — its five-year summary (sheets 54-55, printed 53-54) becomes a face naming no
    #     statement. A face naming none is not read (`page_reading._is_target`), and the whole-PDF
    #     plan is the same (98 + 98 pages, and the same 12 asked alone).
    #
    # …NOR IS A NOTE REFERENCE PRINTED IN A ROW'S NOTE COLUMN. Mukand 2024-25 closes each face with
    # "Material Accounting Policies  1" and "Notes forming part of … Financial Statements  2 - 53",
    # the numbers in the note column to the right of the captions. The page's lines put the '1'
    # before its caption, so the text read "1\nMaterial Accounting Policies" — note 1's heading to
    # both note tests. On the consolidated cash flow's untitled second sheet (181) that was all the
    # note evidence there was, and the page was read as notes: its financing activities (net cash
    # used (85.76) / (152.33)) and its closing cash were lost. A bare number with a caption on its
    # own baseline that STARTS TO ITS LEFT is that row's reference; a heading's number is printed
    # before its title, and a number on a line of its own keeps counting as it did.
    body = text
    dropped = [line for line in printed if _folio_line(line, page_h) is not None
               or _note_reference_line(line, printed)]
    if dropped:
        body = "\n".join(line["text"] for line in printed
                          if not any(line is d for d in dropped))
    f.note_heading = (bool(_NUMBERED_HEADING.search(body))
                      or _opens_with_zh_note_heading(lines)
                      # "Note 6 – …" / "Note 15.    …" — see `_US_10K_NOTE_HEADING`
                      or (us_10k and any(_US_10K_NOTE_HEADING.match(line["text"])
                                         for line in lines))) and not f.strong_title
    f.note_one = bool(_NOTE_ONE.search(body)) and not f.strong_title
    f.note_numbers = _note_numbers(lines, page_h)
    f.appendix = _appendix_heading(lines, page_h)
    f.cites = _appendices_cited(text)
    f.blank = _blank_or_prose(lines, page_h) == "blank"
    f.statement_contents = _a_statements_contents_page(lines) or _a_list_of_page_references(lines)
    folio = _printed_folio(printed, page_h)
    try:
        f.folio = int(str(folio or "").split("|")[0].strip())
    except ValueError:
        f.folio = None
    f.header_keys = tuple(k for k in (_header_key(t) for t in f.title_lines[:3]) if k)
    body_lines = [line["text"] for line in lines
                  if line["text"].strip() and _folio_line(line, page_h) is None]
    f.body_keys = tuple(_line_key(t) for t in body_lines)
    f.long_body_keys = tuple(_line_key(t) for t in body_lines
                             if len(_HAN_CHAR.findall(t)) >= 8 or len(t.split()) >= 6)
    f.backmatter = bool(_BACKMATTER.search(joined))
    # A section's own heading names it on any page; the running text of the title zone only on a
    # page that is not itself a note's — "… described in the Sustainability Statement chapter" is
    # note 2's prose on OMV Petrom's sheet 218 (it opens "2. EFFECTS OF CLIMATE CHANGE …"), and
    # the opening paragraph of ČEZ's sustainability report on its sheet 322.
    headings = "\n".join(t for t in f.title_lines
                          if _looks_like_heading(t) and not _prose_fragment(t))
    every = "\n".join(f.title_lines)
    f.late_backmatter = bool(
        any(rx.search(t) for rx in (_LATE_BACKMATTER, _AFTER_THE_NOTES)
            for t in (headings, headings.replace("\n", " ")))
        or (not f.note_heading and not f.note_one
            and any(rx.search(t) for rx in (_LATE_BACKMATTER, _AFTER_THE_NOTES)
                    for t in (every, every.replace("\n", " "))))
        # …or its DISPLAY HEADING does, set over lines or pushed below the title zone
        # (`_display_heading_names_a_late_section`)…
        or _display_heading_names_a_late_section(lines, page_h)
        # …or the section says it is not audited: "(part of the Annual review – not audited)"
        # (Novo Nordisk, sheets 113-115). The notes are audited.
        or any(_NOT_AUDITED.search(t) for t in f.title_lines
               if _looks_like_heading(t) or t.strip().startswith("(") or len(t.split()) <= 8))
    f.notes_header = any(re.search(p, t, re.I) for p in _NOTES_HEADER
                         for t in [joined] + [c["text"] for c in
                                              _block_title_candidates(zone, lines, page_h)])
    # WHICH IS PRINTED FIRST, the notes' banner or a later section's heading, when the title zone
    # prints both. The page's own heading comes first: Eni's "Annex to the notes on consolidated
    # financial statements" (sheet 422) lists the auditor's report among its contents below it,
    # and BHP's "Independent auditor's report to the members" (sheet 195) quotes "… and notes to
    # the financial statements" in its opinion paragraph below it.
    if f.notes_banner and f.late_backmatter:
        banner_at = _first_zone_line(f.title_lines, [re.compile(p, re.I) for p in _NOTES_BANNER])
        late_at = _first_zone_line(f.title_lines, [_LATE_BACKMATTER, _AFTER_THE_NOTES])
        f.banner_first = banner_at is None or late_at is None or banner_at <= late_at

    tokens = text.split()
    f.numeric_density = (sum(1 for t in tokens if _NUM_TOKEN.fullmatch(t)) / len(tokens)
                         if tokens else 0.0)

    if not f.statement:
        for c in cands:
            t = c["text"]
            if _TITLE_NEGATIVE.search(t) or len(t) > 120:
                continue
            if _TITLE_HINT.search(t):
                f.unmapped.append(t)

    why: dict = {}
    f.scope, f.scope_columns = _scope_of(title, lines, page_h, why=why)
    f.scope_rule = why.get("rule")
    return f


# ------------------------------------------------------------------ spreads ---
# AN INDIAN INTEGRATED REPORT IS PUBLISHED AS 2-UP SPREADS: one landscape PDF page carries two
# printed pages, each with its own title. Read as one page, the classifier gave it ONE statement.
# Asian Paints' PDF page 184 prints the standalone Balance Sheet on the left and the standalone
# Statement of Profit and Loss on the right; it was filed as a profit-and-loss page, so the
# balance-sheet requests carried no standalone block and the standalone balance-sheet rows were sent
# inside the profit-and-loss one. Its consolidated balance sheet continues on the right half of the
# same page ("(Contd.)"), and an accounting-policy half beside a statement half took the statement.
#
# So a page `page_spread.page_fold` calls a spread is classified as its two halves, in reading order
# (left, then right), through the same features and the same decode as any page — a half IS a
# printed page. The page keeps one verdict for every reader that asks by page index (its first face
# half's), and records both halves under `evidence["spread"]` for `pdf_extract`, which reads each
# face half as its own batch with its own statement, entity and column headings, and a notes half
# with the notes reader. `page_fold` is inert on a portrait page, so no single-page filing moves.
def _spread_fold(page) -> tuple[float | None, str | None]:
    """Where a landscape page is cut in two, as a fraction of its width, and why: `"pages"` for a
    2-up spread's fold, `"tables"` for two tables printed side by side on one printed page
    (`page_spread.page_split`); `(None, None)` for a page read whole."""
    from app.services import page_spread
    from app.services.pdf_extract import _native_words, text_rotation

    try:
        rot = text_rotation(page)
        if rot not in (0, 360):
            if not _mixed_rotation(page):
                return None, None
            # A SHEET WITH AN UPRIGHT HALF AND A SIDEWAYS HALF is cut as it lies; each half is then
            # turned by its own angle (`_half_rotation`, `_sideways_half`).
            rot = 0
        w, h = float(page.rect.width), float(page.rect.height)
        return page_spread.page_split(_native_words(page, w, h, rotation=rot), w, h, rot)
    except Exception:  # noqa: BLE001 — a page that cannot be measured is read whole
        return None, None


# A LANDSCAPE SHEET WHOSE TWO HALVES ARE DRAWN AT DIFFERENT ANGLES. Edita 2024 prints its
# comprehensive income upright beside the 2024 part of its equity statement set sideways (sheet 84),
# and the 2023 part sideways beside the start of its cash flow upright (sheet 85). The sheet's angle
# is decided by weight (`pdf_extract.text_rotation`), so each was read as one rotated page and the
# upright half was lost: no comprehensive income, no operating cash flow. Mixed when each half of
# the sheet is dominated by another angle and the upright one is at least `_MIXED_SHARE` of the
# characters; a page printed sideways whole, with only its folio and running header upright, is not.
_MIXED_SHARE = 0.2


def _mixed_rotation(page) -> bool:
    from app.services.pdf_extract import _dir_rotation, _text_lines

    width, height = float(page.rect.width or 0.0), float(page.rect.height or 0.0)
    if not width or width <= height:
        return False
    weights: dict[tuple[int, int], int] = {}
    for line in _text_lines(page):
        chars = sum(len(sp.get("text", "")) for sp in line.get("spans", []))
        box = line.get("bbox") or (0, 0, 0, 0)
        side = 0 if (box[0] + box[2]) / 2 < width / 2 else 1
        key = (_dir_rotation(line.get("dir")) % 360, side)
        weights[key] = weights.get(key, 0) + chars
    total = sum(weights.values())
    if not total or sum(v for (r, _s), v in weights.items() if r == 0) < _MIXED_SHARE * total:
        return False
    lead = [max((r for r, s in weights if s == side), key=lambda r: weights[(r, side)], default=None)
            for side in (0, 1)]
    return None not in lead and lead[0] != lead[1] and 0 in lead


def _printed_before(line: dict, title: dict) -> bool:
    """Whether ``line`` is printed above ``title`` as the page reads.

    ON A PAGE PRINTED SIDEWAYS, "above" is not a smaller y. The sheet's y runs across the printed
    page, so the lines with a smaller y stand beside the title, not over it. Chemplast Sanmar's
    statements of changes in equity are printed sideways whole, title at the top as they read; on
    the sheet the title stood at 44% of the height with the share-capital table's figures to one
    side, so the cash flow on the page before was recorded as running above it. `pdf_extract`
    split the page there, and "Balance at March 31" (158,109,574 shares, 79.06) was read as a
    cash-flow row and swept into other financing, which the financing check then put out by twice
    each. Read as `_sideways_half` reads a half: down the page once it is turned upright, from the
    sheet's left edge for text that runs up it (90), from its right edge for text that runs down
    it (270), and among the lines drawn at the title's angle only."""
    rot = int(title.get("rot") or 0)
    if rot == 90:
        return int(line.get("rot") or 0) == rot and float(line["x0"]) < float(title["x0"])
    if rot == 270:
        return int(line.get("rot") or 0) == rot and float(line["x1"]) > float(title["x1"])
    return line["y"] < title["y"]


def _half_rotation(lines: list[dict]) -> int:
    """The writing direction most of a half's text is drawn in (`pdf_extract.text_rotation`'s
    sense), weighted by characters so the half's upright running header cannot outvote its body."""
    weights: dict[int, int] = {}
    for line in lines:
        rot = int(line.get("rot") or 0)
        weights[rot] = weights.get(rot, 0) + int(line.get("chars") or len(line.get("text") or ""))
    return max(weights, key=lambda r: weights[r]) if weights else 0


def _sideways_half(lines: list[dict], lo: float, hi: float, page_h: float,
                   rot: int) -> tuple[list[dict], float]:
    """A half printed sideways, in its own reading frame: `(lines, height)`.

    The lines drawn at the half's angle only — its upright running header and folio are a
    quarter-turn from the body, as on a page printed sideways whole (`pdf_extract._native_words`)
    — with `y` measured down the printed page as it reads once turned upright, which on the sheet
    runs across the half: from its left edge for text that runs up the sheet (90), from its right
    edge for text that runs down it (270). The half's height is the half's width."""
    out = []
    for line in lines:
        if int(line.get("rot") or 0) != rot:
            continue
        x0, x1 = float(line["x0"]), float(line["x1"])
        top, bottom = float(line["y"]), float(line.get("y1", line["y"]))
        if rot == 90:
            y, rx0, rx1 = x0 - lo, page_h - bottom, page_h - top
        else:
            y, rx0, rx1 = hi - x1, top, bottom
        out.append({**line, "y": y, "x0": rx0, "x1": rx1, "rot": 0})
    out.sort(key=lambda line: line["y"])
    return out, hi - lo


def _spread_units(pdf, pages: list, cache: list, texts: list, *, log=None):
    """`(pages, cache, texts, spreads)` with every spread page replaced by its two halves.

    `spreads` maps a page's index to `(fold, number_of_halves, rotations)`. A half's lines are the
    lines whose centre lies on its side of the fold; a half holding no line is dropped.

    A HALF MAY BE PRINTED SIDEWAYS ON AN UPRIGHT SHEET. JSW Steel's integrated report 2024-25,
    sheet 219: the standalone statement of changes in equity is set a quarter-turn on the left
    page, beside the cash flow printed upright on the right. The sheet reads upright, so the half's
    title was never a line of its title zone; the half was decoded as a face with no title and
    took the statement before it, profit and loss, and its movements were read as P&L and OCI
    lines (other income -190, OCI items 301 / 208 and -890). Such a half is read in its own
    reading frame (`_sideways_half`), as a page printed sideways whole already is, and its angle
    is recorded (`rotations`) for `pdf_extract`, which reads its words the same way."""
    out_pages, out_cache, out_texts, spreads = [], [], [], {}
    for page_src, (lines, height), text in zip(pages, cache, texts):
        fold, layout = (_spread_fold(pdf[page_src.index]) if lines and "x0" in lines[0]
                        else (None, None))
        width = float(pdf[page_src.index].rect.width or 0.0)
        halves = []
        if fold is not None and width:
            cut = fold * width
            left = [line for line in lines if (line["x0"] + line["x1"]) / 2 < cut]
            right = [line for line in lines if (line["x0"] + line["x1"]) / 2 >= cut]
            halves = [(half, bounds) for half, bounds in ((left, (0.0, cut)),
                                                           (right, (cut, width))) if half]
        if len(halves) < 2:
            out_pages.append(page_src)
            out_cache.append((lines, height))
            out_texts.append(text)
            continue
        rotations = []
        for half, (lo, hi) in halves:
            rot = _half_rotation(half)
            half_h = height
            # THE FOLIO IS PRINTED UPRIGHT, at the foot of the sheet, even beside a half set a
            # quarter-turn: it is read off the half's own lines BEFORE they are turned. Read in the
            # turned frame the folio is no longer in a margin band, and the half had none —
            # Asian Paints' sheet 254 prints 506 under its sideways left half, and that half, then
            # the sheet, took the right page's 507.
            unit = page_src.model_copy(deep=True)
            # TWO TABLES SIDE BY SIDE ARE ONE PRINTED PAGE, so both halves carry the page's one
            # folio wherever it is printed: Air Astana prints "116" at the top left of sheet 117,
            # over the left table only, and the right table is on page 116 too.
            unit.printed_page = (_printed_folio(half, height)
                                 or (_printed_folio(lines, height) if layout == "tables" else None))
            if rot in (90, 270):
                half, half_h = _sideways_half(half, lo, hi, height, rot)
                if log:
                    log(f"classify:page={page_src.index}:spread_half_sideways"
                        f"({_SIDES[len(rotations)]},rotation={rot})")
            else:
                rot = 0
            rotations.append(rot)
            out_pages.append(unit)
            out_cache.append((half, half_h))
            out_texts.append("\n".join(line["text"] for line in half))
        spreads[page_src.index] = (fold, len(halves), tuple(rotations), layout or "pages")
    if spreads and log:
        log(f"classify:spread_pages={len(spreads)} (each half read as a printed page)")
    return out_pages, out_cache, out_texts, spreads


_SIDES = ("left", "right")

# A PERIOD HEADING: a short line naming a year — "31st March, 2025", "As at 31 March 2024",
# "Year ended 31st March, 2025". Read only in the top of a half, where a statement's column band is.
# A year — or the words a VAS statement heads its value columns with instead: "Ending balance |
# Beginning balance" over the balance sheet, "Current year | Previous year" over the income
# statement and the cash flow (Vinhomes, sheets 89-92, whose right halves carry no title and were
# read as notes: total assets, the investing and financing totals and both cash balances).
_PERIOD_HEADING = re.compile(r"\b(?:19|20)\d{2}\b|\b(?:ending|beginning)\s+balance\b"
                             r"|\b(?:current|previous)\s+year\b", re.I)
_BAND_TOP = 0.30
_BAND_LINE_CHARS = 40


def _period_band(lines: list[dict], height: float) -> frozenset[str]:
    """The period headings printed in the top of a page or half, normalised."""
    top = (height or 0.0) * _BAND_TOP
    return frozenset(" ".join((line.get("text") or "").lower().split())
                     for line in lines
                     if (not top or float(line.get("y") or 0.0) <= top)
                     and len((line.get("text") or "").strip()) <= _BAND_LINE_CHARS
                     and _PERIOD_HEADING.search(line.get("text") or ""))


_FOOTNOTE_MARK = re.compile(r"\((\d{1,2})\)\s*$")
_FOOTNOTE_HEADING = re.compile(r"^\s*\((\d{1,2})\)\s+\S")


def _caption_and_figures(lines: list[dict], tol: float = 1.5) -> list[tuple[str, str]]:
    """Each printed row as ``(caption, figures)``: the lines at one height left to right, the ones
    with letters joined as the caption, the rest as the figures with every space removed (so
    "2 065  2 157" and "2 065 2 157" read alike)."""
    rows: list[tuple[float, list[dict]]] = []
    for line in sorted(lines, key=lambda l: float(l.get("y", 0.0))):
        y = float(line.get("y", 0.0))
        if rows and abs(rows[-1][0] - y) <= tol:
            rows[-1][1].append(line)
        else:
            rows.append((y, [line]))
    out = []
    for _y, row in rows:
        row.sort(key=lambda l: float(l.get("x0", l.get("x", 0.0)) or 0.0))
        cap = " ".join(l["text"].strip() for l in row if _LETTERS.search(l["text"] or ""))
        figs = "".join("".join(l["text"].split()) for l in row
                       if not _LETTERS.search(l["text"] or ""))
        out.append((cap, figs))
    return out


_LETTERS = re.compile(r"[^\W\d_]")


def _breaks_down_rows_of(right: list[dict], left: list[dict]) -> bool:
    """Whether a spread's right half is the BREAKDOWN of rows of its left half, printed beside it:
    Nokia's cash flow (sheet 202) prints "Adjustments, total(1)" and "Change in net working
    capital(2)" on the left, and on the right two tables headed "(1) Adjustments" and "(2) Change
    in net working capital", each closing with a "Total" row equal in every column to that row.
    Read as the statement's continuation, their rows were counted in operating cash flow a second
    time. Every table on the right must close so (one at least), under a heading that repeats the
    left row's footnote marker. A real continuation (Novo Nordisk sheet 83, the financing
    activities) has no such total."""
    marked = {}
    for cap, figs in _caption_and_figures(left):
        m = _FOOTNOTE_MARK.search(cap)
        if m and figs:
            marked.setdefault(m.group(1), set()).add(figs)
    if not marked:
        return False
    heading, matched, totals = None, 0, 0
    for cap, figs in _caption_and_figures(right):
        h = _FOOTNOTE_HEADING.match(cap)
        if h and not figs:
            heading = h.group(1)
            continue
        if re.fullmatch(r"\s*total\s*", cap, re.I) and figs:
            totals += 1
            if heading is not None and figs in marked.get(heading, set()):
                matched += 1
            heading = None
    return totals >= 1 and matched == totals


def _continue_on_the_facing_half(pages: list, feats: list, cache: list, spreads: dict,
                                 log=None) -> int:
    """THE RIGHT HALF OF A SPREAD CONTINUES ITS LEFT HALF'S STATEMENT when it prints the same
    column band and nothing of its own. Returns how many halves were taken.

    An Indian integrated report prints a statement across the two pages of a spread and titles
    only the first. Measured on Hindustan Unilever's 2024-25 report: the standalone and the
    consolidated balance sheet each print ASSETS on the left page and EQUITY AND LIABILITIES on the
    right, the statement of profit and loss its other comprehensive income, total comprehensive
    income and earnings per share on the right, the cash flow its financing activities on the
    right. Each right page re-prints the left page's column band — "Particulars | Note | As at
    31st March, 2025 | As at 31st March, 2024" — and no title, so it was classified as notes, and
    every line printed on it was missing from the run: equity, both liability sections, profit
    attributable, total comprehensive income and every financing line, for both entities.

    `_reclaim_statement_continuations` cannot take these. It asks for a face page on BOTH sides
    and for consecutive page numbers, and the two halves of a spread share one; the cash flow's
    right half is followed by the notes.

    THE VETOES ARE THE ONES A REAL NOTE TRIPS: a title of its own (a second statement, as Laurus
    and Asian Paints print side by side), the notes running header, a numbered note heading at the
    top. And the right half must re-print the left half's period headings — the band is what
    makes it the same table, where the notes beside a statement's last page head their own
    tables, if at all, differently.
    """
    taken = 0
    for pos in range(len(pages) - 1):
        left, right = pages[pos], pages[pos + 1]
        if left.index not in spreads or right.index != left.index:
            continue
        if left.kind is not PageKind.FACE or not left.statement or right.kind is PageKind.FACE:
            continue
        f = feats[pos + 1]
        if f.notes_banner or f.strong_title or f.matched_title:
            continue
        lines, height = cache[pos + 1]
        if _opens_with_note_heading(lines):
            continue
        if _breaks_down_rows_of(lines, cache[pos][0]):
            if log:
                log(f"classify:page={right.index}R:breakdown_of_facing_rows(kept {right.kind.value})")
            continue
        band = _period_band(lines, height)
        if spreads[left.index][3:4] == ("tables",):
            # ONE PRINTED PAGE IN TWO TABLES: the running header crosses the cut, so a line of it
            # lands in each half's band ("… UCB Integrated Annual Report 2025 192" on the right).
            # The right table continues the left one when it heads its columns with the same years.
            years = set(_PERIOD_HEADING.findall(" ".join(band)))
            if len(years) < 2 or not years <= set(
                    _PERIOD_HEADING.findall(" ".join(_period_band(*cache[pos])))):
                continue
        elif len(band) < 2 or not band <= _period_band(*cache[pos]):
            continue
        # THE STATEMENT THE LEFT HALF ENDS IN, not the one it opens with: UCB's sheet 191 prints its
        # comprehensive income at the top of the left table and its balance sheet from mid-way,
        # carried on into the right table (`_closing_statement`).
        closing = (left.evidence or {}).get("closing_statement")
        right.kind = PageKind.FACE
        right.statement = closing or left.statement
        right.scope = ((left.evidence or {}).get("scope_after_closing_title") or left.scope
                       if closing else left.scope)
        right.scope_columns = list(left.scope_columns or [])
        evidence = dict(right.evidence or {})
        evidence.update({"state": _FACE, "continues_facing_half": True,
                         "scope_reason": ({"entity": left.scope, "rule": "facing_half",
                                           "from_page": left.index}
                                          if left.scope is not None
                                          else {"entity": None, "rule": "unresolved",
                                                "why": "untitled"})})
        right.evidence = evidence
        taken += 1
        if log:
            log(f"classify:page={right.index}R:right_half_continues({left.statement},"
                f"{left.scope or '-'})")
    return taken


def _merge_spread_units(whole_pages: list, whole_cache: list, units: list, spreads: dict, *,
                        log=None) -> list:
    """Fold each spread's halves back onto its page and return the pages, in order.

    The page takes its first FACE half's verdict (else its first notes half's, else its first);
    `evidence["spread"]` keeps every half, which is what `pdf_extract` reads a face spread by.

    EACH HALF KEEPS ITS OWN FOLIO (``printed_page``, read off the half's own upright lines in
    `_spread_units`), and the sheet's is its first half's that prints one. Read off the whole
    sheet, the folio was
    whichever of the two sat nearer the edge — the left page's on Vivo Energy Mauritius (both at
    y=820.7, the left first), the right page's on Gamma Civic — and every figure on the sheet cited
    it. A reader that knows where on the sheet a figure is asks its half instead
    (`services.page_spread.folio_at`, `statement_at`, `statements_on`)."""
    by_index: dict[int, list] = {}
    for unit in units:
        by_index.setdefault(unit.index, []).append(unit)
    for page, (lines, height) in zip(whole_pages, whole_cache):
        if page.index not in spreads:
            continue
        halves = by_index.get(page.index) or []
        fold = spreads[page.index][0]
        rotations = tuple(spreads[page.index][2]) + (0,) * len(halves)
        # THE FIRST FACE HALF, EVEN ONE THAT NAMES NO STATEMENT — and a sheet whose verdict names
        # none is not read as a face (`page_reading._is_target`). Left so on purpose, for now: the
        # two sheets in the test filings where it decides anything are front-matter summaries with
        # a statement title on their right half (Laurus Labs' sheet 59, "- Balance Sheet", printed
        # 117; Phoenix Beverages' sheet 29, its five-year summary, printed 57), and taking the named
        # half as the lead would read both as statements. That a summary is no statement is the
        # classifier's to say, not this choice's.
        # ONE PRINTED PAGE SET IN TWO TABLES HAS ONE ENTITY (review R3). Novo Nordisk 2025 prints
        # "Financial statements of the parent company" over the left table of sheet 124 (p.125):
        # the left half read as the company's, the right half — its balance sheet, under the same
        # heading — named no entity and was read on the consolidated basis, so the parent's
        # liabilities went into the Group's other current assets (total current assets 408,186
        # against a printed 172,453). Where the two tables are one printed page and only one
        # names an entity, the other is that entity's too.
        one_page = (spreads[page.index][3] if len(spreads[page.index]) > 3 else "pages") == "tables" \
            or len({u.printed_page for u in halves if u.printed_page}) == 1
        named = {u.scope for u in halves if u.kind is PageKind.FACE and u.scope}
        if one_page and len(named) == 1 and "mixed" not in named:
            entity = next(iter(named))
            for u in halves:
                if u.kind is PageKind.FACE and not u.scope:
                    u.scope = entity
                    if log:
                        log(f"classify:page={page.index}:spread_scope_carried({entity})")
        lead = (next((u for u in halves if u.kind is PageKind.FACE), None)
                or next((u for u in halves if u.kind is PageKind.NOTES), None) or halves[0])
        page.kind, page.statement, page.scope = lead.kind, lead.statement, lead.scope
        page.scope_columns = list(lead.scope_columns or [])
        page.classification_confidence = lead.classification_confidence
        page.classification_evidence = list(lead.classification_evidence or [])
        page.printed_page = (next((u.printed_page for u in halves if u.printed_page), None)
                             or _printed_folio(lines, height))
        page.evidence = dict(lead.evidence or {})
        page.evidence["spread"] = {
            "fold": round(float(fold), 4),
            # "pages": a 2-up spread, two printed pages; "tables": one printed page set in two
            # tables side by side (`page_spread.page_split`). Folios differ only for "pages".
            "layout": spreads[page.index][3] if len(spreads[page.index]) > 3 else "pages",
            "halves": [{"side": side, "kind": u.kind.value, "statement": u.statement,
                        "scope": u.scope, "scope_columns": list(u.scope_columns or []),
                        "printed_page": u.printed_page,
                        "evidence": dict(u.evidence or {}),
                        **({"rotation": rot} if rot else {})}
                       for side, u, rot in zip(_SIDES, halves, rotations)]}
        if log and any(u.kind is PageKind.FACE for u in halves):
            log(f"classify:page={page.index}:spread("
                + ",".join(f"{side}={u.kind.value}:{u.statement or '-'}:{u.scope or '-'}"
                           f":p{u.printed_page or '?'}"
                           for side, u in zip(_SIDES, halves)) + ")")
    return whole_pages


# ------------------------------------------------------------------ decode ---
# States, in document order. PRE and POST both surface as OTHER; they are separate states because
# what may follow them differs — front matter can become a face, back-matter should not.
_PRE, _FACE, _NOTES, _POST = "pre", "face", "notes", "post"
_STATES = (_PRE, _FACE, _NOTES, _POST)

# Cost of leaving state A for state B. Zero is "expected in a filing"; a large number is "possible,
# but the evidence had better be strong". NOTES → FACE is the load-bearing one: at 3.0 a genuine
# face title after the notes can win, which is how a Company-only balance sheet printed past note 40
# is recovered — the fixed region walk this replaces made that transition impossible.
_TRANSITION: dict[tuple[str, str], float] = {
    (_PRE, _PRE): 0.0, (_PRE, _FACE): 0.0, (_PRE, _NOTES): 1.0, (_PRE, _POST): 6.0,
    (_FACE, _FACE): 0.0, (_FACE, _NOTES): 0.0, (_FACE, _POST): 4.0, (_FACE, _PRE): 8.0,
    (_NOTES, _NOTES): 0.0, (_NOTES, _POST): 0.0, (_NOTES, _FACE): 3.0, (_NOTES, _PRE): 10.0,
    (_POST, _POST): 0.0, (_POST, _NOTES): 6.0, (_POST, _FACE): 6.0, (_POST, _PRE): 10.0,
}


def _emission(f: PageFeat, state: str) -> float:
    """How well this page's own evidence fits one state. Deliberately coarse: the decode's job is to
    combine weak local signals with document order, not to be certain page by page."""
    dense = 1.0 if f.numeric_density >= 0.18 else 0.0
    if state == _FACE:
        s = 6.0 if f.strong_title else 0.0
        s += dense
        s -= 6.0 if f.narrative else 0.0
        s -= 4.0 if f.notes_banner else 0.0
        s -= 3.0 if (f.note_heading or f.note_one) else 0.0
        s -= 4.0 if f.backmatter else 0.0
        return s
    if state == _NOTES:
        s = 6.0 if f.notes_banner else 0.0
        s += 4.0 if f.note_one else 0.0
        s += 2.5 if f.note_heading else 0.0
        s += dense * 0.5
        s -= 4.0 if f.strong_title else 0.0
        s -= 5.0 if f.narrative else 0.0
        s -= 4.0 if f.backmatter else 0.0
        return s
    if state == _POST:
        return 6.0 if f.backmatter else -2.0
    # PRE: prose, or simply nothing that looks like a statement or a note.
    s = 1.0
    s += 2.0 if f.narrative else 0.0
    s -= 3.0 if f.strong_title else 0.0
    s -= 3.0 if f.notes_banner else 0.0
    s -= 1.0 if dense else 0.0
    return s


def _notes_follow_the_face(path: list[str], log=None, feats: list | None = None) -> list[str]:
    """THE ORDERING INVARIANT: no notes page precedes the face of the statements.

    A filing states its statements and then explains them. The notes to the financial statements
    are printed AFTER the face — always — so a page decoded as NOTES before any face page has been
    seen is not a note, whatever its own evidence looked like.

    The evidence that produces such a page is real and common: the numbered-heading feature
    (``note_heading``) fires on any "1. …" / "2. …" run, and front matter is full of them —
    a contents page, an auditor's report with numbered paragraphs, a corporate-information page,
    a financial-highlights page quoting statement titles. The decode weighs those against document
    order, but PRE -> NOTES costs only 1.0, so a strong enough numbered-heading page ahead of the
    statements can enter the notes state early. Everything after it then reads as notes-or-later,
    because NOTES -> FACE costs 3.0.

    THIS IS NOT THE SAME CLAIM AS "the face never follows the notes", which would be false: an
    HKEX filing prints the Company's own balance sheet PAST note 40, and recovering that page is
    what the NOTES -> FACE transition exists for. Only the FIRST face page is anchored here —
    anything after it is left exactly as the decode left it.

    Fail-open, and the reason matters: with no face page anywhere, this cannot know where the face
    would have been, and a document that really is only notes pages (a notes section uploaded on
    its own) would lose every one of them. So the layer does nothing and says so, rather than
    emptying the notes index to satisfy an invariant it cannot locate.

    Corrected to PRE (served as OTHER) rather than to FACE: the page's own evidence did not look
    like a statement — that is why the decode did not choose FACE for it — so the only thing this
    invariant licenses is refusing the notes reading, never asserting a statement.

    There is a second effect worth naming. ``seen_notes`` in the stage below drives
    ``repeat_after_notes``, which is what makes an untitled face page read as the COMPANY's
    statement rather than the Group's. A spurious notes page in the front matter set that flag
    before the first statement was even reached, so the Group's own balance sheet could be read as
    the Company's re-presentation of it. Anchoring the notes to the face fixes that too.
    """
    # THE ANCHOR MUST BE A PAGE THAT LOOKS LIKE A STATEMENT, not merely one the decode called FACE.
    #
    # Opening the path in FACE is free — `_decode` gives PRE and FACE the same opening score — and
    # it SAVES the 1.0 that `(_PRE, _NOTES)` costs, so once the front matter carries enough note
    # evidence the cheapest path becomes "FACE on page 1, NOTES from page 2". That anchors this
    # invariant at index 0 and leaves every front-matter page in the notes. Measured on a 287-page
    # CAS filing whose MD&A is itself full of numbered subsections: `other` fell from 68 pages to 6
    # and a hundred pages of narrative, governance and segment tables were handed to the note
    # extractor.
    #
    # `strong_title` is the right test because it is the evidence this function already reasons
    # about: it may refuse a notes reading but never assert a statement, so the page it anchors to
    # has to be one that asserted itself. Fail open to the previous behaviour when no feats are
    # given or no face page carries a title — a filing whose statements are untitled still has its
    # notes anchored by the decode's own first face page, which beats not anchoring at all.
    titled = None
    if feats:
        titled = next((i for i, st in enumerate(path)
                       if st == _FACE and i < len(feats)
                       and getattr(feats[i], "strong_title", False)), None)
    first_face = titled if titled is not None else next(
        (i for i, s in enumerate(path) if s == _FACE), None)
    if first_face is None:
        if _NOTES in path and log:
            log("classify:notes_before_face=kept(no_face_page_in_filing)")
        return path
    moved = [i for i in range(first_face) if path[i] == _NOTES]
    if not moved:
        return path
    out = list(path)
    for i in moved:
        out[i] = _PRE
    if log:
        labels = _unit_labels(path, feats)
        shown = [labels[i] for i in moved]
        log(f"classify:notes_before_face=[{', '.join(shown)}]->other"
            f"(first_face={labels[first_face]})")
    return out


# THE STATEMENT BLOCK. A filing prints its statements together — the income statement, the
# balance sheet, the equity statement and the cash flow, one after another — and every other page
# that names one of them is ABOUT it: a management report's discussion, a summary, a highlights
# page, a note's table. Lexical tests catch the wordings they know ("summary", "comments on"); this
# is the structure they all share, and it needs no wording at all.
#
# A BLOCK is a stretch of FACE pages, at most `_BLOCK_SLACK` other pages apart, whose titles name
# `_BLOCK_STATEMENTS` different statements or more. A FACE run outside every block that names only
# statements a block already prints is a second printing of them:
#   * BEFORE the first block it is front matter — a summary or the management report's tables
#     (CLP's "at a Glance" spread, sheet 16; OMV Petrom's directors' report, sheets 45-46; stc's
#     MD&A, sheets 82-83; ADNOC Gas' CFO's statement, sheet 17; Equinor's 20-F Item 5, sheet 32) —
#     and is read as other. The Company's own statements never come there: they follow the
#     Group's, in the block or after the notes.
#   * AFTER a block, inside the notes, it is a note's table when its title names the SAME entity
#     the block printed — "Consolidated Balance Sheet" of a Deed of Cross Guarantee's Closed Group
#     (BHP note 36, sheet 187), the restated "Consolidated Income Statement 2024" of an IFRS 5 note
#     (OMV note 4, sheets 392-393), a comparative note's "Consolidated statement of financial
#     position as at 31 December 2024" (stc note 48, sheet 150). A title naming no entity there is
#     left to `_scope_of`'s past-the-notes rule (the HKEX Company statement of financial position),
#     and the cash-flow supplement a CAS filing prints in its notes keeps its own rule
#     (`_cf_supplement_extent`).
# Nothing moves on a filing with no block (its statements were not found as three or more), so
# the rule fails open.
_BLOCK_STATEMENTS = 3
_BLOCK_SLACK = 2
_SUPPLEMENT_WORDING = re.compile(r"补充资料|補充資料|supplement", re.I)


def _statement_blocks(path: list[str], feats: list) -> list[tuple[int, int]]:
    """``(first, last)`` positions of each statement block on the decoded path."""
    spans: list[tuple[int, int]] = []
    n, i = len(path), 0
    while i < n:
        if path[i] != _FACE:
            i += 1
            continue
        last_face, gap, k = i, 0, i + 1
        while k < n:
            if path[k] == _FACE:
                # A STATEMENT THE BLOCK HAS ALREADY PRINTED, WITH ANOTHER PRINTED AFTER IT, PRINTED
                # AGAIN does not extend the block: a block prints each statement once, in its order,
                # and a statement's own continuation follows it directly. Equinor's note 2 (sheet
                # 83, right half) restates the "Consolidated balance sheet" after the cash flow that
                # closes the block, and LATAM's note 1 (sheet 12) prints a subsidiary's "Statement
                # of financial position". Read as part of the block, each was a group balance sheet.
                name = _STATEMENT_ALIAS.get(getattr(feats[k], "statement", None) or "",
                                            getattr(feats[k], "statement", None))
                if name:
                    seen = [_STATEMENT_ALIAS.get(feats[m].statement, feats[m].statement)
                            for m in range(i, k)
                            if path[m] == _FACE and getattr(feats[m], "statement", None)]
                    if name in seen and name != seen[-1]:
                        break
                last_face, gap = k, 0
            else:
                gap += 1
                if gap > _BLOCK_SLACK:
                    break
            k += 1
        names = {_STATEMENT_ALIAS.get(feats[m].statement, feats[m].statement)
                 for m in range(i, last_face + 1)
                 if path[m] == _FACE and getattr(feats[m], "statement", None)}
        if len(names) >= _BLOCK_STATEMENTS:
            spans.append((i, last_face))
        i = last_face + 1
    return spans


def _a_lone_statement_in_the_notes(i: int, j: int, names: set, titled: list[int], feats: list,
                                   notes_at: list[int]) -> bool:
    """Whether the FACE run ``i..j`` is ONE statement printed among the notes with no entity of
    its own — a note's table under a statement's name, not a statement.

    A note names the statement its figures go to: a lease note's "Amounts recorded in the income
    statement" table (BHP sheet 168), a tax note's "Income statement" row (AstraZeneca 146), a note
    headed "16. Cash flow statement" (Nestlé 79-81), "per statement of cash flows" (Sasol 127). Past
    the notes, a plain title used to make such a page the PARENT's statement (`_scope_of`'s
    repeat_after_notes), and its rows were read as a standalone profit or loss. A parent prints its
    statements as a SET — at least two of them, one after another — and says whose they are in a
    title, a heading or a column heading (`f.scope`). So a run is a note's table when it presents
    one statement only, none of its pages names the company, and notes are printed both before it
    (after the statement block) and after it."""
    if len(names) != 1:
        return False
    if any(getattr(feats[m], "scope", None) == "company" for m in titled):
        return False
    return any(k < i for k in notes_at) and any(k > j for k in notes_at)


def _second_printings_are_not_faces(path: list[str], feats: list, *, log=None) -> list[str]:
    """See `_BLOCK_STATEMENTS`: a FACE run outside every statement block that re-prints a block's
    statements is front matter before the first block and a note after one."""
    if not feats or len(feats) != len(path):
        return path
    blocks = _statement_blocks(path, feats)
    if not blocks:
        return path
    printed = {_STATEMENT_ALIAS.get(feats[m].statement, feats[m].statement)
               for a, b in blocks for m in range(a, b + 1)
               if path[m] == _FACE and getattr(feats[m], "statement", None)}
    inside = {m for a, b in blocks for m in range(a, b + 1)}
    notes_at = [k for k, st in enumerate(path) if st == _NOTES and k > blocks[0][0]]
    out = list(path)
    moved: list[tuple[int, int, str]] = []
    i, n = 0, len(path)
    while i < n:
        if path[i] != _FACE or i in inside:
            i += 1
            continue
        j = i
        while j + 1 < n and path[j + 1] == _FACE and j + 1 not in inside:
            j += 1
        titled = [m for m in range(i, j + 1) if getattr(feats[m], "statement", None)]
        names = {_STATEMENT_ALIAS.get(feats[m].statement, feats[m].statement) for m in titled}
        if titled and names <= printed:
            before = i < blocks[0][0]
            scopes = {_title_scope(feats[m].matched_title) for m in titled}
            if before and "company" not in scopes:
                for m in range(i, j + 1):
                    out[m] = _PRE
                moved.append((i, j, "other"))
            elif (not before and not any(_SUPPLEMENT_WORDING.search(feats[m].matched_title or "")
                                         for m in titled)
                  and (scopes == {"consolidated"} or _a_lone_statement_in_the_notes(
                      i, j, names, titled, feats, notes_at))):
                for m in range(i, j + 1):
                    out[m] = _NOTES
                moved.append((i, j, "notes"))
        i = j + 1
    if moved and log:
        labels = _unit_labels(path, feats)
        for a, b, to in moved:
            log(f"classify:second_printing={labels[a]}-{labels[b]}->{to}"
                f"(statement block at {labels[blocks[0][0]]}-{labels[blocks[0][1]]})")
    return out


def _another_entitys_set_is_not_a_face(path: list[str], feats: list, *, log=None) -> list[str]:
    """A THIRD SET OF THE SAME STATEMENTS, naming no entity, is another entity's: not a face.

    A filing presents its statements as the Group's and, at most once more, as the parent's. Square
    Pharmaceuticals (Bangladesh) prints after its own notes the full statements of three
    subsidiaries (sheets 148-169), each titled only "STATEMENT OF FINANCIAL POSITION" and so on,
    under the subsidiary's name and in its own currency. Read past the notes, every one of them was
    the parent's (`_scope_of`'s repeat_after_notes), and the standalone total assets came out at
    138.0bn against the 123.0bn the parent prints.

    A SET is a stretch of FACE pages, at most `_BLOCK_SLACK` other pages apart, that names two
    statements or more. A stretch (set or not) whose statements have each been presented by two
    earlier sets, and none of whose titled pages names its entity (`f.scope`: a title, a heading,
    a column heading), is moved to the state of the page before it — other after back matter,
    notes among the notes. A filing with two sets is untouched, and so is a set that says whose it
    is: an A+H filer's second (IFRS) set titles its statements "Consolidated"."""
    if not feats or len(feats) != len(path):
        return path
    n = len(path)
    stretches: list[tuple[int, int]] = []
    i = 0
    while i < n:
        if path[i] != _FACE:
            i += 1
            continue
        last, gap, k = i, 0, i + 1
        while k < n:
            if path[k] == _FACE:
                last, gap = k, 0
            else:
                gap += 1
                if gap > _BLOCK_SLACK or path[k] == _NOTES:
                    break
            k += 1
        stretches.append((i, last))
        i = last + 1
    shown: dict[str, int] = {}
    out, moved = list(path), []
    for a, b in stretches:
        titled = [m for m in range(a, b + 1) if path[m] == _FACE
                  and getattr(feats[m], "statement", None)]
        names = {_STATEMENT_ALIAS.get(feats[m].statement, feats[m].statement) for m in titled}
        if not names:
            continue
        # A page names its entity by its title, a heading or a column heading — not by what the
        # page prints around the title (`_OUTSIDE_RULES`): a subsidiary's own set says "… LTD. AND
        # ITS SUBSIDIARIES" in its name line as much as the parent's does, and past the notes the
        # stage does not take those rules either.
        if (all(shown.get(nm, 0) >= 2 for nm in names)
                and not any(getattr(feats[m], "scope", None)
                            and getattr(feats[m], "scope_rule", None) not in _OUTSIDE_RULES
                            for m in titled)):
            to = path[a - 1] if a > 0 and path[a - 1] != _FACE else _POST
            for m in range(a, b + 1):
                if out[m] == _FACE:
                    out[m] = to
            moved.append((a, b, to))
            continue
        if len(names) >= 2:
            for nm in names:
                shown[nm] = shown.get(nm, 0) + 1
    if moved and log:
        labels = _unit_labels(path, feats)
        for a, b, to in moved:
            log(f"classify:another_entitys_set={labels[a]}-{labels[b]}->{to}"
                "(its statements were presented twice before; no entity named)")
    return out


def _first_zone_line(title_lines: list[str], patterns: list) -> int | None:
    """The first title-zone line a pattern matches, alone or wrapped onto the next line."""
    for k, text in enumerate(title_lines):
        if any(rx.search(text) for rx in patterns):
            return k
        if k + 1 < len(title_lines):
            nxt = title_lines[k + 1]
            if any(rx.search(f"{text} {nxt}") for rx in patterns) \
                    and not any(rx.search(nxt) for rx in patterns):
                return k
    return None


def _late_backmatter_ends_the_notes(path: list[str], feats: list, *, log=None) -> list[str]:
    """A NOTES page past the first face whose own heading names a section printed after the notes
    (`_LATE_BACKMATTER`) is back matter, and so is every NOTES page after it up to the next one
    whose heading is the notes' again (the notes banner) — the sustainability statement's pages do
    not all repeat its name. Before the first face nothing moves: there the same sections are front
    matter, which the decode already reads as other."""
    if not feats or len(feats) != len(path) or _FACE not in path:
        return path
    first = path.index(_FACE)
    out, moved, inside = list(path), [], False
    for k in range(first + 1, len(path)):
        if path[k] != _NOTES:
            inside = False
            continue
        # The notes' own banner first: Eni's "Annex to the notes on consolidated financial
        # statements" (sheet 422) lists the auditor's report among the annex's contents, and is
        # the annex's first page, not the report's. But only a banner printed ABOVE the section's
        # heading: the first page of an auditor's report quotes "… and notes to the financial
        # statements" in its opinion paragraph (BHP sheet 195), under its own heading.
        if getattr(feats[k], "notes_banner", False) and getattr(feats[k], "banner_first", True):
            inside = False
        elif getattr(feats[k], "late_backmatter", False):
            inside = True
        if inside:
            out[k] = _POST
            moved.append(k)
    if moved and log:
        labels = _unit_labels(path, feats)
        log(f"classify:late_backmatter_ends_the_notes={labels[moved[0]]}..{labels[moved[-1]]}"
            f"({len(moved)} pages)")
    return out


_RESUME_RUN = 3
_RESUME_LOOKBACK = 12


def _notes_resume_after_a_gap(path: list[str], feats: list, *, log=None) -> list[str]:
    """Pages read as front matter BETWEEN two notes pages, past the first face, are notes.

    Front matter comes before the statements. Past them a page the decode put in PRE is one that
    carried no evidence of its own — a page of accounting-policy prose, a risk table, a note with
    no numbered heading on it — and PRE's own point (+1.0 against NOTES' 0.0) adds up over a long
    stretch of them until it pays the 10.0 NOTES -> PRE costs: Eni's note 1 and notes 2-8
    (sheets 294-317), Repsol's notes 5-11 (31-50), LATAM's policies (13-32), OMV Petrom's (225-243)
    and Puregold's (112-130) were read as other. The notes do not stop and start again with front
    matter between: a stretch walled in by notes pages is notes. A stretch with something else on
    either side — the auditor's report before the parent's statements, the back matter after the
    notes — is left to the decode. So is one the notes do not RESUME after: the pages after it
    must be a run of `_RESUME_RUN` notes pages or more (a stray page of the back matter read as a
    note — Square Pharma 174, ČEZ 433, Jerónimo Martins 143 — is not the notes resuming), and the
    note numbers there must not start again below those before it (ČEZ's sustainability statement
    numbers its sections from 1 again, sheet 322, after note 33)."""
    if not feats or len(feats) != len(path) or _FACE not in path:
        return path
    first = path.index(_FACE)
    out, moved = list(path), []
    i, n = first + 1, len(path)
    while i < n:
        if path[i] != _PRE:
            i += 1
            continue
        j = i
        while j + 1 < n and path[j + 1] == _PRE:
            j += 1
        # A section printed after the notes, named in the stretch, ends what can be filled: Eni's
        # annex runs to sheet 468, and its independent auditor's report opens on 469.
        late = next((k for k in range(i, j + 1) if getattr(feats[k], "late_backmatter", False)),
                    j + 1)
        if path[i - 1] == _NOTES and j + 1 < n and path[j + 1] == _NOTES:
            r = j + 1
            while r + 1 < n and path[r + 1] == _NOTES:
                r += 1
            before = [x for k in range(max(first, i - _RESUME_LOOKBACK), i) if path[k] == _NOTES
                      for x in getattr(feats[k], "note_numbers", [])]
            after = [x for k in range(j + 1, min(r, j + _RESUME_RUN) + 1)
                     for x in getattr(feats[k], "note_numbers", [])]
            restarted = bool(before and after and after[0] < max(before))
            if r - j >= _RESUME_RUN and not restarted and late > i:
                for k in range(i, late):
                    out[k] = _NOTES
                moved.append((i, late - 1))
        i = j + 1
    if moved and log:
        labels = _unit_labels(path, feats)
        for a, b in moved:
            log(f"classify:notes_resume_after_a_gap={labels[a]}-{labels[b]}->notes")
    return out


# THE NOTES END WHERE THEIR RUNNING HEADER ENDS. A filing that prints "Notes to the consolidated
# financial statements" at the head of its notes pages prints it on all of them, and the pages
# after the last one are something else: MediaTek's, Singtel's, Toyota's, Press Metal's, Infosys'
# and Petrobras' notes carry it on nearly every page, and what follows them — the supplementary
# oil and gas information, the 20-F's exhibits, the governance and shareholder sections — carries
# no note evidence a decode could stop on, so NOTES -> NOTES ran to the back cover. Asked only of a
# run that prints the header on `_HEADER_PAGES` pages or more and on at least `_HEADER_SHARE` of
# its pages up to the last one (a filing that prints it on facing pages only, every other page,
# stays above it), so a run whose header heads only its first page is not cut.
_HEADER_PAGES = 8
_HEADER_SHARE = 0.45


def _notes_end_where_their_header_ends(path: list[str], feats: list, *, log=None) -> list[str]:
    """The NOTES pages after the last page of a run that carries the notes' running header are
    back matter — see `_HEADER_PAGES`."""
    if not feats or len(feats) != len(path):
        return path
    out, moved = list(path), []
    i, n = 0, len(path)
    while i < n:
        if path[i] != _NOTES:
            i += 1
            continue
        j = i
        while j + 1 < n and path[j + 1] == _NOTES:
            j += 1
        headed = [k for k in range(i, j + 1) if getattr(feats[k], "notes_header", False)]
        if (len(headed) >= _HEADER_PAGES and headed[-1] < j
                and len(headed) >= _HEADER_SHARE * (headed[-1] - i + 1)):
            # A header printed on facing pages only is missing from every other page, the notes'
            # last one among them (Pakistan sheet 280, "44. SUBSEQUENT EVENT"): the cut starts the
            # usual step past the last header, not the page after it.
            steps = sorted(b - a for a, b in itertools.pairwise(headed))
            start = headed[-1] + max(1, steps[len(steps) // 2])
            if start <= j:
                for k in range(start, j + 1):
                    out[k] = _POST
                moved.append((start, j))
        i = j + 1
    if moved and log:
        labels = _unit_labels(path, feats)
        for a, b in moved:
            log(f"classify:notes_end_where_their_header_ends={labels[a]}-{labels[b]}->other")
    return out


# How far past the notes' last page an appendix they cite may open (`_notes_run_on_into_their_appendices`).
_APPENDIX_REACH = 6


def _notes_run_on_into_their_appendices(path: list[str], feats: list, *, log=None) -> list[str]:
    """THE APPENDICES THE NOTES CITE ARE NOTES. Repsol's notes say "see Appendix IA" and end in
    Appendix I-III (sheets 98-144); MediaTek's say "Please refer to Attachment 1" and end in its
    Attachments 1-8 (sheets 124-137). Their pages print no note heading and no notes header, so the
    decode read them as other. A stretch of other pages right after a notes run is notes from the
    notes' end when an appendix the notes cite opens within `_APPENDIX_REACH` pages of it (the
    pages before it are the last note's), up to the stretch's end, a section printed after the
    notes (`late_backmatter`) or a blank page — the back cover after Vinhomes' Appendix 1 (sheet
    131). An appendix the notes never cite — a report's own appendices — is not touched."""
    if not feats or len(feats) != len(path):
        return path
    out, moved = list(path), []
    cited: set[str] = set()
    n = len(path)
    for j in range(n):
        if path[j] == _NOTES:
            cited.update(getattr(feats[j], "cites", []) or [])
        if path[j] != _NOTES or j + 1 >= n or path[j + 1] not in (_PRE, _POST) or not cited:
            continue
        s = e = j + 1
        while e + 1 < n and path[e + 1] in (_PRE, _POST):
            e += 1
        opens = None
        for k in range(s, min(e, s + _APPENDIX_REACH) + 1):
            if getattr(feats[k], "late_backmatter", False):
                break
            if getattr(feats[k], "appendix", None) in cited:
                opens = k
                break
        if opens is None:
            continue
        end = next((k for k in range(opens + 1, e + 1)
                    if getattr(feats[k], "late_backmatter", False)
                    or getattr(feats[k], "blank", False)), e + 1)
        for k in range(s, end):
            out[k] = _NOTES
        moved.append((s, end - 1))
    if moved and log:
        labels = _unit_labels(path, feats)
        for a, b in moved:
            log(f"classify:notes_run_on_into_their_appendices={labels[a]}-{labels[b]}->notes")
    return out


_NOTES_RAN = 6


def _back_matter_does_not_reopen_the_notes(path: list[str], feats: list, *, log=None
                                           ) -> list[str]:
    """A NOTES run that starts after back matter, once the notes have run, is back matter.

    The notes follow the statements they explain: the Group's after the Group's statements, the
    parent's after the parent's. Once a notes run has ended in other pages, a later run that opens
    with no statement before it is the decode re-entering NOTES on the back matter's own numbered
    sections — ČEZ's and Jerónimo Martins' sustainability statements (sheets 322-399, 468-546),
    BHP's additional information (200-234), Ahold Delhaize's appendices. An annex to the notes
    says so on its first page — "Annex to the notes on consolidated financial statements" (Eni
    sheet 423) — and is kept."""
    if not feats or len(feats) != len(path):
        return path
    out, moved = list(path), []
    seen, i, n = False, 0, len(path)
    while i < n:
        if path[i] != _NOTES:
            i += 1
            continue
        j = i
        while j + 1 < n and path[j + 1] == _NOTES:
            j += 1
        opens = any(getattr(feats[k], "notes_banner", False) for k in range(i, min(j, i + 1) + 1))
        if seen and i > 0 and path[i - 1] in (_PRE, _POST) and not opens:
            for k in range(i, j + 1):
                out[k] = _POST
            moved.append((i, j))
        # The notes have RUN once a run of `_NOTES_RAN` pages has been read; a page or two read as
        # notes among the statements (a continuation the decode missed) is not the notes.
        seen = seen or j - i + 1 >= _NOTES_RAN
        i = j + 1
    if moved and log:
        labels = _unit_labels(path, feats)
        for a, b in moved:
            log(f"classify:back_matter_does_not_reopen_the_notes={labels[a]}-{labels[b]}->other")
    return out


def _untitled_face_inside_the_notes_is_notes(path: list[str], feats: list, *, log=None) -> list[str]:
    """A run of FACE pages that never names a statement, walled in by notes, is notes.

    A STATEMENT IS TITLED. Every real face run in a filing opens with one — `1、合并资产负债表`,
    `3、合并利润表`, `现金流量表补充资料` — and the untitled pages inside such a run are its
    continuation sheets, which is why `current` is carried forward for them. A run in which NOT ONE
    page carries a title has no statement to continue, and the per-page loop below says so by
    leaving `statement=None` on every page of it: a face page with no statement is a contradiction,
    because a face page IS a statement.

    WHAT IT COSTS TO GET THIS WRONG, measured on 000709. The decode put pages 172-198 in FACE — 27
    consecutive pages, no title on any of them, `classification_evidence` empty, margin 0.525 — and
    `(_NOTES, _FACE)` costs only 3.0, so a stretch of note tables that look like statement rows
    (a related-party transactions chapter is page after page of counterparty names and amounts)
    pulls the whole region across. Those pages then reach no notes walk at all:

        pages that produced notes: 99-160, 163-172, 200-208

    That hole covers the back half of chapter 十二 关联方及关联交易 — including the
    `（6）关联方应收应付款项` table the spec's Find 3 is authored to read — and the whole of chapters
    十三 to 十七. `sub__rp_find_3` selected zero rows on every filing for this reason, so the
    "highest of Find 1, Find 2, Find 3" rule was deciding from a sample of one.

    BOUNDED ON BOTH SIDES, deliberately, and that is what keeps this from reaching anything else.
    The same filing has three other untitled face runs — pages 6-8 in the front matter, page 80
    opening the balance-sheet run, page 92 inside the equity run — and every one of them either
    sits outside the notes region or lies within a run that IS titled. Requiring a NOTES page
    immediately before and immediately after selects 172-198 and nothing else. A filing whose
    genuine statements are untitled keeps them: they are not walled in by notes.
    """
    if not feats or len(feats) != len(path):
        return path

    def titled(i: int) -> bool:
        f = feats[i]
        return getattr(f, "matched_title", None) is not None or bool(getattr(f, "statement", ""))

    out = list(path)
    moved: list[int] = []
    i = 0
    while i < len(path):
        if path[i] != _FACE:
            i += 1
            continue
        j = i
        while j + 1 < len(path) and path[j + 1] == _FACE:
            j += 1
        walled = i > 0 and path[i - 1] == _NOTES and j + 1 < len(path) and path[j + 1] == _NOTES
        if walled and not any(titled(k) for k in range(i, j + 1)):
            for k in range(i, j + 1):
                out[k] = _NOTES
            moved.append((i, j))
        i = j + 1

    if moved and log:
        labels = _unit_labels(path, feats)
        for a, b in moved:
            log(f"classify:untitled_face_inside_notes={labels[a]}-{labels[b]}->notes"
                f"(no statement title on any of {b - a + 1} page(s))")
    return out


def _beside_a_named_face_half(m: int, path: list[str], feats: list) -> bool:
    """Whether unit ``m`` is half of a spread sheet whose other half is a face naming one."""
    side = getattr(feats[m], "side", "")
    if not side:
        return False
    o = m + 1 if side == "L" else m - 1
    same_sheet = 0 <= o < len(path) and getattr(feats[o], "index", None) == getattr(
        feats[m], "index", None)
    return same_sheet and path[o] == _FACE and bool(getattr(feats[o], "statement", None))


def _a_statement_starts_with_its_title(path: list[str], feats: list, *, log=None) -> list[str]:
    """FACE pages printed BEFORE the first title of their run are not a statement's pages.

    A statement opens with its title; the untitled pages after it are its continuation, and that is
    the only thing an untitled face page can be. One printed ahead of every title has nothing to
    continue — a remuneration table (Wärtsilä sheets 52-55), a chart page (Astra 14), a photo
    (ČEZ 133), the divider before the statements (Novo 198, Ahold 210) — and the stage below gave
    it no statement, a face page that names none and is read by nothing. It takes the state of the
    page before it: other in the front and back matter, notes inside the notes. A run walled in by
    notes is `_untitled_face_inside_the_notes_is_notes`'. The half of a spread sheet whose other
    half is a face naming a statement is left as it is: the sheet takes its first face half's
    verdict (`_merge_spread_units`), and a summary's half that names none is what keeps the sheet
    from being read as the statement the other half names (Phoenix Beverages, sheet 29)."""
    if not feats or len(feats) != len(path):
        return path
    out, moved = list(path), []
    i, n = 0, len(path)
    while i < n:
        if path[i] != _FACE:
            i += 1
            continue
        j = i
        while j + 1 < n and path[j + 1] == _FACE:
            j += 1
        k = i
        while k <= j and not getattr(feats[k], "statement", None) \
                and getattr(feats[k], "matched_title", None) is None:
            k += 1
        # …unless a face is printed just before it, across pages that are not headed as notes:
        # then it may be that statement's continuation, which `_reclaim_statement_continuations`
        # restores once the page between is known to be no note (河钢股份 000709 sheets 90-92).
        near = [m for m in range(max(0, i - 1 - _BLOCK_SLACK), i) if path[m] == _FACE]
        continued = bool(near) and not any(getattr(feats[m], "notes_banner", False)
                                           for m in range(near[-1] + 1, i))
        if (k > i and not continued
                and not any(_beside_a_named_face_half(m, path, feats) for m in range(i, k))):
            to = path[i - 1] if i > 0 else _PRE
            for m in range(i, k):
                out[m] = to
            moved.append((i, k - 1, to))
        i = j + 1
    if moved and log:
        labels = _unit_labels(path, feats)
        for a, b, to in moved:
            log(f"classify:untitled_face_before_any_title={labels[a]}-{labels[b]}->{to}")
    return out


_A_NOTE_RANGE = re.compile(r"^[\w\s]{0,30}?\s(\d{1,3})\s*(?:-|–|—|to)\s*(\d{1,3})\b")
# A banner match that follows one of these is a sentence citing the notes, not their banner.
_A_CITATION = re.compile(
    r"(?:\b(?:of|in|see|with|per|under|refer(?:red)?\s+to)\s+(?:the\s+)?"
    r"|\bnotes?\s+\d+[.,]?\s+(?:of\s+the\s+)?)$", re.I)
_NOT_AUDITED = re.compile(r"\bnot\s+audited\b|\bunaudited\b", re.I)
_STATEMENT_WORDS = re.compile(
    r"statements?\s+of\s+(?:financial\s+position|profit|comprehensive|cash|changes)"
    r"|balance\s+sheet|income\s+statement|cash\s+flows?\s+statement|changes\s+in\s+equity"
    r"|profit\s+(?:or|and)\s+loss", re.I)
# "The notes on pages 188 to 250 are an integral part of these financial statements."
_NOTES_PAGE_RANGE = re.compile(
    r"(?:notes?|disclosures)\b[^.]{0,80}?\bpages?\s+(\d{1,3})\s*(?:to|-|–|—|through)\s*(\d{1,3})\b"
    r"[^.]{0,40}?(?:\bintegral\b|\bform(?:s|ing)?\s+(?:an?\s+)?(?:integral\s+)?part\b"
    r"|\bare\s+part\b)", re.I | re.S)
_BARE_BODY_LINES = 4


def _line_key(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\d+", "#", (text or "").strip().lower()))


def _header_key(text: str) -> str | None:
    """A title-zone line as a running-header key (digits folded), or None for a line too short to
    be one: three letters at least, or a folio-like "- # -"."""
    k = _line_key(text)
    return k if len(re.findall(r"[a-z\u3400-\u9fff]", k)) >= 3 \
        or re.fullmatch(r"[-–—\s]*#[-–—\s]*", k) else None


def _display_heading_names_a_late_section(lines: list[dict], page_h: float) -> bool:
    """A section heading set in DISPLAY TYPE — at least 1.8x the page's median size, in the top half
    — names a section printed after the notes. Read whole, its lines of the same size joined:
    AstraZeneca's "Sustainability / Statement" (45 pt, sheet 205) has its contents list between
    its two lines in reading order, and Nornickel's "Glossary" (36 pt, sheet 173) is printed below
    a title zone its tab strip fills. It only feeds `late_backmatter`, which only ends a notes run
    that has started."""
    sizes = sorted(float(l.get("size") or 0.0) for l in lines if l.get("size"))
    if not sizes:
        return False
    med = sizes[len(sizes) // 2]
    big = [l for l in lines if float(l.get("size") or 0.0) >= 1.8 * med
           and float(l.get("y", 0.0)) <= 0.5 * (page_h or 1.0)]
    if not big:
        return False
    runs, cur = [], [big[0]]
    for a, b in zip(big, big[1:]):
        if abs(float(a["size"]) - float(b["size"])) <= 0.5 \
                and float(b["y"]) - float(a["y"]) <= 2.2 * float(a["size"]):
            cur.append(b)
        else:
            runs.append(cur)
            cur = [b]
    runs.append(cur)
    return any(rx.search(" ".join(l["text"].strip() for l in run))
               for run in runs for rx in (_LATE_BACKMATTER, _AFTER_THE_NOTES))


def _a_statements_contents_page(lines: list[dict], tol: float = 1.5) -> bool:
    """A contents page of a set of statements: two rows or more that name a statement beside a page
    number ("109: Statement of Profit or Loss", "281 balance sheet"), and no amount anywhere."""
    if any(_AMOUNT_LINE.search(l["text"]) or _DOT_GROUPED.search(l["text"]) for l in lines):
        return False
    hits = 0
    for _y, t in _rows_of(sorted(lines, key=lambda l: float(l.get("y", 0.0))), tol):
        if _STATEMENT_WORDS.search(t) and re.search(r"(?:^|\s)\d{1,3}(?::|\s|$)", t):
            hits += 1
    return hits >= 2


def _bare_pages(feats: list) -> list[bool]:
    """Which pages are BARE: blank (`_blank_or_prose`), with at most `_BARE_BODY_LINES` body lines
    once the lines repeated on the three pages either side (running header and footer) are left
    out, none of them long, and no note heading, notes banner or notes header. A CAS "not
    applicable" page is blank but prints its note's long heading (Sun Create 152-164), so it is not
    bare."""
    out = []
    n = len(feats)
    for k, f in enumerate(feats):
        if not getattr(f, "blank", False) or f.note_heading or f.note_one \
                or f.notes_banner or f.notes_header:
            out.append(False)
            continue
        near = set()
        for q in range(max(0, k - 3), min(n, k + 4)):
            if feats[q].index != f.index:
                near.update(feats[q].body_keys)
        body = [b for b in f.body_keys if b not in near]
        long = [b for b in f.long_body_keys if b not in near]
        out.append(len(body) <= _BARE_BODY_LINES and not long)
    return out


def _notes_end_where_their_page_range_ends(path: list[str], feats: list, texts: list[str], *,
                                           log=None) -> tuple[list[str], int | None]:
    """THE NOTES ARE WHERE THE FACE PAGES SAY THEY ARE: "The notes and disclosures on pages 188 to
    250 are an integral part of these financial statements" (CLP, every face page). Read through
    the filing's folio offset — the most common folio minus sheet among the pages inside the range
    — the range is a span of sheets. Used only when 80% of those sheets are already notes. Then the
    notes pages after it, up to the next face, are other (CLP's Scheme of Control Statement, sheets
    233-235), and so are notes pages between the face and its start that print no notes banner
    (Singtel's cash-flow footnotes, sheets 153-154). Skipped on a spread filing, whose sheets carry
    two folios. Returns the path and the first sheet of the range (for `_a_run_ends_where_its_
    figures_end`), or None."""
    if _FACE not in path or not feats or len(feats) != len(path):
        return path, None
    sheets = [f.index for f in feats]
    if len(sheets) - len(set(sheets)) > 0.2 * len(set(sheets)):
        return path, None
    out = list(path)
    seen, starts, moved = set(), [], []
    for k, st in enumerate(path):
        if st != _FACE or k >= len(texts):
            continue
        for m in _NOTES_PAGE_RANGE.finditer(re.sub(r"\s+", " ", texts[k] or "")):
            a, b = int(m.group(1)), int(m.group(2))
            if a >= b or (a, b) in seen:
                continue
            seen.add((a, b))
            near = [f.folio - f.index for f in feats if f.folio is not None and a <= f.folio <= b]
            if not near:
                continue
            off = max(set(near), key=near.count)
            lo, hi = a - off, b - off
            idx = [j for j, f in enumerate(feats) if lo <= f.index <= hi]
            if not idx or feats[k].index >= lo:
                continue
            if sum(1 for j in idx if path[j] == _NOTES) < 0.8 * len(idx):
                continue
            starts.append(lo)
            j = max(idx) + 1
            while j < len(path) and path[j] != _FACE:
                if out[j] == _NOTES:
                    out[j] = _POST
                    moved.append(j)
                j += 1
            j = min(idx) - 1
            while j > k and path[j] != _FACE:
                if out[j] == _NOTES and not feats[j].notes_banner:
                    out[j] = _POST
                    moved.append(j)
                j -= 1
            if log:
                log(f"classify:notes_page_range={a}-{b} sheets {lo}-{hi}")
    if moved and log:
        labels = _unit_labels(path, feats)
        log("classify:notes_outside_their_page_range=" + ",".join(labels[j] for j in sorted(moved))
            + "->other")
    return out, (min(starts) if starts else None)


def _notes_end_at_a_bare_page(path: list[str], feats: list, *, log=None) -> list[str]:
    """THE NOTES DO NOT RUN ON ACROSS A BARE PAGE (`_bare_pages`) unless the page after it resumes
    them — its notes banner or header, or note numbers that continue the run's. A blank page and
    then Nestlé's list of group companies (sheets 89-103), Delta's attachment marker (sheet 353),
    Sasol's 'OTHER' divider (sheet 135) end the notes; the bare page is other."""
    if _FACE not in path or not feats or len(feats) != len(path):
        return path
    bare = _bare_pages(feats)
    first = path.index(_FACE)
    out, moved = list(path), []
    n, k = len(path), first + 1
    while k < n:
        if path[k] != _NOTES or not bare[k]:
            k += 1
            continue
        j = k + 1
        while j < n and bare[j]:
            j += 1
        before = [x for q in range(max(first, k - 12), k) if path[q] == _NOTES
                  for x in (feats[q].note_numbers or [])]
        if j < n and path[j] != _NOTES:
            for q in range(k, j):
                if out[q] == _NOTES:
                    out[q] = _POST
                    moved.append(q)
            k = j
            continue
        resumes = j < n and (feats[j].notes_banner or feats[j].notes_header
                             or (feats[j].note_numbers and before
                                 and min(feats[j].note_numbers) >= max(before)))
        if resumes:
            k = j
            continue
        e = k
        while e < n and path[e] == _NOTES:
            out[e] = _POST
            moved.append(e)
            e += 1
        k = e
    if moved and log:
        labels = _unit_labels(path, feats)
        log("classify:notes_end_at_a_bare_page=" + ",".join(labels[j] for j in moved) + "->other")
    return out


def _a_later_sets_contents_is_not_a_note(path: list[str], feats: list, *, log=None) -> list[str]:
    """THE CONTENTS OR COVER PAGE OF A LATER SET OF STATEMENTS IS NOT A NOTE: a notes page directly
    before a titled face page, past the first face, that lists statements beside page numbers and
    prints no amount (`statement_contents`) — Ahold Delhaize's divider "parent company financial
    statements" (sheet 279), LVMH's contents of the parent company statements (416) — is other,
    and so is a blank page between it and the face (LVMH 417)."""
    if _FACE not in path or not feats or len(feats) != len(path):
        return path
    first = path.index(_FACE)
    out, moved = list(path), []
    for k in range(first + 1, len(path) - 1):
        if path[k] != _NOTES:
            continue
        nxt = k + 1
        while nxt < len(path) and getattr(feats[nxt], "blank", False) and path[nxt] != _FACE:
            nxt += 1
        if nxt >= len(path) or path[nxt] != _FACE or not feats[nxt].strong_title:
            continue
        if feats[k].statement_contents or feats[k].contents:
            for q in range(k, nxt):
                if out[q] != _POST:
                    out[q] = _POST
                    moved.append(q)
    if moved and log:
        labels = _unit_labels(path, feats)
        log("classify:a_later_sets_contents=" + ",".join(labels[j] for j in moved) + "->other")
    return out


def _the_last_note_runs_under_its_header(path: list[str], feats: list, *, log=None
                                         ) -> list[str]:
    """THE LAST PAGES OF THE LAST NOTE ARE NOTES while they print the run's running header: Atlas
    Copco's parent notes are numbered "A17." … "A22.", which no note-heading rule reads, so sheets
    160-162 carry no note evidence but print "FINANCIAL STATEMENTS – NOTES" as every notes page
    does. The header is one printed on at least 3 of the run's last 4 pages, and not the filing's
    document-wide header: printed on fewer than half of the pages before the first statement. Up
    to a page that is back matter or titled."""
    if _FACE not in path or not feats or len(feats) != len(path):
        return path
    first = path.index(_FACE)
    front: dict[str, int] = {}
    for q in range(first):
        for h in set(feats[q].header_keys):
            front[h] = front.get(h, 0) + 1
    out, moved = list(path), []
    n = len(path)
    for k in range(first + 1, n - 1):
        if path[k] != _NOTES or path[k + 1] not in (_PRE, _POST):
            continue
        run = [q for q in range(max(first + 1, k - 3), k + 1) if path[q] == _NOTES]
        if len(run) < 3:
            continue
        counts: dict[str, int] = {}
        for q in run:
            for h in set(feats[q].header_keys):
                counts[h] = counts.get(h, 0) + 1
        heads = {h for h, c in counts.items() if c >= max(3, len(run) - 1)
                 and (not front.get(h) or front[h] < 0.5 * first)}
        if not heads:
            continue
        j = k + 1
        while j < n and path[j] in (_PRE, _POST) and heads <= set(feats[j].header_keys) \
                and not feats[j].late_backmatter and not feats[j].strong_title \
                and not feats[j].backmatter:
            out[j] = _NOTES
            moved.append(j)
            j += 1
    if moved and log:
        labels = _unit_labels(path, feats)
        log("classify:the_last_note_runs_under_its_header=" + ",".join(labels[j] for j in moved)
            + "->notes")
    return out


def _decode(feats: list[PageFeat]) -> tuple[list[str], list[float]]:
    """Viterbi over the page sequence. Returns the state path and each page's decode MARGIN — how
    much better the chosen state was than the runner-up, which is a measured confidence rather than
    the fixed constant per branch the previous classifier served."""
    if not feats:
        return [], []
    score = {s: _emission(feats[0], s) + (0.0 if s in (_PRE, _FACE) else -2.0) for s in _STATES}
    back: list[dict[str, str]] = []
    for f in feats[1:]:
        nxt: dict[str, float] = {}
        step: dict[str, str] = {}
        for s in _STATES:
            best_prev, best_val = None, float("-inf")
            for p in _STATES:
                cost = _TRANSITION.get((p, s))
                if cost is None:
                    continue
                v = score[p] - cost
                if v > best_val:
                    best_prev, best_val = p, v
            nxt[s] = best_val + _emission(f, s)
            step[s] = best_prev or _PRE
        score, _ = nxt, back.append(step)

    last = max(_STATES, key=lambda s: score[s])
    path = [last]
    for step in reversed(back):
        path.append(step[path[-1]])
    path.reverse()

    # The margin is per page against its own alternatives, given the state actually chosen.
    margins: list[float] = []
    for f, s in zip(feats, path):
        others = [_emission(f, o) for o in _STATES if o != s]
        margins.append(_emission(f, s) - max(others))
    return path, margins


_KIND = {_PRE: PageKind.OTHER, _FACE: PageKind.FACE,
         _NOTES: PageKind.NOTES, _POST: PageKind.OTHER}


def _confidence(margin: float) -> float:
    """A decode margin mapped into 0..1. Measured, not asserted: the classifier this replaces served
    a fixed 0.72 for every face page and 0.4 for everything else, so a page it was sure about and one
    it guessed reported the same number."""
    return round(min(0.97, max(0.30, 0.5 + margin / 20.0)), 4)


# THE STANDARDS A STATEMENT SET IS PREPARED UNDER, as the pages before it name them. An A+H filer
# (PetroChina) prints its statements twice — under the mainland standards (CAS, "Accounting
# Standards for Business Enterprises") and under IFRS — and the two sets were read as one: every
# PetroChina statement block held both, under one "consolidated", with the CAS set's Group and
# Company columns beside the IFRS set's two years.
_IFRS_NAMED = re.compile(r"International Financial Reporting Standards|\bH?K?IFRS|\bHKFRS|"
                         r"Hong Kong Financial Reporting Standards|國際財務報告準則|国际财务报告准则|"
                         r"香港財務報告準則|香港财务报告准则")
_CAS_NAMED = re.compile(r"Accounting Standards for Business Enterprises|China Accounting Standards|"
                        r"\bCAS\b|\bPRC GAAP\b|企业会计准则|企業會計準則")
# How far before a statement set its auditor's report or basis note names the standards.
_FRAMEWORK_REACH = 12


def statement_frameworks(pages: list, texts: list[str]) -> dict[int, str]:
    """``{position in pages: "IFRS" | "CAS"}`` for the face pages, when the filing prints its
    statements under TWO sets of standards, else ``{}``. Each face page takes the standards named nearest before it (that page
    included, at most `_FRAMEWORK_REACH` pages back) — the auditor's report or basis-of-preparation
    note that opens its set; a page naming both takes the one it names more often. A filing whose
    statements are all one set's is not tagged: there is nothing to keep apart."""
    named: dict[int, str] = {}
    for k, text in enumerate(texts):
        ifrs, cas = len(_IFRS_NAMED.findall(text or "")), len(_CAS_NAMED.findall(text or ""))
        if ifrs != cas:
            named[k] = "IFRS" if ifrs > cas else "CAS"
    out: dict[int, str] = {}
    for k, page in enumerate(pages):
        if getattr(page, "kind", None) != PageKind.FACE:
            continue
        near = next((named[j] for j in range(k, max(-1, k - _FRAMEWORK_REACH - 1), -1)
                     if j in named), None)
        if near:
            out[k] = near
    by_statement: dict[str, set[str]] = {}
    for k, framework in out.items():
        by_statement.setdefault(str(pages[k].statement or ""), set()).add(framework)
    if not any(len(v) > 1 for v in by_statement.values()):
        return {}
    return out


def dump_review(doc: DocumentModel) -> str:
    """A per-page decision table, plus the unmapped titles as a trailing block.

    The unmapped titles are document-level and are what tell you whether the lexicon still has holes,
    so they are written once at the end rather than repeated on every row.
    """
    rows = ["idx\tkind\tstatement\tscope\tcolumns\tconf\tmatched_title"]
    for p in doc.pages:
        ev = p.evidence or {}
        rows.append("\t".join([
            str(p.index), str(getattr(p.kind, "value", p.kind)), p.statement or "—",
            p.scope or "—", ",".join(p.scope_columns) or "—",
            "" if p.classification_confidence is None else f"{p.classification_confidence:.2f}",
            str(ev.get("matched_title") or "—"),
        ]))
    if doc.unmapped_titles:
        rows.append("")
        rows.append(f"# unmapped titles ({len(doc.unmapped_titles)}) — statement-ish, resolved to "
                    f"nothing; fold the real vocabulary back into _STATEMENTS")
        rows.extend(f"# {t}" for t in doc.unmapped_titles)
    return "\n".join(rows)


# The share of a page's words that are figures for it to continue a table (`_figure_share`). A
# page of policy prose is under it (Repsol's note 5, sheets 30-31: 0.11-0.21 by figures alone, but
# 0.58-0.74 of it running text); a CAS equity statement's pages are over it once their nil cells
# count (Hyperstrong 146: 0.02 by figures alone, 0.72 with its 92 dash cells).
_CONTINUATION_DENSITY = 0.10
_NIL_CELL = frozenset({"-", "–", "—"})


_ZH_CHAPTER_HEADING = re.compile(r"^\s*[一二三四五六七八九十]{1,3}[、.．]\s*[\u3400-\u9fff]{4,}")


def _above_a_notes_chapter(lines: list[dict], page_h: float) -> list[dict] | None:
    """The lines above a notes chapter heading ("三、公司基本情况") printed part way down the page and
    set LARGER than the page's table type, or None. The size tells the chapter heading from a row
    of the statement that is numbered the same way ("四、本期期末余额", Crystal Optech sheet 116)."""
    sizes = sorted(float(l.get("size") or 0.0) for l in lines)
    med = sizes[len(sizes) // 2] if sizes else 0.0
    for m, l in enumerate(lines):
        if float(l.get("y", 0.0)) > 0.15 * (page_h or 1.0) \
                and float(l.get("size") or 0.0) > 1.15 * med \
                and _ZH_CHAPTER_HEADING.match(l.get("text") or ""):
            return lines[:m] if m else None
    return None


def _figure_share(lines: list[dict], page_h: float) -> float:
    """The share of a page's words that are figures, a nil cell ("-") counted as one: a CAS equity
    statement prints most of its cells as "-" (Hyperstrong sheets 146-151). The folio and the
    years of the column headings are not a table's figures and are not counted as figures."""
    tokens = " ".join(line.get("text") or "" for line in lines
                      if _folio_line(line, page_h) is None).split()
    if not tokens:
        return 0.0
    return sum(1 for t in tokens if t in _NIL_CELL or (
        _NUM_TOKEN.fullmatch(t) and not _YEAR_AT_END.fullmatch(t))) / len(tokens)


def _table_not_prose(lines: list[dict], page_h: float) -> bool:
    """Whether a page reads as a table's rows and not as running text: what an untitled page must
    be to continue a statement. A page of row captions with no figure (a CAS equity statement's
    caption column, Chengzhi sheet 117) is a table; a page of policy paragraphs is not."""
    return _blank_or_prose(lines, page_h) is None and _running_text_share(lines) < 0.5


class ClassifyStage:
    name = "classify"

    @staticmethod
    def _reclaim_statement_continuations(pages: list, feats: list, cache: list,
                                         ctx: PipelineContext) -> int:
        """A NOTES page between two FACE pages is a face page. Returns how many were reclaimed.

        THE STATEMENTS RUN CONTIGUOUSLY. A filing prints its statements one after another and then
        its notes; a note never appears BETWEEN two pages of the statements. So a page classified
        NOTES whose immediate neighbours are both FACE is not a note — it is a statement's
        continuation page that the classifier had nothing to recognise.

        WHY IT HAPPENS, and it is not a tuning failure. A statement running to three pages titles
        only the first: the middle page re-prints the column header band ("2025 2024 Notes HK$'000
        HK$'000") and nothing else. Measured on a 367-page filing, that is exactly page 193 of its
        three-page cash-flow statement — titled neither, bounded by two titled cash-flow pages, and
        classified NOTES. A whole page of the cash flow was therefore read as note detail rows
        instead of face rows, which loses them from the statement silently: they are not missing,
        they are somewhere else.

        THE RULE AS STATED IS NOT QUITE TRUE, AND THE EXCEPTION IS THE HK HOUSE STYLE. A filing
        prints the Group's statements, then the notes, then the COMPANY's own statement of financial
        position — so the notes section really does sit between two face pages. What saves the
        common case is that this tests the IMMEDIATE neighbours, so a notes section of two pages or
        more is never touched. But a filing whose Company statement follows a SINGLE note page has
        exactly the shape this rule looks for, and reclaiming that page would move a real note onto
        the face.

        SO THE VETO ASKS WHETHER THE PAGE OPENS AS A NOTE, which is the difference between the two:

            a real note      "29. Cash and cash equivalents"                     <- its first line
            a continuation   "191 | Annual Report … | 2025 | 2024 | Notes | …"   <- folio and band

        A note starts with its numbered heading. A statement's continuation page starts with the
        running header and the column band, and its first heading-shaped line is the section it is
        continuing ("CASH FLOWS FROM OPERATING ACTIVITIES (continued)"). Only the TOP of the page is
        read, because that is what "opens as" means — the whole-page ``note_heading`` feature fires
        on any "1. …" run anywhere, its own docstring says so, and using it vetoed the very page
        this rule exists for. The notes running header still vetoes on its own.

        The page inherits the preceding face page's statement, scope and columns, because that is
        what a continuation IS. Without the statement it would be a face page whose rows have no
        statement to be gated by, which is a different way of losing them.
        """
        if len(pages) < 3:
            return 0
        reclaimed = 0

        def opens_as_a_note(pos: int) -> str | None:
            """Why page ``pos`` is a note and cannot continue a statement, or None."""
            if getattr(feats[pos], "notes_banner", False):
                return "carries the notes running header"
            if _opens_with_note_heading(cache[pos][0]) or _opens_with_zh_note_heading(cache[pos][0]):
                return "opens with a numbered note heading"
            return None

        def take(pos: int, prev, why: str) -> None:
            nonlocal reclaimed
            page = pages[pos]
            ev_prev = prev.evidence if isinstance(prev.evidence, dict) else {}
            # The statement the page before ENDS in, when it closes on another one's title.
            closing = ev_prev.get("closing_statement")
            page.kind = PageKind.FACE
            page.statement = page.statement or closing or prev.statement
            page.scope = page.scope or (ev_prev.get("scope_after_closing_title") if closing
                                        else prev.scope)
            page.scope_columns = page.scope_columns or prev.scope_columns
            if isinstance(page.evidence, dict):
                page.evidence["state"] = _FACE
                page.evidence["reclaimed_between_face_pages"] = True
                # A notes page has no entity of its own, so what it now has is the page before's.
                page.evidence["scope_reason"] = (
                    {"entity": page.scope, "rule": "reclaimed", "from_page": prev.index}
                    if page.scope is not None
                    else {"entity": None, "rule": "unresolved", "why": "untitled"})
            reclaimed += 1
            ctx.log(f"classify:page={page.index}:reclaimed_as_face"
                    f"({why}, statement={page.statement})")
            # THE STATEMENT THIS PAGE CONTINUES IS ALSO RUNNING AT THE TOP OF THE NEXT ONE. The
            # page after it is titled part way down, and whether its rows above the title are split
            # off was decided in the decode, while this page was still a note — so no statement
            # was "running" above the title and none was recorded. 688411's company balance sheet
            # ends at the top of page 136 (其他应付款 … 负债和所有者权益总计) above 合并利润表, and
            # those rows were read as the consolidated income statement's: 其他应付款 and
            # 实收资本（或股本） arrived in its block tagged is_pl__other_operating_expenses.
            if pos + 1 < len(pages):
                nxt = pages[pos + 1]
                ev = nxt.evidence if isinstance(nxt.evidence, dict) else None
                if (nxt.kind is PageKind.FACE and ev is not None and page.statement
                        and ev.get("matched_title_y") and not ev.get("statement_before_title")
                        and feats[pos + 1].amounts_above_title):
                    ev["statement_before_title"] = page.statement
                    ev["scope_before_title"] = page.scope
                    ctx.log(f"classify:page={nxt.index}:statement_before_title={page.statement}"
                            f"(continued from reclaimed page {page.index})")

        def consecutive(a: int, b: int) -> bool:
            # Consecutive in the DOCUMENT, not merely consecutive in this list: a filter upstream
            # could have dropped a page between them, and then they are not neighbours at all.
            return all(pages[k + 1].index == pages[k].index + 1 for k in range(a, b))

        pos = 1
        while pos < len(pages) - 1:
            page, prev = pages[pos], pages[pos - 1]
            if page.kind is not PageKind.NOTES or prev.kind is not PageKind.FACE:
                pos += 1
                continue
            end = pos
            while end + 1 < len(pages) and pages[end + 1].kind is PageKind.NOTES:
                end += 1
            nxt = pages[end + 1] if end + 1 < len(pages) else None
            if nxt is None or nxt.kind is not PageKind.FACE or not consecutive(pos - 1, end + 1):
                pos += 1
                continue
            # ONE page between two face pages, of any statements (the three-page cash flow whose
            # middle page reprints only the column band); or SEVERAL between two pages of the SAME
            # statement — Moutai's consolidated equity statement runs over sheets 88-92, and the two
            # untitled pages 89-90 between its title and its "(continued)" page are its 2025 rows.
            # Several pages between two different statements are the notes between the Group's
            # statements and the Company's own (the HK house style), and are left.
            #
            # HOWEVER MANY THERE ARE: a CAS equity statement set in narrow columns runs over seven
            # pages and more between its title and the next one's (Chengzhi sheets 111-117,
            # Hyperstrong 145-151, Maijie 109-116) — a count sized on one filing cut the others
            # short. What keeps a real note out is evidence, not a count: no page of the run opens
            # as a note or carries the notes' banner (below), each reads as a table and not as
            # running text, and the run prints figures. The scope is not compared: the Group's
            # equity statement runs on to the parent's title, the same statement for another
            # entity (Chengzhi 118).
            same = bool(prev.statement) and (
                (prev.evidence or {}).get("closing_statement") or prev.statement) == nxt.statement
            if end > pos and not same:
                pos = end + 1
                continue
            if end > pos and not (
                    all(_table_not_prose(*cache[k]) and not getattr(feats[k], "narrative", False)
                        for k in range(pos, end + 1))
                    and any(_figure_share(*cache[k]) >= _CONTINUATION_DENSITY
                            for k in range(pos, end + 1))):
                for k in range(pos, end + 1):
                    ctx.log(f"classify:page={pages[k].index}:sandwiched_note_kept (not a table)")
                pos = end + 1
                continue
            vetoes = [(k, opens_as_a_note(k)) for k in range(pos, end + 1)]
            kept = [(k, why) for k, why in vetoes if why]
            if kept:
                for k, why in kept:
                    ctx.log(f"classify:page={pages[k].index}:sandwiched_note_kept ({why})")
                pos = end + 1
                continue
            for k in range(pos, end + 1):
                take(k, pages[k - 1], f"between {prev.index} and {nxt.index}")
            pos = end + 1

        # …AND THE PAGE RIGHT AFTER THE FIRST STATEMENTS, when it does not open the notes. The notes
        # begin on a page that says so — their banner, or a numbered heading at the top — so an
        # untitled page after the last statement page that opens neither way, prints figures and
        # is not prose, is that statement's last page: Moutai's parent equity statement ends on
        # sheet 96, whose rows "4. Changes in defined benefit plan …" / "5. …" read as note
        # headings. Only before any notes page: past the notes, a note's own table can follow a
        # statement printed among them.
        # A page of the statement's row captions with no figure of its own (Changjiang 148, a CAS
        # equity statement's caption column) does not end it when a page of its figures follows:
        # the run is read to the first page that is not a table, and taken up to its last page that
        # prints figures.
        first_notes = next((k for k, p in enumerate(pages) if p.kind is PageKind.NOTES), None)
        last = None
        k = first_notes
        while (k is not None and 0 < k < len(pages) and pages[k].kind is PageKind.NOTES
               and pages[k - 1].kind in (PageKind.FACE, PageKind.NOTES)
               and consecutive(first_notes - 1, k)
               and not getattr(feats[k], "matched_title", None)
               and not getattr(feats[k], "narrative", False)
               and opens_as_a_note(k) is None):
            # A PAGE THAT ENDS THE STATEMENT AND OPENS THE NOTES part way down (Kaishan sheet 139:
            # the company equity statement's last rows, then "三、公司基本情况") is judged on the
            # lines above the notes' chapter heading, and is the statement's last page.
            top = _above_a_notes_chapter(*cache[k])
            if top is not None:
                if _table_not_prose(top, cache[k][1]) \
                        and _figure_share(top, cache[k][1]) >= _CONTINUATION_DENSITY:
                    last = k
                break
            if not _table_not_prose(*cache[k]):
                break
            if _figure_share(*cache[k]) >= _CONTINUATION_DENSITY:
                last = k
            k += 1
        if first_notes is not None and first_notes > 0 \
                and pages[first_notes - 1].kind is PageKind.FACE and last is not None:
            for k in range(first_notes, last + 1):
                take(k, pages[k - 1], f"after {pages[k - 1].index}, before the notes open")
        if reclaimed:
            ctx.log(f"classify:reclaimed_statement_continuations={reclaimed}")
        return reclaimed

    @staticmethod
    def _classify_workbook(doc: DocumentModel, data: bytes,
                           ctx: PipelineContext) -> DocumentModel:
        """Name each worksheet's statement, so a spreadsheet is scoped like a page.

        THE DEFECT THIS CLOSES. This stage used to return early for anything that is not a PDF, so
        every worksheet kept ``statement=None`` from ingest — and a statement is not decoration
        downstream, it is a BOUNDARY. ``residual._section_of_row`` guards each of its structural
        signals with ``if statement and statement_of(nxt) not in (None, statement)``, which is inert
        when the statement is None: the walk then runs past the end of the sheet it started on and a
        balance-sheet row can take its section from a cash-flow subtotal on a later sheet. The v1
        router (``residual._route_by_template``) is keyed by statement type outright, so it placed no
        Excel row at all. ``map_ontology.batch_groups`` likewise had no statement to batch by, so
        every spreadsheet row was mapped with the whole ontology in front of it.

        The classifier's own machinery decides it (``statement_of_sheet``); nothing about the
        vocabulary is duplicated for spreadsheets.

        A sheet whose title resolves is a FACE page. One whose title does not is left as ingest set
        it rather than guessed at: ``kind`` gates ``doc.face_pages()``, and calling a cover sheet or a
        list of assumptions a face would put its rows into the statement.
        """
        try:
            import openpyxl
        except ImportError:                      # pragma: no cover - openpyxl is a hard dependency
            return doc
        try:
            wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
        except Exception as exc:  # noqa: BLE001 — a workbook we cannot reopen is not a failure here
            ctx.log(f"classify:xlsx_open_failed:{exc}")
            return doc
        try:
            names = wb.sheetnames
            for page in doc.pages:
                if page.index >= len(names):
                    continue
                name = names[page.index]
                statement, matched = statement_of_sheet(name, sheet_title_cells(wb[name]))
                page.statement = statement
                if statement:
                    page.kind = PageKind.FACE
                page.evidence = {"sheet": name, "matched_title": matched}
                ctx.log(f"classify:sheet={name}:statement={statement or 'unresolved'}")
        finally:
            wb.close()
        return doc

    def run(self, doc: DocumentModel, ctx: PipelineContext) -> DocumentModel:
        data = ctx.raw_bytes
        if not data:
            return doc
        if doc.fmt in (DocFormat.XLSX, DocFormat.XLS):
            return self._classify_workbook(doc, data, ctx)
        if doc.fmt.value != "pdf":
            return doc
        try:
            import fitz
        except ImportError:
            return doc
        try:
            pdf = fitz.open(stream=data, filetype="pdf")
        except Exception:  # noqa: BLE001
            return doc

        pages = [p for p in doc.pages if p.index < len(pdf)]
        feats: list[PageFeat] = []
        cache: list[tuple[list[dict], float]] = []
        texts: list[str] = []
        for page_src in pages:
            lines, height = _page_lines(pdf[page_src.index])
            cache.append((lines, height))
        # THE NAVIGATION PRINTED ON EVERY PAGE IS NOT THE PAGE'S TEXT (`pdf_extract.
        # navigation_template`): a side menu's "Consolidated balance sheet" is no page's title.
        from app.services.pdf_extract import navigation_template

        widths = {p.index: float(pdf[p.index].rect.width or 0.0) for p in pages}
        nav = navigation_template(
            (p.index, widths[p.index], h, [(l["text"], (l["x0"], l["y"], l["x1"], l["y1"]))
                                           for l in lines if "x0" in l
                                           and int(l.get("rot") or 0) in (0, 360)])
            for p, (lines, h) in zip(pages, cache))
        if nav:
            ctx.log(f"classify:navigation_pages={len(nav)}")
            for k, (page_src, (lines, h)) in enumerate(zip(pages, cache)):
                boxes = nav.get(page_src.index)
                if not boxes or not widths[page_src.index] or not h:
                    continue
                cache[k] = (_without_navigation(lines, widths[page_src.index], h, boxes), h)
        texts.extend("\n".join(l["text"] for l in lines) for lines, _h in cache)
        # THE REGIME, decided once from the whole filing and kept on the context for the readers
        # after this one (`stages.extract`). See `services.regime` for what it switches on and why
        # only there.
        from app.services.regime import is_indian_filing, is_us_10k_filing

        indian = is_indian_filing(texts)
        ctx.indian_filing = indian
        if indian:
            ctx.log("classify:regime=indian (enumerated rows are read)")
        us_10k = not indian and is_us_10k_filing(texts)
        ctx.us_10k_filing = us_10k
        if us_10k:
            ctx.log("classify:regime=us_10k (note footnotes and column-heading lines are not "
                    "read as rows)")
        # A 2-UP SPREAD IS READ AS THE TWO PRINTED PAGES IT HOLDS — see `_spread_units`. From here
        # to the merge below, `pages` / `cache` / `feats` are per PRINTED page: one entry for an
        # ordinary page, two (left, right) for a spread, each half a copy of the page it came from.
        whole_pages, whole_cache = pages, cache
        pages, cache, texts, spreads = _spread_units(pdf, pages, cache, texts, log=ctx.log)
        for page_src, (lines, height), text in zip(pages, cache, texts):
            # A title printed with its date is offered without it on EVERY filing — see
            # `_TITLE_DATE_TAIL`; the Indian regime now switches on the enumerated rows alone.
            feats.append(_features(page_src.index, lines, height, text, dated_titles=True,
                                   us_10k=us_10k))
        for k in range(1, len(feats)):
            if feats[k].index == feats[k - 1].index and feats[k].index in spreads:
                feats[k - 1].side, feats[k].side = "L", "R"

        path, margins = _decode(feats)
        # A statement printed a second time outside the statement block is not a face — FIRST,
        # because the anchoring below takes the first titled face, which such a page would be.
        path = _second_printings_are_not_faces(path, feats, log=ctx.log)
        # The notes explain statements already printed, so none of them precedes the face.
        path = _notes_follow_the_face(path, log=ctx.log, feats=feats)
        # …and a section printed after the notes ends them.
        path = _late_backmatter_ends_the_notes(path, feats, log=ctx.log)
        # …and a face run walled in by notes that never names a statement is notes. AFTER the
        # anchoring above, which decides where the notes region begins: this one reads the region
        # the anchoring produced.
        path = _untitled_face_inside_the_notes_is_notes(path, feats, log=ctx.log)
        # …and a third set of the same statements naming no entity is another entity's, and a
        # face page printed ahead of every title has no statement to continue.
        path = _another_entitys_set_is_not_a_face(path, feats, log=ctx.log)
        path = _a_statement_starts_with_its_title(path, feats, log=ctx.log)
        # …and the notes run through the pages between two notes pages, and end where their
        # running header ends.
        path = _notes_resume_after_a_gap(path, feats, log=ctx.log)
        path = _notes_end_where_their_header_ends(path, feats, log=ctx.log)
        path = _back_matter_does_not_reopen_the_notes(path, feats, log=ctx.log)
        path = _notes_run_on_into_their_appendices(path, feats, log=ctx.log)
        # …and the notes are where the face pages say they are, end at a bare page the notes do
        # not resume after, leave out a later set's contents page, and keep their last pages while
        # those print the notes' running header.
        path, notes_from = _notes_end_where_their_page_range_ends(path, feats, texts, log=ctx.log)
        path = _notes_end_at_a_bare_page(path, feats, log=ctx.log)
        path = _a_later_sets_contents_is_not_a_note(path, feats, log=ctx.log)
        path = _the_last_note_runs_under_its_header(path, feats, log=ctx.log)
        # …and a cash-flow supplement printed in the notes is a face only as far as its own
        # reconciliation runs. LAST, because it reads the notes region both passes above settled.
        path, supplement = _cf_supplement_extent(path, feats, cache, log=ctx.log)

        # A statement runs across several pages and only the first is titled, so a face page with no
        # resolvable title inherits the last one named. Reset when the face run ends.
        current: str | None = None
        seen_notes = False
        # The entity of the statement-notes chapter in force — 七、合并财务报表项目注释 is the
        # Group's, 十九、母公司财务报表主要项目注释 the company's. A supplement printed in the notes
        # takes the entity of the chapter it is printed in.
        notes_chapter: str | None = None
        # Which statements this filing has already presented as the GROUP's. A Company statement
        # printed past the notes is a SECOND presentation of one of them — that duplication is what
        # makes the two sets of figures collide on the same canonical keys — so it is the
        # corroboration ``_scope_of`` requires before position alone may decide an entity.
        consolidated_stmts: set[str] = set()
        # The entity the current face RUN was titled for. A Company statement of financial position
        # spans two pages in a real filing and only the first carries the title, so without this the
        # continuation page keeps the consolidated default and its figures are still added to the
        # Group's — the same half-fix as leaving the scope unread altogether.
        run_scope: str | None = None
        # The page whose title (or closing title) named ``run_scope``, so a continuation page can
        # say where its entity was read.
        run_scope_from: int | None = None
        for pos, (page_src, f, state, margin, (lines, height)) in enumerate(zip(
                pages, feats, path, margins, cache)):
            page_src.kind = _KIND[state]
            page_src.classification_confidence = _confidence(margin)
            # Every page, not just the faces: the viewer names any page the reader scrolls to. A
            # half of a spread sheet was given its own by `_spread_units`, in the sheet's frame.
            if page_src.index not in spreads:
                page_src.printed_page = _printed_folio(lines, height)
            extent = supplement.get(pos) or {}
            closing_scope: str | None = None
            # WHY THE PAGE HAS ITS ENTITY, for Page Scope to say in a line (see `scope_reason`).
            reason: dict | None = None
            conflict: dict | None = None
            if state == _FACE:
                preceding_statement = current
                preceding_scope = run_scope
                named = _STATEMENT_ALIAS.get(f.statement or "", f.statement)
                if named:
                    current = named
                page_src.statement = current
                # Scope is resolved again here because only the decode knows whether this face page
                # RE-presents, past the notes, a statement already shown as the Group's — which is
                # what makes an untitled one the Company statement.
                repeat = bool(seen_notes and current and current in consolidated_stmts
                              and not extent.get("supplement"))
                why: dict = {}
                scope, cols = _scope_of(f.matched_title, lines, height,
                                        repeat_after_notes=repeat, why=why)
                # The page's own verdict, unless it came from the basis printed outside the title
                # and the page re-presents a Group statement past the notes: that one is the
                # Company's (`_basis_outside_the_title`).
                if f.scope and not (repeat and f.scope_rule in _OUTSIDE_RULES):
                    resolved, rule = f.scope, f.scope_rule
                else:
                    resolved, rule = scope, why.get("rule")
                reason, conflict = _scope_reason(resolved, f.matched_title, f.scope_columns or cols,
                                                 rule=rule)
                if extent.get("supplement") and resolved is None:
                    # NOT A RE-PRESENTATION: a note of the chapter it is printed in. A chapter
                    # heading on this page counts only when it is printed above the title.
                    here = _statement_notes_chapter(
                        lines, below_y=(f.matched_title_y or 0.0) * (height or 1.0))
                    resolved = "company" if (here or notes_chapter) == "company" else "consolidated"
                    reason = {"rule": "supplement_in_notes",
                              "chapter": here or notes_chapter or None}
                    ctx.log(f"classify:page={_unit_label(f)}:entity_scope=supplement_in_notes"
                            f"({resolved}, chapter={here or notes_chapter or 'unread'})")
                if resolved is None and f.matched_title is None:
                    # An untitled continuation of a titled run: the entity was named once, on the
                    # page the run started. A page that DID resolve a title and still says nothing
                    # keeps its silence — it is a new statement, not a continuation.
                    resolved = run_scope
                    if resolved is not None:
                        reason = {"rule": "carried", "from_page": run_scope_from}
                        ctx.log(f"classify:page={_unit_label(f)}:entity_scope=carried({resolved})")
                    else:
                        reason = {"rule": "unresolved", "why": "untitled"}
                elif f.matched_title is not None:
                    if resolved is None and indian and not seen_notes:
                        # AN INDIAN STATEMENT THAT DOES NOT SAY "CONSOLIDATED" IS THE COMPANY'S.
                        # Schedule III titles the group's statements "Consolidated Balance Sheet"
                        # and so on; a Division I filer with no subsidiaries prints a plain
                        # "Balance Sheet", which carried no entity token, kept the consolidated
                        # default, and left the standalone spread — the one a CMA is read from —
                        # empty. Indian filings only, like the other regime rules: an HK Company
                        # statement past the notes is decided by `_scope_of` instead.
                        #
                        # AHEAD OF THE NOTES ONLY. The company's statements precede their notes; a
                        # "face" page found among the notes with no entity in its title is far
                        # more often a note table the classifier mistook for a statement, and
                        # filing it as the company's adds its rows to the standalone spread.
                        # Measured on an Ind AS test filing: a tax note read as a P&L page moved
                        # five standalone lines when this rule ran past the notes.
                        resolved = "company"
                        reason = {"rule": "indian_title_without_consolidated",
                                  "title": f.matched_title}
                        ctx.log(f"classify:page={_unit_label(f)}:entity_scope="
                                f"indian_title_without_consolidated(company:{current or '?'})")
                    # Including None: a titled page whose own scope is unresolved ENDS the run's
                    # verdict rather than passing it on to whatever follows.
                    run_scope = resolved
                    run_scope_from = page_src.index if resolved is not None else None
                    if resolved is None:
                        # SAID WHETHER OR NOT THE NOTES HAVE BEEN SEEN. A titled statement page
                        # whose entity could not be resolved is the same fact either way, and a
                        # reader has to be able to tell a missing basis from a wrong one. This was
                        # gated on ``seen_notes``, which meant the refusal went unlogged for a
                        # filing whose statements come before any note — i.e. for the ordinary
                        # case, and for every filing now that a front-matter page can no longer
                        # latch the notes walk (``_notes_follow_the_face``). The reason names
                        # which case it is, since past-the-notes is the one that matters for
                        # deciding whether an untitled page re-presents the Group's statement.
                        why = "face_after_notes" if seen_notes else "titled_page"
                        reason = {"rule": "unresolved", "why": why}
                        ctx.log(f"classify:page={_unit_label(f)}:entity_scope="
                                f"unresolved({why}:{current or '?'})")
                page_src.scope = resolved
                page_src.scope_columns = f.scope_columns or cols
                if resolved == "consolidated" and current:
                    consolidated_stmts.add(current)
                if f.closing_statement:
                    # THE PAGE ENDS IN ANOTHER STATEMENT, so that is the run the next page
                    # continues: 000709 page 88 opens with the Group's cash flow and closes with the
                    # company's, whose tail heads page 89. This page's own verdict is unchanged —
                    # its rows are split at the title by `row_reconstruct` — only what it hands on.
                    current = _STATEMENT_ALIAS.get(f.closing_statement, f.closing_statement)
                    closing_scope = _title_scope(f.closing_title)
                    run_scope = closing_scope
                    run_scope_from = page_src.index if closing_scope is not None else None
                    if closing_scope == "consolidated":
                        consolidated_stmts.add(current)
                    ctx.log(f"classify:page={_unit_label(f)}:closing_title="
                            f"{f.closing_title!r}({current},{closing_scope or 'unresolved'})")
            else:
                page_src.statement = None
                current = None if state == _NOTES else current
                # Stricter than ``current``, which survives a non-notes page: an entity verdict must
                # not leak across back matter into whatever face page appears next.
                run_scope = None
                run_scope_from = None
            if state == _NOTES:
                seen_notes = True
            notes_chapter = _statement_notes_chapter(lines) or notes_chapter
            page_src.evidence = {"state": state, "matched_title": f.matched_title,
                                 "matched_title_y": f.matched_title_y,
                                 # WHETHER A STATEMENT IS STILL RUNNING ABOVE THE TITLE, decided
                                 # by what is printed above it rather than by how far down the page
                                 # it sits. The test used to be `matched_title_y > 0.20`, and a
                                 # mainland filing puts the title just above that line: 688008
                                 # page 154 prints the company balance sheet's grand total and the
                                 # signatures, then 合并利润表 at y=0.178. No prior statement was
                                 # recorded, `pdf_extract` did not split the page, and the whole
                                 # consolidated income statement was read as one batch with the
                                 # balance sheet's closing row — whose caption 股东权益）总计
                                 # scopes as an EQUITY banner and then scoped every income-statement
                                 # row beneath it, so the section gate refused every P&L concept on
                                 # the page. What the spread published for 销售费用 / 管理费用 /
                                 # 研发费用 was the PARENT COMPANY's figures off the next page,
                                 # because those rows carried no leaked banner.
                                 "statement_before_title": (
                                     preceding_statement if state == _FACE
                                     and f.amounts_above_title else None),
                                 "scope_before_title": (
                                     preceding_scope if state == _FACE
                                     and f.amounts_above_title else None),
                                 "title_ambig": f.title_ambig, "margin": round(margin, 2),
                                 "oci_combined": f.oci_combined}
            if state == _FACE and reason is not None:
                page_src.evidence["scope_reason"] = {"entity": page_src.scope, **reason}
                if conflict is not None:
                    page_src.evidence["scope_conflict"] = conflict
                    if SCOPE_CONFLICT_FLAG not in page_src.classification_evidence:
                        page_src.classification_evidence.append(SCOPE_CONFLICT_FLAG)
                    ctx.log(f"classify:page={_unit_label(f)}:{SCOPE_CONFLICT_FLAG}"
                            f"(title={conflict['title']},band={'|'.join(conflict['band'])})")
            if state == _FACE and f.closing_statement:
                page_src.evidence.update({"closing_title": f.closing_title,
                                          "closing_title_y": f.closing_title_y,
                                          "scope_after_closing_title": closing_scope,
                                          # The statement the closing title opens, as filed and
                                          # as printed ("comprehensive_income" files under
                                          # profit_and_loss): `pdf_extract` reads the rows below
                                          # the title as their own batch when it is another.
                                          "closing_statement": _STATEMENT_ALIAS.get(
                                              f.closing_statement, f.closing_statement),
                                          "closing_statement_printed": f.closing_statement})
            if state == _FACE and extent:
                # WHERE ON THE PAGE THE FACE IS, for a supplement printed in the notes: above its
                # title is another note's tail, which `pdf_extract` hands to the notes reader, and
                # below its reconciliation's closing row is not read as a face.
                page_src.evidence.update({k: v for k, v in extent.items() if v is not None})
            if f.unmapped:
                doc.unmapped_titles.extend(f.unmapped[:3])

        self._reclaim_statement_continuations(pages, feats, cache, ctx)
        _continue_on_the_facing_half(pages, feats, cache, spreads, ctx.log)
        _a_run_ends_where_its_figures_end(pages, cache, spreads, ctx.log, notes_from=notes_from)
        _drop_runs_without_figures(pages, cache, ctx.log)
        pages = _merge_spread_units(whole_pages, whole_cache, pages, spreads, log=ctx.log)
        # A PERSON'S CORRECTION OUTRANKS THE READING ABOVE, and is applied last so nothing above
        # can undo it. See `services.page_overrides`.
        if ctx.page_overrides:
            from app.services.page_overrides import apply as apply_overrides

            apply_overrides(pages, ctx.page_overrides, log=ctx.log)

        texts_whole = ["\n".join(ln["text"] for ln in lines) for lines, _h in whole_cache]
        for k, framework in statement_frameworks(whole_pages, texts_whole).items():
            page_src = whole_pages[k]
            page_src.evidence["framework"] = framework
            ctx.log(f"classify:page={page_src.index}:framework={framework}")
        pdf.close()
        doc.unmapped_titles = sorted(set(doc.unmapped_titles))[:60]
        from app.services.page_spread import statements_on

        # Every statement found, the second half of a spread sheet included (its sheet's own
        # verdict is its first half's).
        stmts = {st for p in doc.face_pages() for st in statements_on(p)}
        ambig = sum(1 for p in doc.pages if (p.evidence or {}).get("title_ambig"))
        ctx.log(f"classify:face={len(doc.face_pages())} notes={len(doc.notes_pages())} "
                f"statements={sorted(stmts)}")
        ctx.log(f"classify:unmapped_titles={len(doc.unmapped_titles)} title_ambig={ambig}")
        return doc
