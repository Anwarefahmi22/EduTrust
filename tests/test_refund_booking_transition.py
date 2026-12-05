"""Owner decision (2026-08) — booking transition on full-refund success.

Owner decision: when a FULL refund fully SUCCEEDs, transition the booking to
REFUNDED and release its slot (via the existing trg_bookings_sync_slot_status
trigger path). A PARTIAL refund does NOT transition the booking.

Approved state machine check (per owner instruction to report distinctions
instead of inventing behavior):
- State Machines v1.0 section 14.5: "booking.status = REFUNDED when full
  financial reversal applies"; session remains factual (never deleted/reverted).
- State Machines v1.1 Addendum section 5.4: booking REFUNDED is used ONLY when
  a full financial reversal closes an UNFULFILLED booking flow.
- State Machines v1.1 Addendum section 5.5: FORBIDDEN "COMPLETED -> REFUNDED
  when session factually occurred" — booking remains factual.

Implementation rule (services._apply_full_refund_booking_transition):
- full success + booking BOOKED + session not STARTED/COMPLETED -> REFUNDED
  (slot released by the existing trigger; no manual slot write);
- session factually occurred (STARTED/COMPLETED) -> no transition;
- partial success -> never transition;
- other booking states (HELD/PAYMENT_PENDING/EXPIRED/CANCELLED/REFUNDED) ->
  no transition.

Covers:
- full refund via mock provider, pre-session (SCHEDULED) -> REFUNDED + slot AVAILABLE
- full refund via mock provider, post-session (COMPLETED) -> booking stays COMPLETED
- partial refund, pre-session -> booking stays BOOKED, slot stays BOOKED
- full refund after student no-show (session not factually occurred) -> REFUNDED
- manual reconciliation SUCCEEDED -> same transition (path parity)
- dispute-resolution FULL_REFUND path -> same transition
- late-payment-after-expiry refund -> booking stays EXPIRED (already released)
- replayed provider success -> idempotent, no double audit event
- audit event ADMIN_ACTION/BOOKING_REFUNDED_ON_FULL_REFUND exactly once per transition
"""
from __future__ import annotations

import uuid
from decimal import Decimal

import django
from django.db import connection
from django.test import Client

django.setup()

from tests.test_refund_service import seed_ops
from tests.test_session_slice_3 import create_completed_session, make_scheduled_session
from tests.test_vertical_slice_1 import get_json, post_json


def sql(sql: str, params: list | None = None) -> str:
    with connection.cursor() as cur:
        cur.execute(sql, params or [])
        return str(cur.fetchone()[0])


def sqlx(sql: str, params: list | None = None) -> None:
    with connection.cursor() as cur:
        cur.execute(sql, params or [])


def sql_all(sql: str, params: list | None = None) -> list[tuple]:
    with connection.cursor() as cur:
        cur.execute(sql, params or [])
        return cur.fetchall()


def booking_row(booking_id: str) -> dict:
    with connection.cursor() as cur:
        cur.execute("SELECT status::text, availability_slot_id::text FROM edutrust.bookings WHERE id=%s", [booking_id])
        cols = [c[0] for c in cur.description]
        return dict(zip(cols, cur.fetchone()))


def audit_event_count(booking_id: str) -> int:
    return int(sql(
        "SELECT count(*) FROM edutrust.event_ledger "
        "WHERE event_type='ADMIN_ACTION' AND entity_type='booking' AND entity_id=%s "
        "AND metadata->>'action'='BOOKING_REFUNDED_ON_FULL_REFUND'", [booking_id]))


def create_full_refund_to_provider_pending(client, ops_tok: str, payment_id: str, amount: str) -> str:
    r = post_json(client, f"/api/v1/payments/{payment_id}/refund",
                  {"amount": amount, "currency": "DZD", "reason": "Full refund (owner-decision test)"},
                  ops_tok, idem=f"rf-{uuid.uuid4()}")
    assert r.status_code == 201, r.content
    refund_id = r.json()["data"]["refund"]["refund_id"]
    r = post_json(client, f"/api/v1/admin/refunds/{refund_id}/approve",
                  {"approved_amount": amount, "teacher_adjustment_amount": "0.00",
                   "platform_adjustment_amount": amount},
                  ops_tok, idem=f"ra-{uuid.uuid4()}")
    assert r.status_code == 200, r.content
    assert r.json()["data"]["refund"]["status"] == "PROVIDER_PENDING", r.content
    return refund_id


