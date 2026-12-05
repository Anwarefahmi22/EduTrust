"""R4 — Booking cancellation (API §11.6 + State Machines §6.3 side flows).

  POST /api/v1/bookings/:id/cancel   PARENT/TEACHER/OPS/ADMIN

Recorded defaults (see services.cancel_booking docstring): reason required;
HELD/PAYMENT_PENDING/BOOKED only; parent/teacher deadline = scheduled_start
(OPS/ADMIN override after); linked SCHEDULED/STARTED session cancelled,
resolved outcomes refuse; slot released; requested_refund creates a REQUESTED
FULL refund on a CONFIRMED payment (VS8 approval flow owns amounts); BOOKING_
CANCELLED + optional REFUND_REQUESTED events; parent+teacher notifications.
"""
import uuid

from django.db import connection

from tests.test_vertical_slice_1 import post_json, get_json
from tests.test_payment_slice_2 import make_held_booking, initiate, event_count
from tests.test_session_slice_3 import make_scheduled_session
from tests.test_refund_service import seed_ops, make_confirmed_payment  # noqa: F401 (make_confirmed_payment = make_scheduled_session)


def sql(q, params=()):
    with connection.cursor() as cur:
        cur.execute(q, list(params))
        return cur.fetchall()


def sql_exec(q, params=()):
    with connection.cursor() as cur:
        cur.execute(q, list(params))


def cancel(client, token, booking_id, body, idem=None):
    return post_json(client, f"/api/v1/bookings/{booking_id}/cancel", body, token,
                     idem=idem or f"cancel-{uuid.uuid4()}")


def test_parent_cancel_held_booking_releases_slot_and_notifies():
    teacher, parent_client, parent_auth, booking_id = make_held_booking()
    ptok = parent_auth["access_token"]
    res = cancel(parent_client, ptok, booking_id, {"reason": "Parent unavailable"})
    assert res.status_code == 200, res.content
    data = res.json()["data"]
    assert data["booking"]["status"] == "CANCELLED"
    assert data["booking"]["cancellation_reason"] == "Parent unavailable"
    assert data["booking"]["cancelled_by_user_id"] == parent_auth["user_id"]
    assert data["session_cancelled_id"] is None and data["refund_id"] is None
    slot_status = sql("SELECT status::text, held_until FROM edutrust.availability_slots WHERE id=%s",
                      [teacher["slot_id"]])[0]
    assert slot_status[0] == "AVAILABLE" and slot_status[1] is None
    assert event_count("BOOKING_CANCELLED", booking_id) == 1
    notes = sql("SELECT user_id::text, title, status::text FROM edutrust.notifications WHERE entity_type='booking' AND entity_id=%s",
                [booking_id])
    users = {n[0] for n in notes}
    assert parent_auth["user_id"] in users and teacher["teacher_auth"]["user_id"] in users
    assert all(n[1] == "Booking cancelled" for n in notes)


def test_parent_cancel_booked_with_refund_request():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    ptok = parent_auth["access_token"]
    res = cancel(parent_client, ptok, booking_id, {"reason": "Family emergency", "requested_refund": True})
    assert res.status_code == 200, res.content
    data = res.json()["data"]
    assert data["booking"]["status"] == "CANCELLED"
    assert data["session_cancelled_id"] == session_id
    assert data["refund_id"]
    sess = sql("SELECT status::text FROM edutrust.sessions WHERE id=%s", [session_id])[0][0]
    assert sess == "CANCELLED"
    refund = sql("SELECT status::text, refund_type::text, requested_amount::text, reason_code, requested_by_user_id::text FROM edutrust.refunds WHERE id=%s",
                 [data["refund_id"]])[0]
    assert refund[0] == "REQUESTED" and refund[1] == "FULL"
    assert refund[3] == "BOOKING_CANCELLED" and refund[4] == parent_auth["user_id"]
    assert event_count("REFUND_REQUESTED", data["refund_id"]) == 1
    detail = get_json(parent_client, f"/api/v1/bookings/{booking_id}", ptok).json()["data"]
    assert detail["refund_summary"]["active_refund_status"] == "REQUESTED"


