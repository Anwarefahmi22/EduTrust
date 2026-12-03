"""R15 (notification dispatch job — in-app DEV subset of Planning §11's eight
background jobs) — POST /api/v1/internal/notifications/send-pending.

Authority:
- API Architecture v1.0 §20.4: 'POST /internal/notifications/send-pending —
  Internal/OPS — Worker trigger for pending notifications'.
- §20.3 statuses: PENDING, SENT, DELIVERED, FAILED, READ.
- OPS-POL-009 (OPEN): 'What happens if unset: in-app only in non-production'.
- State Machines v1.0 §20: 'Notification failures must not roll back core
  business state. They should be retried separately while tracking
  notification status.'

Recorded decisions (2026-08 session instruction — most sensible defaults):
- OPS/ADMIN manual trigger (no separate internal service identity in DEV),
  audited (ADMIN_ACTION SEND_PENDING_NOTIFICATIONS + ADMIN_ACCESS).
- IN_APP: PENDING -> DELIVERED in one guarded update (sent_at + delivered_at;
  delivery is implicit for in-app — the row already sits in the inbox).
- Other channels (SMS/EMAIL/PUSH): PENDING -> FAILED with descriptive
  error_message (disabled in DEV; defensive — business code never creates
  such rows).
- Future scheduled_for: left PENDING (counted as skipped_scheduled).
- Cap 100 per run, oldest first; status-guarded updates => idempotent.
"""
import uuid

import django  # noqa: F401  (settings configured by the runner, same as sibling tests)
from django.db import connection
from django.test import Client

from tests.test_notifications_r12 import seed_notification
from tests.test_payment_slice_2 import make_held_booking, initiate
from tests.test_refund_service import seed_ops, seed_support, admin_login
from tests.test_vertical_slice_1 import auth_user, post_json

WORKER_PATH = "/api/v1/internal/notifications/send-pending"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def sql(q: str, params: list | None = None):
    with connection.cursor() as cur:
        cur.execute(q, params or [])
        return cur.fetchone()


def sqlx(q: str, params: list | None = None) -> None:
    with connection.cursor() as cur:
        cur.execute(q, params or [])


def notification_row(nid: str) -> dict:
    row = sql(
        "SELECT status::text, sent_at, delivered_at, error_message FROM edutrust.notifications WHERE id=%s",
        [nid],
    )
    return dict(zip(("status", "sent_at", "delivered_at", "error_message"), row))


def user_id_by_email_prefix(prefix: str) -> str:
    return sql("SELECT id::text FROM edutrust.users WHERE email LIKE %s", [f"{prefix}-%"])[0]


def audit_count(action: str) -> int:
    return sql(
        "SELECT count(*)::int FROM edutrust.event_ledger "
        "WHERE event_type='ADMIN_ACTION' AND metadata->>'action'=%s", [action]
    )[0]


def security_worker_count() -> int:
    return sql(
        "SELECT count(*)::int FROM edutrust.security_events "
        "WHERE event_type='ADMIN_ACCESS' AND metadata->>'entity'='notifications_worker'"
    )[0]


def pending_count() -> int:
    return sql("SELECT count(*)::int FROM edutrust.notifications WHERE status='PENDING'")[0]


def run_worker(tok: str) -> tuple[int, dict]:
    res = post_json(Client(), WORKER_PATH, {}, tok)
    return res.status_code, res.json()


def teacher_user_of_booking(booking_id: str) -> str:
    return sql(
        "SELECT tp.user_id::text FROM edutrust.bookings b JOIN edutrust.teacher_profiles tp ON tp.id=b.teacher_id "
        "WHERE b.id=%s", [booking_id]
    )[0]


def parent_user_of_booking(booking_id: str) -> str:
    return sql(
        "SELECT u.id::text FROM edutrust.bookings b "
        "JOIN edutrust.parent_profiles pp ON pp.id=b.parent_id JOIN edutrust.users u ON u.id=pp.user_id "
        "WHERE b.id=%s", [booking_id]
    )[0]


def drain_queue() -> None:
    """Test hygiene: mark pre-existing PENDING rows DELIVERED so a test can
    assert on its own worker run in isolation. All PENDING rows present during
    this file are this file's own or residue swept by an earlier test here —
    no other pytest file creates notifications mid-run (e2e scripts use their
    own isolated clusters)."""
    sqlx("UPDATE edutrust.notifications SET status='DELIVERED', sent_at=now(), delivered_at=now(), updated_at=now() "
         "WHERE status='PENDING'")


def seed_roles() -> dict:
    client = Client()
    parent_client, parent_auth = auth_user("PARENT", "r15w")
    teacher_client, teacher_auth = auth_user("TEACHER", "r15wt")
    return {
        "parent_tok": parent_auth["access_token"],
        "teacher_tok": teacher_auth["access_token"],
        "support_tok": seed_support(client),
        "ops_tok": seed_ops(client),
        "admin_tok": admin_login(client),
    }


# ---------------------------------------------------------------------------
# role matrix
# ---------------------------------------------------------------------------

def test_worker_role_matrix():
    roles = seed_roles()
    for tok in (roles["parent_tok"], roles["teacher_tok"], roles["support_tok"]):
        code, body = run_worker(tok)
        assert code == 403, (code, body)
    code, body = run_worker(roles["ops_tok"])
    assert code == 200, body
    summary = body["data"]
    assert summary["processed"] == summary["delivered"] + summary["failed"]
    code, body = run_worker(roles["admin_tok"])
    assert code == 200, body


# ---------------------------------------------------------------------------
# in-app delivery + idempotency + audit
# ---------------------------------------------------------------------------

