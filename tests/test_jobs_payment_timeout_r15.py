"""R15 job 2 (of 8, Planning §11) — Payment timeout / reconciliation job.

  POST /api/v1/internal/jobs/payment-timeout   OPS/ADMIN

Planning §11: 'Payment timeout/reconciliation job | Detect stale payment
pending states | Do not auto-confirm without provider proof' and 'All jobs
must be idempotent and safe to retry.'

Recorded decisions (2026-08 session instruction — most sensible defaults):
manual OPS/ADMIN trigger (no scheduler in DEV; recurring execution is R21);
audited (ADMIN_ACTION RUN_PAYMENT_TIMEOUT_JOB + ADMIN_ACCESS
jobs_payment_timeout); timeout half expires PAYMENT_PENDING bookings past
their own hold_expires_at + releases the slot (job 1 explicitly deferred
PAYMENT_PENDING bookings here); reconciliation half is proof-driven and never
invents state (processed failed proof -> payment FAILED; processed confirmed
proof on an open payment -> flagged reconciliation_required, never
auto-confirmed; no proof -> payment untouched, late-payment path intact).
"""
import uuid

import django  # noqa: F401
from django.db import connection
from django.test import Client

from tests.test_payment_slice_2 import make_held_booking, initiate
from tests.test_refund_service import seed_ops, seed_support, admin_login
from tests.test_vertical_slice_1 import auth_user, post_json

JOB_PATH = "/api/v1/internal/jobs/payment-timeout"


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
        "WHERE event_type='ADMIN_ACTION' AND metadata->>'action'='RUN_PAYMENT_TIMEOUT_JOB'"
    )[0]


def security_count() -> int:
    return sql(
        "SELECT count(*)::int FROM edutrust.security_events "
        "WHERE event_type='ADMIN_ACCESS' AND metadata->>'entity'='jobs_payment_timeout'"
    )[0]


def ledger_count(event_type: str) -> int:
    return sql("SELECT count(*)::int FROM edutrust.event_ledger WHERE event_type=%s", [event_type])[0]


def payment_status(payment_id: str) -> str:
    return sql("SELECT status::text FROM edutrust.payments WHERE id=%s", [payment_id])[0]


def make_payment_pending() -> tuple:
    """HELD booking + initiated payment (booking PAYMENT_PENDING, payment PENDING,
    hold in the future). Returns (parent_client, parent_auth, booking_id, payment_id)."""
    teacher, parent_client, parent_auth, booking_id = make_held_booking()
    ptok = parent_auth["access_token"]
    res = initiate(parent_client, ptok, booking_id)
    assert res.status_code == 201, res.content
    payment_id = res.json()["data"]["payment"]["id"]
    return parent_client, parent_auth, booking_id, payment_id


def make_stale_payment_pending() -> tuple:
    parent_client, parent_auth, booking_id, payment_id = make_payment_pending()
    sqlx("UPDATE edutrust.bookings SET hold_expires_at = now() - interval '1 second' WHERE id=%s", [booking_id])
    return parent_client, parent_auth, booking_id, payment_id


def inject_processed_proof(payment_id: str, event_type: str) -> None:
    # DB trigger (003) requires inserts with status RECEIVED — insert RECEIVED,
    # then transition to PROCESSED (allowed transition).
    event_id = f"proof-{uuid.uuid4()}"
    sqlx(
        """
        INSERT INTO edutrust.payment_provider_events
          (provider, provider_event_id, event_type, status, payment_id)
        VALUES ('OTHER', %s, %s, 'RECEIVED', %s)
        """,
        [event_id, event_type, payment_id],
    )
    # Allowed transition chain: RECEIVED -> PROCESSING -> PROCESSED.
    sqlx(
        "UPDATE edutrust.payment_provider_events SET status='PROCESSING', processing_attempts=1, updated_at=now() "
        "WHERE provider='OTHER' AND provider_event_id=%s",
        [event_id],
    )
    sqlx(
        "UPDATE edutrust.payment_provider_events SET status='PROCESSED', processed_at=now(), updated_at=now() "
        "WHERE provider='OTHER' AND provider_event_id=%s",
        [event_id],
    )


def test_timeout_expires_stale_payment_pending_and_releases_slot():
    parent_client, parent_auth, booking_id, payment_id = make_stale_payment_pending()
    assert booking_status(booking_id) == "PAYMENT_PENDING"
    assert payment_status(payment_id) == "PENDING"
    ops_tok = seed_ops(Client())
    res = post_json(Client(), JOB_PATH, {}, ops_tok)
    assert res.status_code == 200, res.content
    d = res.json()["data"]
    assert booking_id in d["expired_booking_ids"]
    assert booking_status(booking_id) == "EXPIRED"
    status, held_until, held_by = slot_row(booking_id)
    assert status == "AVAILABLE" and held_until is None and held_by is None
    # No auto-confirm (critical rule) and no invented failure: payment stays PENDING,
    # no session was created for the expired booking.
    assert payment_status(payment_id) == "PENDING"
    assert sql("SELECT count(*)::int FROM edutrust.sessions WHERE booking_id=%s", [booking_id])[0] == 0
    # The still-open payment is reported as a detected stale pending state.
    assert payment_id in d["stale_open_payment_ids"]
    assert d["failures_reconciled"] == 0 and d["reconciliation_required"] == []
    # Idempotent: a second run changes nothing (booking already EXPIRED) and only
    # re-detects the lingering stale payment.
    res2 = post_json(Client(), JOB_PATH, {}, ops_tok)
    assert res2.status_code == 200, res2.content
    d2 = res2.json()["data"]
    assert d2["expired_bookings"] == 0 and d2["expired_booking_ids"] == []
    assert payment_id in d2["stale_open_payment_ids"]
    assert payment_status(payment_id) == "PENDING"


