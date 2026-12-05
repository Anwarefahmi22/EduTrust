"""R10 (VS10 plan candidate) — User status admin (API Architecture 21.6).

  POST /api/v1/admin/users/:id/suspend     ADMIN
  POST /api/v1/admin/users/:id/reactivate  ADMIN

Recorded decisions (2026-08 session instruction — most sensible defaults):
- JWTAuthentication rejects SUSPENDED/DELETED users on every authenticated
  request => suspension is immediate for existing sessions; sessions are not
  auto-revoked, so reactivation restores access without re-login.
- suspend: ACTIVE|PENDING -> SUSPENDED; reactivate: SUSPENDED -> ACTIVE;
  re-applying current state = idempotent no-op (200 changed=false);
  other transitions (incl. DELETED) = 409.
- Optional reason recorded in the ADMIN_ACTION metadata.
- Audited: ADMIN_ACTION (USER_SUSPENDED / USER_REACTIVATED) + ADMIN_ACCESS.
"""
import uuid

import django  # noqa: F401
from django.db import connection
from django.test import Client

from tests.test_refund_service import seed_ops, seed_support, admin_login
from tests.test_vertical_slice_1 import auth_user, post_json, get_json

def sql(q: str, params: list | None = None):
    with connection.cursor() as cur:
        cur.execute(q, params or [])
        return cur.fetchone()


def user_id_by_email_prefix(prefix: str) -> str:
    # newest match = the user this test just created (reruns leave older
    # users with the same prefix in the shared cluster)
    return sql("SELECT id::text FROM edutrust.users WHERE email LIKE %s ORDER BY created_at DESC LIMIT 1",
               [f"{prefix}-%"])[0]


def user_status(uid: str) -> str:
    return sql("SELECT status::text FROM edutrust.users WHERE id=%s", [uid])[0]


def audit_count(action: str) -> int:
    return sql(
        "SELECT count(*)::int FROM edutrust.event_ledger "
        "WHERE event_type='ADMIN_ACTION' AND metadata->>'action'=%s", [action]
    )[0]


def security_count() -> int:
    return sql(
        "SELECT count(*)::int FROM edutrust.security_events "
        "WHERE event_type='ADMIN_ACCESS' AND metadata->>'entity'='user_status'"
    )[0]


def seed_admin_only(client: Client) -> str:
    return admin_login(client)


def suspend(client: Client, tok: str, uid: str, reason: str | None = None):
    body = {"reason": reason} if reason else {}
    return post_json(client, f"/api/v1/admin/users/{uid}/suspend", body, tok)


def reactivate(client: Client, tok: str, uid: str, reason: str | None = None):
    body = {"reason": reason} if reason else {}
    return post_json(client, f"/api/v1/admin/users/{uid}/reactivate", body, tok)


# ---------------------------------------------------------------------------
# suspend -> immediate effect on existing session + login blocked
# ---------------------------------------------------------------------------

def test_suspend_blocks_existing_session_and_login():
    client = Client()
    admin_tok = seed_admin_only(client)
    parent_client, parent_auth = auth_user("PARENT", "r10")
    ptok = parent_auth["access_token"]
    uid = user_id_by_email_prefix("r10")
    # baseline: the session works
    assert get_json(parent_client, "/api/v1/bookings", ptok).status_code == 200
    before_audit = audit_count("USER_SUSPENDED")
    before_sec = security_count()
    res = suspend(client, admin_tok, uid, reason="R10 test suspension")
    assert res.status_code == 200, res.content
    assert res.json()["data"] == {"user": {"id": uid, "status": "SUSPENDED"}, "changed": True}
    assert user_status(uid) == "SUSPENDED"
    assert audit_count("USER_SUSPENDED") == before_audit + 1
    assert security_count() == before_sec + 1
    # existing session is now rejected with USER_SUSPENDED
    blocked = get_json(parent_client, "/api/v1/bookings", ptok)
    assert blocked.status_code == 401
    assert blocked.json()["error"]["code"] == "USER_SUSPENDED"
    # login is blocked too (login requires status ACTIVE)
    email = sql("SELECT email FROM edutrust.users WHERE id=%s", [uid])[0]
    login = post_json(client, "/api/v1/auth/login", {"identifier": email, "password": "StrongPassword123!"})
    assert login.status_code == 401


