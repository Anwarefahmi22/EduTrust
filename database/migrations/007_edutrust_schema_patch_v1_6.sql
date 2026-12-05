-- EduTrust Algeria — Schema Patch v1.6
-- Purpose:
--   R21: production task scheduler. The eight Planning §11 background jobs were
--   manual OPS/ADMIN triggers only ("there is no scheduler in DEV"). This patch
--   adds the two tables the Django-native runner needs:
--     * scheduled_jobs — one row per job: cadence, enablement, and the
--       heartbeat the readiness gate watches (last_run_at / next_run_at /
--       consecutive_failures / last_error).
--     * job_runs       — one row per execution attempt (manual or scheduled),
--       for the admin history view and for failure forensics.
-- Applies on top of:
--   edutrust_schema_v1.sql
--   edutrust_schema_patch_v1_1.sql
--   edutrust_schema_patch_v1_2_RECONSTRUCTED_DRAFT.sql
--   edutrust_schema_patch_v1_3.sql
--   edutrust_schema_patch_v1_4.sql
--   edutrust_schema_patch_v1_5.sql
-- Target: PostgreSQL 14+
-- No architecture, state-machine, API, or MVP-scope changes: the jobs
-- themselves are untouched; this only records and schedules them.
--
-- Recorded decisions:
--   * A job row is disabled by default (is_enabled = false) EXCEPT nothing —
--     all eight start disabled and are enabled by the operator. A scheduler
--     that silently starts mutating bookings the moment it is deployed is
--     worse than one that requires one explicit click.
--   * next_run_at is stored, not derived: a run that takes longer than its
--     interval must not cause a burst of catch-up runs on the next tick.
--   * interval_seconds has a 60s floor (CHECK) — anything faster is a runaway.
--   * job_runs is append-only (no UPDATE/DELETE paths in the app layer); it is
--     swept by the cleanup job, not by the scheduler.

BEGIN;

SET search_path TO edutrust, public;

-- =========================================================
-- 1. SCHEDULED JOBS (the registry + heartbeat)
-- =========================================================

CREATE TABLE scheduled_jobs (
  job_key            TEXT PRIMARY KEY,
  display_name       TEXT NOT NULL,
  description        TEXT NOT NULL DEFAULT '',
  -- which service entrypoint this row drives; the runner maps it explicitly
  handler            TEXT NOT NULL,
  interval_seconds   INTEGER NOT NULL CHECK (interval_seconds >= 60),
  is_enabled         BOOLEAN NOT NULL DEFAULT false,
  next_run_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_run_at        TIMESTAMPTZ,
  last_status        TEXT CHECK (last_status IN ('SUCCESS', 'FAILED')),
  last_duration_ms   INTEGER,
  last_summary       JSONB,
  last_error         TEXT,
  consecutive_failures INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_failures >= 0),
  -- once failures reach the threshold the runner stops attempting the job and
  -- leaves it for a human (auto-retry loops on a broken job are how a broken
  -- deploy turns into a broken week)
  failure_threshold  INTEGER NOT NULL DEFAULT 3 CHECK (failure_threshold >= 1),
  is_paused          BOOLEAN NOT NULL DEFAULT false,
  created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE scheduled_jobs IS
  'R21 task scheduler registry: cadence + heartbeat for the eight background jobs';
COMMENT ON COLUMN scheduled_jobs.handler IS
  'explicit service entrypoint key, resolved by edutrust_api.scheduler.HANDLERS';
COMMENT ON COLUMN scheduled_jobs.failure_threshold IS
  'consecutive failures after which the runner pauses the job for human review';

CREATE INDEX idx_scheduled_jobs_due
  ON scheduled_jobs (next_run_at)
  WHERE is_enabled AND NOT is_paused;

-- =========================================================
-- 2. JOB RUNS (history / forensics)
-- =========================================================

CREATE TABLE job_runs (
  id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  job_key        TEXT NOT NULL REFERENCES scheduled_jobs(job_key) ON DELETE CASCADE,
  trigger        TEXT NOT NULL CHECK (trigger IN ('SCHEDULED', 'MANUAL')),
  status         TEXT NOT NULL CHECK (status IN ('RUNNING', 'SUCCESS', 'FAILED', 'SKIPPED')),
  actor_role     TEXT,
  started_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at    TIMESTAMPTZ,
  duration_ms    INTEGER,
  summary        JSONB,
  error_type     TEXT,
  error_message  TEXT,
  request_id     TEXT
);

COMMENT ON TABLE job_runs IS
  'Append-only execution history for the background jobs (admin Jobs view + failure forensics)';
COMMENT ON COLUMN job_runs.trigger IS
  'SCHEDULED = runner loop; MANUAL = OPS/ADMIN console trigger';
COMMENT ON COLUMN job_runs.status IS
  'RUNNING while in flight; SKIPPED when the job was already running elsewhere (advisory lock held)';

CREATE INDEX idx_job_runs_job_key_started
  ON job_runs (job_key, started_at DESC);

CREATE INDEX idx_job_runs_failures
  ON job_runs (started_at DESC)
  WHERE status = 'FAILED';

-- =========================================================
-- 3. SEED THE EIGHT JOBS (disabled)
-- =========================================================
-- Cadences are the "most sensible default" for a two-sided tutoring
-- marketplace and are all operator-editable via the admin console:
--   hold expiry        every 60s   — holds last 600s; expire promptly or the
--                                    marketplace deadlocks on phantom holds
--   payment timeout    every 5m    — stale PENDING payments reconcile often
--   slot generation    every 6h    — 28-day rolling horizon, cheap when full
--   trust metrics      every 1h    — derived metrics, no user-visible urgency
--   payout eligibility every 6h    — batch grouping for ops
--   reconciliation     every 15m   — provider drift detection
--   cleanup            every 1h    — idempotency keys (24h TTL) + counters
--   notifications      every 60s   — in-app drain, users expect prompt delivery

INSERT INTO scheduled_jobs (job_key, display_name, description, handler, interval_seconds, next_run_at)
VALUES
  ('expire-held-bookings', 'Hold expiry',
   'Expire held bookings past their hold window and release their slots.',
   'hold_expiry', 60, now()),
  ('payment-timeout', 'Payment timeout',
   'Expire stale pending payments; never auto-confirms without provider proof.',
   'payment_timeout', 300, now()),
  ('generate-slots', 'Slot generation',
   'Extend every active availability rule across the rolling 28-day horizon.',
   'slot_generation', 21600, now()),
  ('recalc-trust-metrics', 'Trust metrics',
   'Rebuild teacher trust metrics from sessions, reviews and disputes.',
   'trust_metrics', 3600, now()),
  ('payout-eligibility', 'Payout eligibility',
   'Mark completed sessions eligible for payout grouping.',
   'payout_eligibility', 21600, now()),
  ('provider-reconciliation', 'Provider reconciliation',
   'Reconcile open payments and refunds against stored provider records.',
   'provider_reconciliation', 900, now()),
  ('cleanup', 'Cleanup',
   'Purge expired idempotency keys and housekeeping rows.',
   'cleanup', 3600, now()),
  ('send-pending-notifications', 'Notification dispatch',
   'Drain pending in-app notifications to delivered (in-app only, OPS-POL-009).',
   'notifications', 60, now())
ON CONFLICT (job_key) DO NOTHING;

COMMIT;
