"""R13 (VS10 plan candidate F3) — Admin monitoring completion.

Implements the two approved monitoring reads from API Architecture 21.2 that
were not yet implemented:

  GET /api/v1/admin/bookings          SUPPORT/OPS/ADMIN — 'Monitor bookings'
  GET /api/v1/admin/payments/:id      OPS/ADMIN         — 'Payment detail, redacted by default'

Conventions followed (established by VS4 dispute list / VS6 review reads):
- reads are audited: ADMIN_ACTION (action READ_ADMIN_BOOKINGS / READ_PAYMENT_DETAIL)
  + ADMIN_ACCESS security event (severity 2);
- list: status/id filters + from/to on created_at + keyset pagination
  (limit default 20 max 100, cursor -> next_cursor/has_more);
- detail redaction: the raw provider payload and normalized event payloads are
  NEVER returned (role matrix: even OPS/ADMIN get 'Limited/redacted'); their
  presence is exposed as booleans only.

No financial side effects, no schema change, no new enum/event values.
"""
import uuid

import django  # noqa: F401  (settings configured by conftest-less runner, same as sibling tests)
from django.db import connection
from django.test import Client

from tests.test_refund_service import make_confirmed_payment, seed_ops, seed_support, admin_login
from tests.test_vertical_slice_1 import get_json, post_json, auth_user


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def sql(sql: str, params: list | None = None):
    with connection.cursor() as cur:
        cur.execute(sql, params or [])
        return cur.fetchone()


def audit_count(action: str, entity: str) -> int:
    return sql(
        "SELECT count(*)::int FROM edutrust.event_ledger "
        "WHERE event_type='ADMIN_ACTION' AND entity_type=%s AND metadata->>'action'=%s",
        [entity, action],
    )[0]


def security_access_count(entity: str) -> int:
    return sql(
        "SELECT count(*)::int FROM edutrust.security_events "
        "WHERE event_type='ADMIN_ACCESS' AND metadata->>'entity'=%s",
        [entity],
    )[0]


def seed_roles(client: Client) -> dict:
    parent_client, parent_auth = auth_user("PARENT", "r13")
    teacher_client, teacher_auth = auth_user("TEACHER", "r13t")
    return {
        "parent_tok": parent_auth["access_token"],
        "teacher_tok": teacher_auth["access_token"],
        "support_tok": seed_support(client),
        "ops_tok": seed_ops(client),
        "admin_tok": admin_login(client),
    }


def get_bookings_list(tok: str, **params) -> tuple[int, dict]:
    client = Client()
    query = "&".join(f"{k}={v}" for k, v in params.items())
    res = get_json(client, f"/api/v1/admin/bookings?{query}".rstrip("?"), tok)
    return res.status_code, res.json()


def book_for_parent(teacher: dict, student_id: str, ptok: str, confirm: bool = True, complete: bool = False) -> dict:
    """Hold (and optionally pay/complete) a booking for an existing parent student.
    Returns booking/payment/session ids. Mirrors the E2E book_and_pay pattern."""
    from tests.test_payment_slice_2 import initiate
    client = Client()
    hold = post_json(client, "/api/v1/bookings/hold",
                     {"student_id": student_id, "teacher_subject_id": teacher["teacher_subject_id"],
                      "availability_slot_id": teacher["slot_id"]}, ptok, idem=f"hold-{uuid.uuid4()}")
    assert hold.status_code == 201, hold.content
    booking_id = hold.json()["data"]["booking"]["id"]
    payment_id = session_id = None
    if confirm or complete:
        payment_id = initiate(client, ptok, booking_id).json()["data"]["payment"]["id"]
        success = post_json(client, f"/api/v1/payments/{payment_id}/mock/succeed",
                            {"provider_event_id": f"evt-{uuid.uuid4()}"}, ptok)
        assert success.status_code == 200, success.content
        session_id = success.json()["data"]["session_id"]
        if complete:
            ttok = teacher["teacher_auth"]["access_token"]
            assert post_json(teacher["teacher_client"], f"/api/v1/sessions/{session_id}/start", {}, ttok).status_code == 200
            assert post_json(teacher["teacher_client"], f"/api/v1/sessions/{session_id}/complete", {}, ttok).status_code == 200
    return {"booking_id": booking_id, "payment_id": payment_id, "session_id": session_id}


