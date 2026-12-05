# EduTrust — R13 Admin Monitoring Completion: Implementation Report v1.0

**Authority:** VS10 Discovery/Governance Plan v1.0, candidate F3 / §U ranking:
"R13 Admin monitoring completion — API §21.3 (`GET /admin/bookings`), §21.5 (redacted
`GET /admin/payments/:id`) … Unknowns: 0, Required decisions: 0 — Viable small fill-in."
API Architecture v1.0 §21.2 (Booking/payment monitoring) is the surviving contract
source: roles and redaction rule as quoted there.
**Status:** IMPLEMENTED — 2 read endpoints, additive, no side effects.
**Scope:** `GET /api/v1/admin/bookings` (SUPPORT/OPS/ADMIN) +
`GET /api/v1/admin/payments/:id` (OPS/ADMIN, redacted by default).
No schema change, no new enum/event values, no dependencies, no protected-file changes.

---

## 1. Why R13 was taken (sequencing fact)

Post-R7 roadmap order: R4 (THIRD) → then R8/R9 or R13. R4 remains **NOT_READY**:
owner blockers D1 (cancellation-deadline policy), D3 (teacher policy), D10
(error-convention conflict) are still open (D2 "refund trigger" was resolved by the
2026-08 owner decision and implemented — see
`EduTrust_Refund_Booking_Transition_Implementation_Report_v1.0.md`). R8/R9 still
carries 1–2 plan-time contract locks needing owner approval. R13 is the only
roadmap candidate with **0 unknowns and 0 required decisions** → taken per the
standing instruction to move to the next unblocked slice.

## 2. Endpoints

### GET /api/v1/admin/bookings — SUPPORT/OPS/ADMIN (Architecture 21.2: 'Monitor bookings')

- Filters: `status`, `parent_id`, `teacher_id`, `student_id`, `from`/`to` (created_at).
- Keyset pagination (created_at DESC): `limit` (default 20, max 100, invalid → default),
  `cursor` → `pagination.next_cursor` / `has_more` — identical convention to the
  VS4 `GET /admin/disputes` list.
- Row: booking id/number/status/mode, scheduled window, price/currency,
  hold_expires_at, cancellation fields; parent full name (`users.full_name` via
  `parent_profiles.user_id` — parent_profiles has no name column), student display
  name, teacher public name, subject/level (code + `COALESCE(name_en,name_ar)` /
  `COALESCE(name_fr,name_ar)`, matching search conventions); latest payment
  (id/status/amount, LEFT JOIN — NULL for HELD); session (id/status, LEFT JOIN).
- PII boundary: only names already used by the dispute-list convention — no contact
  fields.
- Audit: `ADMIN_ACTION` (entity `bookings`, `action=READ_ADMIN_BOOKINGS`) +
  `ADMIN_ACCESS` security event (severity 2) — VS4 list-read precedent.

### GET /api/v1/admin/payments/:id — OPS/ADMIN (Architecture 21.2: 'Payment detail, redacted by default')

- 404 `RESOURCE_NOT_FOUND` for unknown ids.
- `payment`: id, booking_id, parent_id, provider, provider_transaction_id,
  idempotency_key, amount, currency, provider_fee_amount, status, timestamps.
- **Redaction (role matrix: even OPS/ADMIN = 'Limited/redacted', audited):**
  `payments.raw_provider_payload` and every
  `payment_provider_events.normalized_payload` are NEVER returned; presence is
  exposed as `raw_provider_payload_present` / `normalized_payload_present` booleans
  only.
- `booking` summary (number/status/names/subject/level), `refunds` summary
  (id/type/status/amounts/currency/provider_refund_id/dispute_id/reason_code/
  timestamps), `provider_events` summary (event ids, types, status, amount,
  occurred/received/processed, attempts).
- Audit: `ADMIN_ACTION` (entity `payment`, `action=READ_PAYMENT_DETAIL`) +
  `ADMIN_ACCESS` security event (severity 2, entity_id set).

## 3. Deliberate scope notes (reported, not decided)

- The Architecture §21.2 table also lists `GET /admin/payments` (list, OPS/ADMIN).
  A list endpoint already exists (`GET /api/v1/admin/payments`, implemented
  ADMIN-only in an earlier slice — a role-scope deviation from the table that
  predates this slice and is **not changed here**). The plan's R13 scope is the two
  missing reads, which is what this slice implements.
- No `?include_raw=...` escape hatch: the approved contract provides no raw-payload
  viewer; adding one would be an unapproved contract extension.

## 4. Tests (new file `tests/test_admin_monitoring_r13.py`, 7 tests — all PASS)

1. `GET /admin/bookings` role matrix: PARENT/TEACHER → 403 FORBIDDEN;
   SUPPORT/OPS/ADMIN → 200 with `data`+`pagination`
2. `GET /admin/payments/:id` role matrix: PARENT/TEACHER/SUPPORT → 403;
   OPS/ADMIN → 200
3. bookings list: 3 states for one parent (HELD/BOOKED/COMPLETED) — row contents
   (names, latest payment, session status, hold_expires_at), status + student +
   from/to filters, exactly-one audit + security event per read
4. bookings list pagination: limit 2 of 3 → has_more + next_cursor; page 2 → 1 item,
   has_more false; invalid limit falls back to default (no 500)
5. payment detail: field completeness, `raw_provider_payload_present=true` while the
   payload content (marker string) does NOT appear anywhere in the response,
   provider event redacted, exactly-one audit + security event
6. payment detail: unknown id → 404 RESOURCE_NOT_FOUND
7. payment detail: after a full refund reaches PROVIDER_PENDING, `refunds` summary
   shows the refund (FULL, amount = payment amount)

## 5. Verification

```text
New tests:            7/7 PASS (isolated fresh cluster)
Full regression:      see companion run — 302 pytest (295 baseline + 7 new), 0 failed
```

E2E suites are unaffected (no behavior change to existing endpoints; the two new
reads are not part of the product-flow E2E journeys).

## 6. Remaining roadmap state (after this slice)

- **R4 Booking cancellation — still blocked** (owner): D1 deadline policy,
  D3 teacher policy, D10 error-convention conflict. (D2 resolved 2026-08.)
- **R8/R9 completion** — READY but needs 1–2 plan-time contract locks approved.
- **R12 notifications (in-app core)** — viable after/without channel policy.
- **R11 ledger reads-only sub-scope** — viable ("suggested" list approval needed).
