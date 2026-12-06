"""R21 — production task scheduler for the eight Planning §11 background jobs.

Why this shape
--------------
The jobs themselves already exist as idempotent services (`run_*_job` in
`services.py`) and were only reachable as manual OPS/ADMIN triggers. What was
missing is *recurring execution*.

Three designs were considered:

1. **APScheduler in-process** — rejected. It is not a dependency of this project,
   it double-fires under multiple gunicorn workers, and its state lives in
   process memory, so "last run / next run / failures" cannot be shown to an
   operator or survive a restart. A scheduler you cannot inspect is a scheduler
   you cannot trust with expiring holds.
2. **Celery beat** — rejected for the same reason plus a Redis/broker dependency
   the project does not have. Adding a broker to solve "run eight queries" is a
   large operational surface for little gain.
3. **Django-native runner backed by two tables** (this module) — the schedule is
   data, the runner is a `manage.py` loop, and every execution appends to a
   history table. Operators can see and edit cadence, the readiness gate can
   watch a heartbeat, and a restart loses nothing.

Single-runner guarantee
-----------------------
`pg_try_advisory_lock` (session-scoped, released automatically when the
connection dies) means any number of runner processes can be started — for
example one per web host — and only one executes a given job at a time. A runner
that cannot take the lock records `SKIPPED` and moves on; it never blocks.

Audit
-----
Scheduled runs have no human actor. `event_ledger.actor_role` is a `role_name`
enum with no SYSTEM member, so scheduled runs write `actor_user_id = NULL` and
`actor_role = NULL` with an explicit `actor: SYSTEM_SCHEDULER` marker in the
event metadata, and `job_runs.actor_role = 'SYSTEM'`. A human-triggered run
records the real user and role. The distinction is preserved without inventing a
"system user" row that would pollute admin user lists and role checks.
"""
from __future__ import annotations

import logging
import threading
import time
import traceback
import zlib
from datetime import timedelta

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from .audit import write_event, write_security_event
from .db import execute, fetchall, fetchone

log = logging.getLogger("edutrust.scheduler")

SYSTEM_ACTOR = "SYSTEM_SCHEDULER"
# 32-bit advisory lock namespace for this application, so the scheduler's keys
# cannot collide with other tooling sharing the database.
_LOCK_NAMESPACE = 0x0ED0
# A `job_runs` row is written as RUNNING before a job executes and updated on
# completion. If the runner is SIGKILLed mid-job (or the host dies) the row is
# never updated and stays RUNNING forever, which makes the history lie about a
# run that is long over. Rows older than this are closed out as FAILED by
# reconcile_stale_runs(), which the runner calls on start and on every pass.
_RUNNING_STALE_AFTER = timedelta(
    seconds=int(getattr(settings, "SCHEDULER_RUNNING_STALE_SECONDS", 3600))
)


# ---------------------------------------------------------------------------
# handler registry
# ---------------------------------------------------------------------------
# The `handler` column stores a stable key; this maps it onto the real service
# entrypoint. Deliberately explicit rather than getattr-by-string: the trust
# metrics job must set a transaction-local GUC that is easy to lose in a refactor
# (see run_job), and an explicit table is where that is visible.
def _handlers() -> dict:
    from . import services

    return {
        "hold_expiry": services.run_hold_expiry_job,
        "payment_timeout": services.run_payment_timeout_job,
        "slot_generation": services.run_slot_generation_job,
        "trust_metrics": services.run_trust_metrics_job,
        "payout_eligibility": services.run_payout_eligibility_job,
        "provider_reconciliation": services.run_provider_reconciliation_job,
        "cleanup": services.run_cleanup_job,
        "notifications": services.send_pending_notifications,
    }


def _lock_key(job_key: str) -> int:
    """Stable advisory-lock key for a job.

    MUST NOT use builtin `hash()`: it is randomized per process (PYTHONHASHSEED),
    so two runner processes would derive different keys for the same job and
    both execute it — silently defeating the single-runner guarantee. crc32 is
    deterministic across processes and versions.
    """
    return (_LOCK_NAMESPACE << 16) | (zlib.crc32(job_key.encode("utf-8")) % 65536)


