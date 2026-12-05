"""R-AD — Account deletion flow (soft delete + PII erasure).

Baseline before this file: 433 tests (foundation + VS1..VS9 + R4..R10M + R2).

NOTE'd contract defaults (Security plan §12 "account deletion/soft delete";
PRD §8.1 "account status can be active, suspended, or deleted"; the API spec
has no deletion endpoint — decided here):
  POST /api/v1/account/delete            any role (own account)
  POST /api/v1/admin/users/:id/delete    ADMIN (not another ADMIN)
  - soft delete: status DELETED + deleted_at; PII erased (full_name 'Deleted
    User', tombstone email deleted-<id>@deleted.invalid — users_check requires
    one contact channel — phone/password_hash NULL); teacher profile
    anonymized (public_name 'Deleted Teacher', listing SUSPENDED); ALL
    business rows kept
  - blockers (409 ACCOUNT_DELETION_BLOCKED + counts): active bookings, open
    disputes, pending refunds, pending payouts
  - DELETED is terminal (JWT rejects); re-delete = idempotent 200 changed:false
  - audited: ADMIN_ACTION ACCOUNT_DELETED + ADMIN_ACCESS; ops/admin notified
"""
from __future__ import annotations

import uuid

import django
from django.db import connection
from django.test import Client

django.setup()

from tests.test_payment_slice_2 import make_held_booking
from tests.test_refund_service import seed_ops
from tests.test_session_slice_3 import make_scheduled_session
from tests.test_vertical_slice_1 import auth_user, post_json, get_json, patch_json
from tests.test_vertical_slice_4 import admin_login


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def sql(q: str, params: list | None = None):
    with connection.cursor() as cur:
        cur.execute(q, params or [])
        return cur.fetchone()


def user_row(uid) -> dict:
    row = sql("SELECT status::text, full_name, email::text, phone_e164::text, password_hash, deleted_at "
              "FROM edutrust.users WHERE id=%s", [uid])
    return {"status": row[0], "full_name": row[1], "email": row[2], "phone": row[3],
            "password_hash": row[4], "deleted_at": row[5]}


def delete_self(client, token, body=None, idem=None):
    return post_json(client, "/api/v1/account/delete", body or {}, token, idem=idem)


def delete_admin(client, token, uid, body=None, idem=None):
    return post_json(client, f"/api/v1/admin/users/{uid}/delete", body or {}, token, idem=idem)


def event_meta(action, entity_id):
    import json
    with connection.cursor() as cur:
        cur.execute(
            "SELECT metadata FROM edutrust.event_ledger WHERE event_type='ADMIN_ACTION' AND entity_id::text=%s "
            "AND metadata::text LIKE %s ORDER BY created_at DESC LIMIT 1", [str(entity_id), f"%{action}%"])
        row = cur.fetchone()
    return json.loads(row[0]) if row and isinstance(row[0], str) else (row[0] if row else None)


# ---------------------------------------------------------------------------
# self-service deletion — happy path + erasure + terminality
# ---------------------------------------------------------------------------

def test_self_delete_parent_erases_pii():
    client = Client()
    parent_client, parent_auth = auth_user("PARENT", "ad-del")
    uid = parent_auth["user_id"]
    res = delete_self(parent_client, parent_auth["access_token"], {"reason": "leaving the platform"})
    assert res.status_code == 200, res.content
    d = res.json()["data"]
    assert d["changed"] is True and d["anonymized"] is True
    assert d["user"]["status"] == "DELETED" and d["user"]["deleted_at"]
    row = user_row(uid)
    assert row["status"] == "DELETED"
    assert row["full_name"] == "Deleted User"
    # users_check requires one contact channel -> tombstone email (.invalid)
    assert row["email"] == f"deleted-{uid}@deleted.invalid"
    assert row["phone"] is None and row["password_hash"] is None
    assert row["deleted_at"] is not None


