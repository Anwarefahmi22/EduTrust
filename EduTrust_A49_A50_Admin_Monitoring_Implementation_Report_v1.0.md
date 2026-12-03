# EduTrust — A-49 / A-50 Admin Monitoring Screens (UI + list data) — Implementation Report v1.0

**Date:** 2026-08-24
**Branch:** `arena/01a03280-edutrust`
**Scope:** the two approved admin monitoring screens from the High-Fidelity UI Design v1.0 —
**A-49 Booking Monitoring** and **A-50 Payment Monitoring** — backed by the R13 monitoring
reads, plus a preview-correctness fix so the dashboard is actually reachable from the
user's browser.

---

## 1. What was approved (and therefore implemented)

From `EduTrust_High_Fidelity_UI_Design_v1.0.md`:

- **A-49 — Booking Monitoring:** "Filterable table · Booking/payment/session/dispute columns ·
  Status badges. Ordinary list read does not need Event Ledger. Sensitive drilldown must be audited."
- **A-50 — Payment Monitoring:** "Payments table · Provider/status filters · Refund/reconciliation
  indicators. Raw provider payload hidden by default. Sensitive provider payload access must audit."

The R13 endpoints (`GET /admin/bookings`, `GET /admin/payments`, `GET /admin/payments/:id`)
already existed but did not yet satisfy the screen specs: the bookings list had no dispute
column, and the payments list had no provider/status filters and no refund/reconciliation
indicators. This slice closes that gap and ships the UI.

## 2. Backend changes

### 2.1 A-49 — active-dispute reference on the bookings list
`list_admin_bookings` (services.py) gains a `LEFT JOIN` on `edutrust.disputes` exposing
`dispute_id` / `dispute_status` for the **active** dispute of the booking
(`status IN ('OPEN','UNDER_REVIEW')`, most recent first). No dispute → both `null`.
Resolved/rejected/cancelled disputes are deliberately *not* shown in the monitoring column
(the column answers "does this booking need attention?"). Role matrix, filters, keyset
pagination, and audit (ADMIN_ACTION `READ_ADMIN_BOOKINGS` + ADMIN_ACCESS) are unchanged.

### 2.2 A-50 — provider/status filters + indicators on the payments list
`list_admin_payments` (services.py) now:

- Accepts `provider` and `status` query filters. Values are validated against the
  `payment_provider` (`CIB, EDAHABIA, CASH_PILOT, BANK_TRANSFER, OTHER`) and
  `payment_status` (`NOT_STARTED … DISPUTED`) enums; **unknown values are ignored**
  (no 500 from an enum cast), consistent with the R13 bookings-list "ignore unknown"
  convention.
- Adds A-50 indicators per row:
  - `refund_count` — number of refunds on the payment;
  - `latest_refund_status` — status of the most recent refund (`null` when none);
  - `has_reconciliation` — `true` when any refund carries a reconciliation record
    (`reconciliation_source IS NOT NULL`);
  - `raw_provider_payload_present` — **boolean only**.
- Cap remains 100, newest first; audit (ADMIN_ACTION `READ_ADMIN_PAYMENTS`) unchanged;
  role stays ADMIN (unchanged from the existing endpoint).

### 2.3 A-50 redaction — "raw provider payload hidden by default"
The raw provider payload (and normalized event payloads) are **never serialized** at list
level (presence boolean only) and remain never-returned at detail level (R13 redaction:
even OPS/ADMIN get `Limited/redacted`; `raw_provider_payload_present` /
`normalized_payload_present` booleans only). No new endpoint exposes the raw payload; an
audited raw-payload read is *not* implemented — "hidden by default" is the terminal
behavior in DEV. Sensitive drilldown (`GET /admin/payments/:id`) is the audited read
(ADMIN_ACTION `READ_PAYMENT_DETAIL` + ADMIN_ACCESS) and backs the drilldown on **both**
A-49 and A-50.

### 2.4 Views
`admin_payments` now passes `request.query_params` through. No URL changes; no schema
changes; no new enum/event values; no financial side effects.

## 3. Tests (new, in `tests/test_admin_monitoring_r13.py`)

