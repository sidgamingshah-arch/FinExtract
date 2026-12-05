"""PDF → line items. Native pages use the PyMuPDF text layer; scanned pages route through
the configured OCR provider. Both converge on the shared word→line-item reconstruction, so
every value carries page + normalized-bbox provenance regardless of source.
"""
from __future__ import annotations

import re

from app.core.models.enums import Basis, PageKind, PageSourceKind, PrintedIn, StatementType
from app.core.models.geometry import BBox
from app.core.models.line_item import LineItem
from app.core.stage import PipelineContext
from app.services.mapping import known_captions
from app.services.buckets import PRINTED_ON_FLAG
from app.services import page_spread
from app.services.row_reconstruct import (Word, build_line_items, face_reporting_year,
                                          fuse_figures_wrapped_over_the_page)


def _pages_printing_a_name(pdf, pages: list, line_item_set, log=None) -> list:
    """The `pages` whose text layer prints a name of a line declared `anywhere` — every word of
    the name, compared as `line_item_notes.named_row_notes` compares a caption. See the caller."""
    from app.services import line_item_routes
    from app.services.line_item_notes import _folded, printed_names
    names: list[set[str]] = []
    for item in getattr(line_item_set, "items", None) or ():
        if not line_item_routes.reads_every_page(item):
            continue
        own = [n for n in (_folded(x) for x in printed_names(item)) if len(n) >= 2]
        if not own:
            return pages
        names.extend(own)
    if not names:
        return pages
    kept = []
    for page in pages:
        try:
            text = pdf[int(getattr(page, "index", -1))].get_text()
        except Exception:                      # noqa: BLE001 - an unreadable page is kept
            kept.append(page)
            continue
        if not text.strip():
            kept.append(page)
            continue
        words = _folded(text)
        if any(n <= words for n in names):
            kept.append(page)
    if log and len(kept) != len(pages):
        log(f"extract:anywhere_route_pages_printing_a_name={len(kept)} of {len(pages)}")
    return kept


def _clamp(v: float) -> float:
    return max(0.0, min(1.0, v))


def text_rotation(page) -> int:
    """The dominant reading direction of the page's text, in degrees clockwise: 0, 90, 180 or 270.

    ``page.rect`` already accounts for a page's /Rotate attribute, so a page marked landscape
    needs nothing. What it does not cover is text DRAWN sideways on an upright page, which wide
    statements use — a statement of changes in equity with fourteen component columns is
    routinely printed rotated to fit. There the words are laid out bottom-to-top, so grouping
    them into rows by shared y finds no rows at all and the page yields nothing.

    The writing direction comes from the span's own ``dir`` unit vector, weighted by how much
    text is drawn that way, so a single rotated stamp or watermark cannot outvote the body.

    The angle is expressed the way a PDF ``/Rotate`` is — the CLOCKWISE rotation that would bring
    the text upright — because it is stored on the same field (``PageSource.rotation``, which
    ``stages.ingest`` fills from ``/Rotate``) and the integrity report renders both with the same
    sentence. Text whose words advance UP the page (``dir=(0,-1)``) therefore reads as 90: turning
    the page a quarter-turn clockwise is what makes it readable.
    """
    weights: dict[int, float] = {}
    for line in _text_lines(page):
        chars = sum(len(sp.get("text", "")) for sp in line.get("spans", []))
        if not chars:
            continue
        deg = _dir_rotation(line.get("dir"))
        weights[deg] = weights.get(deg, 0.0) + chars
    if not weights:
        return 0
    return max(weights, key=lambda d: weights[d])


def _text_lines(page) -> list[dict]:
    """Every text line of the page, with its own ``dir`` and ``bbox`` (spans in a shifted font
    decoded, see `unshift_spans`)."""
    try:
        blocks = page.get_text("dict").get("blocks", [])
    except Exception:                        # a malformed page must not stop extraction
        return []
    lines = [line for block in blocks for line in block.get("lines", [])]
    unshift_spans([span for line in lines for span in line.get("spans", [])], page)
    return lines


# A FONT WHOSE CODES ARE SHIFTED BY 29. A subset font embedded with no ToUnicode map, whose glyph
# codes start at 3 for the space, reads as control characters and letters 29 places early:
# Mukand 2024-25 (sheets 177-178) prints 'Property, Plant and Equipment' as '3URSHUW\\\x0f\x033ODQW
# \x03DQG\x03(TXLSPHQW', its prior-year figures as nothing but control characters ('\x17\x18\x14
# \x11\x18\x1c' = '451.59'), and its income statement's title the same way, so the captions
# bound nothing, the prior column was empty and the P&L page was never found.
#
# The font is known by its spans, page by page: a span that holds a control character no real text
# carries (U+0003-U+0008, U+000B-U+001F) past its first character, no space (the font's space is
# code 3) and nothing but shifted codes (U+0003-U+005D, where a shifted 'z' lands, and the two
# ligatures) is in it (`is_shifted`). Every span of that font on the page that is made of shifted
# codes only is then read 29 places on, a one-word caption ('&DSLWDO', Capital) included. A stray
# control character in real text is not that font: Asian Paints 2025-26 sets '\x07' in front of
# "Total Outstanding dues of creditors other than Micro Enterprises" (p183), JSW Steel ' \x07' in
# its symbol fonts; neither page has a span the test reads as shifted, and both stay as printed.
_SHIFTED_CODE = re.compile(r"[\x03-\x08\x0b-\x1f]")
_FONT_SHIFT = 29


# The two ligatures, which sit past the letters in the font's glyph order ('3UR\xbfW' is
# 'Profit', '\xbfQDQFLDO' is 'financial' on Mukand's statements).
_SHIFTED_LIGATURES = {"\xbf": "fi", "\xc0": "fl"}


def _shifted_codes_only(text: str) -> bool:
    return bool(text) and " " not in text and all(
        3 <= ord(c) <= 0x5D or c in _SHIFTED_LIGATURES for c in text)


def is_shifted(text: str) -> bool:
    """A span that shows its font is shifted: shifted codes only, and a control character past the
    first character (or two control characters, a figure such as '\x17\x18')."""
    return (_shifted_codes_only(text) and len(text) >= 2
            and bool(_SHIFTED_CODE.search(text[1:])))


def unshifted(text: str) -> str:
    return "".join(chr(ord(c) + _FONT_SHIFT) if 3 <= ord(c) <= 0x5D
                   else _SHIFTED_LIGATURES.get(c, c) for c in text)


def _span_text(span: dict) -> str:
    if "chars" in span:
        return "".join(ch.get("c", "") for ch in span.get("chars") or [])
    return span.get("text", "")


def shifted_fonts(spans) -> frozenset[str]:
    """The fonts of a page's spans that are shifted (`is_shifted`)."""
    return frozenset(str(sp.get("font") or "") for sp in spans if is_shifted(_span_text(sp)))


# A SPAN THAT IS ALREADY PLAIN TEXT in a font name the page also uses shifted. The shifted subset and
# the plain font can carry one name (Mukand 2024-25 sets its note numbers '7', '11', '16' and its
# roman headings 'I', 'II.' in a plain ArialMT and Arial-BoldMT on the same sheets as the shifted
# ones), and every character of a figure, a note number or a list label sits inside the shifted
# range. Decoded, '7' read 'T', '11' read 'NN' and 'I.' read 'fK', so the note column held letters
# and its figures were read one column to the right. A span made only of digits and figure
# punctuation, a roman numeral of I, V and X, or a one-letter list label is left as printed: a real
# shifted figure is made of control characters ('\x17\x18' = '45'), and none of these shapes
# decodes to a word.
# Only a real space pads it: the shifted font's own brackets are control characters ('\x0bI\x0c' is
# '(f)'), and `\s` would read them as padding. A figure holds a digit (or is a lone nil dash) and a
# roman numeral at least one letter, so punctuation alone ('.', '(', ',' — a shifted 'K', 'E', 'I')
# is still decoded.
_PLAIN_SPAN = re.compile(
    r"[ (\[]*(?:[\d.,%/\-\u2013]*\d[\d.,%/\-\u2013]*|[-\u2013]|(?=[IVX])X{0,3}(?:IX|IV|V?I{0,3})\.?"
    r"|[A-H]\)|\([A-H]\)|[A-H]\.)[)\] .:]*")


# …BUT THE GLYPHS SAY WHICH FONT A SPAN IS SET IN, WHERE THE TEXT CANNOT. The shifted font is the
# embedded subset with NO ToUnicode map (Mukand: 'ArialMT-Identity-H'); the plain one, under the
# same base name, maps its codes ('CJEGLP+ArialMT'). A span made only of letters that the shift
# turns into digits and figure punctuation reads as a plain figure: Mukand's shifted 'EURO' is
# '(852' (sheet 168) and 'KMP' is '.03' (sheet 158), so the shape test above left them undecoded,
# and the notes carried an 852 and a 0.03 nobody printed; the plain 'USD' beside them, in the
# mapped font, was decoded to 'rpa'. The page's text trace says, glyph by glyph, which codes have
# no Unicode (U+FFFD): a span is in the shifted font where its first glyph is one of those, keyed
# by the glyph's origin. Where the trace is unavailable, or does not reach the span, the shape test
# decides as before.
_UNMAPPED = "\ufffd"


def unmapped_glyph_origins(page) -> frozenset[tuple[float, float]] | None:
    """The origins of the page's glyphs whose font maps them to no character, or None when the
    page's text trace cannot be read."""
    try:
        trace = page.get_texttrace()
    except Exception:  # noqa: BLE001 — without it the shape test decides
        return None
    out: set[tuple[float, float]] = set()
    for span in trace or ():
        for ch in span.get("chars") or ():
            try:
                if chr(ch[0]) == _UNMAPPED:
                    out.add((round(float(ch[2][0]), 1), round(float(ch[2][1]), 1)))
            except (TypeError, ValueError, IndexError):
                continue
    return frozenset(out)


def _span_origin(span: dict) -> tuple[float, float] | None:
    origin = span.get("origin")
    if origin is None and span.get("chars"):
        origin = (span["chars"][0] or {}).get("origin")
    try:
        return (round(float(origin[0]), 1), round(float(origin[1]), 1))
    except (TypeError, ValueError, IndexError):
        return None


# …AND A SPAN THE EXTRACTOR HAS PADDED WITH REAL SPACES. On a justified line the extractor puts a
# real U+0020 into a wide gap between two words, and in the shifted font that is a character the
# font itself never set (its own space is code 3). Mukand 2024-25 standalone profit and loss
# (sheet 120) prints '(h) Expenditure transferred to Capital Accounts / Capital Work-in-Progress'
# as one span '\x03([SHQGLWXUH\x03 7UDQVIHUUHG\x03 WR\x03 &DSLWDO\x03 $FFRXQWV\x03 \x12\x03'; the
# test of shifted codes only refused it for those spaces, the caption stayed undecoded and bound
# no line, and its prior-year (1.06) was lost: the prior profit before tax read 125.98 against
# 127.04 printed. Such a span is decoded only where the page's text trace says its glyphs are the
# unmapped ones (a trace is needed: without one a padded span is never read as shifted). Each
# padding space stays a space; a real glyph of code 32 in that font (it is in the trace, the
# padding is not) is the font's '='.
def _first_glyph_origin(span: dict) -> tuple[float, float] | None:
    for ch in span.get("chars") or ():
        if (ch or {}).get("c", " ") != " ":
            try:
                return (round(float(ch["origin"][0]), 1), round(float(ch["origin"][1]), 1))
            except (KeyError, TypeError, ValueError, IndexError):
                return None
    return _span_origin(span)


def _padded_shifted_span(span: dict, fonts: frozenset[str],
                         unmapped: frozenset[tuple[float, float]] | None) -> bool:
    """A span in one of the page's shifted font names that holds real spaces, is otherwise made of
    shifted codes only, and whose first glyph the text trace finds unmapped."""
    text = _span_text(span)
    if not unmapped or " " not in text or str(span.get("font") or "") not in fonts:
        return False
    if not _shifted_codes_only(text.replace(" ", "")):
        return False
    origin = _first_glyph_origin(span)
    return origin is not None and origin in unmapped


def _unshifted_padded(text: str) -> str:
    """A padded span decoded, its padding spaces kept."""
    return " ".join(unshifted(part) for part in text.split(" "))


def in_shifted_font(span: dict, fonts: frozenset[str],
                    unmapped: frozenset[tuple[float, float]] | None = None) -> bool:
    """Whether ``span`` is set in the shifted font: one of the page's shifted font names, made of
    shifted codes only, and — where the page's text trace is given (`unmapped_glyph_origins`) — set
    in glyphs that map to no character; with no trace, not shaped as plain text (`_PLAIN_SPAN`).
    A span padded with real spaces counts where the trace says so (`_padded_shifted_span`)."""
    text = _span_text(span)
    if _padded_shifted_span(span, fonts, unmapped):
        return True
    if str(span.get("font") or "") not in fonts or not _shifted_codes_only(text):
        return False
    if unmapped:
        origin = _span_origin(span)
        if origin is not None:
            return origin in unmapped
    return not _PLAIN_SPAN.fullmatch(text)


def unshift_spans(spans, page=None, *, unmapped=None) -> int:
    """Decode, in place, the ``text`` of each span (``get_text("dict")`` shape) in a shifted font;
    the number decoded. ``page`` (or ``unmapped``, its `unmapped_glyph_origins`) tells the shifted
    glyphs from plain ones set under the same font name."""
    spans = list(spans)
    fonts = shifted_fonts(spans)
    n = 0
    if fonts and unmapped is None and page is not None:
        unmapped = unmapped_glyph_origins(page)
    for span in spans if fonts else ():
        if in_shifted_font(span, fonts, unmapped):
            text = span.get("text", "")
            # The dict shape carries no glyph origins, so a padded span's spaces all stay spaces.
            span["text"] = _unshifted_padded(text) if " " in text else unshifted(text)
            n += 1
    return n


def _unshifted_words(page) -> list[tuple] | None:
    """The page's words rebuilt from its characters when it prints in a shifted font
    (`shifted_fonts`), in ``page.get_text("words")``'s shape; None when it does not."""
    try:
        blocks = page.get_text("rawdict").get("blocks", [])
    except Exception:
        return None
    fonts = shifted_fonts(sp for block in blocks for line in block.get("lines", [])
                          for sp in line.get("spans", []))
    if not fonts:
        return None
    return _words_from_raw(blocks, fonts, unmapped_glyph_origins(page))


