"""R2 Dispute Completion — plan P5/P6/P7 decided defaults (post-R10).

Baseline before this file: 406 tests (foundation + VS1..VS9 + R4..R9).

Covers the three contract gaps the roadmap left to R2:
  P5 lifecycle mechanisms:  OPEN -> UNDER_REVIEW review/assignment endpoint;
                            REJECTED conclusion via resolve {outcome};
                            OPEN -> CANCELLED cancel endpoint (opener/ADMIN,
                            SAFETY excluded).
  P6 account actions:        ACCOUNT_SUSPENSION_RECOMMENDED (record-only) and
                            ACCOUNT_SUSPENDED (ADMIN-only, nested R10
                            suspend_user; target = dispute's non-opener party
                            or explicit target_user_id among the parties).
  P7 evidence[]:             accepted and ignored (schema frozen), count
                            recorded in DISPUTE_OPENED metadata.
"""
from __future__ import annotations

import uuid

import django
from django.db import connection
from django.test import Client

django.setup()

from tests.test_payment_slice_2 import event_count
from tests.test_session_slice_3 import make_scheduled_session
from tests.test_vertical_slice_1 import post_json
from tests.test_vertical_slice_4 import admin_login
from tests.test_vertical_slice_6 import seed_operator


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def login(client, email: str) -> dict:
    r = post_json(client, "/api/v1/auth/login", {"identifier": email, "password": "StrongPassword123!"})
    assert r.status_code == 200, r.content
    return {"access_token": r.json()["data"]["access_token"], "user_id": r.json()["data"]["user_id"]}


def ops_login(client, prefix: str) -> dict:
    return login(client, seed_operator("OPS", prefix))


def open_dispute(client, token, body: dict, idem=None):
    return post_json(client, "/api/v1/disputes", body, token, idem=idem or f"disp-{uuid.uuid4()}")


def resolve(client, token, dispute_id, body: dict, idem=None):
    return post_json(client, f"/api/v1/admin/disputes/{dispute_id}/resolve", body, token, idem=idem or f"dres-{uuid.uuid4()}")


def review(client, token, dispute_id, idem=None):
    return post_json(client, f"/api/v1/admin/disputes/{dispute_id}/review", {}, token, idem=idem)


def cancel(client, token, dispute_id, body: dict, idem=None):
    return post_json(client, f"/api/v1/disputes/{dispute_id}/cancel", body, token, idem=idem)


def dispute_row(dispute_id) -> dict:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT status::text, resolution, assigned_admin_user_id::text, resolved_at IS NOT NULL "
            "FROM edutrust.disputes WHERE id=%s", [dispute_id])
        s, res, assigned, resolved = cur.fetchone()
    return {"status": s, "resolution": res, "assigned": assigned, "resolved": resolved}


def user_status(user_id) -> str:
    with connection.cursor() as cur:
        cur.execute("SELECT status::text FROM edutrust.users WHERE id=%s", [user_id])
        return cur.fetchone()[0]


def last_event_meta(event_type, entity_id):
    import json
    with connection.cursor() as cur:
        cur.execute(
            "SELECT metadata FROM edutrust.event_ledger WHERE event_type=%s AND entity_id::text=%s "
            "ORDER BY created_at DESC LIMIT 1", [event_type, str(entity_id)])
        row = cur.fetchone()
    if not row:
        return None
    return json.loads(row[0]) if isinstance(row[0], str) else row[0]


def notify_titles(user_id, entity_id) -> list[str]:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT title FROM edutrust.notifications WHERE user_id=%s AND entity_id=%s ORDER BY created_at DESC",
            [user_id, str(entity_id)])
        return [r[0] for r in cur.fetchall()]


def dispute_on_session(client, auth, session_id, category="SESSION_QUALITY", extra=None):
    body = {"session_id": session_id, "category": category,
            "description": "The session did not match the agreed scope."}
    body.update(extra or {})
    r = open_dispute(client, auth["access_token"], body)
    assert r.status_code == 201, r.content
    return r.json()["data"]["dispute"]["id"]


# ---------------------------------------------------------------------------
# P5 — review / assignment (OPEN -> UNDER_REVIEW)
# ---------------------------------------------------------------------------

def test_review_open_to_under_review_assigns_actor():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    c = Client()
    ops = ops_login(c, "ops-rev")
    did = dispute_on_session(parent_client, parent_auth, session_id)
    r = review(parent_client, ops["access_token"], did)
    assert r.status_code == 200, r.content
    row = dispute_row(did)
    assert row["status"] == "UNDER_REVIEW"
    assert row["assigned"] == ops["user_id"]
    assert event_count("ADMIN_ACTION", did) >= 1
    assert "Dispute under review" in notify_titles(parent_auth["user_id"], did)


