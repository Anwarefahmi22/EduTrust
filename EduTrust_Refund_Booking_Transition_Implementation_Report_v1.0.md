# EduTrust — Refund → Booking Transition Implementation Report v1.0

**Authority:** Owner decision (2026-08): "a FULL refund releases the booking and the
slot. When a refund fully SUCCEEDs, transition the booking to REFUNDED and release its
slot (via the existing trg_bookings_sync_slot_status path). A partial refund does NOT
transition the booking. Apply for both pre-session and post-session full refunds **unless
the approved state machine says otherwise** — if it distinguishes, report that distinction."
**Status:** IMPLEMENTED (with the approved state-machine distinction reported below)
**Scope:** additive behavior in the two refund-success paths + 8 new tests + E2E updates.
No schema change, no new enum/event values, no protected-file changes.

---

## 1. Approved state-machine check (per owner instruction)

The approved sources **distinguish** pre-session from post-session full refunds:

- **State Machines v1.0 §14.5 (Full refund behavior):**
  `payment.status = REFUNDED` / `booking.status = REFUNDED when full financial reversal
  applies`. "Session remains factual" — no-show → `NO_SHOW_TEACHER`; completed sessions
  "may remain COMPLETED … but must not be deleted."
- **Addendum v1.1 §5.4 (When `booking.status = REFUNDED` is allowed):**
  used **only** when a full financial reversal closes an **unfulfilled** booking flow
  (e.g. "booking cancelled and fully refunded **before session fulfillment**").
  "If a session factually occurred and was completed, then a later refund should
  generally **not** overwrite the factual booking completion."
- **Addendum v1.1 §5.5 (Updated forbidden booking transitions):**
  `COMPLETED → REFUNDED` **when session factually occurred** — FORBIDDEN ("booking
  remains factual").
- **Addendum v1.1 §5.3:** partial refund → booking keeps `COMPLETED`/`BOOKED`,
  payment `PARTIALLY_REFUNDED`.
- **v1.0 §6.5:** `REFUNDED → BOOKED` forbidden (financially closed — terminal).

**Reported distinction (not invented):** post-session full refunds (session factually
occurred — `STARTED` or `COMPLETED`) do **not** transition the booking; the payment
carries `REFUNDED` and the booking keeps its factual state. Pre-session full refunds
(unfulfilled flow: booking `BOOKED`, session `SCHEDULED`/`NO_SHOW_*` or absent) **do**
transition. This matches both the owner's intent ("releases the booking" = unfulfilled
booking flow) and the approved Addendum, which the owner's instruction explicitly
subordinates the blanket rule to.

## 2. Implementation (services.py, additive)

New helper `_apply_full_refund_booking_transition(booking_id, new_payment_status,
refund_id, user_id, actor_role, request_id)`, called from **both** refund-success paths
(provider parity):

1. `process_mock_refund_result` — mock provider `succeeded` branch (after the payment is
   updated to its post-success status);
2. `reconcile_refund` — manual reconciliation `SUCCEEDED` branch.

Rules (state-guarded, idempotent — a replay can never re-transition):

| Condition | Outcome |
|---|---|
| payment → `REFUNDED` (full) + booking `BOOKED` + session not `STARTED`/`COMPLETED` | booking → `REFUNDED`; slot released by the **existing** `trg_bookings_sync_slot_status` trigger (no manual slot write) |
| session factually occurred (`STARTED`/`COMPLETED`) | no transition (Addendum §5.5) |
| payment → `PARTIALLY_REFUNDED` | no transition (Addendum §5.3) |
| booking not `BOOKED` (`HELD`/`PAYMENT_PENDING`/`EXPIRED`/`CANCELLED`/`REFUNDED`) | no transition |
| booking row locked `FOR UPDATE` (consistent with existing refund lock ordering: payment → booking) | — |

Audit: one existing-enum event per transition — `ADMIN_ACTION` (entity `booking`) with
`metadata.action = "BOOKING_REFUNDED_ON_FULL_REFUND"` (+ refund_id, session_status). No
new event enum values (the `event_type` enum has no booking-refund value and migrations
are protected).

## 3. Tests (new file `tests/test_refund_booking_transition.py`, 8 tests — all PASS)

1. full refund (mock provider), pre-session `SCHEDULED` → booking `REFUNDED`, slot
   `AVAILABLE` (held_by cleared), session remains factual, audit event exactly once
2. full refund, post-session `COMPLETED` → booking stays `COMPLETED`, payment
   `REFUNDED`, **no** audit event (Addendum §5.5)
3. partial refund, pre-session → payment `PARTIALLY_REFUNDED`, booking stays `BOOKED`,
   slot stays `BOOKED`
4. full refund after `NO_SHOW_STUDENT` (session not factually occurred) → booking
   `REFUNDED` (v1.0 interaction table)
5. manual reconciliation `SUCCEEDED` → same transition (path parity)
6. dispute → `FULL_REFUND` resolution → approve → provider success (the owner's exact
   scenario) → booking `REFUNDED`, dispute `RESOLVED`
7. late payment after hold expiry → its refund SUCCEEDED leaves the booking `EXPIRED`
   (slot already released; no transition)
8. replayed provider success (duplicate event id) → idempotent, no double audit event

## 4. E2E updates (`tests/e2e_product_flow.py`)

- **P7:** the former INFO line (open item) is now a hard check — full refund of the
  pre-session booking B → booking `REFUNDED` + slot `AVAILABLE`; session B remains
  `SCHEDULED` (factual).
- **P7b (new):** third booking (control teacher, price 1800.00) → OPS partial refund
  500.00 → approve → provider success → payment `PARTIALLY_REFUNDED`, booking stays
  `BOOKED`, slot stays `BOOKED`.

## 5. Verification

```text
New tests:            8/8 PASS (isolated fresh cluster)
Full regression:      see companion run — 295 pytest (287 baseline + 8 new), 0 failed
Product-flow E2E:     67/67 checks (61 prior + 6 new P7/P7b assertions)
```

## 6. Follow-up observations (NOT implemented — owner decision territory)

- **Post-session full refund** leaves the booking `COMPLETED` and its slot `BOOKED`
  (approved behavior per Addendum §5.5). If the owner later wants the slot released in
  that case too, it would be a new decision (session-factual-state preservation vs slot
  re-usability) — currently the Addendum's position stands.
- **Pre-session refunded booking:** the `SCHEDULED` session row remains (factual, per
  §14.5 "session remains factual"); nothing in the approved sources cancels it.
- The refund API responses do not include `booking_status` (unchanged contract);
  consumers can read the booking via `GET /bookings/:id` (its `refund_summary` already
  surfaces refund activity).