def _words_from_raw(blocks, fonts: frozenset[str],
                    unmapped: frozenset[tuple[float, float]] | None) -> list[tuple]:
    """`_unshifted_words` over a page's ``rawdict`` blocks, the shifted fonts and the unmapped
    glyph origins already known."""
    out: list[tuple] = []
    for bi, block in enumerate(blocks):
        for li, line in enumerate(block.get("lines", [])):
            token: list[tuple[str, tuple]] = []
            wno = 0

            def flush(bi=bi, li=li):
                nonlocal token, wno
                if token:
                    text = "".join(c for c, _ in token)
                    out.append((min(b[0] for _, b in token), min(b[1] for _, b in token),
                                max(b[2] for _, b in token), max(b[3] for _, b in token),
                                text, bi, li, wno))
                    wno += 1
                token = []
            for span in line.get("spans", []):
                shifted = in_shifted_font(span, fonts, unmapped)
                for ch in span.get("chars") or []:
                    c = ch.get("c", "")
                    if shifted and c == " ":
                        # padding the extractor put in, or the font's own code 32 ('=')
                        o = ch.get("origin") or (0, 0)
                        if unmapped and (round(float(o[0]), 1), round(float(o[1]), 1)) in unmapped:
                            c = unshifted(c)
                    elif shifted:
                        c = unshifted(c)
                    if not c or c.isspace() or ord(c[0]) < 32:
                        flush()
                        continue
                    token.append((c, tuple(ch.get("bbox") or (0, 0, 0, 0))))
            flush()
    return out


_CHROME_NEVER = frozenset({"total", "totals", "subtotal", "grand total"})
_CHROME_BAND = 0.12          # the top eighth of the page, where a running header is printed
# …AND THE FOOT OF THE PAGE, where the other half of the template is printed. A statement page
# carries a footer as reliably as a header — the folio, the entity's own name, and the boilerplate
# every IFRS filing prints under its statements ("The notes on pages 68 to 159 form part of these
# consolidated financial statements") — and none of it was being read as chrome.
#
# MEASURED ON 佳明集團 2025/26, whose footer block sits at y 0.915-0.940 of every face page. The
# sentence wraps, so reconstruction made TWO rows of it, and the page range landed in their value
# columns: 'The notes on pages' carrying 68 and 159, and 'statements. 分。' carrying the folio. All
# of it was swept into the residual bucket of whatever section the page belonged to, and published
# — `is_pl__other_operating_expenses` 68/159, `is_oci__other_equity_and_reserves_adj` 159 and 62,
# `bs_equity__other_reserves` 68/159 and 64, `cf_financing__other_financing_cash_flows` 68/159.
#
# 0.88, which is where the footer BLOCK starts and not where its English sentence does. The
# boilerplate is printed twice, once in each language, and the Chinese half sits a little higher:
# 0.892 against 0.902 on this filing. A band that reached only the English half left the Chinese
# one to be read on its own, which is worse than reading neither — the two were arriving in the
# same row, so dropping one of them would have promoted the other to a row of its own.
#
# THE DEEPEST GENUINE ROW MEASURED on the two HK filings is 0.898 (a figure of 15,280,000 in a
# note on page 28), so the band does overlap real content. That is what ``_CHROME_AMOUNT`` below
# is for, and why the repeat threshold is on PAGES: a line stating a grouped amount is never
# chrome however deep it is printed, and a line that is not printed on three pages is not a
# template. The band's job is only to say where to look.
_CHROME_FOOT_BAND = 0.88
_CHROME_MIN_PAGES = 3        # fewer repeats than this is a coincidence, not a template
# HOW FAR UP OR DOWN A FOOT LINE MAY WANDER between the pages it repeats on and still be the page
# template. A template is printed at a FIXED place; content lands wherever the content above it
# ended. That is the whole difference, and it is a wide one — measured over the five filings:
#
#   the boilerplate under 佳明's statements   spread 0.0000 over 5 pages
#   合计 (Total) at the foot of a PRC note    spread 0.0021 - 0.0120
#   期末余额 / 期初余额 / 单位：元             spread 0.0083 - 0.0153
#
# Without this test the foot band made CHROME KEYS out of 合计, 期末余额, 期初余额 and 单位：元 —
# the last row and the column headers of any PRC note long enough to run onto a second page — and
# a chrome key is grounds for dropping a row wherever it is printed. 0.001 of page height is under
# a point on A4: the same place, not merely a similar one.
_CHROME_FOOT_ALIGN = 0.001
# A line that states a GROUPED amount is a row, not chrome, whatever band it is printed in and
# however often its caption repeats. Cheap, and it keeps the two protections independent: the
# threshold decides what repeats, this decides what could have been a figure.
_CHROME_AMOUNT = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?")


def _chrome_key(text: str) -> str:
    """A top-of-page caption reduced to what repeats: case-folded, collapsed whitespace, and with
    every run of digits dropped.

    The digits are what makes a running header LOOK different on every page — "Acme Holdings
    Limited / Annual Report 2024   64" and the same line on page 65 are the same header. Dropping
    them is also why the key is never compared against a financial caption: those are matched
    whole, by a reader that has the row's figures, not by this.
    """
    import re as _re

    return " ".join(_re.sub(r"\d+", "", str(text or "")).split()).casefold()


# THE NAVIGATION A REPORT PRINTS ON EVERY PAGE — a side menu or a row of section tabs — is found by
# where it is printed and how often, not by what it says. Atlas Copco runs a menu down the left of
# every financial page (x 28-142 of 1032: "Consolidated income statement", "Consolidated balance
# sheet", "Notes", "Parent company"), Nokia down the right ("Contents / Business overview / … /
# Notes to the consolidated financial statements"), Repsol a row of eight tabs across the top.
# None is a horizontal strip naming an Indian report section, so `classify._navigation_strip` kept
# them: Atlas Copco's "Consolidated balance sheet" entry was read as the title of about fifty notes
# pages, which then became balance-sheet faces; Nokia's entries were glued into the captions they
# share a baseline with ("Translation differences Business overview"); Repsol's eight tabs filled
# the whole title zone. A line is navigation when it is printed, with the same words, at the same
# place on at least `_NAV_MIN_PAGES` pages, in a side band or the head or foot band, and when the
# page prints at least `_NAV_MIN_ITEMS` such lines in that band (one band down a side, one baseline
# across the head or foot). A running header or a notes banner is ONE line and is never navigation;
# a statement title is printed on one or two pages, not five.
_NAV_SIDE = 0.2
# A row of tabs is printed in the outer margin, above the running header: Repsol's at 0.024-0.040
# of the height. A table that runs over many pages repeats its column headings lower, just under the
# running header — 000709's guarantee schedule at 0.094 on eight pages — and is no menu.
_NAV_HEAD = 0.06
_NAV_FOOT = 0.94
# The entries of a side menu are stacked close: Atlas Copco's 0.02-0.03 apart, Nokia's 0.044. Three
# lines at the same places down the margin of a section (a heading at 0.06, a sub-heading at 0.59, a
# footer at 0.97, Asian Paints' sustainability pages) are not a menu.
_NAV_STACK = 0.06
_NAV_MIN_PAGES = 5
_NAV_GRID = 0.004            # the same place: on a grid of 0.4% of the page
_NAV_MIN_ITEMS = 3
_NAV_ROW = 0.006             # the tabs of one strip share a baseline
# A TABLE'S COLUMN HEADINGS ARE NOT A MENU. A 2-up statement spread prints the right page's
# "As at / 31st March, 2025 / 31st March, 2024 / Particulars / Note" in the sheet's outer fifth, at
# the same place on every statement page: Hindustan Unilever's sheets 143, 184 and 185 lost the
# period heading of their right half that way, the half was no longer seen to continue the
# balance sheet, and the Group's equity and liabilities went unread. A side menu names sections in
# words: a line down a side that is a date or a year alone is a column heading, and so, in any
# band, is a line of column-heading vocabulary alone ("Note", "Particulars", "As at", "(₹ in
# crores)", "ThUS$"). A menu entry that names the year ("Nokia in 2025") is still a menu entry. (A running header across the head may name the
# year — "ENI ANNUAL REPORT 2025 | REPORT | FINANCIAL STATEMENTS" — and stays template.)
_NAV_DATED = re.compile(
    r"^\s*(?:as\s+(?:at|on)\s+|(?:for\s+the\s+)?(?:year|period|quarter)s?\s+ended\s+)?"
    r"(?:\d{1,2}(?:st|nd|rd|th)?\s+)?(?:(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?,?\s+)?"
    r"(?:\d{1,2}(?:st|nd|rd|th)?,?\s+)?(?:19|20)\d{2}\*?\s*$", re.I)
_NAV_HEADING = re.compile(
    r"^\s*\(?\s*(?:note|note\s+no\.?|particulars|as\s+at|as\s+on|(?:for\s+the\s+)?(?:year|period)s?\s+ended"
    r"|amounts?(?:\s+in\b.*)?|(?:\S+\s+)?in\s+.*(?:crores?|lakhs?|millions?|thousands?|billions?).*"
    r"|rs\.?|₹|ths?us\$|us\$|\$)\s*\)?\s*$", re.I)


def navigation_template(pages) -> dict[int, list[tuple[float, float, float, float]]]:
    """The navigation lines of each page, as page-relative boxes — see above.

    `pages` is an iterable of `(index, width, height, lines)`, each line `(text, (x0, y0, x1, y1))`
    in page units."""
    from collections import defaultdict

    seen: dict[tuple, set[int]] = defaultdict(set)
    found: dict[int, list[tuple]] = defaultdict(list)
    for index, width, height, lines in pages:
        if not width or not height:
            continue
        for text, box in lines:
            text = str(text or "")
            if not text.strip() or _CHROME_AMOUNT.search(text) or _NAV_HEADING.match(text):
                continue
            key = _chrome_key(text)
            if not key or not any(c.isalpha() for c in key):
                continue
            x0, y0, x1, y1 = box[0] / width, box[1] / height, box[2] / width, box[3] / height
            band = ("L" if x1 <= _NAV_SIDE else "R" if x0 >= 1.0 - _NAV_SIDE
                    else "T" if y1 <= _NAV_HEAD else "B" if y0 >= _NAV_FOOT else None)
            if band is None or (band in ("L", "R") and _NAV_DATED.match(text)):
                continue
            sig = (key, band, round(x0 / _NAV_GRID), round(y0 / _NAV_GRID))
            seen[sig].add(index)
            found[index].append((sig, band, (x0, y0, x1, y1)))
    out: dict[int, list[tuple[float, float, float, float]]] = {}
    for index, entries in found.items():
        nav = [(sig[0], band, box) for sig, band, box in entries
               if len(seen[sig]) >= _NAV_MIN_PAGES]
        keep: list[tuple[float, float, float, float]] = []
        # A MENU NAMES SEVERAL PLACES: at least `_NAV_MIN_ITEMS` DIFFERENT entries. The same cell
        # repeated down a table printed over many pages at the same place — 000709's guarantee
        # note prints "否" (no) in its last column on nine pages — is a table, not a menu.
        for band in ("L", "R"):
            mine = sorted(((key, box) for key, b, box in nav if b == band), key=lambda e: e[1][1])
            run: list[tuple] = []
            for entry in mine + [None]:
                if entry is not None and (not run or entry[1][1] - run[-1][1][1] <= _NAV_STACK):
                    run.append(entry)
                    continue
                if len({key for key, _box in run}) >= _NAV_MIN_ITEMS:
                    keep += [box for _key, box in run]
                run = [entry] if entry is not None else []
        for band in ("T", "B"):
            mine = [(key, box) for key, b, box in nav if b == band]
            for key, box in mine:
                row = {k for k, o in mine if abs(o[1] - box[1]) <= _NAV_ROW}
                if len(row) >= _NAV_MIN_ITEMS:
                    keep.append(box)
        if keep:
            out[index] = keep
    return out