def test_worker_delivers_pending_in_app_and_is_idempotent():
    drain_queue()
    assert pending_count() == 0
    roles = seed_roles()
    ops_tok = roles["ops_tok"]
    # real business event: payment confirmed -> PAYMENT_CONFIRMED notifications
    # (parent 'Booking confirmed' + teacher 'New booking'), both PENDING/IN_APP
    _, parent_client, parent_auth, booking_id = make_held_booking()
    ptok = parent_auth["access_token"]
    payment_id = initiate(parent_client, ptok, booking_id).json()["data"]["payment"]["id"]
    assert post_json(parent_client, f"/api/v1/payments/{payment_id}/mock/succeed",
                     {"provider_event_id": f"evt-{uuid.uuid4()}"}, ptok).status_code == 200
    parent_id = parent_user_of_booking(booking_id)
    teacher_id = teacher_user_of_booking(booking_id)
    parent_n = sql("SELECT id::text FROM edutrust.notifications WHERE user_id=%s AND entity_id=%s AND status='PENDING'",
                   [parent_id, booking_id])[0]
    teacher_n = sql("SELECT id::text FROM edutrust.notifications WHERE user_id=%s AND entity_id=%s AND status='PENDING'",
                    [teacher_id, booking_id])[0]
    assert parent_n and teacher_n, "R12 PAYMENT_CONFIRMED notifications expected PENDING"
    seeded = seed_notification(parent_id, "R15 worker seeded")

    before_audit = audit_count("SEND_PENDING_NOTIFICATIONS")
    before_sec = security_worker_count()
    code, body = run_worker(ops_tok)
    assert code == 200, body
    summary = body["data"]
    assert summary["delivered"] == 3 and summary["failed"] == 0
    assert set(summary["delivered_ids"]) == {parent_n, teacher_n, seeded}
    for nid in (parent_n, teacher_n, seeded):
        row = notification_row(nid)
        assert row["status"] == "DELIVERED" and row["sent_at"] is not None and row["delivered_at"] is not None
    assert audit_count("SEND_PENDING_NOTIFICATIONS") == before_audit + 1
    assert security_worker_count() == before_sec + 1

    # idempotent: a second run processes nothing (queue is empty)
    code, body = run_worker(ops_tok)
    assert code == 200, body
    assert body["data"]["processed"] == 0 and body["data"]["delivered"] == 0
    for nid in (parent_n, teacher_n, seeded):
        assert notification_row(nid)["status"] == "DELIVERED"


# ---------------------------------------------------------------------------
# disabled channels -> FAILED (defensive; in-app-only in non-production)
# ---------------------------------------------------------------------------

def test_worker_marks_disabled_channel_failed():
    drain_queue()
    roles = seed_roles()
    _, pa = auth_user("PARENT", "r15wsms")
    uid = user_id_by_email_prefix("r15wsms")
    nid = sql(
        "INSERT INTO edutrust.notifications (user_id, channel, event_type, entity_type, entity_id, title, body, status) "
        "VALUES (%s, 'SMS', NULL, 'test', gen_random_uuid(), 'sms row', 'sms row', 'PENDING') RETURNING id::text", [uid]
    )[0]
    code, body = run_worker(roles["ops_tok"])
    assert code == 200, body
    assert nid in body["data"]["failed_ids"]
    row = notification_row(nid)
    assert row["status"] == "FAILED"
    assert row["error_message"] and "OPS-POL-009" in row["error_message"]


# ---------------------------------------------------------------------------
# scheduled_for handling
# ---------------------------------------------------------------------------

def test_worker_respects_scheduled_for():
    drain_queue()
    roles = seed_roles()
    _, pa = auth_user("PARENT", "r15wsched")
    uid = user_id_by_email_prefix("r15wsched")
    future = sql(
        "INSERT INTO edutrust.notifications (user_id, channel, entity_type, entity_id, title, body, status, scheduled_for) "
        "VALUES (%s, 'IN_APP', 'test', gen_random_uuid(), 'future', 'future', 'PENDING', now() + interval '1 hour') "
        "RETURNING id::text", [uid]
    )[0]
    past = sql(
        "INSERT INTO edutrust.notifications (user_id, channel, entity_type, entity_id, title, body, status, scheduled_for) "
        "VALUES (%s, 'IN_APP', 'test', gen_random_uuid(), 'past', 'past', 'PENDING', now() - interval '1 hour') "
        "RETURNING id::text", [uid]
    )[0]
    code, body = run_worker(roles["ops_tok"])
    assert code == 200, body
    assert body["data"]["skipped_scheduled"] >= 1
    assert notification_row(future)["status"] == "PENDING"
    row = notification_row(past)
    assert row["status"] == "DELIVERED" and row["sent_at"] is not None


# ---------------------------------------------------------------------------
# per-run cap
# ---------------------------------------------------------------------------

def test_worker_cap_100_per_run():
    drain_queue()
    roles = seed_roles()
    _, pa = auth_user("PARENT", "r15wcap")
    uid = user_id_by_email_prefix("r15wcap")
    with connection.cursor() as cur:
        for i in range(105):
            cur.execute(
                "INSERT INTO edutrust.notifications (user_id, channel, entity_type, entity_id, title, body, status) "
                "VALUES (%s, 'IN_APP', 'test', gen_random_uuid(), %s, %s, 'PENDING') RETURNING id::text",
                [uid, f"cap-{i}", f"cap-{i}"],
            )
    code, body = run_worker(roles["ops_tok"])
    assert code == 200, body
    summary = body["data"]
    assert summary["delivered"] == 100
    assert pending_count() == 5
    # next run drains the rest
    code, body = run_worker(roles["ops_tok"])
    assert code == 200, body
    assert body["data"]["delivered"] == 5
    assert pending_count() == 0
