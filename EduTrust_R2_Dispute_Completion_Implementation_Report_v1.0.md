# EduTrust R2 — Dispute Completion (P5/P6/P7 Contract Gaps) — Implementation Report v1.0

**Round:** R2 dispute completion (Post-VS9 roadmap row).
**Branch:** `arena/01a03280-edutrust` (main untouched, no merge).
**Baseline:** `e799e13` (R9 teacher-subjects) — 406 passing tests.
**Result:** 421 passing (+15 in `tests/test_dispute_completion_r2.py`; 1 VS9 test updated for the decided contract). Live smoke `R2S_SMOKE=PASS` (6/6 flows).
**Spec basis:** VS9 plan gaps X2/X3/X4 + P5/P6/P7 decision rows; State Machines §11.1–11.7 (transition matrix, authorities, forbidden transitions, audit); API Architecture §19.1/§19.3/§19.4; auth matrix (plan §11); §18.2 admin-override class; R10 `suspend_user`/`reactivate_user` primitives.

---

## 1. Decided contract (NOTE of provisional defaults, per standing directive)

The three plan gaps were decided with the most sensible defaults and are NOTE'd here. They extend (never contradict) the state machines; every decision below cites its matrix row.

### P5 — lifecycle mechanisms (plan X2/X3/X4)

**P5a — REJECTED conclusion (X2).** The SM §11.3 row 4 explicitly routes REJECTED through the *"Admin resolve endpoint"* — the body §19.4 simply had no way to express it. Decision: extend `POST /admin/disputes/:id/resolve` with optional `outcome ∈ {RESOLVED (default), REJECTED}`.
- REJECTED requires `action = "NO_ACTION"` (claim invalid ⇒ **no consequences** — no refunds, no no-show confirmations, no account actions), `refund_amount`/`account_action`/`target_user_id` must be null (400 otherwise).
- `resolution` ≥ 3 chars is the required reason ("Claim invalid or insufficient evidence | Resolution reason required").
- From OPEN or UNDER_REVIEW; same authority as resolve (OPS/ADMIN; **SAFETY ⇒ ADMIN-only**, P4 rule applies to every dispute conclusion).
- Audit (SM §11.7): status, resolution, `resolved_at`, `assigned_admin_user_id` = resolver; `DISPUTE_RESOLVED` event with `outcome: "REJECTED"` metadata + `ADMIN_ACTION` (matrix row 4 allows either; resolve already writes both).
- Notification: opener, copy **"Dispute rejected"** (matrix row 4 "Resolution notification").
- Terminality preserved: REJECTED/CANCELLED/RESOLVED stay final (VS9 plan "no reopen"); the SM's REJECTED→RESOLVED "audited admin override" path is intentionally NOT implemented (a new dispute/appeal record is the SM-sanctioned remedy) — NOTE'd default.

**P5b — CANCELLED (X3).** New `POST /disputes/:id/cancel`, body `{reason}` (≥3 chars):
- **Authority: the opener (any role) or an ADMIN.** Matrix row 5 says "Opener or Admin" — OPS is deliberately excluded (also enforced at the view role gate).
- **From OPEN only.** Once UNDER_REVIEW the process is underway; the supported exits are resolve/reject (409 `DISPUTE_INVALID_STATE` otherwise).
- **SAFETY disputes can NEVER be cancelled, by anyone** (SM §11.6 forbidden transition "Safety dispute cancellation without review") — 409 `SAFETY_DISPUTE_REQUIRES_REVIEW`; they must be concluded via the reviewed resolve/reject path.
- Audit: reason stored in `resolution` with `resolved_at` + `assigned_admin_user_id` = actor (SM §11.7 fields; the frozen schema has no separate cancel_reason column — NOTE). Payout unblocks via the existing status trigger.
- Event: `ADMIN_ACTION` `DISPUTE_CANCELLED` (row 5). Notification: opener "Dispute cancelled" **only when an ADMIN cancels** (row 5 notification "Optional"; an opener cancelling their own dispute needs none).
- Idempotency-Key **optional** (SM "Recommended"), enforced for replay when present (`open_dispute` precedent).

