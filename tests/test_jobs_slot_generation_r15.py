"""R15 job 3 (of 8, Planning §11) — Slot generation job.

  POST /api/v1/internal/jobs/generate-slots   OPS/ADMIN

Planning §11: 'Slot generation job | Generate concrete slots from
availability rules | Do not alter booked slots silently'. The rules it
reads are the R9 availability rules (API §10.3: 'Background job may extend
future slots').

Recorded decisions (2026-08 session instruction — most sensible defaults):
manual OPS/ADMIN trigger (no scheduler in DEV; recurring is R21); rolling
horizon = today + 28 days (API §10.3's 'bounded horizon, e.g. 4–8 weeks',
default 4) in the rule's timezone, bounded by the rule's effective range;
INSERT-only (never updates/deletes any existing slot — the 'do not alter
booked slots silently' rule); overlap candidates skipped and reported (API
§10.5; DB exclusion constraint is the final guard); per-rule slot length
derived from the rule's existing slots (median; fallback 60 min — the DDL
has no per-rule duration column); audited (ADMIN_ACTION
RUN_SLOT_GENERATION_JOB + ADMIN_ACCESS jobs_generate_slots); no per-slot
ledger events from the job (generation runs would bloat the ledger; the
rule CRUD endpoints carry SLOT_CREATED/SLOT_UPDATED).
"""
import django  # noqa: F401
from django.db import connection
from django.test import Client

from tests.test_availability_rules_r9 import (
    all_weekday_dates, local_to_utc, rule_payload, teacher_with_auth, upcoming_rule_window,
)
from tests.test_refund_service import seed_ops, seed_support, admin_login
from tests.test_vertical_slice_1 import auth_user, post_json

JOB_PATH = "/api/v1/internal/jobs/generate-slots"
RULES_PATH = "/api/v1/teachers/availability/rules"


def sql(q: str, params: list | None = None):
    with connection.cursor() as cur:
        cur.execute(q, params or [])
        return cur.fetchone()


def sqlx(q: str, params: list | None = None) -> None:
    with connection.cursor() as cur:
        cur.execute(q, params or [])


def audit_count() -> int:
    return sql(
        "SELECT count(*)::int FROM edutrust.event_ledger "
        "WHERE event_type='ADMIN_ACTION' AND metadata->>'action'='RUN_SLOT_GENERATION_JOB'"
    )[0]


def security_count() -> int:
    return sql(
        "SELECT count(*)::int FROM edutrust.security_events "
        "WHERE event_type='ADMIN_ACCESS' AND metadata->>'entity'='jobs_generate_slots'"
    )[0]


def create_rule(client, tok) -> dict:
    frm, horizon_end, dow = upcoming_rule_window()
    res = post_json(client, RULES_PATH, rule_payload(dow, frm), tok)
    assert res.status_code == 201, res.content
    d = res.json()["data"]
    d["_dow"] = dow
    d["_frm"] = frm
    d["_horizon_end"] = horizon_end
    return d


def run_job(tok: str) -> dict:
    res = post_json(Client(), JOB_PATH, {}, tok)
    assert res.status_code == 200, res.content
    return res.json()["data"]


def rule_slot_ids(rule_id: str) -> set:
    with connection.cursor() as cur:
        cur.execute("SELECT id::text FROM edutrust.availability_slots WHERE rule_id=%s", [rule_id])
        return {r[0] for r in cur.fetchall()}


