"""R14 — Report correction workflow (PATCH /sessions/:id/report).

Recorded decisions (session instruction: most sensible defaults, noted here;
closes the dispute P2 record-only REPORT_CORRECTION_REQUIRED — its Event is
REPORT_UPDATED, added by migration 006):
- WHO: the assigned teacher (any time) or ADMIN/OPS (additionally audited
  ADMIN_ACTION + ADMIN_ACCESS). Parents read-only.
- WHAT: PATCH semantics — absent fields keep current values; explicit null
  clears a text field; re-sending current values -> 200 changed=false
  (R7 idempotent-PATCH convention).
- PROGRESS EVENTS: regenerated from the corrected contents only when an
  event-producing field changed (keeps the student passport consistent).
- EVENT: REPORT_UPDATED on every real edit; REPORT_CREATED not re-emitted.
"""
from __future__ import annotations

import django
from django.db import connection

django.setup()

from tests.test_session_slice_3 import create_completed_session, report_payload
from tests.test_vertical_slice_1 import post_json, get_json, patch_json, auth_user
from tests.test_refund_service import seed_ops
from tests.test_vertical_slice_4 import admin_login


def sql(q, params=None):
    with connection.cursor() as cur:
        cur.execute(q, params or [])
        return cur.fetchone()


def report_event_count(session_id: str) -> int:
    return sql("SELECT count(*)::int FROM edutrust.student_progress_events WHERE session_id=%s", [session_id])[0]


def updated_event_count(session_id: str) -> int:
    return sql(
        "SELECT count(*)::int FROM edutrust.event_ledger "
        "WHERE event_type='REPORT_UPDATED' AND entity_id=(SELECT id FROM edutrust.session_reports WHERE session_id=%s)",
        [session_id],
    )[0]


def completed_session_with_report():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = create_completed_session()
    ttok = teacher["teacher_auth"]["access_token"]
    created = post_json(teacher["teacher_client"], f"/api/v1/sessions/{session_id}/report", report_payload(), ttok)
    assert created.status_code == 201, created.content
    return teacher, parent_client, parent_auth, session_id


def test_teacher_edits_report_fields_and_progress_events_regenerated():
    teacher, parent_client, parent_auth, session_id = completed_session_with_report()
    ttok = teacher["teacher_auth"]["access_token"]
    before = report_event_count(session_id)
    assert before >= 7
    res = patch_json(teacher["teacher_client"], f"/api/v1/sessions/{session_id}/report", {
        "topics_covered": ["Linear equations"],  # 2 -> 1 topics
        "teacher_observations": "Corrected: stronger in word problems.",
        "progress_indicator": 3,
    }, ttok)
    assert res.status_code == 200, res.content
    data = res.json()["data"]
    assert data["changed"] is True
    assert set(data["changed_fields"]) == {"topics_covered", "teacher_observations", "progress_indicator"}
    assert data["progress_indicator"] == 3
    assert data["homework"] == report_payload()["homework"]  # absent field preserved
    # Regenerated from corrected contents: 1 TOPIC + 2 SKILL + 1 HOMEWORK + 2 NOTE(obs+rev) + 1 NOTE(objective)
    assert report_event_count(session_id) == 7
    assert updated_event_count(session_id) == 1
    # Parent reads the corrected report
    parent_read = get_json(parent_client, f"/api/v1/sessions/{session_id}/report", parent_auth["access_token"])
    assert parent_read.status_code == 200, parent_read.content
    assert parent_read.json()["data"]["topics_covered"] == ["Linear equations"]
    assert parent_read.json()["data"]["teacher_observations"] == "Corrected: stronger in word problems."


def test_edit_idempotent_resend_and_null_clears_text_field():
    teacher, parent_client, parent_auth, session_id = completed_session_with_report()
    ttok = teacher["teacher_auth"]["access_token"]
    # Idempotent re-send of the current values -> 200 changed=false, no ledger event.
    res = patch_json(teacher["teacher_client"], f"/api/v1/sessions/{session_id}/report", report_payload(), ttok)
    assert res.status_code == 200, res.content
    assert res.json()["data"]["changed"] is False
    assert updated_event_count(session_id) == 0
    # Explicit null clears a text field; absent fields keep their values.
    res2 = patch_json(teacher["teacher_client"], f"/api/v1/sessions/{session_id}/report", {"homework": None, "participation": "MEDIUM"}, ttok)
    assert res2.status_code == 200, res2.content
    d2 = res2.json()["data"]
    assert d2["changed"] is True and set(d2["changed_fields"]) == {"homework", "participation"}
    assert d2["homework"] is None and d2["participation"] == "MEDIUM"
    assert d2["teacher_observations"] == report_payload()["teacher_observations"]
    assert updated_event_count(session_id) == 1
    # Validation: invalid participation / out-of-range indicator / null list
    assert patch_json(teacher["teacher_client"], f"/api/v1/sessions/{session_id}/report", {"participation": "SUPER"}, ttok).status_code == 400
    assert patch_json(teacher["teacher_client"], f"/api/v1/sessions/{session_id}/report", {"progress_indicator": 9}, ttok).status_code == 400
    assert patch_json(teacher["teacher_client"], f"/api/v1/sessions/{session_id}/report", {"topics_covered": None}, ttok).status_code == 400


