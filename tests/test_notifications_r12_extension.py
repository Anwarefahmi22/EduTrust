"""R12 extension (owner-approved defaults, 2026-08) — in-app notifications for
the remaining Architecture 20.2 events with implemented triggers.

Chosen recipients + copy (recorded in the implementation report):
  PAYMENT_CONFIRMED (normal) -> parent "Booking confirmed"; teacher "New booking"
  PAYMENT_FAILED             -> parent "Payment failed"
  SESSION_COMPLETED          -> parent + teacher "Session completed"
  REPORT_CREATED             -> parent "Session report available"
  DISPUTE_OPENED             -> every OPS/ADMIN user "New dispute opened"
  DISPUTE_RESOLVED           -> dispute opener "Dispute resolved"
Not covered (no implemented trigger): booking cancelled (R4), session
approaching (R15/R16 job), review requested (no such action), late-payment
confirm (edge case — no copy decided).
"""
import uuid

import django  # noqa: F401
from django.db import connection
from django.test import Client

from tests.test_notifications_r12 import notifications_for
from tests.test_session_slice_3 import make_scheduled_session, create_completed_session, report_payload
from tests.test_payment_slice_2 import make_held_booking, initiate
from tests.test_refund_service import seed_ops, admin_login
from tests.test_vertical_slice_1 import get_json, post_json


def sql(sql: str, params: list | None = None):
    with connection.cursor() as cur:
        cur.execute(sql, params or [])
        return cur.fetchone()


def parent_user(booking_id: str) -> str:
    return sql("SELECT u.id::text FROM edutrust.bookings b JOIN edutrust.parent_profiles pp ON pp.id=b.parent_id "
               "JOIN edutrust.users u ON u.id=pp.user_id WHERE b.id=%s", [booking_id])[0]


def teacher_user(teacher_profile_id: str) -> str:
    return sql("SELECT user_id::text FROM edutrust.teacher_profiles WHERE id=%s", [teacher_profile_id])[0]


# ---------------------------------------------------------------------------
# PAYMENT_CONFIRMED -> parent "Booking confirmed" + teacher "New booking"
# ---------------------------------------------------------------------------

def test_payment_confirm_notifies_parent_and_teacher():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    p_user, t_user = parent_user(booking_id), teacher_user(teacher["teacher_id"])
    p_rows = notifications_for(p_user, booking_id)
    t_rows = notifications_for(t_user, booking_id)
    assert len(p_rows) == 1, p_rows
    assert p_rows[0]["channel"] == "IN_APP" and p_rows[0]["status"] == "PENDING"
    assert p_rows[0]["event_type"] == "PAYMENT_CONFIRMED" and p_rows[0]["entity_type"] == "booking"
    assert p_rows[0]["title"] == "Booking confirmed" == p_rows[0]["body"]
    assert len(t_rows) == 1, t_rows
    assert t_rows[0]["event_type"] == "PAYMENT_CONFIRMED" and t_rows[0]["title"] == "New booking"
    # visible in the parent's own list
    res = get_json(parent_client, "/api/v1/notifications", parent_auth["access_token"])
    assert any(i["id"] == p_rows[0]["id"] for i in res.json()["data"])


# ---------------------------------------------------------------------------
# PAYMENT_FAILED -> parent "Payment failed"
# ---------------------------------------------------------------------------

def test_payment_failed_notifies_parent():
    teacher, parent_client, parent_auth, booking_id = make_held_booking()
    ptok = parent_auth["access_token"]
    payment_id = initiate(parent_client, ptok, booking_id).json()["data"]["payment"]["id"]
    res = post_json(parent_client, f"/api/v1/payments/{payment_id}/mock/fail",
                    {"provider_event_id": f"evt-{uuid.uuid4()}"}, ptok)
    assert res.status_code == 200, res.content
    p_user = parent_user(booking_id)
    rows = notifications_for(p_user, payment_id)
    assert len(rows) == 1, rows
    assert rows[0]["event_type"] == "PAYMENT_FAILED" and rows[0]["entity_type"] == "payment"
    assert rows[0]["title"] == "Payment failed"
    # teacher is not notified of a failed payment
    assert notifications_for(teacher_user(teacher["teacher_id"]), payment_id) == []


