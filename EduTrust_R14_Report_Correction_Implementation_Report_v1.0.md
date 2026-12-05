# EduTrust — R14: Report Correction Workflow — Implementation Report v1.0

**Date:** 2026-08-24
**Branch:** `arena/01a03280-edutrust`
**Scope:** R14 — "Report editing | API catalogue ('edit report under policy')"
(roadmap: `PATCH /sessions/:id/report` — **SPECIFIED BUT NOT IMPLEMENTED**), and
closure of the VS9 dispute P2 record-only action
`REPORT_CORRECTION_REQUIRED` (its Event column: `REPORT_UPDATED`).

---

## 1. What was approved (and therefore implemented)

- **Roadmap (Post-VS8 Final Audit & Roadmap):** R14 is a REMAINING round —
  `PATCH /sessions/:id/report`.
- **VS9 Dispute Resolution Plan (§29, P2):** `REPORT_CORRECTION_REQUIRED` is
  record-only; "correction workflow = R14". The dispute `edit` action therefore
  expects a working report-correction endpoint to close the loop.
- **API Architecture v1.0 §17:** report field catalogue (17.2), create-report
  contract (17.3), teacher completion target < 2 min.

## 2. Recorded decisions (session instruction: most sensible defaults, noted here)

The contract does not specify the correction "policy" (who/when/side effects).
Defaults below are the most sensible readings of the existing conventions:

| Decision | Default chosen | Rationale |
|---|---|---|
| WHO can edit | Assigned teacher (any time after report exists) or ADMIN/OPS (same convention as start/complete/no-show/create-report); parents read-only | Consistent with every other session endpoint; `_can_access_session` already models the three-way access. |
| WHEN | Session COMPLETED + report exists (422 / 404) | Symmetric with create-report guards. |
| WHAT | PATCH semantics: absent fields keep current values; explicit `null` clears the three text fields; lists must be arrays. Re-sending current values → 200 `changed=false` | Matches the R7 student-PATCH idempotency convention. |
| Progress events | **Regenerated** from the corrected contents, only when an event-producing field (topics/skills/observations/homework/recommended revision/next objectives) actually changed | `student_progress_events` has no delete guards/triggers (verified) and the student passport aggregates from it — the passport should reflect the latest (corrected) report, not stale values. |
| Event | `REPORT_UPDATED` on every real edit (entity `session_report`, metadata: changed_fields + progress_events_recreated); `REPORT_CREATED` never re-emitted | Matches the Event column of the dispute P2 record. |
| Admin edits | Additionally audited `ADMIN_ACTION` (`UPDATE_SESSION_REPORT`) + `ADMIN_ACCESS` security event | Matches R10/R15 admin-action audit convention. |
| Schema | New migration `006` adds `REPORT_UPDATED` to the `event_type` enum (`ALTER TYPE ... ADD VALUE IF NOT EXISTS` — 002 precedent) | `event_type` is a Postgres enum; the new value is required by the Event column. |

**Flag for owner review:** "edit report under policy" could alternatively mean a
time-limited correction window or a moderation step — none of that is in the
approved contract, so it is NOT implemented (no invented policy).

## 3. Implementation

- **Migration** `database/migrations/006_edutrust_schema_patch_v1_5.sql` — adds
  `REPORT_UPDATED` to `event_type`; registered in `scripts/run_migrations.py`.
- **services.py** — `update_session_report(user_id, roles, session_id, data,
  request_id)`: FOR UPDATE locks on session + report; field-level diff; partial
  UPDATE; conditional event regeneration; ledger + audit writes.
- **views.py / urls.py** — `PATCH` added to `sessions/<uuid>/report` (route
  already method-agnostic; `@api_view` extended).
- **Frontend (teacher dashboard):** "5. Report correction (R14)" card — load a
  report, edit all fields, PATCH, log `changed_fields` + regenerated event count.
- **Dev-infra fix (separate commit):** Django 5.2's `is_same_domain()` only
  treats a **leading-dot** pattern as a subdomain wildcard — `*.e2b.app` never
  matched, so any error-page render under the direct API preview host 400'd
  (DisallowedHost) while matched routes 200'd. `ALLOWED_HOSTS` now lists both
  `*.e2b.app` and `.e2b.app` (settings default + `/tmp/backend_env.sh`).

## 4. Tests (new file `tests/test_report_correction_r14.py`, 3 tests)

| Test | Proves |
|---|---|
| `test_teacher_edits_report_fields_and_progress_events_regenerated` | teacher PATCH changes fields, `changed_fields` accurate, absent fields preserved, progress events regenerated from corrected contents (7→verified count), `REPORT_UPDATED` +1 in ledger, parent reads corrected report |
| `test_edit_idempotent_resend_and_null_clears_text_field` | re-send → 200 `changed=false` + no ledger event; explicit `null` clears text; validation 400s (bad participation / out-of-range indicator / null list) |
| `test_role_matrix_and_admin_audit` | parent 403; unassigned teacher 403; OPS + ADMIN 200 with `ADMIN_ACTION` + `ADMIN_ACCESS` per run; no-report-yet 404; non-completed session 422 |

## 5. Verification

- **Fresh bootstrap** (`scripts/run_backend_tests.sh`, fresh cluster + full
  migration chain 001→006): **335 passed** (539.81s) — 332 prior + 3 new, zero
  regressions.
- R14 file alone: 3/3.
- Frontend build: clean (type-check included).
- **Live smoke through the port-3000 proxy** (fresh teacher + parent):
  booking → payment → session complete → report (7 events) → parent PATCH 403 →
  teacher PATCH (`changed=True`, 3 fields, 6 events regenerated, homework
  preserved) → parent reads corrected report. **R14_LIVE_SMOKE=PASS.**
- Direct API preview host now accepted (404 page renders; `/health` 200) after
  the ALLOWED_HOSTS fix.

## 6. Still open

- Correction-window / moderation policy — contract gap, owner decision (see §2).
- R15 remaining jobs (payment timeout = job 2 next), R16 trust-metrics (INFERRED
  spec), R17 production UI.