def test_role_matrix_and_admin_audit():
    teacher, parent_client, parent_auth, session_id = completed_session_with_report()
    ttok = teacher["teacher_auth"]["access_token"]
    ptok = parent_auth["access_token"]
    # Parent is read-only.
    assert patch_json(parent_client, f"/api/v1/sessions/{session_id}/report", {"homework": "x"}, ptok).status_code == 403
    # A different teacher (not assigned to this session) cannot edit.
    other_client, other_auth = auth_user("TEACHER", "r14-othr")
    assert patch_json(other_client, f"/api/v1/sessions/{session_id}/report", {"homework": "x"}, other_auth["access_token"]).status_code == 403
    # OPS can edit; ADMIN can edit and both are additionally audited.
    ops_client = __import__("django.test", fromlist=["Client"]).Client()
    ops_tok = seed_ops(ops_client)
    rep_id = sql("SELECT id FROM edutrust.session_reports WHERE session_id=%s", [session_id])[0]
    ops_base = sql("SELECT count(*)::int FROM edutrust.event_ledger WHERE event_type='ADMIN_ACTION' AND metadata->>'action'='UPDATE_SESSION_REPORT'")[0]
    sec_base = sql("SELECT count(*)::int FROM edutrust.security_events WHERE event_type='ADMIN_ACCESS' AND metadata->>'entity'='session_report' AND metadata->>'entity_id'=%s", [str(rep_id)])[0]
    ops_res = patch_json(ops_client, f"/api/v1/sessions/{session_id}/report", {"recommended_revision": "OPS-corrected revision."}, ops_tok)
    assert ops_res.status_code == 200, ops_res.content
    assert ops_res.json()["data"]["changed"] is True
    assert sql("SELECT count(*)::int FROM edutrust.event_ledger WHERE event_type='ADMIN_ACTION' AND metadata->>'action'='UPDATE_SESSION_REPORT'")[0] == ops_base + 1
    assert sql("SELECT count(*)::int FROM edutrust.security_events WHERE event_type='ADMIN_ACCESS' AND metadata->>'entity'='session_report' AND metadata->>'entity_id'=%s", [str(rep_id)])[0] == sec_base + 1
    admin_tok = admin_login(ops_client)
    admin_res = patch_json(ops_client, f"/api/v1/sessions/{session_id}/report", {"next_objectives": ["New objective after admin correction"]}, admin_tok)
    assert admin_res.status_code == 200, admin_res.content
    assert sql("SELECT count(*)::int FROM edutrust.event_ledger WHERE event_type='ADMIN_ACTION' AND metadata->>'action'='UPDATE_SESSION_REPORT'")[0] == ops_base + 2
    # No-show / unsupported guards: no report yet -> 404; non-completed session -> 422.
    teacher2, parent2_client, parent2_auth, booking2, payment2, session2 = create_completed_session()
    t2tok = teacher2["teacher_auth"]["access_token"]
    assert patch_json(teacher2["teacher_client"], f"/api/v1/sessions/{session2}/report", {"homework": "x"}, t2tok).status_code == 404  # no report yet
    # Create the report, then roll the session back to SCHEDULED? Not possible via API — use DB to simulate a non-completed session state.
    created = post_json(teacher2["teacher_client"], f"/api/v1/sessions/{session2}/report", report_payload(), t2tok)
    assert created.status_code == 201, created.content
    with connection.cursor() as cur:
        cur.execute("UPDATE edutrust.sessions SET status='STARTED' WHERE id=%s", [session2])
    assert patch_json(teacher2["teacher_client"], f"/api/v1/sessions/{session2}/report", {"homework": "x"}, t2tok).status_code == 422
