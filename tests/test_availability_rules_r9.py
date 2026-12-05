"""R9 — Teacher completion: availability rules (API §10.3–10.5).

  POST   /api/v1/teachers/availability/rules            TEACHER
  GET    /api/v1/teachers/availability/rules            TEACHER
  PATCH  /api/v1/teachers/availability/rules/:id        TEACHER
  DELETE /api/v1/teachers/availability/rules/:id        TEACHER

API §10.3: create rule + generate concrete slots for a bounded horizon
(default 28 days here — the documented '4–8 weeks', recorded decision);
background job may extend future slots (R15 job 3).
API §10.4: rule edits are prospective — BOOKED slots never change, HELD
slots remain, future AVAILABLE generated slots are regenerated; the API
warns when future booked sessions are unaffected.
API §10.5: overlap candidates are skipped and reported (the DB exclusion
constraint ex_no_overlapping_active_teacher_slots is the final guard).

Recorded decisions (2026-08 session instruction — most sensible defaults):
day_of_week 0=Sunday..6=Saturday (DDL CHECK 0..6; §10.3 example 6=Saturday);
occurrence dates are interpreted in the rule's IANA timezone and stored as
UTC instants; an incomplete window tail is dropped (uniform fixed-length
slots); DELETE deactivates the rule (is_active=false) and CANCELLEDs its
future AVAILABLE slots (§10.4 'may be updated/cancelled').
"""
import json
from datetime import date, datetime, time, timedelta, timezone as dtz
from zoneinfo import ZoneInfo

import django  # noqa: F401
from django.db import connection
from django.test import Client

from tests.test_vertical_slice_1 import auth_user, post_json, get_json

TZ = "Africa/Algiers"


def sql(q: str, params: list | None = None):
    with connection.cursor() as cur:
        cur.execute(q, params or [])
        return cur.fetchone()


def sqlx(q: str, params: list | None = None) -> None:
    with connection.cursor() as cur:
        cur.execute(q, params or [])


def call_json(client: Client, method: str, path: str, data: dict | None = None, token: str | None = None):
    headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"} if token else {}
    return client.generic(method, path, data=json.dumps(data or {}), content_type="application/json", **headers)


def teacher_with_auth(prefix: str = "r9t"):
    client, login = auth_user("TEACHER", prefix)
    return client, login["access_token"], login["user_id"]


def rule_payload(dow: int, frm: date, to: date | None = None, end_time: str = "16:00") -> dict:
    body = {
        "day_of_week": dow,
        "start_time": "14:00",
        "end_time": end_time,
        "mode": "ONLINE",
        "timezone": TZ,
        "effective_from": frm.isoformat(),
        "slot_duration_minutes": 60,
    }
    if to is not None:
        body["effective_to"] = to.isoformat()
    return body


def all_weekday_dates(dow: int, frm: date, to: date) -> list[date]:
    out = []
    d = frm
    while d <= to:
        if (d.weekday() + 1) % 7 == dow:
            out.append(d)
        d += timedelta(days=1)
    return out


def local_to_utc(d: date, hh: int, mm: int = 0) -> datetime:
    return datetime.combine(d, time(hh, mm), tzinfo=ZoneInfo(TZ)).astimezone(dtz.utc)


def upcoming_rule_window() -> tuple[date, date, int]:
    """(effective_from=tomorrow, horizon_end=today+28, tomorrow's dow) —
    every generated occurrence is strictly in the future, so PATCH/DELETE
    behavior is deterministic regardless of the time of day the suite runs."""
    tz = ZoneInfo(TZ)
    today = datetime.now(tz).date()
    frm = today + timedelta(days=1)
    return frm, today + timedelta(days=28), (frm.weekday() + 1) % 7


def test_rule_create_generates_slots_and_lists():
    client, tok, _ = teacher_with_auth()
    frm, horizon_end, dow = upcoming_rule_window()
    res = post_json(client, "/api/v1/teachers/availability/rules", rule_payload(dow, frm), tok)
    assert res.status_code == 201, res.content
    d = res.json()["data"]
    expected_dates = all_weekday_dates(dow, frm, horizon_end)
    assert d["slots_generated"] == 2 * len(expected_dates), (d["slots_generated"], expected_dates)
    assert d["skipped_overlaps"] == []
    rule_id = d["id"]
    rows = connection.cursor()
    rows.execute("SELECT starts_at, ends_at, status::text FROM edutrust.availability_slots WHERE rule_id=%s ORDER BY starts_at", [rule_id])
    slots = rows.fetchall()
    assert len(slots) == 2 * len(expected_dates)
    # Every occurrence day yields 14:00–15:00 and 15:00–16:00 Africa/Algiers (=13:00/14:00 UTC).
    expected = sorted([local_to_utc(day, hh) for day in expected_dates for hh in (14, 15)])
    assert sorted(s[0] for s in slots) == expected
    assert all(s[2] == "AVAILABLE" for s in slots)
    assert all(s[1] - s[0] == timedelta(hours=1) for s in slots)
    listed = get_json(client, "/api/v1/teachers/availability/rules", tok)
    assert listed.status_code == 200
    assert any(r["id"] == rule_id for r in listed.json()["data"])
    ev = sql("SELECT count(*)::int FROM edutrust.event_ledger WHERE event_type='SLOT_CREATED' AND entity_type='availability_rule' AND entity_id=%s", [rule_id])
    assert ev[0] == 1


