# EduTrust — Task Scheduler (R21) v1.0

**Date:** 2026-12-05
**Branch:** `arena/0d7e6774-edutrust` (base `main` @ `6b1d1c4`)
**Status:** implemented, tested, **not merged**

---

## 1. What was missing and what this adds

The eight Planning §11 background jobs already existed as idempotent services and
were reachable only as manual OPS/ADMIN triggers. Nothing ran on a schedule, so
unless a human clicked *Run*:

- held bookings never expired, and their slots stayed locked;
- stale `PENDING` payments were never reconciled;
- availability slots were never extended past the current horizon;
- teacher trust metrics drifted;
- payouts were never grouped as eligible;
- idempotency keys were never swept.

This adds a **scheduler**, not new business logic. The job functions are
untouched (except for the actor-role change in §4).

## 2. Design decision: Django-native runner, no APScheduler

| Option | Verdict |
|---|---|
| **APScheduler in-process** | **Rejected.** Not a dependency; double-fires under multiple gunicorn workers; state lives in process memory, so "last run / next run / failures" cannot be shown to an operator or survive a restart. A scheduler you cannot inspect is one you cannot trust with expiring money. |
| **Celery beat** | **Rejected.** Needs a broker (Redis) the project does not have, for eight queries an hour. |
| **Django management command + 2 tables** | **Chosen.** The schedule is data, the runner is a process, every attempt is a row. Operators can see and edit cadence, the readiness gate can watch a heartbeat, and a restart loses nothing. |

### Components

| Path | Role |
|---|---|
| `database/migrations/007_edutrust_schema_patch_v1_6.sql` | `edutrust.scheduled_jobs` (registry + heartbeat) and `edutrust.job_runs` (append-only history); seeds the eight jobs **disabled** |
| `backend/edutrust_api/scheduler.py` | registry reads, execution, locking, failure accounting, heartbeat |
| `backend/edutrust_api/management/commands/run_scheduler.py` | the loop process (`--once`, `--all`, `--jobs`, `--status`) |
| `backend/edutrust_api/views.py` + `urls.py` | `GET /admin/jobs`, `POST /admin/jobs/:key/run`, `PATCH /admin/jobs/:key` |
| `frontend/app/admin/page.tsx` | Jobs section rebuilt: live status table, enable toggles, cadence edit, reset, run history |
| `scripts/readiness_check.py` | heartbeat gate |
| `tests/test_scheduler_r21.py` | 28 tests |

## 3. Single-runner guarantee (two layers)

1. **`pg_try_advisory_lock`** — session-scoped, released automatically when a
   connection dies (so a crashed runner never leaves a stuck lock). Any number of
   runner processes can be started; a runner that cannot take a job's lock
   records `SKIPPED` and moves on instead of blocking.
2. **In-process guard** — advisory locks are per *session* and re-entrant within
   one, so they do not stop a nested run in the same process (a manual trigger
   arriving while the loop is mid-job). A per-job `threading.Lock` covers that.

> **Bug caught during implementation:** the first version derived the lock key
> with builtin `hash()`. Python randomizes string hashing per process
> (`PYTHONHASHSEED`), so two runner processes computed **different** keys for the
> same job and both would have executed it — silently defeating the entire
> guarantee, with no error. Now `zlib.crc32`, which is deterministic across
> processes and versions, and pinned by `test_lock_key_is_stable_across_processes`.

## 4. Audit identity for scheduled runs

`event_ledger.actor_role` is a `role_name` enum (`PARENT, TEACHER, ADMIN, OPS,
SUPPORT`) with **no SYSTEM member**, and `actor_user_id` is a foreign key to
`users`. Inventing a "system user" row would pollute admin user lists, role
checks and account-deletion flows.

Decision: scheduled runs write **`actor_user_id = NULL`, `actor_role = NULL`**
and `job_runs.actor_role = 'SYSTEM'`. A human run records the real user and role.
The scheduler passes the sentinel `["SYSTEM"]` in the roles list; the eight job
services translate that into a `None` actor role. `NULL` is therefore an
unambiguous "no human did this" marker, and the two are distinguishable in a
single query.

## 5. Trust-metrics job: the `SET LOCAL` path

`teacher_trust_metrics` is protected by a trigger that raises unless
`edutrust.internal_metric_update = 'on'` (set with `SET LOCAL` inside the job's
own transaction). A scheduler that calls the job outside a request transaction
could easily lose that. It is preserved, and pinned from both directions:

- `test_trigger_still_blocks_direct_metric_writes` — a plain `UPDATE` still raises
  `teacher_trust_metrics is derived; direct writes are blocked`;
- `test_scheduled_trust_metrics_job_can_still_write` — the scheduled run writes a
  real row successfully.

Verified live as well: with a teacher present, `run_scheduler --once --jobs
recalc-trust-metrics` created/updated the metrics row with `SET LOCAL` intact.

## 6. Cadence (operator-editable, seeded)

