"""R10M — Admin user management (list/detail/update around the R10 status ops).

Baseline before this file: 421 tests (foundation + VS1..VS9 + R4..R10 + R2...).

NOTE'd contract defaults (API §21 has no users list/detail — added as the
sensible management surface around the specified §21.6 suspend/reactivate):
  GET   /api/v1/admin/users           SUPPORT/OPS/ADMIN  filters status/role/q,
                                                   keyset pagination, audited
  GET   /api/v1/admin/users/:id       SUPPORT/OPS/ADMIN  identity + roles +
                                                   profile refs + counts, audited
  PATCH /api/v1/admin/users/:id       ADMIN only         full_name only; roles/
                                                   email/phone immutable; status
                                                   server-derived (R10 ops)
"""
from __future__ import annotations

import json
import uuid

import django
from django.db import connection
from django.test import Client

django.setup()

from tests.test_refund_service import seed_ops, seed_support, admin_login
from tests.test_vertical_slice_1 import auth_user, post_json, get_json


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def sql(q: str, params: list | None = None):
    with connection.cursor() as cur:
        cur.execute(q, params or [])
        return cur.fetchone()


def last_event_meta(event_type, entity_id):
    with connection.cursor() as cur:
        cur.execute(
            "SELECT metadata FROM edutrust.event_ledger WHERE event_type=%s AND entity_id::text=%s "
            "ORDER BY created_at DESC LIMIT 1", [event_type, str(entity_id)])
        row = cur.fetchone()
    if not row:
        return None
    return json.loads(row[0]) if isinstance(row[0], str) else row[0]


def users_list(client, token, qs=""):
    return get_json(client, f"/api/v1/admin/users{qs}", token)


def user_detail(client, token, uid):
    return get_json(client, f"/api/v1/admin/users/{uid}", token)


def user_update(client, token, uid, body, idem=None):
    from tests.test_vertical_slice_1 import patch_json
    return patch_json(client, f"/api/v1/admin/users/{uid}", body, token)


# ---------------------------------------------------------------------------
# list — auth, shape, filters, pagination, audit
# ---------------------------------------------------------------------------

def test_list_users_basic_shape_and_roles():
    client = Client()
    admin_tok = admin_login(client)
    _, parent_auth = auth_user("PARENT", "um-basic")
    res = users_list(client, admin_tok)
    assert res.status_code == 200, res.content
    body = res.json()
    assert "data" in body and "pagination" in body
    assert body["pagination"]["has_more"] is False or "next_cursor" in body["pagination"]
    mine = [u for u in body["data"] if u["id"] == parent_auth["user_id"]]
    assert mine, "created user not in first page (data volume)"
    u = mine[0]
    for key in ("id", "full_name", "email", "phone_e164", "status", "roles", "created_at"):
        assert key in u, key
    assert u["roles"] == ["PARENT"]
    assert u["status"] in ("PENDING", "ACTIVE")


def test_list_users_auth_matrix():
    client = Client()
    admin_tok = admin_login(client)
    ops_tok = seed_ops(client)
    sup_tok = seed_support(client)
    teacher_client, teacher_auth = auth_user("TEACHER", "um-auth")
    assert users_list(client, admin_tok).status_code == 200
    assert users_list(client, ops_tok).status_code == 200
    assert users_list(client, sup_tok).status_code == 200
    assert users_list(client, teacher_auth["access_token"]).status_code == 403
    assert users_list(client, None).status_code == 401


