"""R9 remainder — Teacher-subject PATCH/DELETE (API §8.1/§8.3).

  PATCH  /api/v1/teachers/subjects/:id   TEACHER  (price / duration / is_active)
  DELETE /api/v1/teachers/subjects/:id   TEACHER  (SOFT deactivate)

Recorded decisions (see services R9 remainder comment block): PATCH does
not touch subject_id/academic_level_id (bookings composite FK); bounds
mirror the DDL CHECKs (price > 0, duration 30-240) -> 400 not 500; DELETE
is a soft deactivate (is_active=false, idempotent) that blocks search/hold
immediately; future active bookings are untouched (warning
FUTURE_BOOKED_UNAFFECTED); both emit TEACHER_PROFILE_UPDATED on entity
teacher_subject; foreign/missing rows are 404.
"""
import uuid

from django.db import connection

from tests.test_vertical_slice_1 import (post_json, get_json, patch_json,
                                         setup_teacher_with_slot, create_parent_student)


def sql(q, params=()):
    with connection.cursor() as cur:
        cur.execute(q, list(params))
        return cur.fetchall()


def call_json(client, method, path, data=None, token=None):
    import json
    headers = {"Content-Type": "application/json"}
    if token:
        headers["HTTP_AUTHORIZATION"] = f"Bearer {token}"
    return client.generic(method, path, data=json.dumps(data or {}), content_type="application/json", **headers)


def get_row(teacher_subject_id):
    return sql("SELECT price_amount::text, session_duration_minutes, is_active FROM edutrust.teacher_subjects WHERE id=%s",
               [teacher_subject_id])[0]


def test_patch_price_and_duration():
    teacher = setup_teacher_with_slot()
    tok = teacher["teacher_auth"]["access_token"]
    ts_id = teacher["teacher_subject_id"]
    res = patch_json(teacher["teacher_client"], f"/api/v1/teachers/subjects/{ts_id}",
                     {"price": {"amount": "2500.50", "currency": "DZD"}, "session_duration_minutes": 90}, tok)
    assert res.status_code == 200, res.content
    data = res.json()["data"]
    assert data["price_amount"] == "2500.50" and data["session_duration_minutes"] == 90
    assert get_row(ts_id)[0] == "2500.50"
    # flat key variant + list reflection
    res = patch_json(teacher["teacher_client"], f"/api/v1/teachers/subjects/{ts_id}", {"price_amount": "1800"}, tok)
    assert res.status_code == 200 and res.json()["data"]["price_amount"] == "1800.00"
    listed = get_json(teacher["teacher_client"], "/api/v1/teachers/subjects", tok).json()["data"]
    row = next(r for r in listed if r["id"] == ts_id)
    assert row["price_amount"] == "1800.00" and row["session_duration_minutes"] == 90


def test_patch_bounds_400():
    teacher = setup_teacher_with_slot()
    tok = teacher["teacher_auth"]["access_token"]
    ts_id = teacher["teacher_subject_id"]
    client = teacher["teacher_client"]
    for body in ({"price_amount": "0"}, {"price_amount": "-5"}, {"price_amount": "abc"},
                 {"session_duration_minutes": 29}, {"session_duration_minutes": 241},
                 {"session_duration_minutes": "x"}, {"is_active": "yes"}):
        res = patch_json(client, f"/api/v1/teachers/subjects/{ts_id}", body, tok)
        assert res.status_code == 400, (body, res.content)
        assert res.json()["error"]["code"] == "VALIDATION_ERROR"
    assert get_row(ts_id)[0] == "2000.00"  # untouched


def test_patch_foreign_and_missing_404():
    teacher = setup_teacher_with_slot()
    other = setup_teacher_with_slot()
    tok = teacher["teacher_auth"]["access_token"]
    res = patch_json(teacher["teacher_client"], f"/api/v1/teachers/subjects/{other['teacher_subject_id']}",
                     {"price_amount": "1"}, tok)
    assert res.status_code == 404, res.content
    res = patch_json(teacher["teacher_client"], f"/api/v1/teachers/subjects/{uuid.uuid4()}",
                     {"price_amount": "1"}, tok)
    assert res.status_code == 404, res.content


