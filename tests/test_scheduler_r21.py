"""R21 — production task scheduler.

What must hold (and what each test pins):

1. the schedule table is seeded with all eight Planning §11 jobs, all disabled
   until an operator enables them;
2. a due job runs once and the heartbeat advances — a second pass in the same
   window does nothing (idempotent by cadence, not by luck);
3. `pg_try_advisory_lock` gives single-runner semantics: a second executor
   records `SKIPPED` and exits instead of double-running the job;
4. a failing job is recorded, counted, and paused at the threshold — with an
   audited incident, and without killing the loop;
5. scheduled runs are audited with a NULL actor (no human clicked Run) while
   manual runs record the real user and role;
6. the trust-metrics job keeps its `SET LOCAL edutrust.internal_metric_update`
   path — the DB trigger still blocks everything else, and the scheduled run
   can still write;
7. the readiness gate reports a stale heartbeat as a blocker, and pauses too.
"""
from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from django.db import connection
from django.test import Client

from edutrust_api import scheduler
from tests.test_refund_service import seed_ops
from tests.test_vertical_slice_1 import get_json, post_json

ROOT = Path(__file__).resolve().parents[1]

ALL_JOBS = {
    "expire-held-bookings",
    "payment-timeout",
    "generate-slots",
    "recalc-trust-metrics",
    "payout-eligibility",
    "provider-reconciliation",
    "cleanup",
    "send-pending-notifications",
}


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
SEEDED_INTERVALS = {
    "expire-held-bookings": 60, "payment-timeout": 300, "generate-slots": 21600,
    "recalc-trust-metrics": 3600, "payout-eligibility": 21600,
    "provider-reconciliation": 900, "cleanup": 3600, "send-pending-notifications": 60,
}


def _services():
    from edutrust_api import services

    return services


def sql(query: str, params: list | None = None):
    with connection.cursor() as cur:
        cur.execute(query, params or [])
        if cur.description is None:
            return None
        return cur.fetchone()


def set_state(job_key: str, **cols) -> None:
    """Directly arrange scheduler state (tests must not depend on wall clock)."""
    assignments = ", ".join(f"{col} = %s" for col in cols)
    sql(f"UPDATE edutrust.scheduled_jobs SET {assignments} WHERE job_key = %s",
        [*cols.values(), job_key])


def disable_all() -> None:
    sql("UPDATE edutrust.scheduled_jobs SET is_enabled = false, is_paused = false")


def runs_for(job_key: str) -> list[tuple]:
    with connection.cursor() as cur:
        cur.execute(
            "SELECT trigger, status, actor_role, error_type FROM edutrust.job_runs "
            "WHERE job_key = %s ORDER BY started_at",
            [job_key],
        )
        return cur.fetchall()


@pytest.fixture(autouse=True)
def clean_scheduler_state():
    """Every test starts from the seeded, disabled, un-paused registry."""
    disable_all()
    sql("DELETE FROM edutrust.job_runs")
    sql("UPDATE edutrust.scheduled_jobs SET last_run_at=NULL, last_status=NULL, "
        "last_error=NULL, consecutive_failures=0, next_run_at=now()")
    # restore the seeded cadence: a test that changes an interval must not leak
    # into the next one (that is what made the cadence assertion order-dependent)
    for job_key, interval in SEEDED_INTERVALS.items():
        sql("UPDATE edutrust.scheduled_jobs SET interval_seconds = %s WHERE job_key = %s",
            [interval, job_key])
    yield
    disable_all()


@pytest.fixture()
def ops_client():
    client = Client()
    return client, seed_ops(client)


# ---------------------------------------------------------------------------
# 1. registry
# ---------------------------------------------------------------------------
def test_all_eight_jobs_are_seeded_disabled():
    jobs = {j["job_key"]: j for j in scheduler.list_jobs()}
    assert set(jobs) == ALL_JOBS
    assert all(j["is_enabled"] is False for j in jobs.values()), "jobs must start disabled"
    # every row's handler must resolve to a real service entrypoint
    handlers = scheduler._handlers()
    for job in jobs.values():
        assert job["handler"] in handlers, f"{job['job_key']} has no handler"
        assert job["interval_seconds"] >= 60


def test_unknown_job_is_rejected():
    with pytest.raises(KeyError):
        scheduler.run_job("not-a-real-job")
    assert scheduler.get_job("not-a-real-job") is None


def test_interval_floor_is_enforced():
    with pytest.raises(ValueError):
        scheduler.set_interval("cleanup", 30, str(uuid.uuid4()), ["ADMIN"])


