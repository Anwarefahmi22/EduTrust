# EduTrust — DEV Runbook v1.0

How to run the EduTrust DEV product end-to-end locally (backend + frontend + database)
and walk the complete parent journey. **DEV mock only: real payment, real refund, real
payout, and production exposure are all forbidden.**

---

## 1. Prerequisites

- Python 3.11, Node.js 22
- PostgreSQL 14+ with the extensions `pgcrypto`, `citext`, `btree_gist`
  (for the automated test environment these are built into the `pgserver` wheel — see
  `scripts/run_backend_tests.sh`; the suite is self-contained)
- A venv: `python3 -m venv .venv && .venv/bin/pip install -r backend/requirements.txt`

## 2. Database

```bash
export DATABASE_URL=postgresql://<user>:<pass>@localhost:5432/edutrust_dev
python scripts/run_migrations.py
```

The runner executes the approved chain in order: 001 v1 → 002 v1.1 → 003 v1.2
(RECONSTRUCTED DRAFT) → 004 v1.3 → 005 v1.4 → 006 v1.5. Never edit migrations.

## 3. Backend

```bash
export DATABASE_URL=postgresql://<user>:<pass>@localhost:5432/edutrust_dev
export APP_ENV=development DEBUG=true
export SECRET_KEY=dev-only-django-secret-change-me
export JWT_SECRET=dev-only-jwt-secret-with-at-least-32-bytes
export MOCK_PAYMENT_PROVIDER_ENABLED=true
export REAL_PAYMENT_ENABLED=false REAL_PAYOUT_ENABLED=false
python backend/manage.py runserver 0.0.0.0:8000
```

Health: `GET http://localhost:8000/health`. API base: `/api/v1`.

### Seeding ADMIN/OPS accounts (manual — public registration is PARENT/TEACHER only)

```bash
python - <<'EOF'
import os, django
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "edutrust.settings")
import sys; sys.path.insert(0, "backend")
django.setup()
from edutrust_api.services import fetchone, execute, hash_password
uid = fetchone("INSERT INTO edutrust.users (full_name, email, password_hash) VALUES ('Dev Admin','admin-dev@example.com',%s) RETURNING id::text", [hash_password("StrongPassword123!")])
execute("INSERT INTO edutrust.user_roles (user_id, role) VALUES (%s, 'ADMIN')", [uid["id"]])
print("admin-dev@example.com / StrongPassword123! (ADMIN)")
EOF
```

(Repeat the pattern for an `OPS` role if needed.)

## 4. Frontend

```bash
cd frontend
npm install
npm run dev          # http://localhost:3000  (proxies /api/* to the backend)
```

**API routing (preview-correct):** the browser talks to the *same origin* and the
Next.js server proxies `/api/*` to the backend (see `frontend/next.config.mjs` →
`rewrites`). `NEXT_PUBLIC_API_BASE_URL` defaults to empty (relative); the proxy target
defaults to `http://localhost:8000` and can be overridden with
`BACKEND_PROXY_TARGET=http://host:port`. Set `NEXT_PUBLIC_API_BASE_URL` to a full origin
only when running the frontend against a separate backend host. The backend's default
`ALLOWED_HOSTS` includes `*.e2b.app` **and** `.e2b.app` so the sandbox
live-preview origin is accepted (Django ≥5.2 `is_same_domain()` only treats a
leading-dot pattern as a subdomain wildcard — both spellings are listed for
cross-version safety).

Screens: `/parent` (parent journey dashboard), `/teacher` (teacher dashboard),
`/admin` (admin/OPS dashboard). Production build: `npm run build`
(`output: 'standalone'`).

## 5. The complete parent journey (who does what)

**Teacher (register as TEACHER — public API)**
1. `POST /api/v1/teachers/me` (PATCH: bio, teaching_modes) — profile
2. `POST /api/v1/teachers/subjects` — subject + level + price (DZD)
3. `POST /api/v1/teachers/availability/slots` — future slot (ONLINE/IN_PERSON)
4. `POST /api/v1/teachers/verifications` — IDENTITY (documents are synthetic DEV tokens)
5. After the session: `POST /api/v1/sessions/:id/start` → `/complete` → `/report`
   (the report is required before the session is payout-eligible)

**Admin/OPS (seeded account)**
1. `GET /api/v1/admin/teachers/pending-verification` →
   `POST /api/v1/admin/teachers/:id/verify` — teacher becomes `IDENTITY_VERIFIED`
2. `GET /api/v1/admin/reviews` → `POST /api/v1/admin/reviews/:id/moderate`
   (FLAG / HIDE / RESTORE / REMOVE — REMOVE is ADMIN-only)
