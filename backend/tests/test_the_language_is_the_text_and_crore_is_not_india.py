"""THE LANGUAGE IS THE TEXT'S, AND A CRORE IS NOT INDIA.

NEW FILE -> backend/tests/test_the_language_is_the_text_and_crore_is_not_india.py

* `language.detect_locale` returned "zh" for one Han character: MediaTek's English statements
  (tw, 2025) print the auditor's letterhead 安永聯合會計師事務所 on their second page (23 Han against
  4,387 Latin letters). The share decides now: mainland filings are 87-100% Han in the sample, the
  bilingual HKEX reports 20-26%.
* Ecopetrol's Spanish statements (co) were "fr": Spanish accents are in the French set and "la" is a
  French word. Spanish and Portuguese function words now outvote the French ones; neither is a
  locale the shipped sets read, so the text is read as "en".
* `regime.is_indian_filing` switched on for a bare "crore": Square Pharmaceuticals (bd) quotes
  "BDT 68.99 crore" in a subsidiary's directors' report.
"""
from __future__ import annotations

import pytest

from app.services.regime import is_indian_filing
from app.stages.language import detect_locale

ENGLISH = ("We have audited the accompanying consolidated balance sheets of MediaTek Inc. and its "
           "subsidiaries as of December 31, 2025 and 2024, and the related consolidated statements "
           "of comprehensive income, changes in equity and cash flows for the years then ended. ") * 8


def test_a_letterhead_in_han_does_not_make_an_english_text_chinese():
    assert detect_locale("安永聯合會計師事務所\n" + ENGLISH) == "en"


def test_a_bilingual_hkex_page_is_still_chinese():
    text = ("China SCE Group Holdings Limited / Annual Report 2023 中駿集團控股有限公司 / 二零二三年年報\n"
            "CONSOLIDATED STATEMENT OF FINANCIAL POSITION 綜合財務狀況表 RMB’000 人民幣千元 "
            "非流動資產 物業、廠房及設備 投資物業 於合營企業之投資 於聯營公司之投資 Non-current assets ") * 4
    assert detect_locale(text) == "zh"


def test_a_mainland_page_is_chinese():
    assert detect_locale("合并资产负债表 2024 年12 月31 日 编制单位：澜起科技股份有限公司 单位：元") == "zh"


def test_a_spanish_text_is_not_french():
    text = ("Estados financieros consolidados de Ecopetrol S.A. y sus subsidiarias. Las cifras están "
            "expresadas en miles de millones de pesos colombianos, con las notas que forman parte "
            "integral de los estados financieros, por el año terminado el 31 de diciembre. ") * 6
    assert detect_locale(text) == "en"


def test_a_french_text_is_still_french():
    text = ("Le conseil d'administration présente le rapport annuel de la société et les états "
            "financiers du groupe pour l'exercice clos le 30 juin 2025. Le bilan et le compte de "
            "résultat sont présentés dans les notes.")
    assert detect_locale(text) == "fr"


@pytest.mark.parametrize("text", ["BDT 68.99 crore", "Tk. 1,661 crore", "Taka 5 lakh"])
def test_a_crore_beside_another_currency_is_not_indian(text):
    assert not is_indian_filing(["Directors' Report", text])


@pytest.mark.parametrize("text", ["(₹ in lakhs)", "(INR in crores)", "Amount in Rs. crores",
                                  "(Rupees in lakhs)",
                                  "(All amounts in Crore Rupees)", "Companies Act, 2013"])
def test_the_indian_forms_still_are(text):
    assert is_indian_filing(["Balance Sheet", text])