def test_full_refund_pre_session_transitions_booking_and_releases_slot():
    client = Client()
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    ops_tok = seed_ops(client)
    amount = sql("SELECT amount::text FROM edutrust.payments WHERE id=%s", [payment_id])
    refund_id = create_full_refund_to_provider_pending(client, ops_tok, payment_id, amount)
    r = post_json(client, f"/api/v1/admin/refunds/{refund_id}/mock/succeed", {}, ops_tok)
    assert r.status_code == 200, r.content
    assert r.json()["data"]["refund_status"] == "SUCCEEDED" and r.json()["data"]["payment_status"] == "REFUNDED", r.content
    b = booking_row(booking_id)
    assert b["status"] == "REFUNDED", b
    slot_id = b["availability_slot_id"]
    assert sql("SELECT status::text FROM edutrust.availability_slots WHERE id=%s", [slot_id]) == "AVAILABLE"
    assert sql("SELECT COALESCE(held_by_parent_id::text,'') FROM edutrust.availability_slots WHERE id=%s", [slot_id]) == ""
    # session remains factual (SCHEDULED, never touched)
    assert sql("SELECT status::text FROM edutrust.sessions WHERE id=%s", [session_id]) == "SCHEDULED"
    assert audit_event_count(booking_id) == 1


def test_full_refund_post_session_keeps_booking_completed():
    client = Client()
    """Addendum 5.5: COMPLETED -> REFUNDED forbidden when session factually occurred."""
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = create_completed_session()
    ops_tok = seed_ops(client)
    amount = sql("SELECT amount::text FROM edutrust.payments WHERE id=%s", [payment_id])
    refund_id = create_full_refund_to_provider_pending(client, ops_tok, payment_id, amount)
    r = post_json(client, f"/api/v1/admin/refunds/{refund_id}/mock/succeed", {}, ops_tok)
    assert r.status_code == 200, r.content
    assert r.json()["data"]["payment_status"] == "REFUNDED", r.content
    # financial reversal recorded on the payment...
    assert sql("SELECT status::text FROM edutrust.payments WHERE id=%s", [payment_id]) == "REFUNDED"
    # ...but the factual booking completion is preserved (owner-reported distinction)
    assert booking_row(booking_id)["status"] == "COMPLETED"
    assert sql("SELECT status::text FROM edutrust.sessions WHERE id=%s", [session_id]) == "COMPLETED"
    assert audit_event_count(booking_id) == 0


def test_partial_refund_does_not_transition_booking():
    client = Client()
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    ops_tok = seed_ops(client)
    amount = Decimal(sql("SELECT amount::text FROM edutrust.payments WHERE id=%s", [payment_id]))
    partial = str((amount * Decimal("0.4")).quantize(Decimal("0.01")))
    refund_id = create_full_refund_to_provider_pending(client, ops_tok, payment_id, partial)
    r = post_json(client, f"/api/v1/admin/refunds/{refund_id}/mock/succeed", {}, ops_tok)
    assert r.status_code == 200, r.content
    assert r.json()["data"]["payment_status"] == "PARTIALLY_REFUNDED", r.content
    b = booking_row(booking_id)
    assert b["status"] == "BOOKED", b
    assert sql("SELECT status::text FROM edutrust.availability_slots WHERE id=%s", [b["availability_slot_id"]]) == "BOOKED"
    assert audit_event_count(booking_id) == 0


def test_full_refund_after_no_show_transitions_booking():
    client = Client()
    """Session not factually occurred (NO_SHOW_STUDENT) -> unfulfilled flow (v1.0 interaction table)."""
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    ttok = teacher["teacher_auth"]["access_token"]
    r = post_json(teacher["teacher_client"], f"/api/v1/sessions/{session_id}/no-show", {"no_show_type": "STUDENT"}, ttok)
    assert r.status_code == 200, r.content
    assert sql("SELECT status::text FROM edutrust.sessions WHERE id=%s", [session_id]) == "NO_SHOW_STUDENT"
    ops_tok = seed_ops(client)
    amount = sql("SELECT amount::text FROM edutrust.payments WHERE id=%s", [payment_id])
    refund_id = create_full_refund_to_provider_pending(client, ops_tok, payment_id, amount)
    r = post_json(client, f"/api/v1/admin/refunds/{refund_id}/mock/succeed", {}, ops_tok)
    assert r.status_code == 200, r.content
    assert booking_row(booking_id)["status"] == "REFUNDED"
    assert audit_event_count(booking_id) == 1


def test_full_refund_reconciliation_path_transitions_booking():
    client = Client()
    """Manual reconciliation SUCCEEDED must behave like provider success (path parity)."""
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    ops_tok = seed_ops(client)
    amount = sql("SELECT amount::text FROM edutrust.payments WHERE id=%s", [payment_id])
    refund_id = create_full_refund_to_provider_pending(client, ops_tok, payment_id, amount)
    r = post_json(client, f"/api/v1/admin/refunds/{refund_id}/reconcile",
                  {"result": "SUCCEEDED", "reconciliation_source": "BANK_STATEMENT",
                   "reconciliation_reference": f"ref-{uuid.uuid4().hex[:12]}",
                   "reconciled_at": "2026-08-24T12:00:00Z", "reason": "Bank statement confirms refund (DEV test)",
                   "supporting_evidence": ["doc-1"]},
                  ops_tok, idem=f"rr-{uuid.uuid4()}")
    assert r.status_code == 200, r.content
    assert r.json()["data"]["payment_status"] == "REFUNDED", r.content
    assert booking_row(booking_id)["status"] == "REFUNDED"
    assert audit_event_count(booking_id) == 1


