"""Migration chain runner — re-runnability and drift detection.

What must hold (and what each test pins):

1. a fresh database runs the whole chain and records every file in the ledger;
2. running the chain a second time is a no-op that exits 0 — the failure this
   fixes: 001 creates `user_status` unguarded, so before the ledger a redeploy
   died with "type already exists" and exit code 3;
3. `--status` reports applied vs pending and mutates nothing;
4. `--baseline` adopts a database that was migrated before the ledger existed,
   without re-executing anything;
5. editing an already-applied migration (drift) is refused, because it silently
   diverges existing databases from a fresh build.

These drive the real script against a scratch database, because the behaviour
that matters is what `psql` does, not a mock of it.
"""
from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUNNER = ROOT / "scripts" / "run_migrations.py"


def _database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        pytest.skip("DATABASE_URL is not set")
    return url


def _scratch_url(base: str, name: str) -> str:
    parts = urlsplit(base)
    return urlunsplit(parts._replace(path=f"/{name}"))


def _psql(url: str, sql: str) -> subprocess.CompletedProcess:
    return subprocess.run(["psql", url, "-v", "ON_ERROR_STOP=1", "-tAc", sql],
                          text=True, capture_output=True)


def _run(url: str, *args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "DATABASE_URL": url}
    return subprocess.run([sys.executable, str(RUNNER), *args],
                          text=True, capture_output=True, env=env)


@pytest.fixture()
def scratch_db():
    """A throwaway database, dropped afterwards (the chain is destructive)."""
    base = _database_url()
    name = f"edutrust_migtest_{uuid.uuid4().hex[:8]}"
    admin = _scratch_url(base, "postgres")
    created = _psql(admin, f'CREATE DATABASE "{name}"')
    if created.returncode != 0:
        pytest.skip(f"cannot create a scratch database: {created.stderr.strip()[:200]}")
    url = _scratch_url(base, name)
    try:
        yield url
    finally:
        _psql(admin, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def test_fresh_chain_applies_and_is_recorded(scratch_db):
    result = _run(scratch_db)
    assert result.returncode == 0, result.stderr
    assert "Migration chain complete." in result.stdout

    applied = _psql(scratch_db, "SELECT count(*) FROM edutrust.schema_migrations").stdout.strip()
    assert int(applied) == 8, "every chain file must be recorded, not just the last"


def test_second_run_is_a_safe_no_op(scratch_db):
    """The exact scenario that used to fail: redeploy onto a migrated database."""
    assert _run(scratch_db).returncode == 0

    again = _run(scratch_db)
    assert again.returncode == 0, (
        "re-running the chain must not fail — this was the redeploy blocker\n"
        + again.stderr
    )
    assert "Nothing to do" in again.stdout
    assert "already exists" not in again.stderr


def test_status_lists_applied_and_pending_without_changing_anything(scratch_db):
    assert _run(scratch_db).returncode == 0
    status = _run(scratch_db, "--status")
    assert status.returncode == 0, status.stderr
    assert "Applied: 8/8" in status.stdout
    assert "PENDING" not in status.stdout

    # and mutating nothing means the ledger still holds exactly eight rows
    count = _psql(scratch_db, "SELECT count(*) FROM edutrust.schema_migrations").stdout.strip()
    assert count == "8"


def test_baseline_adopts_a_preexisting_database(scratch_db):
    """A database migrated before the ledger existed must be adoptable."""
    # simulate the old world: schema present, no ledger rows
    assert _run(scratch_db).returncode == 0
    _psql(scratch_db, "DELETE FROM edutrust.schema_migrations")

    adopted = _run(scratch_db, "--baseline")
    assert adopted.returncode == 0, adopted.stderr
    assert "Baseline-recorded" in adopted.stdout

    count = _psql(scratch_db, "SELECT count(*) FROM edutrust.schema_migrations").stdout.strip()
    assert count == "8"
    # after adopting, the chain is a clean no-op instead of failing on 001
    assert _run(scratch_db).returncode == 0


def test_edited_migration_is_refused_as_drift(scratch_db, tmp_path, monkeypatch):
    assert _run(scratch_db).returncode == 0
    # rewrite one recorded checksum to stand in for an edited history file
    _psql(scratch_db,
          "UPDATE edutrust.schema_migrations SET checksum = 'deadbeef' "
          "WHERE filename LIKE '%004_%'")

    drifted = _run(scratch_db)
    assert drifted.returncode == 4, "an edited applied migration must be refused"
    assert "content has changed" in drifted.stderr
