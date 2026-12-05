"""R5 — Booking reschedule (API §11.7, option 1: cancel + new linked booking).

  POST /api/v1/bookings/:id/reschedule   PARENT/TEACHER/OPS/ADMIN

Recorded defaults (see services.reschedule_booking docstring): controlled
operation — the old booking is cancelled exactly per R4 semantics and a new
HELD booking is created on the requested slot, linked in event metadata
(rescheduled_from/to_booking_id). Same teacher, different future AVAILABLE
slot; price preserved; paid reschedules auto-create refund eligibility
(requested_refund defaults true, reason_code RESCHEDULED); parent+teacher
"Booking rescheduled" notifications.
"""
import uuid

from django.db import connection

from tests.test_vertical_slice_1 import post_json, get_json
from tests.test_payment_slice_2 import make_held_booking, initiate, event_count
from tests.test_session_slice_3 import make_scheduled_session
from tests.test_refund_service import seed_ops


def sql(q, params=()):
    with connection.cursor() as cur:
        cur.execute(q, list(params))
        return cur.fetchall()


def sql_exec(q, params=()):
    with connection.cursor() as cur:
        cur.execute(q, list(params))


def add_slot(teacher, days=20):
    from django.utils import timezone
    from datetime import timedelta
    starts = (timezone.now() + timedelta(days=days)).replace(microsecond=0)
    ends = starts + timedelta(hours=1)
    res = post_json(teacher["teacher_client"], "/api/v1/teachers/availability/slots",
                    {"starts_at": starts.isoformat(), "ends_at": ends.isoformat(), "mode": "ONLINE"},
                    teacher["teacher_auth"]["access_token"])
    assert res.status_code == 201, res.content
    return res.json()["data"]["id"]


def reschedule(client, token, booking_id, body, idem=None):
    return post_json(client, f"/api/v1/bookings/{booking_id}/reschedule", body, token,
                     idem=idem or f"resch-{uuid.uuid4()}")


def test_parent_reschedule_held_booking_links_and_releases():
    teacher, parent_client, parent_auth, booking_id = make_held_booking()
    new_slot = add_slot(teacher)
    ptok = parent_auth["access_token"]
    res = reschedule(parent_client, ptok, booking_id,
                     {"confirm_active_bookings": True, "new_availability_slot_id": new_slot, "reason": "Conflict that evening"})
    assert res.status_code == 200, res.content
    data = res.json()["data"]
    new_id = data["booking"]["id"]
    assert new_id != booking_id and data["rescheduled_from_booking_id"] == booking_id
    assert data["booking"]["status"] == "HELD"
    old = sql("SELECT status::text, cancellation_reason, cancelled_by_user_id::text, price_amount::text FROM edutrust.bookings WHERE id=%s", [booking_id])[0]
    assert old[0] == "CANCELLED" and old[1] == "Rescheduled: Conflict that evening"
    assert old[2] == parent_auth["user_id"]
    new = sql("""SELECT status::text, teacher_id::text, student_id::text, availability_slot_id::text,
                        price_amount::text, scheduled_start, scheduled_end
                 FROM edutrust.bookings WHERE id=%s""", [new_id])[0]
    assert new[0] == "HELD" and new[3] == new_slot
    assert new[4] == old[3], "price must be preserved on reschedule"
    old_slot_status = sql("SELECT status::text FROM edutrust.availability_slots WHERE id=%s",
                          [sql("SELECT availability_slot_id::text FROM edutrust.bookings WHERE id=%s", [booking_id])[0][0]])[0][0]
    assert old_slot_status == "AVAILABLE"
    # linked metadata both ways (SM: BOOKING_CANCELLED + new booking events)
    ev = sql("SELECT metadata::text FROM edutrust.event_ledger WHERE event_type='BOOKING_CANCELLED' AND entity_id=%s", [booking_id])[0][0]
    assert new_id in ev and "rescheduled_to_booking_id" in ev
    ev2 = sql("SELECT count(*) FROM edutrust.event_ledger WHERE event_type IN ('BOOKING_CREATED','BOOKING_HELD') AND entity_id=%s AND metadata::text LIKE %s",
              [new_id, f"%{booking_id}%"])[0][0]
    assert ev2 == 2
    notes = sql("SELECT user_id::text, title FROM edutrust.notifications WHERE entity_type='booking' AND entity_id=%s", [new_id])
    users = {n[0] for n in notes}
    assert parent_auth["user_id"] in users and teacher["teacher_auth"]["user_id"] in users
    assert all(n[1] == "Booking rescheduled" for n in notes)