**P5c — OPEN → UNDER_REVIEW (X4).** New `POST /admin/disputes/:id/review` (OPS/ADMIN per the auth matrix review/assign row):
- Sets `UNDER_REVIEW` and **self-assigns** `assigned_admin_user_id` = actor (no contract exposes an assignee parameter; the column is single-valued — sensible default, NOTE'd).
- From OPEN only (409 otherwise). Event `ADMIN_ACTION` (row 2). Notification: opener "Dispute under review" (row 2 "Status update"). Idempotency-Key optional.

### P6 — account actions (plan X6, unblocked by R10)

Added to `DISPUTE_RESOLVE_ACTIONS` (SM §11.4's full list is now complete):
- **`ACCOUNT_SUSPENSION_RECOMMENDED`** — record-only (row 6 "Suggested action", "Only records a recommendation"). Resolution + event metadata `account_action`, and OPS/ADMIN triage notified "Account suspension recommended" (row 6 notification). The target user is **not** touched.
- **`ACCOUNT_SUSPENDED`** — **ADMIN-only** (auth matrix "Suspend user": OPS DENY / ADMIN; SM §18.2 admin-override class). Executes the R10 primitive `suspend_user(...)` **inside the resolve transaction** (nested savepoint — a failure rolls back the whole resolution). Rows 7 "ACCOUNT_SUSPENDED | Suspend user event | Account action recorded". `USER_SUSPENDED`/`USER_REACTIVATED` land in the security event stream (enum has no such event_type — same §11.7 convention as R10).
- **Target:** defaults to the dispute's **non-opener party** (the booking's parent/teacher side that is not `opened_by_user_id`); an optional `target_user_id` may name either booking party explicitly (400 for anyone else — NOTE).
- Request field `account_action` (API §19.4) is now accepted **only as a mirror of `action`** (`account_action == action` ∈ the two account actions; 400 otherwise). `action` is operative — this accepts both plausible §19.4 client shapes (NOTE).

### P7 — evidence[] (API §19.3)

Kept accept-and-ignore per the plan's labeled default (i) (schema is frozen; adding a column would churn the migration chain). **Added:** `evidence_count` recorded in the `DISPUTE_OPENED` event metadata (audit-visible without schema change). NOTE'd default.

---

## 2. What changed (files)

| Layer | File | Change |
|---|---|---|
| Services | `backend/edutrust_api/services.py` | `DISPUTE_ACCOUNT_ACTIONS` constant + 2 actions in `DISPUTE_RESOLVE_ACTIONS`; `resolve_dispute` — `outcome`, account actions (nested `suspend_user`, target resolution), REJECTED status write + "Dispute rejected" notification, event metadata `outcome`/`account_action`/`account_target_user_id`; `review_dispute` (NEW); `cancel_dispute` (NEW); `open_dispute` — `evidence_count` metadata; `_IN_APP_COPY` — 4 new copies |
| Views | `backend/edutrust_api/views.py` | `admin_disputes_review` (POST, OPS/ADMIN); `disputes_cancel` (POST, PARENT/TEACHER/ADMIN; service enforces opener-or-ADMIN) |
| URLs | `backend/edutrust_api/urls.py` | `admin/disputes/<uuid:dispute_id>/review`; `disputes/<uuid:dispute_id>/cancel` |
| Admin UI | `frontend/app/admin/page.tsx` | Disputes card: outcome select (RESOLVED/REJECTED), account actions in the action list + optional target_user_id input, per-row "review → UNDER_REVIEW" button, updated help copy |
| Parent UI | `frontend/app/parent/page.tsx` | Dispute detail: "Cancel this dispute" (OPEN + non-SAFETY), SAFETY explanation line |
| Teacher UI | `frontend/app/teacher/page.tsx` | Dispute detail: same cancel affordance (API enforces opener-only) |
| Tests | `tests/test_dispute_completion_r2.py` (NEW) | 15 tests (below) |
| Tests | `tests/test_dispute_resolve.py` | `test_t06_excluded_actions_rejected` updated: the two account actions were VS9-excluded (deferred) and are now first-class — the test keeps rejecting non-§11.4 names (`REFUND`, `NOT_AN_ACTION`, `SUSPEND`) |
| Docs | `EduTrust_DEV_Runbook_v1.0.md` | Suite count 406 → 421 (+15, R2 dispute completion) |

## 3. API summary (contract after R2)

| Endpoint | Auth | Effect |
|---|---|---|
| `POST /admin/disputes/:id/resolve` (extended) | OPS/ADMIN (SAFETY ⇒ ADMIN) | `outcome` RESOLVED/REJECTED; 9 VS9 actions + `ACCOUNT_SUSPENSION_RECOMMENDED`/`ACCOUNT_SUSPENDED` (+optional `target_user_id`, `account_action` mirror) |
| `POST /admin/disputes/:id/review` (NEW) | OPS/ADMIN | OPEN → UNDER_REVIEW, self-assign |
| `POST /disputes/:id/cancel` (NEW) | Opener or ADMIN (not OPS) | OPEN → CANCELLED (non-SAFETY), reason ≥3 |
| `POST /disputes` (extended) | PARENT/TEACHER | `evidence[]` accept-and-ignore; `evidence_count` in opening event |

Status set is complete per SM §11.1: OPEN / UNDER_REVIEW / RESOLVED / REJECTED / CANCELLED — every matrix row is now reachable.

## 4. Verification

1. **`tests/test_dispute_completion_r2.py` — 15/15** (first run after the two helper fixes):
   - P5 review: assign-actor + events + notification; from-OPEN-only (409 on UNDER_REVIEW/terminal).
   - P5 reject: from OPEN and UNDER_REVIEW; validation (action/refund/account/outcome → 400, dispute untouched); SAFETY OPS 403 / ADMIN 200.
   - P5 cancel: opener path + terminal 409 + under-review 409; OPS 403; ADMIN cancels + opener notified; SAFETY 409 (opener and ADMIN); reason validation.
   - P6: recommendation record-only (target ACTIVE + triage notification + metadata); suspension ADMIN-only (OPS 403, non-opener default target SUSPENDED); target validation (400 for foreign uuid; explicit party accepted); `account_action` mirror validation.
   - P7: `evidence_count` = 3 + `overlay_only` preserved.
2. **Full suite: 421 passed** (753s, servers stopped per the R9 shared-DB rule; one deterministic failure `test_t06_excluded_actions_rejected` = the updated VS9 contract test, fixed + verified; dispute module re-run **52/52** green).
3. **Live smoke `R2S_SMOKE=PASS`** against the running DEV API (8000): P5a review OK · P5b reject OK · P5c cancel OK · P5d safety-cancel 409 OK · P6a recommend OK (target ACTIVE) · P6b suspend OK (OPS 403, ADMIN suspends non-opener teacher).

## 5. Decisions log (all NOTE'd provisional defaults)

| # | Gap | Decision |
|---|---|---|
| D1 | X2 REJECTED | resolve `outcome=REJECTED`; action forced NO_ACTION; reason ≥3; SAFETY ⇒ ADMIN; terminal |
| D2 | X3 CANCELLED | new `POST /disputes/:id/cancel`; opener or ADMIN (not OPS); OPEN only; SAFETY never (409); reason in `resolution` column |
| D3 | X4 review/assign | new `POST /admin/disputes/:id/review`; self-assignment; OPS/ADMIN |
| D4 | P6 recommend | record-only + OPS/ADMIN notification; target metadata |
| D5 | P6 suspend | ADMIN-only; nested R10 `suspend_user`; default target = non-opener party; `target_user_id` restricted to booking parties; `account_action` mirror-only |
| D6 | P7 evidence | accept-and-ignore (plan default i) + `evidence_count` in opening event |
| D7 | SM REJECTED→RESOLVED override | NOT implemented (terminals final per VS9 plan; SM-sanctioned remedy = new dispute/appeal record) |
| D8 | Idempotency | resolve keeps required key; review/cancel optional (SM "Recommended"); scopes `dispute_review`/`dispute_cancel` |

## 6. Known limitations / follow-ups

- Pre-existing flaky deadlock (R9 report §6): `reconcile_refund` vs `process_mock_provider_event` lock ordering — out of scope, needs a dedicated hardening round.
- `cancel_dispute` stores the reason in `resolution` (no cancel_reason column; schema frozen) — documented in the endpoint contract.
- REJECTED→RESOLVED audited override (SM §11.6) and admin-appeal records remain future work (D7).