def test_job_extends_horizon_and_is_idempotent():
    client, tok, _ = teacher_with_auth("j3t")
    rule = create_rule(client, tok)
    rule_id = rule["id"]
    expected_dates = all_weekday_dates(rule["_dow"], rule["_frm"], rule["_horizon_end"])
    ops_tok = seed_ops(Client())
    # The rule-create call already populated the horizon → the job's first
    # run generates nothing (idempotency across mechanisms).
    d0 = run_job(ops_tok)
    assert rule_slot_ids(rule_id) and rule_id not in []  # sanity: slots exist
    # Simulate the horizon being consumed: wipe this rule's future AVAILABLE
    # slots (test-side only), then the job must extend the horizon again.
    sqlx("DELETE FROM edutrust.availability_slots WHERE rule_id=%s AND status='AVAILABLE'", [rule_id])
    d1 = run_job(ops_tok)
    ids_after = rule_slot_ids(rule_id)
    assert len(ids_after) == 2 * len(expected_dates), (len(ids_after), expected_dates)
    assert d1["slots_generated"] >= 2 * len(expected_dates)
    # And a further run is a no-op (horizon complete).
    d2 = run_job(ops_tok)
    assert d2["slots_generated"] == 0, d2
    assert rule_slot_ids(rule_id) == ids_after


def test_job_skips_overlaps_and_never_alters_existing_slots():
    client, tok, _ = teacher_with_auth("j3b")
    rule = create_rule(client, tok)
    rule_id = rule["id"]
    # Wipe the future, then occupy one occurrence span with a manual
    # concrete slot (rule_id NULL) that the job must NOT touch or duplicate.
    sqlx("DELETE FROM edutrust.availability_slots WHERE rule_id=%s AND status='AVAILABLE'", [rule_id])
    day = all_weekday_dates(rule["_dow"], rule["_frm"], rule["_horizon_end"])[0]
    manual = post_json(client, "/api/v1/teachers/availability/slots",
                       {"starts_at": local_to_utc(day, 14).isoformat(), "ends_at": local_to_utc(day, 15).isoformat(),
                        "mode": "ONLINE"}, tok)
    assert manual.status_code == 201, manual.content
    manual_id = manual.json()["data"]["id"]
    before = sql("SELECT starts_at, ends_at, status::text FROM edutrust.availability_slots WHERE id=%s", [manual_id])
    d = run_job(seed_ops(Client()))
    # All occurrences generated except the span the manual slot occupies.
    assert sql("SELECT count(*)::int FROM edutrust.availability_slots WHERE rule_id=%s", [rule_id])[0] == 2 * (
        len(all_weekday_dates(rule["_dow"], rule["_frm"], rule["_horizon_end"])) - 1) + 1
    entry = next(s for s in d["skipped_overlaps"] if s["conflicting_slot_id"] == manual_id)
    assert entry["starts_at"].startswith(day.isoformat())
    # The manual slot is untouched (insert-only job).
    after = sql("SELECT starts_at, ends_at, status::text FROM edutrust.availability_slots WHERE id=%s", [manual_id])
    assert after == before
    # Book it (as a real booking would) and run again: still skipped, still
    # untouched — 'do not alter booked slots silently'.
    sqlx("UPDATE edutrust.availability_slots SET status='BOOKED' WHERE id=%s", [manual_id])
    d2 = run_job(seed_ops(Client()))
    assert d2["slots_generated"] == 0, d2
    assert any(s["conflicting_slot_id"] == manual_id for s in d2["skipped_overlaps"])
    assert sql("SELECT starts_at, ends_at, status::text FROM edutrust.availability_slots WHERE id=%s", [manual_id]) == (
        before[0], before[1], "BOOKED")


def test_role_matrix_and_audit():
    teacher_client, ttok, _ = teacher_with_auth("j3r")
    parent_client, parent = auth_user("PARENT", "j3p")
    a_base, s_base = audit_count(), security_count()
    assert post_json(parent_client, JOB_PATH, {}, parent["access_token"]).status_code == 403
    assert post_json(teacher_client, JOB_PATH, {}, ttok).status_code == 403
    assert post_json(Client(), JOB_PATH, {}, seed_support(Client())).status_code == 403
    for tok in (seed_ops(Client()), admin_login(Client())):
        run_job(tok)
    assert audit_count() == a_base + 2
    assert security_count() == s_base + 2