def _page_chrome(pdf, targets, nav_out: dict | None = None
                 ) -> tuple[frozenset[str], dict[int, tuple[tuple[float, ...], ...]]]:
    """The captions this filing prints at the top or the FOOT of page after page — its template,
    as ``(keys, foot_boxes)``: the keys every band contributes, and — for the FOOT band only —
    where on each page those lines are printed, in the page-relative box the word reader uses.

    WHY THE FOOT GETS BOXES AND THE HEAD DOES NOT. A running header is one line and lands on one
    row, so naming it is enough: ``row_reconstruct._is_noise_row`` matches the key and drops that
    row. The closing boilerplate under a statement is a SENTENCE, and a sentence wraps — so
    reconstruction cut it into pieces, and no piece's label is the key any more. The boxes let
    the reader refuse the words instead of the row, which is the only test a wrap cannot defeat,
    and it covers the notes pages too (``notes_extract`` is never handed the key set, and its
    prose reader would otherwise read the boilerplate as a note's narrative).

    WHY NOT A WORD LIST. Both the classifier and the row reader carry a regex of header wording
    ("annual report", "年報", …), and a filing whose running header is just its own name — which
    is the common HK house style — matches neither. The header then reached the reader as an
    ordinary label and, on a page where a figure happened to sit on its baseline, was published as
    a line item: an entity name carrying money, on the face of a statement.

    The signal used instead is structural and needs no vocabulary: a caption printed in the top
    band of at least ``_CHROME_MIN_PAGES`` of the pages being read is the page template, not a
    financial line. A statement caption cannot qualify — "Trade receivables" is printed once, on
    one page, in the body — and the threshold is on PAGES rather than occurrences so a word
    repeated many times down one page is untouched.

    Read from the text layer only. A scanned page contributes nothing here (it has no lines to
    read), and it does not need to: the header it repeats is the same one the native pages state.
    """
    heads: dict[str, set[int]] = {}
    foots: dict[str, set[int]] = {}
    tops: dict[str, list[float]] = {}
    # page -> the foot-band lines found on it, as (key, page-relative box).
    feet: dict[int, list[tuple[str, tuple[float, float, float, float]]]] = {}
    nav_pages: list[tuple] = []
    for ps in targets:
        if ps.index >= pdf.page_count:
            continue
        try:
            page = pdf[ps.index]
            width = max(page.rect.width, 1.0)
            height = max(page.rect.height, 1.0)
            page_lines = _text_lines(page)
            nav_pages.append((ps.index, width, height,
                              [("".join(sp.get("text", "") for sp in ln.get("spans", [])),
                                tuple(ln.get("bbox") or (0, 0, 0, 0))) for ln in page_lines
                               if _dir_rotation(ln.get("dir")) in (0, 360)]))
            # ON A ROTATED PAGE the text boxes are in the page's unrotated space while `page.rect`
            # is the page as displayed, so a line was measured against the wrong axis: Samsung
            # Electronics 2025 prints its four statements of changes in equity on /Rotate 90 pages
            # (p11-14), every row caption landed in the "foot band", and 'Profit for the year' and
            # 'Purchase of treasury shares' were learnt as page furniture and dropped from the
            # income statement and the cash flow. Measured as displayed (lane B2).
            rot = page.rotation_matrix if getattr(page, "rotation", 0) else None
            for line in page_lines:
                box = line.get("bbox") or (0, 0, 0, 0)
                if rot is not None:
                    import fitz as _fitz
                    shown = _fitz.Rect(box) * rot
                    box = (shown.x0, shown.y0, shown.x1, shown.y1)
                head = box[3] / height <= _CHROME_BAND
                foot = box[1] / height >= _CHROME_FOOT_BAND
                if not (head or foot):
                    continue
                text = "".join(sp.get("text", "") for sp in line.get("spans", []))
                if _CHROME_AMOUNT.search(text):
                    continue
                key = _chrome_key(text)
                # A KEY WITH NO WORD IN IT IS NO RUNNING HEADER: a lone "$" heads the first row of
                # many tables (Canadian Natural 2025), and as a chrome key it dropped the balance
                # sheet's uncaptioned grand totals "$ 91,830 $ 85,359" as noise.
                # …AND A CAPTION THAT IS A TOTAL'S WHOLE NAME IS NO HEADER EITHER: "Total" heads the
                # last column of many segment tables (Canadian Natural 2025), and as a key it would
                # drop every face row printed as a bare "Total" with its figures.
                if not key or not re.search(r"[^\W\d_]", key) or key in _CHROME_NEVER:
                    continue
                if head:
                    heads.setdefault(key, set()).add(ps.index)
                    continue
                foots.setdefault(key, set()).add(ps.index)
                tops.setdefault(key, []).append(box[1] / height)
                feet.setdefault(ps.index, []).append(
                    (key, (box[0] / width, box[1] / height,
                           box[2] / width, box[3] / height)))
        except Exception:                    # a malformed page must not stop extraction
            continue
    keys = {k for k, pages in heads.items() if len(pages) >= _CHROME_MIN_PAGES}
    foot_keys = {k for k, pages in foots.items()
                 if len(pages) >= _CHROME_MIN_PAGES
                 and max(tops[k]) - min(tops[k]) <= _CHROME_FOOT_ALIGN}
    boxes = {page: tuple(box for key, box in found if key in foot_keys)
             for page, found in feet.items()}
    # The navigation lines (`navigation_template`), by page, for the caller that asks: their words
    # are refused by box, as the foot template's are, on the pages the caller chooses.
    if nav_out is not None:
        nav_out.update(navigation_template(nav_pages))
    return (frozenset(keys | foot_keys),
            {page: found for page, found in boxes.items() if found})


def _without_foot_chrome(words: list, boxes: tuple[tuple[float, ...], ...]) -> list:
    """``words`` with those printed inside one of this page's foot-template lines removed.

    Containment, not a y band: the boilerplate's box is the box of ITS line, so a figure printed
    at the same depth in another column — which the measurements say exists, a note's last row can
    reach 0.898 — is outside it and kept. The word's centre is the test, so a word straddling the
    line's edge goes with whichever line holds most of it.
    """
    if not boxes:
        return words
    kept = []
    for word in words:
        bb = word.bbox
        cx, cy = (bb.x0 + bb.x1) / 2, (bb.y0 + bb.y1) / 2
        if any(x0 <= cx <= x1 and y0 <= cy <= y1 for x0, y0, x1, y1 in boxes):
            continue
        kept.append(word)
    return kept


def _dir_rotation(direction) -> int:
    """One text line's ``dir`` unit vector as a rotation in the sense :func:`text_rotation` returns.

    Factored out so the page's dominant angle and the per-line angle used to spot the page's
    horizontal chrome cannot drift apart: both read the same vector through this one function.
    """
    dx, dy = (direction or (1.0, 0.0))[:2]
    if abs(dx) >= abs(dy):
        return 0 if dx >= 0 else 180
    # y grows DOWNWARD in PyMuPDF page space, so words advancing in -y run up the page.
    return 90 if dy < 0 else 270


def _to_reading_space(box: BBox, rotation: int) -> BBox:
    """A page-space box expressed in reading space, for text drawn at ``rotation`` degrees.

    Reading space is where "down the page" is the direction successive lines advance and "across"
    is the direction words advance — which is what row grouping and column detection assume. The
    transform is the inverse rotation about the unit square, so the result stays normalized.
    """
    if rotation in (0, 360):
        return box
    if rotation == 90:                       # text runs bottom-to-top
        # Across the printed row is -y (words advance up the page), so reading-space x runs with
        # 1-y; successive rows advance in +x, so reading-space y is the page's x. Getting this
        # pair the wrong way round still yields rows — it yields them mirrored and bottom-to-top,
        # which reverses a statement's columns and its movements without failing anything.
        return BBox(x0=_clamp(1.0 - box.y1), y0=_clamp(box.x0),
                    x1=_clamp(1.0 - box.y0), y1=_clamp(box.x1))
    if rotation == 270:                      # text runs top-to-bottom
        return BBox(x0=_clamp(box.y0), y0=_clamp(1.0 - box.x1),
                    x1=_clamp(box.y1), y1=_clamp(1.0 - box.x0))
    return BBox(x0=_clamp(1.0 - box.x1), y0=_clamp(1.0 - box.y1),
                x1=_clamp(1.0 - box.x0), y1=_clamp(1.0 - box.y0))


def _rotation_at(lines: list[tuple[tuple[float, float, float, float], int]],
                 box: tuple[float, float, float, float]) -> int | None:
    """The rotation of the text line this word belongs to, or None if no line claims it.

    Matched by the word's centre against the line boxes, smallest box first, because a word is
    laid out inside exactly one line and nested boxes only ever mean a tighter fit is available.
    """
    best: tuple[int, float] | None = None
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    for (lx0, ly0, lx1, ly1), rot in lines:
        if lx0 - 0.5 <= cx <= lx1 + 0.5 and ly0 - 0.5 <= cy <= ly1 + 0.5:
            area = max(lx1 - lx0, 0.0) * max(ly1 - ly0, 0.0)
            if best is None or area < best[1]:
                best = (rot, area)
    return None if best is None else best[0]


# HOW FAR a character may start BEFORE the previous one ends, as a fraction of the font size, and
# still be the same word. Kerning tucks a glyph under its neighbour by a fraction of a point; two
# strings drawn separately and touching ("machinery" right-aligned in one column header,
# "installations" in the next) step back by several points, and PyMuPDF's word list, which splits
# on whitespace only, joins them into one word ("machineryinstallations") as wide as two columns.
_OVERDRAW_STEP = 0.3


def _overdrawn_words(page) -> dict[tuple, list[tuple]]:
    """Words PyMuPDF joined across a backward step of the pen, keyed by (text, rounded box), each
    mapped to its pieces as ``(x0, y0, x1, y1, text)``. Empty for almost every page."""
    try:
        blocks = page.get_text("rawdict").get("blocks", [])
    except Exception:                        # a malformed page keeps PyMuPDF's own words
        return {}
    out: dict[tuple, list[tuple]] = {}
    for block in blocks:
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                chars = span.get("chars") or []
                size = float(span.get("size", 0.0)) or 1.0
                token: list[dict] = []
                for ch in chars + [{"c": " "}]:
                    if not ch["c"].isspace():
                        token.append(ch)
                        continue
                    cuts = [k for k in range(1, len(token))
                            if token[k]["bbox"][0] < token[k - 1]["bbox"][2] - _OVERDRAW_STEP * size]
                    if cuts:
                        bounds = [0, *cuts, len(token)]
                        pieces = [token[a:b] for a, b in zip(bounds, bounds[1:])]
                        if all(len(pc) >= 2 for pc in pieces):
                            key = ("".join(c["c"] for c in token),
                                   round(token[0]["bbox"][0], 1), round(token[-1]["bbox"][2], 1))
                            out[key] = [(pc[0]["bbox"][0], min(c["bbox"][1] for c in pc),
                                         pc[-1]["bbox"][2], max(c["bbox"][3] for c in pc),
                                         "".join(c["c"] for c in pc)) for pc in pieces]
                    token = []
    return out


# A BRACKETED NEGATIVE SET WITH A SPACE AFTER ITS BRACKET: "( 111,807)". The text layer gives the
# "(" as a word of its own, and the row reader put it in the caption — "Income tax expense (" —
# while "111,807)" parsed as a positive figure. MEASURED on Vivo Energy Mauritius 2025 (p66): the
# tax expense came out +111,807 / +106,768 and the computed profit 753,153 / 730,046 against the
# 529,539 / 516,510 printed. Narrow on purpose: only a bare "(" immediately followed, on the same
# printed line and within about half a character height, by digits that close the bracket. A
# "(Note 5)" or "(a)" caption never matches. Surveyed on all 31 test filings: these two cells are
# the only ones.
_CLOSES_A_BRACKETED_FIGURE = re.compile(r"^\d[\d,]*(?:\.\d+)?\)$")


def _join_spaced_open_brackets(words: list[tuple]) -> list[tuple]:
    if not any(wd[4] == "(" for wd in words):
        return words
    out: list[tuple] = []
    k = 0
    while k < len(words):
        wd = words[k]
        nxt = words[k + 1] if k + 1 < len(words) else None
        if (nxt is not None and wd[4] == "(" and _CLOSES_A_BRACKETED_FIGURE.match(nxt[4])
                and tuple(wd[5:7]) == tuple(nxt[5:7])
                and 0 <= nxt[0] - wd[2] <= 0.6 * max(wd[3] - wd[1], 1.0)):
            out.append((wd[0], min(wd[1], nxt[1]), nxt[2], max(wd[3], nxt[3]),
                        "(" + nxt[4], *nxt[5:]))
            k += 2
            continue
        out.append(wd)
        k += 1
    return out


# THOUSANDS GROUPED WITH A SPACE: "13 400 370", "(5 619 017)". The text layer gives each digit group
# as a word of its own, about a fifth of a character height apart, and the row reader kept one
# group per column. MEASURED on Phoenix Beverages 2025 (MUR '000): every face figure kept only its
# first group — revenue 13 / 12 against 13 400 370 / 12 170 859 (p129), total assets 15 / 10 against
# 15 953 406 / 10 067 363 (p128) — and all 36 compared figures were wrong.
#
# A PAGE'S CONVENTION, decided on the page: the groups are joined only where the page prints at
# least `_SPACED_GROUP_MIN_CHAINS` such runs and more of them than numbers grouped with a comma.
# Surveyed on all 31 test filings: Phoenix Beverages' statement and note pages print 20 to 299
# runs each; elsewhere at most 4 on any page, and every one of those is a postal code ("400 001",
# Mumbai) or a telephone number on an address page, which stays as printed. The groups join only
# across a gap under `_SPACED_GROUP_GAP` of the word's height and on one printed line; the gap
# between two columns is several times that.
_SPACED_GROUP_LEAD = re.compile(r"^[(\-]?\d{1,3}$")
_SPACED_GROUP_NEXT = re.compile(r"^\d{3}\)?$")
_COMMA_GROUPED = re.compile(r"^[(\-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?\)?$")
_SPACED_GROUP_GAP = 0.45
_SPACED_GROUP_MIN_CHAINS = 5


def _next_group(a: tuple, b: tuple) -> bool:
    return (bool(_SPACED_GROUP_NEXT.match(b[4])) and tuple(a[5:7]) == tuple(b[5:7])
            and 0 <= b[0] - a[2] < _SPACED_GROUP_GAP * max(a[3] - a[1], 1.0))


def _join_spaced_thousands(words: list[tuple]) -> list[tuple]:
    chains = sum(1 for a, b in zip(words, words[1:])
                 if _SPACED_GROUP_LEAD.match(a[4]) and _next_group(a, b))
    if chains < _SPACED_GROUP_MIN_CHAINS:
        return words
    if chains <= sum(1 for wd in words if _COMMA_GROUPED.match(wd[4])):
        return words
    out: list[tuple] = []
    k = 0
    while k < len(words):
        wd = words[k]
        if _SPACED_GROUP_LEAD.match(wd[4]) and k + 1 < len(words) and _next_group(wd, words[k + 1]):
            parts, last = [wd[4]], wd
            j = k + 1
            while j < len(words) and _next_group(last, words[j]) and not parts[-1].endswith(")"):
                parts.append(words[j][4])
                last = words[j]
                j += 1
            out.append((wd[0], min(wd[1], last[1]), last[2], max(wd[3], last[3]),
                        ",".join(parts), *wd[5:]))
            k = j
            continue
        out.append(wd)
        k += 1
    return out


# The heading over a parent company's own notes, and over the group's — see `extract_pdf`'s
# ``notes_part``. "Annual" names the company's statements only where the filing ALSO prints the
# group's (the reader asks this only when the faces print both bases).
_COMPANY_NOTES_HEADING = re.compile(
    r"\bnotes\s+to\s+(?:the\s+)?(?:unconsolidated|separate|stand-?alone|company(?:['’]s)?|"
    r"parent\s+company(?:['’]s)?|annual)\s+financial\s+statements\b", re.IGNORECASE)