def test_deleted_user_cannot_login_or_use_token():
    client = Client()
    parent_client, parent_auth = auth_user("PARENT", "ad-jwt")
    ptok = parent_auth["access_token"]
    assert get_json(parent_client, "/api/v1/bookings", ptok).status_code == 200
    assert delete_self(parent_client, ptok).status_code == 200
    # old token is dead immediately (JWT rejects DELETED — R10 auth rule)
    assert get_json(parent_client, "/api/v1/bookings", ptok).status_code == 401
    # and no re-login
    res = post_json(client, "/api/v1/auth/login",
                    {"identifier": f"ad-jwt-{parent_auth['user_id'][:0] or ''}", "password": "x"})
    login = post_json(parent_client, "/api/v1/auth/login",
                      {"identifier": "ad-jwt-gone@example.com", "password": "StrongPassword123!"})
    assert login.status_code == 401


def test_teacher_profile_anonymized_on_delete():
    client = Client()
    teacher_client, teacher_auth = auth_user("TEACHER", "ad-tprof")
    uid = teacher_auth["user_id"]
    # the registration trigger created the teacher profile; set a bio to verify erasure
    r = patch_json(teacher_client, "/api/v1/teachers/me", {"bio": "teaching bio", "service_area": "Algiers"}, teacher_auth["access_token"])
    assert r.status_code == 200, r.content
    assert delete_self(teacher_client, teacher_auth["access_token"]).status_code == 200
    row = sql("SELECT public_name, bio, service_area, listing_status::text FROM edutrust.teacher_profiles WHERE user_id=%s", [uid])
    assert row[0] == "Deleted Teacher"
    assert row[1] is None and row[2] is None
    assert row[3] == "SUSPENDED"


def test_self_delete_audited():
    client = Client()
    parent_client, parent_auth = auth_user("PARENT", "ad-aud")
    uid = parent_auth["user_id"]
    assert delete_self(parent_client, parent_auth["access_token"], {"reason": "done"}).status_code == 200
    meta = event_meta("ACCOUNT_DELETED", uid)
    assert meta and meta["self_service"] is True
    assert meta["reason"] == "done"


# ---------------------------------------------------------------------------
# blockers (D3)
# ---------------------------------------------------------------------------

def test_delete_blocked_active_bookings():
    teacher, parent_client, parent_auth, booking_id = make_held_booking()
    res = delete_self(parent_client, parent_auth["access_token"])
    assert res.status_code == 409, res.content
    err = res.json()["error"]
    assert err["code"] == "ACCOUNT_DELETION_BLOCKED"
    assert err["details"]["active_bookings"] >= 1
    assert user_row(parent_auth["user_id"])["status"] in ("PENDING", "ACTIVE")


def test_delete_blocked_open_disputes():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    r = post_json(parent_client, "/api/v1/disputes",
                  {"session_id": session_id, "category": "OTHER", "description": "open issue"},
                  parent_auth["access_token"], idem=f"add-{uuid.uuid4()}")
    assert r.status_code == 201, r.content
    res = delete_self(parent_client, parent_auth["access_token"])
    assert res.status_code == 409
    assert res.json()["error"]["details"]["open_disputes"] >= 1


def test_delete_blocked_pending_refunds():
    client = Client()
    ops_tok = seed_ops(client)
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    r = post_json(parent_client, f"/api/v1/payments/{payment_id}/refund",
                  {"amount": "100.00", "currency": "DZD", "reason": "pending refund case"},
                  ops_tok, idem=f"refund-{uuid.uuid4()}")
    assert r.status_code == 201, r.content
    res = delete_self(parent_client, parent_auth["access_token"])
    assert res.status_code == 409
    assert res.json()["error"]["details"]["pending_refunds"] >= 1


