"""THE STATEMENTS DECLARE THEIR OWN UNITS, AND THE STATEMENTS DECIDE.

NEW FILE -> backend/tests/test_the_statements_declare_their_own_units.py

`normalize._detect_units` read the front matter and then the face pages in page order, stopped at
the first chunk that printed any scale word, and took the first currency of an eight-entry table
found anywhere on the pages it had read. Measured at 7e6b46b on one annual report from each of the
50 largest economies: the currency was right on 26 of them and the scale on 41. The rule now:
every resolved face page votes with the first units DECLARATION it prints (a scale phrase with no
figure in front of it or straight after it, or an explicit currency-only declaration, which is a
scale of one), the scale carried by the most pages wins, and the currency is the one named inside
the declarations. The front matter is read only when no face page declares a scale.

The strings below are copied from the filings' own pages (pdftotext / PyMuPDF text layer); the
filing and the PDF page index are given beside each.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from app.core.models.document import DocumentModel, PageSource
from app.core.models.enums import DocFormat, PageKind
from app.core.stage import PipelineContext
from app.stages.normalize import _detect_units, _line_scale, _line_units_only


@pytest.mark.parametrize("line, label, ccy", [
    ("In millions of CHF", "million", "CHF"),                                   # Nestlé idx 5
    ("(In millions of reais, unless otherwise indicated)", "million", "BRL"),   # Petrobras idx 2
    ("(Amounts in millions of Mexican pesos)", "million", "MXN"),               # Bimbo idx 15
    ("(In millions of Korean won, in thousands of US dollars (Note 2.18))",     # Samsung idx 5
     "million", "KRW"),
    ("(millions of Canadian dollars)", "million", "CAD"),                       # CNQ idx 63
    ("(All amounts in Saudi Riyals thousands unless otherwise stated)",         # stc idx 106
     "thousand", "SAR"),
    ("(Amounts in thousands of New Taiwan Dollars)", "thousand", "TWD"),        # MediaTek idx 7
    ("S$ Mil", "million", "SGD"),                                               # Singtel idx 145
    ("€M", "million", "EUR"),                                                   # Ryanair idx 272
    ("EURm", "million", "EUR"),                                                 # Nokia idx 199
    ("ThUS$", "thousand", "USD"),                                               # LATAM idx 3
    ("US$(000)", "thousand", "USD"),                                            # Buenaventura 12
    ("Amounts in MSEK", "million", "SEK"),                                      # Atlas Copco
    ("Rm", "million", "ZAR"),                                                   # Sasol idx 24
    ("(Unit: Million Baht)", "million", "THB"),                                 # Delta idx 331
    ("(ThousandTHB)", "thousand", "THB"),                                       # Delta idx 118
    ("USD’000", "thousand", "USD"),                                             # ADNOC Gas idx 49
    ("PKR in '000", "thousand", "PKR"),                                         # Lucky idx 162
    ("Yen in millions", "million", "JPY"),                                      # Toyota idx 161
    ("’000 USD", "thousand", "USD"),                                            # Air Astana 117
    ("₦'million", "million", "NGN"),                                            # Dangote idx 150
    ("RM’000", "thousand", "MYR"),                                              # Press Metal 312
    ("Currency: million VND", "million", "VND"),                                # Vinhomes idx 89
    ("In CZK Millions", "million", "CZK"),
    ("million RON", "million", "RON"),
    ("(Cifras expresadas en miles de millones de pesos colombianos)", "billion", "COP"),
    ("RMB’000", "thousand", "CNY"),                                             # China SCE 101
    ("(In millions, except per share data)", "million", None),                  # NVIDIA
])
def test_a_declaration_names_its_scale_and_currency(line, label, ccy):
    got = _line_scale(line)
    assert got is not None, line
    assert got[1] == label and got[2] == ccy, (line, got)


@pytest.mark.parametrize("line", [
    "COGS rose by 36.5% y-o-y to EGP 9.5 billion in",                # Edita idx 66, MD&A prose
    "MSEK 202 454 (208 538).",                                        # Atlas Copco idx 16
    "Operating expenses for 2025 (€70,296 million) decreased",        # Eni idx 91
    "(a) of which approximately CHF 0.3 billion",                     # Nestlé idx 81
    "Weighted average number of shares (million)",                    # UCB idx 188
    "connections with millions of consumers",                         # Asian Paints cover
    "Common shares outstanding (in millions)",                        # Ahold idx 64
])
def test_a_measurement_or_a_count_is_not_a_declaration(line):
    assert _line_scale(line) is None, line


@pytest.mark.parametrize("line, ccy", [
    ("(Unit: Baht)", "THB"),                               # Delta idx 278
    ("Amount in Taka", "BDT"),                             # Square idx 81
    ("EGP", "EGP"),                                        # Edita, a column head
    ("(Expressed in RMB Yuan)", "CNY"),                    # Moutai idx 80
    ("(Expressed in Hong Kong dollars)", "HKD"),           # Grand Ming idx 61
])
def test_a_currency_only_declaration_is_a_scale_of_one(line, ccy):
    assert _line_units_only(line) == ccy


@pytest.mark.parametrize("line", ["$", "Earnings per share (in CHF)",
                                  "Basic and diluted earnings per share (in USD)"])
def test_a_sign_or_a_per_share_unit_is_not_a_declaration(line):
    assert _line_units_only(line) is None


def _doc(faces: dict[int, str]) -> DocumentModel:
    doc = DocumentModel(filename="ar.pdf", fmt=DocFormat.PDF)
    doc.pages = [PageSource(index=i, kind=PageKind.FACE if i in faces else PageKind.OTHER,
                            statement=faces.get(i)) for i in range(max(faces) + 1)]
    return doc


def _detect(monkeypatch, texts: dict[int, str], faces: dict[int, str]):
    import app.services.derived as derived

    monkeypatch.setattr(derived, "document_text", lambda data, fmt: sorted(texts.items()))
    return _detect_units(PipelineContext(raw_bytes=b"x"), "pdf", _doc(faces))


def test_the_statements_outvote_a_management_table(monkeypatch):
    """ADNOC Gas 2025: the CFO's table on sheet 17 (classified a balance sheet) is headed
    "US$ million"; the three statements print USD’000. The scan used to stop at sheet 17."""
    got = _detect(monkeypatch,
                  {0: "", 1: "", 17: "Strong balance sheet\nUS$ million\nFree Cash Flow (US$ m)",
                   49: "Consolidated Statement of Profit or Loss\nUSD’000\nUSD’000",
                   50: "Consolidated Statement of Financial Position\nUSD’000\nUSD’000",
                   51: "Consolidated Statement of Cash Flows\nUSD’000\nUSD’000"},
                  {17: "balance_sheet", 49: "profit_and_loss", 50: "balance_sheet",
                   51: "cash_flow"})
    assert got.currency == "USD" and got.scale_factor == Decimal(1000)
    assert got.source_bbox_page == 49


def test_a_stated_scale_of_one_outvotes_a_note(monkeypatch):
    """Delta Electronics (Thailand) 2025: nine statement pages print "(Unit: Baht)"; a note page
    taken as a face prints "(Unit: Million Baht)" beside "INR 339 million" — the run said INR
    millions."""
    faces = {278 + i: "balance_sheet" for i in range(9)}
    texts = {0: "", 1: ""}
    texts.update({i: "Statement of financial position\n(Unit: Baht)" for i in faces})
    texts[331] = ("(Unit: Million Baht) Statements of financial position Consolidated\n"
                  "losses totaling Baht 1,340 million, INR 339 million or approximately Baht 119")
    faces[331] = "balance_sheet"
    got = _detect(monkeypatch, texts, faces)
    assert got.currency == "THB" and got.scale_factor == Decimal(1) and got.units_label == "units"
    assert got.source_bbox_page == 278


def test_a_bare_dollar_is_the_dollar_the_page_names(monkeypatch):
    """Grand Ming (hkex_kaming_2025_26) idx 61: "$’000" under "(Expressed in Hong Kong dollars)"."""
    got = _detect(monkeypatch,
                  {0: "", 1: "", 61: "For the year ended 31 March 2026 (Expressed in Hong Kong "
                                     "dollars)\n$’000\n$’000\n千元\n千元"},
                  {61: "profit_and_loss"})
    assert got.currency == "HKD" and got.units_label == "thousand"


def test_a_dollar_elsewhere_on_the_page_does_not_make_euros_dollars(monkeypatch):
    """Eni 2025 idx 87: "(€ million)" over a page that also prints "69 $/bbl". USD came first in
    the old table's order."""
    got = _detect(monkeypatch,
                  {0: "", 1: "", 87: "The average Brent price stood at 69 $/bbl\n(€ million)"},
                  {87: "profit_and_loss"})
    assert got.currency == "EUR" and got.units_label == "million"