def make_parent_with_three_bookings() -> dict:
    """One parent, three students, three bookings: HELD / BOOKED / COMPLETED."""
    from tests.test_payment_slice_2 import setup_teacher_with_slot, create_parent_student
    t1, t2, t3 = setup_teacher_with_slot(), setup_teacher_with_slot(), setup_teacher_with_slot()
    parent_client, parent_auth, student1 = create_parent_student()
    ptok = parent_auth["access_token"]
    student2 = post_json(parent_client, "/api/v1/students", {"display_name": "R13 S2"}, ptok, idem=f"st-{uuid.uuid4()}").json()["data"]["id"]
    student3 = post_json(parent_client, "/api/v1/students", {"display_name": "R13 S3"}, ptok, idem=f"st-{uuid.uuid4()}").json()["data"]["id"]
    held = book_for_parent(t1, student1, ptok, confirm=False)
    booked = book_for_parent(t2, student2, ptok, confirm=True)
    completed = book_for_parent(t3, student3, ptok, confirm=True, complete=True)
    parent_id = sql("SELECT parent_id::text FROM edutrust.bookings WHERE id=%s", [booked["booking_id"]])[0]
    return {"parent_id": parent_id, "held": held, "booked": booked, "completed": completed}


# ---------------------------------------------------------------------------
# role matrix
# ---------------------------------------------------------------------------

def test_bookings_list_role_matrix():
    client = Client()
    roles = seed_roles(client)
    # create one booking so the list is non-empty for the authorized callers
    make_confirmed_payment()
    for name, tok in (("parent", roles["parent_tok"]), ("teacher", roles["teacher_tok"])):
        st, body = get_bookings_list(tok)
        assert st == 403, (name, st, body)
        assert body["error"]["code"] == "FORBIDDEN"
    for name in ("support", "ops", "admin"):
        st, body = get_bookings_list(roles[f"{name}_tok"])
        assert st == 200, (name, st, body)
        assert "data" in body and "pagination" in body


def test_payment_detail_role_matrix():
    client = Client()
    roles = seed_roles(client)
    _, _, _, _, payment_id, _ = make_confirmed_payment()
    path = f"/api/v1/admin/payments/{payment_id}"
    for name, tok in (("parent", roles["parent_tok"]), ("teacher", roles["teacher_tok"]), ("support", roles["support_tok"])):
        res = get_json(Client(), path, tok)
        assert res.status_code == 403, (name, res.status_code, res.json())
        assert res.json()["error"]["code"] == "FORBIDDEN"
    for name in ("ops", "admin"):
        res = get_json(Client(), path, roles[f"{name}_tok"])
        assert res.status_code == 200, (name, res.status_code, res.json())
        assert "payment" in res.json()["data"]


# ---------------------------------------------------------------------------
# GET /admin/bookings — contents, filters, pagination, audit
# ---------------------------------------------------------------------------

def test_bookings_list_contents_filters_and_audit():
    client = Client()
    roles = seed_roles(client)
    admin_tok = roles["admin_tok"]
    seed = make_parent_with_three_bookings()
    parent_id, held, booked, completed = seed["parent_id"], seed["held"], seed["booked"], seed["completed"]

    before_audit = audit_count("READ_ADMIN_BOOKINGS", "bookings")
    before_sec = security_access_count("bookings")
    st, body = get_bookings_list(admin_tok, parent_id=parent_id)
    assert st == 200, body
    items = body["data"]
    assert len(items) == 3, items
    by_id = {i["id"]: i for i in items}
    assert by_id[held["booking_id"]]["status"] == "HELD" and by_id[held["booking_id"]]["payment_id"] is None
    assert by_id[held["booking_id"]]["session_id"] is None and by_id[held["booking_id"]]["hold_expires_at"] is not None
    assert by_id[booked["booking_id"]]["status"] == "BOOKED"
    assert by_id[booked["booking_id"]]["payment_status"] == "CONFIRMED"
    assert by_id[booked["booking_id"]]["payment_id"] == booked["payment_id"]
    assert by_id[booked["booking_id"]]["session_status"] == "SCHEDULED"
    assert by_id[booked["booking_id"]]["parent_display_name"] and by_id[booked["booking_id"]]["teacher_public_name"]
    assert by_id[booked["booking_id"]]["subject_name"] and by_id[booked["booking_id"]]["academic_level_name"]
    assert by_id[booked["booking_id"]]["price_amount"] and by_id[booked["booking_id"]]["currency"] == "DZD"
    assert by_id[completed["booking_id"]]["status"] == "COMPLETED"
    assert by_id[completed["booking_id"]]["session_status"] == "COMPLETED"
    # audit: exactly one list read
    assert audit_count("READ_ADMIN_BOOKINGS", "bookings") == before_audit + 1
    assert security_access_count("bookings") == before_sec + 1

    # status filter
    st, body = get_bookings_list(admin_tok, parent_id=parent_id, status="BOOKED")
    assert st == 200 and [i["id"] for i in body["data"]] == [booked["booking_id"]], body
    # student filter
    student_id = sql("SELECT student_id::text FROM edutrust.bookings WHERE id=%s", [held["booking_id"]])[0]
    st, body = get_bookings_list(admin_tok, parent_id=parent_id, student_id=student_id)
    assert st == 200 and [i["id"] for i in body["data"]] == [held["booking_id"]], body
    # from/to window: everything created after 2000-01-01 -> ours; before -> none
    st, body = get_bookings_list(admin_tok, parent_id=parent_id, **{"from": "2000-01-01T00:00:00Z"})
    assert st == 200 and len(body["data"]) == 3
    st, body = get_bookings_list(admin_tok, parent_id=parent_id, to="2000-01-01T00:00:00Z")
    assert st == 200 and body["data"] == [] and body["pagination"]["has_more"] is False


