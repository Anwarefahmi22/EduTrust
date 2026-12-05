"""R15 job 8 (of 8, Planning §11) — Cleanup job.

  POST /api/v1/internal/jobs/cleanup   OPS/ADMIN

Planning §11: 'Cleanup job | Expire idempotency keys / sessions per policy |
Preserve audit/ledger history'.

Recorded decisions (2026-08 session instruction — most sensible defaults):
manual OPS/ADMIN trigger (no scheduler in DEV; recurring is R21); the
retention policy is the schema's own `expires_at` (idempotency keys: NOT
NULL, default now()+24h; auth sessions: refresh-token TTL) — rows past
`expires_at` are DELETEd (the v1.3 lifecycle trigger allows retention-only
updates on terminal rows and does not guard DELETE; no FK references either
table); ONLY api_idempotency_keys + auth_sessions are touched (event_ledger,
security_events and the ledger tables are never modified). The stuck
PROCESSING lock ('locked_until never set') is fixed in two layers:
_idempotency_begin reclaims an expired PROCESSING/FAILED row on next use of
the key (delete + fresh insert under the row lock), and this job deletes
expired rows of every status (counting the stuck PROCESSING subset).
"""
import hashlib
import json
import uuid

import django  # noqa: F401
from django.contrib.auth.hashers import make_password
from django.db import connection
from django.test import Client

from tests.test_session_slice_3 import create_completed_session, report_payload
from tests.test_refund_service import seed_ops, seed_support, admin_login
from tests.test_vertical_slice_1 import post_json

JOB_PATH = "/api/v1/internal/jobs/cleanup"


def sql(q: str, params: list | None = None):
    with connection.cursor() as cur:
        cur.execute(q, params or [])
        return cur.fetchone()


def sqlx(q: str, params: list | None = None) -> None:
    with connection.cursor() as cur:
        cur.execute(q, params or [])


def audit_count() -> int:
    return sql(
        "SELECT count(*)::int FROM edutrust.event_ledger "
        "WHERE event_type='ADMIN_ACTION' AND metadata->>'action'='RUN_CLEANUP_JOB'"
    )[0]


def security_count() -> int:
    return sql(
        "SELECT count(*)::int FROM edutrust.security_events "
        "WHERE event_type='ADMIN_ACCESS' AND metadata->>'entity'='jobs_cleanup'"
    )[0]


def completed_session_with_report():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = create_completed_session()
    ttok = teacher["teacher_auth"]["access_token"]
    res = post_json(teacher["teacher_client"], f"/api/v1/sessions/{session_id}/report", report_payload(), ttok)
    assert res.status_code == 201, res.content
    return teacher, parent_client, parent_auth, booking_id, payment_id, session_id


def run_job(tok: str) -> dict:
    res = post_json(Client(), JOB_PATH, {}, tok)
    assert res.status_code == 200, res.content
    return res.json()["data"]


def seed_ops_user(client) -> tuple[str, str]:
    """Like tests.test_refund_service.seed_ops but keeps the user id."""
    ops_id = str(uuid.uuid4())
    email = f"ops-vs8-{uuid.uuid4()}@example.com"
    sqlx("INSERT INTO edutrust.users (id, full_name, email, password_hash) VALUES (%s,'OPS User',%s,%s)",
         [ops_id, email, make_password("StrongPassword123!")])
    sqlx("INSERT INTO edutrust.user_roles (user_id, role) VALUES (%s,'OPS')", [ops_id])
    login = post_json(client, "/api/v1/auth/login", {"identifier": email, "password": "StrongPassword123!"})
    assert login.status_code == 200, login.content
    return ops_id, login.json()["data"]["access_token"]


