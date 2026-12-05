r"""A PDF PAGE THAT HOLDS TWO PRINTED PAGES SIDE BY SIDE, and where its gutter is.

WHY THIS EXISTS. An Indian integrated annual report is routinely published as a 2-up spread: one
1188x792pt landscape PDF page carries two printed A4 pages, each with its own folio. Measured on
Asian Paints' Integrated Annual Report 2025-26, PDF page index 183 carries

    LEFT   Balance Sheet as at 31st March 2026
    RIGHT  Statement of Profit and Loss for the year ended 31st March 2026

and page index 182 prints the folios "362" and "363" on the one page. Every page of that filing is
a spread.

WHAT THAT DID TO THE READERS, measured before this module existed. Two printed pages share their
baselines, so `row_reconstruct._group_rows` — which clusters words by vertical position across the
whole page — folded a row of the balance sheet together with the row of the profit and loss printed
at the same height:

    Property, Plant and Equipment   2A   6,040.18   6,285.40   30,621.70   29,270.69
                                         \_ PPE, the two years  _/ \_ Revenue from Sale of
                                                                      Products, the two years _/

So PPE's row carried Revenue's figures. Four value columns where the page prints two, which
collapsed the inferred column geometry for the whole page, and captions fused across the gutter
into text that matches no alias in any rulebook:

    "Current Assets Other Expenses"
    "Financial Assets EARNING BEFORE INTEREST, TAX,"

THE GUTTER IS FOUND FROM THE WORDS, NOT FROM THE PAGE SIZE. A page's aspect ratio does not settle
it — a single wide table (an equity matrix, a PPE cost-and-depreciation schedule) is landscape too,
and splitting one down the middle would strand every figure away from its caption, which is a worse
failure than the one this fixes. So the test is about what is PRINTED: an empty vertical band near
the middle, and two halves that each look like a page in their own right.

FOUR CONDITIONS, AND THE LAST IS THE ONE THAT MAKES IT SAFE:

1. AN EMPTY VERTICAL BAND. No word's box crosses it, it is at least `_MIN_GUTTER` of the width, and
   its centre lies in `_CENTRE_BAND` — a spread's fold is near the middle by construction.
2. BOTH HALVES SUBSTANTIAL. Each carries at least `_MIN_WORDS_PER_HALF` words, so a wide table with
   one stray figure past the middle is not a spread, and neither is a mostly-empty page.
3. THE BAND RUNS THE PAGE'S HEIGHT. It must be empty across at least `_MIN_VERTICAL_COVER` of the
   rows that carry any word. A table with a wide column break at mid-page has an empty band too,
   but only for the few rows that happen not to fill it.
4. EACH HALF HAS ITS OWN CAPTION COLUMN, ON MANY ROWS. This is the discriminator between two
   printed pages and one wide table, and nothing else here does that job. Each half must carry at
   least `_MIN_CAPTION_WORDS` non-numeric words beginning inside the leftmost `_CAPTION_ZONE` of
   THAT HALF's own width, spread over at least `_MIN_CAPTION_ROWS` distinct printed rows. The row
   count is the part that matters: a wide table's right half does carry wordy tokens near the
   middle — its column headers — and a word count alone accepted them, splitting the shipped
   equity-matrix fixture in two. See :func:`_has_own_caption_column`.

A page that fails any of them is read exactly as it was before, so this is inert on every
single-page filing — which is the whole shipped corpus.
"""
from __future__ import annotations

import re