def test_review_from_open_only():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    c = Client()
    ops = ops_login(c, "ops-rev2")
    did = dispute_on_session(parent_client, parent_auth, session_id)
    assert review(parent_client, ops["access_token"], did).status_code == 200
    # already UNDER_REVIEW -> 409
    assert review(parent_client, ops["access_token"], did).status_code == 409
    # concluded -> 409
    admin = admin_login(c, "adm-rev")
    r = resolve(parent_client, admin,
                did, {"resolution": "finished", "action": "NO_ACTION", "outcome": "REJECTED"})
    assert r.status_code == 200, r.content
    assert review(parent_client, ops["access_token"], did).status_code == 409


# ---------------------------------------------------------------------------
# P5 — REJECTED conclusion via resolve {outcome}
# ---------------------------------------------------------------------------

def test_reject_outcome_from_open():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    c = Client()
    admin = admin_login(c, "adm-rej")
    did = dispute_on_session(parent_client, parent_auth, session_id)
    r = resolve(parent_client, admin, did,
                {"resolution": "Claim invalid: insufficient evidence.", "action": "NO_ACTION", "outcome": "REJECTED"})
    assert r.status_code == 200, r.content
    row = dispute_row(did)
    assert row["status"] == "REJECTED"
    assert row["resolved"] is True
    meta = last_event_meta("DISPUTE_RESOLVED", did)
    assert meta.get("outcome") == "REJECTED"
    assert "Dispute rejected" in notify_titles(parent_auth["user_id"], did)


def test_reject_outcome_from_under_review():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    c = Client()
    ops = ops_login(c, "ops-rej2")
    admin = admin_login(c, "adm-rej2")
    did = dispute_on_session(parent_client, parent_auth, session_id)
    assert review(parent_client, ops["access_token"], did).status_code == 200
    r = resolve(parent_client, admin, did,
                {"resolution": "Claim invalid after review.", "action": "NO_ACTION", "outcome": "REJECTED"})
    assert r.status_code == 200, r.content
    assert dispute_row(did)["status"] == "REJECTED"


def test_reject_validation():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    c = Client()
    admin = admin_login(c, "adm-rej3")
    did = dispute_on_session(parent_client, parent_auth, session_id)
    base = {"resolution": "Claim invalid: insufficient evidence.", "action": "NO_ACTION", "outcome": "REJECTED"}
    bad_action = dict(base, action="WARNING")
    assert resolve(parent_client, admin, did, bad_action).status_code == 400
    bad_refund = dict(base, refund_amount="10.00")
    assert resolve(parent_client, admin, did, bad_refund).status_code == 400
    bad_account = dict(base, account_action="ACCOUNT_SUSPENDED")
    assert resolve(parent_client, admin, did, bad_account).status_code == 400
    bad_outcome = dict(base, outcome="REOPENED")
    assert resolve(parent_client, admin, did, bad_outcome).status_code == 400
    # the dispute is untouched
    assert dispute_row(did)["status"] == "OPEN"


def test_reject_safety_requires_admin():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    c = Client()
    ops = ops_login(c, "ops-srej")
    admin = admin_login(c, "adm-srej")
    did = dispute_on_session(parent_client, parent_auth, session_id, category="SAFETY")
    body = {"resolution": "Claim invalid.", "action": "NO_ACTION", "outcome": "REJECTED"}
    assert resolve(parent_client, ops["access_token"], did, body).status_code == 403
    r = resolve(parent_client, admin, did, body)
    assert r.status_code == 200, r.content
    assert dispute_row(did)["status"] == "REJECTED"


# ---------------------------------------------------------------------------
# P5 — CANCELLED (opener or ADMIN; OPEN only; SAFETY never)
# ---------------------------------------------------------------------------

def test_cancel_by_opener_open_only():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    c = Client()
    ops = ops_login(c, "ops-can")
    did = dispute_on_session(parent_client, parent_auth, session_id)
    r = cancel(parent_client, parent_auth["access_token"], did, {"reason": "Issue resolved directly with the teacher."})
    assert r.status_code == 200, r.content
    row = dispute_row(did)
    assert row["status"] == "CANCELLED"
    assert row["resolved"] is True
    assert "resolved directly" in row["resolution"]
    assert event_count("ADMIN_ACTION", did) >= 1
    # terminal: cancel again -> 409
    assert cancel(parent_client, parent_auth["access_token"], did, {"reason": "again"}).status_code == 409
    # cannot cancel once under review
    did2 = dispute_on_session(parent_client, parent_auth, session_id, extra={"booking_id": booking_id})
    assert review(parent_client, ops["access_token"], did2).status_code == 200
    assert cancel(parent_client, parent_auth["access_token"], did2, {"reason": "too late"}).status_code == 409


def test_cancel_authority_opener_or_admin():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    c = Client()
    admin = admin_login(c, "adm-can")
    ops = ops_login(c, "ops-can2")
    did = dispute_on_session(parent_client, parent_auth, session_id)
    # OPS is NOT an authority on cancel (view role gate).
    assert cancel(parent_client, ops["access_token"], did, {"reason": "ops attempt"}).status_code == 403
    # ADMIN cancels the opener's dispute -> opener notified.
    r = cancel(parent_client, admin, did, {"reason": "Withdrawn after platform review."})
    assert r.status_code == 200, r.content
    assert dispute_row(did)["status"] == "CANCELLED"
    assert "Dispute cancelled" in notify_titles(parent_auth["user_id"], did)


