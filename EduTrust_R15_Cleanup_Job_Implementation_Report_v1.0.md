# EduTrust — R15 Job 8: Cleanup Job — Implementation Report v1.0

**Date:** 2026-08-24
**Branch:** `arena/01a03280-edutrust`
**Scope:** R15 background-jobs workstream, job 8 of 8 (final) — the
**cleanup job** (Planning §11: "Cleanup job | Expire idempotency keys /
sessions per policy | Preserve audit/ledger history"), exposed as the manual
DEV trigger `POST /api/v1/internal/jobs/cleanup`. This report also covers the
**stuck-PROCESSING lock fix** (`locked_until` never set) found while
implementing the job.

---

## 1. What was approved (and therefore implemented)

- **Planning §11** job 8 of 8: expire idempotency keys / sessions per
  policy; preserve audit/ledger history; all jobs idempotent and safe to
  retry.
- The schema already encodes the retention policy:
  - `api_idempotency_keys.expires_at` — `NOT NULL`, default `now() + 24
    hours` (24h key retention).
  - `auth_sessions.expires_at` — the refresh-token TTL
    (`settings.REFRESH_TOKEN_TTL_DAYS`).
- The v1.3 lifecycle trigger comment states terminal idempotency records are
  immutable "except retention metadata such as `expires_at`" — retention
  expiry is a supported operation on this table.

## 2. Recorded decisions (session instruction: most sensible defaults, noted here)

| Decision | Default chosen | Rationale |
|---|---|---|
| Trigger | `POST /api/v1/internal/jobs/cleanup`, **OPS/ADMIN** manual | Same convention as jobs 1/2/5/6/7 (no scheduler in DEV; recurring execution is R21). |
| Retention policy | The schema's own `expires_at`: **idempotency keys** — rows past `expires_at` (24h default) are deleted regardless of status; **auth sessions** — rows past `expires_at` (refresh TTL) are deleted. | The schema defines `expires_at` as the retention mechanism and the v1.3 trigger explicitly permits retention expiry. Architecture §13.5 defers a formal retention policy to before production launch; until then the schema defaults ARE the policy. |
| Deletion, not marking | DELETE the expired rows. | There is no "expired" status in either table; the lifecycle trigger allows retention updates but there is no purge path that would later delete marked rows anyway. Both tables have zero FK references, and auth code treats a missing row identically to a revoked/expired one (`SESSION_REVOKED` / `AUTH_INVALID_REFRESH_TOKEN` uniform 401s — no existence oracle, D3.4). |
| "Preserve audit/ledger history" | The job touches **only** `api_idempotency_keys` and `auth_sessions`. `event_ledger`, `security_events`, `ledger_transactions`, `ledger_entries` are never modified (the job's own audit event is the only event-ledger growth). | The critical rule names audit/ledger history as what must survive; the two expired-row tables are operational state, not history. |
| Stuck PROCESSING keys | Two-layer fix (see §3). A PROCESSING row past `expires_at` is an attempt that never completed (crash / lost response); without a fix it would block its key forever with `IDEMPOTENCY_REQUEST_PROCESSING`. | The `locked_until` column existed but was never written, so it could not scope the lock; `expires_at` is the only trustworthy deadline already enforced by the schema. |
| Revoked-but-unexpired auth sessions | Kept (they are the revocation record until natural expiry). | Deleting early changes nothing functionally (expired sessions are already refused) but loses the revocation audit signal before its TTL. |
| Batch size | 1000 rows per DELETE batch | Bounds lock time on large DEV clusters (the shared cluster has thousands of rows); `DELETE … WHERE id IN (SELECT … LIMIT n) RETURNING …` loop until empty. |
| Idempotency | A re-run deletes 0 rows (nothing re-expires); safe to retry; single transaction per run. | Planning §11: all jobs must be idempotent and safe to retry. |
| Audit | `ADMIN_ACTION` `RUN_CLEANUP_JOB` (job flag + counters) + `ADMIN_ACCESS` `jobs_cleanup` | Matches the job-trigger precedent (jobs 1/2/5/6/7). |

## 3. Stuck-PROCESSING lock fix (`locked_until` never set)

**Defect:** `_idempotency_begin` inserted rows without `locked_until`, and
any PROCESSING row that never reached `_idempotency_complete` (crash, lost
response, rollback of the outer request after a previous commit — anything
that left the row) permanently blocked that idempotency key: every retry
returned `409 IDEMPOTENCY_REQUEST_PROCESSING` with no expiry path. The
`locked_until` column was schema-dead (never written, never read).

**Fix (two layers):**

1. **Reclaim on use** (`_idempotency_begin`, `services.py`): when an existing
   row is PROCESSING or FAILED **and** `expires_at <= now()`, the row is
   deleted (the row lock is held by the current transaction, so no live
   attempt owns it) and the request proceeds with a fresh row — an expired
   stuck lock never blocks the key again. A PROCESSING row **within** its
   window still returns 409 (a genuinely in-flight duplicate stays
   protected). FAILED rows behave the same way on key reuse after expiry:
   the key becomes reusable after its retention window.
2. **Periodic sweep** (this job): deletes expired rows of every status and
   reports the stuck-PROCESSING subset separately
   (`stuck_processing_reclaimed`).

**Also fixed:** new inserts now populate `locked_until = now() + 24h`
(matching the default `expires_at`), so the column is no longer never-set;
`expires_at` remains the single retention authority.

**Schema note:** the table has `CHECK (expires_at > created_at)`, so test
fixtures that seed already-expired rows backdate `created_at` (documented in
the test helper). INSERTs must carry `status='PROCESSING'` (v1.3 trigger);
terminal states are reached via the legal PROCESSING → COMPLETED/FAILED
transition.

## 4. Implementation

- `backend/edutrust_api/services.py` — `run_cleanup_job` (batched DELETE
  loops, per-status counters for idempotency keys, revoked-expired counter
  for auth sessions, audit + security events) and the `_idempotency_begin`
  reclaim fix.
- `backend/edutrust_api/views.py` — `internal_jobs_cleanup`
  (`@api_view(["POST"])`, `@require_roles("OPS", "ADMIN")`).
- `backend/edutrust_api/urls.py` — `internal/jobs/cleanup`.
- `frontend/app/admin/page.tsx` — 6th Jobs-card trigger **"Run cleanup"**.
- `tests/test_jobs_cleanup_r15.py` — 4 tests (see §6).

### Response shape (200)

```json
{
  "data": {
    "idempotency_keys_expired": 3,
    "idempotency_keys_by_status": {"COMPLETED": 1, "FAILED": 1, "PROCESSING": 1},
    "stuck_processing_reclaimed": 1,
    "auth_sessions_expired": 2,
    "auth_sessions_revoked_expired": 1
  },
  "request_id": "…"
}
```

## 5. What was explicitly NOT done (and why)

- **No audit/ledger/notifications/provider-payload purge** — the critical
  rule is "Preserve audit/ledger history"; Architecture §13.5 defers payload
  retention policy to before production launch.
- **No revocation of live sessions** — the job only reclaims rows already
  past their TTL; it is not a logout/enforcement mechanism.
- **No scheduler / cron** — recurring execution is R21 infrastructure; all
  DEV jobs are manual OPS/ADMIN triggers.
- With this job, **7 of the 8 Planning §11 jobs are implemented** (1, 2, 4
  [notification dispatch — pre-existing endpoint], 5, 6, 7, 8). Job 3
  (slot generation) remains **blocked on R9**.

## 6. Tests (4 new, all pass)

`tests/test_jobs_cleanup_r15.py`:

1. `test_expired_rows_deleted_unexpired_kept_audit_ledger_preserved` —
   seeds one expired row per status (COMPLETED / FAILED / PROCESSING) plus
   a live idempotency key, and expired / revoked+expired / live auth
   sessions; asserts the expired rows are deleted, live rows survive,
   `ledger_transactions` count unchanged, event ledger grows only by the
   run's own audit event, security events +1; a second run deletes 0
   (idempotent).
2. `test_stuck_processing_key_reclaimed_on_next_use` — seeds a PROCESSING
   row past `expires_at` with a matching `request_hash` for a real refund
   request, then replays the request: it executes (201, refund created)
   instead of 409; the fresh row is COMPLETED with `expires_at` in the
   future; a third identical request replays the stored response without
   creating a second refund.
3. `test_unexpired_processing_key_still_blocks` — a PROCESSING row within
   its window still returns 409 `IDEMPOTENCY_REQUEST_PROCESSING` and no
   resource is created (the reclaim does not weaken the in-flight guard).
4. `test_role_matrix_and_audit` — PARENT/TEACHER/SUPPORT 403; OPS + ADMIN
   200; audit + security events +2 over two runs.

## 7. Verification

- Job-8 tests: **4/4 pass** (fresh test cluster, `scripts/run_backend_tests.sh`
  pattern).
- Full backend suite: see commit message (357 tests total after this change).
- Frontend: `npm run build` clean.
- Live smoke (DEV cluster): OPS trigger 200; parent 403; audit/security +1;
  expired rows purged, live rows kept.

## 8. Files changed

- `backend/edutrust_api/services.py` (`run_cleanup_job`, `_idempotency_begin` reclaim fix)
- `backend/edutrust_api/views.py`
- `backend/edutrust_api/urls.py`
- `frontend/app/admin/page.tsx`
- `tests/test_jobs_cleanup_r15.py` (new)
- `EduTrust_R15_Cleanup_Job_Implementation_Report_v1.0.md` (this file)
- Runbook: internal-jobs section updated (6 of 8 triggers, test count 353 → 357)