def test_bookings_list_pagination():
    client = Client()
    roles = seed_roles(client)
    admin_tok = roles["admin_tok"]
    seed = make_parent_with_three_bookings()
    parent_id = seed["parent_id"]
    st, body = get_bookings_list(admin_tok, parent_id=parent_id, limit="2")
    assert st == 200, body
    page1 = body["data"]
    assert len(page1) == 2 and body["pagination"]["has_more"] is True
    cursor = body["pagination"]["next_cursor"]
    assert cursor == page1[-1]["id"]
    st, body = get_bookings_list(admin_tok, parent_id=parent_id, limit="2", cursor=cursor)
    assert st == 200
    assert len(body["data"]) == 1 and body["pagination"]["has_more"] is False
    assert body["pagination"]["next_cursor"] is None
    # invalid limit falls back to default (no 500)
    st, body = get_bookings_list(admin_tok, parent_id=parent_id, limit="abc")
    assert st == 200 and body["pagination"]["limit"] == 20


# ---------------------------------------------------------------------------
# GET /admin/payments/:id — fields, redaction, refunds/events, 404, audit
# ---------------------------------------------------------------------------

def test_payment_detail_fields_and_redaction():
    client = Client()
    roles = seed_roles(client)
    ops_tok = roles["ops_tok"]
    _, _, _, booking_id, payment_id, session_id = make_confirmed_payment()

    before_audit = audit_count("READ_PAYMENT_DETAIL", "payment")
    before_sec = security_access_count("payment")
    res = get_json(Client(), f"/api/v1/admin/payments/{payment_id}", ops_tok)
    assert res.status_code == 200, res.json()
    data = res.json()["data"]
    p = data["payment"]
    assert p["id"] == payment_id and p["booking_id"] == booking_id
    assert p["status"] == "CONFIRMED" and p["amount"] and p["currency"] == "DZD"
    assert p["provider"] == "OTHER" and p["provider_transaction_id"]
    assert p["raw_provider_payload_present"] is True  # mock initiate stores a payload
    assert "raw_provider_payload" not in p
    b = data["booking"]
    assert b["booking_number"] and b["status"] == "BOOKED"
    assert b["teacher_public_name"] and b["student_display_name"] and b["subject_name"]
    # refunds: none yet; provider events: exactly the mock confirm event
    assert data["refunds"] == []
    assert len(data["provider_events"]) == 1, data["provider_events"]
    ev = data["provider_events"][0]
    assert ev["normalized_payload_present"] is True
    assert "normalized_payload" not in ev and "payload" not in ev
    # the mock payload content must not leak anywhere in the response
    assert "MockPaymentProvider" not in res.content.decode()
    # audit: exactly one detail read
    assert audit_count("READ_PAYMENT_DETAIL", "payment") == before_audit + 1
    assert security_access_count("payment") == before_sec + 1


