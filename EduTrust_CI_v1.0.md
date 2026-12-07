# EduTrust — Continuous Integration v1.0

**Workflow:** `.github/workflows/ci.yml`
**Triggers:** every pull request, every push to `main`, manual dispatch
**Runtime:** ~20 minutes wall clock; the four jobs run in parallel

---

## 1. What runs, and why each job exists

A job is only worth having if it can fail for a reason a human cares about. Each
one below is paired with the defect class it catches.

| Job | Steps | Catches |
|---|---|---|
| **Backend** | migration ledger check → `pytest` | Schema/migration breakage, and the 531-test regression net |
| **FLOW_SMOKE** | migrate → build → start API+web → `flow_smoke.py` | End-to-end flow breakage that unit tests miss: a route that 500s only behind the proxy, a doc upload that works in-process but not over HTTP |
| **Frontend** | `npm ci` → `tsc --noEmit` → `next build` | Type errors and build failures — i.e. "the deploy cannot even be built" |
| **Readiness** | prod config → CI config → live reachability | A gate that has gone quiet, and a web tier that cannot reach the API |

### Why `main` is not treated more leniently than a PR

A merge is the moment code lands that nobody re-tested against a clean database.
Running the identical jobs on `push: main` is the only cheap way to catch a bad
merge (especially a semantic conflict, where two PRs each green produce a red
`main`).

### Why the migration ledger check runs *before* the tests

`scripts/run_migrations.py` records applied files in `edutrust.schema_migrations`
and refuses to re-run edited history. If that ledger is not trustworthy, a green
test run means nothing — the tests ran against whatever schema the chain happened
to leave behind. `scripts/check_migration_ledger.sh` asserts the five properties
that make it trustworthy, against a scratch database:

1. a fresh database reports every migration pending;
2. the chain applies cleanly;
3. the ledger records exactly the chain (no unrecorded file, no phantom row);
4. a second run is a no-op that exits 0 — the redeploy path that used to die with
   `type "user_status" already exists`, exit 3;
5. an edited, already-applied migration exits 4 instead of diverging history.

Point 5 tampers with a checksum and then restores it, so the check leaves the
database usable.

### Why the readiness job runs three times

Reportedly-green gates are the most dangerous kind, so each run asserts a
*specific* expected outcome via `readiness_check.py --expect`:

| Run | Configuration | Asserts |
|---|---|---|
| 1 | `APP_ENV=production` | **BLOCKED**, and blocked *for the mock-payment reason* |
| 2 | `APP_ENV=ci` | **BLOCKED** by the two known payment gaps — no more, no fewer |
| 3 | live servers | no `FAIL` line; the `/api` proxy works; the landing page server-fetched the catalogue |

Run 1 is the important one. Mock payments are not environment-gated in the gate,
which is correct: no configuration can call itself launch-ready while revenue is
mocked. `--expect blocked --block-reason MOCK_PAYMENT_PROVIDER_ENABLED` fails if
the gate passes, *and* fails if it is blocked for an unrelated reason. A job that
runs a gate and ignores its exit code proves nothing.

Run 3 is the only check that can catch "the web tier cannot reach the API":
`grep 'PASS  same-origin /api proxy works'` and `grep 'PASS  landing page
server-fetches the live catalogue'`. The second is what distinguishes a real
build from one serving its offline fallback.

---

## 2. Environment

CI runs as `APP_ENV=ci`, which `settings.py` treats as **not deployed**: DEBUG and
the mock payment provider are permitted, and the production secret guard does not
fire. That is deliberate — CI is not a production smoke test. The readiness job
covers the production configuration separately with `APP_ENV=production`.

Secrets used in the workflow are obvious throwaways (`ci-only-...`) and are
declared in the workflow file, not stored as repository secrets. There is nothing
here worth protecting: they sign tokens for a database that is destroyed with the
runner.

PostgreSQL is a **pinned `postgres:16` service container** with a `pg_isready`
health check. Both parts matter:

- pinning stops a surprise major upgrade changing what CI proves;
- the health check stops the first `psql` call racing server startup — the
  classic source of intermittent "works on re-run" failures.

The workflow's `DATABASE_URL` (`localhost:5432`) is correct for the Actions
runner, where service containers are published to the job's host.

---

## 3. A bug this workflow had before it was ever committed

