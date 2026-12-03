# EduTrust — R12 In-App Notification Core: Implementation Report v1.0

**Authority:** VS10 Discovery/Governance Plan v1.0, candidate F2 / §U ranking:
"R12 Notifications (in-app core) … viable after/without channel policy (in-app
core)."
Contract sources: API Architecture v1.0 §20 (notifications table = source of
truth; §20.4 endpoints) and UX Flows v1.1 Patch §16 'Updated Notification
Requirements' (the approved recipient + message set).
**Status:** IMPLEMENTED — in-app core only (approved sub-scope).
**Scope:** `GET /api/v1/notifications` + `POST /api/v1/notifications/:id/read`
+ IN_APP creation for the five UX-Patch-16 approved events. No schema change,
no new enum values, no external channels, no worker.

---

## 1. What was implemented

### Endpoints (Architecture 20.4)
- `GET /api/v1/notifications` — the authenticated user's **own**
  notifications, newest first, keyset pagination (limit default 20 max 100,
  cursor → next_cursor/has_more — same convention as the other lists). No
  audit event (user self-service read; only admin reads are audited).
- `POST /api/v1/notifications/:id/read` — mark **own** notification
  `READ` + `read_at` (same transaction, `FOR UPDATE`). Foreign/unknown id →
  404 `RESOURCE_NOT_FOUND` (ownership isolation). Re-read is idempotent
  (read_at unchanged).

### In-app creation (same transaction as the business event — Architecture 20.4)

| Trigger (implemented path) | Recipient | Title/body (approved UX copy) | event_type stored |
|---|---|---|---|
| `REFUND_REJECTED` (VS8 reject) | parent | "Refund request rejected" | NULL* |
| `REFUND_CANCELLED` (VS8 cancel) | parent | "Refund process cancelled" | NULL* |
| payout failure (`ADMIN_ACTION` action=`PAYOUT_PROCESS_FAILED`) | teacher + every OPS/ADMIN user | "Payout failed; support/ops reviewing" | NULL* |
| `TEACHER_VERIFIED` (VS7 verify) | teacher | "Verification approved" | TEACHER_VERIFIED |
| `TEACHER_REJECTED` (VS7 reject) | teacher | "Verification rejected" | TEACHER_REJECTED |

\* `notifications.event_type` is the **event_type ENUM**; REFUND_REJECTED /
REFUND_CANCELLED / a payout-failure value are not enum members, and **no new
enum value is authorized** → those rows store `event_type = NULL`. The row is
still fully identifiable via `title`/`body` + `entity_type`/`entity_id`
(entity_type is free TEXT).

All rows: `channel = 'IN_APP'`, `status = 'PENDING'` (schema default),
`title = body = approved UX copy` (no invented copy).

### Explicitly NOT implemented (reported, not decided)
- **PENDING → SENT/DELIVERED/FAILED**: delivery transitions are the
  NotificationWorker (R15/R16) and channel-policy (OPS-POL-009, OPEN;
  in-app-only is the non-production behavior) territory. In-app rows stay
  PENDING in DEV; the list endpoint returns them regardless of delivery
  status (the approved contract does not filter the list by status).
- **External channels (SMS/EMAIL/PUSH)**: OPS-POL-009 channel policy is OPEN;
  no provider is approved; none is configured.
- **The remaining Architecture §20.2 events** (booking confirmed/cancelled,
  session approaching/completed, report available, payment confirmed/failed,
  review requested, dispute update): the approved documents itemize
  recipients+messages only for the five events above (UX Patch §16) plus
  'optional'/'none by default' flow notes. Extending the in-app set is an
  **owner lock**: a recipient+message decision per event is required
  (one decision item, listed in §4).
- `POST /internal/notifications/send-pending` (20.4 worker trigger): belongs
  to the R15/R16 worker scope (no approved worker spec), not the in-app core.

## 2. Verification

```text
New tests:            5/5 PASS (tests/test_notifications_r12.py)
Full regression:      see companion run — 307 pytest (302 baseline + 5 new)
Product-flow E2E:     71/71 checks (4 new notification checks: P1 teacher
                      TEACHER_VERIFIED in-app row, P1b control teacher none,
                      P7/P7b no notification for SUCCEEDED refunds)
```

Test coverage: list/read mechanics (own-only isolation, ordering, pagination,
idempotent read, 404 on foreign id); refund-reject → parent; refund-cancel →
parent (cancel from REQUESTED — in DEV mock mode approve auto-submits to the
mock provider, from which cancel is not allowed); teacher verify/reject →
teacher (event_type stored); payout failure → teacher + every OPS/ADMIN user
exactly once.

## 3. Sequencing note

Taken after R13 because the §U ranking lists R12 as "viable after/without
channel policy (in-app core)" with the channel policy explicitly deferrable,
while R4 (D1/D3/D10) and R8/R9 (contract locks) remain owner-blocked.

## 4. Owner decisions requested (blocking further R12 scope)

1. **In-app notification event set** (Architecture §20.2 remainder): for each
   of booking confirmed, booking cancelled (once R4 lands), session
   approaching (needs R15/R16 job), session completed, report available,
   payment confirmed, payment failed, review requested, dispute update —
   approve (a) which recipients (b) the user-facing copy. Without this, the
   in-app set stays the five UX-Patch-16 events.
2. (Later, with R15/R16) **Delivery model for IN_APP rows**: whether/when
   PENDING → SENT for in-app, and whether the `send-pending` trigger is the
   worker.