# ---- A STATED SCALE OF ONE IS A DETECTED UNIT (decision U9) ----------------------------------------
# Real header lines: 澜起科技 688008 2024 (合并资产负债表, "单位：元 币种：人民币"), Kweichow Moutai 2024
# ("(Expressed in RMB Yuan)"), Delta Electronics (Thailand) 2025 ("(Unit: Baht)"), Square
# Pharmaceuticals 2024-25 ("Amount in Taka"). Each is recorded as the label "units" at scale 1, so the
# downloads can tell it from a filing that declares nothing (label None).

@pytest.mark.parametrize("header, ccy", [
    ("合并资产负债表\n2024年12月31日\n编制单位：澜起科技股份有限公司\n单位：元 币种：人民币", "CNY"),
    ("Consolidated Balance Sheet\n(Expressed in RMB Yuan)", "CNY"),
    ("Statement of financial position\n(Unit: Baht)", "THB"),
    ("Statement of Financial Position\nAmount in Taka", "BDT"),
])
def test_a_stated_scale_of_one_is_recorded_as_units(monkeypatch, header, ccy):
    got = _detect(monkeypatch, {0: "", 1: "", 40: header}, {40: "balance_sheet"})
    assert got is not None
    assert (got.currency, got.scale_factor, got.units_label) == (ccy, Decimal(1), "units")
    assert got.source_bbox_page == 40


