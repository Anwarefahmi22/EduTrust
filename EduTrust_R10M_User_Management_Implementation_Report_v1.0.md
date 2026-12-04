# EduTrust R10M — Admin User Management — Implementation Report v1.0

**Round:** R10M admin user management (next queued item after R2 dispute completion).
**Branch:** `arena/01a03280-edutrust` (main untouched, no merge).
**Baseline:** `80ff7cd` (R2 dispute completion) — 421 passing tests.
**Result:** 433 passing (+12 in `tests/test_user_management_r10m.py`). Live smoke `R10MS_SMOKE=PASS` (5/5 flows).
**Spec basis:** API §21.6 (user suspension — the only specified user-admin contract; suspend/reactivate already shipped in R10); §21.2/§21.3/§21.4 admin monitor conventions (SUPPORT/OPS/ADMIN reads, audited); §21 admin-operation audit rule ("every admin operation inserts ADMIN_ACTION"); SM §18.2/§18.4 (admin-override class; no blind mutation); R10 recorded decisions (JWT rejects SUSPENDED/DELETED; status machine ACTIVE|PENDING→SUSPENDED, SUSPENDED→ACTIVE, same-state idempotent).

---

## 1. Scope & NOTE'd decisions (standing directive: sensible default + NOTE)

The API spec has **no user list/detail/edit endpoints** — §21.6 specifies only suspend/reactivate (shipped in R10). This round adds the management surface those operations need, following the established admin-monitor patterns. All defaults are NOTE'd here:

| # | Gap | Decision |
|---|---|---|
| D1 | No user lookup (the R10 card literally said "find a user id from the event ledger") | `GET /admin/users` — filters `status` (PENDING/ACTIVE/SUSPENDED/DELETED), `role` (TEACHER/PARENT/SUPPORT/OPS/ADMIN), `q` (name/email ILIKE); keyset pagination (R13 convention, `created_at < cursor`); **reads audited** (`ADMIN_ACTION READ_USER_LIST` + `ADMIN_ACCESS`, R13 precedent) |
| D2 | No user detail | `GET /admin/users/:id` — identity (name/email/phone/status/timestamps) + `roles[]` + profile refs (`parent_profile` incl. `preferred_language`; `teacher_profile` incl. verification/listing status) + activity counts (bookings/sessions/disputes). Audited (`READ_USER_DETAIL` + `ADMIN_ACCESS`). 404 for unknown ids |
| D3 | Read vs mutate roles | List/detail = **SUPPORT/OPS/ADMIN** (monitor-class reads match §21.2/§21.3/§21.4); all mutations = **ADMIN only** (§21.6 role column + §18.2) |
| D4 | No user edit | `PATCH /admin/users/:id` — **`full_name` only**. Roles immutable (role change = security-critical capability with no spec — would be privilege escalation surface); email/phone immutable (account-recovery flow); **status never client-supplied** (server-derived via suspend/reactivate — VS9 no-client-status convention). Audited `ADMIN_ACTION USER_UPDATED` with before/after + `ADMIN_ACCESS` |
| D5 | Operational effects of suspension (roadmap R10 spec-gap: "login/content/payout/booking/refund UNKNOWN") | **Unchanged from R10's recorded decision**: access-level only — JWT rejects SUSPENDED/DELETED on every authenticated request (immediate, existing sessions included; login blocked; sessions not revoked so reactivation restores access). Data-level cascades (auto-cancelling bookings etc.) deliberately NOT invented — remains a labeled UNKNOWN for an approved spec |
| D6 | UI | The R10 raw-uuid suspend card is replaced by a User Management card: search + status/role filters + result list (detail/suspend/reactivate per row) + detail panel (identity, profiles, counts, rename) + reason field. Same endpoints; nothing removed from the API |

Response shapes follow existing conventions: list = `{data, pagination}`; detail GET = `{data: user}`; PATCH = `{data: {user}}` (matching R10's `data.user` shape); suspend/reactivate unchanged (`data.user` + `changed`).

## 2. What changed (files)

| Layer | File | Change |
|---|---|---|
| Services | `backend/edutrust_api/services.py` | `list_admin_users`, `get_admin_user`, `update_admin_user` (+ `USER_STATUSES`/`USER_ROLE_NAMES`, `_user_roles_text`) |
| Views | `backend/edutrust_api/views.py` | `admin_users_list` (GET, SUPPORT/OPS/ADMIN); `admin_users_detail` (GET+PATCH shared route; service enforces ADMIN for PATCH) |
| URLs | `backend/edutrust_api/urls.py` | `admin/users`; `admin/users/<uuid:user_id>` |
| Admin UI | `frontend/app/admin/page.tsx` | User Management card (list/search/detail/rename/suspend/reactivate) replacing the R10 raw-uuid card; `apiPatch` import |
| Tests | `tests/test_user_management_r10m.py` (NEW) | 12 tests (below) |
| Docs | `EduTrust_DEV_Runbook_v1.0.md` | Suite 421 → 433 (+12) |

## 3. Verification

1. **`tests/test_user_management_r10m.py` — 12/12**: list shape+roles; auth matrix (ADMIN/OPS/SUPPORT 200, TEACHER 403, anon 401); filters (q/role/status incl. R10 suspend integration; invalid → 400); keyset pagination (disjoint pages, `has_more`/`next_cursor`); list + detail audit (`READ_USER_LIST`/`READ_USER_DETAIL` metadata); detail shape (profiles, counts) + 404; PATCH (admin-only 403 for OPS; name change + before/after audit); validation (empty/short → 400, unknown → 404); immutability (roles/status/email in the body are ignored); suspend→list-filter→detail→reactivate round-trip.
2. **Full suite: 433 passed** (905s, fresh DB, no live servers — clean first run).
3. **Live smoke `R10MS_SMOKE=PASS`** against the running DEV API: q-filter list (+roles) · detail (profiles+counts) · OPS read OK · rename ADMIN-only (OPS 403) · suspend + status-filter integration.

## 4. Known limitations / follow-ups

- **Roles remain immutable** — granting/revoking roles needs a security-reviewed spec (D4). Account deletion (next queued item) will add the DELETED transition path.
- **Suspension data effects stay UNKNOWN** (D5) — access-level only per R10's recorded decision; a booking/payout cascade policy needs an approved spec.
- Frontend note: the refreshed sandbox required rebuilding the Python venv + PostgreSQL (pgserver 0.1.4 = PG 16.2 without contrib; citext/btree_gist/pgcrypto built from the REL_16_2 source with OpenSSL 3 headers + zlib headers for pgcrypto). This is environment-only; no repo change. `tests/` and `scripts/run_backend_tests.sh` remain the reproducible path (self-provisioning).
