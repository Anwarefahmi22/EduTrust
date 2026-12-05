# EduTrust — Deployment & Production Readiness v1.0

**Date:** 2026-12-05
**Verified commit:** `main` @ `c4a8d34` (PR #1 → base, PR #2 → UI round)
**Verdict:** the application is **functionally complete and internally consistent**
end-to-end, but it is **not production-launchable**: four mocks block real use
(§3). This document is the deploy procedure plus the honest blocker list.

---

## 1. What "verified" means here

`main` was checked out to a detached worktree, migrated onto an empty PostgreSQL
16 database, and served as two processes (Django API :8000, Next.js :3000 with
the `/api/*` rewrite). Then:

| Check | Result |
|---|---|
| API liveness (`GET /api/v1/taxonomy`, `/teachers/search`) | 200 / 200 |
| Unknown API path | 404 (no catch-all leaking) |
| `/`, `/parent`, `/teacher`, `/admin` | 200 / 200 / 200 / 200 |
| Unknown web route | 404 |
| Same-origin `/api` proxy through Next | 200 |
| Landing page server-side catalogue fetch | live rows rendered (not the fallback) |
| `scripts/flow_smoke.py` (FLOW_SMOKE) | **PASS — 82/82** |
| Search → hold → pay → session → report → dispute → ops resolution | full chain green |
| Auth lifecycle (register, login, refresh rotation, old-token reuse, logout, revoke, bad password) | correct |
| Mock kill-switch (`MOCK_PAYMENT_PROVIDER_ENABLED=false` → 403) | enforced |
| Backend pytest suite, whole repo | **464 passed** (456 baseline + 8 new readiness guards) |
| `npx tsc --noEmit` / `npm run build` after the sign-out fix | clean / green |
| `scripts/readiness_check.py --config` on the DEV instance | 10 pass, 10 warn, **3 block** (correctly refuses "ready") |

The five audited flows work against a real database with real state
transitions — this is not a stub. Where it stops being "real" is the money
rail and everything that depends on operations staff existing (§3).

## 2. Required environment

```bash
APP_ENV=production                 # any non-development value enables the guards
DEBUG=false
SECRET_KEY=<48+ random chars>      # python -c "import secrets;print(secrets.token_urlsafe(48))"
JWT_SECRET=<48+ random chars>
DATABASE_URL=postgresql://user:pass@host:5432/edutrust
ALLOWED_HOSTS=app.example.com      # no '*' and no localhost
MOCK_PAYMENT_PROVIDER_ENABLED=false
REAL_PAYMENT_ENABLED=false         # flip only once a provider is integrated (§3.1)
REAL_PAYOUT_ENABLED=false          # flip only once payouts are real (§3.2)
# SECURE_SSL_REDIRECT default=true when deployed; set false only behind a redirecting proxy
# SECURE_HSTS_SECONDS default=31536000 when deployed
```

The API **refuses to boot** in a deployed environment when `SECRET_KEY` /
`JWT_SECRET` are missing, are the published DEV values, or are shorter than 32
characters (`backend/edutrust/settings.py`). Deployed environments also default
to `SECURE_SSL_REDIRECT=true`, HSTS (1 year, subdomains, preload) and secure
cookies; DEV keeps them off so local `http://` previews work.

## 3. Mocks that block real use (honest list)

### 3.1 Payment provider — **blocks collecting money**

`POST /payments/initiate` creates a payment row in `PENDING`; the only way it
becomes `CONFIRMED` is `POST /payments/:id/mock/succeed`. There is **no real
provider integration** (CIB / EDAHABIA / Cash Pilot are enum values only, no
client, no webhook receiver, no signature verification). With
`MOCK_PAYMENT_PROVIDER_ENABLED=false` the mock routes return **403** and the
booking simply stays unpaid — the flow correctly stops rather than pretending.

Consequence: every booking dead-ends at `PAYMENT_PENDING`. Sessions, reports,
reviews and disputes are only reachable after a mock confirmation.

### 3.2 Payouts — **blocks paying teachers**

`REAL_PAYOUT_ENABLED=false` and the payout lifecycle is manual/mock
(`/admin/payouts/process` groups sessions and writes a mock provider reference).
Teachers can see earnings but cannot be paid.

### 3.3 Notifications — in-app only

Approved policy is in-app only (OPS-POL-009): `status` moves `PENDING →
DELIVERED` via the manual worker. No email/SMS/push, so users only see
notifications inside the console, and only when they are logged in.

### 3.4 Verification documents — metadata only

`POST /teachers/verifications` accepts document metadata with a synthetic
`upload_token`; there is no file storage, no upload endpoint and no signed-URL
document access. An operator approving "identity verified" is approving a claim
recorded in the database, not an artefact they can open. **This undermines the
platform's core trust promise** until real document storage exists.

### 3.5 Operational triggers — no scheduler

All eight background jobs (hold expiry, payment timeout, trust metrics, payout
eligibility, reconciliation, cleanup, slot generation, notification dispatch) are
manual `POST /internal/jobs/*` calls from the admin console. Nothing runs on a
schedule, so held bookings do not expire, stale payments are not reconciled and
slots are not extended unless an operator clicks. A real deploy needs cron/worker
invocation (the endpoints are already idempotent).

### 3.6 Localisation — partial

Only the session-report and search-filter values are localised in UI copy; the
consoles are English-only although the data model carries `ar`/`fr`/`en` names and
`preferred_locale`. RTL handling exists in CSS but is not exercised end-to-end.

## 4. Deploy procedure

```bash
# 1. schema (checked-in SQL chain, in order)
python scripts/run_migrations.py            # needs psql + DATABASE_URL

# 2. platform account (/admin has no public sign-up by design)
python backend/manage.py create_platform_admin \
    --email ops@example.com --name "Ops Lead" --roles OPS,ADMIN
#    deployed envs additionally need --i-know-this-is-production;
#    password: --password, $PLATFORM_ADMIN_PASSWORD, or interactive prompt

# 3. taxonomy (the migration chain ships no seed rows — search filters need it)
psql "$DATABASE_URL" -c "INSERT INTO edutrust.subjects (code, name_ar, name_en) VALUES ('MATH','رياضيات','Mathematics');"
psql "$DATABASE_URL" -c "INSERT INTO edutrust.academic_levels (code, name_ar, name_fr, sort_order) VALUES ('BAC','بكالوريا','Baccalauréat',1);"

# 4. services
python backend/manage.py runserver 0.0.0.0:8000      # or gunicorn/uwsgi
cd frontend && npm ci && npm run build && npm run start

# 5. readiness gate (exit 0 ready, 1 blocked, 2 ready-with-warnings)
python scripts/readiness_check.py --config \
    --api https://api.example.com --web https://app.example.com

# 6. functional proof against the deployed instance
FLOW_SMOKE_API=https://api.example.com FLOW_SMOKE_WEB=https://app.example.com \
    python scripts/flow_smoke.py
```

`scripts/readiness_check.py` is the gate (it exits non-zero, so it can be wired
into CI/a deploy hook; note the repository has no CI pipeline configured yet): it blocks on DEV secrets, `DEBUG=true`,
mock providers enabled, `ALLOWED_HOSTS=*`, an empty taxonomy (search cannot work)
and any of the four routes or the `/api` proxy failing.

## 5. Operational notes

- **Sessions:** access tokens live 15 minutes. This round fixed a real defect:
  all three consoles' "Sign out" only cleared local React state, leaving a live
  server session and refresh token behind. `lib/ui.ts` now exposes
  `attachSession()` (refresh-on-expiry via the existing `registerSessionAuth`
  hook, which was previously dead code) and `endSession()` (calls
  `POST /auth/logout` before dropping state). Verified at the API level: after
  logout the same refresh token returns 401. Tokens are held in memory +
  `sessionStorage`, never in cookies.
- **Audit:** sensitive reads (admin payment drilldown, user detail, ledger) write
  `ADMIN_ACTION` + `ADMIN_ACCESS`; the drilldown never returns raw provider
  payloads (asserted in FLOW_SMOKE).
- **Idempotency:** all mutating financial routes require an `Idempotency-Key`;
  keys are retained 24h and swept by the cleanup job.
- **Backups/retention:** not addressed in this repo — needs a database backup
  policy before launch.

## 6. Bottom line

| Area | State |
|---|---|
| Business logic, state machines, concurrency guards | production-grade (456 tests, zero flakes) |
| AuthN/AuthZ, audit, idempotency | production-grade |
| UI (4 routes, three consoles) | complete and consistent |
| Deployment hardening | **added in this round** (fails fast on DEV secrets, TLS defaults) |
| Real payments | **missing — blocks revenue** |
| Real payouts | **missing** |
| Document upload/verification artefacts | **missing — weakens the trust promise** |
| Scheduled jobs | **missing — manual only** |

**Do not open this to real families and teachers yet.** It is a complete,
honest demo/staging system; the payment rail, payout rail, document storage and
job scheduler are the four workstreams that stand between it and launch.