# The fold has to be a real space, not the gap between two columns of one table.
_MIN_GUTTER = 0.025
# The sheet's top and bottom margins, as a fraction of its height, and the band a binding leaves
# between a spread's two pages once they are set aside (`gutter_x`).
_MARGIN = 0.06
_MIN_BOUND_GUTTER = 0.05
# A spread's fold is near the middle. Binding is not printed dead centre on every filing, so the
# band is generous — but a "gutter" at x=0.25 is a column break and this refuses it.
_CENTRE_BAND = (0.40, 0.60)
_MIN_WORDS_PER_HALF = 30
_MIN_VERTICAL_COVER = 0.80
# Each half's own left margin, as a fraction of that half's width.
_CAPTION_ZONE = 0.35
_MIN_CAPTION_WORDS = 8
# Distinct printed rows a half's own caption column must occupy. Six is above the height of a
# stacked bilingual column-header band (the equity matrix's is five lines) and far below the row
# count of any real printed statement page.
_MIN_CAPTION_ROWS = 6

# A word that carries meaning rather than an amount. Deliberately not `_num` from
# `row_reconstruct`: that parses against a rulebook's number format and this only needs to know
# that a token is not a bare figure, so importing it would couple this module to a rulebook for no
# gain and create an import cycle.
_NUMERIC = re.compile(r"^[\s(]*[-+]?[\d,. ']+\s*[)%]?[\s.,;]*$")


def _is_wordy(text: str) -> bool:
    t = (text or "").strip()
    if len(t) < 2:
        return False
    return not _NUMERIC.match(t)


def _empty_bands(words, *, step: float = 0.005) -> list[tuple[float, float]]:
    """Maximal x-intervals inside `_CENTRE_BAND` that no word's box crosses.

    Sampled rather than swept, because a word box is an interval and the question asked of each
    candidate x is only "does anything cross here" — `step` at 0.005 is half the narrowest gutter
    this would accept, so a real fold cannot fall between two samples.
    """
    lo, hi = _CENTRE_BAND
    occupied: list[bool] = []
    xs: list[float] = []
    x = lo
    while x <= hi + 1e-9:
        xs.append(x)
        occupied.append(any(w.bbox.x0 <= x <= w.bbox.x1 for w in words))
        x += step
    bands: list[tuple[float, float]] = []
    start: float | None = None
    for x, busy in zip(xs, occupied):
        if not busy and start is None:
            start = x
        elif busy and start is not None:
            bands.append((start, x - step))
            start = None
    if start is not None:
        bands.append((start, xs[-1]))
    return bands


def _has_own_caption_column(half, x0: float, x1: float) -> bool:
    """Whether this half prints a column of captions down its OWN left margin — condition 4.

    COUNTED OVER DISTINCT ROWS, not over words, and that is what makes this the discriminator
    rather than a formality. A wide single table HAS wordy tokens near the middle of the page —
    they are its column headers — and counting words alone accepted them: the shipped equity-matrix
    fixture puts "Other reserves" / "Retained profits" / 其他儲備 / RMB'000 in the right half's
    left margin, eight wordy words, and the page was split down the middle with every figure
    stranded from its caption. Those words sit on FOUR rows in the header band and nowhere else.

    A printed page's captions run down the whole page instead: the right half of the Asian Paints
    spread starts "Revenue from Sale of Products", "Other Operating Revenue", "Other Income",
    "Total Income (I)", "EXPENSES", "Cost of Materials Consumed" … at its own margin, row after
    row. Requiring `_MIN_CAPTION_ROWS` distinct rows separates the two without needing to know
    which kind of page it is.
    """
    if x1 <= x0:
        return False
    edge = x0 + (x1 - x0) * _CAPTION_ZONE
    inside = [w for w in half if w.bbox.x0 <= edge and _is_wordy(w.text)]
    if len(inside) < _MIN_CAPTION_WORDS:
        return False
    rows = {int(((w.bbox.y0 + w.bbox.y1) / 2) * 200) for w in inside}
    return len(rows) >= _MIN_CAPTION_ROWS