# Advisory locks are per *database session* and re-entrant within one session,
# so they alone do not stop a nested run inside a single process (e.g. a manual
# trigger arriving while the loop is executing the same job). This guards that
# narrower case; the advisory lock covers multiple processes.
_in_process_guards: dict[str, threading.Lock] = {}
_in_process_guards_lock = threading.Lock()


def _guard_for(job_key: str) -> threading.Lock:
    with _in_process_guards_lock:
        return _in_process_guards.setdefault(job_key, threading.Lock())


# ---------------------------------------------------------------------------
# registry reads
# ---------------------------------------------------------------------------
JOB_COLUMNS = """
  job_key, display_name, description, handler, interval_seconds, is_enabled,
  next_run_at, last_run_at, last_status, last_duration_ms, last_summary,
  last_error, consecutive_failures, failure_threshold, is_paused, updated_at
"""


def list_jobs() -> list[dict]:
    """Every configured job with its heartbeat, for the admin console."""
    rows = fetchall(
        f"SELECT {JOB_COLUMNS} FROM edutrust.scheduled_jobs ORDER BY display_name"
    )
    now = timezone.now()
    for row in rows:
        row["is_due"] = bool(
            row["is_enabled"]
            and not row["is_paused"]
            and row["next_run_at"] is not None
            and row["next_run_at"] <= now
        )
        row["is_paused_by_failures"] = row["consecutive_failures"] >= row["failure_threshold"]
    return rows


def get_job(job_key: str) -> dict | None:
    return fetchone(
        f"SELECT {JOB_COLUMNS} FROM edutrust.scheduled_jobs WHERE job_key = %s", [job_key]
    )


def due_jobs(limit: int = 20) -> list[dict]:
    return fetchall(
        f"""
        SELECT {JOB_COLUMNS}
        FROM edutrust.scheduled_jobs
        WHERE is_enabled AND NOT is_paused AND next_run_at <= now()
        ORDER BY next_run_at
        LIMIT %s
        """,
        [limit],
    )


def recent_runs(job_key: str | None = None, limit: int = 50) -> list[dict]:
    if job_key:
        return fetchall(
            """
            SELECT id::text, job_key, trigger, status, actor_role, started_at,
                   finished_at, duration_ms, summary, error_type, error_message
            FROM edutrust.job_runs
            WHERE job_key = %s
            ORDER BY started_at DESC
            LIMIT %s
            """,
            [job_key, limit],
        )
    return fetchall(
        """
        SELECT id::text, job_key, trigger, status, actor_role, started_at,
               finished_at, duration_ms, summary, error_type, error_message
        FROM edutrust.job_runs
        ORDER BY started_at DESC
        LIMIT %s
        """,
        [limit],
    )


# ---------------------------------------------------------------------------
# execution
# ---------------------------------------------------------------------------
def _try_lock(job_key: str) -> bool:
    with connection.cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(%s)", [_lock_key(job_key)])
        return bool(cur.fetchone()[0])


def _unlock(job_key: str) -> None:
    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_unlock(%s)", [_lock_key(job_key)])