def test_list_users_filters():
    client = Client()
    admin_tok = admin_login(client)
    teacher_client, teacher_auth = auth_user("TEACHER", "um-filt")
    parent_client, parent_auth = auth_user("PARENT", "um-filt")
    # q filter: unique email fragment
    res = users_list(client, admin_tok, f"?q=um-filt")
    assert res.status_code == 200, res.content
    ids = {u["id"] for u in res.json()["data"]}
    assert teacher_auth["user_id"] in ids and parent_auth["user_id"] in ids
    # role filter
    res = users_list(client, admin_tok, "?q=um-filt&role=TEACHER")
    ids = {u["id"] for u in res.json()["data"]}
    assert teacher_auth["user_id"] in ids and parent_auth["user_id"] not in ids
    # status filter (suspends the teacher via the R10 endpoint first)
    r = post_json(client, f"/api/v1/admin/users/{teacher_auth['user_id']}/suspend", {"reason": "filter test"}, admin_tok)
    assert r.status_code == 200, r.content
    res = users_list(client, admin_tok, "?q=um-filt&status=SUSPENDED")
    ids = {u["id"] for u in res.json()["data"]}
    assert teacher_auth["user_id"] in ids and parent_auth["user_id"] not in ids
    # bad filters -> 400
    assert users_list(client, admin_tok, "?status=NOPE").status_code == 400
    assert users_list(client, admin_tok, "?role=NOPE").status_code == 400


def test_list_users_pagination_keyset():
    client = Client()
    admin_tok = admin_login(client)
    _, a1 = auth_user("PARENT", "um-page1")
    _, a2 = auth_user("PARENT", "um-page2")
    _, a3 = auth_user("PARENT", "um-page3")
    res = users_list(client, admin_tok, "?q=um-page&limit=2")
    body = res.json()
    assert len(body["data"]) == 2
    assert body["pagination"]["has_more"] is True
    assert body["pagination"]["next_cursor"]
    res2 = users_list(client, admin_tok, f"?q=um-page&limit=2&cursor={body['pagination']['next_cursor']}")
    body2 = res2.json()
    ids1 = {u["id"] for u in body["data"]}
    ids2 = {u["id"] for u in body2["data"]}
    assert ids1.isdisjoint(ids2)
    assert {a1["user_id"], a2["user_id"], a3["user_id"]} & (ids1 | ids2)


def test_list_users_reads_audited():
    client = Client()
    admin_tok = admin_login(client)
    _, parent_auth = auth_user("PARENT", "um-audit")
    assert users_list(client, admin_tok, "?q=um-audit").status_code == 200
    # the list has no entity_id — assert via metadata on the most recent
    # READ_USER_LIST ADMIN_ACTION
    with connection.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM edutrust.event_ledger WHERE event_type='ADMIN_ACTION' "
            "AND metadata::text LIKE %s", ["%READ_USER_LIST%"])
        assert cur.fetchone()[0] >= 1


# ---------------------------------------------------------------------------
# detail
# ---------------------------------------------------------------------------

def test_detail_shape_with_profiles_and_counts():
    client = Client()
    admin_tok = admin_login(client)
    parent_client, parent_auth = auth_user("PARENT", "um-det")
    # give the parent some activity: a student (counts stay 0 bookings — shape check only)
    r = post_json(parent_client, "/api/v1/students", {"display_name": "UM Kid"}, parent_auth["access_token"])
    assert r.status_code == 201, r.content
    res = user_detail(client, admin_tok, parent_auth["user_id"])
    assert res.status_code == 200, res.content
    d = res.json()["data"]
    assert d["id"] == parent_auth["user_id"]
    assert d["roles"] == ["PARENT"]
    assert d["parent_profile"] and d["parent_profile"]["id"]
    assert d["teacher_profile"] is None
    for key in ("bookings_count", "sessions_count", "disputes_opened", "disputes_open"):
        assert key in d["counts"], key


def test_detail_auth_and_404():
    client = Client()
    admin_tok = admin_login(client)
    ops_tok = seed_ops(client)
    teacher_client, teacher_auth = auth_user("TEACHER", "um-dauth")
    assert user_detail(client, admin_tok, teacher_auth["user_id"]).status_code == 200
    assert user_detail(client, ops_tok, teacher_auth["user_id"]).status_code == 200
    assert user_detail(client, teacher_auth["access_token"], teacher_auth["user_id"]).status_code == 403
    assert user_detail(client, None, teacher_auth["user_id"]).status_code == 401
    assert user_detail(client, admin_tok, str(uuid.uuid4())).status_code == 404


