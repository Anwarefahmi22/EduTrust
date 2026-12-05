"""R12 (VS10 plan candidate F2) — In-app notification core.

Implements the approved sub-scope:
- GET /api/v1/notifications (own) + POST /api/v1/notifications/:id/read (own)
  (Architecture API 20.4);
- IN_APP notification creation in the business transaction for the UX Flows
  v1.1 Patch section 16 approved recipient+message set:
    REFUND_REJECTED -> parent; REFUND_CANCELLED -> parent;
    payout failure metadata (ADMIN_ACTION PAYOUT_PROCESS_FAILED) -> teacher + OPS/ADMIN;
    TEACHER_VERIFIED -> teacher; TEACHER_REJECTED -> teacher.

Documented constraints (see services R12 section): notifications.event_type is
the event_type ENUM — REFUND_REJECTED/REFUND_CANCELLED/payout-failure are not
enum members and no new enum value is authorized, so those rows store
event_type NULL. Rows start PENDING (schema default); PENDING->SENT/DELIVERED
is NotificationWorker (R15/R16) / channel-policy (OPS-POL-009) territory.
The remaining Architecture 20.2 events have no itemized recipient+message
approval and are NOT created (owner lock).
"""
import uuid

import django  # noqa: F401
from django.db import connection
from django.test import Client

from tests.test_refund_service import make_confirmed_payment, seed_ops, admin_login
from tests.test_vertical_slice_5 import completed_with_report, process_payout
from tests.test_vertical_slice_7 import teacher_with_token, submit
from tests.test_vertical_slice_1 import get_json, post_json


def sql(sql: str, params: list | None = None):
    with connection.cursor() as cur:
        cur.execute(sql, params or [])
        return cur.fetchone()


def sqlx(sql: str, params: list | None = None) -> None:
    with connection.cursor() as cur:
        cur.execute(sql, params or [])


def notifications_for(user_id: str, entity_id: str | None = None) -> list:
    out = []
    with connection.cursor() as cur:
        cur.execute(
            "SELECT id::text, channel::text, event_type::text, entity_type, entity_id::text, title, body, status::text, read_at "
            "FROM edutrust.notifications WHERE user_id=%s" + (" AND entity_id=%s" if entity_id else "") +
            " ORDER BY created_at",
            [user_id] + ([entity_id] if entity_id else []),
        )
        for r in cur.fetchall():
            out.append(dict(zip(("id", "channel", "event_type", "entity_type", "entity_id", "title", "body", "status", "read_at"), r)))
    return out


def seed_notification(user_id: str, title: str) -> str:
    with connection.cursor() as cur:
        cur.execute(
            "INSERT INTO edutrust.notifications (user_id, channel, event_type, entity_type, entity_id, title, body, status) "
            "VALUES (%s, 'IN_APP', NULL, 'test', gen_random_uuid(), %s, %s, 'PENDING') RETURNING id::text",
            [user_id, title, title],
        )
        return cur.fetchone()[0]


def parent_user_id(booking_id: str) -> str:
    return sql("SELECT u.id::text FROM edutrust.bookings b JOIN edutrust.parent_profiles pp ON pp.id=b.parent_id "
               "JOIN edutrust.users u ON u.id=pp.user_id WHERE b.id=%s", [booking_id])[0]


# ---------------------------------------------------------------------------
# list + read mechanics (own only, pagination, idempotent read, 404 isolation)
# ---------------------------------------------------------------------------

def _register(role: str, email: str) -> tuple[Client, str, str]:
    client = Client()
    res = post_json(client, "/api/v1/auth/register",
                    {"role": role, "full_name": "R12 User", "email": email, "password": "StrongPassword123!"})
    assert res.status_code == 201, res.content
    login = post_json(client, "/api/v1/auth/login", {"identifier": email, "password": "StrongPassword123!"})
    assert login.status_code == 200, login.content
    user_id = sql("SELECT id::text FROM edutrust.users WHERE email=%s", [email])[0]
    return client, login.json()["data"]["access_token"], user_id


