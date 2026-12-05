# EduTrust — R8 Parent Completion Implementation Report v1.0

**Date:** 2026-08-24
**Branch:** `arena/01a03280-edutrust`
**Scope:** R8 parent completion (roadmap row: "API §6.2–6.3; PRD §8.1" —
profile read/update + dashboard). R9 teacher completion was shipped in the
Job-3 round (availability rules CRUD; teacher-subject PATCH/DELETE remains
a separate small item).

---

## 1. Endpoints

| Method | URL | Role | Purpose | Event |
|---|---|---|---|---|
| GET | `/api/v1/parents/me` | PARENT | Own profile | None |
| PATCH | `/api/v1/parents/me` | PARENT | Update own profile | `SECURITY_EVENT` only for login-identifier changes (see D3) |
| GET | `/api/v1/parents/me/dashboard` | PARENT | Dashboard summary | None |

**GET response** (contract fields + phone/email): `{id, user_id,
full_name, preferred_language, phone_e164, email, created_at}`.

**PATCH body** (any subset): `preferred_language` (allowlist ar/fr/en),
`full_name`, `phone_e164`, `email`. Email normalized lowercase like
registration; conflicts → `409 EMAIL_IN_USE` / `409 PHONE_IN_USE`; empty
values → `400`. Unknown-only PATCH returns the current profile (same
convention as `update_teacher_profile`).

**Dashboard response** — `students{count}`, `bookings{action_required,
upcoming, completed, cancelled}`, `sessions{scheduled, completed}`,
`reviews{pending}`, `disputes{open}`, `notifications{unread}`,
`next_session{id,status,scheduled_start,scheduled_end}|null`.

## 2. Recorded decisions (sensible defaults, per session instruction)

| # | Decision | Basis / default chosen |
|---|---|---|
| D1 | GET returns contract fields **plus** `phone_e164`/`email` | PRD §8.1: the parent manages name, phone/email and language — they must be readable to be managed |
| D2 | PATCH accepts `full_name`/`phone_e164`/`email` in addition to `preferred_language` | PRD §8.1 explicitly authorizes name + phone/email; §6.3's example shows language under "non-sensitive profile fields" |
| D3 | Language allowlist = `ar, fr, en` (DDL default `ar`) | The platform's trilingual content model (`name_ar/name_fr/name_en`); §6.3 "Language must be allowlisted" |
| D4 | Events: none for name/language edits; `SECURITY_EVENT` (Event Ledger, `LOGIN_IDENTIFIER_CHANGED` + fields) when email/phone changes | §6.1 marks the profile event optional and the event_type enum has no `PARENT_PROFILE_UPDATED` (migrations frozen); PRD §8.1 "Sensitive actions are logged in Event Ledger" — a login-identifier change is the sensitive action here. The endpoint is PARENT-only, so §6.1's admin branch never applies |
| D5 | Dashboard shape defined here (§6.1 is the one-liner "Parent dashboard summary") | Counts the parent actually needs on entry: action-required bookings, next session, pending reviews, open disputes, unread notifications; computed with five COUNTs + one next-session lookup |
| D6 | Empty/unknown-only PATCH is a no-op returning current profile | Mirrors `update_teacher_profile` convention |

## 3. Files

- `backend/edutrust_api/services.py` — `get_parent_me`, `update_parent_me`,
  `get_parent_dashboard` (+R8 decision comment block).
- `backend/edutrust_api/views.py` — `parents_me` (GET/PATCH),
  `parents_me_dashboard` (GET); `urls.py` — two routes.
- `tests/test_parent_me_r8.py` — 8 tests (§4).
- Frontend (`app/parent/page.tsx`): "R8 — Account & dashboard" card —
  profile form (language picker + name/phone/email, save) and dashboard
  summary table (counts + next session).

## 4. Tests (8, all passing)

GET contract fields + `ar` default · PATCH language persists + allowlist
400 with `details.field` · name + email + phone change: 200, one
`SECURITY_EVENT` (`LOGIN_IDENTIFIER_CHANGED`), name-only change logs
nothing, **login works with the new email** · identifier conflicts → 409
`EMAIL_IN_USE`/`PHONE_IN_USE`, empty values 400 · unknown-fields PATCH
returns current · TEACHER role 403 on both GETs · empty-parent dashboard
all-zero + `next_session: null` · populated dashboard (student + booked
session → completed): counts move (upcoming→completed, reviews pending 1,
`next_session` empties) and a second parent sees only their own zeros.

Test-infrastructure findings (fixed in this round's test writing):
- This round's pytest runs (manual, via the session test env) execute
  **against `edutrust_dev` in autocommit** (`DATABASE_URL` pins host/port;
  `PGPORT` overrides have no effect — the previous "PGPORT=55441"
  convention was inert). Fixed values in tests must therefore be
  uuid-random (a hardcoded phone collided across runs — same class as the
  earlier `ZZ_TEST_INACTIVE` collision). `scripts/run_backend_tests.sh`
  provisions its own database and is unaffected.
- psycopg3 parses `%` inside parameterized SQL: `LIKE '%FOO%'` must be
  `LIKE %s` with the pattern as a parameter (the `%LI` trap).

## 5. Verification

- R8 module: 8/8 (6.6s). Full backend suite: **398 passed in 702.63s
  (0:11:42)** (390 + 8 exactly).
- `npm run build` clean; the R8 card is in the served standalone chunks.
- Live smoke (`/tmp/r8smoke.py`, **R8_SMOKE=PASS**): profile read (ar
  default) → PATCH fr + name + email/phone (login with new email works,
  bad language 400) → dashboard with student + action-required booking →
  TEACHER 403.

## 6. Out of scope / follow-ups

- R9 remainder: teacher-subject PATCH/DELETE (small, separate).
- Admin-side parent management (§6.1's "ADMIN_ACTION if admin" branch) —
  the contract's endpoint is PARENT-only; admin user management is R10's
  territory.
- Account deletion ("deleted" status, PRD §8.1) — status enum exists; no
  delete flow specified yet.