def test_timeout_reconciles_open_payment_with_failed_provider_proof():
    parent_client, parent_auth, booking_id, payment_id = make_stale_payment_pending()
    inject_processed_proof(payment_id, "payment.failed")
    failed_base = ledger_count("PAYMENT_FAILED")
    ops_tok = seed_ops(Client())
    res = post_json(Client(), JOB_PATH, {}, ops_tok)
    assert res.status_code == 200, res.content
    d = res.json()["data"]
    # Payment reconciled to FAILED using the stored provider proof.
    assert d["failures_reconciled"] == 1
    assert payment_status(payment_id) == "FAILED"
    assert sql("SELECT failed_at IS NOT NULL FROM edutrust.payments WHERE id=%s", [payment_id])[0] is True
    assert ledger_count("PAYMENT_FAILED") == failed_base + 1
    assert booking_status(booking_id) == "EXPIRED"
    status, held_until, held_by = slot_row(booking_id)
    assert status == "AVAILABLE" and held_until is None and held_by is None
    assert payment_id not in d["stale_open_payment_ids"]  # no longer open
    # Idempotent: nothing to reconcile on a second run.
    d2 = post_json(Client(), JOB_PATH, {}, ops_tok).json()["data"]
    assert d2["failures_reconciled"] == 0 and d2["expired_bookings"] == 0
    assert payment_id not in d2["stale_open_payment_ids"]


def test_timeout_flags_confirmed_proof_anomaly_without_auto_confirm():
    parent_client, parent_auth, booking_id, payment_id = make_stale_payment_pending()
    # Contradictory (unreachable under atomic processing) state: a processed
    # 'payment.confirmed' proof while the payment is still open.
    inject_processed_proof(payment_id, "payment.confirmed")
    recon_base = ledger_count("PAYMENT_RECONCILIATION_REQUIRED")
    ops_tok = seed_ops(Client())
    res = post_json(Client(), JOB_PATH, {}, ops_tok)
    assert res.status_code == 200, res.content
    d = res.json()["data"]
    # Critical rule: never auto-confirm — payment untouched, flagged for reconciliation.
    assert payment_id in d["reconciliation_required"]
    assert payment_status(payment_id) == "PENDING"
    assert sql("SELECT count(*)::int FROM edutrust.sessions WHERE booking_id=%s", [booking_id])[0] == 0
    assert ledger_count("PAYMENT_RECONCILIATION_REQUIRED") == recon_base + 1
    assert booking_status(booking_id) == "EXPIRED"
    # The designed recovery path still works: a LATER provider confirmation flows
    # through the R6 late-payment branch (confirm + auto-refund), with the proof.
    ptok = parent_auth["access_token"]
    late = post_json(parent_client, f"/api/v1/payments/{payment_id}/mock/succeed",
                     {"provider_event_id": f"evt-{uuid.uuid4()}"}, ptok)
    assert late.status_code == 200, late.content
    assert payment_status(payment_id) == "CONFIRMED"
    assert sql("SELECT count(*)::int FROM edutrust.refunds WHERE payment_id=%s AND status='REQUESTED'", [payment_id])[0] == 1


def test_timeout_ignores_fresh_holds_and_fulfilled_bookings():
    # Fresh PAYMENT_PENDING (hold in the future) — untouched.
    parent_client, parent_auth, fresh_booking, fresh_payment = make_payment_pending()
    # Fulfilled booking (BOOKED + CONFIRMED payment + session) — untouched.
    from tests.test_session_slice_3 import make_scheduled_session
    teacher, p_client, p_auth, booked_booking, confirmed_payment, session_id = make_scheduled_session()
    ops_tok = seed_ops(Client())
    res = post_json(Client(), JOB_PATH, {}, ops_tok)
    assert res.status_code == 200, res.content
    d = res.json()["data"]
    assert fresh_booking not in d["expired_booking_ids"]
    assert booked_booking not in d["expired_booking_ids"]
    assert fresh_payment not in d["stale_open_payment_ids"]
    assert confirmed_payment not in d["stale_open_payment_ids"]
    assert booking_status(fresh_booking) == "PAYMENT_PENDING"
    assert payment_status(fresh_payment) == "PENDING"
    assert booking_status(booked_booking) == "BOOKED"
    assert payment_status(confirmed_payment) == "CONFIRMED"
    status, held_until, held_by = slot_row(fresh_booking)
    assert status == "HELD"  # hold intact


def test_role_matrix_and_audit():
    parent_client, parent_auth, booking_id, payment_id = make_stale_payment_pending()
    ptok = parent_auth["access_token"]
    a_base, s_base = audit_count(), security_count()
    # Non-privileged roles are rejected.
    assert post_json(parent_client, JOB_PATH, {}, ptok).status_code == 403
    teacher_client, teacher_auth = auth_user("TEACHER", "ptjob-teach")
    assert post_json(teacher_client, JOB_PATH, {}, teacher_auth["access_token"]).status_code == 403
    support_tok = seed_support(Client())
    assert post_json(Client(), JOB_PATH, {}, support_tok).status_code == 403
    # OPS and ADMIN can run it; each run is audited.
    for tok in (seed_ops(Client()), admin_login(Client())):
        res = post_json(Client(), JOB_PATH, {}, tok)
        assert res.status_code == 200, res.content
    assert audit_count() == a_base + 2
    assert security_count() == s_base + 2