def _covers_the_height(words, centre: float) -> bool:
    """Condition 3 — the band is empty for most rows, not only for a few."""
    rows: dict[int, bool] = {}
    for w in words:
        # 200 horizontal slices of the page: about a line each on a full page of text, so a row
        # that straddles two slices costs at most one false "occupied" and cannot make an
        # occupied band look empty.
        band = int(((w.bbox.y0 + w.bbox.y1) / 2) * 200)
        crosses = w.bbox.x0 <= centre <= w.bbox.x1
        rows[band] = rows.get(band, False) or crosses
    if not rows:
        return False
    clear = sum(1 for crossed in rows.values() if not crossed)
    return clear / len(rows) >= _MIN_VERTICAL_COVER


def gutter_x(words) -> float | None:
    """The x of the fold of a 2-up spread, or None when this page is one printed page.

    `words` are `core.models.geometry`-normalised, so the return value is a fraction of the page
    width and directly comparable with any word's `bbox`.
    """
    if len(words) < 2 * _MIN_WORDS_PER_HALF:
        return None
    fold = _fold_among(words, words, _MIN_GUTTER)
    if fold is not None:
        return fold
    # THE SHEET'S RUNNING HEAD AND FOOT DO NOT CLOSE A SPREAD'S FOLD. Press Metal 2025 prints its
    # section navigation ("Effective Stewardship through Good Governance") across the top of every
    # spread sheet, over the fold; no band was empty, so sheet 156 (the directors' report beside
    # the statements of financial position) and sheet 157 (profit or loss beside changes in
    # equity) were each read as one page, and neither the balance sheet nor the income statement
    # was read at all. Asked again with the top and bottom margins left out, for a band as wide as
    # a binding's two page margins (0.07 to 0.08 of the sheet there): a gap between two columns of
    # one table is far narrower (Atlas Copco's parent balance sheet, sheet 150: 0.035), and the
    # other tests are asked of every word as before.
    body = [w for w in words if _MARGIN <= (w.bbox.y0 + w.bbox.y1) / 2 <= 1.0 - _MARGIN]
    return _fold_among(words, body, _MIN_BOUND_GUTTER)


def _fold_among(words, body, min_gutter: float) -> float | None:
    """`gutter_x`'s fold: the widest band of `body` at least `min_gutter` wide that the tests pass."""
    candidates = [(b1 - b0, (b0 + b1) / 2) for b0, b1 in _empty_bands(body)
                  if (b1 - b0) >= min_gutter]
    if not candidates:
        return None
    # WIDEST FIRST. A spread's fold is the biggest empty space on the page; a narrow column break
    # that also happens to fall inside the centre band is tried only if the fold is refused.
    for _width, centre in sorted(candidates, reverse=True):
        left = [w for w in words if (w.bbox.x0 + w.bbox.x1) / 2 < centre]
        right = [w for w in words if (w.bbox.x0 + w.bbox.x1) / 2 >= centre]
        if len(left) < _MIN_WORDS_PER_HALF or len(right) < _MIN_WORDS_PER_HALF:
            continue
        if not _covers_the_height(words, centre):
            continue
        if not (_has_own_caption_column(left, 0.0, centre)
                and _has_own_caption_column(right, centre, 1.0)):
            continue
        return centre
    return None


def halves(words, centre: float):
    """`(left, right)` — the words of each printed page, split at the fold."""
    left = [w for w in words if (w.bbox.x0 + w.bbox.x1) / 2 < centre]
    right = [w for w in words if (w.bbox.x0 + w.bbox.x1) / 2 >= centre]
    return left, right


