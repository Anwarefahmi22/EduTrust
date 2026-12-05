# EduTrust — R16: Trust-Metrics Worker — Implementation Report v1.0

**Date:** 2026-08-24
**Branch:** `arena/01a03280-edutrust`
**Scope:** R16 / R15 job 5 of 8 — the **metrics worker** (Planning §11:
"Metrics worker | Recalculate teacher trust metrics | Only worker can update
derived metrics"; SM §13.4: "reviews + sessions + bookings + disputes →
Metrics Worker → teacher_trust_metrics → Teacher Trust Profile API"; schema
trigger `trg_teacher_trust_metrics_protect`), exposed as the manual DEV
trigger `POST /api/v1/internal/jobs/recalc-trust-metrics`.

---

## 1. What was approved (and therefore implemented)

- **Planning §11** job 5 of 8 + critical rule "Only worker can update
  derived metrics".
- **SM §13.4** — the metrics worker is the single path from
  reviews/sessions/bookings/disputes to `teacher_trust_metrics`; "Teacher
  cannot directly mutate trust metrics."
- **Schema (001):** `teacher_trust_metrics` table (fixed target columns) +
  `protect_teacher_trust_metrics()` trigger — every INSERT/UPDATE/DELETE is
  blocked unless the session runs with
  `edutrust.internal_metric_update = on` ("In production, combine this with
  DB GRANTs so only a metrics worker can write").
- **Roadmap:** R16 was "REMAINING — derived metrics spec partly INFERRED".

## 2. Recorded decisions (session instruction: most sensible defaults, noted here)

The derived-metric spec is partly INFERRED — each definition below is the
most sensible reading of the schema columns + existing data, and is recorded
in the service docstring too:

| Column | Definition (default) | Rationale |
|---|---|---|
| `completed_sessions_count` | sessions `status='COMPLETED'` | Direct. |
| `verified_rating` | `AVG(reviews.rating)` over `is_verified AND status='VISIBLE'` reviews; NULL when none | The product principle is **verified** reviews; SM §10.3 — REMOVED is "excluded from ... metrics", FLAGGED/HIDDEN are moderation interventions. |
| `review_count` | Same population as `verified_rating` | Consistent with the rating aggregate. |
| `attendance_rate` | 100 × attended / (attended + teacher_absent); attended = attendance_status ∈ (PRESENT, PARTIAL, STUDENT_ABSENT), teacher_absent = TEACHER_ABSENT; NULL when no assessable session | Teacher was at the appointment for all three "attended" values (PARTIAL = partial attendance; STUDENT_ABSENT = teacher showed). SM §8.6: NO_SHOW_TEACHER requires admin confirmation, so the status is authoritative when computed. |
| `cancellation_rate` | 100 × CANCELLED / (BOOKED + COMPLETED + CANCELLED) bookings; NULL when none | Booking-level — a cancellation while PAYMENT_PENDING has no session, so session-level would understate. |
| `dispute_rate` | 100 × disputes (OPEN/UNDER_REVIEW/RESOLVED — REJECTED/CANCELLED are dismissed) attached to a settled session (COMPLETED/NO_SHOW_*) / settled sessions, **capped at 100** (LEAST); NULL when none | Multiple disputes can attach to one settled session; the schema CHECK keeps the column 0–100, so the cap is the only compliant reading. |
| `repeat_booking_rate` | 100 × students with ≥ 2 delivered bookings (BOOKED/COMPLETED) / distinct students with delivered bookings; NULL when none | "Repeat booking" = same student books the teacher again. |
| `avg_response_seconds` | **NULL — not invented** | No response-time source exists in the approved schema; the column is nullable. |
| `calculated_at` | `now()` per run | Auditability of the recalculation. |

| Decision | Default chosen | Rationale |
|---|---|---|
| Trigger | `POST /api/v1/internal/jobs/recalc-trust-metrics`, OPS/ADMIN manual | Same convention as jobs 1/2 + the R15 notification worker (no scheduler in DEV; recurring execution is R21). |
| Mechanism | Pure recalculation: one set-based `INSERT ... SELECT ... ON CONFLICT (teacher_id) DO UPDATE` over **every** teacher_profile (inactive teachers get zeroed rows) | The table always mirrors the sources; idempotent by construction; the trust-profile APIs' LEFT JOINs + COALESCEs keep working. |
| Write guard | The worker is the only path that sets `edutrust.internal_metric_update=on` — `SET LOCAL` inside its transaction (auto-reverts on commit/rollback; verified not to leak) | Satisfies "Only worker can update derived metrics" with the existing schema trigger. |
| Audit | `ADMIN_ACTION` (`RECALC_TRUST_METRICS`, job flag + count) + `ADMIN_ACCESS` (`jobs_trust_metrics`) | Matches the job-trigger precedent. |

## 3. Implementation

- **services.py** — `run_trust_metrics_job(user_id, roles, request_id)`:
  `SET LOCAL edutrust.internal_metric_update = on` inside one tx, single
  set-based upsert (CTEs: sessions / bookings / repeat-students / disputes /
  verified reviews per teacher), summary `{"teachers_updated": n}`.
- **views.py / urls.py** — `internal/jobs/recalc-trust-metrics` (`POST`,
  `@require_roles("OPS","ADMIN")`).
- **Frontend (admin dashboard):** "Jobs" card — third trigger
  "Recalculate trust metrics" with run summary; documents the write guard.
- No schema change (table + trigger already existed — 001); no new enum
  values; no change to the trust-profile read APIs.

## 4. Tests (new file `tests/test_trust_metrics_r16.py`, 4 tests)

| Test | Proves |
|---|---|
| `test_metrics_computed_from_sources` | completed session + verified 5★ review → row with `completed_sessions_count=1`, `attendance_rate=100.00`, `verified_rating=5.00`, `review_count=1`, `avg_response_seconds=NULL`, `calculated_at` set |
| `test_inactive_teacher_gets_zeroed_row_and_recalc_reflects_new_data` | brand-new teacher → zeroed row exists (0/NULL); a second recalc leaves it correctly zero (pure recalculation, no leakage) |
| `test_direct_write_blocked_and_worker_allows` | raw UPDATE without the flag → trigger exception ("derived; direct writes are blocked"); the worker run succeeds and overwrites the out-of-band value; the flag does not leak outside the worker transaction (second raw UPDATE still blocked) |
| `test_role_matrix_and_audit` | PARENT/TEACHER/SUPPORT 403; OPS + ADMIN 200 with `teachers_updated ≥ 1`; audit +1 and security +1 per run |

## 5. Verification

- Full backend suite: **344 passed** (599.45s) — 340 prior + 4 new, zero
  regressions.
- R16 file alone: 4/4 (8.61s).
- Frontend build: clean (type-check included); "Jobs" card shows all three
  triggers.
- One schema guardrail discovered + respected during development: the
  `dispute_rate` CHECK (0–100) — multi-dispute-per-session data can push the
  raw ratio above 100, so the worker caps with `LEAST(100.0, ...)` (recorded
  in §2).

## 6. Still open (R15 remaining jobs — separate slices)

- **Slot generation from availability rules** (job 3): blocked on R9
  availability rules (user-directed skip pending contracts).
- **Payout eligibility** (job 6): "Identify eligible payouts | Include refund
  exposure and disputes" — next candidate with sensible defaults.
- **Provider reconciliation** (job 7): refund/payout provider states
  (the payment side is partially covered by job 2's reconciliation half).
- **Cleanup** (job 8): "Expire idempotency keys / sessions per policy |
  Preserve audit/ledger history" — policy threshold partly unspecified.
- **Recurring execution** (scheduler/cron): R21 infrastructure.
- `avg_response_seconds` remains NULL until a response-time source is
  approved.