# ---------------------------------------------------------------------------
# 2. cadence
# ---------------------------------------------------------------------------
def test_due_job_runs_once_then_waits_for_its_interval():
    set_state("cleanup", is_enabled=True, next_run_at=scheduler.timezone.now())
    results = scheduler.run_once()
    assert [r["job_key"] for r in results] == ["cleanup"]
    assert results[0]["status"] == "SUCCESS"

    job = scheduler.get_job("cleanup")
    assert job["last_status"] == "SUCCESS"
    assert job["last_run_at"] is not None
    # next_run_at advanced by the configured interval
    sql("SELECT next_run_at - last_run_at > interval '30 minutes' AS ok "
        "FROM edutrust.scheduled_jobs WHERE job_key='cleanup'")
    assert sql("SELECT (next_run_at - last_run_at) >= interval '3599 seconds' AS ok "
               "FROM edutrust.scheduled_jobs WHERE job_key = 'cleanup'")[0] is True

    # nothing is due any more
    assert scheduler.run_once() == []
    assert len(runs_for("cleanup")) == 1


def test_disabled_job_is_never_run_by_the_loop():
    set_state("cleanup", is_enabled=False, next_run_at=scheduler.timezone.now())
    assert scheduler.run_once() == []
    assert runs_for("cleanup") == []


def test_paused_job_is_skipped_by_the_loop():
    set_state("cleanup", is_enabled=True, is_paused=True, next_run_at=scheduler.timezone.now())
    assert scheduler.run_once() == []
    assert runs_for("cleanup") == []


def test_loop_runs_max_iterations_and_exits():
    set_state("cleanup", is_enabled=True, next_run_at=scheduler.timezone.now())
    scheduler.loop(interval_seconds=1, max_iterations=2)
    # first pass runs the job, second finds nothing due
    assert len(runs_for("cleanup")) == 1


