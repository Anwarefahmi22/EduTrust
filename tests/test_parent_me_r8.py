"""R8 — Parent completion (API §6.2–6.3 + PRD §8.1).

  GET   /api/v1/parents/me             PARENT  (profile read)
  PATCH /api/v1/parents/me             PARENT  (preferred_language ar/fr/en,
                                       full_name, phone_e164, email)
  GET   /api/v1/parents/me/dashboard   PARENT  (dashboard summary)

Recorded decisions (see services R8 comment block): contract fields +
phone/email on read; language allowlist; email/phone uniqueness -> 409;
SECURITY_EVENT only for login-identifier changes (no PARENT_PROFILE_UPDATED
enum value); dashboard shape defined as counts + next_session (§6.1 is a
one-liner).
"""
import uuid

from django.db import connection

from tests.test_vertical_slice_1 import auth_user, post_json, get_json, patch_json, create_parent_student


def sql(q, params=()):
    with connection.cursor() as cur:
        cur.execute(q, list(params))
        return cur.fetchall()


def parent_client():
    client, auth = auth_user("PARENT", "parent-r8")
    return client, auth


def test_get_parents_me_contract_fields():
    client, auth = parent_client()
    res = get_json(client, "/api/v1/parents/me", auth["access_token"])
    assert res.status_code == 200, res.content
    data = res.json()["data"]
    assert data["user_id"] == auth["user_id"]
    assert data["preferred_language"] == "ar"  # DDL default
    for field in ("id", "full_name", "created_at", "phone_e164", "email"):
        assert field in data
    assert data["full_name"]


def test_patch_preferred_language_and_allowlist():
    client, auth = parent_client()
    tok = auth["access_token"]
    res = patch_json(client, "/api/v1/parents/me", {"preferred_language": "fr"}, tok)
    assert res.status_code == 200, res.content
    assert res.json()["data"]["preferred_language"] == "fr"
    assert get_json(client, "/api/v1/parents/me", tok).json()["data"]["preferred_language"] == "fr"
    bad = patch_json(client, "/api/v1/parents/me", {"preferred_language": "de"}, tok)
    assert bad.status_code == 400, bad.content
    assert bad.json()["error"]["details"]["field"] == "preferred_language"


def test_patch_name_and_login_identifier_change():
    client, auth = parent_client()
    tok = auth["access_token"]
    new_email = f"r8-new-{uuid.uuid4().hex[:8]}@example.com"
    new_phone = f"+2135550{uuid.uuid4().hex[:6]}"
    res = patch_json(client, "/api/v1/parents/me",
                     {"full_name": "Ahmed Benali", "email": new_email, "phone_e164": new_phone}, tok)
    assert res.status_code == 200, res.content
    data = res.json()["data"]
    assert data["full_name"] == "Ahmed Benali" and data["email"] == new_email
    # SECURITY_EVENT logged for identifier change (PRD §8.1)
    ev = sql("SELECT count(*) FROM edutrust.event_ledger WHERE event_type='SECURITY_EVENT' AND entity_id=%s AND metadata::text LIKE %s",
             [auth["user_id"], "%LOGIN_IDENTIFIER_CHANGED%"])[0][0]
    assert ev == 1
    # name-only change writes no event
    before = sql("SELECT count(*) FROM edutrust.event_ledger WHERE entity_id=%s", [auth["user_id"]])[0][0]
    assert patch_json(client, "/api/v1/parents/me", {"full_name": "Ahmed B."}, tok).status_code == 200
    after = sql("SELECT count(*) FROM edutrust.event_ledger WHERE entity_id=%s", [auth["user_id"]])[0][0]
    assert after == before
    # login works with the NEW identifier
    login = post_json(client, "/api/v1/auth/login", {"identifier": new_email, "password": "StrongPassword123!"})
    assert login.status_code == 200, login.content