def run_job(job_key: str, trigger: str = "SCHEDULED", user_id: str | None = None,
            roles: list[str] | None = None, request_id: str | None = None) -> dict:
    """Execute one job exactly once, recording the attempt.

    Returns a dict the API and the runner both expose:
      {job_key, status, duration_ms, summary, error, run_id}

    `status` is SUCCESS, FAILED or SKIPPED (another runner holds the lock).
    Never raises for a job failure — failures are recorded, counted against the
    failure threshold, and surfaced; a background loop that dies on the first
    bad row is not a scheduler.
    """
    handlers = _handlers()
    job = get_job(job_key)
    if job is None:
        raise KeyError(f"unknown job '{job_key}'")
    handler = handlers.get(job["handler"])
    if handler is None:
        raise KeyError(f"job '{job_key}' has unknown handler '{job['handler']}'")

    is_system = trigger == "SCHEDULED"
    actor_role = "SYSTEM" if is_system else ("ADMIN" if "ADMIN" in (roles or []) else "OPS")
    actor_user_id = None if is_system else user_id

    guard = _guard_for(job_key)
    if not guard.acquire(blocking=False):
        run_id = _record_run(job_key, trigger, "SKIPPED", actor_role, request_id,
                             error_message="job already running in this process")
        log.info("job_skipped_in_process job=%s", job_key)
        return {"job_key": job_key, "status": "SKIPPED", "run_id": run_id,
                "duration_ms": 0, "summary": None, "error": None}

    if not _try_lock(job_key):
        guard.release()
        run_id = _record_run(job_key, trigger, "SKIPPED", actor_role, request_id,
                             error_message="another runner holds the advisory lock")
        log.info("job_skipped_locked job=%s", job_key)
        return {"job_key": job_key, "status": "SKIPPED", "run_id": run_id,
                "duration_ms": 0, "summary": None, "error": None}

    run_id = _record_run(job_key, trigger, "RUNNING", actor_role, request_id)
    started = time.monotonic()
    try:
        # "SYSTEM" tells the job services to write a NULL actor into the ledger
        # (no human clicked this); the enum has no SYSTEM role.
        summary = handler(actor_user_id, ["SYSTEM"] if is_system else list(roles or []),
                          request_id=request_id)
        duration_ms = int((time.monotonic() - started) * 1000)
        _finish_run(run_id, "SUCCESS", duration_ms, summary, None, None)
        _record_success(job_key, duration_ms, summary)
        log.info("job_success job=%s trigger=%s duration_ms=%s", job_key, trigger, duration_ms)
        return {"job_key": job_key, "status": "SUCCESS", "run_id": run_id,
                "duration_ms": duration_ms, "summary": summary, "error": None}
    except Exception as exc:  # noqa: BLE001 - a job failure must never kill the loop
        duration_ms = int((time.monotonic() - started) * 1000)
        error_type = type(exc).__name__
        error_message = str(exc)[:2000]
        _finish_run(run_id, "FAILED", duration_ms, None, error_type, error_message)
        failures = _record_failure(job_key, duration_ms, error_type, error_message)
        log.error("job_failed job=%s trigger=%s error=%s: %s", job_key, trigger, error_type, error_message)
        log.debug("job_traceback job=%s\n%s", job_key, traceback.format_exc())
        return {"job_key": job_key, "status": "FAILED", "run_id": run_id,
                "duration_ms": duration_ms, "summary": None,
                "error": f"{error_type}: {error_message}", "consecutive_failures": failures}
    finally:
        _unlock(job_key)
        guard.release()


def stale_running_runs(older_than: timedelta | None = None) -> list[dict]:
    """job_runs rows still RUNNING past the abandonment window (read-only).

    Used by the readiness gate to report a dead runner without mutating anything.
    """
    return fetchall(
        """
        SELECT id::text, job_key, started_at
        FROM edutrust.job_runs
        WHERE status = 'RUNNING' AND started_at < now() - %s
        ORDER BY started_at
        """,
        [older_than or _RUNNING_STALE_AFTER],
    )