def test_delete_deactivates_and_blocks_new_bookings():
    teacher = setup_teacher_with_slot()
    parent_client, parent_auth, student_id = create_parent_student()
    tok = teacher["teacher_auth"]["access_token"]
    ts_id = teacher["teacher_subject_id"]
    res = call_json(teacher["teacher_client"], "DELETE", f"/api/v1/teachers/subjects/{ts_id}", token=tok)
    assert res.status_code == 200, res.content
    data = res.json()["data"]
    assert data["teacher_subject"]["is_active"] is False
    assert data["future_bookings_active"] == 0 and "warning" not in data
    assert get_row(ts_id)[2] is False
    # gone from the public profile offering list
    prof = get_json(parent_client, f"/api/v1/teachers/{teacher['teacher_id']}").json()["data"]
    assert all(s["teacher_subject_id"] != ts_id for s in prof.get("subjects", []))
    # new bookings blocked (hold joins on ts.is_active)
    hold = post_json(parent_client, "/api/v1/bookings/hold",
                     {"student_id": student_id, "teacher_subject_id": ts_id,
                      "availability_slot_id": teacher["slot_id"]},
                     parent_auth["access_token"], idem=f"hold-{uuid.uuid4()}")
    assert hold.status_code == 409, hold.content
    assert hold.json()["error"]["code"] == "BOOKING_SLOT_UNAVAILABLE"


def test_delete_idempotent_and_reactivate():
    teacher = setup_teacher_with_slot()
    tok = teacher["teacher_auth"]["access_token"]
    ts_id = teacher["teacher_subject_id"]
    client = teacher["teacher_client"]
    assert call_json(client, "DELETE", f"/api/v1/teachers/subjects/{ts_id}", token=tok).status_code == 200
    again = call_json(client, "DELETE", f"/api/v1/teachers/subjects/{ts_id}", token=tok)
    assert again.status_code == 200 and again.json()["data"]["teacher_subject"]["is_active"] is False
    res = patch_json(client, f"/api/v1/teachers/subjects/{ts_id}", {"is_active": True}, tok)
    assert res.status_code == 200 and res.json()["data"]["is_active"] is True
    assert get_row(ts_id)[2] is True


def test_delete_future_bookings_unaffected():
    from tests.test_payment_slice_2 import make_held_booking
    teacher, parent_client, parent_auth, booking_id = make_held_booking()
    tok = teacher["teacher_auth"]["access_token"]
    ts_id = teacher["teacher_subject_id"]
    res = call_json(teacher["teacher_client"], "DELETE", f"/api/v1/teachers/subjects/{ts_id}", token=tok)
    assert res.status_code == 200, res.content
    data = res.json()["data"]
    assert data["future_bookings_active"] == 1
    assert data["warning"] == "FUTURE_BOOKED_UNAFFECTED"
    # the held booking is untouched (still active on its own subject tuple)
    b = sql("SELECT status::text FROM edutrust.bookings WHERE id=%s", [booking_id])[0][0]
    assert b == "HELD"


def test_events_written():
    teacher = setup_teacher_with_slot()
    tok = teacher["teacher_auth"]["access_token"]
    ts_id = teacher["teacher_subject_id"]
    client = teacher["teacher_client"]
    assert patch_json(client, f"/api/v1/teachers/subjects/{ts_id}", {"price_amount": "2100"}, tok).status_code == 200
    assert call_json(client, "DELETE", f"/api/v1/teachers/subjects/{ts_id}", token=tok).status_code == 200
    ev = sql("SELECT event_type::text, metadata::text FROM edutrust.event_ledger WHERE entity_type='teacher_subject' AND entity_id=%s ORDER BY created_at",
             [ts_id])
    types = [e[0] for e in ev]
    assert types[-2:] == ["TEACHER_PROFILE_UPDATED", "TEACHER_PROFILE_UPDATED"]
    assert "TEACHER_SUBJECT_DEACTIVATED" in ev[-1][1]


def test_add_subject_bounds_400():
    teacher = setup_teacher_with_slot()
    tok = teacher["teacher_auth"]["access_token"]
    client = teacher["teacher_client"]
    for body in ({"subject_id": teacher["subject_id"], "academic_level_id": teacher["level_id"],
                  "price": {"amount": "2000.00"}, "session_duration_minutes": 600},
                 {"subject_id": teacher["subject_id"], "academic_level_id": teacher["level_id"],
                  "price": {"amount": "0"}, "session_duration_minutes": 60},
                 {"subject_id": teacher["subject_id"], "academic_level_id": teacher["level_id"],
                  "price": {"amount": "2000.00"}, "session_duration_minutes": 15}):
        res = post_json(client, "/api/v1/teachers/subjects", body, tok)
        assert res.status_code == 400, (body, res.content)
        assert res.json()["error"]["code"] == "VALIDATION_ERROR"
