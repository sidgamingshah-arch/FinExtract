"""AN UNQUALIFIED OPINION IS NOT A QUALIFIED ONE.

NEW FILE -> backend/tests/test_an_unqualified_opinion_is_not_a_qualified_one.py

The disclosure scan's "qualified opinion" matched inside "unqualified opinion", and 保留意见 inside
无保留意见 — the clean opinion's own name — so the printed key Audit Opinion (Stmt Source) said
"Qualified" on 20 runs whose opinions are clean (every mainland filing, China SCE, PetroChina, OMV,
UCB, Petrobras, Siemens, Equinor, MediaTek; measured at 7e6b46b). An emphasis of matter does not
modify the opinion (ISA 706). The lines are copied from the filings.
"""
from __future__ import annotations

import pytest

from app.services.derived import scan_disclosures


def _qualified(text: str) -> bool:
    found = {d["key"]: d["present"] for d in scan_disclosures([(0, text)])}
    return found["auditor_qualification"]


@pytest.mark.parametrize("text", [
    "We have audited and expressed an unqualified opinion on the parent company only financial",
    "statements for 2025 received an unqualified opinion from the auditor",           # OMV idx 13
    "consolidated accounts unqualified opinion we have performed",                    # UCB idx 261
    "审计意见类型 标准的无保留意见 审计报告签署日期",                                 # 000709 idx 78
    "内控审计报告意见类型 标准无保留意见",                                            # 300319 idx 64
    "向董事會發出載有審查結果及結論的無保留意見函件",                                 # 1966 idx 84
    "出具了带持续经营重大不确定性段落的无保留意见的审计报告",                         # 长江医药 idx 1
    "董事会对中审亚太出具的带强调事项段、带持续经营重大不确定性段落的无保留意见",       # 长江医药 66
    "Emphasis of Matter: we draw attention to Note 2. Our opinion is not modified.",
])
def test_a_clean_opinion_is_not_qualified(text):
    assert not _qualified(text)


@pytest.mark.parametrize("text", [
    "Basis for Qualified Opinion",                                                    # JSW idx 178
    "The auditors have expressed a qualified opinion on the consolidated and standalone",
    "我们认为，除“形成保留意见的基础”部分所述事项产生的影响外",
    "Basis for Adverse Opinion: an adverse opinion",
    "Disclaimer of Opinion",
])
def test_a_modified_opinion_is_found(text):
    assert _qualified(text)