| Job | Default | Why |
|---|---|---|
| Hold expiry | 60 s | holds last 600 s; prompt expiry prevents phantom-hold deadlock |
| Notification dispatch | 60 s | in-app drain; users expect prompt delivery |
| Payment timeout | 5 min | reconcile stale `PENDING` often, never auto-confirm |
| Provider reconciliation | 15 min | drift detection |
| Cleanup | 1 h | 24 h idempotency TTL |
| Trust metrics | 1 h | derived, no user-visible urgency |
| Slot generation | 6 h | 28-day rolling horizon, cheap when full |
| Payout eligibility | 6 h | batch grouping for ops |

**All eight are seeded disabled.** A scheduler that starts mutating bookings the
moment it is deployed is worse than one that needs one explicit click. Interval
floor is 60 s (DB `CHECK` + API + UI).

## 7. Failure handling

- Every attempt is a `job_runs` row (`RUNNING → SUCCESS/FAILED/SKIPPED`) with
  duration, summary JSON, error type/message.
- `consecutive_failures` increments; **success resets it to 0**.
- At `failure_threshold` (default 3) the job **pauses for human review** — an
  auto-retrying broken job is how a bad deploy becomes a bad week.
- The pause is audited **once, on the crossing** (a `SUSPICIOUS_ACTIVITY`
  severity-3 security event + `ADMIN_ACTION JOB_PAUSED_AFTER_FAILURES`). Later
  failures while already paused add no new incident.
- The loop never dies: a crashing job is caught, recorded, and the next tick runs
  normally (`test_loop_survives_a_crashing_job`).

> **Bug caught during implementation:** `RETURNING` exposes *new* column values,
> so the first "did this just cross the threshold?" check was always true once
> paused, suppressing every incident. Now derived arithmetically from the
> pre-update counter, which is exact under concurrency without a read-back.

## 8. Readiness gate

`scripts/readiness_check.py --config` now evaluates the scheduler:

| Condition | Result |
|---|---|
| `SCHEDULER_ENABLED=false` in a deployed env | **BLOCK** — nothing is scheduled |
| `SCHEDULER_ENABLED=false` in DEV | warn |
| enabled job, `now - last_run_at` > 2× its interval | **BLOCK** — runner is down |
| enabled job paused after failures | **BLOCK** — needs a human |
| enabled job never run, but still inside its first window | pass (a fresh job is not "broken") |
| no jobs enabled while the scheduler is on | warn |

Verified live: a job with `last_run_at` 5 h ago (interval 1 h) →
`BLOCK: stale…18000s (> 2.0x)`; a paused job →
`BLOCK: paused after 3 failures — RuntimeError: boom`.

## 9. Deployment

```bash
# one process, its own systemd unit / supervisor program
python manage.py run_scheduler --interval 20

# cron-friendly single pass (non-zero exit if any job failed)
python manage.py run_scheduler --once

# manual catch-up after an outage (ignores cadence and enabled flags)
python manage.py run_scheduler --once --all

# what is scheduled, and is it healthy
python manage.py run_scheduler --status
```

Required env: `SCHEDULER_ENABLED=true` (mirrors "a runner is deployed"; read by
the admin view and the readiness gate). Optional: `SCHEDULER_POLL_SECONDS`
(default 20), `SCHEDULER_STALE_MULTIPLIER` (default 2).

SIGTERM/SIGINT finishes the current pass and exits cleanly (verified: log line
`scheduler_stopped iterations=1`).

## 10. Verification

| Check | Result |
|---|---|
| `tests/test_scheduler_r21.py` | **28 passed** |
| Full backend suite | see below |
| `npx tsc --noEmit` | clean |
| `npm run build` | green |
| `scripts/flow_smoke.py` | **91 passed** (was 82; +9 scheduler checks) — FLOW_SMOKE=PASS |
| Live loop, 3 iterations | both enabled jobs ran once, heartbeat advanced to `now + interval` |
| Graceful shutdown | clean exit on SIGTERM |
| Readiness gate | BLOCK on stale, BLOCK on paused, pass on fresh |

FLOW_SMOKE additions cover: status readable, all eight jobs seeded, heartbeat
exposes stale/paused, manual run accepted, enable→visible→disable round trip,
sub-60 s cadence rejected, run recorded in history.

## 11. Remaining limits (honest)

- **Single-database assumption.** Locking is Postgres advisory locks; there is no
  cross-database coordination (not needed for this deployment shape).
- **No catch-up backfill.** `next_run_at` is recomputed from *now*, so a job that
  missed its window during an outage runs once when the scheduler returns rather
  than N times. This is deliberate (a burst of 40 hold-expiry runs is not
  useful), but it means `--once --all` is the explicit catch-up tool.
- **No per-job timeouts.** A job that hangs holds its lock until the connection
  drops; there is no `statement_timeout` per job yet. Worth adding before launch.
- `job_runs` grows unbounded until the cleanup job is extended to sweep it
  (currently it purges idempotency keys and sessions only).
- The four production blockers from the deployment readiness doc are unchanged:
  **mock payments, mock payouts, metadata-only verification documents**, and (now
  addressed) the scheduler. Real payments/payouts and document storage remain the
  gating work before launch.
