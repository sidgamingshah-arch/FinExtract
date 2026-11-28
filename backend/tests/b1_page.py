"""Read one real page from a word fixture (tests/fixtures/b1/*.json) the way `pdf_extract` reads it:
the shipped rulebook's reading rules and vocabulary, the page's statement, entity and title."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from app.core.models.geometry import BBox
from app.services.row_reconstruct import Word, build_line_items, in_force_rules

FIXTURES = Path(__file__).parent / "fixtures" / "b1"


@lru_cache(maxsize=1)
def _captions() -> frozenset[str]:
    from app.services.mapping import normalize_label

    root = Path(__file__).resolve().parents[1] / "app" / "sample" / "templates"
    items = json.loads((root / "output_csv_hk_line_items.json").read_text())["items"]
    out = set()
    for it in items:
        out.add(normalize_label(it.get("label") or ""))
        for a in it.get("aliases") or []:
            out.add(normalize_label(a if isinstance(a, str) else (a.get("text") or "")))
    out.discard("")
    return frozenset(out)


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())


def words(name: str) -> list[Word]:
    return [Word(text=t, bbox=BBox(x0=a, y0=b, x1=c, y1=d)) for t, a, b, c, d in fixture(name)["words"]]


def read(name: str, **over):
    fx = fixture(name)
    scope, norm = in_force_rules()
    logs: list[str] = []
    kwargs = dict(page_index=0, document_id="fixture", source_kind="native",
                  statement=fx.get("statement"), log=logs.append, scope=scope, normalisation=norm,
                  page_scope=fx.get("scope"), page_title=fx.get("page_title") if fx.get("on_face") else None,
                  on_face=bool(fx.get("on_face")), known_captions=_captions(), page_fold=None)
    kwargs.update(over)
    items, _ = build_line_items(words(name), **kwargs)
    return items, logs


def rows(items) -> list[tuple[str, str | None, list[str]]]:
    return [(it.source_label, it.section_hint, [str(v.value) for v in (it.values or {}).values()])
            for it in items]


def row(items, caption: str):
    hits = [r for r in rows(items) if r[0] == caption]
    assert hits, f"no row captioned {caption!r}; captions: {[r[0] for r in rows(items)]}"
    return hits[0]
