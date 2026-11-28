"""A SUBTOTAL PRINTED WITH FIGURES IS NEVER SWEPT; COUNTS ARE NOT MONEY; A CONTRA LINE BINDS.

`stages.residual`: a subtotal is known by its caption (`_TOTAL_CAPTION`, `_OCI_SUBTOTAL_CAPTION`) or
by its arithmetic (`_sums_of_the_rows_above`, `_sums_of_the_rows_below`), and a count, a price or a
rate is refused as a per-share figure (`_SHARE_COUNT`, `_NOT_AN_AMOUNT`). `stages.map_ontology.
_enforce_containment`: a reserves row printed beside a larger component of the same block is not
inside it. The line-item set: the PPE contra line binds 'Less - Accumulated depreciation ...'.

Figures are copied from the pages cited (sheet = 0-based page index of the run).
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from tests.face_row_harness import face, row, run

BS = "balance_sheet"


def _cur(li, period="current"):
    return next(ev.value for ev in li.values.values() if ev.period_label == period)


def test_clp_equity_and_non_current_liabilities_is_not_a_non_current_liability():
    """CLP 2025 sheet 167 (HK$ m) prints 'Equity and non-current liabilities' 200,230 / 188,909, the
    sum of two sections, under the non-current liabilities. It was swept into Other Non-Current
    Liabilities; the liabilities then summed to 283,035 against 82,805 printed."""
    spec = [
        ("Share capital", "23243", "23243", "Equity"),
        ("Reserves", "84367", "80812", "Equity"),
        ("Shareholders’ funds", "107610", "104055", "Equity"),
        ("Perpetual capital securities", "3872", None, "Equity"),
        ("Other non-controlling interests", "5943", "6063", "Equity"),
        ("Bank loans and other borrowings", "52156", "49305", "Non-current liabilities"),
        ("Deferred tax liabilities", "17978", "17348", "Non-current liabilities"),
        ("Derivative financial instruments", "1437", "1388", "Non-current liabilities"),
        ("Scheme of Control (SoC) reserve accounts", "2871", "3172", "Non-current liabilities"),
        ("Asset decommissioning liabilities and retirement obligations", "5063", "4696",
         "Non-current liabilities"),
        ("Other non-current liabilities", "3300", "2882", "Non-current liabilities"),
        ("Non-current liabilities", "82805", "78791", "Non-current liabilities"),
        ("Equity and non-current liabilities", "200230", "188909", "Non-current liabilities"),
    ]
    rows = [row(c, a, b, page=167, section=s) for c, a, b, s in spec]
    run(rows, [face(BS, 167)])
    last = rows[-1]
    assert last.canonical_key is None
    assert any(f.startswith("residual_ineligible:") for f in last.confidence.flags), \
        last.confidence.flags
    ncl = [li for li in rows if (li.canonical_key or "").startswith("bs_ncl__")
           and li.canonical_key != "bs_ncl__total_non_current_liabilities"]
    assert sum((_cur(li) for li in ncl), Decimal(0)) == Decimal("82805")


def test_ucb_a_bare_equity_row_is_the_equity_total_not_a_reserve():
    """UCB SA 2025 sheet 266 (EUR m, the parent company's balance sheet): 'Equity' 9,162 / 9,053
    is the total of the rows above it. It was swept into Other Reserves as one of its parts."""
    spec = [("Capital", "584", "584"), ("Share premium", "2000", "2000"),
            ("Reserves", "6554", "6454"), ("Profit brought forward", "24", "16"),
            ("Equity", "9162", "9053")]
    rows = [row(c, a, b, page=266, section="Equity") for c, a, b in spec]
    run(rows, [face(BS, 266)])
    assert rows[-1].canonical_key != "bs_equity__other_reserves"
    assert rows[-1].canonical_key is None or "total" in rows[-1].canonical_key


def test_toyota_the_accumulated_depreciation_row_binds_the_contra_line():
    """Toyota 2026 sheet 161 (JPY m) prints its property, plant and equipment at cost, then 'Less -
    Accumulated depreciation and impairment losses' (19,504,000) / (18,533,826), then the net
    total. The contra row binds the template's contra line, so Net Fixed Assets is gross plus the
    (negative) contra and the non-current assets add to the printed 62,698,250."""
    rows = [row("Land", "1351625", "1428122", page=161, section="Non-current assets"),
            row("Buildings", "6284907", "6170063", page=161),
            row("Machinery and equipment", "17509377", "16621243", page=161),
            row("Vehicles and equipment on operating leases", "9705647", "8051945", page=161),
            row("Construction in progress", "1719808", "1596145", page=161),
            row("Total property, plant and equipment, at cost", "36571364", "33867518", page=161),
            row("Less - Accumulated depreciation and impairment losses", "-19504000", "-18533826",
                page=161),
            row("Total property, plant and equipment, net", "17067365", "15333693", page=161)]
    run(rows, [face(BS, 161)])
    assert rows[6].canonical_key == "bs_nca__accum_deprec_and_impairment"


def test_a_net_fixed_assets_row_does_not_bind_the_contra_line():
    """The contra line is for a deduction row only; a face that prints its fixed assets net
    ('Property, plant and equipment, net') leaves it empty."""
    rows = [row("Property, plant and equipment, net", "10383", "6283", page=140,
                section="Non-current assets")]
    run(rows, [face(BS, 140)])
    assert rows[0].canonical_key != "bs_nca__accum_deprec_and_impairment"


def test_bhp_reserves_printed_beside_retained_earnings_stay_filed():
    """BHP 2026 sheet 132 (US$ m) prints 'Reserves' 62 / (2) and 'Retained earnings' 45,721 /
    42,670 as two rows of one equity block. The Reserves row is not the Hong Kong all-reserves
    line that includes retained profits: un-filing it took 62 / (2) out of total equity."""
    spec = [("Share capital", "5179", "5015"), ("Treasury shares", "-39", "-18"),
            ("Reserves", "62", "-2"), ("Retained earnings", "45721", "42670"),
            ("Total equity attributable to BHP shareholders", "50923", "47665"),
            ("Non-controlling interests", "5398", "4553"), ("Total equity", "56321", "52218")]
    rows = [row(c, a, b, page=132, section="Equity") for c, a, b in spec]
    run(rows, [face(BS, 132)])
    reserves = rows[2]
    assert reserves.canonical_key == "sub__equity_reserves"
    assert not any(f.startswith("containment_unfiled") for f in reserves.confidence.flags)


# --- captions that read as a subtotal ----------------------------------------------------------

@pytest.mark.parametrize("caption", [
    "Items that will not be reclassified to profit or loss",
    "Items that may be reclassified subsequently to profit or loss, net of tax",
    "Net other comprehensive income that may be reclassified to profit or loss",
    "Total other comprehensive income",
    "Other comprehensive income for the year, net of tax",
])
def test_the_oci_sections_own_subtotals_read_as_subtotals(caption):
    from app.stages.residual import _OCI_SUBTOTAL_CAPTION

    assert _OCI_SUBTOTAL_CAPTION.search(caption), caption


@pytest.mark.parametrize("caption", [
    "Exchange differences on translation of foreign operations",
    "Remeasurement of defined benefit obligations",
])
def test_an_oci_item_is_not_a_subtotal(caption):
    from app.stages.residual import _OCI_SUBTOTAL_CAPTION

    assert not _OCI_SUBTOTAL_CAPTION.search(caption), caption


def test_sums_of_the_rows_below_finds_a_parent_printed_above_its_parts():
    """CLP 2025 sheet 169: 'Deconsolidation of subsidiaries' 170 over 188 and (18)."""
    from app.stages.residual import _sums_of_the_rows_below

    rows = [row("Acquisition of a subsidiary", None, "-3023", page=169),
            row("Deconsolidation of subsidiaries", "170", None, page=169),
            row("Cash consideration", "188", None, page=169),
            row("Cash and cash equivalents disposed of", "-18", None, page=169),
            row("Increase in investments at fair value through profit or loss", "-130", "-14",
                page=169)]
    for i, li in enumerate(rows):
        li.ordinal = i
    found = _sums_of_the_rows_below(rows)
    assert set(found) == {rows[1].id}
    assert set(found[rows[1].id]) == {rows[2].id, rows[3].id}


# --- a count, a price or a rate is not money ---------------------------------------------------

@pytest.mark.parametrize("caption", [
    "Number of weighted average ordinary shares (in Ms)",      # Ryanair sheet 273
    "Number of weighted average diluted shares (in Ms)",
    "Weighted average number of basic shares",
    "Number of stores",                                         # Ahold Delhaize sheet 64
    "Number of employees (in thousand FTEs)",
    "Share price at Euronext (€)",
    "Market capitalization",
    "Year-end exchange rate (€ per $)",
])
def test_a_count_a_price_or_a_rate_is_refused_as_not_money(caption):
    from app.stages.residual import _is_per_share_row

    assert _is_per_share_row(row(caption, "1055.5")), caption


@pytest.mark.parametrize("caption", [
    "Shares issued",                       # an equity-statement movement, money
    "Proceeds from issue of shares",
    "Trade and other receivables",
    "Loans to a number of joint ventures",
])
def test_money_captions_are_not_counts(caption):
    from app.stages.residual import _is_per_share_row

    assert not _is_per_share_row(row(caption, "100")), caption


def test_equinor_shareholders_equity_beside_its_nci_is_a_part_of_total_equity():
    """Equinor 2025 sheet 79 (US$ m) prints "Shareholders' equity" 40,424 and "Non-controlling
    interests" 73 above "Total equity" 40,497. The first is the owners' part, not the total: only
    a bare 'Equity' or a 'Total ... equity' caption is the equity section's own total."""
    from app.stages.residual import _reads_as_total

    assert _reads_as_total("Shareholders’ equity") is None
    assert _reads_as_total("Total shareholders' equity") is not None
    assert _reads_as_total("Equity") is not None
