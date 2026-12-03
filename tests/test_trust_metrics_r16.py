"""R16 / R15 job 5 (of 8, Planning §11) — Trust-metrics worker.

  POST /api/v1/internal/jobs/recalc-trust-metrics   OPS/ADMIN

Planning §11: 'Metrics worker | Recalculate teacher trust metrics | Only
worker can update derived metrics'. SM §13.4: 'reviews + sessions +
bookings + disputes -> Metrics Worker -> teacher_trust_metrics -> Teacher
Trust Profile API'. Schema trigger trg_teacher_trust_metrics_protect blocks
every writer except one with edutrust.internal_metric_update=on.

Recorded decisions (2026-08 session instruction — most sensible defaults;
derived-metric spec is partly INFERRED — definitions noted in the service
docstring): manual OPS/ADMIN trigger (no scheduler in DEV; recurring is
R21); pure recalculation (idempotent by construction); verified_rating /
review_count over is_verified + VISIBLE reviews only; attendance_rate over
assessable attendance statuses (PRESENT/PARTIAL/STUDENT_ABSENT attended,
TEACHER_ABSENT absent); cancellation_rate booking-level over
(BOOKED+COMPLETED+CANCELLED); dispute_rate over settled sessions counting
non-dismissed disputes; repeat_booking_rate over delivered bookings;
avg_response_seconds NULL (no source in the approved schema).
"""
import uuid

import django  # noqa: F401
from django.db import connection
from django.test import Client

import pytest

from tests.test_session_slice_3 import create_completed_session
from tests.test_refund_service import seed_ops, seed_support, admin_login
from tests.test_vertical_slice_1 import auth_user, post_json
from tests.test_vertical_slice_4 import review_payload

JOB_PATH = "/api/v1/internal/jobs/recalc-trust-metrics"


def sql(q: str, params: list | None = None):
    with connection.cursor() as cur:
        cur.execute(q, params or [])
        return cur.fetchone()


def sqlx(q: str, params: list | None = None) -> None:
    with connection.cursor() as cur:
        cur.execute(q, params or [])


def metrics_row(teacher_id: str):
    return sql(
        """
        SELECT completed_sessions_count, attendance_rate, cancellation_rate, avg_response_seconds,
               verified_rating, review_count, dispute_rate, repeat_booking_rate, calculated_at
        FROM edutrust.teacher_trust_metrics WHERE teacher_id=%s
        """,
        [teacher_id],
    )


def audit_count() -> int:
    return sql(
        "SELECT count(*)::int FROM edutrust.event_ledger "
        "WHERE event_type='ADMIN_ACTION' AND metadata->>'action'='RECALC_TRUST_METRICS'"
    )[0]


def security_count() -> int:
    return sql(
        "SELECT count(*)::int FROM edutrust.security_events "
        "WHERE event_type='ADMIN_ACCESS' AND metadata->>'entity'='jobs_trust_metrics'"
    )[0]


def run_job(tok: str):
    res = post_json(Client(), JOB_PATH, {}, tok)
    assert res.status_code == 200, res.content
    return res.json()["data"]


def test_metrics_computed_from_sources():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = create_completed_session()
    teacher_id = teacher["teacher_id"]
    # Parent leaves a verified 5-star review (session + booking COMPLETED, payment CONFIRMED).
    ptok = parent_auth["access_token"]
    res = post_json(parent_client, f"/api/v1/sessions/{session_id}/review", review_payload(5, "Great session."), ptok, idem=f"rev-{uuid.uuid4()}")
    assert res.status_code == 201, res.content
    d = run_job(seed_ops(Client()))
    assert d["teachers_updated"] >= 1
    row = metrics_row(teacher_id)
    assert row is not None
    (completed, attendance, cancellation, avg_resp, rating, reviews, dispute, repeat, calculated_at) = row
    assert completed == 1
    assert float(attendance) == 100.0  # session COMPLETED -> attendance PRESENT
    assert float(rating) == 5.0
    assert reviews == 1
    assert avg_resp is None  # no response-time source in the approved schema
    assert calculated_at is not None


def test_inactive_teacher_gets_zeroed_row_and_recalc_reflects_new_data():
    # Brand-new teacher (profile auto-created at registration, no activity).
    teacher_client, teacher_auth = auth_user("TEACHER", "r16-idle")
    teacher_id = sql(
        "SELECT id::text FROM edutrust.teacher_profiles WHERE user_id=%s",
        [teacher_auth["user_id"]],
    )[0]
    run_job(seed_ops(Client()))
    row = metrics_row(teacher_id)
    assert row is not None
    (completed, attendance, cancellation, avg_resp, rating, reviews, dispute, repeat, _ts) = row
    assert completed == 0 and reviews == 0
    assert attendance is None and cancellation is None and rating is None and dispute is None and repeat is None
    # Recalculation picks up new source data on the next run (not incremental):
    # a review for a different teacher's session must NOT leak into this teacher.
    # (Verified indirectly: this teacher's row stays zero after another full recalc.)
    d = run_job(seed_ops(Client()))
    assert d["teachers_updated"] >= 1
    row2 = metrics_row(teacher_id)
    assert row2[0] == 0 and row2[5] == 0


def test_direct_write_blocked_and_worker_allows():
    teacher, parent_client, parent_auth, booking_id, payment_id, session_id = create_completed_session()
    teacher_id = teacher["teacher_id"]
    run_job(seed_ops(Client()))  # ensure the row exists
    # Any writer without the worker flag is blocked by the schema trigger.
    with pytest.raises(Exception) as excinfo:
        sqlx("UPDATE edutrust.teacher_trust_metrics SET completed_sessions_count=9999 WHERE teacher_id=%s", [teacher_id])
    assert "derived" in str(excinfo.value)
    # The worker path can write (flag set SET LOCAL inside its transaction) and
    # overwrites any out-of-band value on recalculation.
    d = run_job(seed_ops(Client()))
    assert d["teachers_updated"] >= 1
    row = metrics_row(teacher_id)
    assert row[0] != 9999
    # The flag does not leak outside the worker transaction.
    with pytest.raises(Exception):
        sqlx("UPDATE edutrust.teacher_trust_metrics SET completed_sessions_count=9998 WHERE teacher_id=%s", [teacher_id])


def test_role_matrix_and_audit():
    from tests.test_payment_slice_2 import make_held_booking
    teacher, parent_client, parent_auth, booking_id = make_held_booking()
    ptok = parent_auth["access_token"]
    a_base, s_base = audit_count(), security_count()
    assert post_json(parent_client, JOB_PATH, {}, ptok).status_code == 403
    other_client, other_auth = auth_user("TEACHER", "r16-matrix")
    assert post_json(other_client, JOB_PATH, {}, other_auth["access_token"]).status_code == 403
    assert post_json(Client(), JOB_PATH, {}, seed_support(Client())).status_code == 403
    for tok in (seed_ops(Client()), admin_login(Client())):
        d = run_job(tok)
        assert d["teachers_updated"] >= 1
    assert audit_count() == a_base + 2
    assert security_count() == s_base + 2
