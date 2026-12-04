# EduTrust R9H — Refund Lock-Order Hardening — Implementation Report v1.0

**Round:** R9H refund lock-order deadlock fix (known flaky race, R9 report §6).
**Branch:** `arena/01a03280-edutrust` (main untouched, no merge).
**Baseline:** `f421d3f` (R5CS) — 454 passing tests.
**Result:** 456 passing (+2 race-regression tests in `tests/test_refund_concurrency.py`). Full suite clean with zero flakes.

---

## 1. The defect (documented since the R9 round)

The VS8 plan (§10 concurrency) mandates a **global lock order `payment → refund`** (with booking third — the R2 dispute chain is `dispute → payment → refund → booking`). Every refund path honored it **except** `process_mock_refund_result` (mock provider refund outcome):

| Path | Lock order (before) | Order (after) |
|---|---|---|
| `create_refund` | payment → booking | unchanged ✓ |
| `approve_refund` | payment → refund | unchanged ✓ |
| `_refund_close_simple` (reject/cancel) | payment → refund | unchanged ✓ |
| `reconcile_refund` | payment → refund | unchanged ✓ |
| **`process_mock_refund_result`** | **refund → payment** ✗ | **payment → refund** ✓ |

Race: `process_mock_refund_result` held the refund row and waited for the payment row while `reconcile_refund` held the payment row and waited for the refund row — a classic AB-BA deadlock. PostgreSQL kills one backend (`deadlock_detected` → 500 `DATABASE_ERROR`), which is exactly how the flaky `test_concurrent_mock_success_and_reconcile_first_writer_wins` failed in the R9 round (documented as "random one-test flakes" until the shared-DB noise explained the trigger surface).

## 2. Fix (one function)

`process_mock_refund_result` now follows the established pattern of `approve_refund`/`reconcile_refund`:

1. provider-event identity lock (unchanged — always first, same as `process_mock_provider_event`),
2. **plain-read** the refund's `payment_id`,
3. **`_refund_payment_for_update(payment_id)`** — payment row first,
4. `_refund_row_for_update(refund_id)` — refund row second.

The later duplicate payment re-lock was removed (the row is already held). No behavior change: state preconditions, event identity conflict handling, first-writer-wins, ledger posting, and the FAILED path are untouched. The lock chain is now structurally acyclic: `payment_provider_events → payments → refunds → bookings` everywhere.

## 3. Verification

1. **`tests/test_refund_concurrency.py` — 6/6** including the two new regression tests:
   - `test_mock_result_vs_reconcile_consistent_lock_order_no_deadlock` — **3 rounds** of barrier-raced mock-success vs reconcile on fresh refunds; every round must produce exactly `[200, 409]` with the loser at `REFUND_INVALID_STATE` (never a database error/deadlock), final state `SUCCEEDED`, ledger POSTED and balanced.
   - `test_mock_failure_vs_reconcile_consistent_lock_order_no_deadlock` — same race over the FAILED outcome path.
2. **Full suite: 456 passed** (953s, live servers stopped per the R9 shared-DB rule) — **zero flakes**, including the formerly flaky `test_concurrent_mock_success_and_reconcile_first_writer_wins`.
3. Lock inventory audited: the only raw `FOR UPDATE` on payments/refunds are the two shared helpers (`_refund_payment_for_update`, `_refund_row_for_update`); all six call sites now acquire payment before refund.

## 4. Notes

- The R9-era note ("reconcile locks refund→payment") described the pair from the mock path's perspective; the code survey shows `reconcile_refund` was already payment-first — `process_mock_refund_result` was the sole violator. Both directions of the pair are now consistent regardless.
- Concurrency tests exercise real threads against the shared `edutrust_dev` DB (the VS8 convention in this file); the race window is widened deliberately (3 rounds) to make regressions loud rather than flaky.
