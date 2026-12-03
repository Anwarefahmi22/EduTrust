"""R15 job 1 (of 8, Planning §11) — Hold expiry job trigger.

  POST /api/v1/internal/jobs/expire-held-bookings   OPS/ADMIN

Planning §11: 'Hold expiry job | Expire stale booking holds | Idempotent;
lock booking/slot' and 'All jobs must be idempotent and safe to retry.'

Recorded decisions (2026-08 session instruction — most sensible defaults):
manual OPS/ADMIN trigger (no scheduler in DEV; recurring execution is R21);
audited (ADMIN_ACTION EXPIRE_HELD_BOOKINGS + ADMIN_ACCESS); only HELD
bookings past hold_expires_at are touched (PAYMENT_PENDING belongs to the
separate payment-timeout job).
"""
import uuid

import django  # noqa: F401
from django.db import connection
from django.test import Client

from tests.test_payment_slice_2 import make_held_booking
from tests.test_refund_service import seed_ops, seed_support, admin_login
from tests.test_vertical_slice_1 import auth_user, post_json

JOB_PATH = "/api/v1/internal/jobs/expire-held-bookings"


def sql(q: str, params: list | None = None):
    with connection.cursor() as cur:
        cur.execute(q, params or [])
        return cur.fetchone()


def sqlx(q: str, params: list | None = None) -> None:
    with connection.cursor() as cur:
        cur.execute(q, params or [])


def booking_status(booking_id: str) -> str:
    return sql("SELECT status::text FROM edutrust.bookings WHERE id=%s", [booking_id])[0]


def slot_row(booking_id: str):
    return sql(
        "SELECT s.status::text, s.held_until, s.held_by_parent_id FROM edutrust.availability_slots s "
        "JOIN edutrust.bookings b ON b.availability_slot_id=s.id WHERE b.id=%s", [booking_id]
    )


def audit_count() -> int:
    return sql(
        "SELECT count(*)::int FROM edutrust.event_ledger "
        "WHERE event_type='ADMIN_ACTION' AND metadata->>'action'='EXPIRE_HELD_BOOKINGS'"
    )[0]


def security_count() -> int:
    return sql(
        "SELECT count(*)::int FROM edutrust.security_events "
        "WHERE event_type='ADMIN_ACCESS' AND metadata->>'entity'='jobs_hold_expiry'"
    )[0]


def run_job(tok: str) -> tuple[int, dict]:
    res = post_json(Client(), JOB_PATH, {}, tok)
    return res.status_code, res.json()


def seed_roles() -> dict:
    client = Client()
    parent_client, parent_auth = auth_user("PARENT", "r15j")
    teacher_client, teacher_auth = auth_user("TEACHER", "r15jt")
    return {
        "parent_tok": parent_auth["access_token"],
        "teacher_tok": teacher_auth["access_token"],
        "support_tok": seed_support(client),
        "ops_tok": seed_ops(client),
        "admin_tok": admin_login(client),
    }


def make_stale_hold() -> str:
    """Held booking whose hold has been forced into the past (test shortcut
    for BOOKING_HOLD_DURATION_SECONDS)."""
    _, _, _, booking_id = make_held_booking()
    sqlx("UPDATE edutrust.bookings SET hold_expires_at = now() - interval '1 second' WHERE id=%s", [booking_id])
    return booking_id


# ---------------------------------------------------------------------------
# core behavior: expire stale holds + release slots; idempotent
# ---------------------------------------------------------------------------

def test_hold_expiry_expires_stale_holds_and_releases_slots():
    roles = seed_roles()
    ops_tok = roles["ops_tok"]
    booking_id = make_stale_hold()
    assert booking_status(booking_id) == "HELD"
    code, body = run_job(ops_tok)
    assert code == 200, body
    summary = body["data"]
    assert booking_id in summary["ids"]
    assert booking_status(booking_id) == "EXPIRED"
    s = slot_row(booking_id)
    assert s[0] == "AVAILABLE" and s[1] is None and s[2] is None
    # idempotent: a second run does not touch the already-EXPIRED booking
    code, body = run_job(ops_tok)
    assert code == 200, body
    assert booking_id not in body["data"]["ids"]
    assert booking_status(booking_id) == "EXPIRED"


def test_hold_expiry_ignores_future_holds_and_other_states():
    roles = seed_roles()
    ops_tok = roles["ops_tok"]
    # fresh HELD (hold_expires_at in the future — default hold duration)
    _, _, _, fresh_id = make_held_booking()
    # PAYMENT_PENDING: hold + initiated payment (never confirmed)
    from tests.test_payment_slice_2 import initiate
    _, pc2, pa2, pending_id = make_held_booking()
    initiate(pc2, pa2["access_token"], pending_id)
    code, body = run_job(ops_tok)
    assert code == 200, body
    assert fresh_id not in body["data"]["ids"]
    assert pending_id not in body["data"]["ids"]
    assert booking_status(fresh_id) == "HELD"
    assert booking_status(pending_id) == "PAYMENT_PENDING"


# ---------------------------------------------------------------------------
# role matrix + audit
# ---------------------------------------------------------------------------

def test_hold_expiry_role_matrix_and_audit():
    roles = seed_roles()
    for tok in (roles["parent_tok"], roles["teacher_tok"], roles["support_tok"]):
        code, body = run_job(tok)
        assert code == 403, (tok[:12], code)
    booking_id = make_stale_hold()
    before_audit = audit_count()
    before_sec = security_count()
    code, body = run_job(roles["ops_tok"])
    assert code == 200, body
    assert booking_id in body["data"]["ids"]
    assert audit_count() == before_audit + 1
    assert security_count() == before_sec + 1
    # ADMIN may run it too
    code, body = run_job(roles["admin_tok"])
    assert code == 200, body
    assert audit_count() == before_audit + 2
