#!/usr/bin/env python3
"""Run the approved EduTrust migration chain.

This runner intentionally executes the checked-in SQL files in order. It does
not generate or alter migrations.

Why the ledger
--------------
The chain is **not idempotent**: 001 runs `CREATE TYPE user_status AS ENUM (...)`
unguarded, so a second run against a migrated database fails with
"type already exists" and exit code 3. Before this change an operator had no way
to tell "already applied" from "broken", which made redeploys and retries after
a partial failure unsafe — you had to remember by hand which database was where.

Now every applied file is recorded in `edutrust.schema_migrations` (created by
`database/migrations/000_migration_ledger.sql`, which runs first and is itself
idempotent). Behaviour:

  default        apply everything not yet recorded; skip what is
  --status       show applied / pending, change nothing
  --baseline     record every pending file as applied WITHOUT running it, for a
                 database that was migrated before the ledger existed
  --dry-run      print what would be applied, change nothing

Checksums: an already-applied file whose content has changed is reported as an
error, because editing history leaves existing databases silently diverged from
a freshly-built one. Re-run with --allow-drift only if you know why it changed.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEDGER = "database/migrations/000_migration_ledger.sql"
MIGRATIONS = [
    "database/migrations/001_edutrust_schema_v1.sql",
    "database/migrations/002_edutrust_schema_patch_v1_1.sql",
    "database/migrations/003_edutrust_schema_patch_v1_2_RECONSTRUCTED_DRAFT.sql",
    "database/migrations/004_edutrust_schema_patch_v1_3.sql",
    "database/migrations/005_edutrust_schema_patch_v1_4.sql",
    "database/migrations/006_edutrust_schema_patch_v1_5.sql",
    "database/migrations/007_edutrust_schema_patch_v1_6.sql",
    "database/migrations/008_edutrust_schema_patch_v1_7.sql",
]


def psql(database_url: str, sql: str, tuples_only: bool = True) -> subprocess.CompletedProcess:
    args = ["psql", database_url, "-v", "ON_ERROR_STOP=1", "-tA" if tuples_only else "-q", "-c", sql]
    return subprocess.run(args, text=True, capture_output=True)


def psql_file(database_url: str, path: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["psql", database_url, "-v", "ON_ERROR_STOP=1", "-f", str(path)],
        text=True, capture_output=True,
    )


def checksum(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def ledger_exists(database_url: str) -> bool:
    result = psql(
        database_url,
        "SELECT to_regclass('edutrust.schema_migrations') IS NOT NULL",
    )
    return result.returncode == 0 and result.stdout.strip() == "t"


def applied(database_url: str) -> dict[str, str]:
    """{filename: checksum} already recorded."""
    result = psql(database_url, "SELECT filename, checksum FROM edutrust.schema_migrations")
    if result.returncode != 0:
        return {}
    rows = {}
    for line in result.stdout.splitlines():
        if "|" in line:
            name, digest = line.split("|", 1)
            rows[name.strip()] = digest.strip()
    return rows


def record(database_url: str, rel: str, digest: str, duration_ms: int | None) -> subprocess.CompletedProcess:
    return psql(
        database_url,
        "INSERT INTO edutrust.schema_migrations (filename, checksum, duration_ms) "
        f"VALUES ('{rel}', '{digest}', {duration_ms if duration_ms is not None else 'NULL'}) "
        "ON CONFLICT (filename) DO UPDATE SET checksum = EXCLUDED.checksum, "
        "applied_at = now(), duration_ms = EXCLUDED.duration_ms",
    )


def main(argv: list[str]) -> int:
    status_only = "--status" in argv
    baseline = "--baseline" in argv
    dry_run = "--dry-run" in argv or status_only
    allow_drift = "--allow-drift" in argv

    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        print("DATABASE_URL is required", file=sys.stderr)
        return 2

    for rel in [LEDGER, *MIGRATIONS]:
        if not (ROOT / rel).exists():
            print(f"Missing migration file: {ROOT / rel}", file=sys.stderr)
            return 3

    if not dry_run:
        result = psql_file(database_url, ROOT / LEDGER)
        if result.returncode != 0:
            print(f"Migration ledger could not be created:\n{result.stderr}", file=sys.stderr)
            return result.returncode

    have = applied(database_url) if ledger_exists(database_url) else {}

    # --- drift detection -----------------------------------------------------
    drifted = []
    for rel in MIGRATIONS:
        if rel in have and have[rel] != checksum(ROOT / rel):
            drifted.append(rel)
    if drifted and not allow_drift:
        print("These migrations were already applied but their content has changed:", file=sys.stderr)
        for rel in drifted:
            print(f"  {rel}", file=sys.stderr)
        print(
            "Existing databases are now diverged from a fresh build. Either restore "
            "the original file and add a new patch migration, or re-run with "
            "--allow-drift if the edit is intentional.",
            file=sys.stderr,
        )
        return 4

    pending = [rel for rel in MIGRATIONS if rel not in have]

    if status_only:
        total_applied = len([rel for rel in MIGRATIONS if rel in have])
        print(f"Applied: {total_applied}/{len(MIGRATIONS)}")
        for rel in MIGRATIONS:
            mark = "applied" if rel in have else "PENDING"
            print(f"  [{mark:7}] {rel}")
        return 0

    if baseline:
        for rel in pending:
            record(database_url, rel, checksum(ROOT / rel), None)
            print(f"Baseline-recorded (not executed): {rel}")
        print("Baseline complete — the chain will now skip these files.")
        return 0

    if not pending:
        print("Nothing to do — the chain is fully applied.")
        return 0

    for rel in pending:
        path = ROOT / rel
        if dry_run:
            print(f"Would apply {rel}")
            continue
        print(f"Applying {rel} ...", flush=True)
        started = time.monotonic()
        result = psql_file(database_url, path)
        if result.returncode != 0:
            print(f"Migration failed: {rel}\n{result.stderr}", file=sys.stderr)
            return result.returncode
        duration_ms = int((time.monotonic() - started) * 1000)
        recorded = record(database_url, rel, checksum(path), duration_ms)
        if recorded.returncode != 0:
            # the DDL succeeded but the ledger did not: fail loudly rather than
            # reporting success, otherwise the next run would re-apply this file
            print(f"Applied {rel} but could not record it:\n{recorded.stderr}", file=sys.stderr)
            return recorded.returncode

    print("Migration chain complete.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
