# EduTrust — R10 User Status Admin (suspend / reactivate) — Implementation Report v1.0

**Date:** 2026-08-24
**Branch:** `arena/01a03280-edutrust`
**Scope:** R10 — `POST /api/v1/admin/users/:id/suspend` and
`POST /api/v1/admin/users/:id/reactivate` (API Architecture 21.6, ADMIN only),
including the enforcement that makes suspension effective.

---

## 1. What was approved (and therefore implemented)

- **API Architecture v1.0 §21.6** (authoritative endpoint spec):
  `POST /admin/users/:id/suspend` (ADMIN) and `POST /admin/users/:id/reactivate`
  (ADMIN), under the standing rule "Every admin operation: verify permission →
  perform action → insert event_ledger ADMIN_ACTION".
- **Schema (already present):** `user_status` enum (`PENDING, ACTIVE, SUSPENDED,
  DELETED`), `users.status` (default `ACTIVE`).
- **Already present:** login requires `status = 'ACTIVE'` (`AUTH_INVALID_CREDENTIALS`
  401 otherwise, with a `LOGIN_FAILED` security event).

The roadmap flagged R10's *operational effect on existing sessions* as the INFERRED
part. It is implemented here with the default below.

## 2. Recorded decisions (session instruction: most sensible defaults, noted here)

| Decision | Default chosen | Rationale |
|---|---|---|
| Enforcement point | `JWTAuthentication` rejects `SUSPENDED`/`DELETED` users on **every authenticated request** | Makes suspension immediate for existing sessions, not only at next login. One PK lookup per authenticated request (acceptable in DEV). |
| Session handling | auth_sessions are **not** auto-revoked | The status check is the enforcement; keeping sessions intact means **reactivation restores access without re-login** (the token+session are still valid once the user is ACTIVE again). |
| Suspend transitions | `ACTIVE \| PENDING → SUSPENDED` | PENDING users can't authenticate anyway — suspending pre-empts a first login. |
| Reactivate transitions | `SUSPENDED → ACTIVE` only | Reactivation is the inverse of suspension; no other source state may transition. |
| Idempotency | Re-applying the current state → **200, `changed: false`** | Operationally safe (double-click / retry). |
| Invalid transitions | Any other (incl. anything from `DELETED`) → **409 CONFLICT** | `DELETED` is terminal in DEV (no delete endpoint exists). |
| `reason` | Optional string, recorded in the `ADMIN_ACTION` metadata | No schema change — `updated_at` + the event ledger are the audit trail. |
| Error-code mapping (consequential change) | `AuthenticationFailed` details now surface as the error `code` (`USER_SUSPENDED`, `SESSION_REVOKED`, `TOKEN_EXPIRED`, `INVALID_TOKEN`) instead of collapsing to `AUTH_REQUIRED` | Needed so clients can distinguish "account suspended" from "bad token"; anonymous (`NotAuthenticated`) still returns `AUTH_REQUIRED`. Refresh-token uniformity (`AUTH_INVALID_REFRESH_TOKEN`) is untouched — verified by the auth E2E. |
| Audit | `ADMIN_ACTION` (`USER_SUSPENDED` / `USER_REACTIVATED`, with `target_status`, `changed`, `reason`) + `ADMIN_ACCESS` security event (severity 2, entity `user_status`) | Matches the admin-action precedent (R11/R13). |

## 3. Implementation

- **auth.py** — `JWTAuthentication.authenticate`: after the token+session checks,
  fetch `users.status`; reject with `AuthenticationFailed("USER_SUSPENDED")` when the
  user is missing or `SUSPENDED`/`DELETED`.
- **errors.py** — explicit `AuthenticationFailed` branch mapping the detail string to
  the error code (401). Placed before the DRF fallback; `NotAuthenticated` behavior
  unchanged.
- **services.py** — `_set_user_status` + `suspend_user` / `reactivate_user` (guarded
  transition, `updated_at` bump, audit writes). Response:
  `{"user": {"id", "status"}, "changed": bool}`.
- **views.py / urls.py** — the two endpoints (`POST`, `@require_roles("ADMIN")`,
  `uuid:user_id`).
- **Frontend (admin dashboard):** "User status" card — user-id (UUID) input + optional
  reason + Suspend / Reactivate buttons with the result line; documents the
  immediate-effect semantics and where to find user ids (`/admin/events`, admin
  bookings/disputes reads).
- No schema change; no new enum values.

## 4. Tests (new file `tests/test_user_status_r10.py`, 4 tests)

| Test | Proves |
|---|---|
| `test_suspend_blocks_existing_session_and_login` | suspend → 200 `changed:true`, DB `SUSPENDED`, audit +1 (both events); the **existing** session now 401 `USER_SUSPENDED`; login 401 |
| `test_reactivate_restores_access_without_relogin` | suspend → blocked → reactivate → 200 `changed:true`; the **same** session works again (200) — no re-login |
| `test_role_matrix_unknown_and_invalid_transitions` | PARENT/TEACHER/OPS/SUPPORT → 403; unknown user → 404; suspend idempotent no-op; reactivate SUSPENDED→ACTIVE real transition, then no-op; reactivate PENDING → 409; suspend PENDING allowed; SUSPENDED(PENDING-origin) → ACTIVE |
| `test_suspend_reason_recorded_in_audit` | `reason` persists in the `ADMIN_ACTION` metadata |

Test hygiene: user lookups are `ORDER BY created_at DESC` (reruns leave same-prefix
users in the shared cluster).

## 5. Verification

- Full backend suite: **329 passed** (535.19s) — 325 prior + 4 new R10 tests, no
  regressions (the auth-enforcement and error-mapping changes are covered by the whole
  suite).
- R10 file alone: 4/4.
- E2E auth completion: **33/33** (refresh-token uniform-401 semantics intact).
- Frontend build: clean (7/7 routes); "User status" card on `/admin`.

## 6. Still open (not claimed here)

- **Operational policy depth** (owner decision if ever needed): what should happen to a
  suspended user's *in-flight* business state (held bookings, in-progress sessions,
  payouts). Default implemented: **nothing is cancelled or blocked automatically** —
  the user simply can't act or log in; OPS/ADMIN can intervene via the existing
  admin surfaces (bookings/disputes/refunds/payouts monitoring + actions).
- **DELETED status:** no delete endpoint exists in DEV; the auth check rejects it
  defensively.
- **Bulk suspension / role-based automation:** not in the approved surface.
