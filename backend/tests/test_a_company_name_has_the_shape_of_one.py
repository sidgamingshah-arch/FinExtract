"""A COMPANY'S NAME HAS THE SHAPE OF ONE, AND THE AUDITOR'S REPORT IS ADDRESSED TO IT.

NEW FILE -> backend/tests/test_a_company_name_has_the_shape_of_one.py

`derived.detect_entity_name` returned the first line of the first five pages that held any of
"group", "company", "holdings", "co", "plc" …, and returned the whole line. Measured at 7e6b46b on
50 country filings and the five reference filings: 20 of 55 names were right; the rest were a
slogan, a contents line, a column head, a form label or a URL. The lines below are copied from the
filings (filing, PDF page index).
"""
from __future__ import annotations

import pytest

from app.services.derived import detect_entity_name


@pytest.mark.parametrize("page_text", [
    "In Atlas Copco Group, we enable our customers",            # Atlas Copco idx 1, a slogan
    "Parent Company",                                            # Petrobras idx 2, a column head
    "Name of Company:",                                          # BHP, a form label
    "Corporate governance structure of the company",            # Vinhomes idx 1, contents
    "yaitu www.astra.co.id",                                     # Astra, a URL
    "We are an energy company",                                  # Eni
    "ADNOC Gas PLC is a",                                        # ADNOC Gas, prose
    "THE GROUP",
])
def test_a_line_that_mentions_a_company_is_not_its_name(page_text):
    assert detect_entity_name([(0, page_text)]) is None


@pytest.mark.parametrize("pages, name", [
    ([(0, "Annual Report 2025"), (139, "To the Shareholders of\nPetróleo Brasileiro S.A. - Petrobras")],
     "Petróleo Brasileiro S.A"),                                              # Petrobras idx 139
    ([(0, "Annual Report 2025"), (120, "To the shareholders of Novo Nordisk A/S")],
     "Novo Nordisk A/S"),                                                     # Novo Nordisk 120
    ([(0, "Integrated report"), (261, "Statutory auditor’s report to the general shareholders’ "
                                      "meeting of UCB SA/NV on the")], "UCB SA/NV"),   # UCB 261
    ([(0, "Annual report"), (300, "To the shareholders of\nEni SpA")], "Eni SpA"),
])
def test_the_auditors_addressee_names_the_company(pages, name):
    assert detect_entity_name(pages) == name


@pytest.mark.parametrize("text, name", [
    ("Square Pharmaceuticals PLC.\nAND ITS SUBSIDIARIES", "Square Pharmaceuticals PLC"),
    ("SAMSUNG ELECTRONICS CO., LTD. AND ITS SUBSIDIARIES", "SAMSUNG ELECTRONICS CO., LTD"),
    ("Title: © OMV Aktiengesellschaft", "OMV Aktiengesellschaft"),
    ("Atlas Copco AB (publ)", "Atlas Copco AB"),
    ("Novo Nordisk A/S", "Novo Nordisk A/S"),
])
def test_a_name_line_keeps_its_name_and_drops_its_tail(text, name):
    assert detect_entity_name([(0, text)]) == name


def test_the_name_the_document_prints_most_often(monkeypatch):
    """Astra (id) prints "PT Astra International Tbk" on a line of its own on many pages, and
    nowhere in its first five pages or in an addressee line."""
    pages = [(i, "Laporan Tahunan") for i in range(5)]
    pages += [(30 + i, "PT Astra International Tbk\nNama Perusahaan") for i in range(4)]
    pages += [(60, "PT United Tractors Tbk")]
    assert detect_entity_name(pages) == "PT Astra International Tbk"


def test_no_clear_winner_is_no_name():
    """ČEZ (cz): its subsidiaries' names are printed nearly as often as each other; a plausible
    wrong name is worse than none."""
    pages = [(i, "Annual Financial Report") for i in range(5)]
    pages += [(10 + i, "ŠKODA JS a.s.\nMARTIA a.s.") for i in range(5)]
    assert detect_entity_name(pages) is None


def test_the_cjk_test_stays_first_on_each_line():
    """China SCE (1966) prints its English name in the running header before any Chinese name
    line; reading every Chinese line of the five pages first gave 中駿集團控股有限公司."""
    pages = [(0, "01\nChina SCE Group Holdings Limited / Annual Report 2023\n中駿集團控股有限公司 / 二零二三年年報")]
    assert detect_entity_name(pages) == "China SCE Group Holdings Limited"


def test_the_general_meeting_of_shareholders_is_an_audience_not_a_name():
    """Ahold Delhaize 2025, PDF index 321 (the auditor's report): the addressee line wraps after
    "Koninklijke". 'General Meeting' alone was the audience, so the run's name was "Shareholders
    and the Supervisory Board of Koninklijke Ahold Delhaize N.V"."""
    from app.services.derived import _addressee_name

    page = ("Independent auditor’s report\n"
            "To: the General Meeting of Shareholders and the Supervisory Board of Koninklijke \n"
            "Ahold Delhaize N.V.\n"
            "Report on the audit of the financial statements 2025 included in the annual report")
    assert _addressee_name([(321, page)]) == "Koninklijke Ahold Delhaize N.V"


def test_a_stock_exchange_is_the_letter_s_addressee_not_the_company():
    """InterGlobe Aviation 2024-25, PDF index 0: the cover letter to the exchanges, signed "For
    InterGlobe Aviation Limited". The run's name was the first exchange's."""
    page = ("IGAL/SECT/7-25/12 \nTo \n BSE Limited \nPhiroze Jeejeebhoy Towers \nDalal Street, Fort \n"
            "Mumbai – 400 001 \nJuly 26, 2025 \nTo \nNational Stock Exchange of India Limited \n"
            "Exchange Plaza, C - 1, Block G \nBandra Kurla Complex \nBandra – (E) \n"
            "Mumbai – 400 051 \nSymbol: INDIGO \nScrip Code: 539448 \n"
            "Subject: Notice of the 22nd Annual General Meeting and Annual Report for FY25 \n"
            "Dear Sir/Madam, \n"
            "The above is for your information. \nThanking you, \n"
            "For InterGlobe Aviation Limited \nNeerja Sharma \n"
            "Company Secretary & Chief Compliance Officer \n Encl: a/a \n"
            "InterGlobe Aviation Limited \n")
    assert detect_entity_name([(0, page)]) == "InterGlobe Aviation Limited"