def seed_idem_key(ops_id: str, status: str, expired: bool, key: str | None = None,
                  request_hash: str | None = None, scope: str = "refund_create",
                  path: str = "/api/v1/payments/00000000-0000-0000-0000-000000000000/refund") -> str:
    key = key or f"cleanup-test-{uuid.uuid4()}"
    request_hash = request_hash or hashlib.sha256(key.encode()).hexdigest()
    # The table has CHECK (expires_at > created_at), so an already-expired row
    # must be created with a backdated created_at.
    if expired:
        created_sql, expires_sql = "now() - interval '2 hours'", "now() - interval '1 hour'"
    else:
        created_sql, expires_sql = "now()", "now() + interval '1 hour'"
    # The v1.3 lifecycle trigger forces INSERT status='PROCESSING'; terminal
    # states are reached by the legal PROCESSING -> COMPLETED/FAILED
    # transition (which also requires response_status).
    row = sql(
        f"""
        INSERT INTO edutrust.api_idempotency_keys
          (scope, idempotency_key, actor_user_id, actor_key, request_method, request_path, request_hash,
           created_at, expires_at)
        VALUES (%s, %s, %s, %s, 'POST', %s, %s, {created_sql}, {expires_sql})
        RETURNING id::text
        """,
        [scope, key, ops_id, f"user:{ops_id}", path, request_hash],
    )
    if status in ("COMPLETED", "FAILED"):
        sqlx(
            "UPDATE edutrust.api_idempotency_keys SET status=%s, response_status=%s, response_body='{}'::jsonb WHERE id=%s",
            [status, 201 if status == "COMPLETED" else 400, row[0]],
        )
    return row[0]


def seed_auth_session(user_id: str, expired: bool, revoked: bool = False) -> str:
    if expired:
        created_sql, expires_sql = "now() - interval '2 hours'", "now() - interval '1 hour'"
    else:
        created_sql, expires_sql = "now()", "now() + interval '1 hour'"
    revoked_sql = "now()" if revoked else "NULL"
    row = sql(
        f"""
        INSERT INTO edutrust.auth_sessions (user_id, refresh_token_hash, created_at, expires_at, revoked_at)
        VALUES (%s, %s, {created_sql}, {expires_sql}, {revoked_sql})
        RETURNING id::text
        """,
        [user_id, f"cleanup-test-hash-{uuid.uuid4()}"],
    )
    return row[0]


def test_expired_rows_deleted_unexpired_kept_audit_ledger_preserved():
    ops_id, ops_tok = seed_ops_user(Client())
    # Idempotency keys: one of each expired status + one live row.
    k_completed = seed_idem_key(ops_id, "COMPLETED", expired=True)
    k_failed = seed_idem_key(ops_id, "FAILED", expired=True)
    k_stuck = seed_idem_key(ops_id, "PROCESSING", expired=True)
    k_live = seed_idem_key(ops_id, "COMPLETED", expired=False)
    # Auth sessions: expired, revoked+expired, live.
    s_expired = seed_auth_session(ops_id, expired=True)
    s_revoked_expired = seed_auth_session(ops_id, expired=True, revoked=True)
    s_live = seed_auth_session(ops_id, expired=False)
    ev_base = sql("SELECT count(*)::int FROM edutrust.event_ledger")[0]
    lt_base = sql("SELECT count(*)::int FROM edutrust.ledger_transactions")[0]
    se_base = sql("SELECT count(*)::int FROM edutrust.security_events")[0]

    d = run_job(ops_tok)
    assert d["idempotency_keys_expired"] >= 3, d
    assert d["idempotency_keys_by_status"].get("COMPLETED", 0) >= 1, d
    assert d["idempotency_keys_by_status"].get("FAILED", 0) >= 1, d
    assert d["stuck_processing_reclaimed"] >= 1, d
    assert d["auth_sessions_expired"] >= 2, d
    assert d["auth_sessions_revoked_expired"] >= 1, d
    # Our expired rows are gone; the live rows survive.
    for kid in (k_completed, k_failed, k_stuck):
        assert sql("SELECT count(*)::int FROM edutrust.api_idempotency_keys WHERE id=%s", [kid])[0] == 0
    assert sql("SELECT count(*)::int FROM edutrust.api_idempotency_keys WHERE id=%s", [k_live])[0] == 1
    for sid in (s_expired, s_revoked_expired):
        assert sql("SELECT count(*)::int FROM edutrust.auth_sessions WHERE id=%s", [sid])[0] == 0
    assert sql("SELECT count(*)::int FROM edutrust.auth_sessions WHERE id=%s", [s_live])[0] == 1
    # Audit/ledger history preserved: the ledger is untouched; the event
    # ledger grew only by this run's own audit event.
    assert sql("SELECT count(*)::int FROM edutrust.ledger_transactions")[0] == lt_base
    assert sql("SELECT count(*)::int FROM edutrust.event_ledger")[0] == ev_base + 1
    assert sql("SELECT count(*)::int FROM edutrust.security_events")[0] == se_base + 1
    # Idempotent: a second run deletes nothing.
    d2 = run_job(ops_tok)
    assert d2["idempotency_keys_expired"] == 0 and d2["auth_sessions_expired"] == 0, d2