def test_payment_detail_unknown_id_404():
    client = Client()
    roles = seed_roles(client)
    res = get_json(Client(), f"/api/v1/admin/payments/{uuid.uuid4()}", roles["admin_tok"])
    assert res.status_code == 404
    assert res.json()["error"]["code"] == "RESOURCE_NOT_FOUND"


def test_payment_detail_refund_summary():
    from tests.test_refund_booking_transition import create_full_refund_to_provider_pending
    client = Client()
    roles = seed_roles(client)
    admin_tok = roles["admin_tok"]
    _, _, _, _, payment_id, _ = make_confirmed_payment()
    amount = sql("SELECT amount::text FROM edutrust.payments WHERE id=%s", [payment_id])[0]
    refund_id = create_full_refund_to_provider_pending(client, admin_tok, payment_id, amount)
    res = get_json(Client(), f"/api/v1/admin/payments/{payment_id}", roles["ops_tok"])
    assert res.status_code == 200, res.json()
    data = res.json()["data"]
    refunds = data["refunds"]
    assert len(refunds) == 1
    r = refunds[0]
    assert r["id"] == refund_id and r["refund_type"] == "FULL" and r["status"] == "PROVIDER_PENDING"
    assert r["requested_amount"] == data["payment"]["amount"]

# ---------------------------------------------------------------------------
# A-49 / A-50 (High-Fidelity UI Design v1.0) admin monitoring screen data:
#   A-49 Booking Monitoring  -> bookings list carries the active-dispute
#                               reference (dispute column) + session column.
#   A-50 Payment Monitoring  -> payments list gains provider/status filters
#                               + refund/reconciliation indicators; the raw
#                               provider payload stays hidden (presence
#                               boolean only), matching the A-50 rule "Raw
#                               provider payload hidden by default".
# ---------------------------------------------------------------------------

def get_payments_list(tok: str, **params) -> tuple[int, dict]:
    client = Client()
    query = "&".join(f"{k}={v}" for k, v in params.items())
    res = get_json(client, f"/api/v1/admin/payments?{query}".rstrip("?"), tok)
    return res.status_code, res.json()


def _find(items: list[dict], id: str) -> dict:
    for item in items:
        if item["id"] == id:
            return item
    raise AssertionError(f"id {id} not in list of {len(items)} rows")


def _user_id_from_token(token: str) -> str:
    import os
    import jwt
    payload = jwt.decode(token, os.environ["JWT_SECRET"], algorithms=["HS256"])
    return payload["sub"]


def test_payments_list_indicators_and_redaction():
    """A-50: indicators present; refund/reconciliation state tracks refunds;
    raw payload is NEVER serialized (presence boolean only)."""
    client = Client()
    roles = seed_roles(client)
    admin_tok = roles["admin_tok"]
    _, _, _, _, payment_id, _ = make_confirmed_payment()
    before_audit = audit_count("READ_ADMIN_PAYMENTS", "payments")
    code, body = get_payments_list(admin_tok)
    assert code == 200, body
    p = _find(body["data"], payment_id)
    assert p["provider"] == "OTHER" and p["status"] == "CONFIRMED"
    assert p["refund_count"] == 0 and p["latest_refund_status"] is None
    assert p["has_reconciliation"] is False
    assert p["raw_provider_payload_present"] is True  # mock stub payload
    assert "raw_provider_payload" not in p
    assert audit_count("READ_ADMIN_PAYMENTS", "payments") == before_audit + 1
    # refund indicator: create a full refund -> PROVIDER_PENDING
    from tests.test_refund_booking_transition import create_full_refund_to_provider_pending
    amount = sql("SELECT amount::text FROM edutrust.payments WHERE id=%s", [payment_id])[0]
    refund_id = create_full_refund_to_provider_pending(client, admin_tok, payment_id, amount)
    code, body = get_payments_list(admin_tok)
    p = _find(body["data"], payment_id)
    assert p["refund_count"] == 1 and p["latest_refund_status"] == "PROVIDER_PENDING"
    assert p["has_reconciliation"] is False
    # manual reconciliation recorded (VS8 reconcile path shape; the v1.3
    # trigger requires reconciled_by_user_id for MANUAL_RECONCILIATION)
    with connection.cursor() as cur:
        cur.execute(
            "UPDATE edutrust.refunds SET reconciliation_source='MANUAL_RECONCILIATION', "
            "reconciliation_reference='BANK-REF-R13', reconciled_at=now(), reconciled_by_user_id=%s "
            "WHERE id=%s", [_user_id_from_token(admin_tok), refund_id])
    code, body = get_payments_list(admin_tok)
    p = _find(body["data"], payment_id)
    assert p["has_reconciliation"] is True