def test_cancel_booked_without_refund_request_creates_no_refund():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    res = cancel(parent_client, parent_auth["access_token"], booking_id, {"reason": "Changed my mind"})
    assert res.status_code == 200, res.content
    assert res.json()["data"]["refund_id"] is None
    assert sql("SELECT count(*) FROM edutrust.refunds WHERE booking_id=%s", [booking_id])[0][0] == 0
    assert sql("SELECT count(*) FROM edutrust.refunds WHERE payment_id=%s", [payment_id])[0][0] == 0


def test_requested_refund_without_confirmed_payment_creates_no_refund():
    teacher, parent_client, parent_auth, booking_id = make_held_booking()
    res = cancel(parent_client, parent_auth["access_token"], booking_id,
                 {"reason": "No longer needed", "requested_refund": True})
    assert res.status_code == 200, res.content
    assert res.json()["data"]["refund_id"] is None
    assert sql("SELECT count(*) FROM edutrust.refunds WHERE booking_id=%s", [booking_id])[0][0] == 0


def test_cancel_completed_session_refused():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_confirmed_payment()
    # resolve the session outcome first — completion moves the booking to COMPLETED
    ttok = teacher["teacher_auth"]["access_token"]
    assert post_json(teacher["teacher_client"], f"/api/v1/sessions/{session_id}/start", {}, ttok).status_code == 200
    assert post_json(teacher["teacher_client"], f"/api/v1/sessions/{session_id}/complete", {}, ttok).status_code == 200
    assert sql("SELECT status::text FROM edutrust.bookings WHERE id=%s", [booking_id])[0][0] == "COMPLETED"
    res = cancel(parent_client, parent_auth["access_token"], booking_id,
                 {"reason": "Too late", "requested_refund": True}, idem=f"cancel-{uuid.uuid4()}")
    assert res.status_code == 422, res.content  # contract: "Cannot cancel COMPLETED booking"
    assert res.json()["error"]["code"] == "INVALID_STATE_TRANSITION"


def test_cancel_resolved_no_show_session_refused():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    # a resolved session outcome with the booking still BOOKED (no-show path)
    sql_exec("UPDATE edutrust.sessions SET status='NO_SHOW_STUDENT' WHERE id=%s", [session_id])
    res = cancel(parent_client, parent_auth["access_token"], booking_id, {"reason": "After the fact"})
    assert res.status_code == 409, res.content
    assert res.json()["error"]["code"] == "SESSION_NOT_CANCELLABLE"
    assert sql("SELECT status::text FROM edutrust.bookings WHERE id=%s", [booking_id])[0][0] == "BOOKED"


def test_cancel_refused_for_foreign_parent():
    from tests.test_vertical_slice_1 import create_parent_student
    teacher, parent_client, parent_auth, booking_id = make_held_booking()
    other_client, other_auth, _ = create_parent_student()
    res = cancel(other_client, other_auth["access_token"], booking_id, {"reason": "Not mine to cancel"})
    assert res.status_code == 403, res.content
    assert sql("SELECT status::text FROM edutrust.bookings WHERE id=%s", [booking_id])[0][0] == "HELD"


def test_teacher_cancel_own_booking():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    ttok = teacher["teacher_auth"]["access_token"]
    res = cancel(teacher["teacher_client"], ttok, booking_id, {"reason": "Teacher emergency"})
    assert res.status_code == 200, res.content
    data = res.json()["data"]
    assert data["booking"]["status"] == "CANCELLED"
    assert data["booking"]["cancelled_by_user_id"] == teacher["teacher_auth"]["user_id"]
    assert data["session_cancelled_id"] == session_id
    assert sql("SELECT status::text FROM edutrust.sessions WHERE id=%s", [session_id])[0][0] == "CANCELLED"


def test_ops_cancel_any_booking():
    from django.test import Client
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    ops_token = seed_ops(Client())
    res = cancel(Client(), ops_token, booking_id, {"reason": "Operational cancellation"})
    assert res.status_code == 200, res.content
    assert res.json()["data"]["booking"]["status"] == "CANCELLED"


