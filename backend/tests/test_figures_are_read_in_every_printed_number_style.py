"""A FIGURE IS READ IN THE NUMBER STYLE ITS PAGE PRINTS — a dash for a minus, dots for thousands, a
currency mark set tight against it, a decimal comma beside space-grouped thousands.

NEW FILE -> backend/tests/test_figures_are_read_in_every_printed_number_style.py (50-country test, lane B1)

The row reader knows one shape of figure: comma thousands, dot decimal, a hyphen or brackets for a
negative. `pdf_extract._figures_in_one_shape` puts every figure of a page into that shape before the
page is read, and `_decimal_commas_of_a_spaced_page` reads a decimal comma on a page whose thousands
are spaces. The fixtures are the PDF text layer's own word tuples (page.get_text("words")) of the
pages named, so the tests read what the reader is given.
"""
from __future__ import annotations

import json
from pathlib import Path

from app.services.pdf_extract import _join_split_figures

FIXTURES = Path(__file__).parent / "fixtures" / "b1"


def _raw(name: str) -> list[tuple]:
    data = json.loads((FIXTURES / f"{name}.json").read_text())
    return [tuple(w) for w in data["words"]]


def _line(words: list[tuple], first: str) -> list[str]:
    """The words of the printed line (block, line) that holds a word equal to ``first``."""
    hit = next(w for w in words if w[4] == first)
    return [w[4] for w in words if tuple(w[5:7]) == tuple(hit[5:7])]


def test_an_en_dash_minus_is_a_minus_and_its_spaced_groups_join():
    """Atlas Copco 2025 (sheet 105, printed page 104): "Cost of sales –96 131 –101 027". The en
    dash opened the caption and 131 was the figure; every negative of the statements was lost."""
    out = _join_split_figures(_raw("atlas_copco_2025_income_statement_raw"))
    texts = [w[4] for w in out]
    assert "-96,131" in texts and "-101,027" in texts
    assert "–96" not in texts and "131" not in texts
    assert "168,343" in texts and "176,771" in texts          # revenues, as Mauritius joined them


def test_dot_thousands_are_read_on_a_page_that_prints_them():
    """Türk Telekom 2025 (sheet 5, printed page 4): "Revenue 3, 26 242.228.623 211.588.662" and
    "Cost of sales (-) 28 (141.025.025) (133.777.102)". Read with a comma for thousands, the first
    was no number and a one-group figure a decimal a thousand times too small."""
    out = [w[4] for w in _join_split_figures(_raw("turk_telekom_2025_profit_or_loss_raw"))]
    assert "242,228,623" in out and "211,588,662" in out
    assert "(141,025,025)" in out
    assert not any(t.count(".") >= 2 for t in out if t[:1].isdigit() or t[:1] == "(")


def test_a_currency_mark_set_tight_against_a_figure_comes_off():
    """ICTSI 2025 (sheet 95): "Intangibles (Notes 1, 5 and 24) US$2,389,063,462 US$2,392,206,722
    US$2,552,767,982". The mark made the figure no number, and the row's figures became words."""
    out = [w[4] for w in _join_split_figures(_raw("ictsi_2025_balance_sheet_raw"))]
    assert "2,389,063,462" in out and "2,552,767,982" in out
    assert not any(t.startswith("US$") and t[3:4].isdigit() and "," in t for t in out)


def test_a_currency_mark_in_a_band_or_a_sentence_stays_where_it_is():
    """Only a row that ENDS on two glued amounts with nothing but figures between them is a row of
    figure columns. A remuneration band (1966 p30, 佳明 p25: "HK,500,001 to HK,000,000  3  2") and an
    amount in a sentence ("the US0,000,000 notes", 1966 p86) stay as printed."""
    band = [(10.0, 100.0, 70.0, 110.0, "HK,500,001", 1, 0, 0), (75.0, 100.0, 85.0, 110.0, "to", 1, 0, 1),
            (90.0, 100.0, 150.0, 110.0, "HK,000,000", 1, 0, 2), (300.0, 100.0, 305.0, 110.0, "3", 1, 1, 0),
            (400.0, 100.0, 405.0, 110.0, "2", 1, 2, 0)]
    prose = [(10.0, 130.0, 30.0, 140.0, "the", 1, 3, 0), (35.0, 130.0, 95.0, 140.0, "US0,000,000", 1, 3, 1),
             (100.0, 130.0, 130.0, 140.0, "notes", 1, 3, 2)]
    assert [w[4] for w in _join_split_figures(band + prose)] == [w[4] for w in band + prose]


def test_a_decimal_comma_beside_space_grouped_thousands_is_a_decimal_point():
    """Sasol 2026 (sheet 24, printed page 23): "Basic earnings per share 7 18,99 10,60 (69,94)"
    beside "Turnover 272 118 249 096". Read as thousands, basic earnings per share were 1,899."""
    out = [w[4] for w in _join_split_figures(_raw("sasol_2026_income_statement_raw"))]
    assert "18.99" in out and "10.60" in out and "(69.94)" in out
    assert "272,118" in out


def test_a_lone_dash_and_a_date_are_left_as_printed():
    """A nil dash is no minus, and a dotted date ("31.12.2025") is no dot-grouped figure, even on a
    page that groups its thousands with dots."""
    words = [(10.0, 100.0 + 12 * i, 60.0, 110.0 + 12 * i, t, 1, i, 0)
             for i, t in enumerate(["–", "31.12.2025", "1.234.567", "2.345.678", "3.456.789",
                                    "4.567.890", "5.678.901", "(12.345)"])]
    out = [w[4] for w in _join_split_figures(words)]
    assert out[:2] == ["–", "31.12.2025"]
    assert out[2] == "1,234,567" and out[-1] == "(12,345)"


def test_a_page_that_prints_comma_figures_keeps_its_dotted_prose():
    """A bilingual page (Astra 2025, sheet 426) prints its Indonesian prose with dots ("sebesar 3.029")
    and its figures with commas: one unambiguous comma figure keeps the page as printed."""
    words = [(10.0, 100.0 + 12 * i, 60.0, 110.0 + 12 * i, t, 1, i, 0)
             for i, t in enumerate(["1.234.567", "2.345.678", "3.456.789", "4.567.890", "5.678.901",
                                    "3.029", "107,526,000"])]
    out = [w[4] for w in _join_split_figures(words)]
    assert out[:6] == ["1.234.567", "2.345.678", "3.456.789", "4.567.890", "5.678.901", "3.029"]