# ── two tables printed side by side on ONE printed page ──────────────────────────────────────
# A LANDSCAPE PAGE OFTEN SETS ONE PRINTED PAGE IN TWO TABLES, side by side: the income statement
# beside the statement of comprehensive income, the assets beside the equity and liabilities, the
# operating and investing cash flows beside the financing ones. Measured in the 50-country test on
# six filings, every statement page of each: Atlas Copco 2025 (sheets 105-108), Novo Nordisk 2025
# (82-84), Nokia 2025 (199-202), Air Astana 2025 (117, 119, 121), Grupo Bimbo 2025 (11, 12, 15)
# and UCB 2025 (190-192). The gap between the left table's last figure column and the right
# table's captions is 0.007 to 0.020 of the width — far under `_MIN_GUTTER` — and a running header,
# a title or a navigation word crosses it, so `gutter_x` found no fold; where it found one it was a
# wider band INSIDE the left table (Atlas Copco 105: between the Note column and the figures), and
# the left half kept captions without a single figure. Read whole, each printed line became one
# row of both tables: Novo Nordisk's "Deferred income tax assets" carried total equity 194,047 /
# 143,486, and the right table's captions were dropped.
#
# THE TABLES ARE FOUND BY THEIR COLUMN HEADINGS, NOT BY EMPTY SPACE. Each of the two tables prints
# its own heading of periods ("Note 2025 2024", "Dec. 31, 2025 Dec. 31, 2024") and its own column
# of captions down its own left edge. Two heading groups naming the SAME periods, one wholly to
# the right of the other, with a caption column starting between them, are two tables; the cut is
# the clearest vertical line between the left table's last figure column and the right table's
# captions, however narrow. A table with a Group | Company band prints its periods twice too, but
# nothing between the two groups is a caption — the first thing right of the Group columns on
# every row is a Company figure — so it is never cut.
_YEAR = re.compile(r"^[(\[]?((?:19|20)\d{2})[)\]]?[*,.:;]?$")
_DATE_WORD = re.compile(
    r"^(?:\d{1,2}(?:st|nd|rd|th)?|jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|"
    r"july?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)[.,]*$", re.I)
_LETTER = re.compile(r"[^\W\d_]")
# Rows the right table's own caption column must start on, as `_MIN_CAPTION_ROWS` for a spread.
_TABLE_CAPTION_ROWS = 6
# How far apart the left edges of one caption column's rows may lie (indented sub-captions).
_TABLE_CAPTION_SPREAD = 0.02
# Rows each table must print a figure on: a half of captions and no figures is not a table.
_TABLE_FIGURE_ROWS = 3