def _refund_request_hash(payment_id: str, amount: str, reason: str) -> str:
    canonical = {"payment_id": str(payment_id), "amount": amount, "currency": "DZD",
                 "reason": reason, "dispute_id": None}
    return hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()


def test_stuck_processing_key_reclaimed_on_next_use():
    _, pc, pa, b, pay, s = completed_session_with_report()
    ops_id, ops_tok = seed_ops_user(Client())
    reason = "Cleanup-job stuck-lock test"
    key = f"stuck-lock-{uuid.uuid4()}"
    request_hash = _refund_request_hash(pay, "500.00", reason)
    # A PROCESSING row past its retention window: the original attempt
    # never completed (crash / lost response).
    stuck_id = seed_idem_key(ops_id, "PROCESSING", expired=True, key=key,
                             request_hash=request_hash,
                             path=f"/api/v1/payments/{pay}/refund")
    res = post_json(Client(), f"/api/v1/payments/{pay}/refund",
                    {"amount": "500.00", "currency": "DZD", "reason": reason},
                    ops_tok, idem=key)
    # Reclaimed: the request executes (201) instead of 409 PROCESSING.
    assert res.status_code == 201, res.content
    refund_id = res.json()["data"]["refund"]["refund_id"]
    row = sql("SELECT id::text, status::text, expires_at > now() FROM edutrust.api_idempotency_keys "
              "WHERE scope='refund_create' AND idempotency_key=%s", [key])
    assert row[0] != stuck_id and row[1] == "COMPLETED" and row[2] is True
    # The fresh row replays correctly (no duplicate refund created).
    replay = post_json(Client(), f"/api/v1/payments/{pay}/refund",
                       {"amount": "500.00", "currency": "DZD", "reason": reason},
                       ops_tok, idem=key)
    assert replay.status_code == 201, replay.content
    assert replay.json()["data"]["refund"]["refund_id"] == refund_id
    assert sql("SELECT count(*)::int FROM edutrust.refunds WHERE payment_id=%s", [pay])[0] == 1


def test_unexpired_processing_key_still_blocks():
    _, pc, pa, b, pay, s = completed_session_with_report()
    ops_id, ops_tok = seed_ops_user(Client())
    reason = "Cleanup-job live-lock test"
    key = f"live-lock-{uuid.uuid4()}"
    request_hash = _refund_request_hash(pay, "500.00", reason)
    seed_idem_key(ops_id, "PROCESSING", expired=False, key=key,
                  request_hash=request_hash,
                  path=f"/api/v1/payments/{pay}/refund")
    res = post_json(Client(), f"/api/v1/payments/{pay}/refund",
                    {"amount": "500.00", "currency": "DZD", "reason": reason},
                    ops_tok, idem=key)
    assert res.status_code == 409, res.content
    assert res.json()["error"]["code"] == "IDEMPOTENCY_REQUEST_PROCESSING", res.content
    assert sql("SELECT count(*)::int FROM edutrust.refunds WHERE payment_id=%s", [pay])[0] == 0


def test_role_matrix_and_audit():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = completed_session_with_report()
    ptok = parent_auth["access_token"]
    ttok = teacher["teacher_auth"]["access_token"]
    a_base, s_base = audit_count(), security_count()
    assert post_json(parent_client, JOB_PATH, {}, ptok).status_code == 403
    assert post_json(teacher["teacher_client"], JOB_PATH, {}, ttok).status_code == 403
    assert post_json(Client(), JOB_PATH, {}, seed_support(Client())).status_code == 403
    for tok in (seed_ops(Client()), admin_login(Client())):
        run_job(tok)
    assert audit_count() == a_base + 2
    assert security_count() == s_base + 2
