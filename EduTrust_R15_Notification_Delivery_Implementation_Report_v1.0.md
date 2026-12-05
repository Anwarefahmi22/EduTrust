# EduTrust — R15 Notification Dispatch Worker (in-app, DEV) — Implementation Report v1.0

**Date:** 2026-08-24
**Branch:** `arena/01a03280-edutrust`
**Scope:** the notification-dispatch job from R15 (Planning §11 background jobs) in its
in-app DEV form — `POST /api/v1/internal/notifications/send-pending` — completing the
delivery model that R12 (in-app notifications) left as its documented remainder
(PENDING → SENT/DELIVERED/FAILED + the `send-pending` worker trigger, OPS-POL-009).

---

## 1. What was approved (and therefore implemented)

- **API Architecture v1.0 §20.4:** `POST /internal/notifications/send-pending` —
  *Internal/OPS — Worker trigger for pending notifications*.
- **§20.3 statuses:** PENDING, SENT, DELIVERED, FAILED, READ.
- **OPS-POL-009 (OPEN):** "What happens if unset: **in-app only in non-production**."
- **State Machines v1.0 §20:** "Notification failures must not roll back core business
  state. They should be retried separately while tracking notification status."
- **Roadmap (Post-VS8 audit):** R12 listed exactly these three endpoints; R15 lists
  "notification dispatch" as one of the 8 background jobs. R16 (trust-metrics worker)
  is *not* in this slice — its derived-metrics spec is partly INFERRED (owner decision
  still required).

## 2. Recorded decisions (session instruction: most sensible defaults, noted here)

| Decision | Default chosen | Rationale |
|---|---|---|
| Trigger role | **OPS or ADMIN** manual POST | No separate internal service identity exists in DEV; "Internal/OPS" is modeled as a manual ops trigger — the same convention as the other manual-ops endpoints (payout process, refund reconcile). |
| IN_APP delivery | PENDING → **DELIVERED** in one guarded update, `sent_at` + `delivered_at` set together | In-app has no external transport; the row already sits in the user's inbox (`GET /notifications` does not filter on status), so delivery is implicit. A separately observable SENT hop only exists for external channels, which are out of DEV scope. |
| Disabled channels (SMS/EMAIL/PUSH) | PENDING → **FAILED** + descriptive `error_message` ("channel not enabled in DEV (OPS-POL-009: in-app only in non-production)") | OPS-POL-009 in-app-only in non-production; the queue must drain cleanly. Defensive: R12 business code never creates such rows. |
| `scheduled_for` in the future | left **PENDING**, counted as `skipped_scheduled` | The worker respects the schedule; future rows are not failures. |
| Per-run volume | cap **100**, oldest first | Bounded runs; repeated triggers drain the rest. |
| Concurrency/idempotency | every update guarded on `status='PENDING'` | Repeated/concurrent triggers cannot double-process; the endpoint needs no Idempotency-Key (it is a pure command). |
| Audit | `ADMIN_ACTION` (`SEND_PENDING_NOTIFICATIONS`) + `ADMIN_ACCESS` security event | Matches the admin-read precedent (R11/R13). |
| Response | run summary `{processed, delivered, failed, skipped_scheduled, delivered_ids, failed_ids}` | Operator-visible result; no resource is created, so status 200. |

## 3. Implementation

- **services.py — `send_pending_notifications(user_id, roles, request_id)`:** audits,
  then in one transaction selects up to 100 PENDING rows (oldest first) and applies the
  guarded per-row updates above; returns the run summary.
- **views.py — `internal_notifications_send_pending`** (`POST`, `require_roles("OPS","ADMIN")`).
- **urls.py** — `internal/notifications/send-pending`.
- **Frontend (admin dashboard):** "Notification worker" card — one-button manual
  trigger showing the run summary (delivered / failed / kept-scheduled) + activity log
  entry; documents in-app-only non-production behavior.
- No schema change; no new enum values; no changes to notification creation (R12) or to
  `GET /notifications` / `POST /notifications/:id/read`.

## 4. Tests (new file `tests/test_notification_worker_r15.py`, 5 tests)

| Test | Proves |
|---|---|
| `test_worker_role_matrix` | PARENT/TEACHER/SUPPORT → 403; OPS/ADMIN → 200; summary consistency |
| `test_worker_delivers_pending_in_app_and_is_idempotent` | real PAYMENT_CONFIRMED event (parent + teacher PENDING rows) + seeded row all → DELIVERED with `sent_at`/`delivered_at`; audit events +1; second run processes 0 (idempotent) |
| `test_worker_marks_disabled_channel_failed` | seeded SMS PENDING row → FAILED with OPS-POL-009 error message; listed in `failed_ids` |
| `test_worker_respects_scheduled_for` | future row stays PENDING (`skipped_scheduled` ≥ 1); past-due row delivered |
| `test_worker_cap_100_per_run` | 105 PENDING rows → 100 delivered, 5 remain; next run drains the rest |

Test hygiene: each test starts from a drained queue (`drain_queue` marks pre-existing
PENDING rows DELIVERED) so run-level assertions are exact; all PENDING assertions in the
suite are intra-test, so the drain cannot affect other files (verified by the full run).

## 5. Verification

- Full backend suite: **325 passed** (560.54s) — 320 prior + 5 new worker tests, no
  regressions.
- Worker file alone: 5/5.
- Frontend build: clean (7/7 routes); worker card on `/admin`.

## 6. Still open (not claimed here)

- **Scheduler:** the trigger is manual. A recurring runner (e.g., dev script / cron) is
  an ops-infrastructure item (R21 territory), not part of the approved API surface.
- **External channels (SMS/EMAIL/PUSH):** blocked on OPS-POL-009 approval; the worker's
  FAILED path is the documented non-production behavior.
- **R16 trust-metrics worker:** spec partly INFERRED — owner decision required.
- **R15 remaining jobs** (hold expiry as job, payment timeout/reconciliation, slot
  generation, payout eligibility, provider reconciliation, cleanup): separate slices;
  `expire_held_bookings()` still exists as a manual helper.
