"""Frontend Flow Audit F1 — public taxonomy endpoint.

  GET /api/v1/taxonomy   Public (no auth)

The search flow's filters (teachers/search?subject_id&academic_level_id)
and the teacher subject form need subject/level UUIDs; no route listed the
taxonomy before (audit finding F1). This endpoint is read-only,
unauthenticated, and emits no events.
"""
import django  # noqa: F401
from django.test import Client

from tests.test_vertical_slice_1 import post_json  # noqa: F401  (fixture parity)


def test_taxonomy_public_shape():
    res = Client().get("/api/v1/taxonomy")
    assert res.status_code == 200, res.content
    data = res.json()["data"]
    assert set(data) == {"subjects", "academic_levels"}
    assert len(data["subjects"]) >= 1 and len(data["academic_levels"]) >= 1
    for row in data["subjects"] + data["academic_levels"]:
        assert set(row) == {"id", "code", "name"}
        assert row["id"] and row["code"]


def test_taxonomy_lists_only_active_rows():
    from uuid import uuid4
    from django.db import connection
    code = f"ZZ_TEST_{uuid4().hex[:8]}"
    try:
        with connection.cursor() as cur:
            cur.execute(
                "INSERT INTO edutrust.subjects (id, code, name_ar, name_fr, name_en, is_active) "
                "VALUES (gen_random_uuid(),%s,'غير','Inactive','Inactive',false)", [code])
        res = Client().get("/api/v1/taxonomy")
        data = res.json()["data"]
        assert all(s["code"] != code for s in data["subjects"])
    finally:
        # plain-function tests run in autocommit — clean up our row
        with connection.cursor() as cur:
            cur.execute("DELETE FROM edutrust.subjects WHERE code=%s", [code])
    # legacy cleanup for the fixed-code row a pre-fix run may have left behind
    with connection.cursor() as cur:
        cur.execute("DELETE FROM edutrust.subjects WHERE code='ZZ_TEST_INACTIVE'")