def reconcile_stale_runs(older_than: timedelta | None = None) -> int:
    """Close out job_runs rows abandoned mid-flight. Returns how many were fixed.

    A run is abandoned when it is still RUNNING long after it can plausibly have
    been in flight — the process was killed, the host died, or the connection
    dropped without the completion update. Leaving these as RUNNING makes the
    admin history claim a job is still executing hours later, and (worse) hides
    that it actually died. They are closed as FAILED with an explicit reason and
    counted against the job, so a crash loop surfaces in the heartbeat instead of
    looking like a job that simply never finishes.
    """
    window = older_than or _RUNNING_STALE_AFTER
    stale = fetchall(
        """
        SELECT id::text, job_key, started_at
        FROM edutrust.job_runs
        WHERE status = 'RUNNING' AND started_at < now() - %s
        """,
        [window],
    )
    if not stale:
        return 0
    for row in stale:
        duration_ms = int((timezone.now() - row["started_at"]).total_seconds() * 1000)
        execute(
            """
            UPDATE edutrust.job_runs
            SET status = 'FAILED', finished_at = now(), duration_ms = %s,
                error_type = 'RunnerTerminated',
                error_message = 'The runner stopped before this job finished (process killed or host lost).'
            WHERE id = %s AND status = 'RUNNING'
            """,
            [duration_ms, row["id"]],
        )
        _record_failure(
            row["job_key"], duration_ms, "RunnerTerminated",
            "runner stopped before the job finished",
        )
        write_security_event(
            "SUSPICIOUS_ACTIVITY", None, severity=2,
            metadata={"entity": "scheduler", "event": "ABANDONED_JOB_RUN",
                      "job_key": row["job_key"], "run_id": row["id"]},
        )
        log.warning("job_run_reconciled job=%s run=%s age_s=%s",
                    row["job_key"], row["id"], int(duration_ms / 1000))
    return len(stale)


def _record_run(job_key: str, trigger: str, status: str, actor_role: str | None,
                request_id: str | None, error_message: str | None = None) -> str:
    row = fetchone(
        """
        INSERT INTO edutrust.job_runs (job_key, trigger, status, actor_role, request_id, error_message)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING id::text
        """,
        [job_key, trigger, status, actor_role, request_id, error_message],
    )
    return row["id"]


def _finish_run(run_id: str, status: str, duration_ms: int, summary, error_type, error_message) -> None:
    import json

    execute(
        """
        UPDATE edutrust.job_runs
        SET status = %s, finished_at = now(), duration_ms = %s, summary = %s::jsonb,
            error_type = %s, error_message = %s
        WHERE id = %s
        """,
        [status, duration_ms,
         json.dumps(summary, default=str) if summary is not None else None,
         error_type, error_message, run_id],
    )


def _record_success(job_key: str, duration_ms: int, summary) -> None:
    import json

    execute(
        """
        UPDATE edutrust.scheduled_jobs
        SET last_run_at = now(),
            last_status = 'SUCCESS',
            last_duration_ms = %s,
            last_summary = %s::jsonb,
            last_error = NULL,
            consecutive_failures = 0,
            is_paused = false,
            next_run_at = now() + make_interval(secs => interval_seconds),
            updated_at = now()
        WHERE job_key = %s
        """,
        [duration_ms, json.dumps(summary, default=str) if summary is not None else None, job_key],
    )


def _record_failure(job_key: str, duration_ms: int, error_type: str, error_message: str) -> int:
    row = fetchone(
        """
        UPDATE edutrust.scheduled_jobs
        SET last_run_at = now(),
            last_status = 'FAILED',
            last_duration_ms = %s,
            last_error = %s,
            consecutive_failures = consecutive_failures + 1,
            -- keep retrying on the normal cadence until the threshold is hit, so
            -- a transient provider blip does not need a human
            next_run_at = now() + make_interval(secs => interval_seconds),
            is_paused = (consecutive_failures + 1) >= failure_threshold,
            updated_at = now()
        WHERE job_key = %s
        -- "just crossed" is the transition, not the state: a job already above
        -- its threshold that keeps failing (forced/manual runs) must not emit a
        -- fresh incident every time or the audit log becomes noise.
        -- RETURNING only sees NEW values, so the pre-update counter is derived
        -- arithmetically (we just added 1) rather than read back from the row.
        RETURNING consecutive_failures, is_paused,
                  ((consecutive_failures - 1) < failure_threshold) AS just_crossed
        """,
        [duration_ms, f"{error_type}: {error_message}"[:2000], job_key],
    )
    if row and row["is_paused"] and row["just_crossed"]:
        # a paused job is an operational incident: audit it, once, at the point
        # the threshold is crossed
        write_security_event("SUSPICIOUS_ACTIVITY", None, severity=3,
                             metadata={"entity": "scheduler", "job_key": job_key,
                                       "event": "JOB_PAUSED_AFTER_FAILURES",
                                       "consecutive_failures": row["consecutive_failures"],
                                       "error": error_message[:400]})
        write_event("ADMIN_ACTION", "scheduled_job", None, actor_user_id=None, actor_role=None,
                    metadata={"action": "JOB_PAUSED_AFTER_FAILURES", "job_key": job_key,
                              "actor": SYSTEM_ACTOR,
                              "consecutive_failures": row["consecutive_failures"]})
    return row["consecutive_failures"] if row else 0