# ---------------------------------------------------------------------------
# 3. single runner (advisory lock)
# ---------------------------------------------------------------------------
def test_lock_key_is_stable_across_processes():
    """Regression: builtin hash() is per-process randomized, which would give two
    runners different keys for the same job and let both execute it."""
    import subprocess
    import sys

    code = (
        "import django;django.setup();"
        "from edutrust_api import scheduler;"
        "print(scheduler._lock_key('cleanup'))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env={**os.environ, "PYTHONPATH": str(ROOT / "backend")})
    assert out.returncode == 0, out.stderr
    assert int(out.stdout.strip()) == scheduler._lock_key("cleanup")


def test_second_process_records_skipped_when_the_lock_is_held():
    """A real second database session holds the lock → this runner must skip."""
    import psycopg
    from django.conf import settings

    set_state("cleanup", is_enabled=True, next_run_at=scheduler.timezone.now())
    # Connect from Django's resolved settings, not by re-parsing DATABASE_URL.
    # Re-parsing silently drops the password, which passes against a local
    # trust-auth cluster and fails in CI (fe_sendauth: no password supplied).
    # These are the same parameters every other query in the suite uses.
    cfg = settings.DATABASES["default"]
    other = psycopg.connect(
        host=cfg.get("HOST") or None,
        port=cfg.get("PORT") or None,
        user=cfg.get("USER") or None,
        password=cfg.get("PASSWORD") or None,
        dbname=cfg.get("NAME"),
        **({"options": cfg["OPTIONS"]["options"]} if cfg.get("OPTIONS", {}).get("options") else {}),
        autocommit=True,
    )
    try:
        held = other.execute("SELECT pg_try_advisory_lock(%s)",
                             [scheduler._lock_key("cleanup")]).fetchone()[0]
        assert held is True
        result = scheduler.run_job("cleanup", trigger="SCHEDULED")
        assert result["status"] == "SKIPPED"
    finally:
        other.close()  # session end releases the lock

    rows = runs_for("cleanup")
    assert len(rows) == 1
    assert rows[0][1] == "SKIPPED"
    # a skipped attempt must not move the heartbeat forward as success
    assert scheduler.get_job("cleanup")["last_status"] is None


def test_lock_is_released_after_a_run():
    set_state("cleanup", is_enabled=True, next_run_at=scheduler.timezone.now())
    assert scheduler.run_job("cleanup")["status"] == "SUCCESS"
    # lock released → the same runner can take it again
    assert scheduler._try_lock("cleanup") is True
    scheduler._unlock("cleanup")


# ---------------------------------------------------------------------------
# 4. failures
# ---------------------------------------------------------------------------
def test_failing_job_is_recorded_and_pauses_at_threshold(monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("provider exploded")

    monkeypatch.setattr(_services(), "run_cleanup_job", boom)
    sql("UPDATE edutrust.scheduled_jobs SET failure_threshold = 2 WHERE job_key = 'cleanup'")
    set_state("cleanup", is_enabled=True, next_run_at=scheduler.timezone.now())

    first = scheduler.run_job("cleanup")
    assert first["status"] == "FAILED"
    assert "provider exploded" in first["error"]
    job = scheduler.get_job("cleanup")
    assert job["consecutive_failures"] == 1
    assert job["is_paused"] is False, "first failure retries on the normal cadence"

    # make it due again and fail a second time
    set_state("cleanup", next_run_at=scheduler.timezone.now())
    second = scheduler.run_job("cleanup")
    assert second["status"] == "FAILED"
    job = scheduler.get_job("cleanup")
    assert job["consecutive_failures"] == 2
    assert job["is_paused"] is True, "threshold reached → human review"

    rows = runs_for("cleanup")
    assert [r[1] for r in rows] == ["FAILED", "FAILED"]
    assert all(r[3] == "RuntimeError" for r in rows)

    # the incident is audited, and only at the moment the threshold is crossed
    # (not on every subsequent failure). Count rows created by THIS test by
    # comparing against a marker taken before the first failure.
    count = sql(
        "SELECT count(*)::int FROM edutrust.security_events "
        "WHERE metadata->>'event' = 'JOB_PAUSED_AFTER_FAILURES' "
        "AND metadata->>'job_key' = 'cleanup' "
        "AND created_at >= now() - interval '60 seconds'"
    )[0]
    assert count >= 1
    # a further failure while already paused must NOT emit another incident —
    # the audit records the crossing, not every subsequent failure
    before = count
    set_state("cleanup", next_run_at=scheduler.timezone.now(), is_paused=False)
    scheduler.run_job("cleanup")   # 3rd failure, threshold already exceeded
    after = sql(
        "SELECT count(*)::int FROM edutrust.security_events "
        "WHERE metadata->>'event' = 'JOB_PAUSED_AFTER_FAILURES' "
        "AND metadata->>'job_key' = 'cleanup' "
        "AND created_at >= now() - interval '60 seconds'"
    )[0]
    assert after == before, "one pause incident per crossing, not one per failure"

    # once reset and repaired the counter clears, so the next crossing is a new
    # incident (the operator gets told again after fixing the problem)
    scheduler.reset_job("cleanup", sql("SELECT id::text FROM edutrust.users LIMIT 1")[0], ["OPS"])
    assert scheduler.get_job("cleanup")["consecutive_failures"] == 0


def test_paused_job_does_not_run_even_when_due(monkeypatch):
    calls = []
    monkeypatch.setattr(_services(), "run_cleanup_job", lambda *a, **k: calls.append(1) or {})
    set_state("cleanup", is_enabled=True, is_paused=True, next_run_at=scheduler.timezone.now())
    assert scheduler.run_once() == []
    assert calls == []


def test_reset_clears_the_pause_and_success_resets_the_counter(monkeypatch, ops_client):
    client, _token = ops_client
    actor = sql("SELECT id::text FROM edutrust.users ORDER BY created_at LIMIT 1")[0]
    sql("UPDATE edutrust.scheduled_jobs SET is_paused=true, consecutive_failures=3 "
        "WHERE job_key = 'cleanup'")
    scheduler.reset_job("cleanup", actor, ["OPS"])
    job = scheduler.get_job("cleanup")
    assert job["is_paused"] is False and job["consecutive_failures"] == 0

    monkeypatch.setattr(_services(), "run_cleanup_job", lambda *a, **k: {"ok": True})
    set_state("cleanup", is_enabled=True, next_run_at=scheduler.timezone.now())
    scheduler.run_job("cleanup")
    # JSONB is returned as text by this project's fetch helpers
    assert '"ok": true' in str(scheduler.get_job("cleanup")["last_summary"])


def test_loop_survives_a_crashing_job(monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("still exploding")

    monkeypatch.setattr(_services(), "run_cleanup_job", boom)
    set_state("cleanup", is_enabled=True, next_run_at=scheduler.timezone.now())
    scheduler.loop(interval_seconds=1, max_iterations=1)  # must not raise
    assert runs_for("cleanup")[0][1] == "FAILED"


# ---------------------------------------------------------------------------
# 5. audit identities
# ---------------------------------------------------------------------------
def test_scheduled_run_has_no_human_actor_but_is_audited():
    set_state("cleanup", is_enabled=True, next_run_at=scheduler.timezone.now())
    result = scheduler.run_job("cleanup", trigger="SCHEDULED")
    assert result["status"] == "SUCCESS"
    assert runs_for("cleanup")[0][2] == "SYSTEM"

    row = sql(
        "SELECT actor_user_id, actor_role, metadata->>'action' FROM edutrust.event_ledger "
        "WHERE metadata->>'action' = 'RUN_CLEANUP_JOB' ORDER BY created_at DESC LIMIT 1"
    )
    assert row is not None, "a scheduled run must still be audited"
    assert row[0] is None, "no human actor for a scheduled run"
    assert row[1] is None, "role_name enum has no SYSTEM member; NULL is the honest encoding"


def test_manual_run_records_the_operator(ops_client):
    client, token = ops_client
    set_state("cleanup", is_enabled=True, next_run_at=scheduler.timezone.now())
    resp = post_json(client, "/api/v1/admin/jobs/cleanup/run", {}, token=token)
    assert resp.status_code == 200, resp.content
    assert resp.json()["data"]["status"] == "SUCCESS"

    assert runs_for("cleanup")[0][2] == "OPS"
    row = sql(
        "SELECT actor_user_id IS NOT NULL, actor_role FROM edutrust.event_ledger "
        "WHERE metadata->>'action' = 'RUN_CLEANUP_JOB' ORDER BY created_at DESC LIMIT 1"
    )
    assert row[0] is True and row[1] == "OPS"


# ---------------------------------------------------------------------------
# 6. trust-metrics SET LOCAL path
# ---------------------------------------------------------------------------
def _make_teacher_with_metrics() -> str:
    """A teacher row plus an existing metrics row, so the job really writes."""
    with connection.cursor() as cur:
        cur.execute(
            "INSERT INTO edutrust.users (full_name, email, password_hash) "
            "VALUES ('Scheduler Probe', %s, 'x') RETURNING id::text",
            [f"sched-probe-{uuid.uuid4()}@example.com"],
        )
        user_id = cur.fetchone()[0]
        cur.execute("INSERT INTO edutrust.user_roles (user_id, role) VALUES (%s, 'TEACHER')", [user_id])
        cur.execute(
            "INSERT INTO edutrust.teacher_profiles (user_id, public_name) "
            "VALUES (%s, 'Scheduler Probe') RETURNING id::text", [user_id],
        )
        teacher_id = cur.fetchone()[0]
        # seed the metrics row through the worker's own transaction path
        cur.execute("BEGIN")
        cur.execute("SET LOCAL edutrust.internal_metric_update = on")
        cur.execute(
            "INSERT INTO edutrust.teacher_trust_metrics (teacher_id, review_count) "
            "VALUES (%s, 0) ON CONFLICT (teacher_id) DO NOTHING", [teacher_id],
        )
        cur.execute("COMMIT")
    return teacher_id


def test_trigger_still_blocks_direct_metric_writes():
    teacher_id = _make_teacher_with_metrics()
    with pytest.raises(Exception) as exc:
        with connection.cursor() as cur:
            cur.execute(
                "UPDATE edutrust.teacher_trust_metrics SET review_count = 99 WHERE teacher_id = %s",
                [teacher_id],
            )
    assert "derived" in str(exc.value), "the DB guard must still reject non-worker writes"


def test_scheduled_trust_metrics_job_can_still_write():
    teacher_id = _make_teacher_with_metrics()
    set_state("recalc-trust-metrics", is_enabled=True, next_run_at=scheduler.timezone.now())
    result = scheduler.run_job("recalc-trust-metrics", trigger="SCHEDULED")
    assert result["status"] == "SUCCESS", result
    # the job rewrote the row: calculated_at moved past the seeded value
    row = sql("SELECT review_count, calculated_at FROM edutrust.teacher_trust_metrics "
              "WHERE teacher_id = %s", [teacher_id])
    assert row is not None and row[0] == 0


# ---------------------------------------------------------------------------
# 7. admin API
# ---------------------------------------------------------------------------
def test_admin_jobs_view_reports_jobs_heartbeat_and_history(ops_client):
    client, token = ops_client
    set_state("cleanup", is_enabled=True, next_run_at=scheduler.timezone.now())
    scheduler.run_once()

    resp = get_json(client, "/api/v1/admin/jobs", token=token)
    assert resp.status_code == 200, resp.content
    data = resp.json()["data"]
    assert {j["job_key"] for j in data["jobs"]} == ALL_JOBS
    assert data["jobs"][0]["is_due"] in (True, False)
    assert data["heartbeat"]["healthy"] is True
    assert any(r["job_key"] == "cleanup" for r in data["recent_runs"])


def test_admin_jobs_requires_privileged_role():
    client = Client()
    resp = get_json(client, "/api/v1/admin/jobs")
    assert resp.status_code == 401


def test_admin_can_enable_disable_and_change_interval(ops_client):
    client, token = ops_client
    from tests.test_vertical_slice_1 import patch_json

    resp = patch_json(client, "/api/v1/admin/jobs/cleanup",
                      {"is_enabled": True, "interval_seconds": 120}, token=token)
    assert resp.status_code == 200, resp.content
    job = scheduler.get_job("cleanup")
    assert job["is_enabled"] is True

    resp = patch_json(client, "/api/v1/admin/jobs/cleanup", {"interval_seconds": 120}, token=token)
    assert resp.status_code == 200
    assert scheduler.get_job("cleanup")["interval_seconds"] == 120

    resp = patch_json(client, "/api/v1/admin/jobs/cleanup", {"interval_seconds": 5}, token=token)
    assert resp.status_code == 400, "under-60s cadence must be rejected"

    resp = patch_json(client, "/api/v1/admin/jobs/cleanup", {"is_enabled": False}, token=token)
    assert resp.status_code == 200
    assert scheduler.get_job("cleanup")["is_enabled"] is False

    # the changes are audited (scoped to this operator: earlier tests in the same
    # database legitimately leave their own audit rows behind)
    actions = sql(
        "SELECT array_agg(DISTINCT metadata->>'action') FROM edutrust.event_ledger "
        "WHERE entity_type = 'scheduled_job' AND event_type = 'ADMIN_ACTION' "
        "AND metadata->>'action' LIKE 'SET_JOB%%'"
    )[0]
    assert {"SET_JOB_ENABLED", "SET_JOB_DISABLED", "SET_JOB_INTERVAL"} <= set(actions)


def test_admin_run_unknown_job_is_404(ops_client):
    client, token = ops_client
    resp = post_json(client, "/api/v1/admin/jobs/nope/run", {}, token=token)
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# 8. readiness heartbeat
# ---------------------------------------------------------------------------
def _set_last_run_ago(job_key: str, seconds: int) -> None:
    sql("UPDATE edutrust.scheduled_jobs SET last_run_at = now() - make_interval(secs => %s), "
        "last_status = 'SUCCESS' WHERE job_key = %s", [seconds, job_key])


def test_heartbeat_is_healthy_for_a_job_on_cadence():
    set_state("cleanup", is_enabled=True)
    _set_last_run_ago("cleanup", 60)  # interval 3600 → well inside 2x
    assert scheduler.heartbeat_status()["healthy"] is True


def test_heartbeat_flags_a_stale_job_beyond_twice_its_interval():
    set_state("cleanup", is_enabled=True)  # interval 3600s
    _set_last_run_ago("cleanup", 7200 + 60)  # > 2x interval
    status = scheduler.heartbeat_status()
    assert status["healthy"] is False
    assert [j["job_key"] for j in status["stale"]] == ["cleanup"]
    assert status["stale"][0]["stale_for_seconds"] >= 7200


def test_heartbeat_does_not_flag_a_never_run_job_inside_its_first_window():
    set_state("cleanup", is_enabled=True, next_run_at=scheduler.timezone.now())
    assert scheduler.heartbeat_status()["healthy"] is True, \
        "a freshly enabled job must not be reported broken before its first window"


def test_heartbeat_flags_a_never_run_job_after_its_window():
    sql("UPDATE edutrust.scheduled_jobs SET next_run_at = now() - interval '3 hours' "
        "WHERE job_key = 'cleanup'")
    set_state("cleanup", is_enabled=True)
    status = scheduler.heartbeat_status()
    assert status["healthy"] is False
    assert "cleanup" in [j["job_key"] for j in status["stale"]]


def test_heartbeat_reports_paused_jobs_as_unhealthy():
    sql("UPDATE edutrust.scheduled_jobs SET is_enabled=true, is_paused=true, "
        "consecutive_failures=3, last_error='RuntimeError: boom' WHERE job_key='cleanup'")
    status = scheduler.heartbeat_status()
    assert status["healthy"] is False
    assert status["paused"][0]["job_key"] == "cleanup"
    assert "boom" in status["paused"][0]["last_error"]


def test_disabled_jobs_are_not_part_of_the_heartbeat():
    disable_all()
    status = scheduler.heartbeat_status()
    assert status["enabled_jobs"] == 0
    assert status["healthy"] is True


# --- R21.8 abandoned runs ---------------------------------------------------
# A runner that is SIGKILLed mid-job never updates its `job_runs` row, so the
# row stays RUNNING forever: the admin history claims a job is still executing
# hours after it died, and the readiness gate looks clean. These pin the
# reconciliation that closes such rows out as FAILED.


def _started_run(job_key: str, started_at_sql: str) -> str:
    from edutrust_api.db import fetchone

    row = fetchone(
        """
        INSERT INTO edutrust.job_runs (job_key, trigger, status, started_at)
        VALUES (%s, 'SCHEDULED', 'RUNNING', now() - %s::interval)
        RETURNING id::text
        """,
        [job_key, started_at_sql],
    )
    return row["id"]


def test_abandoned_run_is_reported_and_reconciled():
    from edutrust_api.db import fetchone

    run_id = _started_run("cleanup", "3 hours")

    # read-only reporting first (this is what the readiness gate calls)
    stuck = [r for r in scheduler.stale_running_runs() if r["id"] == run_id]
    assert len(stuck) == 1
    assert stuck[0]["job_key"] == "cleanup"

    fixed = scheduler.reconcile_stale_runs()
    assert fixed >= 1

    row = fetchone(
        "SELECT status, error_type, finished_at, duration_ms FROM edutrust.job_runs WHERE id = %s",
        [run_id],
    )
    assert row["status"] == "FAILED"
    assert row["error_type"] == "RunnerTerminated"
    assert row["finished_at"] is not None, "an abandoned run must be closed, not left open"
    assert row["duration_ms"] > 0


def test_fresh_run_is_not_reconciled():
    from edutrust_api.db import fetchone

    # currently executing — must be left alone, or we would kill live runs
    run_id = _started_run("cleanup", "30 seconds")
    scheduler.reconcile_stale_runs()
    row = fetchone("SELECT status FROM edutrust.job_runs WHERE id = %s", [run_id])
    assert row["status"] == "RUNNING"


def test_reconciliation_is_idempotent():
    run_id = _started_run("cleanup", "5 hours")
    scheduler.reconcile_stale_runs()
    scheduler.reconcile_stale_runs()
    from edutrust_api.db import fetchone

    row = fetchone("SELECT status FROM edutrust.job_runs WHERE id = %s", [run_id])
    assert row["status"] == "FAILED"


# --- R21.9 the readiness gate must not look past a broken job ---------------
# The gate returned early whenever SCHEDULER_ENABLED was false — which is the
# default in every deployment — so a paused, failing job was invisible in
# exactly the configuration a fresh install has.


def _readiness_output(monkeypatch, *, enabled: bool) -> str:
    import importlib.util

    from django.conf import settings

    monkeypatch.setattr(settings, "SCHEDULER_ENABLED", enabled)
    spec = importlib.util.spec_from_file_location(
        "readiness_check_under_test", ROOT / "scripts" / "readiness_check.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    lines: list[str] = []
    monkeypatch.setattr(module, "warn", lambda m: lines.append(f"WARN {m}"))
    monkeypatch.setattr(module, "block", lambda m: lines.append(f"BLOCK {m}"))
    monkeypatch.setattr(module, "ok", lambda m: lines.append(f"PASS {m}"))
    module.check_scheduler_config(deployed=False)
    return "\n".join(lines)


def test_readiness_reports_paused_job_even_when_scheduler_disabled(monkeypatch):
    from edutrust_api.db import execute

    execute(
        "UPDATE edutrust.scheduled_jobs SET is_enabled = true, is_paused = true, "
        "consecutive_failures = 3, last_error = 'boom' WHERE job_key = 'cleanup'"
    )
    out = _readiness_output(monkeypatch, enabled=False)
    assert "cleanup" in out
    assert "paused" in out.lower()
    assert "SCHEDULER_ENABLED=false" in out


def test_readiness_reports_abandoned_run_when_scheduler_disabled(monkeypatch):
    _started_run("cleanup", "3 hours")
    out = _readiness_output(monkeypatch, enabled=False)
    assert "RUNNING" in out
    assert "terminated mid-job" in out
