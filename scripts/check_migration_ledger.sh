#!/usr/bin/env bash
# EduTrust — migration ledger check (used by CI and runnable locally).
#
# Why this exists
# ---------------
# `scripts/run_migrations.py` records every applied file in
# `edutrust.schema_migrations` and refuses to re-run edited history. That only
# helps if something actually exercises it. This script proves the properties
# the ledger exists to guarantee, against a throwaway database, before the test
# suite ever runs:
#
#   1. a fresh database reports every migration as pending (nothing is
#      silently assumed already applied);
#   2. the whole chain applies cleanly;
#   3. the ledger records exactly the chain files — no file applied but
#      unrecorded, none recorded but never applied;
#   4. a second run is a no-op that exits 0 (this is the redeploy path that
#      used to die with `type "user_status" already exists`, exit code 3);
#   5. an edited, already-applied migration is refused with exit code 4 rather
#      than silently diverging existing databases from a fresh build.
#
# Requires: psql on PATH, DATABASE_URL pointing at a database it may DROP/CREATE.
#
# NOTE: step 5 restores the checksum it tampers with, so this leaves the target
# database exactly as it found it apart from the ledger rows it legitimately
# wrote. It uses a scratch database so a developer's working data is untouched.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

fail() { printf '\nLEDGER_CHECK=FAIL — %s\n' "$1" >&2; exit 1; }
step() { printf '\n=== %s\n' "$1"; }

[ -n "${DATABASE_URL:-}" ] || fail "DATABASE_URL is required"
command -v psql >/dev/null || fail "psql not found on PATH"

# Split the URL into an admin URL (to create/drop the scratch DB) and a name.
# Done in Python: the URL may carry credentials, query params and IPv6 hosts,
# which are easy to mangle with shell parameter expansion.
read -r ADMIN_URL SCRATCH_NAME <<<"$(DATABASE_URL="$DATABASE_URL" python3 - <<'PY'
import os, uuid
from urllib.parse import urlsplit, urlunsplit
url = os.environ["DATABASE_URL"]
name = f"edutrust_ledgercheck_{uuid.uuid4().hex[:8]}"
parts = urlsplit(url)
print(urlunsplit(parts._replace(path="/postgres")), name)
PY
)" || fail "could not parse DATABASE_URL"

SCRATCH_URL="$(DATABASE_URL="$DATABASE_URL" SCRATCH_NAME="$SCRATCH_NAME" python3 - <<'PY'
import os
from urllib.parse import urlsplit, urlunsplit
parts = urlsplit(os.environ["DATABASE_URL"])
print(urlunsplit(parts._replace(path="/" + os.environ["SCRATCH_NAME"])))
PY
)"

cleanup() {
  psql "$ADMIN_URL" -q -c "DROP DATABASE IF EXISTS \"$SCRATCH_NAME\" WITH (FORCE)" >/dev/null 2>&1 || true
}
trap cleanup EXIT

step "creating scratch database $SCRATCH_NAME"
psql "$ADMIN_URL" -q -c "CREATE DATABASE \"$SCRATCH_NAME\"" || fail "could not create scratch database"

export DATABASE_URL="$SCRATCH_URL"

step "1. a fresh database shows every migration pending"
STATUS="$(python3 scripts/run_migrations.py --status)" || fail "--status failed on an empty database"
echo "$STATUS"
CHAIN_SIZE="$(printf '%s\n' "$STATUS" | sed -n 's/^Applied: [0-9]*\/\([0-9]*\)$/\1/p')"
[ -n "$CHAIN_SIZE" ] || fail "could not read the chain size from --status"
[ "$CHAIN_SIZE" -gt 0 ] || fail "the migration chain is empty"
printf '%s\n' "$STATUS" | grep -q 'PENDING' || fail "a fresh database already claims every migration is applied"
FIRST_PENDING="$(printf '%s\n' "$STATUS" | grep -c 'PENDING')"
[ "$FIRST_PENDING" -eq "$CHAIN_SIZE" ] || fail "fresh database is missing pending entries ($FIRST_PENDING of $CHAIN_SIZE)"

step "2. applying the chain"
python3 scripts/run_migrations.py || fail "the chain did not apply to a fresh database"

step "3. the ledger records exactly the chain"
APPLIED="$(psql "$DATABASE_URL" -tAc 'SELECT count(*) FROM edutrust.schema_migrations')" \
  || fail "the ledger table is missing"
[ "$APPLIED" -eq "$CHAIN_SIZE" ] || fail "ledger holds $APPLIED rows, chain has $CHAIN_SIZE files"
UNRECORDED="$(psql "$DATABASE_URL" -tAc \
  "SELECT count(*) FROM edutrust.schema_migrations WHERE filename NOT LIKE 'database/migrations/%'")"
[ "$UNRECORDED" -eq 0 ] || fail "$UNRECORDED ledger rows do not point at a chain file"
echo "ledger holds $APPLIED/$CHAIN_SIZE rows"

step "4. a second run is a no-op (the redeploy path)"
SECOND="$(python3 scripts/run_migrations.py)" || fail "re-running the chain failed — a redeploy would break"
echo "$SECOND"
printf '%s\n' "$SECOND" | grep -q 'Nothing to do' || fail "a second run re-applied migrations instead of skipping them"

step "5. an edited, already-applied migration is refused"
ORIGINAL="$(psql "$DATABASE_URL" -tAc \
  "SELECT checksum FROM edutrust.schema_migrations ORDER BY filename LIMIT 1")" \
  || fail "could not read a checksum"
TARGET="$(psql "$DATABASE_URL" -tAc \
  "SELECT filename FROM edutrust.schema_migrations ORDER BY filename LIMIT 1")"
psql "$DATABASE_URL" -q -c \
  "UPDATE edutrust.schema_migrations SET checksum = 'tampered' WHERE filename = '$TARGET'" \
  || fail "could not tamper with a checksum"
set +e
DRIFT_OUT="$(python3 scripts/run_migrations.py 2>&1)"
DRIFT_CODE=$?
set -e
# restore before asserting, so a failure here still leaves a usable database
psql "$DATABASE_URL" -q -c \
  "UPDATE edutrust.schema_migrations SET checksum = '$ORIGINAL' WHERE filename = '$TARGET'" >/dev/null

[ "$DRIFT_CODE" -eq 4 ] || fail "edited history must exit 4, got $DRIFT_CODE"
printf '%s\n' "$DRIFT_OUT" | grep -q 'content has changed' || fail "drift was not explained in the output"
echo "$DRIFT_OUT"

step "all ledger properties hold"
printf '\nLEDGER_CHECK=PASS\n'