def test_full_refund_via_dispute_resolution_transitions_booking():
    client = Client()
    """The owner's exact scenario: parent dispute resolved with FULL_REFUND."""
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    ptok = parent_auth["access_token"]
    r = post_json(parent_client, "/api/v1/disputes",
                  {"category": "PAYMENT_REFUND", "booking_id": booking_id, "priority": 3,
                   "description": "Booked by mistake; full refund before session."},
                  ptok, idem=f"dp-{uuid.uuid4()}")
    assert r.status_code == 201, r.content
    dispute_id = r.json()["data"]["dispute"]["id"]
    ops_tok = seed_ops(client)
    amount = sql("SELECT amount::text FROM edutrust.payments WHERE id=%s", [payment_id])
    r = post_json(client, f"/api/v1/admin/disputes/{dispute_id}/resolve",
                  {"resolution": "Full refund granted (owner-decision test).", "action": "FULL_REFUND",
                   "refund_amount": amount},
                  ops_tok, idem=f"dr-{uuid.uuid4()}")
    assert r.status_code == 200, r.content
    refund_id = r.json()["data"]["refund"]["refund_id"]
    r = post_json(client, f"/api/v1/admin/refunds/{refund_id}/approve",
                  {"approved_amount": amount, "teacher_adjustment_amount": "0.00",
                   "platform_adjustment_amount": amount},
                  ops_tok, idem=f"ra2-{uuid.uuid4()}")
    assert r.status_code == 200, r.content
    r = post_json(client, f"/api/v1/admin/refunds/{refund_id}/mock/succeed", {}, ops_tok)
    assert r.status_code == 200, r.content
    assert booking_row(booking_id)["status"] == "REFUNDED"
    assert sql("SELECT status::text FROM edutrust.disputes WHERE id=%s", [dispute_id]) == "RESOLVED"
    assert audit_event_count(booking_id) == 1


def test_late_payment_refund_does_not_touch_expired_booking():
    client = Client()
    """Late payment after expiry: booking already EXPIRED (slot released); its
    reconciliation refund SUCCEEDED must not change the booking."""
    from tests.test_payment_slice_2 import make_held_booking, initiate
    teacher, parent_client, parent_auth, booking_id = make_held_booking()
    ptok = parent_auth["access_token"]
    # Initiate while the hold is still valid (PAYMENT_PENDING), then force the
    # hold to expire before the provider confirms -> late-payment branch.
    payment = initiate(parent_client, ptok, booking_id).json()["data"]["payment"]
    sqlx("UPDATE edutrust.bookings SET hold_expires_at=now() - interval '1 second' WHERE id=%s", [booking_id])
    r = post_json(parent_client, f"/api/v1/payments/{payment['id']}/mock/succeed",
                  {"provider_event_id": f"evt-{uuid.uuid4()}"}, ptok)
    assert r.status_code == 200, r.content
    assert r.json()["data"]["booking_status"] == "EXPIRED", r.content
    assert r.json()["data"]["reconciliation_required"] is True, r.content
    refund_id = r.json()["data"]["refund_id"]
    ops_tok = seed_ops(client)
    amount = sql("SELECT amount::text FROM edutrust.payments WHERE id=%s", [payment["id"]])
    r = post_json(client, f"/api/v1/admin/refunds/{refund_id}/approve",
                  {"approved_amount": amount, "teacher_adjustment_amount": "0.00",
                   "platform_adjustment_amount": amount},
                  ops_tok, idem=f"rla-{uuid.uuid4()}")
    assert r.status_code == 200, r.content
    r = post_json(client, f"/api/v1/admin/refunds/{refund_id}/mock/succeed", {}, ops_tok)
    assert r.status_code == 200, r.content
    assert booking_row(booking_id)["status"] == "EXPIRED"
    assert audit_event_count(booking_id) == 0


def test_provider_success_replay_is_idempotent_for_booking_transition():
    client = Client()
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    ops_tok = seed_ops(client)
    amount = sql("SELECT amount::text FROM edutrust.payments WHERE id=%s", [payment_id])
    refund_id = create_full_refund_to_provider_pending(client, ops_tok, payment_id, amount)
    evt = f"mock_evt_replay_{uuid.uuid4().hex[:10]}"
    r1 = post_json(client, f"/api/v1/admin/refunds/{refund_id}/mock/succeed", {"provider_event_id": evt}, ops_tok)
    assert r1.status_code == 200, r1.content
    r2 = post_json(client, f"/api/v1/admin/refunds/{refund_id}/mock/succeed", {"provider_event_id": evt}, ops_tok)
    assert r2.status_code == 200 and r2.json()["data"]["duplicate"] is True, r2.content
    assert booking_row(booking_id)["status"] == "REFUNDED"
    assert audit_event_count(booking_id) == 1