def test_patch_identifier_conflicts_409():
    client, auth = parent_client()
    other_client, other_auth = parent_client()
    other_email = sql("SELECT email::text FROM edutrust.users WHERE id=%s", [other_auth["user_id"]])[0][0]
    other_phone = f"+2135551{uuid.uuid4().hex[:6]}"
    assert patch_json(other_client, "/api/v1/parents/me", {"phone_e164": other_phone}, other_auth["access_token"]).status_code == 200
    tok = auth["access_token"]
    res = patch_json(client, "/api/v1/parents/me", {"email": other_email}, tok)
    assert res.status_code == 409 and res.json()["error"]["code"] == "EMAIL_IN_USE"
    res = patch_json(client, "/api/v1/parents/me", {"phone_e164": other_phone}, tok)
    assert res.status_code == 409 and res.json()["error"]["code"] == "PHONE_IN_USE"
    # empty values rejected
    assert patch_json(client, "/api/v1/parents/me", {"email": "  "}, tok).status_code == 400
    assert patch_json(client, "/api/v1/parents/me", {"full_name": ""}, tok).status_code == 400


def test_patch_unknown_fields_returns_current():
    client, auth = parent_client()
    tok = auth["access_token"]
    res = patch_json(client, "/api/v1/parents/me", {"is_admin": True, "balance": "999"}, tok)
    assert res.status_code == 200, res.content
    assert res.json()["data"]["user_id"] == auth["user_id"]


def test_parents_me_teacher_role_403():
    from tests.test_vertical_slice_1 import auth_user as auth_any
    teacher_client, teacher_auth = auth_any("TEACHER", "teacher-r8")
    assert get_json(teacher_client, "/api/v1/parents/me", teacher_auth["access_token"]).status_code == 403
    assert get_json(teacher_client, "/api/v1/parents/me/dashboard", teacher_auth["access_token"]).status_code == 403


def test_dashboard_empty_parent_zeroed():
    client, auth = parent_client()
    res = get_json(client, "/api/v1/parents/me/dashboard", auth["access_token"])
    assert res.status_code == 200, res.content
    data = res.json()["data"]
    assert data["students"]["count"] == 0
    assert data["bookings"] == {"action_required": 0, "upcoming": 0, "completed": 0, "cancelled": 0}
    assert data["sessions"] == {"scheduled": 0, "completed": 0}
    assert data["reviews"]["pending"] == 0 and data["disputes"]["open"] == 0
    assert data["notifications"]["unread"] == 0
    assert data["next_session"] is None


def test_dashboard_populated_and_isolated():
    from tests.test_session_slice_3 import make_scheduled_session
    from tests.test_vertical_slice_1 import post_json as pj
    teacher, parent_client2, parent_auth, booking_id, payment_id, session_id = make_scheduled_session()
    tok = parent_auth["access_token"]
    res = get_json(parent_client2, "/api/v1/parents/me/dashboard", tok)
    assert res.status_code == 200, res.content
    data = res.json()["data"]
    assert data["students"]["count"] == 1
    assert data["bookings"]["upcoming"] == 1 and data["bookings"]["action_required"] == 0
    assert data["sessions"]["scheduled"] == 1 and data["sessions"]["completed"] == 0
    assert data["next_session"] and data["next_session"]["id"] == session_id
    # complete the session -> completed counts + pending review
    ttok = teacher["teacher_auth"]["access_token"]
    assert pj(teacher["teacher_client"], f"/api/v1/sessions/{session_id}/start", {}, ttok).status_code == 200
    assert pj(teacher["teacher_client"], f"/api/v1/sessions/{session_id}/complete", {}, ttok).status_code == 200
    data = get_json(parent_client2, "/api/v1/parents/me/dashboard", tok).json()["data"]
    assert data["sessions"]["completed"] == 1 and data["sessions"]["scheduled"] == 0
    assert data["reviews"]["pending"] == 1
    assert data["next_session"] is None
    assert data["bookings"]["completed"] == 1
    # isolation: a different parent sees only their own zeros
    other_client, other_auth = parent_client()
    other = get_json(other_client, "/api/v1/parents/me/dashboard", other_auth["access_token"]).json()["data"]
    assert other["students"]["count"] == 0 and other["bookings"]["completed"] == 0