#: HELD BACK (stage S2 of the 50-country plan; the one place to switch it on). When on, the notes
#: printed after a "Notes to the stand-alone / separate / company's / annual financial statements"
#: heading are read as standalone. Measured rules-only on 50 countries and 31 corpus filings, it
#: fired on three filings only (Hindustan Unilever, Asian Paints, JSW Steel) and on none of the
#: countries it was designed on (Siemens AG, ICTSI's parent notes). On both Ind AS filings it read
#: the company's notes as standalone correctly, and the note part then stood beside the face row
#: it breaks down without being settled against it (`stages.note_sourced` face settlement): HUL
#: standalone total assets 78,313 / 77,076 printed -> 79,068 / 77,828; Asian Paints standalone
#: total non-current assets 12,828.03 -> 14,632.19, current assets 17,256.23 -> 12,988.62, total
#: assets 30,084.26 -> 27,620.81 (and the prior year), all right before. On again once the note
#: part settles against a standalone face row the way it does on the consolidated side.
COMPANY_NOTES_HEADING_SETS_THE_BASIS = False

_GROUP_NOTES_HEADING = re.compile(
    r"\bnotes\s+to\s+(?:the\s+)?(?:consolidated|group)\s+financial\s+statements\b", re.IGNORECASE)


def _join_split_figures(words: list[tuple]) -> list[tuple]:
    """One printed figure the text layer split into words, joined back into one word.

    The digit groups are joined first: a bracket set apart from a figure grouped with spaces,
    "( 52 079)", closes its bracket only once "52" and "079)" are one word. In the other order the
    "(" was left alone in the caption and "52,079)" read as +52,079. No test filing prints both
    conventions on one page today (Vivo prints "( 111,807)", Phoenix "(52 079)").

    THE PAGE'S FIGURES ARE PUT IN ONE SHAPE FIRST (`_figures_in_one_shape`): a minus printed as a
    dash, dot thousands and a currency mark set tight against the figure are read here, once, so
    every reader after this one sees "-96", "22,980,532" and "2,389,063,462".
    """
    words = _figures_in_one_shape(words)
    joined = _join_spaced_thousands(words)
    if len(joined) < len(words):
        joined = _decimal_commas_of_a_spaced_page(joined)
    return _join_spaced_open_brackets(joined)


# A MINUS PRINTED AS A DASH, set tight against the figure: "–96 131" (Atlas Copco 2025, every
# negative of its statements, p105-108), "–13,975" (OMV 2025). The en dash (U+2013), the figure dash
# (U+2012) and the minus sign (U+2212) are the minus a typesetter uses; the row reader's number shape
# knows the ASCII hyphen only, so each negative was text — "–96" opened the caption and "131" was the
# figure. Only a dash glued to digits: a dash standing alone is the nil mark and stays one.
_DASH_MINUS = re.compile(r"^(\(?)[‒–−](\d[\d,. ]*\)?)$")


# DOT THOUSANDS, decided on the page: "22.980.532", "(141.025.025)" (Türk Telekom 2025, every figure of
# its statements). Read with a comma for thousands, a two-group figure was no number at all and a
# one-group one ("346.507") a decimal a thousand times too small. The page's convention is decided by
# its UNAMBIGUOUS figures — two dot groups or more, or one with a decimal comma after it — and only
# where the page prints at least `_DOT_GROUPED_MIN` of them and no unambiguous comma-grouped figure.
# A date ("31.12.2025") has a two-digit group and is never one; a bilingual page that prints its
# Indonesian prose with dots and its figures with commas (Astra, p426) has comma figures and is left
# as printed.
_DOT_GROUPED_SURE = re.compile(r"^\(?-?\d{1,3}(?:\.\d{3}){2,}(?:,\d+)?\)?$|^\(?-?\d{1,3}\.\d{3},\d+\)?$")
_COMMA_GROUPED_SURE = re.compile(r"^\(?-?\d{1,3}(?:,\d{3}){2,}(?:\.\d+)?\)?$|^\(?-?\d{1,3},\d{3}\.\d+\)?$")
_DOT_GROUPED_ANY = re.compile(r"^(\(?-?)(\d{1,3}(?:\.\d{3})+)(?:,(\d+))?(\)?)$")
_DOT_GROUPED_MIN = 5


# A CURRENCY MARK SET TIGHT AGAINST THE FIGURE: "US$2,389,063,462" (ICTSI 2025, the first row of every
# block and most totals, p95-100). It was no number, so the figures became words of the caption and
# the caption was welded onto the next row. Only a whole grouped amount after the mark — "$0.001 par
# value", "HK$4.14" and "US$(000)" are not — and only in FIGURE COLUMNS: a printed row that ends on
# two such amounts or more with nothing but figures between them, on a page that prints at least
# `_GLUED_CURRENCY_MIN` such rows. A remuneration band ("HK$1,500,001 to HK$2,000,000", 1966 p30,
# 佳明 p25) and an amount in a sentence ("US$50,000,000 guaranteed notes", 1966 p86) are left alone:
# surveyed on every page of the 31 test filings, no other page passes.
_GLUED_CURRENCY = re.compile(
    r"^(\(?)(?:[A-Z]{0,3}\$|€|£|¥|₱|₹|R\$)(\(?-?\d{1,3}(?:,\d{3})+(?:\.\d+)?\)?)$")
_GLUED_CURRENCY_MIN = 1
_PLAIN_FIGURE = re.compile(r"^\(?-?\d{1,3}(?:,\d{3})*(?:\.\d+)?\)?$|^[-–—]$")


def _glued_currency_lines(words: list[tuple]) -> set[int]:
    """The words (by position in ``words``) of printed rows that END on two glued-currency amounts or
    more, with nothing but figures and nil dashes between them — see `_GLUED_CURRENCY`. A row is the
    words on one baseline (the text layer gives each cell of a table a line of its own)."""
    order = sorted(range(len(words)), key=lambda k: ((words[k][1] + words[k][3]) / 2, words[k][0]))
    rows: list[list[int]] = []
    for k in order:
        yc = (words[k][1] + words[k][3]) / 2
        half = max(words[k][3] - words[k][1], 1.0) / 2
        if rows and abs(yc - rows[-1][1]) <= half:
            rows[-1][0].append(k)
        else:
            rows.append([[k], yc])
    out: set[int] = set()
    lines = 0
    for members, _yc in rows:
        members.sort(key=lambda k: words[k][0])
        glued: list[int] = []
        for k in reversed(members):
            t = words[k][4]
            if _GLUED_CURRENCY.match(t):
                glued.append(k)
            elif not _PLAIN_FIGURE.match(t):
                break
        if len(glued) >= 2:
            out.update(glued)
            lines += 1
    return out if lines >= _GLUED_CURRENCY_MIN else set()


def _figures_in_one_shape(words: list[tuple]) -> list[tuple]:
    """The page's words with its figures printed in the one shape the readers know — see
    `_DASH_MINUS`, `_DOT_GROUPED_SURE` and `_GLUED_CURRENCY`. A word that is not a figure is untouched."""
    dot_page = (sum(1 for wd in words if _DOT_GROUPED_SURE.match(wd[4])) >= _DOT_GROUPED_MIN
                and not any(_COMMA_GROUPED_SURE.match(wd[4]) for wd in words))
    currency_words = _glued_currency_lines(words)
    out: list[tuple] = []
    for k, wd in enumerate(words):
        text = wd[4]
        new = _DASH_MINUS.sub(r"\1-\2", text)
        if k in currency_words:
            new = _GLUED_CURRENCY.sub(r"\1\2", new)
        if dot_page and (m := _DOT_GROUPED_ANY.match(new)) is not None:
            lead, body, decimals, close = m.groups()
            new = lead + body.replace(".", ",") + (f".{decimals}" if decimals else "") + close
        out.append(wd if new == text else (*wd[:4], new, *wd[5:]))
    return out


# A DECIMAL COMMA ON A PAGE THAT GROUPS ITS THOUSANDS WITH SPACES: Sasol 2026 prints its earnings per
# share as "18,99" beside "272 118" (p24). A comma followed by one or two digits is no thousands group
# — a group has three — so on a page whose thousands are spaces (`_join_spaced_thousands` joined
# them, with a comma) it is the decimal point. Read as thousands, basic earnings per share were 1,899.
_SHORT_DECIMAL_COMMA = re.compile(r"^(\(?-?\d{1,3}),(\d{1,2}\)?)$")


def _decimal_commas_of_a_spaced_page(words: list[tuple]) -> list[tuple]:
    return [wd if not _SHORT_DECIMAL_COMMA.match(wd[4])
            else (*wd[:4], _SHORT_DECIMAL_COMMA.sub(r"\1.\2", wd[4]), *wd[5:]) for wd in words]


# TEXT PRINTED SIDEWAYS IN THE MARGIN OF AN UPRIGHT PAGE IS NOT THE PAGE'S TEXT. An ASX
# announcement stamps "For personal use only" down the left edge of every page (BHP 2026), Ryanair
# prints its ribbon "RYANAIR GROUP ANNUAL REPORT 2026" up the left margin, Singtel and Sasol their
# section tabs down the right edge. Each word box is tall, so it joined whichever body row lies at
# its centre: BHP's "Profit after taxation" became "only Profit after taxation" and was swept into
# operating expenses (13,026 inside operating profit), Ryanair's "RYANAIR" took each page's folio
# as a figure, and Singtel's tab "Overview" split the title "CONSOLIDATED STATEMENT / OF
# COMPREHENSIVE INCOME". The line's own writing direction says it is sideways and its box says it
# is in the margin; a sideways column heading inside a table is neither in the margin nor dropped.
_SIDE_MARGIN = 0.1


def in_side_margin(box, width: float) -> bool:
    """Whether a line box (page units) lies wholly in the left or right tenth of the page."""
    return box[2] <= _SIDE_MARGIN * width or box[0] >= (1.0 - _SIDE_MARGIN) * width


# A page whose sideways text is not confined to its margins prints a table or a half sideways
# (JSW Steel's sheet 219: the equity statement set a quarter-turn, its title drawn up the left
# edge); its margin lines are that table's, and nothing is dropped.
_SIDEWAYS_BODY_CHARS = 40


def margin_only_sideways(lines, width: float) -> bool:
    """Whether every sideways line of a page (`(box, rotation, chars)`) stands in its side margins."""
    body = sum(chars for box, rot, chars in lines
               if rot not in (0, 360) and not in_side_margin(box, width))
    return body < _SIDEWAYS_BODY_CHARS


def _sideways_margin_boxes(page, w: float) -> list[tuple[float, float, float, float]]:
    """The boxes of the text lines an UPRIGHT page draws at another angle in its side margins,
    when that is the only sideways text it prints."""
    lines = [(tuple(ln.get("bbox") or (0.0, 0.0, 0.0, 0.0)), _dir_rotation(ln.get("dir")),
              sum(len(sp.get("text", "").strip()) for sp in ln.get("spans", [])))
             for ln in _text_lines(page)]
    if not margin_only_sideways(lines, w):
        return []
    return [box for box, rot, chars in lines
            if rot not in (0, 360) and chars and in_side_margin(box, w)]


def _native_words(page, w: float, h: float, rotation: int | None = None) -> list[Word]:
    """The page's words, in reading space, with the words drawn at some OTHER angle removed.

    A page whose statement is printed sideways still prints its chrome upright: the page number,
    the running header, and on an HKEX filing the statement's own title and period. Those words
    are a quarter-turn from the body, so putting them through the body's transform lands them in
    the middle of the matrix — inventing rows, and gluing a caption to the running header. They
    are identified by their own line's ``dir``, not by position, so a genuinely sideways word near
    the page edge is kept and an upright figure in the body is still dropped.

    Only rotated pages pay for this: an upright page has no other angle to disagree with, so the
    word list is built exactly as before.
    """
    rot = text_rotation(page) if rotation is None else rotation
    upright = rot in (0, 360)
    lines: list[tuple[tuple[float, float, float, float], int]] = []
    margin: list[tuple[float, float, float, float]] = []
    if not upright:
        lines = [(tuple(ln.get("bbox") or (0.0, 0.0, 0.0, 0.0)), _dir_rotation(ln.get("dir")))
                 for ln in _text_lines(page)
                 if any(sp.get("text", "").strip() for sp in ln.get("spans", []))]
    else:
        margin = _sideways_margin_boxes(page, w)
        if margin:
            # Each word is matched to ITS line (`_rotation_at`, the smallest box that holds it):
            # BHP's stamp line spans the left edge from y 277 to 565 and the captions start
            # inside that box, so a box test alone dropped "Profit" of "Profit after taxation".
            lines = [(tuple(ln.get("bbox") or (0.0, 0.0, 0.0, 0.0)), _dir_rotation(ln.get("dir")))
                     for ln in _text_lines(page)
                     if any(sp.get("text", "").strip() for sp in ln.get("spans", []))]
    out: list[Word] = []
    words = _unshifted_words(page)
    if words is None:
        words = page.get_text("words")
    overdrawn = _overdrawn_words(page)
    if overdrawn:
        split: list[tuple] = []
        for word in words:
            pieces = overdrawn.get((word[4], round(word[0], 1), round(word[2], 1)))
            split.extend(pieces if pieces else [word])
        words = split
    words = _join_split_figures(words)
    for x0, y0, x1, y1, text, *_ in words:
        if not text.strip():
            continue
        if lines:
            at = _rotation_at(lines, (x0, y0, x1, y1))
            if at is not None and at != rot and (not upright or any(
                    bx0 - 0.5 <= (x0 + x1) / 2 <= bx1 + 0.5
                    and by0 - 0.5 <= (y0 + y1) / 2 <= by1 + 0.5
                    for bx0, by0, bx1, by1 in margin)):
                continue
        page_box = BBox(x0=_clamp(x0 / w), y0=_clamp(y0 / h),
                        x1=_clamp(x1 / w), y1=_clamp(y1 / h))
        if upright:
            out.append(Word(text=text, bbox=page_box))
        else:
            # Layout logic reads the rotated box; provenance keeps the page-space one so
            # click-to-source still highlights where the figure is actually drawn.
            out.append(Word(text=text, bbox=_to_reading_space(page_box, rot),
                            page_bbox=page_box))
    return out