def test_reactivate_restores_access_without_relogin():
    client = Client()
    admin_tok = seed_admin_only(client)
    parent_client, parent_auth = auth_user("PARENT", "r10re")
    ptok = parent_auth["access_token"]
    uid = user_id_by_email_prefix("r10re")
    assert suspend(client, admin_tok, uid).status_code == 200
    assert get_json(parent_client, "/api/v1/bookings", ptok).status_code == 401
    before_audit = audit_count("USER_REACTIVATED")
    res = reactivate(client, admin_tok, uid, reason="R10 test reactivation")
    assert res.status_code == 200, res.content
    assert res.json()["data"] == {"user": {"id": uid, "status": "ACTIVE"}, "changed": True}
    assert user_status(uid) == "ACTIVE"
    assert audit_count("USER_REACTIVATED") == before_audit + 1
    # the SAME session works again — no re-login needed
    assert get_json(parent_client, "/api/v1/bookings", ptok).status_code == 200


# ---------------------------------------------------------------------------
# role matrix + idempotency + invalid transitions + audit reason
# ---------------------------------------------------------------------------

def test_role_matrix_unknown_and_invalid_transitions():
    client = Client()
    admin_tok = seed_admin_only(client)
    parent_client, parent_auth = auth_user("PARENT", "r10role")
    teacher_client, teacher_auth = auth_user("TEACHER", "r10rolet")
    ops_tok = seed_ops(client)
    support_tok = seed_support(client)
    uid = user_id_by_email_prefix("r10role")
    # PARENT/TEACHER/OPS/SUPPORT: 403 (ADMIN only)
    for tok in (parent_auth["access_token"], teacher_auth["access_token"], ops_tok, support_tok):
        res = suspend(client, tok, uid)
        assert res.status_code == 403, (tok[:12], res.status_code)
    # unknown user: 404
    res = suspend(client, admin_tok, str(uuid.uuid4()))
    assert res.status_code == 404 and res.json()["error"]["code"] == "RESOURCE_NOT_FOUND"
    # suspend -> idempotent no-op (user is SUSPENDED after this block)
    assert suspend(client, admin_tok, uid).status_code == 200
    assert suspend(client, admin_tok, uid).json()["data"]["changed"] is False
    # reactivate: real transition SUSPENDED -> ACTIVE
    assert reactivate(client, admin_tok, uid).json()["data"]["changed"] is True
    # reactivate an ACTIVE user: idempotent no-op
    res = reactivate(client, admin_tok, uid)
    assert res.status_code == 200 and res.json()["data"]["changed"] is False
    # reactivate a PENDING user: invalid transition (409)
    pending_uid = sql(
        "INSERT INTO edutrust.users (full_name, email, password_hash, status) "
        "VALUES ('R10 Pending', %s, 'x', 'PENDING') RETURNING id::text", [f"r10pending-{uuid.uuid4()}@example.com"]
    )[0]
    res = reactivate(client, admin_tok, pending_uid)
    assert res.status_code == 409 and res.json()["error"]["code"] == "CONFLICT"
    # but suspending a PENDING user is allowed
    assert suspend(client, admin_tok, pending_uid).json()["data"]["user"]["status"] == "SUSPENDED"
    # and a SUSPENDED PENDING-origin user reactivates back to ACTIVE
    assert reactivate(client, admin_tok, pending_uid).json()["data"]["user"]["status"] == "ACTIVE"


def test_suspend_reason_recorded_in_audit():
    client = Client()
    admin_tok = seed_admin_only(client)
    _, pa = auth_user("PARENT", "r10reason")
    uid = user_id_by_email_prefix("r10reason")
    res = suspend(client, admin_tok, uid, reason="abuse report #42")
    assert res.status_code == 200
    row = sql(
        "SELECT metadata->>'reason' FROM edutrust.event_ledger "
        "WHERE event_type='ADMIN_ACTION' AND metadata->>'action'='USER_SUSPENDED' AND entity_id=%s", [uid]
    )
    assert row[0] == "abuse report #42"
