"""The /languages endpoint, called with no template/ontology, defaults to the seeded config
so it reports a real fully-supported set rather than an all-False collapse (Req 21)."""
from __future__ import annotations


def test_languages_default_reports_supported_set(client):
    body = client.get("/api/v1/languages").json()
    assert body["languages"], "languages list should not be empty"
    # With the default falling back to the seeded template/ontology, English resolves as fully
    # supported instead of the previous all-False collapse; other locales honestly report the
    # specific artifacts they still lack (per the parity gate).
    assert "en" in body["fully_supported"]
    assert all({"locale", "supported", "missing"} <= set(l) for l in body["languages"])
    not_full = [l for l in body["languages"] if not l["supported"]]
    assert all(l["missing"] for l in not_full)   # a real reason, not a blanket false


def test_the_default_call_is_not_taken_over_by_a_stored_template_that_will_not_load(client):
    """A stored template at a higher version than the shipped one, whose definition the schema
    refuses, must not decide (or break) the default answer. It used to: the default took the highest
    version of ANY template and loaded it with no guard, so a test's leftover 'mini' template at
    version 3 turned this call into a 500 for every later test. The default now prefers the template
    the shipped line-item set targets and skips a row that will not load."""
    import uuid

    from app.db.base import SessionLocal, init_db
    from app.db.models import TemplateVersion

    # The 'mini' shape test_no_template_additions stores: loose nodes the schema refuses.
    mini = {"schema_version": 1, "template_key": "mini", "name": "Mini",
            "statements": [{"type": "balance_sheet", "label": "Balance sheet", "sections": [
                {"node_id": "s1", "label": "Current assets", "role": "header", "children": [
                    {"canonical_key": "bs_current_assets__cash", "label": "Cash",
                     "role": "line"}]}]}]}
    init_db()
    key = f"mini-{uuid.uuid4().hex[:8]}"
    with SessionLocal() as s:
        row = TemplateVersion(template_key=key, name="t", version=99, definition=mini)
        s.add(row)
        s.commit()
        row_id = row.id
    try:
        response = client.get("/api/v1/languages")
        assert response.status_code == 200, response.text
        assert "en" in response.json()["fully_supported"]
    finally:
        with SessionLocal() as s:
            s.delete(s.get(TemplateVersion, row_id))
            s.commit()