def extract_pdf(data: bytes, doc, ctx: PipelineContext, *, scope=None,
                normalisation=None) -> int:
    """Extract line items from a PDF into ``doc.line_items``. Returns the count added.

    ``scope``/``normalisation`` are the reading rules of the rulebook the RUN was pinned to
    (``stages.extract.reconstruction_rules``). Omitting them falls back to the rulebook shipped as
    the one in force, which is what a run started without an ontology is read with — a run that
    does name a rulebook must be read by that one, or its pin only decided how its figures were
    mapped and not which column they came from.
    """
    try:
        import fitz  # PyMuPDF
    except ImportError:
        ctx.log("extract:pymupdf_missing")
        return 0
    try:
        pdf = fitz.open(stream=data, filetype="pdf")
    except Exception as exc:  # corruption already surfaced by the integrity stage
        ctx.log(f"extract:pdf_open_failed:{exc}")
        return 0

    # Prefer statement pages (face + notes). Also include SCANNED pages even if they didn't
    # classify — a scanned page has no text layer to match a title against, so it would
    # otherwise be dropped before ever reaching the OCR path. Fall back to all pages if
    # nothing was classified at all. The rule lives in `services.page_reading`, because the Page
    # Scope screen says what each page is read for and has to say it by the same rule.
    from app.services.notes_extract import without_empty_duplicates
    from app.services.page_reading import default_targets, narrow_targets

    targets = default_targets(doc.pages)

    # A LINE DECLARED `anywhere` MEANS EVERY PAGE, and this is where that has to be honoured.
    #
    # The route's name promised the whole filing and it could not deliver it — a page nothing
    # reconstructs has no rows, so "search everywhere" had nowhere to search. `note_sections.
    # open_to` lifting the section narrowing was the only behaviour the route had, and that only
    # widens which NOTES a line may read. The pages beyond the statements and the notes — a
    # directors' report, a five-year summary, an unclassified schedule — were never read at all,
    # by any route.
    #
    # GATED ON THE CONFIGURATION, NOT ON A SETTING. Reading every page costs a reconstruction pass
    # per page and puts rows with no statement and no note into `doc.line_items`, so it happens
    # only where an author asked for it. None of the shipped 527 lines declares `anywhere`, so this
    # widening costs a shipped run nothing.
    #
    # WHAT SUCH A ROW IS AND IS NOT. It is a printed caption with figures and a page provenance,
    # citable by page (`services.face_context.other_page_rows`). It is NOT a statement row: its
    # page carries no statement, so it reaches no alias matching in `stages.map_ontology` through
    # the statement gate, and the units its figures are stated in are the DOCUMENT's rather than a
    # verified page scale — `stages.line_item_llm` flags a figure taken off one for that reason.
    from app.services import line_item_routes

    widened_pages: set[int] = set()
    if line_item_routes.any_reads_every_page(getattr(ctx, "line_items", None)):
        # BY INDEX, NOT BY OBJECT. `PageSource` is a pydantic model and compares by field value,
        # so two blank pages of the same size are `==` and an identity test written as `not in`
        # would report a page already targeted as newly widened.
        already = {int(getattr(t, "index", -1)) for t in targets}
        widened = [p for p in doc.pages if int(getattr(p, "index", -1)) not in already]
        # ONLY THE PAGES THAT PRINT ONE OF THOSE LINES' NAMES. Reconstructing every other page
        # cost 56 to 106 pages a filing — 688008's capture went from 26 s to 49 s — for rows the
        # request then drops: `face_context.other_page_rows` sends a line only the rows captioned
        # with one of its names. The same test is asked of the page's text first, so a page that
        # cannot hold such a row is not read. A page with no text layer is kept (its words come
        # from OCR, which is not run here), and so is every page when a line names no row of two
        # words, which is when `other_page_rows` sends every page too.
        widened = _pages_printing_a_name(pdf, widened, getattr(ctx, "line_items", None), ctx.log)
        widened_pages = {int(getattr(p, "index", -1)) for p in widened}
        if widened:
            # READ LAST, AND READ AS NOTHING BUT ROWS. Interleaved in page order a widened page
            # broke the note continuation across it and had its own text read as notes: on 000883
            # the notes went from 506 tables to 559 and were renumbered, and a debt-investments
            # part summed 651 rows of the wrong note into 355bn. After every other page, and with
            # no notes reader (below), nothing an ordinary run reads can change.
            targets = list(targets) + widened
            ctx.log(f"extract:anywhere_route_widened_pages={len(widened)} "
                    f"(a line declares route=anywhere, so every page is reconstructed and not "
                    f"only the statements and the notes)")

    # Honour an explicit user page scope (from the Page Scope screen): keep only pages the
    # user chose to include. An empty selection is treated as "no restriction" so a stray
    # empty list can never silently extract nothing. Then the sections a person switched off:
    # a page read only for those is dropped here, and a page shared with a section still on is
    # read for that one, its other parts skipped below (`off`).
    deferred = getattr(ctx, "page_scope_deferred", None)
    off = set() if deferred else set(ctx.sections_off or ())
    if off:
        ctx.log(f"extract:sections_off={sorted(off)}")
    # WHAT A PERSON'S CHOICES LEAVE UNREAD is recorded, not only logged: a page left out here has no
    # rows, and without the record a statement nobody read reads as one the filing does not have.
    from app.services import unread_pages
    dropped: list = []
    if deferred:
        # Page Scope NOT applied here (`stages.extract._defer_page_scope`): every page is read, and
        # what Page Scope would leave out is recorded for a fallback to drop.
        would: list = []
        narrow_targets(targets, deferred["included"], deferred["sections_off"], dropped=would)
        deferred["unread"] = [unread_pages.entry(p, reason) for p, reason in would]
        deferred["dropped_pages"] = {int(getattr(p, "index", -1)) for p, _r in would}
    else:
        targets = narrow_targets(targets, ctx.included_pages, off, log=ctx.log, dropped=dropped)
    doc.unread_pages = [unread_pages.entry(p, reason) for p, reason in dropped]

    number_format = _resolve_number_format(ctx, doc)
    # The page template is learnt from the pages an ordinary run reads, so a widened page cannot
    # change what is chrome on them.
    chrome_nav: dict = {}
    chrome, chrome_feet = _page_chrome(
        pdf, [t for t in targets if int(getattr(t, "index", -1)) not in widened_pages],
        nav_out=chrome_nav)
    doc.page_chrome = sorted(chrome)
    if chrome:
        ctx.log(f"extract:page_chrome={sorted(chrome)[:6]}")
    if chrome_feet:
        ctx.log(f"extract:page_foot_chrome_pages={len(chrome_feet)}")
    ocr = None
    # A HOSTED DOCUMENT ENGINE (Kensho Extract), when the admin chose one: sent the whole PDF
    # once, on the first page that needs it, and its answer read for the pages chosen
    # (`extraction.document_reader_pages`). A page it did not return is read as before.
    engine = _resolve_document_engine(ctx)
    engine_words: dict | None = None
    engine_every_page = ctx.settings.extraction.document_reader_pages == "all"
    added = 0
    ordinal = len(doc.line_items)
    # THE PREVIOUS PAGE'S LAST CAPTIONED ROW, so a caption broken across the page can be put back
    # together. Carried as the ROW and the statement it was read as: the row because the completed
    # caption has to be written back onto the thing that holds the figures, and the statement
    # because a fragment opening a cash-flow page is not the tail of a balance-sheet caption. Only
    # a row that HAS figures is carried — see
    # `row_reconstruct._caption_continued_from_the_previous_page`, whose whole subject is the
    # caption whose figures were printed on the page before its last line.
    carried: tuple[LineItem, str | None, int] | None = None
    # The (number, title) of the note still open at the end of the last NOTES page seen, so a
    # footnote legend that opens its page with no heading of its own (see ``extract_note_tables``)
    # still attaches to the note it explains. A non-NOTES page in between breaks the run.
    notes_carry: tuple | None = None
    # The two-level column grid (period band over measure band) the last NOTES page was read with.
    # A PRC related-party note prints that header once and runs for eight pages; without the carry
    # every page after the first reads its four columns positionally again — a 坏账准备 provision
    # back in the "prior" slot three rows later. Reset with `notes_carry`, on the same break.
    notes_grid = None
    # The SUB-HEADING still open when the last NOTES page ended, carried for the same reason and
    # reset on the same boundary. A mainland note prints `长期应付款：` at the foot of a page
    # and its counterparty rows at the top of the next; a row whose caption is a company name has
    # nothing else to identify it by. See `row_reconstruct.build_line_items`' `carry_group`.
    notes_group: str | None = None
    # The PRINTED-COLUMN header (`row_reconstruct.HeaderModel`) the last NOTES page's open note was
    # named by, carried and reset with the grid — and, like it, used only by rows that print no
    # header of their own and whose figures fit it.
    notes_header = None
    # THE NOTES' TOP-LEVEL CHAPTER, as ``[numeral, highest ordinal seen]``. A mainland filing
    # numbers its notes WITHIN each chapter, so the chapter is half of a note's identity — see
    # ``notes_extract.read_chapter``. A mutable cell because the reader updates it while walking a
    # page and the strictly-increasing rule that identifies a chapter needs the highest ordinal so
    # far.
    #
    # DELIBERATELY NOT RESET WITH ``notes_carry``, which the two lines above are. Those two carry
    # state about ONE note and a non-notes page ends that note; a chapter heads a run of notes and
    # is printed once at its start, so a filing that puts a face page or a signature page inside
    # its notes would lose every chapter after it. There is nothing to reset TO either: the
    # chapter only ever advances.
    # The fourth cell is the last note number read in the chapter — see `extract_note_tables`;
    # the fifth, the English company chapter open (its Roman ordinal, or 0) —
    # `notes_extract.company_chapter_step`.
    notes_chapter: list = [None, 0, "", None, 0]
    # ONE EXCEPTION: THE STATEMENTS OPEN THE NOTES' OWN NUMBERING. A chapter read BEFORE the
    # financial statements is the report's front matter or governance section, not the notes, and
    # its numerals must not gate the notes' (the strictly-increasing rule refuses any chapter not
    # above the highest seen). 中山公用 000685 prints governance chapters 八、 to 十七、 (十七、公司子公司
    # 重大事项, page 114) on pages the classifier calls notes; carried into the notes they refused
    # 三、 to 十七、 there, and every note of chapters 七 to 十七 came out as 十七、84. The cell is
    # cleared once, on the first balance-sheet face page; a face page inside the notes (a cash-flow
    # supplement) never clears it.
    statements_open = [False]
    # THE NEWEST YEAR EACH NOTE HAS NAMED, for a note whose comparative block is printed on a page
    # of its own — see `extract_note_tables`' ``note_years``. Cleared where the statements open,
    # with the chapter: nothing read before them is a note they continue.
    note_years: dict = {}
    # THE RULEBOOK'S OWN VOCABULARY, so reconstruction can tell a wrapped caption's first
    # line from a line item that simply has no figures this year. A CSRC balance sheet prints
    # every template line whether the filer uses it or not, and on such a filing the two are
    # spaced identically — see ``services.mapping.known_captions`` for what it cost. Read once
    # per run rather than per page: the rulebook does not change while a document is read.
    captions = known_captions(getattr(ctx, "ontology", None)) \
        if getattr(ctx, "ontology", None) is not None else frozenset()

    # THE FILING'S OWN YEAR, as its statements print it, for placing a dated column heading in a
    # note ("2023" in a 2024 report is the comparative). Read off the faces already reconstructed,
    # and re-read only when more face rows have arrived.
    reporting: list = [-1, None]

    def _reporting_year() -> int | None:
        if reporting[0] != len(doc.line_items):
            reporting[0], reporting[1] = len(doc.line_items), face_reporting_year(doc.line_items)
        return reporting[1]

    # WHOSE THE NOTES ARE, decided before the first notes page is read: a note that prints no basis
    # of its own is read on the one basis the face statements print (`services.face_bases`). Over
    # `doc.pages` — every page the classifier read, after a person's overrides — and not over
    # `targets`, so the Page Scope screen narrows which pages are read but never whose the notes
    # are. Only STANDALONE is applied: on a face that prints only consolidated statements the row
    # builder's default already is the face's basis, and the notes are left exactly as they were.
    from app.services.face_bases import face_bases
    faces = face_bases(doc.pages)
    notes_basis = Basis.STANDALONE if faces.sole == "standalone" else None
    ctx.log(f"extract:face_bases={faces.describe()}"
            + (" (a note that prints no basis of its own is read as standalone)"
               if notes_basis else ""))

    # WHOSE NOTES THESE ARE, WHERE THE NOTES SAY SO. A filing that prints the parent company's own
    # statements after the group's prints their notes under a heading of their own: Siemens 2025's
    # "3. Notes to Annual Financial Statements" of Siemens AG (sheet 113, after the AG's balance sheet
    # and income statement on 111-112), Lucky Cement's "Notes to the Unconsolidated Financial
    # Statements" (sheet 240). With both bases on the faces no single default applies, and a note
    # that prints no basis took the row builder's consolidated default: the AG's other receivables
    # 1,448 / 1,836 (sheet 118) reached the group's current assets. The heading's basis holds for
    # the notes after it until a heading names the group's notes; the CAS chapter 母公司财务报表主要
    # 项目注释 is read by `notes_extract` itself and is untouched.
    notes_part: list = [None]
    both_bases = {"consolidated", "standalone"} <= set(faces.bases or ())

    def _notes_heading_basis(region: list, page_index: int) -> None:
        if not COMPANY_NOTES_HEADING_SETS_THE_BASIS or not both_bases or not region:
            return
        top = sorted((w for w in region if w.bbox.y0 < 0.25), key=lambda w: (round(w.bbox.y0, 2), w.bbox.x0))
        text = " ".join(w.text for w in top)
        if _GROUP_NOTES_HEADING.search(text):
            notes_part[0] = None
        elif _COMPANY_NOTES_HEADING.search(text):
            if notes_part[0] is None:
                ctx.log(f"extract:page={page_index}:notes_of_the_company_from_here")
            notes_part[0] = Basis.STANDALONE

    def _read_notes(region: list, page_index: int, source_kind: str, fold,
                    carry_note, carry_grid, carry_group, carry_header=None):
        """Read ``region`` as note text and return the carries the next page continues with."""
        from app.services.notes_extract import extract_note_tables
        _notes_heading_basis(region, page_index)
        grids: list = []
        groups: list = []
        headers: list = []
        opened: list = []
        tables = extract_note_tables(region, page_index=page_index,
                                     document_id=doc.content_hash, source_kind=source_kind,
                                     scope=scope, normalisation=normalisation,
                                     carry_note=carry_note, log=ctx.log,
                                     carry_grid=carry_grid, grid_out=grids,
                                     carry_group=carry_group, group_out=groups,
                                     chapter=notes_chapter,
                                     known_captions=captions, page_fold=fold,
                                     carry_header=carry_header, header_out=headers,
                                     default_basis=notes_basis or notes_part[0],
                                     reporting_year=_reporting_year(), open_out=opened,
                                     note_years=note_years)
        doc.notes.extend(tables)
        # The BASIS travels with the note, so a note continued onto the page where the
        # company-only chapter opens stays the group's — see `extract_note_tables`.
        # The note still open when this page ended is the LAST section, so its grid — None
        # included — is what the next page's continuation inherits. Its printed-column header too.
        # The LAST SECTION OPENED, which an empty one at the page's foot is too — see `open_out`.
        return ((opened[-1] if opened
                 else (tables[-1].note_number, tables[-1].title, tables[-1].basis,
                       tables[-1].basis_from) if tables
                 else carry_note),
                grids[-1] if grids else None,
                groups[-1] if groups else None,
                headers[-1] if headers else None)

    # THE NEXT PAGE'S WORDS, read ahead when a figure wrapped over the page break into them — see
    # `row_reconstruct.fuse_figures_wrapped_over_the_page`. Keyed by page index; the page's own
    # iteration takes them instead of reading the page again.
    read_ahead: dict[int, list] = {}
    following = {id(t): targets[i + 1] for i, t in enumerate(targets[:-1])}

    def _plain_native_words(nxt) -> list | None:
        """The next page's words as the native branch below reads them, or None when that page
        would not be read that way (scanned, an engine page, sideways text, a person's cut)."""
        if (nxt is None or nxt.kind != PageKind.NOTES or nxt.source_kind != PageSourceKind.NATIVE
                or nxt.index >= pdf.page_count or int(nxt.index) in widened_pages
                or (nxt.evidence or {}).get("override_parts")
                or (engine is not None and engine_every_page)):
            return None
        nxt_page = pdf[nxt.index]
        if text_rotation(nxt_page):
            return None
        rect = nxt_page.rect
        return _native_words(nxt_page, max(rect.width, 1.0), max(rect.height, 1.0), rotation=0)

    for ps in targets:
        if ps.index >= pdf.page_count:
            continue
        if (not statements_open[0] and ps.kind == PageKind.FACE
                and ps.statement == StatementType.BALANCE_SHEET.value):
            statements_open[0] = True
            note_years.clear()
            if notes_chapter[0]:
                ctx.log(f"extract:page={ps.index}:statements_open_notes_numbering"
                        f"(forgot_chapter={notes_chapter[0]}、{notes_chapter[2]})")
                notes_chapter[:] = [None, 0, "", None, 0]
                # Nor does a section open before the statements continue into them.
                notes_carry, notes_grid, notes_group, notes_header = None, None, None, None
                # What those chapters numbered keeps its number, out of the notes' namespace: with
                # the notes now numbered as their own, 000685's governance 九、1 (员工数量) and
                # 十四、1 (内控评价报告) would otherwise share an identity — and a request — with
                # the notes' 九、1 (business combinations) and 十四、1 (the parent company).
                from app.services.notes_extract import BEFORE_THE_STATEMENTS, split_note_number
                renamed = 0
                for table in doc.notes:
                    if split_note_number(table.note_number)[0]:
                        table.note_number = BEFORE_THE_STATEMENTS + table.note_number
                        renamed += 1
                if renamed:
                    ctx.log(f"extract:page={ps.index}:notes_before_the_statements={renamed}"
                            f"(identities prefixed {BEFORE_THE_STATEMENTS!r})")
        page = pdf[ps.index]
        rect = page.rect
        w, h = max(rect.width, 1.0), max(rect.height, 1.0)
        # The angle the page's text is read at: an OCR page is read as scanned, upright.
        rot = 0

        words = None
        if engine is not None and (engine_every_page or ps.source_kind == PageSourceKind.SCANNED):
            if engine_words is None:
                engine_words = _read_with_engine(engine, data, ctx)
            got = engine_words.get(ps.index)
            if got:
                words = [Word(text=wd["text"], bbox=wd["bbox"]) for wd in got]
                source_kind = "engine"
            elif engine_words:
                ctx.log(f"extract:page={ps.index}:engine_no_text({engine.id}) — read as usual")
        if words is None and ps.source_kind == PageSourceKind.SCANNED:
            if ocr is None:                      # resolve the OCR provider lazily, once
                ocr = _resolve_ocr(ctx)
            if ocr is None:
                ctx.log(f"extract:page={ps.index}:scanned_no_ocr")
                doc.unread_pages.append(unread_pages.entry(
                    ps, unread_pages.SCANNED_NO_OCR, ocr=_ocr_state(ctx)))
                continue
            words = _ocr_words_for(page, ocr, ctx)
            source_kind = "ocr"
        elif words is None and ps.index in read_ahead:
            words = read_ahead.pop(ps.index)
            source_kind = "native"
        elif words is None:
            # Text drawn sideways is read in reading space; the page records the angle so the
            # run is auditable and the viewer knows the page is not upright.
            rot = text_rotation(page)
            if rot and (ps.evidence or {}).get("spread"):
                # A SHEET WITH AN UPRIGHT HALF AND A SIDEWAYS HALF (`classify._mixed_rotation`):
                # read as it lies, the classifier's fold applies, and its sideways half is read in
                # its own frame like any other (`_spread_batches`).
                ctx.log(f"extract:page={ps.index}:mixed_rotation_spread(text_rotation={rot})")
                rot = 0
            if rot:
                ps.rotation = rot
                ctx.log(f"extract:page={ps.index}:text_rotation={rot}")
            words = _native_words(page, w, h, rotation=rot)
            source_kind = "native"

        if not words:
            continue
        # THE FOOT TEMPLATE IS NOT CONTENT. Dropped here, before either reader sees the page, so
        # the face reader cannot build a row out of the boilerplate's wrapped halves and the notes
        # reader cannot read it as a note's prose.
        feet = chrome_feet.get(ps.index) or ()
        # THE NAVIGATION IS TAKEN OFF A STATEMENT'S FACE, where its words were glued into captions
        # (Nokia: "Translation differences Business overview"). Not off a notes page: there the
        # note tables are read as before, so no note-sourced figure moves (measured on Gamma
        # Civic, whose tab strip runs over its notes: taken off, its notes read a prior-year
        # other-financial-assets total that the fill then added to the 2024 current assets).
        if ps.kind == PageKind.FACE and chrome_nav.get(ps.index):
            feet = tuple(feet) + tuple(chrome_nav[ps.index])
        if feet:
            words, before = _without_foot_chrome(words, feet), len(words)
            if len(words) != before:
                ctx.log(f"extract:page={ps.index}:foot_chrome_words={before - len(words)}")
            if not words:
                continue
        # A FIGURE WRAPPED OVER THE PAGE BREAK, between two plain notes pages read one after the
        # other: the joined figure is this page's, and the next page is read without its tail.
        if (ps.kind == PageKind.NOTES and source_kind == "native" and not rot
                and int(ps.index) not in widened_pages
                and not (ps.evidence or {}).get("override_parts")):
            nxt = following.get(id(ps))
            ahead = _plain_native_words(nxt) if nxt is not None and nxt.index == ps.index + 1 \
                else None
            if ahead:
                nxt_feet = chrome_feet.get(nxt.index) or ()
                if nxt_feet:
                    ahead = _without_foot_chrome(ahead, nxt_feet)
                words, ahead, joined = fuse_figures_wrapped_over_the_page(words, ahead)
                if joined:
                    read_ahead[nxt.index] = ahead
                    ctx.log(f"extract:page={ps.index}:figures_wrapped_over_page_break="
                            f"{','.join(joined)}")
        # WHETHER THIS PAGE IS TWO PRINTED PAGES, decided once, here, where the page's own shape is
        # still known — see `page_spread.page_fold`. Every reader below is handed PART of the page
        # (a note section, a batch below a statement title) and cannot answer it for itself.
        fold = page_spread.page_fold(words, w, h, rot)
        # A PERSON'S CUT OF THE PAGE (`services.page_overrides`), when there is one: each part is
        # read by the reader its kind names, and the classifier's own cuts below are not applied
        # (the override removed their evidence). Notes parts above the first face part are read
        # now, so they continue the note the previous page left open; notes parts below the last
        # face part are read after the face, so the note they open carries on to the next page.
        override_batches = None
        late_notes: list = []
        widened_now = int(ps.index) in widened_pages
        parts = (ps.evidence or {}).get("override_parts") if not widened_now else None
        if parts:
            title_y = (ps.evidence or {}).get("matched_title_y")
            title = str((ps.evidence or {}).get("matched_title") or "") or None
            override_batches, pending_notes = [], []
            for n, part in enumerate(parts):
                lo = part["from_y"]
                hi = parts[n + 1]["from_y"] if n + 1 < len(parts) else 2.0
                seg = [wd for wd in words if lo <= (wd.bbox.y0 + wd.bbox.y1) / 2 < hi]
                if not seg:
                    continue
                if part["kind"] == "notes":
                    if "notes" in off:
                        ctx.log(f"extract:page={ps.index}:override_part_off(notes)")
                        continue
                    pending_notes.append(seg)
                elif part["kind"] == "face":
                    if pending_notes and not override_batches:
                        for early in pending_notes:
                            notes_carry, notes_grid, notes_group, notes_header = _read_notes(
                                early, ps.index, source_kind, fold, notes_carry, notes_grid,
                                notes_group, notes_header)
                    elif pending_notes:
                        late_notes.extend(pending_notes)    # between two faces: read after
                    pending_notes = []
                    owns_title = isinstance(title_y, (int, float)) and lo <= title_y < hi
                    override_batches.append((seg, part["statement"], part["entity"],
                                             title if owns_title else None))
                else:
                    ctx.log(f"extract:page={ps.index}:override_part_unread"
                            f"(from_y={lo:.2f},{len(seg)}_words)")
            late_notes.extend(pending_notes)
            ctx.log(f"extract:page={ps.index}:override_parts={len(parts)}"
                    f"(face={len(override_batches)})")
            if not override_batches:
                for seg in late_notes:
                    notes_carry, notes_grid, notes_group, notes_header = _read_notes(
                        seg, ps.index, source_kind, fold, notes_carry, notes_grid,
                        notes_group, notes_header)
                continue
        # A 2-UP SPREAD WITH A STATEMENT ON IT IS READ ONE PRINTED PAGE AT A TIME, as
        # `classify._merge_spread_units` recorded its halves: a face half is its own batch — its
        # own statement, entity, title and column headings, so "as at 31st March 2026" over each
        # half keys that half's columns current/prior — a notes half goes to the notes reader, and
        # any other half (the end of the auditor's report) is not read. A half is one printed page,
        # so no reader below is handed the fold.
        spread_batches = None
        spread = (ps.evidence or {}).get("spread") if override_batches is None else None
        if spread and ps.kind == PageKind.FACE and not widened_now:
            sideways = (None if source_kind != "native" or rot else
                        (lambda r, _p=page, _w=w, _h=h: _native_words(_p, _w, _h, rotation=r)))
            spread_batches, late_notes = _spread_batches(
                words, spread, ps.index, source_kind, off, notes_chapter, ctx.log,
                sideways=sideways)
            for seg in late_notes.pop("early", []):
                notes_carry, notes_grid, notes_group, notes_header = _read_notes(
                    seg, ps.index, source_kind, None, notes_carry, notes_grid, notes_group,
                    notes_header)
            late_notes = late_notes["late"]
            fold = None
        # Notes pages → note detail tables (the breakdowns behind the face figures); every
        # other page → face line items. Both keep page + bbox provenance.
        if ps.kind == PageKind.NOTES and override_batches is None and not widened_now:
            notes_carry, notes_grid, notes_group, notes_header = _read_notes(
                words, ps.index, source_kind, fold, notes_carry, notes_grid, notes_group,
                notes_header)
            continue
        # A CASH-FLOW SUPPLEMENT PRINTED IN THE NOTES IS A FACE ONLY AS FAR AS ITS RECONCILIATION
        # RUNS — see `stages.classify._cf_supplement_extent`, which says where that is.
        #
        # Above its title is the tail of the note before it (000709 page 161 opens with the last
        # rows of note 55's 支付的其他与筹资活动有关的现金), so those words go to the notes reader,
        # continuing the note the previous page left open. Below the reconciliation's closing row
        # are the supplement's other tables — non-cash activities, the cash movement, the
        # composition of cash. They are NOT handed to the notes reader: it reads the supplement's
        # own section numbers 2、/3、 as note numbers and would mint them as notes 七、2 and 七、3,
        # whose identities belong to real notes. They are left unread, as they were never notes
        # before — they were face rows, filed as cash flows.
        supp = ps.evidence or {}
        if (ps.kind == PageKind.FACE and override_batches is None and spread_batches is None
                and not widened_now):
            title_y = supp.get("matched_title_y")
            ends_y = supp.get("face_ends_at_y")
            above = ([word for word in words if (word.bbox.y0 + word.bbox.y1) / 2 < title_y]
                     if supp.get("notes_above_title") and isinstance(title_y, (int, float))
                     else [])
            below = ([word for word in words if (word.bbox.y0 + word.bbox.y1) / 2 >= ends_y]
                     if isinstance(ends_y, (int, float)) else [])
            # With the notes switched off the words above the title are not read, and they still
            # leave the face batch below.
            if above and "notes" not in off:
                _read_notes(above, ps.index, source_kind, fold,
                            notes_carry, notes_grid, notes_group, notes_header)
                ctx.log(f"extract:page={ps.index}:notes_above_supplement_title="
                        f"{len(above)}_words")
            if below:
                ctx.log(f"extract:page={ps.index}:supplement_ends_at={ends_y:.3f}"
                        f"(left_unread={len(below)}_words)")
            if above or below:
                outside = {id(word) for word in above + below}
                words = [word for word in words if id(word) not in outside]
        # THE NOTES THAT OPEN BELOW A STATEMENT'S LAST FIGURE — see
        # `notes_extract.notes_below_the_face`. Read after the face, as a person's late notes parts
        # are, so the chapter and the note they open carry on to the next page.
        if (ps.kind == PageKind.FACE and override_batches is None and spread_batches is None
                and "notes" not in off and not widened_now):
            from app.services.notes_extract import notes_below_the_face
            opens = notes_below_the_face(words, source_kind, fold,
                                         notes_chapter[1] if notes_chapter[0] else 0)
            tail = ([word for word in words if (word.bbox.y0 + word.bbox.y1) / 2 >= opens]
                    if opens is not None else [])
            if tail and len(tail) < len(words):
                inside = {id(word) for word in tail}
                words = [word for word in words if id(word) not in inside]
                late_notes.append(tail)
                ctx.log(f"extract:page={ps.index}:notes_below_face_from_y={opens:.3f}"
                        f"({len(tail)}_words)")
        notes_carry = None
        notes_grid = None
        notes_group = None
        notes_header = None
        if not words:
            carried = None
            continue
        # ``ps.statement`` (from the classifier) is what tells the reconstructor that a page is a
        # component matrix rather than a two-column comparative; ``ctx.log`` records the cases
        # where a matrix page could not be attributed and was skipped.
        #
        # ``ps.scope`` is the same classifier's verdict on WHOSE figures the page presents. It was
        # computed and dropped here, so a Company-only statement of financial position — which an
        # HKEX filing prints on its own page past the notes, with no column header naming an entity
        # — was reconstructed as the Group's and added to it under the same canonical keys.
        evidence = ps.evidence or {}
        split_y = evidence.get("matched_title_y")
        prior_statement = evidence.get("statement_before_title")
        prior_scope = evidence.get("scope_before_title")
        # THE PAGE'S OWN TITLE TRAVELS WITH THE DEFAULT BATCH. `build_line_items` needs it to
        # tell the statement's heading from the head of a wrapped caption — they have the same
        # shape and sit in the same place — and without it the title is glued onto the first
        # caption beneath it: "Balance Sheet Cash and cash equivalents", which then maps to
        # nothing and is counted as an unresolved face row. Every page used to pass it; the
        # split-batch rewrite below kept it only for the batch AFTER a mid-page statement
        # change, leaving the ordinary single-statement page — which is nearly every page — with
        # None.
        #
        # The pre-split batch of a split page keeps None deliberately: its rows belong to the
        # statement that ENDED above the title, whose own heading is on an earlier page.
        batches = [(words, ps.statement, ps.scope,
                    str(evidence.get("matched_title") or "") or None)]
        # NO LOWER BOUND ON THE TITLE'S POSITION. The classifier is the authority on whether a
        # statement is still running above the title — it records `statement_before_title` only
        # when an AMOUNT is printed above it — so a second fraction here could only overrule that
        # verdict, and did: a title at y=0.178 with a grand total and three signature lines above
        # it was refused a split, and the two statements were read as one batch. `before and
        # after` below is the real bound: a split that leaves nothing on one side is not a split.
        if override_batches is not None:
            batches = override_batches
        elif spread_batches is not None:
            batches = spread_batches
        elif (ps.kind == PageKind.FACE and prior_statement and isinstance(split_y, (int, float))
                and 0.0 < split_y < 0.95):
            before = [word for word in words if (word.bbox.y0 + word.bbox.y1) / 2 < split_y]
            after = [word for word in words if word not in before]
            if before and after:
                batches = [(before, prior_statement, prior_scope, None),
                           (after, ps.statement, ps.scope,
                            str(evidence.get("matched_title") or "") or None)]
                ctx.log(f"extract:page={ps.index}:split_statement_at={split_y:.3f}"
                        f"({prior_statement}->{ps.statement})")
        below_title = None
        if override_batches is None and spread_batches is None and ps.kind == PageKind.FACE:
            cut = _split_at_closing_title(batches, evidence, ps.statement, ps.index, ctx.log)
            if len(cut) > len(batches):
                below_title = len(cut) - 1
            batches = cut

        items = []
        # What the reader decided each batch's entity from (see `build_line_items(scope_out=)`).
        reader_scopes: list[dict] = []
        for batch_index, (batch_words, statement, page_scope, page_title) in enumerate(batches):
            # A STATEMENT SWITCHED OFF on Page Scope is not read, also where it shares a page
            # with one that is on: the classifier's split above makes that one batch of two, and a
            # person's cut one batch per face part. Skipped HERE and not where a person's parts
            # are cut into batches: dropped there, the part would no longer stand between the notes
            # above and below it, so the notes below would continue the previous page's open note
            # (they start afresh with the statement on), and the batch after it would become the
            # page's first and could take the previous page's caption.
            if statement in off:
                ctx.log(f"extract:page={ps.index}:batch_off({statement})")
                continue
            # ONLY THE FIRST BATCH OF A PAGE can continue the previous page's caption: a second
            # batch begins at a mid-page statement title, so its first row is not the page's.
            # And only from the page immediately before, read as the SAME statement.
            if (page_scope is None and batch_index == below_title and reader_scopes
                    and reader_scopes[-1].get("entity") in ("company", "consolidated")
                    and reader_scopes[-1].get("rule") != "default"):
                # THE STATEMENT BELOW A CLOSING TITLE IS PRINTED BY THE SAME ENTITY AS THE ONE
                # ABOVE IT, when neither the classifier nor its own words name one. Sasol's sheet
                # 119 prints Sasol Limited's balance sheet over its income statement: the balance
                # sheet is the Company's by its investments in subsidiaries, and the income
                # statement, cut off below "INCOME STATEMENT", prints no such line — read on the
                # consolidated default, its taxation (-25 / -114) was added to the group's.
                page_scope = reader_scopes[-1]["entity"]
                ctx.log(f"extract:page={ps.index}:entity_scope_carried_below_title({page_scope})")
            spliced: list[str] = []
            carry = None
            if (batch_index == 0 and carried is not None
                    and carried[2] == ps.index - 1 and carried[1] == statement):
                carry = carried[0].source_label
            batch_items, ordinal = build_line_items(
                batch_words, page_index=ps.index, document_id=doc.content_hash,
                source_kind=source_kind, ordinal_start=ordinal, number_format=number_format,
                statement=statement, log=ctx.log, scope=scope, normalisation=normalisation,
                page_scope=page_scope, page_title=page_title,
                page_chrome=chrome, carry_caption=carry, spliced_out=spliced,
                carry_above=carried[0] if carry is not None else None,
                known_captions=captions, page_fold=fold, scope_out=reader_scopes)
            if spliced and carried is not None:
                # WRITTEN BACK ONTO THE ROW THAT HOLDS THE FIGURES, on the page before. The
                # provenance snippet travels with it: it is what the inspector shows beside the
                # number, and a snippet naming half a caption is the defect this fixes.
                head = carried[0]
                head.source_label = spliced[0]
                for ev in (head.values or {}).values():
                    if getattr(ev, "provenance", None) is not None:
                        ev.provenance.text_snippet = spliced[0]
                ctx.log(f"extract:page={ps.index}:rejoined_caption_from_page="
                        f"{carried[2]}:{spliced[0]!r}")
            # THE SPLIT HAS TO SURVIVE THE PAGE, or only this loop knows about it.
            #
            # `ps.statement` is one verdict for the whole page, and four stages downstream —
            # `residual._sweep`, `normalize`'s sign cohorts, `map_ontology`'s concept gate and the
            # face-mapping contract — looked the row's statement up by page index. So the rows this
            # branch just built as BALANCE SHEET were read back as the page's `profit_and_loss`,
            # and 000709's parent-company borrowings, share capital and reserves were swept into
            # the income statement's catch-all. Stamped on the row, which is the only thing that
            # knows which side of the boundary it came off. See `buckets.statement_resolver`.
            if len(batches) > 1 and statement:
                for li in batch_items:
                    li.confidence.flags.append(f"{PRINTED_ON_FLAG}:{statement}")
            items.extend(batch_items)
        if reader_scopes and ps.kind == PageKind.FACE:
            _record_reader_scope(ps, reader_scopes[-1], ctx.log)
        if ps.kind == PageKind.FACE:
            # Said HERE because here is where it is known: this branch reads the FACE of a
            # statement (the notes branch above returns note tables, not line items). Only a page
            # the classifier actually called a face is stamped — an unclassified page that reached
            # the reader because it is scanned is left for the segment stage to attribute, which
            # is the last thing that sees every row and every page kind together.
            for li in items:
                li.printed_in = PrintedIn.FACE
        doc.line_items.extend(items)
        if deferred:
            # Each row's page and statement, for a fallback to drop a switched-off section's rows.
            for li in items:
                stamped = next((f.split(":", 1)[1] for f in (li.confidence.flags or ())
                                if f.startswith(f"{PRINTED_ON_FLAG}:")), None)
                deferred["rows"][str(li.id)] = (int(ps.index), stamped or ps.statement)
        added += len(items)
        # The page's last row that produced an item: the main loop emits only rows that HAVE
        # figures, so this is exactly the "last captioned row with figures" the splice needs.
        # A page that produced nothing carries nothing forward, so a caption cannot reach across
        # an intervening page.
        carried = ((items[-1], batches[-1][1], ps.index) if items else None)
        for seg in late_notes:
            notes_carry, notes_grid, notes_group, notes_header = _read_notes(
                seg, ps.index, source_kind, fold, notes_carry, notes_grid, notes_group,
                notes_header)
    # Applied over the accumulated tables, not only within a page: the note-continuation carry
    # is threaded ACROSS pages here, so an empty fragment can be raised on one page while the
    # fragment carrying the rows was raised on the one before it.
    doc.notes[:] = without_empty_duplicates(doc.notes)
    # THE WIDENED PAGES' ROWS GO APART (`DocumentModel.other_page_items`): no deterministic stage
    # may file them, and only the `anywhere` line's request reads them.
    if widened_pages:
        def _on_widened(li) -> bool:
            pages = {getattr(getattr(ev, "provenance", None), "page_index", None)
                     for ev in (getattr(li, "values", None) or {}).values()}
            return bool(pages) and pages <= widened_pages
        kept = [li for li in doc.line_items if not _on_widened(li)]
        doc.other_page_items = [li for li in doc.line_items if _on_widened(li)]
        doc.line_items[:] = kept
        ctx.log(f"extract:anywhere_rows_held_apart={len(doc.other_page_items)}")
    _stamp_rows_below_a_closing_title(doc, ctx.log)
    ctx.log(f"extract:pdf_line_items={added} note_tables={len(doc.notes)}")
    if doc.unread_pages:
        ctx.log(f"extract:unread_pages={len(doc.unread_pages)} "
                + ",".join(f"{e['page']}:{e['reason']}" for e in doc.unread_pages[:40]))
    if notes_basis is not None:
        ctx.log(f"extract:notes_on_face_basis="
                f"{sum(1 for t in doc.notes if t.basis == Basis.STANDALONE)}(standalone)")
    return added