def test_reschedule_booked_refund_default_and_new_payment_flow():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    new_slot = add_slot(teacher)
    ptok = parent_auth["access_token"]
    res = reschedule(parent_client, ptok, booking_id,
                     {"confirm_active_bookings": True, "new_availability_slot_id": new_slot, "reason": "Family matter came up"})
    assert res.status_code == 200, res.content
    data = res.json()["data"]
    new_id = data["booking"]["id"]
    assert data["session_cancelled_id"] == session_id
    assert data["refund_id"], "paid reschedule auto-creates refund eligibility (default true)"
    refund = sql("SELECT status::text, refund_type::text, reason_code, requested_by_user_id::text FROM edutrust.refunds WHERE id=%s",
                 [data["refund_id"]])[0]
    assert refund[0] == "REQUESTED" and refund[1] == "FULL" and refund[2] == "RESCHEDULED"
    assert refund[3] == parent_auth["user_id"]
    assert sql("SELECT status::text FROM edutrust.sessions WHERE id=%s", [session_id])[0][0] == "CANCELLED"
    # the replacement booking runs the NORMAL payment flow to BOOKED + session
    pay = initiate(parent_client, ptok, new_id)
    assert pay.status_code == 201, pay.content
    pid = pay.json()["data"]["payment"]["id"]
    ms = post_json(parent_client, f"/api/v1/payments/{pid}/mock/succeed",
                   {"provider_event_id": f"evt-{uuid.uuid4()}"}, ptok)
    assert ms.status_code == 200, ms.content
    assert ms.json()["data"]["booking_status"] == "BOOKED" and ms.json()["data"]["session_id"]


def test_reschedule_booked_refund_opt_out():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    new_slot = add_slot(teacher)
    res = reschedule(parent_client, parent_auth["access_token"], booking_id,
                     {"confirm_active_bookings": True, "new_availability_slot_id": new_slot, "reason": "Keep the payment for now",
                      "requested_refund": False})
    assert res.status_code == 200, res.content
    assert res.json()["data"]["refund_id"] is None
    assert sql("SELECT count(*) FROM edutrust.refunds WHERE booking_id=%s", [booking_id])[0][0] == 0


def test_reschedule_rejects_foreign_teacher_slot():
    from tests.test_vertical_slice_1 import setup_teacher_with_slot
    teacher, parent_client, parent_auth, booking_id = make_held_booking()
    other_teacher = setup_teacher_with_slot()
    res = reschedule(parent_client, parent_auth["access_token"], booking_id,
                     {"confirm_active_bookings": True, "new_availability_slot_id": other_teacher["slot_id"], "reason": "Wrong teacher slot"})
    assert res.status_code == 400, res.content
    assert res.json()["error"]["code"] == "SLOT_TEACHER_MISMATCH"


def test_reschedule_rejects_same_past_and_unavailable_slots():
    from django.test import Client
    teacher, parent_client, parent_auth, booking_id = make_held_booking()
    ptok = parent_auth["access_token"]
    same = reschedule(parent_client, ptok, booking_id,
                      {"confirm_active_bookings": True, "new_availability_slot_id": teacher["slot_id"], "reason": "Same slot attempt"})
    assert same.status_code == 400 and same.json()["error"]["code"] == "RESCHEDULE_SAME_SLOT"
    past_slot = sql(
        """INSERT INTO edutrust.availability_slots (id, teacher_id, starts_at, ends_at, mode, status, created_at, updated_at)
           SELECT gen_random_uuid(), teacher_id, now()-interval '3 hours', now()-interval '2 hours', mode, 'AVAILABLE', now(), now()
           FROM edutrust.availability_slots WHERE id=%s RETURNING id::text""",
        [teacher["slot_id"]])[0][0]
    past = reschedule(parent_client, ptok, booking_id,
                      {"confirm_active_bookings": True, "new_availability_slot_id": past_slot, "reason": "Back to the past"})
    assert past.status_code == 400 and past.json()["error"]["code"] == "SLOT_IN_PAST"
    blocked_slot = add_slot(teacher, days=25)
    sql_exec("UPDATE edutrust.availability_slots SET status='BOOKED' WHERE id=%s", [blocked_slot])
    taken = reschedule(parent_client, ptok, booking_id,
                       {"confirm_active_bookings": True, "new_availability_slot_id": blocked_slot, "reason": "Grab a taken slot"})
    assert taken.status_code == 409 and taken.json()["error"]["code"] == "BOOKING_SLOT_UNAVAILABLE"
    # missing slot
    missing = reschedule(parent_client, ptok, booking_id,
                         {"confirm_active_bookings": True, "new_availability_slot_id": str(uuid.uuid4()), "reason": "Ghost slot"})
    assert missing.status_code == 409 and missing.json()["error"]["code"] == "BOOKING_SLOT_UNAVAILABLE"
    assert sql("SELECT status::text FROM edutrust.bookings WHERE id=%s", [booking_id])[0][0] == "HELD"


def test_reschedule_foreign_parent_403():
    from tests.test_vertical_slice_1 import create_parent_student
    teacher, parent_client, parent_auth, booking_id = make_held_booking()
    other_client, other_auth, _ = create_parent_student()
    res = reschedule(other_client, other_auth["access_token"], booking_id,
                     {"confirm_active_bookings": True, "new_availability_slot_id": teacher["slot_id"], "reason": "Not my booking"})
    assert res.status_code == 403, res.content


