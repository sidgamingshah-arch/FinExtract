"""THE NOTE ROUTER ASKS AGAIN IN TWO HALVES WHEN ITS ONE CALL TIMES OUT (backlog #81).

湖北能源 2024 on the model route: the router's one call names notes for every line asked about
(about five hundred), and when that call timed out (`httpx.ReadTimeout`) every line kept only its
configured notes. A timeout, or a reply cut off at its budget, is about SIZE, so the router asks once
more in two halves of the lines (one level, no further splitting) and keeps what comes back. A half
that fails again is named; any other failure is not retried. The picks still only ADD to the notes
the configuration found — nothing here can displace them.

The headings are 湖北能源's own (cut from its run: note number, heading, page and the first figured
row), and the stand-in provider answers like `scripts/llm_standin.py`, with no model call: it raises
`httpx.ReadTimeout` for a request of more than `LIMIT` lines and answers a smaller one.
"""
from __future__ import annotations

import json
import pathlib
from decimal import Decimal

import httpx
import pytest

from app.core.models.enums import Basis
from app.core.models.line_item import ExtractedValue, NoteItem, NotesTable, Provenance
from app.schemas.line_items import load_line_item_set
from app.services import note_router

ROOT = pathlib.Path(__file__).resolve().parent
SEED = ROOT.parent / "app" / "sample" / "templates" / "output_csv_hk_line_items.json"
HEADINGS = ROOT / "fixtures" / "b2" / "s6_hubei_note_headings.json"


@pytest.fixture(scope="module")
def shipped():
    return load_line_item_set(json.loads(SEED.read_text(encoding="utf-8")), resolve=True)


@pytest.fixture(scope="module")
def notes():
    out = []
    for t in json.loads(HEADINGS.read_text(encoding="utf-8"))["tables"]:
        table = NotesTable(note_number=t["note"], title=t["title"], page_index=t["page"])
        if t["row"]:
            caption, figure = t["row"]
            row = NoteItem(raw_label=caption, note_number=t["note"])
            row.set_value(ExtractedValue(basis=Basis.CONSOLIDATED, period_label="current",
                                         value=Decimal(figure), value_raw=Decimal(figure),
                                         provenance=Provenance(page_index=t["page"])))
            table.items.append(row)
        out.append(table)
    return out


class StandIn:
    """Times out above `limit` lines; otherwise routes every line asked to the first figured note
    of the filing. Records the size of every request."""

    id = "router-standin"

    def __init__(self, limit, *, fail_half=None, error=None):
        self.limit, self.fail_half, self.error = limit, fail_half, error
        self.sizes: list[int] = []

    def complete_structured(self, *, system, messages, response_schema, **_):
        body = json.loads(messages[-1]["content"])
        lines = body["line_items"]
        self.sizes.append(len(lines))
        if self.error is not None:
            raise self.error
        if len(lines) > self.limit:
            raise httpx.ReadTimeout("The read operation timed out")
        if self.fail_half is not None and len(self.sizes) - 1 == self.fail_half:
            raise httpx.ReadTimeout("The read operation timed out")
        figured = next(n["note"] for n in body["notes"] if n["prints_figures"])
        return response_schema.model_validate(
            {"routes": [{"key": e["key"], "notes": [figured]} for e in lines]}), {
            "model": "router-standin", "input_tokens": 10, "output_tokens": 2}


def test_a_timed_out_request_is_asked_again_in_two_halves_and_both_are_kept(shipped, notes):
    asked = note_router.router_lines(shipped)
    assert len(asked) > 100                         # the whole set: the size that timed out
    provider = StandIn(limit=len(asked) // 2 + 1)
    routed, summary = note_router.route(provider, shipped, notes)
    half = (len(asked) + 1) // 2
    assert provider.sizes == [len(asked), half, len(asked) - half]   # one level, no further split
    assert set(routed) == {i.key for i in asked}
    assert "error" not in summary
    assert summary["first_call_error"].startswith("ReadTimeout")
    assert summary["split"] == {"halves": 2, "answered": 2, "failed": []}
    assert summary["usage"]["input_tokens"] == 20 and summary["picks"] == len(asked)


def test_a_half_that_times_out_again_is_named_and_the_other_half_is_kept(shipped, notes):
    asked = note_router.router_lines(shipped)
    provider = StandIn(limit=len(asked), fail_half=2)      # the first call fails by size anyway
    provider.limit = len(asked) - 1
    routed, summary = note_router.route(provider, shipped, notes)
    half = (len(asked) + 1) // 2
    assert set(routed) == {i.key for i in asked[:half]}
    failed = summary["split"]["failed"]
    assert len(failed) == 1 and failed[0]["half"] == 2
    assert failed[0]["lines"] == len(asked) - half
    assert failed[0]["first_key"] == asked[half].key and failed[0]["error"].startswith("ReadTimeout")


def test_both_halves_failing_is_the_failure_it_was(shipped, notes):
    provider = StandIn(limit=0)
    routed, summary = note_router.route(provider, shipped, notes)
    assert routed == {} and summary["error"].startswith("ReadTimeout")
    assert summary["split"]["answered"] == 0 and len(provider.sizes) == 3


def test_a_failure_that_is_not_about_size_is_not_asked_again(shipped, notes):
    provider = StandIn(limit=10_000, error=RuntimeError("invalid api key"))
    routed, summary = note_router.route(provider, shipped, notes)
    assert routed == {} and summary["error"].startswith("RuntimeError")
    assert len(provider.sizes) == 1 and "split" not in summary


def test_the_halves_still_only_add_to_the_configured_notes(shipped, notes):
    """The merged routes go through `note_sets` like one reply's: a configured note is kept first and
    a routed note the configuration already holds is not added twice."""
    from app.services import line_item_notes as lin

    asked = note_router.router_lines(shipped)
    routed, _ = note_router.route(StandIn(limit=len(asked) // 2 + 1), shipped, notes)
    key = next(k for k, v in routed.items() if v)
    item = next(i for i in asked if i.key == key)
    sets_with = lin.note_sets([item], notes, routed=routed)
    sets_without = lin.note_sets([item], notes)
    kept = sets_without.get(key) or []
    assert (sets_with.get(key) or [])[:len(kept)] == kept
