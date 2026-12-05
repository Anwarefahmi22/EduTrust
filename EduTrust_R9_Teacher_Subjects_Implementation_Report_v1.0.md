# EduTrust — R9 Teacher-Subjects PATCH/DELETE Implementation Report v1.0

**Date:** 2026-08-24
**Branch:** `arena/01a03280-edutrust`
**Scope:** R9 remainder — teacher-subject PATCH/DELETE (API §8.1/§8.3).
Completes the R9 "Teacher completion" row (availability-rules CRUD shipped
in `7434c47`; teacher profile/subject add shipped earlier).

---

## 1. Endpoints

| Method | URL | Role | Purpose | Event |
|---|---|---|---|---|
| PATCH | `/api/v1/teachers/subjects/:id` | TEACHER | Update own offering | `TEACHER_PROFILE_UPDATED` |
| DELETE | `/api/v1/teachers/subjects/:id` | TEACHER | Deactivate offering (§8.1 wording) | `TEACHER_PROFILE_UPDATED` |

**PATCH body** (any subset): `price_amount` **or** `price{amount}`,
`session_duration_minutes`, `is_active` (reactivation). Response: the
offering row (same shape as `POST /teachers/subjects`).

**DELETE** → `{teacher_subject, future_bookings_active,
warning?: "FUTURE_BOOKED_UNAFFECTED"}`. Idempotent.

## 2. Recorded decisions (sensible defaults, per session instruction)

| # | Decision | Basis / default chosen |
|---|---|---|
| D1 | PATCH does **not** accept subject_id / academic_level_id | The bookings composite FK `(teacher_subject_id, teacher_id, subject_id, academic_level_id)` would break for existing bookings; a different subject/level is a new offering (deactivate + create) |
| D2 | Bounds mirror the DDL CHECKs: price > 0, duration 30–240 | Bad input is `400 VALIDATION_ERROR`, never a DB 500. **Also applied to `POST /teachers/subjects`** — a 600-minute duration previously crashed on the CHECK (known 500, fixed here) |
| D3 | DELETE = **soft deactivate** (`is_active=false`), not a row delete | §8.1 literally says "Deactivate offering"; search, public profile and hold already filter `ts.is_active`, so the offering stops appearing and stops being bookable immediately. Idempotent like the R9 rules DELETE |
| D4 | Existing bookings untouched; response warns `FUTURE_BOOKED_UNAFFECTED` with `future_bookings_active` when any future HELD/PAYMENT_PENDING/BOOKED row exists | Same convention as the R9 rules PATCH; bookings carry their own subject tuple + price |
| D5 | `is_active: true` via PATCH reactivates | DELETE is reversible through the same pair of endpoints; the UI exposes "reactivate" |
| D6 | Ownership: foreign or missing row → `404 RESOURCE_NOT_FOUND` | Never reveal other teachers' rows (same response for missing and foreign) |
| D7 | Both actions emit `TEACHER_PROFILE_UPDATED` on entity `teacher_subject` | §8.1 event column — the same event `add_teacher_subject` writes |

## 3. Files

- `backend/edutrust_api/services.py` — `update_teacher_subject`,
  `deactivate_teacher_subject`, `_teacher_subject_row`; bounds validation
  added to `add_teacher_subject`.
- `backend/edutrust_api/views.py` — `teacher_subject_detail`
  (PATCH/DELETE); `urls.py` — `teachers/subjects/<uuid:teacher_subject_id>`.
- `tests/test_teacher_subjects_r9.py` — 8 tests (§4).
- Frontend (`app/teacher/page.tsx`): subject offering table — inline
  price/duration edit, deactivate/reactivate, warning surfaced in the log
  panel.

## 4. Tests (8, all passing)

PATCH price (`price{amount}` and flat `price_amount` variants) + duration,
list reflects · bounds 400 (price 0/−5/abc, duration 29/241/x,
is_active non-bool) with row untouched · foreign + missing rows 404 ·
deactivate: `is_active=false`, gone from the public profile offering list,
**new hold 409 `BOOKING_SLOT_UNAVAILABLE`** (hold joins on `ts.is_active`) ·
DELETE idempotent + PATCH `is_active:true` reactivates · future held booking
→ `future_bookings_active=1` + `FUTURE_BOOKED_UNAFFECTED`, booking still
HELD · events: two `TEACHER_PROFILE_UPDATED` rows on the teacher_subject
entity, deactivate metadata carries `TEACHER_SUBJECT_DEACTIVATED` · add
bounds 400 (duration 600/15, price 0 — the former 500).

## 5. Verification

- R9-subjects module: 8/8 (6.07s, first run). Full backend suite: first
  two runs each flaked on exactly one test —
  `test_refund_concurrency.py::test_concurrent_mock_success_and_reconcile_
  first_writer_wins` (a **pre-existing deadlock race**: `reconcile_refund`
  locks the refund row before the payment while the mock-success path locks
  the payment before the refund) and `test_student_completion_
  passport_permissions.py::test_passport_own_access_exact_shape`; both pass
  standalone (3/3, 4/4 module, single run). Cause: the shared dev DB is
  hit simultaneously by live-preview API traffic and (in one case) a
  parallel pytest run. With the live servers stopped for isolation the full
  suite is clean: **406 passed in 730.78s (0:12:10)** (398 + 8 exactly).
  Recommend running full suites with the live DEV API stopped.
- `npm run build` clean; teacher-page actions verified in the served
  standalone chunks.
- Live smoke (`/tmp/r9smoke.py`, **R9S_SMOKE=PASS**): add offering → PATCH
  price/duration (bounds 400 on PATCH **and** add) → deactivate (gone from
  public profile, `future_bookings_active=0`) → reactivate.

## 6. Out of scope / follow-ups

- Offering-level analytics (per-subject bookings) — none specified.
- `currency` is fixed `'DZD'` by CHECK; PATCH intentionally does not touch it.
- **Known flaky race (surfaced by the full suite, pre-existing VS8):**
  `reconcile_refund` vs `process_mock_provider_event` acquire
  `refunds`/`payments` row locks in opposite orders — under concurrent
  execution they can deadlock (Postgres aborts one with 500). Fix =
  standardize lock order (payment row first) in the refund service; left
  for a dedicated refund-hardening round since it is outside this scope.