def test_teacher_and_ops_reschedule():
    from django.test import Client
    teacher, parent_client, parent_auth, booking_id = make_held_booking()
    new_slot = add_slot(teacher)
    res = reschedule(teacher["teacher_client"], teacher["teacher_auth"]["access_token"], booking_id,
                     {"confirm_active_bookings": True, "new_availability_slot_id": new_slot, "reason": "Teacher conflict that day"})
    assert res.status_code == 200, res.content
    old = sql("SELECT status::text, cancelled_by_user_id::text FROM edutrust.bookings WHERE id=%s", [booking_id])[0]
    assert old[0] == "CANCELLED" and old[1] == teacher["teacher_auth"]["user_id"]
    # OPS can reschedule any booking
    teacher2, parent_client2, parent_auth2, booking_id2 = make_held_booking()
    slot2 = add_slot(teacher2, days=22)
    ops_token = seed_ops(Client())
    res = reschedule(Client(), ops_token, booking_id2,
                     {"confirm_active_bookings": True, "new_availability_slot_id": slot2, "reason": "Operational reschedule"})
    assert res.status_code == 200, res.content
    assert res.json()["data"]["booking"]["status"] == "HELD"


def test_reschedule_completed_422_and_resolved_session_409():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    new_slot = add_slot(teacher)
    ptok = parent_auth["access_token"]
    ttok = teacher["teacher_auth"]["access_token"]
    assert post_json(teacher["teacher_client"], f"/api/v1/sessions/{session_id}/start", {}, ttok).status_code == 200
    assert post_json(teacher["teacher_client"], f"/api/v1/sessions/{session_id}/complete", {}, ttok).status_code == 200
    res = reschedule(parent_client, ptok, booking_id, {"confirm_active_bookings": True, "new_availability_slot_id": new_slot, "reason": "Too late for this"})
    assert res.status_code == 422, res.content
    assert res.json()["error"]["code"] == "INVALID_STATE_TRANSITION"
    # resolved no-show outcome with booking still BOOKED
    t2, pc2, pa2, bid2, pay2, sid2 = make_scheduled_session()
    slot_b = add_slot(t2)
    sql_exec("UPDATE edutrust.sessions SET status='NO_SHOW_TEACHER' WHERE id=%s", [sid2])
    res = reschedule(pc2, pa2["access_token"], bid2, {"confirm_active_bookings": True, "new_availability_slot_id": slot_b, "reason": "After a no-show"})
    assert res.status_code == 409, res.content
    assert res.json()["error"]["code"] == "SESSION_NOT_CANCELLABLE"


def test_reschedule_deadline_parent_vs_ops():
    from django.test import Client
    from tests.test_vertical_slice_1 import setup_teacher_with_slot, create_parent_student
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
    res = reschedule(parent_client, parent_auth["access_token"], booking_id,
                     {"confirm_active_bookings": True, "new_availability_slot_id": teacher["slot_id"], "reason": "Move my past booking"})
    assert res.status_code == 409, res.content
    assert res.json()["error"]["code"] == "CANCELLATION_DEADLINE_PASSED"
    ops_token = seed_ops(Client())
    res = reschedule(Client(), ops_token, booking_id,
                     {"confirm_active_bookings": True, "new_availability_slot_id": teacher["slot_id"], "reason": "OPS cleanup reschedule"})
    assert res.status_code == 200, res.content


def test_reschedule_idempotent_replay_and_validation():
    teacher, parent_client, parent_auth, booking_id = make_held_booking()
    ptok = parent_auth["access_token"]
    new_slot = add_slot(teacher)
    idem = f"resch-{uuid.uuid4()}"
    first = reschedule(parent_client, ptok, booking_id,
                       {"confirm_active_bookings": True, "new_availability_slot_id": new_slot, "reason": "Duplicate click"}, idem=idem)
    assert first.status_code == 200, first.content
    second = reschedule(parent_client, ptok, booking_id,
                        {"confirm_active_bookings": True, "new_availability_slot_id": new_slot, "reason": "Duplicate click"}, idem=idem)
    assert second.status_code == 200, second.content
    assert second.json()["data"]["booking"]["id"] == first.json()["data"]["booking"]["id"]
    assert event_count("BOOKING_CANCELLED", booking_id) == 1
    # validation
    teacher2, pc2, pa2, bid2 = make_held_booking()
    bad = reschedule(pc2, pa2["access_token"], bid2, {"confirm_active_bookings": True, "new_availability_slot_id": teacher2["slot_id"], "reason": "x"})
    assert bad.status_code == 400
    missing = reschedule(pc2, pa2["access_token"], bid2, {"reason": "Forgot the slot entirely"})
    assert missing.status_code == 400
    no_key = post_json(pc2, f"/api/v1/bookings/{bid2}/reschedule",
                       {"confirm_active_bookings": True, "new_availability_slot_id": teacher2["slot_id"], "reason": "No idempotency key"},
                       pa2["access_token"], idem=None)
    assert no_key.status_code == 400 and no_key.json()["error"]["code"] == "IDEMPOTENCY_KEY_REQUIRED"