# ---------------------------------------------------------------------------
# operator controls
# ---------------------------------------------------------------------------
def set_enabled(job_key: str, enabled: bool, user_id: str, roles: list[str],
                request_id: str | None = None) -> dict:
    actor_role = "ADMIN" if "ADMIN" in roles else "OPS"
    row = fetchone(
        """
        UPDATE edutrust.scheduled_jobs
        SET is_enabled = %s,
            is_paused = false,
            consecutive_failures = 0,
            -- enabling starts the clock now, not with a burst of catch-up runs
            next_run_at = now(),
            updated_at = now()
        WHERE job_key = %s
        RETURNING job_key, is_enabled, interval_seconds, next_run_at
        """,
        [enabled, job_key],
    )
    if row is None:
        raise KeyError(f"unknown job '{job_key}'")
    write_event("ADMIN_ACTION", "scheduled_job", None, actor_user_id=user_id,
                actor_role=actor_role, request_id=request_id,
                metadata={"action": "SET_JOB_ENABLED" if enabled else "SET_JOB_DISABLED",
                          "job_key": job_key})
    return row


def set_interval(job_key: str, interval_seconds: int, user_id: str, roles: list[str],
                 request_id: str | None = None) -> dict:
    if interval_seconds < 60:
        raise ValueError("interval_seconds must be at least 60")
    actor_role = "ADMIN" if "ADMIN" in roles else "OPS"
    row = fetchone(
        """
        UPDATE edutrust.scheduled_jobs
        SET interval_seconds = %s,
            next_run_at = LEAST(next_run_at, now() + make_interval(secs => %s)),
            updated_at = now()
        WHERE job_key = %s
        RETURNING job_key, interval_seconds, next_run_at
        """,
        [interval_seconds, interval_seconds, job_key],
    )
    if row is None:
        raise KeyError(f"unknown job '{job_key}'")
    write_event("ADMIN_ACTION", "scheduled_job", None, actor_user_id=user_id,
                actor_role=actor_role, request_id=request_id,
                metadata={"action": "SET_JOB_INTERVAL", "job_key": job_key,
                          "interval_seconds": interval_seconds})
    return row


def reset_job(job_key: str, user_id: str, roles: list[str], request_id: str | None = None) -> dict:
    """Clear a failure pause so a fixed job resumes on its normal cadence."""
    actor_role = "ADMIN" if "ADMIN" in roles else "OPS"
    row = fetchone(
        """
        UPDATE edutrust.scheduled_jobs
        SET is_paused = false, consecutive_failures = 0, next_run_at = now(), updated_at = now()
        WHERE job_key = %s
        RETURNING job_key, is_enabled, is_paused, consecutive_failures, next_run_at
        """,
        [job_key],
    )
    if row is None:
        raise KeyError(f"unknown job '{job_key}'")
    write_event("ADMIN_ACTION", "scheduled_job", None, actor_user_id=user_id,
                actor_role=actor_role, request_id=request_id,
                metadata={"action": "RESET_JOB", "job_key": job_key})
    return row