The first version of the `backend` job ran the ledger check and then `pytest`,
without applying migrations to the job's own database. That looked fine, because
the ledger check does migrate — but it migrates a *scratch* database it drops
afterwards, precisely so it cannot damage working data. The result was **486
failed, 36 errors**, every one of them `relation "edutrust.security_events" does
not exist`, from a workflow that reads as obviously correct.

It was found by executing the job's `run:` blocks locally against a real
PostgreSQL rather than by reading the YAML. The `Apply migrations` step now
follows the ledger check, and the same run is green.

A second bug only the runner could find: `test_second_process_records_skipped_when_the_lock_is_held`
re-parsed `DATABASE_URL` by hand for its second connection, silently dropping the
password. That passes against a local `trust` cluster and fails against CI's
password-protected postgres (`fe_sendauth: no password supplied`). It now takes
its parameters from `settings.DATABASES`, like every other query in the suite.
Reproduced locally by switching the cluster to `scram-sha-256`.

Neither bug was visible by reading the YAML or by running the suite on a
developer's machine. This is the argument for `scripts/simulate_workflow.py` below: a workflow is code,
and code that has never been executed is code that has never been tested.

---

## 4. Running the same checks locally

Every check is a script, so none of this requires GitHub:

```bash
# 1. the migration ledger properties (needs psql + DATABASE_URL)
bash scripts/check_migration_ledger.sh

# 2. the suite
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -q tests

# 3. the frontend job
npm ci --prefix frontend
npx --prefix frontend tsc --noEmit -p frontend
npm --prefix frontend run build

# 4. the workflow itself: parse it, then execute each run: block in order
python3 scripts/simulate_workflow.py .github/workflows/ci.yml backend --dry-run
python3 scripts/simulate_workflow.py .github/workflows/ci.yml frontend
python3 scripts/simulate_workflow.py .github/workflows/ci.yml flow-smoke \
  --set DATABASE_URL=postgresql://you@127.0.0.1:5432/edutrust_ci
python3 scripts/simulate_workflow.py .github/workflows/ci.yml readiness \
  --set DATABASE_URL=postgresql://you@127.0.0.1:5432/edutrust_ci
```

The workflow was also validated against the official GitHub workflow schema
(`SchemaStore/github-workflow.json`, Draft-07): **0 errors**.

`scripts/simulate_workflow.py` does not emulate the Actions runner. What it does
prove — and what actually breaks — is that every `run:` block is valid shell,
references files that exist, and exits 0 against a real PostgreSQL and a real
Next.js build. `--set` exists because a real runner supplies its services at the
addresses the workflow declares, while locally you point them somewhere else.

---

## 5. Deliberate omissions

Recorded so they are decisions, not oversights:

- **No coverage threshold.** There is no coverage gate because a percentage would
  be met by tests of the mock payment provider, which proves nothing about the
  parts that matter. The FLOW_SMOKE assertions are the real coverage argument.
- **No lint gate.** `npm run lint` is `next lint || true` in `package.json`;
  turning it into a gate today would fail on pre-existing warnings and block every
  PR. Worth doing once the existing set is cleared.
- **No deployment.** CI verifies; it does not ship. There is no production
  environment to ship to, and the readiness gate says so.
- **No dependency/security scanning.** Worth adding (`npm audit`, pip-audit,
  CodeQL) and cheap, but unrelated to proving the current code works.
- **No PostgreSQL matrix.** One pinned major is enough to catch regressions; a
  matrix would double the runtime to prove something nothing depends on yet.

---

## 6. What CI cannot tell you

CI passing means the code works. It does **not** mean the product is launchable.
The launch blockers are unchanged and are all visible in the readiness output:

1. **Mock payments** — `REAL_PAYMENT_ENABLED=false`; `/mock/*` confirms payments
   with no provider. No real revenue.
2. **Payouts** — not wired to a provider.
3. **Document pipeline** — the cipher is now AES-256-GCM (the bespoke EDD1
   construction is retired and its files are migrated), but ID documents still
   need **malware scanning** and **EXIF stripping**.
4. Operational: database backups, per-job `statement_timeout`, a retention sweep
   for `job_runs`.

Job 4 of the readiness workflow asserts exactly this: a green run of the pipeline
still reports `READINESS=BLOCKED`, for the payment reason, and the build is honest
about it rather than passing silently.