3. `GET /api/v1/admin/disputes` → `POST /api/v1/admin/disputes/:id/resolve`
   (actions include FULL_REFUND / PARTIAL_REFUND, which nests a VS8 refund create;
   SAFETY disputes require ADMIN)
4. `POST /api/v1/admin/refunds/:id/approve` (actor supplies the
   teacher/platform allocation; must sum to approved) →
   `POST /api/v1/admin/refunds/:id/mock/succeed`
5. `POST /api/v1/admin/payouts/process` `{teacher_id, session_ids}` — MANUAL_OPS/MOCK
   payout to PAID with posted ledger

**Parent (register as PARENT — public API)**
1. `POST /api/v1/students`
2. `GET /api/v1/teachers/search?subject_id=…&mode=ONLINE` — every row carries
   `verification_status`; the parent dashboard prefers verified teachers
3. `POST /api/v1/bookings/hold` (Idempotency-Key) → slot HELD, booking HELD
4. `POST /api/v1/payments/initiate` `{booking_id, provider: "OTHER"}` (mock)
5. `POST /api/v1/payments/:id/mock/succeed` — booking BOOKED, session SCHEDULED
6. After the session completes: `POST /api/v1/sessions/:id/review` — verified review
   (one per session; eligibility is server-checked)
7. If something goes wrong: `POST /api/v1/disputes` (participant only; one active
   dispute per interaction; SAFETY auto-priority 1)
8. `GET /api/v1/payments/:id` — refund status labels when refund activity exists

## 6. Verification matrix (all green at `arena/01a03280-edutrust` R9H round)

```bash
./scripts/run_backend_tests.sh                 # 456 passed (0 failed, 0 skipped)  [A-49/A-50: +3, R15 worker: +5, R10: +4, R15 hold-expiry: +3, R14: +3, R15 payment-timeout: +5, R16 trust-metrics: +4, R15 payout-eligibility: +5, R15 provider-reconciliation: +4, R15 cleanup: +4, R9 rules: +4, R15 slot-generation: +3, Frontend flow audit taxonomy: +2, R4 cancellation: +14, R5 reschedule: +10, R8 parent completion: +8, R9 teacher-subjects: +8, R2 dispute completion: +15, R10M user management: +12, R-AD account deletion: +14, R5CS active-bookings confirmation: +7, R9H refund lock-order hardening: +2]  # run with the live DEV API stopped — shared-DB traffic can flake single tests (R9 round finding); refund deadlock race FIXED in R9H (consistent payment->refund lock order)
python tests/e2e_product_flow.py               # 71/71  — full parent journey
python tests/e2e_refund_lifecycle.py           # VS8 refund lifecycle
python tests/e2e_dispute_resolution.py         # VS9 dispute resolution
python tests/e2e_auth_completion.py            # VS10/R6 auth completion
python tests/e2e_student_completion_management.py          # R7-A
python tests/e2e_student_completion_passport_permissions.py # R7-B
cd frontend && npm run build                   # 7/7 routes
```

(Each E2E spins up its own isolated temporary PostgreSQL cluster — no shared state.)

## 7. Owner-decided behavior: refund → booking transition (implemented 2026-08)

A FULL refund that fully SUCCEEDs transitions the booking to `REFUNDED` and releases
its slot (existing `trg_bookings_sync_slot_status` trigger) **when the session has not
factually occurred** (unfulfilled flow: booking `BOOKED`, session `SCHEDULED`/
`NO_SHOW_*`). A partial refund never transitions the booking. A post-session full
refund (session `STARTED`/`COMPLETED`) keeps the booking `COMPLETED` — the approved
Addendum v1.1 §5.5 forbids `COMPLETED → REFUNDED` when the session factually occurred.
See `EduTrust_Refund_Booking_Transition_Implementation_Report_v1.0.md`.

## 8. Open items (owner decisions — NOT implemented)

- **R4 booking cancellation:** NOT_READY — owner blockers D1 (deadline policy),
  D3 (teacher policy), D10 (error-convention conflict) remain open (D2 "refund
  trigger" was resolved by the decision above).
- **Parent-initiated refund requests:** refunds are created by OPS/ADMIN only (VS8);
  the parent path is dispute → admin resolution. A direct parent request endpoint is
  not approved.
- **Slot re-usability after a post-session full refund:** the booking (and slot) keep
  their factual `COMPLETED`/`BOOKED` state per Addendum §5.5; releasing the slot in
  that case would be a new owner decision.
