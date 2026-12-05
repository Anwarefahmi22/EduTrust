"""R5 completion — has_active_bookings confirmation gate (queue item).

Baseline before this file: 447 tests (foundation + VS1..VS9 + R4..R10M + R-AD).

NOTE'd decision (the queue label "R5 has_active_bookings confirmation" is not
traceable to a spec line — interpreted per the standing directive as the R5
reschedule safety gap): rescheduling a BOOKED booking (money moved + live
session) is destructive (session cancelled, refund requested) and must be
acknowledged explicitly with `confirm_active_bookings: true`; without it the
API answers 409 ACTIVE_BOOKINGS_CONFIRMATION_REQUIRED carrying the pre-flight
facts (has_active_bookings + payment/session states) so a UI can render the
confirmation. HELD/PAYMENT_PENDING reschedules are unchanged (nothing
irreversible yet). The flag is echoed in the response and recorded in the
BOOKING_CANCELLED audit metadata.
"""
from __future__ import annotations

import json
import uuid

import django
from django.db import connection
from django.test import Client

django.setup()

from tests.test_payment_slice_2 import make_held_booking, initiate
from tests.test_refund_service import seed_ops
from tests.test_session_slice_3 import make_scheduled_session
from tests.test_vertical_slice_1 import post_json, get_json


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def teacher_slots(teacher, teacher_client, teacher_auth) -> list[dict]:
    res = get_json(teacher_client, f"/api/v1/teachers/{teacher['teacher_subject_id']}/availability", teacher_auth["access_token"])
    return res.json()["data"]["available_slots"] if res.status_code == 200 else []


def make_slot(teacher_client, teacher_auth, teacher_subject_id, start, end):
    r = post_json(teacher_client, "/api/v1/teachers/availability/slots",
                  {"teacher_subject_id": teacher_subject_id, "starts_at": start, "ends_at": end},
                  teacher_auth["access_token"])
    assert r.status_code == 201, r.content
    return r.json()["data"]["id"]


def reschedule(client, token, booking_id, body, idem=None):
    return post_json(client, f"/api/v1/bookings/{booking_id}/reschedule", body, token,
                     idem=idem or f"r5c-{uuid.uuid4()}")


def booking_status(booking_id) -> str:
    with connection.cursor() as cur:
        cur.execute("SELECT status::text FROM edutrust.bookings WHERE id=%s", [booking_id])
        return cur.fetchone()[0]


def last_cancel_meta(booking_id):
    with connection.cursor() as cur:
        cur.execute(
            "SELECT metadata FROM edutrust.event_ledger WHERE event_type='BOOKING_CANCELLED' AND entity_id::text=%s "
            "ORDER BY created_at DESC LIMIT 1", [str(booking_id)])
        row = cur.fetchone()
    return json.loads(row[0]) if row and isinstance(row[0], str) else (row[0] if row else None)


# ---------------------------------------------------------------------------
# the gate
# ---------------------------------------------------------------------------

def test_booked_reschedule_requires_confirmation():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    slot2 = make_slot(teacher["teacher_client"], teacher["teacher_auth"], teacher["teacher_subject_id"],
                      "2027-09-01T09:00:00Z", "2027-09-01T10:00:00Z")
    res = reschedule(parent_client, parent_auth["access_token"], booking_id,
                     {"new_availability_slot_id": slot2, "reason": "need a later time",
                      "requested_refund": True})
    assert res.status_code == 409, res.content
    err = res.json()["error"]
    assert err["code"] == "ACTIVE_BOOKINGS_CONFIRMATION_REQUIRED"
    d = err["details"]
    assert d["has_active_bookings"] is True
    assert d["booking_status"] == "BOOKED"
    assert d["payment_status"] in ("CONFIRMED", "SUCCEEDED", "PAID")
    assert d["session_status"] in ("SCHEDULED", "STARTED")
    # nothing executed
    assert booking_status(booking_id) == "BOOKED"


