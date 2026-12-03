"""Publish the HKFRS rulebook as a line-item set, the way a configurator would.

``hkfrs_hk_china_v1`` is seeded TEMPLATE-ONLY (``app/sample/reference.py``): no set targets it until
somebody publishes one. A test that needs a set on that template must publish it itself. Relying on
an earlier test having done so makes the test pass or fail by the order the suite runs in, because
the test database lives for the whole session.

The content is the repo's ``hkfrs_hk_china_ontology.json``, projected by
``services.ontology_projection`` and sent through the ``/line-items`` publish gate, exactly as
``test_open_items._hkfrs_pins`` and ``test_coverage_contract._hkfrs_pins`` do. ``section_defaults``
is filtered to the fields the line-item schema declares (the stray-key gate refuses the rest).
"""
from __future__ import annotations

import json
import pathlib

_SAMPLES = pathlib.Path(__file__).resolve().parent.parent / "app" / "sample" / "templates"


def publish_hkfrs_set(client) -> tuple[dict, dict]:
    """Publish the set and return ``(set, template)`` as the API serves them."""
    from app.schemas.line_items import SectionDefaults
    from app.schemas.loader import load_ontology
    from app.services.ontology_projection import build_definitions
    from app.services.working_view import _jsonable

    raw = json.loads((_SAMPLES / "hkfrs_hk_china_ontology.json").read_text(encoding="utf-8"))
    ont = load_ontology(raw, resolve=True)
    items, _census = build_definitions(list(ont.mappings), [])
    declared = set(SectionDefaults.model_fields)
    definition = {
        "line_items_key": "hkfrs_hk_china",
        "target_template_key": ont.target_template_key,
        "section_defaults": {name: {k: v for k, v in _jsonable(sec).items() if k in declared}
                             for name, sec in (raw.get("section_defaults") or {}).items()},
        "locale": ont.locale,
        "supported_locales": list(ont.supported_locales),
        "number_format_by_locale": _jsonable(ont.number_format_by_locale),
        "residual_framework": _jsonable(ont.residual_framework),
        "normalisation": _jsonable(ont.normalisation),
        "binding": _jsonable(ont.binding),
        "global_rules": _jsonable(ont.global_rules),
        "scope_selection": _jsonable(ont.scope_selection),
        "decomposition_rules": _jsonable(ont.decomposition_rules),
        "netting_rules": _jsonable(ont.netting_rules),
        "worked_examples": _jsonable(ont.worked_examples),
        "validation": _jsonable(ont.validation),
        "items": items,
    }
    r = client.post("/api/v1/line-items", json={"definition": definition},
                    headers={"X-Role": "admin"})
    assert r.status_code == 201, r.text
    cfg = r.json()
    tpl = next(t for t in client.get("/api/v1/templates").json()
               if t["template_key"] == cfg["target_template_key"] and t["is_latest"])
    return cfg, tpl
