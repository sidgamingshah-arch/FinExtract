"""Small row-reading rules found by the 50-country test.

* DOT LEADERS ARE NO PART OF A CAPTION (Toyota 2026 20-F, note 9): "Current assets . . . ." missed the
  note's end-anchored portion patterns and 105 captions passed for prose by their dots alone.
* A LONG CAPTION THAT MERELY SAYS "AS OF" IS NOT A PERIOD LINE (NVIDIA 2026, the common stock row
  24 / 24 was dropped as a header whose figures were days).
* A BANGLADESHI AUDITOR'S ENROLMENT NUMBER IS NOT A FIGURE (Square Pharmaceuticals 2024-25).
* A PAGE-CHROME KEY HOLDS A LETTER (a lone "$" heading many tables dropped Canadian Natural's grand
  totals).
"""
from __future__ import annotations

from decimal import Decimal

from app.services.row_reconstruct import _is_noise_row
from tests.b2_page import read, row, rows


def test_no_caption_keeps_its_dot_leaders():
    items, _ = read("toyota_2026_note_9")
    assert items and not any(" . ." in (r[0] or "") or (r[0] or "").endswith(".") and "  " in r[0]
                             for r in rows(items))
    assert any((r[0] or "").startswith("Current assets") for r in rows(items))


def test_a_long_caption_saying_as_of_keeps_its_figures():
    caption = ("Common stock, $0.001 par value; 80,000 shares authorized; 24,304 shares issued and "
               "outstanding as of January 25, 2026; 24,477 shares issued and outstanding as of "
               "January 26, 2025")
    assert not _is_noise_row(caption, [Decimal(24), Decimal(24)])
    assert _is_noise_row("Consolidated statement of profit or loss for the year ended 31 December",
                         [Decimal(31), Decimal(2025)])
    # …but a sentence of prose whose date stays in its caption leaves one stray day, and stays
    # dropped (佳明 2025/26 note 3, p72: "… for the year ended 31 March 2026 and as at 31 March 2026,
    # the Group had net current liabilities of $4,591,950,000. At" with a lone 31).
    prose = ("as explained in the accounting policies set out below. The Group incurred a net loss of "
             "$349,498,000 for the year ended 31 March 2026 and as at 31 March 2026, the Group had net "
             "current liabilities of $4,591,950,000. At")
    assert _is_noise_row(prose, [Decimal(31)])


def test_an_enrolment_number_is_not_a_row():
    assert _is_noise_row("Enrollment No.", [Decimal(1517)])
    assert _is_noise_row("DVC:", [Decimal(2508051517)])


def test_the_share_capital_line_of_a_us_balance_sheet_is_read():
    # NVIDIA 2026 (p141): the common stock line wraps over three lines and ends "… outstanding as of
    # January 26," with "2025 24 24" after it — the date's year, then the two periods' 24 / 24.
    items, _ = read("nvidia_2026_balance_sheet")
    hit = [r for r in rows(items) if r[0].startswith("Common stock")]
    assert hit and hit[0][2] == ["24", "24"]
