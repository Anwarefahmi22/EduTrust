# EduTrust — R9 Availability Rules + R15 Job 3: Slot Generation — Implementation Report v1.0

**Date:** 2026-08-24
**Branch:** `arena/01a03280-edutrust`
**Scope:** R9 teacher-completion core — **availability rules** (API §10.3–10.5)
— and R15 job 3 of 8, the **slot generation job** (Planning §11: "Slot
generation job | Generate concrete slots from availability rules | Do not
alter booked slots silently"), delivered together because the job reads the
rules the CRUD creates (API §10.3: "Background job may extend future
slots"). Job 3 completes the Planning §11 workstream at **8 of 8 jobs**.

---

## 1. What was approved (and therefore implemented)

- **API §10.2–10.5** availability APIs:
  - `POST /teachers/availability/rules` (TEACHER) — create recurring rule;
    "Create `availability_rules` row"; "Generate concrete
    `availability_slots` for a bounded horizon, e.g. 4–8 weeks";
    "Background job may extend future slots"; "All generated slots must
    pass overlap constraints".
  - `GET /teachers/availability/rules` — list own rules.
  - `PATCH /teachers/availability/rules/:id` — update own rule; §10.4
    change semantics (prospective; BOOKED unchanged; HELD remain; future
    AVAILABLE generated slots may be updated/cancelled; warn teacher when
    future booked sessions are unaffected).
  - `DELETE /teachers/availability/rules/:id` — "Deactivate own rule".
  - Events: rule create `SLOT_CREATED` "or availability event via
    metadata"; PATCH/DELETE `SLOT_UPDATED`.
- **§10.5 overlap rule:** "API must check for conflicts before insert, but
  final protection is database exclusion constraint" — the schema already
  ships `ex_no_overlapping_active_teacher_slots` (GiST, `[)` ranges, active
  statuses AVAILABLE/HELD/BOOKED). Conflict shape per contract
  (`AVAILABILITY_OVERLAP` / `conflicting_slot_id`) informs the skip report.
- **Planning §11 job 3:** generate concrete slots from availability rules;
  do not alter booked slots silently; all jobs idempotent and safe to retry.
- The schema: `availability_rules` (teacher_id, day_of_week CHECK 0..6,
  start_time/end_time CHECK end>start, mode `teaching_mode`, timezone
  default Africa/Algiers, effective_from/to, is_active) and
  `availability_slots` (rule_id FK ON DELETE SET NULL, status enum
  AVAILABLE/HELD/BOOKED/BLOCKED/EXPIRED/CANCELLED).

## 2. Recorded decisions (session instruction: most sensible defaults, noted here)

| Decision | Default chosen | Rationale |
|---|---|---|
| day_of_week convention | **0 = Sunday … 6 = Saturday** | The DDL CHECK is 0..6 and the API §10.3 example `day_of_week: 6` is a Saturday — both consistent with the JS/Postgres DOW convention. |
| Bounded horizon | **28 days (4 weeks)** rolling from today (rule timezone), bounded by the rule's `effective_from`/`effective_to`, for both rule-create and job extension | API §10.3: "e.g. 4–8 weeks" — the low end; a weekly job run naturally tops the window up. |
| Window → slots | Consecutive fixed-length slots of `slot_duration_minutes`; **an incomplete tail is dropped**; a window shorter than one slot yields one window-length slot | Uniform slot lengths simplify booking/overlap semantics; the contract example (14:00–18:00 / 60 → 4 slots) matches. |
| Per-rule slot length for the JOB | Derived: median duration of the rule's existing generated slots; fallback 60 min | The DDL has no per-rule duration column; rule create/patch passes `slot_duration_minutes` explicitly for its own (re)generation, and the job derives the same length back from the slots those calls produced. |
| Timezone | Occurrence dates and wall-clock times interpreted in the rule's IANA `timezone` (validated via `zoneinfo`), stored as UTC instants | Contract: "Requests involving local availability must include timezone"; rules carry it. |
| Overlap handling on rule create/patch | Overlapping candidates are **skipped and reported** (`skipped_overlaps: [{starts_at, conflicting_slot_id}]`); the rule itself is still created/updated | Failing the entire multi-slot generation because one occurrence collides with a manually created slot would be hostile; §10.5's conflict shape is honored per occurrence. The DB exclusion constraint remains the final guard (inserts run in savepoints and treat a constraint hit as a skip). |
| PATCH regeneration | Future (`starts_at >= now()`) **AVAILABLE** slots of the rule are deleted and regenerated under the new parameters; BOOKED never touched; HELD left in place (holds expire via job 1) | §10.4 exactly: "Existing BOOKED slots remain unchanged. Existing HELD slots remain until hold expiry or cancellation. Future AVAILABLE generated slots may be updated/cancelled. New rule applies only prospectively." |
| PATCH warning | Response carries `future_booked_kept` + `warning: "FUTURE_BOOKED_UNAFFECTED"` when future BOOKED slots of the rule exist | §10.4: "API must warn teacher if future booked sessions are unaffected." |
| DELETE = deactivate | `is_active=false`; future AVAILABLE slots of the rule → status `CANCELLED` (the enum has it); BOOKED/HELD untouched; idempotent (re-delete cancels 0) | Contract: "Deactivate own rule"; §10.4: future AVAILABLE slots "may be updated/cancelled" — cancelling frees the calendar while preserving booked history. |
| Job insert-only | The job **only INSERTS** AVAILABLE slots; it never updates or deletes any existing row | Planning §11 critical rule: "Do not alter booked slots silently." |
| Job concurrency | Active rule rows locked `FOR UPDATE` per run (serializes concurrent job runs and rule edits during a run) | Jobs must be idempotent and safe to retry; per-candidate savepoint inserts tolerate racing manual creation (skip + report). |
| Audit | Rule CRUD: `SLOT_CREATED` (create, entity `availability_rule`, metadata counts — the §10 table's "availability event via metadata" branch) / `SLOT_UPDATED` (patch/delete). Job: `ADMIN_ACTION` `RUN_SLOT_GENERATION_JOB` + `ADMIN_ACCESS` `jobs_generate_slots`. **No per-slot ledger events from the job** | A weekly generation run across all teachers would otherwise write thousands of ledger rows; the §10 events stay on the human CRUD actions. |

## 3. Implementation

- `backend/edutrust_api/services.py` — `create_availability_rule`,
  `list_availability_rules`, `update_availability_rule`,
  `deactivate_availability_rule`, `run_slot_generation_job` + shared
  generation helpers (`_rule_occurrences`, `_rule_gen_bounds`,
  `_generate_rule_slots`, `_rule_slot_minutes`, `_rule_window_spans`).
- `backend/edutrust_api/views.py` — `teacher_availability_rules` (POST/GET),
  `teacher_availability_rule_detail` (PATCH/DELETE),
  `internal_jobs_generate_slots`.
- `backend/edutrust_api/urls.py` — `teachers/availability/rules[/<id>]`,
  `internal/jobs/generate-slots`.
- `frontend/app/admin/page.tsx` — 7th Jobs-card trigger **"Generate slots
  from rules"**; jobs intro now records 8/8 implemented (job 4 dispatch at
  `/internal/notifications/send-pending`).
- Tests: `tests/test_availability_rules_r9.py` (4),
  `tests/test_jobs_slot_generation_r15.py` (3).

### Job response shape (200)

```json
{
  "data": {
    "rules_processed": 12,
    "slots_generated": 48,
    "skipped_overlaps": [{"starts_at": "…", "conflicting_slot_id": "…"}],
    "rules_skipped": {"INVALID_TIMEZONE": 0}
  }
}
```

## 4. What was explicitly NOT done (and why)

- **Teacher subject PATCH/DELETE** (the other half of R9's roadmap line) —
  separate endpoint work, not required by job 3; remains open with R8
  (parent completion) as small CRUD fill-ins.
- **Reschedule (R5) and cancellation (R4)** — separate rounds.
- **Slot updates from rule edits touching BOOKED/HELD rows** — forbidden by
  §10.4; never implemented.
- **No scheduler** — job 3 runs on manual OPS/ADMIN trigger like jobs
  1/2/5/6/7/8; recurring execution is R21.

## 5. Tests (7 new, all pass)

`tests/test_availability_rules_r9.py`:

1. `test_rule_create_generates_slots_and_lists` — a weekly rule (14:00–16:00
   Africa/Algiers, 60 min, effective tomorrow) generates exactly 2 slots ×
   4 occurrence days through the 28-day horizon; every slot lands on the
   correct UTC instant (13:00/14:00 UTC), status AVAILABLE, 1h long;
   GET lists the rule; one `SLOT_CREATED` audit event.
2. `test_rule_patch_regenerates_future_keeps_booked_and_warns` — widening
   the window to 17:00 regenerates future AVAILABLE slots (3/occurrence),
   skips the span of a BOOKED slot (conflict id reported per §10.5), keeps
   the BOOKED row byte-for-byte, and warns
   (`FUTURE_BOOKED_UNAFFECTED`, `future_booked_kept=1`); `SLOT_UPDATED`.
3. `test_rule_delete_deactivates_cancels_future_keeps_held` — DELETE
   deactivates and CANCELLEDs future AVAILABLE slots; a HELD slot survives;
   a second DELETE cancels 0 (idempotent) and writes no second event.
4. `test_validation_and_role_matrix` — bad day_of_week/end≤start/bad
   timezone/bad date → 400; PARENT 403; cross-teacher PATCH/DELETE → 404.

`tests/test_jobs_slot_generation_r15.py`:

5. `test_job_extends_horizon_and_is_idempotent` — after rule creation the
   job generates 0 (horizon already populated); wiping the rule's future
   AVAILABLE slots (test-side) and re-running regenerates exactly 2 ×
   occurrences; a further run generates 0 (idempotent).
6. `test_job_skips_overlaps_and_never_alters_existing_slots` — a manual
   concrete slot occupying one occurrence span is never touched or
   duplicated: the job skips and reports it (`conflicting_slot_id`), before
   and after the slot is BOOKED; existing rows are byte-identical after runs.
7. `test_role_matrix_and_audit` — PARENT/TEACHER/SUPPORT 403; OPS+ADMIN
   200; audit + security +2 over two runs.

## 6. Verification

- R9 + job-3 tests: **7/7 pass** (fresh test cluster,
  `scripts/run_backend_tests.sh` pattern).
- Full backend suite: see commit message (364 tests total after this change).
- Frontend: `npm run build` clean.
- Live smoke (DEV cluster): teacher creates a rule (slots generated); OPS
  runs the job (idempotent 0 on a full horizon); overlaps skipped; parent
  403; audit/security events written.

## 7. Files changed

- `backend/edutrust_api/services.py`, `views.py`, `urls.py`
- `frontend/app/admin/page.tsx`
- `tests/test_availability_rules_r9.py` (new)
- `tests/test_jobs_slot_generation_r15.py` (new)
- `EduTrust_R9_Rules_R15_Slot_Generation_Implementation_Report_v1.0.md` (this file)
- Runbook: test count 357 → 364; internal-jobs line notes 8/8 jobs
