# EduTrust — R12 Extension: Remaining In-App Notification Events: Implementation Report v1.0

**Authority:** VS10 plan candidate F2 (in-app core) + owner instruction
(2026-08, session): "For the R12 extension, choose sensible default
recipients and copy yourself, implement it, and note what you chose."
Base contract: API Architecture v1.0 §20 (events list §20.2, model §20.1,
endpoints §20.4).
**Status:** IMPLEMENTED — the six §20.2 events that have an implemented
trigger.

## 1. Chosen recipients + copy (the decisions, recorded)

| Trigger (implemented path) | Event | Recipient(s) | Copy (title = body) | Rationale |
|---|---|---|---|---|
| normal payment confirmation (booking → BOOKED) | PAYMENT_CONFIRMED | parent | "Booking confirmed" | the booking is the business fact; §20.2's "booking confirmed" + "payment confirmed" collapse to ONE parent notification (no double-notify) |
| normal payment confirmation | PAYMENT_CONFIRMED | teacher | "New booking" | teacher must see incoming bookings (same event, recipient-specific copy) |
| payment failed (mock) | PAYMENT_FAILED | parent | "Payment failed" | the parent initiated the payment |
| session completed | SESSION_COMPLETED | parent + teacher | "Session completed" | both parties of the session |
| session report created | REPORT_CREATED | parent | "Session report available" | the teacher wrote it; the parent consumes it |
| dispute opened | DISPUTE_OPENED | every OPS/ADMIN user | "New dispute opened" | disputes need triage and may be unassigned at open (same pattern as payout failure) |
| dispute resolved | DISPUTE_RESOLVED | the dispute opener | "Dispute resolved" | the "dispute update" for the affected user |

All rows: channel `IN_APP`, status `PENDING` (schema default), `event_type`
stored (all six are event_type ENUM members), created in the same
transaction as the business event (Architecture 20.4).

### Deliberately NOT covered (no implemented trigger — reported)

- **booking cancelled** — no cancellation endpoint exists (R4 blocked on
  D1/D3/D10). Will attach when R4 lands.
- **session approaching** — time-based; requires the scheduled-job worker
  (R15/R16). No invented job was created.
- **review requested** — no review-request action exists in the approved
  flow (reviews are created after completed sessions).
- **late-payment confirmation** (booking EXPIRED + auto-refund) — no
  notification; edge-case copy is a separate decision. The refund lifecycle
  is visible in payment/booking reads.

## 2. Implementation

Additive only: copy-table entries, a `copy` override on `_notify_in_app`,
six recipient helpers (`_payment_recipients`, `_notify_payment_confirmed`,
`_notify_payment_failed`, `_notify_session_completed`, `_notify_report_created`,
`_notify_ops_admin_all`, `_notify_dispute_resolved`), and six call sites
inside the existing business transactions (payment confirm/fail, session
complete, report create, dispute open, dispute resolve). No endpoints
changed (the list/read endpoints from the R12 in-app core serve the new
rows unchanged), no schema change, no new enum values.

## 3. Tests (new file `tests/test_notifications_r12_extension.py`, 5 tests — all PASS)

1. payment confirm → parent "Booking confirmed" (PAYMENT_CONFIRMED, entity
   booking) + teacher "New booking"; visible in the parent's own list
2. payment failed → parent "Payment failed"; teacher NOT notified
3. session completed → parent + teacher "Session completed"
4. report created → parent "Session report available"; teacher NOT notified
5. dispute opened → exactly one "New dispute opened" per OPS/ADMIN user
   (opener NOT notified — staff triage); dispute resolved (NO_ACTION) →
   opener "Dispute resolved"

## 4. UI completion (approved screens P-27 / T-44)

The approved High-Fidelity UI Design specifies **P-27 — Notifications**
(parent: unread/read list, notification cards, category icons, target
navigation) and **T-44 — Notifications** (teacher: list + booking/session/
report/payout/verification filters), both bound to `GET /notifications` +
`POST /notifications/:id/read`. Implemented on the existing dashboards
(`frontend/app/parent/page.tsx`, `frontend/app/teacher/page.tsx`):
- parent: notifications card — unread bold / read dimmed, category icon per
  `entity_type`, "open" target navigation (session/report entities load the
  related detail), "mark read" per card;
- teacher: notifications card — same list + entity_type filter select
  (booking/session/report/payout/verification).

Verified: `npm run build` clean (7 routes); production server serves
`/parent`, `/teacher`, `/admin` — all HTTP 200, notifications sections
rendered.

## 5. Verification

```text
New tests:            5/5 PASS (isolated fresh cluster)
Full regression:      see companion run — 317 pytest (312 baseline + 5 new)
```

## 6. Still open (R12 remainder)

- **Delivery model for IN_APP rows** (PENDING → SENT/DELIVERED, the
  `send-pending` worker trigger): R15/R16 + OPS-POL-009 channel policy
  territory — unchanged.
- Late-payment + booking-cancellation + session-approaching notifications:
  attach with R4 / R15-R16 (copy decisions recorded above as open).