def test_payments_list_provider_and_status_filters():
    """A-50: provider + status filters narrow the table; unknown values are
    ignored (no 500), consistent with the bookings-list convention."""
    client = Client()
    roles = seed_roles(client)
    admin_tok = roles["admin_tok"]
    _, _, _, _, paid_id, _ = make_confirmed_payment()
    # a second, FAILED payment (initiate + mock failure, never confirmed)
    from tests.test_payment_slice_2 import make_held_booking, initiate
    t2, pc2, pa2, booking_id = make_held_booking()
    ptok2 = pa2["access_token"]
    fail_pay = initiate(pc2, ptok2, booking_id).json()["data"]["payment"]
    assert post_json(pc2, f"/api/v1/payments/{fail_pay['id']}/mock/fail",
                     {"provider_event_id": f"evt-{uuid.uuid4()}"}, ptok2).status_code == 200
    code, body = get_payments_list(admin_tok)
    assert code == 200
    all_rows = body["data"]
    assert _find(all_rows, paid_id)["status"] == "CONFIRMED"
    assert _find(all_rows, fail_pay["id"])["status"] == "FAILED"
    # provider filter: mock payments are provider OTHER
    code, body = get_payments_list(admin_tok, provider="OTHER")
    assert code == 200 and _find(body["data"], paid_id) and _find(body["data"], fail_pay["id"])
    code, body = get_payments_list(admin_tok, provider="CIB")
    assert code == 200 and all(r["provider"] != "OTHER" for r in body["data"])
    # status filter
    code, body = get_payments_list(admin_tok, status="CONFIRMED")
    assert code == 200 and _find(body["data"], paid_id) and all(r["status"] == "CONFIRMED" for r in body["data"])
    code, body = get_payments_list(admin_tok, status="FAILED")
    assert code == 200 and _find(body["data"], fail_pay["id"]) and all(r["status"] == "FAILED" for r in body["data"])
    # combined + unknown values ignored
    code, body = get_payments_list(admin_tok, provider="OTHER", status="CONFIRMED")
    assert code == 200 and _find(body["data"], paid_id) and all(r["status"] == "CONFIRMED" for r in body["data"])
    code, body = get_payments_list(admin_tok, provider="NOT_A_PROVIDER", status="NOPE")
    assert code == 200 and len(body["data"]) == len(all_rows)


def test_bookings_list_dispute_reference():
    """A-49: booking row exposes the ACTIVE dispute (OPEN/UNDER_REVIEW) for
    the dispute column; resolved disputes are no longer shown as active."""
    client = Client()
    roles = seed_roles(client)
    admin_tok = roles["admin_tok"]
    from tests.test_session_slice_3 import create_completed_session
    teacher, parent_client, parent_auth, booking_id, _, session_id = create_completed_session()
    ptok = parent_auth["access_token"]
    from tests.test_dispute_resolve import open_dispute
    # completed booking, no dispute yet
    code, body = get_bookings_list(admin_tok)
    row = _find(body["data"], booking_id)
    assert row["status"] == "COMPLETED" and row["session_status"] == "COMPLETED"
    assert row["dispute_id"] is None and row["dispute_status"] is None
    # open a dispute -> appears as active
    d = open_dispute(parent_client, ptok, {"session_id": session_id, "category": "OTHER",
                                           "description": "A-49 dispute column check"})
    assert d.status_code == 201, d.content
    dispute_id = d.json()["data"]["dispute"]["id"]
    code, body = get_bookings_list(admin_tok)
    row = _find(body["data"], booking_id)
    assert row["dispute_id"] == dispute_id and row["dispute_status"] == "OPEN"
    # resolve -> active reference disappears
    from tests.test_dispute_resolve import resolve
    r = resolve(client, admin_tok, dispute_id, {"resolution": "Resolved for A-49 test.", "action": "NO_ACTION"})
    assert r.status_code == 200, r.content
    code, body = get_bookings_list(admin_tok)
    row = _find(body["data"], booking_id)
    assert row["dispute_id"] is None and row["dispute_status"] is None