def test_booked_reschedule_with_confirmation_succeeds():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    slot2 = make_slot(teacher["teacher_client"], teacher["teacher_auth"], teacher["teacher_subject_id"],
                      "2027-09-02T09:00:00Z", "2027-09-02T10:00:00Z")
    res = reschedule(parent_client, parent_auth["access_token"], booking_id,
                     {"new_availability_slot_id": slot2, "reason": "need a later time",
                      "requested_refund": True, "confirm_active_bookings": True})
    assert res.status_code == 200, res.content
    data = res.json()["data"]
    assert data["has_active_bookings"] is True
    assert data["confirmed_active_bookings"] is True
    assert data["refund_id"] is not None
    assert booking_status(booking_id) == "CANCELLED"
    meta = last_cancel_meta(booking_id)
    assert meta.get("confirmed_active_bookings") is True
    assert meta.get("has_active_bookings") is True


def test_held_reschedule_needs_no_confirmation():
    teacher, parent_client, parent_auth, booking_id = make_held_booking()
    slot2 = make_slot(teacher["teacher_client"], teacher["teacher_auth"], teacher["teacher_subject_id"],
                      "2027-09-03T09:00:00Z", "2027-09-03T10:00:00Z")
    res = reschedule(parent_client, parent_auth["access_token"], booking_id,
                     {"new_availability_slot_id": slot2, "reason": "held move", "requested_refund": False})
    assert res.status_code == 200, res.content
    data = res.json()["data"]
    assert data["has_active_bookings"] is False
    assert data["confirmed_active_bookings"] is False


def test_payment_pending_reschedule_needs_no_confirmation():
    teacher, parent_client, parent_auth, booking_id = make_held_booking()
    initiate(parent_client, parent_auth["access_token"], booking_id)
    slot2 = make_slot(teacher["teacher_client"], teacher["teacher_auth"], teacher["teacher_subject_id"],
                      "2027-09-04T09:00:00Z", "2027-09-04T10:00:00Z")
    res = reschedule(parent_client, parent_auth["access_token"], booking_id,
                     {"new_availability_slot_id": slot2, "reason": "pending move", "requested_refund": False})
    assert res.status_code == 200, res.content
    assert res.json()["data"]["has_active_bookings"] is False


def test_gate_applies_to_ops_too():
    client = Client()
    ops_tok = seed_ops(client)
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    slot2 = make_slot(teacher["teacher_client"], teacher["teacher_auth"], teacher["teacher_subject_id"],
                      "2027-09-05T09:00:00Z", "2027-09-05T10:00:00Z")
    res = reschedule(parent_client, ops_tok, booking_id,
                     {"new_availability_slot_id": slot2, "reason": "ops move", "requested_refund": True})
    assert res.status_code == 409
    assert res.json()["error"]["code"] == "ACTIVE_BOOKINGS_CONFIRMATION_REQUIRED"
    res = reschedule(parent_client, ops_tok, booking_id,
                     {"new_availability_slot_id": slot2, "reason": "ops move", "requested_refund": True,
                      "confirm_active_bookings": True})
    assert res.status_code == 200, res.content


def test_confirmation_flag_false_still_gates():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    slot2 = make_slot(teacher["teacher_client"], teacher["teacher_auth"], teacher["teacher_subject_id"],
                      "2027-09-06T09:00:00Z", "2027-09-06T10:00:00Z")
    res = reschedule(parent_client, parent_auth["access_token"], booking_id,
                     {"new_availability_slot_id": slot2, "reason": "explicit false",
                      "requested_refund": True, "confirm_active_bookings": False})
    assert res.status_code == 409
    assert res.json()["error"]["code"] == "ACTIVE_BOOKINGS_CONFIRMATION_REQUIRED"


def test_confirmation_in_idempotent_replay():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    slot2 = make_slot(teacher["teacher_client"], teacher["teacher_auth"], teacher["teacher_subject_id"],
                      "2027-09-07T09:00:00Z", "2027-09-07T10:00:00Z")
    key = f"r5c-{uuid.uuid4()}"
    body = {"new_availability_slot_id": slot2, "reason": "replay case",
            "requested_refund": True, "confirm_active_bookings": True}
    res = reschedule(parent_client, parent_auth["access_token"], booking_id, body, idem=key)
    assert res.status_code == 200
    replay = reschedule(parent_client, parent_auth["access_token"], booking_id, body, idem=key)
    assert replay.status_code == 200
    assert replay.json()["data"]["confirmed_active_bookings"] is True
