# EduTrust — R15 Job 7: Provider Reconciliation Job — Implementation Report v1.0

**Date:** 2026-08-24
**Branch:** `arena/01a03280-edutrust`
**Scope:** R15 background-jobs workstream, job 7 of 8 — the **provider
reconciliation job** (Planning §11: "Provider reconciliation job | Reconcile
payment/refund/payout provider states | Must be auditable"), exposed as the
manual DEV trigger `POST /api/v1/internal/jobs/provider-reconciliation`.

---

## 1. What was approved (and therefore implemented)

- **Planning §11** job 7 of 8: reconcile payment / refund / payout provider
  states; the run **must be auditable**.
- The existing, already-approved provider-evidence model:
  - `payment_provider_events` — provider event log with the v1.2 lifecycle
    guard (INSERT must be `RECEIVED`; chain `RECEIVED → PROCESSING →
    PROCESSED`; `PROCESSED`/`REJECTED`/`IGNORED` terminal). The DEV mock
    provider identity is `OTHER`; result event types are
    `payment.confirmed`, `payment.failed`, `refund.succeeded`,
    `refund.failed`.
  - Payouts: the mock provider sets `provider_reference` on a successful
    (`PAID`) payout; the `PAID` payout immutability guard
    (`trg_00_payouts_paid_immutable_v1_4`) makes that reference part of the
    protected row.
  - Manual out-of-band refund reconciliation (`reconcile_refund`, OPS/ADMIN,
    proof required: source + reference + timestamp + actor) records
    `reconciliation_source/reference/reconciled_at/reconciled_by_user_id` on
    the refund row **instead of** a provider result event.

## 2. Recorded decisions (session instruction: most sensible defaults, noted here)

| Decision | Default chosen | Rationale |
|---|---|---|
| Trigger | `POST /api/v1/internal/jobs/provider-reconciliation`, **OPS/ADMIN** manual | Same convention as jobs 1/2/5/6 (no scheduler in DEV; recurring execution is R21). |
| **Reconciliation = verification, not mutation** | The job is a **read-only**, cluster-wide cross-check of the stored business states against the stored provider proof. It **makes no state changes** — it reports mismatches; corrections stay the manual paths already approved (job 2 reconciles stale open payments from proof and never auto-confirms; `reconcile_refund` applies out-of-band proof; payout processing is a deliberate OPS/ADMIN act). | Planning §11 pairs "reconcile … provider states" with "must be auditable" — a verification report with a full audit trail is the safest interpretation in DEV: an automated state-mutating reconciler would need new authority rules (who may force which transition) that are not in the approved documents, and the DEV mock provider cannot be polled, so there is no authoritative remote state to force. Detection + audit + existing manual correction paths together satisfy the requirement without inventing authority. |
| Checks — payments | `CONFIRMED` without a `PROCESSED payment.confirmed` proof → `MISSING_CONFIRMED_PROOF`; `FAILED` without a `PROCESSED payment.failed` proof → `MISSING_FAILED_PROOF`; an open (`INITIATED`/`PENDING`) payment that **does** carry a `PROCESSED` result proof → `PROOF_WITHOUT_STATE` (exactly the stale-pending state job 2 is designed to reconcile). Open payments without proof are reported as `in_flight`, not mismatches. | Those are the payment states with a defined provider proof; the other statuses (`NOT_STARTED`, `REFUND_PENDING`, `REFUNDED`, `PARTIALLY_REFUNDED`, `DISPUTED`) are driven by refund/booking flows whose evidence lives on the refund rows. |
| Checks — refunds | `SUCCEEDED` without a `PROCESSED refund.succeeded` proof **and** without reconciliation proof on the row → `MISSING_SUCCEEDED_PROOF`; `FAILED` without a `PROCESSED refund.failed` proof **and** without reconciliation proof → `MISSING_FAILED_PROOF`; `PROVIDER_PENDING` that already carries a `PROCESSED` result event → `PROOF_WITHOUT_STATE` (state not advanced despite proof). `REQUESTED`/`APPROVED`/`PROVIDER_PENDING` without a result event are normal in-flight states (`in_flight`). | `reconcile_refund` legitimately terminates refunds **without** a provider result event (it stores the reconciliation proof on the row) — the job treats `reconciliation_source IS NOT NULL` as valid evidence, so manually reconciled refunds are **not** false positives. |
| Checks — payouts | `PAID` without `provider_reference` → `MISSING_PROVIDER_REFERENCE` (the mock provider always sets one on success); `FAILED` **with** a `provider_reference` → `UNEXPECTED_PROVIDER_REFERENCE`; `PROCESSING` is reported as `in_flight` (mock execution is synchronous, so a persisted `PROCESSING` row is crash residue an operator should look at). | `provider_reference` is the payout domain's provider proof; the PAID-immutability trigger already protects it once set. |
| "Must be auditable" | Every run writes `ADMIN_ACTION` `RUN_PROVIDER_RECONCILIATION_JOB` (job flag, per-domain mismatch counts, up to 20 mismatch ids) + `ADMIN_ACCESS` `jobs_provider_reconciliation`; the **full** mismatch lists (id + status + issue) are returned in the response body. | Matches the job-trigger audit precedent (jobs 1/2/5/6); the report is the artifact the audit row summarizes. |

## 3. Implementation

- `backend/edutrust_api/services.py` — `run_provider_reconciliation_job`:
  single read-only transaction; three ordered full-table scans
  (`payments`, `refunds`, `payouts`) with correlated `EXISTS` proof checks;
  per-domain `checked` / `in_flight` / `mismatches` + `total_mismatches`;
  audit + security events.
- `backend/edutrust_api/views.py` — `internal_jobs_provider_reconciliation`
  (`@api_view(["POST"])`, `@require_roles("OPS", "ADMIN")`).
- `backend/edutrust_api/urls.py` — `internal/jobs/provider-reconciliation`.
- `frontend/app/admin/page.tsx` — 5th Jobs-card trigger
  **"Run provider reconciliation"** (OPS/ADMIN, logged in the page activity
  log), with a plain-language description of the verification-only behavior.
- `tests/test_jobs_provider_reconciliation_r15.py` — 4 tests (see §5).

### Response shape (200)

```json
{
  "data": {
    "payment": {"checked": 412, "in_flight": 3, "mismatches": [
      {"id": "…", "status": "CONFIRMED", "issue": "MISSING_CONFIRMED_PROOF"}
    ]},
    "refund":  {"checked": 57, "in_flight": 2, "mismatches": []},
    "payout":  {"checked": 9,  "in_flight": 0, "mismatches": []},
    "total_mismatches": 1
  },
  "request_id": "…"
}
```

## 4. What was explicitly NOT done (and why)

- **No state changes** — the job never updates `payments`/`refunds`/
  `payouts` (see §2). Auto-fixing is deliberately left to the approved manual
  paths.
- **No provider polling** — the DEV mock provider has no query API;
  reconciliation compares stored state against **stored** proof.
- **No scheduler / cron** — recurring execution is R21 infrastructure; all
  DEV jobs are manual OPS/ADMIN triggers.
- **Jobs 3/4/8** remain unimplemented per the workstream plan (job 3
  slot-generation is blocked on R9; job 8 cleanup is next).

## 5. Tests (4 new, all pass)

`tests/test_jobs_provider_reconciliation_r15.py`:

1. `test_clean_states_not_flagged_roles_and_audit` — a CONFIRMED payment with
   its `PROCESSED payment.confirmed` proof is **not** flagged; PARENT and
   SUPPORT get 403; OPS run 200; audit + security event each +1; response
   shape validated (three domains, `checked`/`in_flight`/`mismatches`,
   consistent total).
2. `test_payment_proof_mismatches_flagged` — a CONFIRMED payment whose proof
   event is removed → `MISSING_CONFIRMED_PROOF`; a payment flipped to FAILED
   without a `payment.failed` proof → `MISSING_FAILED_PROOF`.
3. `test_refund_mismatch_flagged_then_resolved_and_recon_proof_accepted` —
   full API refund flow (request → approve → PROVIDER_PENDING) with a
   `PROCESSED refund.succeeded` result event injected while the refund is
   still pending → `PROOF_WITHOUT_STATE`; advancing the state to match the
   proof clears it; a second refund terminated via the **manual
   reconciliation** fields (no result event) is **not** flagged
   (reconciliation proof accepted).
4. `test_payout_reference_mismatches_flagged` — an ELIGIBLE draft (created by
   job 6) marked PAID without a provider reference → `MISSING_PROVIDER_REFERENCE`;
   the same with the mock `provider_reference` set → not flagged.

Assertions are per-fixture (the job scans the whole cluster, so global
mismatch counts are not asserted — same convention as the job-6 tests).

## 6. Verification

- Job-7 tests: **4/4 pass** (fresh test cluster, `scripts/run_backend_tests.sh`
  pattern).
- Frontend: `npm run build` clean (static prerender, `/admin`).
- Full backend suite: see commit message (353 tests total after this change).
- Live smoke (DEV cluster): OPS trigger 200 on the running API; PARENT 403.

## 7. Files changed

- `backend/edutrust_api/services.py`
- `backend/edutrust_api/views.py`
- `backend/edutrust_api/urls.py`
- `frontend/app/admin/page.tsx`
- `tests/test_jobs_provider_reconciliation_r15.py` (new)
- `EduTrust_R15_Provider_Reconciliation_Job_Implementation_Report_v1.0.md` (this file)
- Runbook: internal-jobs section updated (5 of 8 jobs, test count 349 → 353)
