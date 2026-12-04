# EduTrust R-AD — Account Deletion Flow — Implementation Report v1.0

**Round:** R-AD account-deletion flow (queued item after R10M user management).
**Branch:** `arena/01a03280-edutrust` (main untouched, no merge).
**Baseline:** `22f9e52` (R10M) — 433 passing tests.
**Result:** 447 passing (+14 in `tests/test_account_deletion_rad.py`). Live smoke `RADS_SMOKE=PASS` (3/3 flows).
**Spec basis:** Security/Privacy Plan §12 ("account deletion/**soft delete** where required… Do not delete ledger/event history casually"); PRD §8.1 ("Parent account status can be active, suspended, or deleted"); R10 recorded decisions (JWT rejects DELETED; DELETED terminal); SM §19.1/forbidden-deletion rules (never delete financial/trust records); `users_check` schema constraint (≥1 contact channel); API §21.6 status-ops conventions. The API spec has **no deletion endpoint** — the flow is designed here from those anchors.

---

## 1. NOTE'd decisions (standing directive: sensible default + NOTE)

| # | Gap | Decision |
|---|---|---|
| D1 | Mechanism (§12 soft delete) | `users.status='DELETED'` + **`deleted_at=now()`** (the column exists for exactly this) + PII erasure: `full_name='Deleted User'`, `phone_e164=NULL`, `password_hash=NULL`, `email='deleted-<user_id>@deleted.invalid'` — the `users_check` constraint requires ≥1 contact channel, so email becomes a deterministic non-deliverable **tombstone** (`.invalid` = RFC 2606 reserved); uniqueness is trivially preserved. Teacher profile: `public_name='Deleted Teacher'`, `bio/service_area=NULL`, `listing_status='SUSPENDED'` (delisted). ALL business rows (bookings/payments/refunds/ledger/events/sessions/reviews/students/disputes) preserved — the state machines forbid deleting financial/trust records |
| D2 | Authorities | Self-service `POST /account/delete` (any authenticated role, own account) + `POST /admin/users/:id/delete` (**ADMIN only**; an ADMIN may NOT delete **another ADMIN** — no admin-kicks-admin escalation; self-target allowed). SUSPENDED accounts ARE deletable by ADMIN (moderation case; self-service is already unreachable — JWT rejects SUSPENDED) |
| D3 | Precondition blockers | 409 `ACCOUNT_DELETION_BLOCKED` with per-reason counts: `active_bookings` (HELD/PAYMENT_PENDING/BOOKED on either party side), `open_disputes` (opened_by, OPEN/UNDER_REVIEW), `pending_refunds` (REQUESTED/APPROVED/PROVIDER_PENDING on the parent's payments), `pending_payouts` (PENDING/ELIGIBLE/PROCESSING for teachers). Deletion must never strand money or live obligations |
| D4 | Terminality | DELETED is terminal (R10: JWT rejects SUSPENDED/DELETED on every authenticated request; login blocked by NULL password_hash + status). Re-delete = **idempotent 200 `changed:false`** (R10 status-op convention). Optional `Idempotency-Key` (SM "Recommended" precedent) with replay on both paths (scope `account_delete`) |
| D5 | Audit & notify | `ADMIN_ACTION` metadata `action: ACCOUNT_DELETED` (+ `self_service`, `reason`) + `ADMIN_ACCESS` security event on both paths (account lifecycle is security-relevant; the plan's "must audit" list covers status admin). Self-deletion also notifies OPS/ADMIN triage ("Account deleted") |
| D6 | Response | `{user: {id, status, deleted_at}, changed, anonymized}` — mirrors the R10 status-op shape (`data.user` + `changed`) |

## 2. What changed (files)

| Layer | File | Change |
|---|---|---|
| Services | `backend/edutrust_api/services.py` | `_account_deletion_blockers`, `_erase_account`, `_account_deletion_response`, `delete_own_account`, `admin_delete_user` (+ `ACCOUNT_DELETED` in-app copy) |
| Views | `backend/edutrust_api/views.py` | `account_delete` (POST, all roles); `admin_users_delete` (POST, ADMIN) |
| URLs | `backend/edutrust_api/urls.py` | `account/delete`; `admin/users/<uuid:user_id>/delete` |
| Parent UI | `frontend/app/parent/page.tsx` | "Danger zone — delete my account" in the R8 account card (reason prompt, blocker feedback, logout on success) |
| Teacher UI | `frontend/app/teacher/page.tsx` | Same danger zone in the Profile card |
| Admin UI | `frontend/app/admin/page.tsx` | "delete" row link + detail-panel button (hidden for ADMIN targets; server enforces anyway) |
| Tests | `tests/test_account_deletion_rad.py` (NEW) | 14 tests (below) |
| Docs | `EduTrust_DEV_Runbook_v1.0.md` | Suite 433 → 447 (+14) |

## 3. Verification

1. **`tests/test_account_deletion_rad.py` — 14/14**: erasure shape (tombstone email/phone/password NULL/deleted_at); JWT + login death; teacher profile anonymization (name/bio/service_area/listing); self-delete audit (`self_service: true` + reason); all four blockers (409 + counts, account untouched); admin delete (anonymized + `self_service: false` audit); idempotent no-op + key replay; admin-vs-admin 403; suspended deletable; OPS 403 on the admin path; missing user 404.
2. **Full suite: 447 passed** (921s, live servers stopped — R9 shared-DB rule applied again).
3. **Live smoke `RADS_SMOKE=PASS`** against the running DEV API: self-delete (erasure verified in DB + old token 401) · admin delete + idempotent no-op · active-booking blocker on both parent and teacher side.

## 4. Known limitations / follow-ups

- **Student profiles** of a deleted parent remain (rows are referenced by historical sessions/reports; PRD §8.2's student archive/delete workflow is the sanctioned path for those). Labeled default: out of scope here.
- Reviews authored by the deleted account keep their content (SM: reviews are never physically deleted — auditability), now rendered under the anonymized identity.
- The R5 `has_active_bookings` confirmation item (next in queue) is independent of this round; note that deletion blockers already surface active-booking counts in the 409 details.