| Test | Proves |
|---|---|
| `test_payments_list_indicators_and_redaction` | A-50 indicators track refund state (0 → 1 refund `PROVIDER_PENDING` → manual reconciliation flips `has_reconciliation`); raw payload present as boolean, key never serialized; list read audited exactly once |
| `test_payments_list_provider_and_status_filters` | provider/status filters narrow correctly (mock payments are provider `OTHER`); combined filters work; unknown values ignored (no 500) |
| `test_bookings_list_dispute_reference` | A-49 dispute column: no dispute → nulls; OPEN dispute → id+status; after admin resolve → nulls again |

The manual-reconciliation assertion honors the v1.3 trigger
(`MANUAL_RECONCILIATION` requires `reconciled_by_user_id`) by recording the acting admin.

## 4. Frontend (admin dashboard)

`frontend/app/admin/page.tsx` gains, per the approved screens:

- **A-49 — Booking Monitoring card:** status filter + Load; table with Booking #, Status,
  Parent, Student, Teacher, Subject, Payment (status + amount), Session, Dispute (active
  only) columns and status badges; per-row `detail` link → audited redacted payment
  drilldown.
- **A-50 — Payment Monitoring card:** provider + status filters + Load; table with Payment,
  Provider, Amount, Status, Booking, **Refunds** (count · latest status), **Reconciliation**
  (badge), **Provider payload** (`present (redacted)` / `none`) columns; per-row `detail`
  link → same audited drilldown.
- **Shared redacted drilldown panel** (shown after either drilldown): payment facts,
  booking summary, refunds, provider events — with explicit "payload present — NOT
  returned (redacted by default)" wording.
- `frontend/styles/globals.css`: minimal `table.mono` styles + `badge.danger`.
- Removed the redundant "Payments" count button from the Audit card (superseded by the
  A-50 table) and the now-unused `payments()` helper.
- Admin default login email set to the seeded `admin-dev@example.com` (password field
  already defaults to the dev password) so the dashboard logs in with one click in the
  preview.

`npm run build`: clean (7/7 routes).

## 5. Preview-correctness fix (recorded decision)

**Problem:** the frontend called `http://localhost:8000` directly from browser code. The
user's browser is *not* the sandbox, so the live preview's API calls would fail.

**Fix (most sensible default):**
- `frontend/lib/api.ts`: `API_BASE_URL` is now **relative by default** (`''`), i.e. the
  browser calls same-origin `/api/v1/...`. Set `NEXT_PUBLIC_API_BASE_URL` to a full origin
  only for a separate backend host.
- `frontend/next.config.mjs`: Next.js **rewrite** proxies `/api/:path*` →
  `${BACKEND_PROXY_TARGET:-http://localhost:8000}/api/:path*` server-side (the proxy runs
  inside the sandbox, so localhost is correct there). Works for `npm run dev` and the
  standalone production server alike.
- `backend/edutrust/settings.py`: default `ALLOWED_HOSTS` now includes the sandbox preview
  wildcard `*.e2b.app` so a direct backend preview origin is also accepted (the primary
  dashboard preview works via the proxy regardless).

**Verified in the live preview:** `/admin` 200; same-origin `/api/v1/auth/login`,
`/api/v1/admin/bookings` (dispute fields present), `/api/v1/admin/payments?status=CONFIRMED`
(all rows CONFIRMED, indicators present), and the redacted `/api/v1/admin/payments/:id`
(`raw_provider_payload_present: true`, raw key absent) all succeed through the frontend
origin.

## 6. Verification

- Full backend suite: **320 passed** (536.31s) — 317 prior + 3 new A-49/A-50 tests, no
  regressions.
- R13 file alone: 10/10.
- Frontend build: clean (7/7 routes); `/admin`, `/parent`, `/teacher` all 200 on the
  standalone server; proxy round-trip verified (section 5).

## 7. Still open (not claimed here)

- **Notification worker / delivery model** (R15/R16): in-app `PENDING → SENT` +
  `send-pending` trigger, external channels (OPS-POL-009) — remains the next unblocked
  slice alongside A-53/A-54 refund-reconciliation & dispute admin screens if monitoring
  work continues.
- A-51 Refund Queue / A-53 Refund Reconciliation / A-54-55 Dispute admin screens: not in
  this slice (the VS8 refund operations + VS9 dispute resolution cards already cover the
  operational actions; dedicated A-5x table screens are a separate UI pass).
- An audited raw-provider-payload read: not approved, not implemented; "hidden by default"
  is terminal in DEV.