def test_detail_audited():
    client = Client()
    admin_tok = admin_login(client)
    _, parent_auth = auth_user("PARENT", "um-daud")
    assert user_detail(client, admin_tok, parent_auth["user_id"]).status_code == 200
    meta = last_event_meta("ADMIN_ACTION", parent_auth["user_id"])
    assert meta.get("action") == "READ_USER_DETAIL"


# ---------------------------------------------------------------------------
# PATCH (full_name only) + immutability boundaries
# ---------------------------------------------------------------------------

def test_update_full_name_admin_only():
    client = Client()
    admin_tok = admin_login(client)
    ops_tok = seed_ops(client)
    _, parent_auth = auth_user("PARENT", "um-upd")
    # OPS/SUPPORT cannot mutate (service-level ADMIN check; route shared with GET)
    assert user_update(client, ops_tok, parent_auth["user_id"], {"full_name": "Ops Rename"}).status_code == 403
    res = user_update(client, admin_tok, parent_auth["user_id"], {"full_name": "Renamed By Admin"})
    assert res.status_code == 200, res.content
    u = res.json()["data"]["user"]
    assert u["full_name"] == "Renamed By Admin"
    row = sql("SELECT full_name FROM edutrust.users WHERE id=%s", [parent_auth["user_id"]])
    assert row[0] == "Renamed By Admin"
    meta = last_event_meta("ADMIN_ACTION", parent_auth["user_id"])
    assert meta.get("action") == "USER_UPDATED"
    assert meta.get("before") and meta.get("after") == "Renamed By Admin"


def test_update_validation_and_404():
    client = Client()
    admin_tok = admin_login(client)
    _, parent_auth = auth_user("PARENT", "um-uval")
    assert user_update(client, admin_tok, parent_auth["user_id"], {}).status_code == 400
    assert user_update(client, admin_tok, parent_auth["user_id"], {"full_name": "ab"}).status_code == 400
    assert user_update(client, admin_tok, str(uuid.uuid4()), {"full_name": "Nobody"}).status_code == 404
    # unchanged
    row = sql("SELECT full_name FROM edutrust.users WHERE id=%s", [parent_auth["user_id"]])
    assert row[0] == "PARENT User"


def test_update_role_status_email_immutable():
    client = Client()
    admin_tok = admin_login(client)
    _, parent_auth = auth_user("PARENT", "um-imm")
    res = user_update(client, admin_tok, parent_auth["user_id"],
                      {"full_name": "Still A Parent", "roles": ["ADMIN"], "status": "SUSPENDED",
                       "email": "taken-over@example.com"})
    assert res.status_code == 200, res.content
    u = res.json()["data"]["user"]
    assert u["full_name"] == "Still A Parent"
    assert u["roles"] == ["PARENT"]
    assert u["status"] in ("PENDING", "ACTIVE")
    assert u["email"] != "taken-over@example.com"


# ---------------------------------------------------------------------------
# integration with the R10 status surface
# ---------------------------------------------------------------------------

def test_suspend_integrates_with_list_and_detail():
    client = Client()
    admin_tok = admin_login(client)
    teacher_client, teacher_auth = auth_user("TEACHER", "um-susp")
    r = post_json(client, f"/api/v1/admin/users/{teacher_auth['user_id']}/suspend", {"reason": "integration"}, admin_tok)
    assert r.status_code == 200 and r.json()["data"]["changed"] is True
    res = users_list(client, admin_tok, "?q=um-susp&status=SUSPENDED")
    assert teacher_auth["user_id"] in {u["id"] for u in res.json()["data"]}
    d = user_detail(client, admin_tok, teacher_auth["user_id"]).json()["data"]
    assert d["status"] == "SUSPENDED"
    assert d["teacher_profile"] is not None
    # reactivate round-trip
    r = post_json(client, f"/api/v1/admin/users/{teacher_auth['user_id']}/reactivate", {"reason": "cleared"}, admin_tok)
    assert r.status_code == 200 and r.json()["data"]["changed"] is True
    d = user_detail(client, admin_tok, teacher_auth["user_id"]).json()["data"]
    assert d["status"] == "ACTIVE"