def test_no_declaration_is_not_a_scale_of_one(monkeypatch):
    """A face that names its currency only in passing declares no scale: the label stays None, and
    the export refuses to convert it (`export.units_scale`)."""
    got = _detect(monkeypatch, {0: "", 1: "",
                                40: "Statement of financial position\nThe Group's revenue is "
                                    "earned in Hong Kong dollars"},
                  {40: "balance_sheet"})
    assert got is None or got.units_label is None


def test_the_switch_restores_the_old_recording(monkeypatch):
    """`STATED_SCALE_OF_ONE_LABEL` is the one place decision U9 lives: set to None, a stated scale
    of one is recorded as before (label None)."""
    import app.stages.normalize as normalize

    monkeypatch.setattr(normalize, "STATED_SCALE_OF_ONE_LABEL", None)
    got = _detect(monkeypatch, {0: "", 1: "", 40: "Statement of financial position\n(Unit: Baht)"},
                  {40: "balance_sheet"})
    assert (got.currency, got.scale_factor, got.units_label) == ("THB", Decimal(1), None)


def test_a_stated_scale_of_one_converts_and_no_declaration_does_not():
    """The export: a declared scale of one converts to the unit the reader picks; a currency with
    no declared scale is never converted (that would guess a scale nobody read)."""
    from app.services.export import units_scale

    stated = {"currency": "CNY", "scale_factor": "1", "units_label": "units"}
    assert units_scale(stated, "thousands") == (1 / 1e3, "thousands")
    assert units_scale(stated, None) == (1.0, "units")
    undeclared = {"currency": "USD", "scale_factor": "1", "units_label": None}
    assert units_scale(undeclared, "thousands") == (1.0, None)
    millions = {"currency": "EUR", "scale_factor": "1000000", "units_label": "million"}
    assert units_scale(millions, "thousands") == (1e6 / 1e3, "thousands")