def test_notifications_list_and_read_own_only():
    p_email = f"r12-parent-{uuid.uuid4()}@example.com"
    t_email = f"r12-teacher-{uuid.uuid4()}@example.com"
    p_client, ptok, p_user = _register("PARENT", p_email)
    t_client, ttok, t_user = _register("TEACHER", t_email)
    n1 = seed_notification(p_user, "R12 first")
    n2 = seed_notification(p_user, "R12 second")
    other = seed_notification(t_user, "R12 teacher's")

    # list: own only, newest first
    res = get_json(p_client, "/api/v1/notifications", ptok)
    assert res.status_code == 200, res.json()
    ids = [i["id"] for i in res.json()["data"]]
    assert n1 in ids and n2 in ids and other not in ids
    assert ids.index(n2) < ids.index(n1)
    # pagination
    res = get_json(p_client, "/api/v1/notifications?limit=1", ptok)
    body = res.json()
    assert len(body["data"]) == 1 and body["pagination"]["has_more"] is True
    res = get_json(p_client, f"/api/v1/notifications?limit=1&cursor={body['pagination']['next_cursor']}", ptok)
    assert res.status_code == 200
    # mark read
    res = post_json(p_client, f"/api/v1/notifications/{n1}/read", {}, ptok)
    assert res.status_code == 200, res.json()
    n = res.json()["data"]["notification"]
    assert n["status"] == "READ" and n["read_at"] is not None
    first_read_at = n["read_at"]
    # re-read is a no-op (read_at unchanged)
    res = post_json(p_client, f"/api/v1/notifications/{n1}/read", {}, ptok)
    assert res.status_code == 200
    assert res.json()["data"]["notification"]["read_at"] == first_read_at
    # foreign notification -> 404 (isolation, not 403)
    res = post_json(t_client, f"/api/v1/notifications/{n1}/read", {}, ttok)
    assert res.status_code == 404
    assert res.json()["error"]["code"] == "RESOURCE_NOT_FOUND"


# ---------------------------------------------------------------------------
# REFUND_REJECTED / REFUND_CANCELLED -> parent (UX Patch 16)
# ---------------------------------------------------------------------------

def _create_refund(parent_client, atok: str, payment_id: str) -> str:
    amount = sql("SELECT amount::text FROM edutrust.payments WHERE id=%s", [payment_id])[0]
    r = post_json(parent_client, f"/api/v1/payments/{payment_id}/refund",
                  {"amount": amount, "currency": "DZD", "reason": "Full refund (R12 test)"},
                  atok, idem=f"rf-{uuid.uuid4()}")
    assert r.status_code == 201, r.content
    return r.json()["data"]["refund"]["refund_id"]


def test_refund_rejected_notifies_parent():
    client = Client()
    _, parent_client, parent_auth, booking_id, payment_id, _ = make_confirmed_payment()
    atok = admin_login(parent_client)
    refund_id = _create_refund(parent_client, atok, payment_id)
    res = post_json(parent_client, f"/api/v1/admin/refunds/{refund_id}/reject",
                    {"reason": "Not eligible (R12 test)"}, atok, idem=f"rr-{uuid.uuid4()}")
    assert res.status_code == 200, res.content
    assert res.json()["data"]["refund"]["status"] == "REJECTED"
    p_user = parent_user_id(booking_id)
    rows = notifications_for(p_user, refund_id)
    assert len(rows) == 1, rows
    n = rows[0]
    assert n["channel"] == "IN_APP" and n["status"] == "PENDING"
    assert n["event_type"] is None  # REFUND_REJECTED is not an enum member (no new enum authorized)
    assert n["entity_type"] == "refund" and n["title"] == "Refund request rejected" == n["body"]
    # visible in the parent's own list
    res = get_json(parent_client, "/api/v1/notifications", parent_auth["access_token"])
    assert any(i["id"] == n["id"] for i in res.json()["data"])


def test_refund_cancelled_notifies_parent():
    client = Client()
    _, parent_client, parent_auth, booking_id, payment_id, _ = make_confirmed_payment()
    atok = admin_login(parent_client)
    refund_id = _create_refund(parent_client, atok, payment_id)
    # cancel directly from REQUESTED (in DEV mock mode approve auto-submits to the
    # mock provider -> PROVIDER_PENDING, from which cancel is not allowed)
    res = post_json(parent_client, f"/api/v1/admin/refunds/{refund_id}/cancel",
                    {"reason": "Duplicate request (R12)"}, atok, idem=f"rc-{uuid.uuid4()}")
    assert res.status_code == 200, res.content
    assert res.json()["data"]["refund"]["status"] == "CANCELLED"
    p_user = parent_user_id(booking_id)
    rows = notifications_for(p_user, refund_id)
    assert len(rows) == 1, rows
    assert rows[0]["event_type"] is None and rows[0]["title"] == "Refund process cancelled"


