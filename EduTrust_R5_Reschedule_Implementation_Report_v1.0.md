# EduTrust — R5 Booking Reschedule Implementation Report v1.0

**Date:** 2026-08-24
**Branch:** `arena/01a03280-edutrust`
**Scope:** R5 reschedule (API §11.7) — backend + UI. Model chosen (session
instruction + §11.7 option 1, "preferred for auditability"): **cancel the
old booking + create a new linked booking**. Not a silent slot mutation.

---

## 1. Endpoint

`POST /api/v1/bookings/<uuid:booking_id>/reschedule` — PARENT / TEACHER /
OPS / ADMIN. Headers: `Idempotency-Key` (required, `booking_reschedule`
scope, idempotent replay returns the original response). Body:

```json
{ "new_availability_slot_id": "slot_456",
  "reason": "Parent requested new time",
  "requested_refund": true }
```

Response `200`:

```json
{ "data": {
    "booking": { "id", "status": "HELD", "scheduled_start", ... },
    "rescheduled_from_booking_id": "…",
    "session_cancelled_id": "…|null", "refund_id": "…|null" } }
```

## 2. Recorded decisions (sensible defaults, per session instruction)

| # | Decision | Basis / default chosen |
|---|---|---|
| D1 | Controlled operation = cancel (R4 semantics) + new HELD booking, linked in **event metadata** | §11.7 option 1; "linked in metadata" is the contract's own linkage mechanism (migrations are frozen — no new columns) |
| D2 | Actors: PARENT/TEACHER (own), OPS/ADMIN (any) | §11.1 summary lists PARENT/TEACHER/OPS; **ADMIN included** for parity with §11.6 cancel — hold is PARENT-only, so without ADMIN an operator could not complete a reschedule through the API |
| D3 | New slot: **same teacher**, different slot, future start, AVAILABLE | Reschedule is a time change, not a rebooking with someone else; same checks as hold |
| D4 | **Price preserved** from the old booking | Reschedule changes the time, not the agreed price |
| D5 | Old-booking semantics are exactly R4's: states HELD/PAYMENT_PENDING/BOOKED (else 422); parent/teacher deadline = `scheduled_start` (else 409); SCHEDULED/STARTED session cancelled in-tx, resolved outcomes refuse (409); old slot released | The old booking IS cancelled; reuse the shipped R4 policy |
| D6 | `requested_refund` **defaults TRUE** | A paid reschedule should not silently strand the old payment; same refund-eligibility helper as R4 (FULL `REQUESTED`, `reason_code RESCHEDULED`), approval stays in VS8. Opt out with `requested_refund: false` |
| D7 | Money model: refund eligibility on the old payment + normal initiate flow on the new booking | A payment "transfer" does not exist in the schema (payments are booking-bound); refund eligibility is the contract's stated money consequence ("may create refund eligibility") |
| D8 | Events (SM §11.1: reschedule → "`BOOKING_CANCELLED` + new booking events"): BOOKING_CANCELLED (old, metadata `rescheduled_to_booking_id`) + BOOKING_CREATED/BOOKING_HELD (new, metadata `rescheduled_from_booking_id`) | `event_type` enum has no BOOKING_RESCHEDULED and no migration is added |
| D9 | Notifications: parent + teacher "Booking rescheduled" (event_type NULL) | Architecture 20.2-style sensible-default copy |
| D10 | Reason ≥3 chars, required | Same as R4 |

## 3. Files

- `backend/edutrust_api/services.py` — extracted
  `_create_cancellation_refund()` (shared by R4 + R5; reason_code is a
  parameter), added `reschedule_booking()`, `_IN_APP_COPY["BOOKING_RESCHEDULED"]`.
- `backend/edutrust_api/views.py` — `bookings_reschedule`.
- `backend/edutrust_api/urls.py` — `bookings/<uuid:booking_id>/reschedule`.
- `tests/test_booking_reschedule_r5.py` — 10 tests (§4).
- Frontend: parent booking-detail **reschedule panel** (load teacher's
  available slots → pick new slot + reason), teacher bookings-table
  reschedule per row, admin bookings-monitor reschedule link (OPS override).

## 4. Tests (10, all passing)

held reschedule links both ways + price preserved + old slot released +
"Booking rescheduled" notifications · paid reschedule: refund `REQUESTED`
(`reason_code RESCHEDULED`), session cancelled, **replacement runs the
normal payment flow to BOOKED + new session** · `requested_refund: false`
opt-out (no refund row) · foreign-teacher slot → `400 SLOT_TEACHER_MISMATCH`
· same slot → `400 RESCHEDULE_SAME_SLOT` / past slot → `400 SLOT_IN_PAST` /
taken or missing slot → `409 BOOKING_SLOT_UNAVAILABLE` · foreign parent 403
· teacher own + OPS any · completed → 422, resolved no-show → 409 ·
deadline: parent 409 after start, OPS override 200 (past-slot seed — the
bookings→slots composite FK forbids moving times in place) · idempotent
replay (single BOOKING_CANCELLED) + reason/slot/key validation 400s.

## 5. Verification

- R5 module: 10/10 (17.33s, first run). R4 module re-run after the
  helper refactor: 14/14. Full backend suite: **390 passed in 677.74s
  (0:11:17)** (380 + 10 exactly).
- `npm run build` clean; reschedule UI verified in the served standalone
  chunks.
- Live smoke (`/tmp/r5smoke.py`, **R5_SMOKE=PASS**, self-contained teacher
  with 4 slots): held reschedule old→new + same-slot 400; paid reschedule →
  refund REQUESTED + session cancelled + replacement re-paid → BOOKED with
  new session.

## 6. Out of scope / follow-ups

- In-place slot mutation (§11.7 option 2) — deliberately not built; option 1
  is uniform and auditable.
- Slot swap matrix for the UI beyond "load teacher's available slots"
  (teacher page/admin use slot-id prompts in the DEV shell).
- Cancellation/reschedule metrics (R4 D10 note applies).
