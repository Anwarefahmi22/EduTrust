# EduTrust — R11 Ledger Administration (Reads-Only): Implementation Report v1.0

**Authority:** VS10 Discovery/Governance Plan v1.0, candidate B: "R11 Ledger
admin — reads-only sub-scope viable (reads: 1 — approve the 'suggested' list)".
Owner instruction (2026-08, session): "For R11, approve the proposed endpoint
list yourself using the most sensible list, implement it, and note what you
approved."

## 1. What was approved (the decision, recorded)

From API Architecture v1.0 §14.5 'Suggested endpoints' (the three-row
suggested list):

| Endpoint | Role | Decision | Rationale |
|---|---|---|---|
| `GET /api/v1/admin/ledger/transactions` | OPS/ADMIN | **APPROVED — implemented** | read-only search, no side effects |
| `GET /api/v1/admin/ledger/transactions/:id` | OPS/ADMIN | **APPROVED — implemented** | read-only detail + entries, no side effects |
| `POST /api/v1/admin/ledger/reversals` | ADMIN | **NOT approved — NOT implemented** | financial mutation; reversal semantics unspecified (which statuses are reversible — DRAFT/POSTED/VOIDED; period locking; dedicated event; manual-journal authorization). Remains blocked on those owner decisions. |

§14.5 "All admin ledger access/actions are audited" is honored: **both reads
are audited** (ADMIN_ACTION + ADMIN_ACCESS security event, severity 2 — same
convention as the R13/R12 admin reads).

## 2. Implementation (additive, read-only)

- **List**: filters `transaction_type` (PARENT_PAYMENT/PLATFORM_COMMISSION/
  TEACHER_PAYOUT/REFUND/ADJUSTMENT), `status` (DRAFT/POSTED/VOIDED),
  `booking_id`, `payment_id`, `payout_id`, `from`/`to` (created_at); keyset
  pagination (limit default 20 max 100, cursor → next_cursor/has_more);
  rows include `entry_count`.
- **Detail**: `transaction` (id/type/status/booking/payment/payout ids,
  reference, created_at) + ordered `entries` (account_type, direction,
  amount, currency, memo). Unknown id → 404 `RESOURCE_NOT_FOUND`.
- No writes of any kind (no ledger rows, no status changes), no schema
  change, no new enum values, no protected-file changes, no existing
  endpoint changes.

## 3. Tests (new file `tests/test_ledger_admin_r11.py`, 5 tests — all PASS)

1. list role matrix: PARENT/TEACHER/SUPPORT → 403 FORBIDDEN; OPS/ADMIN → 200
2. detail role matrix (same) + unknown id → 404
3. list: contents (PARENT_PAYMENT tx with 3 entries, refund DRAFT vs POSTED),
   filters (payment_id/type/status/from/to), pagination (limit+cursor,
   has_more), invalid limit fallback, audit count per read
4. detail: POSTED refund transaction — double-entry balance (debits ==
   credits), provider-clearing credit present, audit exactly one per read
5. detail: TEACHER_PAYOUT transaction (paid mock payout) — entries present

## 4. Verification

```text
New tests:            5/5 PASS (isolated fresh cluster)
Full regression:      see companion run — 312 pytest (307 baseline + 5 new)
```

E2E suites unaffected (no behavior change to existing endpoints).

## 5. Still blocked (R11 remainder — unchanged)

`POST /admin/ledger/reversals` remains blocked on owner decisions: reversible
statuses, period locking, reversal event type, manual-journal authorization,
and the financial-workflow approval (VS10 plan: "reversal: 3+ incl. financial
gate").