# ---------------------------------------------------------------------------
# TEACHER_VERIFIED / TEACHER_REJECTED -> teacher (UX Patch 16)
# ---------------------------------------------------------------------------

def test_verification_decisions_notify_teacher():
    client = Client()
    otok = seed_ops(client)
    # APPROVED
    t_client, ttok, tid = teacher_with_token()
    vid = submit(t_client, ttok, "IDENTITY").json()["data"]["verification"]["id"]
    res = post_json(t_client, f"/api/v1/admin/teachers/{tid}/verify", {"verification_id": vid, "reviewer_note": "confirmed (R12)"}, otok)
    assert res.status_code == 200, res.content
    t_user = sql("SELECT user_id::text FROM edutrust.teacher_profiles WHERE id=%s", [tid])[0]
    rows = notifications_for(t_user, vid)
    assert len(rows) == 1, rows
    assert rows[0]["event_type"] == "TEACHER_VERIFIED" and rows[0]["title"] == "Verification approved"
    # REJECTED (fresh teacher + verification)
    t2_client, t2_tok, tid2 = teacher_with_token()
    vid2 = submit(t2_client, t2_tok, "IDENTITY").json()["data"]["verification"]["id"]
    res = post_json(t2_client, f"/api/v1/admin/teachers/{tid2}/reject",
                    {"verification_id": vid2, "rejection_reason": "Documents unclear (R12)"}, otok)
    assert res.status_code == 200, res.content
    t2_user = sql("SELECT user_id::text FROM edutrust.teacher_profiles WHERE id=%s", [tid2])[0]
    rows = notifications_for(t2_user, vid2)
    assert len(rows) == 1, rows
    assert rows[0]["event_type"] == "TEACHER_REJECTED" and rows[0]["title"] == "Verification rejected"


# ---------------------------------------------------------------------------
# payout failure metadata -> teacher + OPS/ADMIN (UX Patch 16)
# ---------------------------------------------------------------------------

def test_payout_failure_notifies_teacher_and_ops_admin():
    client = Client()
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = completed_with_report()
    atok = admin_login(parent_client)
    ops_tok = seed_ops(client)  # an OPS user that MUST be notified
    res = process_payout(parent_client, atok, teacher["teacher_id"], [session_id], force_failure=True)
    assert res.status_code == 201, res.content
    payout_id = sql("SELECT id::text FROM edutrust.payouts WHERE teacher_id=%s ORDER BY created_at DESC LIMIT 1",
                    [teacher["teacher_id"]])[0]
    assert sql("SELECT status::text FROM edutrust.payouts WHERE id=%s", [payout_id])[0] == "FAILED"
    title = "Payout failed; support/ops reviewing"
    t_user = sql("SELECT user_id::text FROM edutrust.teacher_profiles WHERE id=%s", [teacher["teacher_id"]])[0]
    assert len(notifications_for(t_user, payout_id)) == 1
    n = notifications_for(t_user, payout_id)[0]
    assert n["channel"] == "IN_APP" and n["status"] == "PENDING"
    assert n["event_type"] is None and n["entity_type"] == "payout" and n["title"] == title
    # every OPS/ADMIN user got exactly one for this payout (they are distinct from the teacher).
    # The recipient set is DISTINCT users: user_roles is (user_id, role), so a multi-role
    # account (e.g. OPS + ADMIN) appears twice in the role table but must be notified once.
    ops_admin_count = sql(
        "SELECT count(DISTINCT user_id)::int FROM edutrust.user_roles WHERE role IN ('OPS','ADMIN')"
    )[0]
    total = sql("SELECT count(*)::int FROM edutrust.notifications WHERE entity_id=%s AND title=%s", [payout_id, title])[0]
    distinct_recipients = sql(
        "SELECT count(DISTINCT user_id)::int FROM edutrust.notifications WHERE entity_id=%s AND title=%s", [payout_id, title]
    )[0]
    assert total == ops_admin_count + 1, (total, ops_admin_count)
    assert distinct_recipients == total, (distinct_recipients, total)