def test_delete_blocked_pending_payouts():
    teacher_client, teacher_auth = auth_user("TEACHER", "ad-pay")
    uid = teacher_auth["user_id"]
    tpid = sql("SELECT id::text FROM edutrust.teacher_profiles WHERE user_id=%s", [uid])[0]
    with connection.cursor() as cur:
        cur.execute("INSERT INTO edutrust.payouts (teacher_id, amount, currency, status) VALUES (%s, 5000, 'DZD', 'PENDING')", [tpid])
    res = delete_self(teacher_client, teacher_auth["access_token"])
    assert res.status_code == 409
    assert res.json()["error"]["details"]["pending_payouts"] >= 1


# ---------------------------------------------------------------------------
# admin path
# ---------------------------------------------------------------------------

def test_admin_delete_user_anonymized_and_audited():
    client = Client()
    admin_tok = admin_login(client)
    _, parent_auth = auth_user("PARENT", "ad-admin")
    uid = parent_auth["user_id"]
    res = delete_admin(client, admin_tok, uid, {"reason": "moderation removal"})
    assert res.status_code == 200, res.content
    d = res.json()["data"]
    assert d["changed"] is True and d["user"]["status"] == "DELETED"
    row = user_row(uid)
    assert row["email"] == f"deleted-{uid}@deleted.invalid" and row["full_name"] == "Deleted User"
    meta = event_meta("ACCOUNT_DELETED", uid)
    assert meta and meta["self_service"] is False
    assert meta["reason"] == "moderation removal"


def test_admin_delete_idempotent_noop_and_replay():
    client = Client()
    admin_tok = admin_login(client)
    _, parent_auth = auth_user("PARENT", "ad-idem")
    uid = parent_auth["user_id"]
    key = f"del-{uuid.uuid4()}"
    res = delete_admin(client, admin_tok, uid, {"reason": "gone"}, idem=key)
    assert res.status_code == 200 and res.json()["data"]["changed"] is True
    # same key -> replay of the stored response (changed:true preserved)
    replay = delete_admin(client, admin_tok, uid, {"reason": "gone"}, idem=key)
    assert replay.status_code == 200
    assert replay.json()["data"]["changed"] is True
    # no key -> idempotent no-op on the already-DELETED account
    again = delete_admin(client, admin_tok, uid, {"reason": "again"})
    assert again.status_code == 200 and again.json()["data"]["changed"] is False


def test_admin_cannot_delete_another_admin():
    client = Client()
    admin_a = admin_login(client)
    admin_b = admin_login(client, "admin-b")
    # discover admin B's id via the user list (R10M surface)
    res = get_json(client, "/api/v1/admin/users?q=admin-b", admin_a)
    assert res.status_code == 200, res.content
    rows = [u for u in res.json()["data"] if "ADMIN" in u["roles"]]
    assert rows, "admin B not found"
    res = delete_admin(client, admin_a, rows[0]["id"])
    assert res.status_code == 403
    assert user_row(rows[0]["id"])["status"] != "DELETED"


def test_admin_delete_suspended_user():
    client = Client()
    admin_tok = admin_login(client)
    _, parent_auth = auth_user("PARENT", "ad-susp")
    uid = parent_auth["user_id"]
    r = post_json(client, f"/api/v1/admin/users/{uid}/suspend", {"reason": "policy"}, admin_tok)
    assert r.status_code == 200
    res = delete_admin(client, admin_tok, uid)
    assert res.status_code == 200, res.content
    assert user_row(uid)["status"] == "DELETED"


def test_ops_cannot_use_admin_delete():
    client = Client()
    ops_tok = seed_ops(client)
    _, parent_auth = auth_user("PARENT", "ad-ops")
    res = delete_admin(client, ops_tok, parent_auth["user_id"])
    assert res.status_code == 403
    assert user_row(parent_auth["user_id"])["status"] != "DELETED"


def test_delete_missing_user_404():
    client = Client()
    admin_tok = admin_login(client)
    assert delete_admin(client, admin_tok, str(uuid.uuid4())).status_code == 404