def test_cancel_safety_forbidden():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    c = Client()
    admin = admin_login(c, "adm-scan")
    did = dispute_on_session(parent_client, parent_auth, session_id, category="SAFETY")
    assert cancel(parent_client, parent_auth["access_token"], did, {"reason": "withdraw safety"}).status_code == 409
    assert cancel(parent_client, admin, did, {"reason": "admin cancels safety"}).status_code == 409
    assert dispute_row(did)["status"] == "OPEN"


def test_cancel_reason_required():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    did = dispute_on_session(parent_client, parent_auth, session_id)
    assert cancel(parent_client, parent_auth["access_token"], did, {}).status_code == 400
    assert cancel(parent_client, parent_auth["access_token"], did, {"reason": "x"}).status_code == 400
    assert dispute_row(did)["status"] == "OPEN"


# ---------------------------------------------------------------------------
# P6 — account actions
# ---------------------------------------------------------------------------

def test_account_suspension_recommended_record_only():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    c = Client()
    ops = ops_login(c, "ops-rec")
    did = dispute_on_session(parent_client, parent_auth, session_id)
    r = resolve(parent_client, ops["access_token"], did,
                {"resolution": "Repeat no-shows warrant suspension review.",
                 "action": "ACCOUNT_SUSPENSION_RECOMMENDED"})
    assert r.status_code == 200, r.content
    assert dispute_row(did)["status"] == "RESOLVED"
    meta = last_event_meta("DISPUTE_RESOLVED", did)
    assert meta.get("account_action") == "ACCOUNT_SUSPENSION_RECOMMENDED"
    assert meta.get("account_target_user_id") == teacher["teacher_auth"]["user_id"]
    # record-only: the target is NOT suspended
    assert user_status(teacher["teacher_auth"]["user_id"]) == "ACTIVE"
    # OPS/ADMIN triage notified
    titles = notify_titles(ops["user_id"], did)
    assert "Account suspension recommended" in titles


def test_account_suspended_admin_only():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    c = Client()
    ops = ops_login(c, "ops-susp")
    admin = admin_login(c, "adm-susp")
    did = dispute_on_session(parent_client, parent_auth, session_id)
    body = {"resolution": "Confirmed safety violation by the teacher.", "action": "ACCOUNT_SUSPENDED"}
    # OPS -> 403 (SM §18.2: suspend is ADMIN-only)
    assert resolve(parent_client, ops["access_token"], did, body).status_code == 403
    r = resolve(parent_client, admin, did, body)
    assert r.status_code == 200, r.content
    assert dispute_row(did)["status"] == "RESOLVED"
    # default target = non-opener party (opener is the parent -> teacher)
    assert user_status(teacher["teacher_auth"]["user_id"]) == "SUSPENDED"


def test_account_suspended_target_validation():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    c = Client()
    admin = admin_login(c, "adm-susp2")
    did = dispute_on_session(parent_client, parent_auth, session_id)
    body = {"resolution": "Suspension warranted.", "action": "ACCOUNT_SUSPENDED",
            "target_user_id": str(uuid.uuid4())}
    assert resolve(parent_client, admin, did, body).status_code == 400
    assert dispute_row(did)["status"] == "OPEN"
    # explicit target among the parties is accepted (opener-side here)
    body["target_user_id"] = parent_auth["user_id"]
    r = resolve(parent_client, admin, did, body)
    assert r.status_code == 200, r.content
    assert user_status(parent_auth["user_id"]) == "SUSPENDED"
    assert user_status(teacher["teacher_auth"]["user_id"]) == "ACTIVE"


def test_account_action_mirror_validation():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    c = Client()
    admin = admin_login(c, "adm-mirror")
    did = dispute_on_session(parent_client, parent_auth, session_id)
    body = {"resolution": "Suspension warranted.", "action": "ACCOUNT_SUSPENDED",
            "account_action": "ACCOUNT_SUSPENSION_RECOMMENDED"}
    assert resolve(parent_client, admin, did, body).status_code == 400
    body["account_action"] = "ACCOUNT_SUSPENDED"
    r = resolve(parent_client, admin, did, body)
    assert r.status_code == 200, r.content


# ---------------------------------------------------------------------------
# P7 — evidence[] accept-and-ignore + count in opening event
# ---------------------------------------------------------------------------

def test_evidence_count_recorded_p7():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    r = open_dispute(parent_client, parent_auth["access_token"],
                     {"session_id": session_id, "category": "SESSION_QUALITY",
                      "description": "Evidence attached.",
                      "evidence": ["file://a.png", "file://b.png", "file://c.png"]})
    assert r.status_code == 201, r.content
    did = r.json()["data"]["dispute"]["id"]
    meta = last_event_meta("DISPUTE_OPENED", did)
    assert meta.get("evidence_count") == 3
    assert meta.get("overlay_only") is True
