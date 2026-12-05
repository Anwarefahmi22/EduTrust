# EduTrust — R15 Job 6: Payout Eligibility Job — Implementation Report v1.0

**Date:** 2026-08-24
**Branch:** `arena/01a03280-edutrust`
**Scope:** R15 background-jobs workstream, job 6 of 8 — the **payout
eligibility job** (Planning §11: "Payout eligibility job | Identify eligible
payouts | Include refund exposure and disputes"; Planning §10.5 payout
calculation; SM §12.2/12.3 payout state machine), exposed as the manual DEV
trigger `POST /api/v1/internal/jobs/payout-eligibility`.

---

## 1. What was approved (and therefore implemented)

- **Planning §11** job 6 of 8: identify eligible payouts; include refund
  exposure and disputes.
- **Planning §10.5:** `gross_teacher_payable − refund exposure from
  APPROVED/PROVIDER_PENDING/SUCCEEDED − other deductions = net_teacher_payable`
  ("Frontend must not calculate final payout").
- **SM §12.2/12.3 (existing):** session eligibility rules (COMPLETED session,
  session report, CONFIRMED payment, no OPEN/UNDER_REVIEW dispute on session
  or booking) + `PENDING → ELIGIBLE` authority = "PayoutService/OPS admin
  process" — the existing manual `create_and_process_payout` (OPS/ADMIN,
  explicit teacher + session_ids) already implements creation + mock
  execution; the DB trigger `validate_payout_item_eligibility` is the final
  guard on every payout item insert.

## 2. Recorded decisions (session instruction: most sensible defaults, noted here)

| Decision | Default chosen | Rationale |
|---|---|---|
| Trigger | `POST /api/v1/internal/jobs/payout-eligibility`, **OPS/ADMIN** manual | Same convention as jobs 1/2/5 (no scheduler in DEV; recurring execution is R21). |
| **Identification only** | The job creates ELIGIBLE payout drafts (`payouts` PENDING→ELIGIBLE + `payout_items` + **DRAFT** `TEACHER_PAYOUT` ledger + `PAYOUT_ELIGIBLE` event) — the creation half of the existing manual flow — but **never** PROCESSING/PAID. Mock provider execution stays a manual OPS/ADMIN act (`POST /admin/payouts/process`). | SM 12.3 keeps ELIGIBLE→PROCESSING a deliberate OPS/Admin act; the DRAFT ledger is only ever POSTED on a successful PAID (SM 12.5.3) — no funds move at identification time. |
| Eligibility | The exact SM §12.2 + Addendum 10.5 rules already enforced by `_payout_ineligibility_reasons` (reused, not re-implemented), **including the disputes check** (OPEN/UNDER_REVIEW on session or booking — the job's "include disputes" rule) + `net > 0`. | Single source of eligibility truth; the DB trigger remains the final guard on item inserts. |
| Net | Reuses `_calculate_session_net`: `gross = payment − platform commission; net = gross − PARTIAL refund exposure (teacher share) from APPROVED/PROVIDER_PENDING/SUCCEEDED` — Planning §10.5's "refund exposure" rule. | The approved calculation; the job spec names it explicitly. |
| Batch shape | One payout draft per teacher per run (all of that teacher's currently eligible sessions), deterministic lock order (teacher_id, session_id), session rows locked `FOR UPDATE` + service-level re-evaluation after lock + post-lock duplicate-item check (concurrent-run safety against the `payout_items.session_id` UNIQUE). | Mirrors the manual flow's locking; concurrent job/manual runs cannot double-claim a session. |
| Idempotency | A session referenced by a `payout_item` is never eligible again (payouts have **no cancel path** in the current schema, so items are permanent); a repeated run creates zero drafts unless new sessions became eligible (e.g. a dispute was resolved). | The item-existence check is the natural, schema-backed idempotency guard. |
| Audit | `ADMIN_ACTION` (`RUN_PAYOUT_ELIGIBILITY_JOB`, job flag + counters) + `ADMIN_ACCESS` (`jobs_payout_eligibility`) | Matches the job-trigger precedent. |

## 3. Implementation

- **services.py** — `run_payout_eligibility_job(user_id, roles, request_id)`:
  single tx; candidate scan (COMPLETED session, no payout item, report,
  CONFIRMED payment, no FULL refund, no open dispute) → per-session `FOR
  UPDATE` + re-evaluation + net check → per-teacher draft creation
  (PENDING→ELIGIBLE, DRAFT ledger, PAYOUT_ELIGIBLE) → summary
  `{"payouts_created", "payouts": [{payout_id, teacher_id, amount,
  item_count}], "sessions_identified", "skipped": {reason: n}}`.
- **views.py / urls.py** — `internal/jobs/payout-eligibility` (`POST`,
  `@require_roles("OPS","ADMIN")`).
- **Frontend (admin dashboard):** "Jobs" card — fourth trigger
  "Identify eligible payouts" with run summary; documents identification-only
  semantics + the manual execution endpoint.
- No schema change; no new enum values; no change to the manual payout flow,
  the eligibility trigger, or the refund flows.

## 4. Tests (new file `tests/test_jobs_payout_eligibility_r15.py`, 5 tests)

| Test | Proves |
|---|---|
| `test_job_creates_eligible_drafts_with_net_and_ledger` | two teachers with completed sessions + reports → ELIGIBLE drafts (eligible_at set, paid_at NULL — identification only), amount = expected net (price − 15% commission), item per session, DRAFT balanced TEACHER_PAYOUT ledger, PAYOUT_ELIGIBLE events |
| `test_open_dispute_blocks_until_resolved` | parent opens a SESSION_QUALITY dispute via the API → job run creates nothing for that session/teacher; dispute RESOLVED → next run creates the draft (**the "include disputes" rule** end-to-end) |
| `test_refund_exposure_reduces_net_and_zero_net_is_skipped` | PARTIAL APPROVED refund (teacher share 400) → draft amount = net − 400 (**the "refund exposure" rule**); exposure ≥ gross → `NET_PAYABLE_ZERO` skip, no draft, no item |
| `test_idempotent_rerun` | 2nd run creates no new draft for a teacher whose only session now has a payout item |
| `test_role_matrix_and_audit` | PARENT/TEACHER/SUPPORT 403; OPS + ADMIN 200; audit +1 and security +1 per run |

## 5. Verification

- Full backend suite: **349 passed** (621.52s) — 344 prior + 5 new, zero
  regressions (refund/payout/dispute paths re-verified in the run).
- Job file alone: 5/5 (13.66s). Note: the shared DEV test cluster carries a
  backlog of eligible sessions from earlier rounds, so assertions are
  per-fixture (the job scans the whole cluster by design — "identify
  eligible payouts").
- Frontend build: clean (type-check included); "Jobs" card shows all four
  triggers.

## 6. Still open (R15 remaining jobs — separate slices)

- **Slot generation from availability rules** (job 3): blocked on R9
  availability rules (user-directed skip pending contracts).
- **Provider reconciliation** (job 7): "Reconcile payment/refund/payout
  provider states | Must be auditable" — the payment side is partially
  covered by job 2's reconciliation half; refund/payout provider states
  remain (mock provider events for refunds already exist via VS8).
- **Cleanup** (job 8): "Expire idempotency keys / sessions per policy |
  Preserve audit/ledger history" — the policy threshold is partly
  unspecified (sensible default: expire completed idempotency records per
  their existing retention; auth sessions per their expiry).
- **Recurring execution** (scheduler/cron): R21 infrastructure.
