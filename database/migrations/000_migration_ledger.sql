-- EduTrust Algeria — Migration Ledger
-- Purpose:
--   Make the checked-in SQL chain safely re-runnable and auditable.
--
--   The chain is not idempotent: 001 does `CREATE TYPE user_status AS ENUM (...)`
--   with no guard, so re-running against a migrated database dies with
--   `type "user_status" already exists` (exit code 3). Before this ledger the
--   runner had no way to distinguish "already applied" from "broken", which made
--   a redeploy — or any retry after a partial failure — impossible to do safely.
--   Operators had to remember whether a database had been migrated.
--
--   This file is applied FIRST and is itself idempotent. scripts/run_migrations.py
--   then skips any chain member already recorded here.
--
-- Applies on top of: nothing (it runs before 001).
-- Target: PostgreSQL 14+

BEGIN;

CREATE SCHEMA IF NOT EXISTS edutrust;

-- One row per applied migration file. `checksum` pins the content, so editing an
-- already-applied migration (which would leave existing databases silently
-- diverged from a fresh one) is detected instead of ignored.
CREATE TABLE IF NOT EXISTS edutrust.schema_migrations (
  filename    TEXT PRIMARY KEY,
  checksum    TEXT NOT NULL,
  applied_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  duration_ms INTEGER
);

COMMENT ON TABLE edutrust.schema_migrations IS
  'Applied migration files + content checksums; written by scripts/run_migrations.py';

COMMIT;
