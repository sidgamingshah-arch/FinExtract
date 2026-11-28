"""TWO STATUTORY LAYOUTS THE ROW READER DID NOT KNOW.

* A LINE-CODE COLUMN left of the captions (Vietnamese Accounting Standards, Vinhomes 2025 p90-93):
  "100 | A. CURRENT ASSETS | 496,890,087 | 285,478,928" read the code as the first figure and dropped
  the caption — the balance sheet's left half gave no row, and the cash flow none. The codes are
  dropped on the CASH FLOW only (`row_reconstruct.LINE_CODE_STATEMENTS`, user decision U3): a VAS
  balance sheet prints its totals above their items, and read without its codes every level of
  that hierarchy was summed as a part (total current assets 1,996,000,000-odd against a printed
  496,890,087).
* A CAPTION PRINTED ON BOTH SIDES OF THE FIGURES (Astra International 2025 p429-432): "Pendapatan
  bersih | 28 | 323,392 | 328,480 | Net revenue" kept only the Indonesian caption, which no alias
  names; and an inline comparative "of 4,828 (2024: 4,584)" was read as a row of figures.
"""
from __future__ import annotations

from tests.b2_page import read, row, rows


def test_the_line_codes_are_not_figures():
    # Vinhomes 2025 cash flow, left half of the spread (pdf p93, printed p184).
    items, logs = read("vinhomes_2025_cash_flows")
    assert row(items, "Profit before tax")[2][:2] == ["52809906", "40847949"]
    assert row(items, "Net cash flows from/(used in) operating activities")[2][:2] == [
        "41189141", "-22399550"]
    assert any("line_codes_dropped=23" in line for line in logs)
    assert not any(r[0][:2].isdigit() for r in rows(items))


def test_a_balance_sheet_keeps_its_line_codes_until_their_hierarchy_is_read():
    # U3: the balance sheet's codes stay (no "line_codes_dropped"), so its hierarchy is not summed
    # as parts; the codes are read as caption text, never as figures.
    items, logs = read("vinhomes_2025_balance_sheet")
    assert not any("line_codes_dropped" in line for line in logs)
    assert row(items, "100 A. CURRENT ASSETS")[2][:2] == ["496890087", "285478928"]


def test_the_english_captions_are_read():
    items, logs = read("astra_2025_profit_or_loss")
    assert row(items, "Net revenue")[2][:2] == ["323392", "328480"]
    assert row(items, "Profit for the year")[2][:2] == ["40205", "43273"]
    assert any("mirror_captions" in line for line in logs)


def test_an_inline_comparative_is_part_of_the_caption():
    items, _ = read("astra_2025_cash_flows")
    for caption, _section, vals in rows(items):
        assert vals[:2] != ["4.828", "4.584"] and vals[:2] != ["4828", "4584"], caption