def test_parent_deadline_passed_ops_override():
    from django.test import Client
    from tests.test_vertical_slice_1 import setup_teacher_with_slot, create_parent_student
    # The bookings->slots composite FK (ON DELETE RESTRICT, no update cascade)
    # forbids moving times in place, so seed a PAST slot and hold it —
    # hold_booking copies the slot window without a future-time check.
    teacher = setup_teacher_with_slot()
    parent_client, parent_auth, student_id = create_parent_student()
    past_slot = sql(
        """INSERT INTO edutrust.availability_slots (id, teacher_id, starts_at, ends_at, mode, status, created_at, updated_at)
           SELECT gen_random_uuid(), teacher_id, now()-interval '2 hours', now()-interval '1 hour', mode, 'AVAILABLE', now(), now()
           FROM edutrust.availability_slots WHERE id=%s RETURNING id::text""",
        [teacher["slot_id"]])[0][0]
    hold = post_json(parent_client, "/api/v1/bookings/hold",
                     {"student_id": student_id, "teacher_subject_id": teacher["teacher_subject_id"],
                      "availability_slot_id": past_slot}, parent_auth["access_token"], idem=f"hold-{uuid.uuid4()}")
    assert hold.status_code == 201, hold.content
    booking_id = hold.json()["data"]["booking"]["id"]
    res = cancel(parent_client, parent_auth["access_token"], booking_id, {"reason": "Too late for me"})
    assert res.status_code == 409, res.content
    assert res.json()["error"]["code"] == "CANCELLATION_DEADLINE_PASSED"
    ops_token = seed_ops(Client())
    res = cancel(Client(), ops_token, booking_id, {"reason": "OPS cleanup of a past-due hold"})
    assert res.status_code == 200, res.content
    assert res.json()["data"]["booking"]["status"] == "CANCELLED"


def test_double_cancel_second_409():
    teacher, parent_client, parent_auth, booking_id = make_held_booking()
    ptok = parent_auth["access_token"]
    assert cancel(parent_client, ptok, booking_id, {"reason": "First cancellation"}).status_code == 200
    res = cancel(parent_client, ptok, booking_id, {"reason": "Second cancellation"})
    assert res.status_code == 422, res.content
    assert res.json()["error"]["code"] == "INVALID_STATE_TRANSITION"


def test_cancel_requires_reason_and_key():
    teacher, parent_client, parent_auth, booking_id = make_held_booking()
    ptok = parent_auth["access_token"]
    res = cancel(parent_client, ptok, booking_id, {"reason": "x"})
    assert res.status_code == 400, res.content
    res = post_json(parent_client, f"/api/v1/bookings/{booking_id}/cancel", {"reason": "Forgot the key"}, ptok, idem=None)
    assert res.status_code == 400, res.content
    assert res.json()["error"]["code"] == "IDEMPOTENCY_KEY_REQUIRED"
    assert sql("SELECT status::text FROM edutrust.bookings WHERE id=%s", [booking_id])[0][0] == "HELD"


def test_cancel_payment_pending_leaves_payment_untouched():
    teacher, parent_client, parent_auth, booking_id = make_held_booking()
    ptok = parent_auth["access_token"]
    pay = initiate(parent_client, ptok, booking_id)
    assert pay.status_code == 201, pay.content
    payment_id = pay.json()["data"]["payment"]["id"]
    res = cancel(parent_client, ptok, booking_id, {"reason": "Payment taking too long"})
    assert res.status_code == 200, res.content
    assert res.json()["data"]["booking"]["status"] == "CANCELLED"
    pay_status = sql("SELECT status::text FROM edutrust.payments WHERE id=%s", [payment_id])[0][0]
    assert pay_status == "PENDING"
    slot_status = sql("SELECT status::text FROM edutrust.availability_slots WHERE id=%s", [teacher["slot_id"]])[0][0]
    assert slot_status == "AVAILABLE"


def test_cancel_idempotent_replay():
    teacher, parent_client, parent_auth, booking_id = make_held_booking()
    ptok = parent_auth["access_token"]
    idem = f"cancel-{uuid.uuid4()}"
    first = cancel(parent_client, ptok, booking_id, {"reason": "Duplicate click"}, idem=idem)
    assert first.status_code == 200, first.content
    second = cancel(parent_client, ptok, booking_id, {"reason": "Duplicate click"}, idem=idem)
    assert second.status_code == 200, second.content
    assert second.json()["data"]["booking"]["status"] == "CANCELLED"
    assert event_count("BOOKING_CANCELLED", booking_id) == 1
