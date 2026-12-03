# EduTrust — R15 Job 1: Hold-Expiry Job Trigger — Implementation Report v1.0

**Date:** 2026-08-24
**Branch:** `arena/01a03280-edutrust`
**Scope:** R15 background-jobs workstream, job 1 of 8 — the **hold expiry job**
(Planning §11: "Hold expiry job | Expire stale booking holds | Idempotent; lock
booking/slot"; "All jobs must be idempotent and safe to retry"), exposed as the
manual DEV trigger `POST /api/v1/internal/jobs/expire-held-bookings`.

---

## 1. What was approved (and therefore implemented)

- **Planning §11** (authoritative job list + critical rules): hold expiry is job 1;
  rules = idempotent, lock booking/slot.
- **VS1 (existing):** `expire_held_bookings()` manual helper already implements the
  core (HELD + `hold_expires_at < now()` → `EXPIRED` + slot released, `FOR UPDATE`
  locks). The Post-VS8 roadmap noted "none as jobs (expire_held_bookings exists as
  manual helper only)". This slice makes it a job: trigger endpoint + audit + UI.

## 2. Recorded decisions (session instruction: most sensible defaults, noted here)

| Decision | Default chosen | Rationale |
|---|---|---|
| Trigger | `POST /api/v1/internal/jobs/expire-held-bookings`, **OPS/ADMIN** manual | Same convention as the R15 notification worker (no scheduler in DEV; recurring execution is R21 ops infrastructure). |
| Core behavior | Unchanged: HELD + past `hold_expires_at` → booking `EXPIRED` + slot `AVAILABLE` (held_until/held_by cleared), under `FOR UPDATE` locks | Planning §11 rules already satisfied by the VS1 helper; idempotent (status-guarded). |
| Scope | **Only HELD bookings** | PAYMENT_PENDING belongs to the separate payment-timeout job (Planning §11 job 2: "do not auto-confirm without provider proof") — not touched here. |
| Return value | Helper now returns `{"expired": n, "ids": [...]}` (was `int`) | No existing callers (verified: manual helper only); ids make runs verifiable/auditable. |
| Audit | `ADMIN_ACTION` (`EXPIRE_HELD_BOOKINGS`, job flag + expired count) + `ADMIN_ACCESS` security event | Matches the job-trigger precedent (R15 notification worker). |
| Scheduler | Not implemented | R21 (CI/deployment/ops infrastructure) territory; the trigger is the approved surface. |

## 3. Implementation

- **services.py** — `expire_held_bookings()` now returns `{"expired", "ids"}`;
  new `run_hold_expiry_job(user_id, roles, request_id)` wrapper (runs the core,
  writes the audit, returns the summary).
- **views.py / urls.py** — `internal/jobs/expire-held-bookings` (`POST`,
  `@require_roles("OPS","ADMIN")`).
- **Frontend (admin dashboard):** "Jobs" card — "Expire held bookings" button +
  result line; documents idempotency, audit, and the PAYMENT_PENDING exclusion.
- No schema change; no new enum values; no change to the late-payment flow
  (payment mock/succeed on an expired hold still takes its own EXPIRED + auto-refund
  branch — covered by the existing R6 tests in the full run).

## 4. Tests (new file `tests/test_jobs_hold_expiry_r15.py`, 3 tests)

| Test | Proves |
|---|---|
| `test_hold_expiry_expires_stale_holds_and_releases_slots` | stale HELD (expiry forced into the past) → in `ids`, booking `EXPIRED`, slot `AVAILABLE` with hold fields cleared; second run leaves it alone (idempotent) |
| `test_hold_expiry_ignores_future_holds_and_other_states` | fresh HELD (future expiry) and a PAYMENT_PENDING booking are untouched |
| `test_hold_expiry_role_matrix_and_audit` | PARENT/TEACHER/SUPPORT → 403; OPS/ADMIN → 200; audit +1 per run (ADMIN_ACTION + ADMIN_ACCESS) |

## 5. Verification

- Full backend suite: **332 passed** (543.87s) — 329 prior + 3 new job tests, no
  regressions (late-payment/expiry paths re-verified in the run).
- Job file alone: 3/3.
- Frontend build: clean (7/7 routes); "Jobs" card on `/admin`.

## 6. Still open (R15 remaining jobs — separate slices)

- **Payment timeout/reconciliation** (job 2): "do not auto-confirm without provider
  proof" — needs the provider-proof mechanic; higher risk (financial).
- **Slot generation from availability rules** (job 3): depends on R9 availability
  rules (user-directed skip pending contracts).
- **Metrics worker** (job 5) = R16: spec partly INFERRED — owner decision required.
- **Payout eligibility** (job 6), **provider reconciliation** (job 7), **cleanup**
  (job 8): not started.
- **Recurring execution** (scheduler/cron): R21 infrastructure.