def _lines(words) -> list[list]:
    """The words grouped into printed lines by their centres, each line in reading order."""
    if not words:
        return []
    heights = sorted(w.bbox.y1 - w.bbox.y0 for w in words)
    tol = max(heights[len(heights) // 2] * 0.5, 0.002)
    out: list[list] = []
    for w in sorted(words, key=lambda w: (w.bbox.y0 + w.bbox.y1) / 2):
        cy = (w.bbox.y0 + w.bbox.y1) / 2
        if out and cy - out[-1][0] <= tol:
            out[-1][1].append(w)
        else:
            out.append([cy, [w]])
    return [sorted(line, key=lambda w: w.bbox.x0) for _cy, line in out]


def _period_groups(lines) -> list[tuple[tuple[str, ...], float, float]]:
    """Each run of period headings printed on one line — two or more distinct years read left to
    right, with at most a date's day and month between two of them — as `(years, x0, x1)`."""
    groups = []
    for line in lines:
        i = 0
        while i < len(line):
            m = _YEAR.match(line[i].text.strip())
            if not m:
                i += 1
                continue
            years, first, last, last_i, j, between = [m.group(1)], line[i], line[i], i, i + 1, 0
            while j < len(line):
                t = line[j].text.strip()
                ym = _YEAR.match(t)
                if ym:
                    years.append(ym.group(1))
                    last, last_i, between = line[j], j, 0
                elif _DATE_WORD.match(t) and between < 3:
                    between += 1
                else:
                    break
                j += 1
            if len(years) >= 2 and len(set(years)) == len(years):
                groups.append((tuple(years), first.bbox.x0, last.bbox.x1))
            i = last_i + 1
    return groups


def _is_caption_word(text: str) -> bool:
    return _is_wordy(text) and bool(_LETTER.search(text or "")) and not _YEAR.match(text.strip())


def _caption_edge(lines, after: float, before: float) -> float | None:
    """The left edge of a caption column that starts right of `after` and left of `before`: the
    leftmost x where at least `_TABLE_CAPTION_ROWS` lines print, as the first thing right of
    `after`, a caption word starting within `_TABLE_CAPTION_SPREAD`."""
    starts = []
    for line in lines:
        nxt = next((w for w in line if w.bbox.x0 > after), None)
        if nxt is not None and nxt.bbox.x0 < before and _is_caption_word(nxt.text):
            starts.append(nxt.bbox.x0)
    starts.sort()
    for k, x in enumerate(starts):
        if sum(1 for s in starts[k:] if s <= x + _TABLE_CAPTION_SPREAD) >= _TABLE_CAPTION_ROWS:
            return x
    return None


def _clearest_cut(words, lo: float, hi: float, *, step: float = 0.001) -> float | None:
    """The x in `[lo, hi]` that the fewest words cross, at the middle of the widest such run."""
    if hi <= lo:
        return None
    best, runs, x, start = None, [], lo, None
    samples = []
    while x <= hi + 1e-9:
        samples.append((x, sum(1 for w in words if w.bbox.x0 < x < w.bbox.x1)))
        x += step
    best = min(n for _x, n in samples)
    for x, n in samples:
        if n == best and start is None:
            start = x
        elif n != best and start is not None:
            runs.append((start, x - step))
            start = None
    if start is not None:
        runs.append((start, samples[-1][0]))
    a, b = max(runs, key=lambda r: r[1] - r[0])
    return (a + b) / 2


def _figure_lines(lines, x0: float, x1: float) -> int:
    """How many lines print a figure (not a year) between `x0` and `x1`."""
    return sum(1 for line in lines
               if any(x0 <= (w.bbox.x0 + w.bbox.x1) / 2 < x1 and not _is_wordy(w.text)
                      and any(c.isdigit() for c in w.text) and not _YEAR.match(w.text.strip())
                      for w in line))


def table_cut(words) -> float | None:
    """The x between two tables printed side by side on one page, or None — see above."""
    if len(words) < 2 * _MIN_WORDS_PER_HALF:
        return None
    lines = _lines(words)
    groups = _period_groups(lines)
    if len(groups) < 2:
        return None
    tried: set[float] = set()
    for years, _a0, a1 in sorted(groups, key=lambda g: g[2]):
        for years_b, b0, _b1 in sorted(groups, key=lambda g: g[1]):
            if years_b != years or b0 <= a1:
                continue
            edge = _caption_edge(lines, a1, b0)
            if edge is None:
                continue
            cut = _clearest_cut(words, a1, edge)
            if cut is None or round(cut, 3) in tried:
                continue
            tried.add(round(cut, 3))
            if any(g0 < cut < g1 for _y, g0, g1 in groups):
                continue
            left, right = halves(words, cut)
            if len(left) < _MIN_WORDS_PER_HALF or len(right) < _MIN_WORDS_PER_HALF:
                continue
            if not _covers_the_height(words, cut):
                continue
            if not (_has_own_caption_column(left, 0.0, cut)
                    and _has_own_caption_column(right, cut, 1.0)):
                continue
            if (_figure_lines(lines, 0.0, cut) < _TABLE_FIGURE_ROWS
                    or _figure_lines(lines, edge, 1.0) < _TABLE_FIGURE_ROWS):
                continue
            return cut
    return None


def fold_cuts_a_table(words, fold: float) -> bool:
    """Whether a spread's fold falls INSIDE a table: some heading of periods stands right of the
    fold with no caption column between the fold and it, so its captions are left of the fold.

    A 2-up spread's right page starts with its own captions at its own margin, and every heading of
    periods on it has that caption column to its left, right of the fold. Atlas Copco 105 was given
    a fold at 0.4875, between the income statement's Note column and its "2025 2024" figures: the
    first thing right of that fold on every line is a figure."""
    lines = _lines(words)
    return any(x0 > fold and _caption_edge(lines, fold, x0) is None
               for _years, x0, _x1 in _period_groups(lines))


def page_split(words, width: float, height: float, rotation: int | None = 0
               ) -> tuple[float | None, str | None]:
    """`(x, kind)`: where a landscape page is cut in two and why — `"pages"` for the fold of a
    2-up spread (`gutter_x`), `"tables"` for two tables printed side by side on one printed page
    (`table_cut`) — or `(None, None)` for a page read whole.

    A SPREAD'S FOLD IS KEPT unless it falls inside a table (`fold_cuts_a_table`), so no 2-up spread
    that read right moves: on the Indian and Mauritius test filings every fold stays where it was.
    Only a fold that leaves a table's figures on the other side of its captions gives way to the
    cut between the two tables — and where no such cut is found, the fold is kept as before.
    """
    quarter = (rotation or 0) % 180 == 90
    wide, tall = (height, width) if quarter else (width, height)
    if wide <= tall:
        return None, None
    fold = gutter_x(words)
    if fold is not None and not fold_cuts_a_table(words, fold):
        return fold, "pages"
    cut = table_cut(words)
    if cut is not None:
        return cut, "tables"
    return (fold, "pages") if fold is not None else (None, None)


def page_fold(words, width: float, height: float, rotation: int | None = 0) -> float | None:
    """The fold of a WHOLE PAGE, or None — `gutter_x` behind the one test only the page can answer.

    A 2-UP SPREAD IS A LANDSCAPE SHEET. Two portrait pages set side by side are wider than they are
    tall, so a sheet that is taller than it is wide — in READING space, which is the page turned
    for a statement printed sideways — holds one printed page, and no band of empty space on it is
    a fold. `gutter_x` cannot ask this, because it is handed normalised words and the page's shape
    is gone by then; and without it, it misfired. Measured over the five reference filings: 31
    pages called spreads, every one of them portrait — 河钢股份 000709's related-party note pages
    among them, where a figure column on the right read as a second printed page and the rows
    were rebuilt from half of each line. None of those filings is a spread at all.
    """
    return page_split(words, width, height, rotation)[0]


# ── which half a figure sits on ───────────────────────────────────────────────────────────────
# A SPREAD SHEET IS TWO PRINTED PAGES, AND EVERY READER THAT ASKS THE SHEET ONE QUESTION GETS THE
# FIRST HALF'S ANSWER. `classify._merge_spread_units` gives the sheet its first face half's
# statement and one folio, and records both halves under `evidence["spread"]["halves"]`, each with
# its own statement, entity and folio. Measured on Vivo Energy Mauritius' annual report 2025, every
# sheet but the cover a spread: sheet 34 prints the statement of profit or loss (printed page 66)
# beside the statement of financial position (67), sheet 35 the statement of changes in equity (68)
# beside the cash flow (69). Read by the sheet, the filing had no balance sheet and no cash flow —
# the whole-PDF plan asked neither against the statements alone and the lost-lines guard covered
# neither — every balance-sheet figure cited page 66 and every cash-flow figure page 68, and the 31
# cash-flow rows were filed under "Changes in equity". These answer by the half instead: a figure's
# half is the side of the fold its box's centre lies on, the rule `halves` cuts by. `page` is a
# `PageSource` or its serialised dict (the API reads the stored result).

def _field(page, name: str):
    return page.get(name) if isinstance(page, dict) else getattr(page, name, None)


def spread_halves(page) -> list[dict]:
    """The halves `classify` recorded for a spread sheet, in reading order; [] for any other
    page."""
    spread = (_field(page, "evidence") or {}).get("spread") or {}
    return [h for h in (spread.get("halves") or ()) if isinstance(h, dict)]


def half_at(page, x: float | None) -> dict | None:
    """The half of a spread sheet that `x` (a fraction of the sheet's width) falls on, or None when
    the page is not a spread or `x` is not known."""
    halves_ = spread_halves(page)
    spread = (_field(page, "evidence") or {}).get("spread") or {}
    if not halves_ or x is None or spread.get("fold") is None:
        return None
    side = "left" if float(x) < float(spread["fold"]) else "right"
    return next((h for h in halves_ if h.get("side") == side), None)


def bbox_centre_x(bbox) -> float | None:
    """The centre of a box across the page — a `BBox` or its dict — or None."""
    if bbox is None:
        return None
    try:
        x0, x1 = ((bbox.get("x0"), bbox.get("x1")) if isinstance(bbox, dict)
                  else (bbox.x0, bbox.x1))
        return (float(x0) + float(x1)) / 2
    except (TypeError, ValueError, AttributeError):
        return None


def statements_on(page) -> list[str]:
    """Every statement a page prints, in reading order: each face half's on a spread sheet (the
    sheet's own verdict is only its first), each face part's where a person cut the page
    (`services.page_overrides`), the page's own statement otherwise."""
    out: list[str] = []
    evidence = _field(page, "evidence") or {}
    for part in evidence.get("override_parts") or ():
        statement = part.get("statement") if isinstance(part, dict) else None
        if statement and part.get("kind") == "face" and statement not in out:
            out.append(statement)
    for half in spread_halves(page):
        statement = half.get("statement")
        if half.get("kind") == "face" and statement and statement not in out:
            out.append(statement)
    own = _field(page, "statement")
    own = getattr(own, "value", own)
    if own and own not in out:
        out.append(own)
    return out


def statement_at(page, x: float | None) -> str | None:
    """The statement printed where `x` falls: its half's on a spread sheet — none on a half that is
    not a face, as on a page that is not — else the page's own."""
    half = half_at(page, x)
    if half is not None:
        return (half.get("statement") or None) if half.get("kind") == "face" else None
    own = _field(page, "statement")
    return getattr(own, "value", own) or None


def _half_folio(page, half: dict) -> str | None:
    """A half's own folio — or, when the half prints none and the page facing it does, that page's
    number less one (a left page) or plus one (a right page).

    The two halves of a 2-up sheet are consecutive printed pages. The sheet's own folio is its
    FIRST half's that prints one, so a half printing none would otherwise cite the page beside it:
    Hindustan Unilever's sheet 233 prints 464 on its left page and nothing on its right."""
    if half.get("printed_page"):
        return str(half["printed_page"])
    spread = (_field(page, "evidence") or {}).get("spread") or {}
    if spread.get("layout") == "tables":
        # One printed page set in two tables: the page's own folio, never a neighbour's.
        folio = _field(page, "printed_page")
        return str(folio) if folio else None
    halves_ = spread_halves(page)
    if len(halves_) != 2 or half not in halves_:
        return None
    facing = halves_[1 - halves_.index(half)].get("printed_page")
    if not facing or not str(facing).isdigit():
        return None
    number = int(facing) + (-1 if half.get("side") == "left" else 1)
    return str(number) if number > 0 else None


def folio_at(page, x: float | None) -> str | None:
    """The page number printed where `x` falls: its half's folio on a spread sheet (`_half_folio`),
    else the sheet's own (`PageSource.printed_page`)."""
    half = half_at(page, x)
    if half is not None:
        folio = _half_folio(page, half)
        if folio:
            return folio
    folio = _field(page, "printed_page")
    return str(folio) if folio else None


def folio_of_statement(page, statement: str | None) -> str | None:
    """The page number printed on the half of a spread sheet that prints `statement`, else the
    sheet's own — where a reader names the page a statement is on, with no figure to place."""
    for half in spread_halves(page):
        if half.get("kind") == "face" and half.get("statement") == statement:
            folio = _half_folio(page, half)
            if folio:
                return folio
    folio = _field(page, "printed_page")
    return str(folio) if folio else None
