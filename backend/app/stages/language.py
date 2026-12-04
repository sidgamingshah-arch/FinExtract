"""Language-detection stage.

Sets the document's primary ``locale`` (drives OCR pack selection, locale-aware
number parsing, and ontology alias selection). A dependency-free script-based
heuristic covers the seed set (en / zh / ar / fr); a statistical detector
(``fasttext``) can be plugged in behind the ``lang`` extra for finer results.
"""
from __future__ import annotations

import re

from app.core.models import DocumentModel
from app.core.stage import PipelineContext

_ARABIC = re.compile(r"[؀-ۿ]")
_CJK = re.compile(r"[一-鿿]")
_FRENCH_HINT = re.compile(
    r"\b(bilan|actif|passif|produits|charges|résultat|capitaux|trésorerie)\b", re.I
)
_FRENCH_ACCENTS = re.compile(r"[àâçéèêëîïôûùüÿœ]", re.I)


# THE WORDS A TEXT IS WRITTEN IN, not the letters its names are spelled with. Three accented
# letters made a document French, and an English report from Mauritius prints them in its names —
# Lux Island Resorts 2025 ("BÉGA", "Floréal", "Réunion") came out locale=fr, so no English alias was
# used ("alias_locale_coverage locale=fr matchable=519 with_alias=0") and not one statement row was
# mapped by its caption. The accents and the statement words still say "perhaps French"; the
# commonest function words of each language decide it.
_ENGLISH_WORDS = re.compile(r"\b(?:the|and|of|for|with|to|is|are|was|were|this|that|our|by)\b",
                            re.I)
_FRENCH_WORDS = re.compile(r"\b(?:le|la|les|des|du|et|pour|avec|dans|est|sont|une|aux|nous|sur)\b",
                           re.I)


# SPANISH AND PORTUGUESE ARE NOT FRENCH. Their accents ("é", "ç") are in the French set and "la" is
# a French word too, so Ecopetrol's Spanish statements (co, 2025: "Estados financieros
# consolidados", 211 Spanish function words to 21 French ones in the sample) came out "fr". Neither
# is a locale of this product (`schemas.languages.SEED_LANGUAGES`), so such a text is Latin text,
# read as "en" — the locale whose number format is the default parser. Spanish captions are still
# bound: a set files them under "es" (`schemas.languages.READING_LANGUAGES`), and the matcher
# indexes every locale's aliases whatever the document's locale.
_IBERIAN_WORDS = re.compile(r"\b(?:el|los|las|del|y|con|por|una|al|sus|os|dos|das|em|na|com|uma)\b",
                            re.I)
_LATIN = re.compile(r"[A-Za-zÀ-ÿ]")
# A HAN CHARACTER IS NOT A CHINESE TEXT. One Han character made a document Chinese, and MediaTek's
# English statements (tw, 2025) print the auditor's letterhead 安永聯合會計師事務所 on their second
# page: 23 Han characters against 4,387 Latin letters, locale "zh". A Chinese text is one whose
# letters are Han in a real share: measured on the samples, every mainland filing is 87-100% Han,
# and the bilingual HKEX reports (China SCE, Grand Ming, BYD Electronic) 20-26%; MediaTek 0.5% and
# PetroChina's English report 0.9%.
_ZH_SHARE = 0.05


def detect_locale(text: str) -> str:
    if not text:
        return "en"
    if _ARABIC.search(text):
        return "ar"
    han = len(_CJK.findall(text))
    if han and han / (han + len(_LATIN.findall(text))) >= _ZH_SHARE:
        return "zh"
    if _FRENCH_HINT.search(text) or len(_FRENCH_ACCENTS.findall(text)) >= 3:
        french = len(_FRENCH_WORDS.findall(text))
        if french >= len(_ENGLISH_WORDS.findall(text)) and french > len(_IBERIAN_WORDS.findall(text)):
            return "fr"
    return "en"


class LanguageDetectStage:
    name = "language_detect"

    def run(self, doc: DocumentModel, ctx: PipelineContext) -> DocumentModel:
        # Sample text from native pages (OCR text is added later for scanned docs).
        sample = ""
        data = ctx.raw_bytes
        if data and doc.fmt.value == "pdf":
            try:
                import fitz

                pdf = fitz.open(stream=data, filetype="pdf")
                for page in pdf:
                    sample += (page.get_text("text") or "")[:2000]
                    if len(sample) > 4000:
                        break
                pdf.close()
            except Exception:  # noqa: BLE001
                pass
        doc.locale = detect_locale(sample)
        ctx.log(f"language:locale={doc.locale}")
        return doc