def in_half_frame(words, lo: float, hi: float) -> list:
    """`words` of one half of a 2-up spread, placed as on the printed page they are.

    EVERY DISTANCE THE READER MEASURES IS A FRACTION OF THE PAGE WIDTH, and every one of them was
    measured on single printed pages: the gap that separates two value columns (`_COL_TOL`), the
    gap that ends a column heading, the gap between a caption and its figures. A half of a spread
    is a printed page at HALF that width, so each of its distances arrives halved, and a column
    gap the reader would split reads as one column. Measured on JSW Steel's integrated report
    2024-25, whose standalone balance sheet prints its two years 0.057 of the sheet apart: every
    figure of both years fell into ONE value column, both were filed as the prior year
    (`prior`, `prior#2`), and the current year was empty on every balance-sheet and P&L line of
    both entities.

    The reading box (`bbox`) is the half's: `x` runs 0 to 1 across the half. The page box
    (`page_bbox`) is where the word is drawn on the sheet, which is what provenance shows
    (`Word.source_bbox`) — the mechanism a page printed sideways already reads through.
    """
    width = hi - lo
    if width <= 0:
        return list(words)

    def _x(x: float) -> float:
        return min(1.0, max(0.0, (x - lo) / width))

    return [Word(text=w.text,
                 bbox=BBox(x0=_x(w.bbox.x0), y0=w.bbox.y0, x1=_x(w.bbox.x1), y1=w.bbox.y1),
                 page_bbox=w.page_bbox or w.bbox)
            for w in words]


