# EduTrust — R4 Booking Cancellation Implementation Report v1.0

**Date:** 2026-08-24
**Branch:** `arena/01a03280-edutrust`
**Scope:** R4 cancellation flow — backend + UI (roadmap row R4: "API §11.6;
SM §6.3 side flows; booking cross-map ('may create refund eligibility or
dispute')"). R5 reschedule is a separate round.

---

## 1. Endpoint

`POST /api/v1/bookings/<uuid:booking_id>/cancel` — PARENT / TEACHER / OPS /
ADMIN. Headers: `Idempotency-Key` (required — same `_idempotency_begin`
convention as hold/pay; `booking_cancel` scope; idempotent replay returns
the original response). Body:

```json
{ "reason": "Parent unavailable", "requested_refund": true }
```

Response `200`:

```json
{ "data": {
    "booking": { "id", "status": "CANCELLED", "cancellation_reason",
                 "cancelled_by_user_id", "cancelled_at", ... },
    "session_cancelled_id": "…|null", "refund_id": "…|null",
    "slot_released": true } }
```

## 2. Recorded decisions (sensible defaults, per session instruction)

| # | Decision | Basis / default chosen |
|---|---|---|
| D1 | `reason` required, ≥3 chars, for every actor incl. OPS/ADMIN | Contract stores reason + actor; OPS override needs one too |
| D2 | Cancellable states: HELD, PAYMENT_PENDING, BOOKED | SM §6.3 source states. Others → `422 INVALID_STATE_TRANSITION` (contract: "Cannot cancel COMPLETED booking") |
| D3 | Deadline = `scheduled_start`: PARENT/TEACHER before it, OPS/ADMIN always | No cancellation deadline exists in any policy artifact (Product Ops Policy Decisions silent) → `409 CANCELLATION_DEADLINE_PASSED` for late parents/teachers |
| D4 | Linked SCHEDULED/STARTED session → CANCELLED (same tx) | SM §6.3 session side ("Lock booking + session"). Resolved outcomes (COMPLETED / NO_SHOW_*) → `409 SESSION_NOT_CANCELLABLE` for everyone — disputes/refunds are the remedy |
| D5 | Slot released to AVAILABLE (held_* cleared) | Same as hold-expiry job; `ux_one_active_booking_per_slot` is the slot authority |
| D6 | `requested_refund: true` + a CONFIRMED payment → FULL refund row in `REQUESTED` (`reason_code BOOKING_CANCELLED`, `requested_by` = actor) | Contract "may create refund eligibility"; amounts/approval stay in the VS8 OPS refund flow. Existing active refund on the payment → no second row (id returned) |
| D7 | Pending/failed payments on the cancelled booking untouched | Payment-timeout job owns that lifecycle |
| D8 | Events: `BOOKING_CANCELLED` (actor, role, reason, previous_status, session_cancelled_id, refund_id) + `REFUND_REQUESTED` when a refund row is created | Contract "Event Ledger required". Event enum has no SESSION_CANCELLED → session cancel lives in the booking event metadata |
| D9 | Notifications: parent + teacher "Booking cancelled" (IN_APP) | Architecture 20.2 event; sensible-default extension convention. `_IN_APP_COPY` updated (the "until R4" note is now resolved) |
| D10 | Teacher cancellation metrics out of scope | Contract mentions "affects cancellation metrics" but no formula exists (R16 trust metrics define none); facts queryable from event_ledger + bookings |

## 3. Files

- `backend/edutrust_api/services.py` — `cancel_booking()` (booking `FOR
  UPDATE`, session lock, slot release, refund insert, events,
  notifications), `_IN_APP_COPY` + comment updates.
- `backend/edutrust_api/views.py` — `bookings_cancel`.
- `backend/edutrust_api/urls.py` — `bookings/<uuid:booking_id>/cancel`.
- `tests/test_booking_cancel_r4.py` — 14 tests (see §4).
- Frontend: parent booking-detail cancel panel (reason + "request refund
  review" checkbox + policy copy), teacher bookings-table cancel per row,
  admin bookings-monitor cancel link (OPS override), each with
  idempotency-keyed `POST`.

## 4. Tests (14, all passing)

held-cancel releases slot + events + dual notifications · booked-cancel
with refund request (session cancelled, REQUESTED FULL refund,
REFUND_REQUESTED, refund_summary) · booked-cancel without request (no
refund row) · requested_refund without confirmed payment (no refund row) ·
completed session → 422 INVALID_STATE_TRANSITION (completion moves booking
COMPLETED) · resolved NO_SHOW session → 409 SESSION_NOT_CANCELLABLE ·
foreign parent → 403 · teacher cancels own booking · OPS cancels any ·
past-due booking: parent 409 CANCELLATION_DEADLINE_PASSED, OPS override 200
· double cancel → 422 · reason/Idempotency-Key required (400) ·
PAYMENT_PENDING cancel leaves payment PENDING + releases slot · idempotent
replay (one BOOKING_CANCELLED event).

Test notes: the bookings→slots composite FK (`ON DELETE RESTRICT`, no
update cascade) forbids moving booking times in place — the deadline test
seeds a past `availability_slots` row and holds it through the public API.

## 5. Verification

- R4 module: 14/14 (17.45s). Full backend suite: **380 passed in 682.35s
  (0:11:22)** (366 + 14 exactly).
- `npm run build` clean; cancel UI verified in the served standalone chunks.
- Live smoke (`/tmp/r4smoke.py`, **R4_SMOKE=PASS**): HELD cancel releases
  slot; double-cancel 422; paid cancel → session CANCELLED + refund
  REQUESTED + booking refund_summary `REQUESTED`.

## 6. Out of scope / follow-ups

- R5 reschedule (API §11.7 — preferred model: cancel + linked new booking).
- Cancellation metric roll-ups (D10).
- Refund amounts/policy automation (VS8 OPS approval flow owns this).