# ---------------------------------------------------------------------------
# heartbeat (readiness gate)
# ---------------------------------------------------------------------------
def heartbeat_status(stale_multiplier: float = 2.0) -> dict:
    """Are enabled jobs running on cadence?

    A job is *stale* when it is enabled, not paused, and `now - last_run_at`
    exceeds `stale_multiplier * interval`. A job that has never run is stale
    only after `stale_multiplier * interval` has elapsed since `next_run_at`
    (i.e. it was enabled and skipped its first window) — otherwise a freshly
    enabled job would be reported broken before it had a chance to run.
    """
    jobs = fetchall(
        """
        SELECT job_key, display_name, interval_seconds, is_enabled, is_paused,
               last_run_at, last_status, consecutive_failures, failure_threshold, last_error
        FROM edutrust.scheduled_jobs
        ORDER BY display_name
        """
    )
    now = timezone.now()
    stale: list[dict] = []
    paused: list[dict] = []
    running: list[dict] = []
    for job in jobs:
        if job["is_paused"]:
            paused.append(job)
            continue
        if not job["is_enabled"]:
            continue
        running.append(job)
        window = timedelta(seconds=job["interval_seconds"] * stale_multiplier)
        if job["last_run_at"] is None:
            # never ran: only stale once a full window has passed since it was
            # enabled (next_run_at is set to now() on enable)
            job_row = fetchone("SELECT next_run_at FROM edutrust.scheduled_jobs WHERE job_key=%s",
                               [job["job_key"]])
            if job_row and now - job_row["next_run_at"] > window:
                job["stale_for_seconds"] = int((now - job_row["next_run_at"]).total_seconds())
                stale.append(job)
            continue
        if now - job["last_run_at"] > window:
            job["stale_for_seconds"] = int((now - job["last_run_at"]).total_seconds())
            stale.append(job)

    return {
        "enabled_jobs": len(running),
        "stale": [{"job_key": j["job_key"], "display_name": j["display_name"],
                   "interval_seconds": j["interval_seconds"],
                   "stale_for_seconds": j.get("stale_for_seconds"),
                   "last_run_at": j["last_run_at"]} for j in stale],
        "paused": [{"job_key": j["job_key"], "display_name": j["display_name"],
                    "consecutive_failures": j["consecutive_failures"],
                    "last_error": j["last_error"]} for j in paused],
        "healthy": len(stale) == 0 and len(paused) == 0,
    }


# ---------------------------------------------------------------------------
# the loop
# ---------------------------------------------------------------------------
def run_once(*, force_all: bool = False, job_keys: list[str] | None = None) -> list[dict]:
    """One scheduling pass. `force_all` ignores cadence (used by --once/--now)."""
    if job_keys:
        targets = [get_job(k) for k in job_keys]
        targets = [t for t in targets if t]
    elif force_all:
        targets = fetchall(f"SELECT {JOB_COLUMNS} FROM edutrust.scheduled_jobs ORDER BY display_name")
    else:
        targets = due_jobs()
    results = []
    for job in targets:
        if not job["is_enabled"] and not (force_all or job_keys):
            continue
        if job["is_paused"] and not (force_all or job_keys):
            continue
        results.append(run_job(job["job_key"], trigger="SCHEDULED"))
    return results


def loop(interval_seconds: int = 20, max_iterations: int | None = None, stop_event=None) -> None:
    """Blocking scheduler loop.

    Each pass takes due jobs and executes them. Nothing about a pass is
    transactional across jobs: one failing job must not delay the others.
    """
    log.info("scheduler_started poll_interval=%ss", interval_seconds)
    # a previous process may have been killed mid-job; close those out before
    # scheduling anything new, otherwise the history keeps claiming RUNNING
    try:
        reconcile_stale_runs()
    except Exception:  # noqa: BLE001 - never stop the loop from starting
        log.exception("scheduler_reconcile_failed")
    iteration = 0
    while True:
        if stop_event is not None and stop_event.is_set():
            break
        try:
            results = run_once()
            for result in results:
                log.info("scheduler_pass job=%s status=%s", result["job_key"], result["status"])
        except Exception:  # noqa: BLE001 - the loop itself must survive
            log.exception("scheduler_pass_crashed")
        iteration += 1
        if max_iterations is not None and iteration >= max_iterations:
            break
        # sleep in small slices so a shutdown signal is not ignored for long
        for _ in range(int(interval_seconds)):
            if stop_event is not None and stop_event.is_set():
                break
            time.sleep(1)
        if stop_event is not None and stop_event.is_set():
            break
    log.info("scheduler_stopped iterations=%s", iteration)