def in_sideways_half_frame(words, lo: float, hi: float, rotation: int) -> list:
    """The words of a half of a 2-up spread printed SIDEWAYS on an upright sheet, placed as on
    the printed page they are once it is turned upright.

    `words` are the sheet's words drawn at `rotation`, in the sheet's reading space
    (`_native_words(..., rotation=rotation)`), with the sheet box in `page_bbox`. Those whose
    centre lies on the half's side of the fold are kept, and their reading `y` — which runs
    across the sheet — is measured across the half, as `in_half_frame` measures an upright half's
    `x`. The words drawn upright in the half (its running header and folio) are not among them,
    as on a page printed sideways whole. See `classify._spread_units`."""
    width = hi - lo
    if width <= 0:
        return []
    start = lo if rotation == 90 else 1.0 - hi

    def _y(y: float) -> float:
        return min(1.0, max(0.0, (y - start) / width))

    out = []
    for w in words:
        sheet = w.page_bbox or w.bbox
        if not lo <= (sheet.x0 + sheet.x1) / 2 < hi:
            continue
        out.append(Word(text=w.text,
                        bbox=BBox(x0=w.bbox.x0, y0=_y(w.bbox.y0), x1=w.bbox.x1, y1=_y(w.bbox.y1)),
                        page_bbox=sheet))
    return out


# A statement heads its columns with two periods, a US filing's income statement with three; a
# line naming four years or more is a multi-year summary's heading (a five-year record).
_SUMMARY_YEARS = 4
_YEAR_WORD = re.compile(r"^[(\[]?((?:19|20)\d{2})[)\]]?[*,.:;]?$")


def _prints_many_years(words) -> bool:
    """Whether some printed line of `words` heads `_SUMMARY_YEARS` or more distinct years."""
    years = sorted(((w.bbox.y0 + w.bbox.y1) / 2, m.group(1)) for w in words
                   if (m := _YEAR_WORD.match(w.text.strip())))
    line: set[str] = set()
    last = None
    for y, year in years:
        if last is not None and y - last > 0.004:
            line = set()
        line.add(year)
        last = y
        if len(line) >= _SUMMARY_YEARS:
            return True
    return False


