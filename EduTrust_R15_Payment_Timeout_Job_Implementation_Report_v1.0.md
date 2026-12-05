# EduTrust — R15 Job 2: Payment Timeout / Reconciliation Job — Implementation Report v1.0

**Date:** 2026-08-24
**Branch:** `arena/01a03280-edutrust`
**Scope:** R15 background-jobs workstream, job 2 of 8 — the **payment
timeout/reconciliation job** (Planning §11: "Payment timeout/reconciliation
job | Detect stale payment pending states | **Do not auto-confirm without
provider proof**"; "All jobs must be idempotent and safe to retry"), exposed as
the manual DEV trigger `POST /api/v1/internal/jobs/payment-timeout`.

---

## 1. What was approved (and therefore implemented)

- **Planning §11** (authoritative job list + critical rules) — job 2 of 8.
- **VS2 payment lifecycle (existing):** DEV mock provider; `initiate` creates
  the payment `PENDING` + booking `PAYMENT_PENDING`; the booking's
  `hold_expires_at` is the payment deadline; provider proof rows in
  `payment_provider_events` (migration 002, lifecycle trigger 003: inserts must
  be `RECEIVED`, terminal states protected); the mock `payment.confirmed` /
  `payment.failed` event path already encodes the **late-payment** behavior
  (confirmation after hold expiry → payment CONFIRMED + auto-refund
  `LATE_PAYMENT_AFTER_EXPIRY`).
- **R15 job 1 (shipped):** explicitly deferred `PAYMENT_PENDING` bookings to
  this job ("do not auto-confirm without provider proof — out of scope" for the
  hold-expiry job).

## 2. Recorded decisions (session instruction: most sensible defaults, noted here)

| Decision | Default chosen | Rationale |
|---|---|---|
| Trigger | `POST /api/v1/internal/jobs/payment-timeout`, **OPS/ADMIN** manual | Same convention as job 1 + the R15 notification worker (no scheduler in DEV; recurring execution is R21). |
| **Provider proof mechanism** | The job reconciles **only against stored, PROCESSED provider events** in `payment_provider_events` (the schema's proof store, provider `'OTHER'` in DEV). The job never queries a live provider (none exists in DEV) and never invents one. | This is the only proof source in the approved schema; the mock flow is synchronous/atomic, so stored proof is complete. |
| **Critical rule enforcement** | The job **never auto-confirms**: no code path in the job sets a payment CONFIRMED or a booking BOOKED. A PROCESSED `payment.confirmed` proof on a payment still open is a contradictory state (unreachable under atomic processing; re-applying would double-post the ledger) → the payment is flagged `reconciliation_required` + `PAYMENT_RECONCILIATION_REQUIRED` event written (existing anomaly convention), state untouched. | Direct implementation of "do not auto-confirm without provider proof"; also avoids ledger double-posting on a corrupted state. |
| Failed proof | PROCESSED `payment.failed` proof on an open (INITIATED/PENDING) payment → payment reconciled to `FAILED` (`failed_at` set, `PAYMENT_FAILED` event, in-app parent notification) — same effect as the mock/fail path, driven by the stored proof. | Reconciliation = catching up state to what the proof already established. |
| No proof | Payment left untouched (no auto-confirm, **no invented failure**). A late provider confirmation still flows through the designed R6 late-payment path (confirm + auto-refund). | Inventing a `FAILED` status without provider proof would be the same sin as auto-confirming, in the opposite direction. |
| Timeout half | `PAYMENT_PENDING` bookings past their own `hold_expires_at` → `EXPIRED` + slot released (AVAILABLE, hold fields cleared), `FOR UPDATE` locks. | Job 1's deferred scope; the deadline is the booking's existing `hold_expires_at` (no new policy invented); slot release mirrors job 1. |
| Detection half | Open payments on hold-expired bookings (any booking state) reported as `stale_open_payments` — detection only, no state change. | "Detect stale payment pending states" is the job's stated purpose; these remain late-payment candidates. |
| Audit | `ADMIN_ACTION` (`RUN_PAYMENT_TIMEOUT_JOB`, job flag + counters) + `ADMIN_ACCESS` (`jobs_payment_timeout`) | Matches the job-trigger precedent (jobs 1, notification worker). |
| Scheduler | Not implemented | R21 (ops infrastructure) territory. |

## 3. Implementation

- **services.py** — `run_payment_timeout_job(user_id, roles, request_id)`:
  single tx; locks stale `PAYMENT_PENDING` bookings (`hold_expires_at <= now()`)
  + their open payments; per payment, proof check in the order
  confirmed-anomaly → failed-reconcile → stale-detect; booking expiry + slot
  release; lingering-stale detection pass; job summary.
- **views.py / urls.py** — `internal/jobs/payment-timeout` (`POST`,
  `@require_roles("OPS","ADMIN")`).
- **Frontend (admin dashboard):** "Jobs" card — second trigger
  "Run payment timeout / reconciliation" with run summary (expired /
  reconciled / stale detected / reconciliation-required).
- No schema change (the proof store + lifecycle trigger already existed —
  migration 002/003); no new enum values; no change to the mock provider
  endpoints or the late-payment flow.

## 4. Tests (new file `tests/test_jobs_payment_timeout_r15.py`, 5 tests)

| Test | Proves |
|---|---|
| `test_timeout_expires_stale_payment_pending_and_releases_slot` | stale PAYMENT_PENDING → booking EXPIRED, slot AVAILABLE (hold fields cleared), payment stays PENDING (no auto-confirm, no invented failure), no session; 2nd run: zero mutations, stale payment re-detected (idempotent) |
| `test_timeout_reconciles_open_payment_with_failed_provider_proof` | PROCESSED failed proof → payment FAILED (failed_at set, PAYMENT_FAILED +1), booking EXPIRED + slot released, payment no longer "stale"; idempotent 2nd run |
| `test_timeout_flags_confirmed_proof_anomaly_without_auto_confirm` | PROCESSED confirmed proof on an open payment (contradictory state) → payment **untouched** (still PENDING, no session), `reconciliation_required` + `PAYMENT_RECONCILIATION_REQUIRED` +1, booking EXPIRED; then a LATER provider confirmation still works through the R6 late-payment path (payment CONFIRMED + auto-refund) |
| `test_timeout_ignores_fresh_holds_and_fulfilled_bookings` | fresh PAYMENT_PENDING (future hold, slot still HELD) and a fulfilled BOOKED + CONFIRMED booking untouched; not in any summary list |
| `test_role_matrix_and_audit` | PARENT/TEACHER/SUPPORT 403; OPS + ADMIN 200; audit +1 and security +1 per run |

## 5. Verification

- Full backend suite: **340 passed** (606.62s) — 335 prior + 5 new job tests,
  no regressions (late-payment / expiry paths re-verified in the run; provider
  event lifecycle trigger constraints respected by the test proof injection).
- Job file alone: 5/5 (12.14s).
- Frontend build: clean (type-check included); "Jobs" card shows both triggers.
- Migration chain unchanged (006 is the latest; fresh bootstrap already
  verified for it in the R14 round).

## 6. Still open (R15 remaining jobs — separate slices)

- **Slot generation from availability rules** (job 3): depends on R9
  availability rules (user-directed skip pending contracts) — **blocked**.
- **Trust-metrics worker** (job 5) = R16: spec partly INFERRED — sensible
  default metric definitions to be recorded in its own slice.
- **Payout eligibility** (job 6), **provider reconciliation** (job 7 — note:
  the payment side is partially covered by job 2's reconciliation half; the
  refund/payout provider states remain), **cleanup** (job 8): not started.
- **Recurring execution** (scheduler/cron): R21 infrastructure.