def test_rule_patch_regenerates_future_keeps_booked_and_warns():
    client, tok, _ = teacher_with_auth()
    frm, horizon_end, dow = upcoming_rule_window()
    created = post_json(client, "/api/v1/teachers/availability/rules", rule_payload(dow, frm), tok).json()["data"]
    rule_id = created["id"]
    # Mark one future generated slot BOOKED (as a booking would) — it must
    # survive the patch untouched (API §10.4).
    booked = sql("SELECT id::text, starts_at, ends_at FROM edutrust.availability_slots "
                 "WHERE rule_id=%s AND status='AVAILABLE' ORDER BY starts_at LIMIT 1", [rule_id])
    sqlx("UPDATE edutrust.availability_slots SET status='BOOKED' WHERE id=%s", [booked[0]])
    # Widen the window to 14:00–17:00 → 3 slots per occurrence from now on.
    res = call_json(client, "PATCH", f"/api/v1/teachers/availability/rules/{rule_id}",
                    {"end_time": "17:00", "slot_duration_minutes": 60}, tok)
    assert res.status_code == 200, res.content
    d = res.json()["data"]
    assert d["end_time"] in ("17:00:00", "17:00")
    # 4 occurrence days × 3 candidates, minus 1 (the BOOKED slot's own span
    # conflicts → skipped, with the conflict id reported per §10.5).
    expected_dates = all_weekday_dates(dow, frm, horizon_end)
    assert d["slots_generated"] == 3 * len(expected_dates) - 1, (d, expected_dates)
    assert d["future_booked_kept"] == 1 and d["warning"] == "FUTURE_BOOKED_UNAFFECTED"
    skip_entry = next(s for s in d["skipped_overlaps"] if s["conflicting_slot_id"] == booked[0])
    assert skip_entry["starts_at"].startswith(str(booked[1].date()))
    # The BOOKED row is byte-for-byte what it was; no new row shares its span.
    still = sql("SELECT status::text, starts_at, ends_at FROM edutrust.availability_slots WHERE id=%s", [booked[0]])
    assert still[0] == "BOOKED" and (still[1], still[2]) == (booked[1], booked[2])
    assert sql("SELECT count(*)::int FROM edutrust.availability_slots WHERE rule_id=%s AND starts_at=%s", [rule_id, booked[1]])[0] == 1
    ev = sql("SELECT count(*)::int FROM edutrust.event_ledger WHERE event_type='SLOT_UPDATED' AND entity_type='availability_rule' AND entity_id=%s", [rule_id])
    assert ev[0] == 1


def test_rule_delete_deactivates_cancels_future_keeps_held():
    client, tok, _ = teacher_with_auth()
    frm, horizon_end, dow = upcoming_rule_window()
    created = post_json(client, "/api/v1/teachers/availability/rules", rule_payload(dow, frm), tok).json()["data"]
    rule_id = created["id"]
    held = sql("SELECT id::text FROM edutrust.availability_slots WHERE rule_id=%s AND status='AVAILABLE' ORDER BY starts_at LIMIT 1", [rule_id])
    sqlx("UPDATE edutrust.availability_slots SET status='HELD' WHERE id=%s", [held[0]])
    res = call_json(client, "DELETE", f"/api/v1/teachers/availability/rules/{rule_id}", token=tok)
    assert res.status_code == 200, res.content
    d = res.json()["data"]
    assert d["is_active"] is False and d["future_slots_cancelled"] == created["slots_generated"] - 1
    # HELD survives (holds live until hold expiry or cancellation — §10.4).
    assert sql("SELECT status::text FROM edutrust.availability_slots WHERE id=%s", [held[0]])[0] == "HELD"
    assert sql("SELECT count(*)::int FROM edutrust.availability_slots WHERE rule_id=%s AND status='AVAILABLE'", [rule_id])[0] == 0
    assert sql("SELECT is_active FROM edutrust.availability_rules WHERE id=%s", [rule_id])[0] is False
    # Idempotent: deactivating again cancels nothing.
    res2 = call_json(client, "DELETE", f"/api/v1/teachers/availability/rules/{rule_id}", token=tok)
    assert res2.status_code == 200 and res2.json()["data"]["future_slots_cancelled"] == 0
    ev = sql("SELECT count(*)::int FROM edutrust.event_ledger WHERE event_type='SLOT_UPDATED' AND entity_type='availability_rule' AND entity_id=%s", [rule_id])
    assert ev[0] == 1  # only the first (real) deactivation is audited


def test_validation_and_role_matrix():
    client, tok, _ = teacher_with_auth()
    frm, horizon_end, dow = upcoming_rule_window()
    base = rule_payload(dow, frm)
    bad = dict(base, day_of_week=7)
    assert post_json(client, "/api/v1/teachers/availability/rules", bad, tok).status_code == 400
    assert post_json(client, "/api/v1/teachers/availability/rules", dict(base, end_time="14:00"), tok).status_code == 400
    assert post_json(client, "/api/v1/teachers/availability/rules", dict(base, timezone="Mars/Olympus"), tok).status_code == 400
    assert post_json(client, "/api/v1/teachers/availability/rules", dict(base, effective_from="2026-13-99"), tok).status_code == 400
    # Rule endpoints are TEACHER-scoped.
    parent_client, parent = auth_user("PARENT", "r9p")
    assert post_json(parent_client, "/api/v1/teachers/availability/rules", base, parent["access_token"]).status_code == 403
    # PATCH/DELETE of another teacher's rule → 404 (no cross-teacher access).
    other_client, other_tok, _ = teacher_with_auth("r9o")
    other = post_json(other_client, "/api/v1/teachers/availability/rules", base, other_tok).json()["data"]
    assert call_json(client, "PATCH", f"/api/v1/teachers/availability/rules/{other['id']}", {"end_time": "17:00"}, tok).status_code == 404
    assert call_json(client, "DELETE", f"/api/v1/teachers/availability/rules/{other['id']}", token=tok).status_code == 404