def _split_at_closing_title(batches: list, evidence: dict, statement, page_index: int,
                            log) -> list:
    """`batches` with the last one cut at the page's CLOSING title (`classify._closing_statement`)
    when that title opens another statement than the page's own: the rows below it are read as
    their own batch, under that statement, its entity and its title.

    WHY. A statement that starts part-way down a page was only handed on to the next page; its rows
    on this page were read under the first statement, with the first statement's sections still
    open. Canadian Natural prints its statement of changes in equity under its comprehensive income
    (index 65): every equity row — the opening balance, the dividends, the buybacks — was read as an
    income-statement row and swept into other operating expenses. Siemens prints its comprehensive
    income under the income statement (42): the "Attributable to" block above the title stayed
    open, and every OCI row was refused as printed in another section.

    NOT A SECOND PRINTING OF THE SAME STATEMENT. A mainland filing closes a page with the parent
    company's version of the statement it opened with (000709 p88, 合并现金流量表 then
    母公司现金流量表), and `row_reconstruct` already switches the basis at that title; those pages
    are read as they always were. The test is on the statement as printed, so a comprehensive
    income printed under a profit and loss — filed under the same statement — is cut."""
    closing_y = evidence.get("closing_title_y")
    printed = evidence.get("closing_statement_printed")
    own = getattr(statement, "value", statement)
    if (not batches or not printed or printed == own
            or not isinstance(closing_y, (int, float)) or not 0.0 < closing_y < 0.98):
        return batches
    words, stmt, scope, title = batches[-1]
    above = [w for w in words if (w.bbox.y0 + w.bbox.y1) / 2 < closing_y]
    below = [w for w in words if (w.bbox.y0 + w.bbox.y1) / 2 >= closing_y]
    if not above or not below:
        return batches
    if _prints_many_years(words):
        # A MULTI-YEAR SUMMARY IS NOT TWO STATEMENTS. Jerónimo Martins' "Financial Performance
        # 2021-2025" (sheet 41) heads a balance-sheet block and an "Income Statement" block with
        # five years each; cut, the share count printed under it (629,293,220) was read as an
        # income-statement row and swept into the operating costs. The page is left as it was read.
        log(f"extract:page={page_index}:closing_title_kept(multi_year_table)")
        return batches
    closing = evidence.get("closing_statement") or printed
    log(f"extract:page={page_index}:split_at_closing_title={closing_y:.3f}({own}->{closing})")
    return batches[:-1] + [(above, stmt, scope, title),
                           (below, closing, evidence.get("scope_after_closing_title") or scope,
                            str(evidence.get("closing_title") or "") or None)]


def _spread_batches(words, spread: dict, page_index: int, source_kind: str, off,
                    notes_chapter, log, sideways=None) -> tuple[list, dict]:
    """The face batches of a 2-up spread page, one per face half (two where a statement ends part
    way down a half and the next begins), and the notes segments its notes halves hold: `early`
    ones (before any face half) are read before the face, `late` ones after it, as a person's
    notes parts are.

    `sideways(rotation)` gives the sheet's words drawn at `rotation`, in reading space; a half
    classify recorded as printed sideways (`rotation`) is read from those (`in_sideways_half_
    frame`), not from the upright words, which grouped by their shared height make no rows."""
    from app.services.notes_extract import notes_below_the_face

    batches: list = []
    notes: dict = {"early": [], "late": []}
    fold = float(spread["fold"])
    for half_words, half in zip(page_spread.halves(words, fold), spread.get("halves") or []):
        side, kind = half.get("side"), half.get("kind")
        rotation = int(half.get("rotation") or 0)
        bounds = (0.0, fold) if side == "left" else (fold, 1.0)
        if rotation in (90, 270) and sideways is not None:
            half_words = in_sideways_half_frame(sideways(rotation), *bounds, rotation)
            log(f"extract:page={page_index}:spread_{side}:sideways(rotation={rotation},"
                f"{len(half_words)}_words)")
        if not half_words:
            continue
        ev = half.get("evidence") or {}
        if kind == PageKind.NOTES.value:
            if "notes" not in off:
                notes["late" if batches else "early"].append(half_words)
            continue
        if kind != PageKind.FACE.value:
            log(f"extract:page={page_index}:spread_half_unread({side}:{kind})")
            continue
        if "notes" not in off:
            opens = notes_below_the_face(half_words, source_kind, None,
                                         notes_chapter[1] if notes_chapter[0] else 0)
            tail = ([w for w in half_words if (w.bbox.y0 + w.bbox.y1) / 2 >= opens]
                    if opens is not None else [])
            if tail and len(tail) < len(half_words):
                inside = {id(w) for w in tail}
                half_words = [w for w in half_words if id(w) not in inside]
                notes["late"].append(tail)
                log(f"extract:page={page_index}:spread_{side}:notes_below_face_from_y={opens:.3f}")
        # A HALF IS READ IN ITS OWN FRAME, as the printed page it is (`in_half_frame`); a
        # sideways half is in its frame already.
        if not rotation:
            half_words = in_half_frame(half_words, *bounds)
        title = str(ev.get("matched_title") or "") or None
        split_y, prior = ev.get("matched_title_y"), ev.get("statement_before_title")
        before = ([w for w in half_words if (w.bbox.y0 + w.bbox.y1) / 2 < split_y]
                  if prior and isinstance(split_y, (int, float)) and 0.0 < split_y < 0.95 else [])
        after = [w for w in half_words if w not in before] if before else half_words
        if before and after:
            batches.append((before, prior, ev.get("scope_before_title"), None))
        batches.extend(_split_at_closing_title(
            [(after, half.get("statement"), half.get("scope"), title)], ev, half.get("statement"),
            page_index, log))
        log(f"extract:page={page_index}:spread_{side}=({half.get('statement')},"
            f"{half.get('scope') or '-'}{',split' if before and after else ''})")
    return batches, notes


def extract_image(data: bytes, doc, ctx: PipelineContext, *, scope=None,
                  normalisation=None) -> int:
    """Extract line items from a standalone image (PNG/JPG/TIFF) by sending the bytes straight
    to the configured OCR provider, then reconstructing rows exactly like a scanned PDF page.
    With no OCR engine configured (the default ``stub``), logs a clear 'OCR not configured'
    marker and adds nothing — never a silent empty success."""
    ocr = _resolve_ocr(ctx)
    if ocr is None:
        ctx.log("extract:image_no_ocr(configure an OCR engine; default is stub)")
        from app.core.models.document import PageSource
        from app.services import unread_pages
        page = doc.pages[0] if doc.pages else PageSource(index=0)
        doc.unread_pages = [unread_pages.entry(page, unread_pages.SCANNED_NO_OCR,
                                               ocr=_ocr_state(ctx))]
        return 0
    lang = (ctx.settings.ocr.languages or ["en"])[0]
    try:
        result = ocr.recognize(data, lang=lang)
    except NotImplementedError:
        ctx.log("extract:image_ocr_not_implemented")
        return 0
    except Exception as exc:  # noqa: BLE001
        ctx.log(f"extract:image_ocr_failed({exc})")
        return 0
    words = [Word(text=w["text"], bbox=w["bbox"]) for w in result.get("words", [])]
    if not words:
        ctx.log("extract:image_ocr_no_words")
        return 0
    items, _ = build_line_items(words, page_index=0, document_id=doc.content_hash,
                                source_kind="ocr", scope=scope, normalisation=normalisation)
    doc.line_items.extend(items)
    ctx.log(f"extract:image_line_items={len(items)}")
    return len(items)


def _stamp_rows_below_a_closing_title(doc, log) -> int:
    """Stamp each face row printed below a SECOND statement's title on its page
    (`classify._closing_statement`) with ``periods.BELOW_CLOSING_TITLE_FLAG``. Returns how many.

    The rows are read in one batch with those above the title — the batch's statement and entity
    are the reader's business (`row_reconstruct` switches a mainland title's basis itself) — so
    nothing else records that they sit in another printed statement. The duplicate-fact rule needs
    it: a statement of comprehensive income printed under the statement of profit or loss opens by
    restating the bottom line, and by page alone the two printings were one place, so they added
    (`periods.printed_location`). On a 2-up spread sheet the title is the row's half's."""
    from app.services.periods import BELOW_CLOSING_TITLE_FLAG

    pages = {p.index: p for p in doc.pages}
    stamped = 0
    for li in doc.line_items:
        if li.printed_in is not PrintedIn.FACE or any(
                str(f).startswith(f"{BELOW_CLOSING_TITLE_FLAG}:") for f in li.confidence.flags):
            continue
        prov = next((ev.provenance for ev in li.values.values()
                     if ev.provenance is not None), None)
        page = pages.get(prov.page_index) if prov is not None else None
        box = (prov.label_bbox or prov.bbox) if prov is not None else None
        if page is None or page.kind is not PageKind.FACE or box is None:
            continue
        half = page_spread.half_at(page, page_spread.bbox_centre_x(box))
        if half is not None and half.get("rotation"):
            continue                    # read in its own frame: the sheet's y is not the half's
        evidence = (half.get("evidence") if half is not None else page.evidence) or {}
        title_y, title = evidence.get("closing_title_y"), evidence.get("closing_title")
        if not isinstance(title_y, (int, float)) or not title:
            continue
        if (box.y0 + box.y1) / 2 >= float(title_y):
            li.confidence.flags.append(f"{BELOW_CLOSING_TITLE_FLAG}:{title}")
            stamped += 1
    if stamped:
        log(f"extract:rows_below_closing_title={stamped}")
    return stamped


def _record_reader_scope(ps, decided: dict, log) -> None:
    """The reader's half of why a face page's figures have their entity, on the run's copy of the
    page (``PageSource.evidence``, beside the classifier's ``scope_reason``).

    ``reader_scope`` is what `build_line_items` decided the page's last statement from: a Group |
    Company band over the columns, the classifier's verdict, a Company-only line, or the
    consolidated default. Where the classifier named no entity and a Company-only line decided it
    ("Investments in subsidiaries"), that line IS why the page is the Company's, so it becomes the
    page's ``scope_reason``. Where the title named one entity and the reader found a band naming
    both, the band wins as it always has, and the page is flagged ``scope_conflict``.
    """
    from app.stages.classify import SCOPE_CONFLICT_FLAG

    ev = dict(ps.evidence or {})
    ev["reader_scope"] = decided
    reason = ev.get("scope_reason") or {}
    if decided.get("rule") == "company_marker" and not reason.get("entity"):
        ev["scope_reason"] = {"entity": "company", "rule": "company_marker",
                              "text": decided.get("text"), "by": "reader"}
    elif (decided.get("rule") == "band" and reason.get("rule") == "title"
            and reason.get("entity") in ("consolidated", "company")
            and "scope_conflict" not in ev):
        ev["scope_conflict"] = {"title": reason["entity"], "band": decided.get("band") or [],
                                "by": "reader"}
        if SCOPE_CONFLICT_FLAG not in ps.classification_evidence:
            ps.classification_evidence.append(SCOPE_CONFLICT_FLAG)
        log(f"extract:page={ps.index}:{SCOPE_CONFLICT_FLAG}(title={reason['entity']},"
            f"band={'|'.join(decided.get('band') or [])})")
    ps.evidence = ev


def _resolve_number_format(ctx: PipelineContext, doc):
    """The locale ``NumberFormat`` for value parsing: the ontology's per-locale format keyed
    by the document's detected locale. Returns None for English or an unset locale so the fast
    US regex path is used unchanged — locale-aware parsing (EU decimal-comma, Indian grouping)
    activates only for a non-English document that has a declared format."""
    loc = doc.locale
    if not loc or loc == "en":
        return None
    ontology = getattr(ctx, "ontology", None)
    if ontology is None:
        return None
    by_locale = getattr(ontology, "number_format_by_locale", None) or {}
    return by_locale.get(loc)


def _ocr_state(ctx: PipelineContext) -> str:
    """Why no OCR engine read a scanned page: ``off`` when the admin switched OCR off, ``none``
    when no engine is set up or the one named could not be loaded."""
    return "none" if getattr(ctx.settings.extraction, "ocr_scanned_pages", True) else "off"


def _resolve_ocr(ctx: PipelineContext):
    # THE ADMIN SWITCH (`extraction.ocr_scanned_pages`, Settings screen). Off, no engine is
    # resolved, so a page without a text layer is skipped rather than read.
    if not getattr(ctx.settings.extraction, "ocr_scanned_pages", True):
        ctx.log("extract:ocr_off(admin) — pages without a text layer are skipped")
        return None
    engine = ctx.settings.ocr.engine
    if engine == "stub":
        return None
    try:
        return ctx.registry.get("ocr", engine)
    except Exception as exc:
        ctx.log(f"extract:ocr_unavailable({exc})")
        return None


def _resolve_document_engine(ctx: PipelineContext):
    """The hosted document engine the admin chose (`extraction.document_reader`), or None."""
    choice = getattr(ctx.settings.extraction, "document_reader", "off")
    if not choice or choice == "off":
        return None
    try:
        return ctx.registry.get("document_engine", choice)
    except Exception as exc:
        ctx.log(f"extract:document_engine_unavailable({choice}: {exc}) — pages read as usual")
        return None


def _read_with_engine(engine, data: bytes, ctx: PipelineContext) -> dict:
    """The engine's words by page, or {} when it failed — the run then reads every page as it
    would have without the engine, and the log says why."""
    try:
        pages = engine.read_pdf(data) or {}
    except Exception as exc:
        ctx.log(f"extract:document_engine_failed({engine.id}: {exc}) — pages read as usual")
        return {}
    ctx.log(f"extract:document_engine={engine.id} pages_returned={len(pages)}")
    return pages


def _ocr_words_for(page, ocr, ctx: PipelineContext) -> list[Word]:
    """Rasterize a page and OCR it; OCR bboxes are already normalized (see OcrProvider)."""
    try:
        import fitz  # noqa: F401 - page already comes from fitz

        pix = page.get_pixmap(dpi=ctx.settings.ocr.dpi)
        png = pix.tobytes("png")
        result = ocr.recognize(png, lang=(ctx.settings.ocr.languages or ["en"])[0])
    except NotImplementedError:
        ctx.log("extract:ocr_not_implemented")
        return []
    except Exception as exc:
        ctx.log(f"extract:ocr_failed({exc})")
        return []
    return [Word(text=w["text"], bbox=w["bbox"]) for w in result.get("words", [])]