# ---------------------------------------------------------------------------
# SESSION_COMPLETED -> parent + teacher "Session completed"
# ---------------------------------------------------------------------------

def test_session_completed_notifies_parent_and_teacher():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    ttok = teacher["teacher_auth"]["access_token"]
    assert post_json(teacher["teacher_client"], f"/api/v1/sessions/{session_id}/start", {}, ttok).status_code == 200
    assert post_json(teacher["teacher_client"], f"/api/v1/sessions/{session_id}/complete", {}, ttok).status_code == 200
    for u in (parent_user(booking_id), teacher_user(teacher["teacher_id"])):
        rows = notifications_for(u, session_id)
        assert len(rows) == 1, rows
        assert rows[0]["event_type"] == "SESSION_COMPLETED" and rows[0]["entity_type"] == "session"
        assert rows[0]["title"] == "Session completed"


# ---------------------------------------------------------------------------
# REPORT_CREATED -> parent "Session report available" (teacher not notified)
# ---------------------------------------------------------------------------

def test_report_created_notifies_parent_only():
    # create_completed_session does not create a report; create it here
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = create_completed_session()
    ttok = teacher["teacher_auth"]["access_token"]
    res = post_json(teacher["teacher_client"], f"/api/v1/sessions/{session_id}/report", report_payload(), ttok)
    assert res.status_code == 201, res.content
    report_id = res.json()["data"]["id"]
    p_rows = notifications_for(parent_user(booking_id), report_id)
    assert len(p_rows) == 1, p_rows
    assert p_rows[0]["event_type"] == "REPORT_CREATED" and p_rows[0]["entity_type"] == "session_report"
    assert p_rows[0]["title"] == "Session report available"
    assert notifications_for(teacher_user(teacher["teacher_id"]), report_id) == []


# ---------------------------------------------------------------------------
# DISPUTE_OPENED -> every OPS/ADMIN "New dispute opened";
# DISPUTE_RESOLVED -> opener "Dispute resolved"
# ---------------------------------------------------------------------------

def test_dispute_open_and_resolved_notifications():
    client = Client()
    ops_tok = seed_ops(client)          # this OPS user MUST be notified
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    ptok = parent_auth["access_token"]
    res = post_json(parent_client, "/api/v1/disputes",
                    {"session_id": session_id, "category": "SESSION_QUALITY", "description": "quality issue (R12)"},
                    ptok, idem=f"disp-r12-{uuid.uuid4()}")
    assert res.status_code == 201, res.content
    dispute_id = res.json()["data"]["dispute"]["id"]
    ops_admin_count = sql("SELECT count(*)::int FROM edutrust.user_roles WHERE role IN ('OPS','ADMIN')")[0]
    total = sql("SELECT count(*)::int FROM edutrust.notifications WHERE entity_id=%s AND title='New dispute opened'",
                [dispute_id])[0]
    assert total == ops_admin_count, (total, ops_admin_count)
    # the opener (parent) has NO dispute-opened notification — that one is for staff
    assert notifications_for(parent_user(booking_id), dispute_id) == []
    # resolve -> the opener is notified
    atok = admin_login(parent_client)
    res = post_json(parent_client, f"/api/v1/admin/disputes/{dispute_id}/resolve",
                    {"action": "NO_ACTION", "resolution": "Reviewed, no action (R12)"},
                    atok, idem=f"dispr-r12-{uuid.uuid4()}")
    assert res.status_code == 200, res.content
    rows = notifications_for(parent_user(booking_id), dispute_id)
    assert len(rows) == 1, rows
    assert rows[0]["event_type"] == "DISPUTE_RESOLVED" and rows[0]["entity_type"] == "dispute"
    assert rows[0]["title"] == "Dispute resolved"
