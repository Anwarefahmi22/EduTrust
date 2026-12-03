# EduTrust — Product Flow E2E Report v1.0

**Purpose:** Verify that the complete parent journey works end-to-end against the live DEV
API (continuous development milestone toward a working product): parent finds a **verified**
teacher → books → pays in mock mode → session completes → review and dispute paths work,
with payout and refund included.
**Status:** PASS — 71/71 checks
**Script:** `tests/e2e_product_flow.py` (standalone, established E2E pattern)

---

## 1. Runtime Environment (fresh, isolated)

```text
Database:   temporary PostgreSQL 16.2 cluster (pgserver wheel; PGXS-built
            pgcrypto/citext/btree_gist), initdb trust auth, socket-only, port 55501
Migrations: scripts/run_migrations.py — full approved chain, unmodified:
            001 v1 → 002 v1.1 → 003 v1.2 RECONSTRUCTED DRAFT → 004 v1.3 → 005 v1.4
Backend:    python backend/manage.py runserver 127.0.0.1:8113
            APP_ENV=development DEBUG=true
            MOCK_PAYMENT_PROVIDER_ENABLED=true REAL_PAYMENT_ENABLED=false REAL_PAYOUT_ENABLED=false
Seed:       one subject (MATH-*), one academic level (BAC-*), ADMIN + OPS users
            (password-hashed, inserted outside public registration — established convention)
            All other actors (2 teachers, 2 parents) created through the public API.
```

No real payment provider, no real payout, no credentials, no production exposure.

## 2. Scenario Chain (actual execution)

```text
P1_VERIFIED_TEACHER_ONBOARDING (PASS)        [VS7]
  teacher registers -> profile + subject (2000.00 DZD) + slot via public API
  IDENTITY verification submitted (synthetic document) -> profile SUBMITTED
  admin pending list shows the teacher -> admin approves -> IDENTITY_VERIFIED
  public profile + trust-profile expose verification_status/identity_verified
  TEACHER_VERIFIED event written exactly once

P1b_CONTROL_UNVERIFIED_TEACHER (PASS)        [VS7]
  second teacher, same subject, no verification -> UNVERIFIED, identity_verified=false

P2_PARENT_FINDS_VERIFIED_TEACHER (PASS)
  parent registers, creates student
  GET /teachers/search?subject_id -> both teachers listed, each with a bookable slot,
  teacher_subject, price, and verification_status (IDENTITY_VERIFIED vs UNVERIFIED)

P3_BOOKING_AND_MOCK_PAYMENT (PASS)           [VS1/VS2]
  hold -> 201 booking HELD; slot HELD in DB
  second parent holds same slot -> 409 BOOKING_SLOT_UNAVAILABLE (no double-sell)
  payment initiate (provider OTHER) -> 201 PENDING; booking PAYMENT_PENDING
  mock/succeed -> payment CONFIRMED, booking BOOKED, session SCHEDULED
  payment ledger: exactly 3 entries (clearing debit, teacher payable, platform
  commission), balancing to zero
  PAYMENT_CONFIRMED + BOOKING_CONFIRMED events written

P4_SESSION_COMPLETION (PASS)                 [VS3]
  teacher starts session -> STARTED; completes -> COMPLETED / PRESENT
  booking auto-synced BOOKED -> COMPLETED by DB trigger
  teacher session report created (topics/skills/participation/objectives)
  REPORT_CREATED event + student progress events written

P5_REVIEW_AND_MODERATION (PASS)              [VS4/VS6]
  parent review -> 201 verified (is_verified=true, VISIBLE)
  duplicate review -> 409 DUPLICATE_REVIEW
  public /teachers/:id/reviews shows the review (no student data)
  admin list contains it; OPS FLAG -> public list excludes it;
  OPS RESTORE -> public list shows it again

P6_PAYOUT (PASS)                             [VS5]
  OPS processes payout for the completed+reported session -> PAID, one item,
  ledger POSTED; teacher payout list contains it
  PAYOUT_ELIGIBLE + PAYOUT_PROCESSED events written

P7_DISPUTE_RESOLUTION_AND_REFUND (PASS)      [VS4/VS9/VS8]
  second booking (slot B) paid in mock mode -> session SCHEDULED
  parent opens PAYMENT_REFUND dispute (priority 3) -> OPEN
  duplicate active dispute on same booking -> 409 DUPLICATE_DISPUTE
  OPS admin list contains the OPEN dispute
  OPS resolves FULL_REFUND -> dispute RESOLVED + refund REQUESTED (nested VS8 create)
  refund approve (allocation actor-supplied) -> PROVIDER_PENDING, payment REFUND_PENDING
  mock refund success -> refund SUCCEEDED, payment REFUNDED
  terminal DB states verified; REFUND_SUCCEEDED + PAYMENT_REFUNDED events written
  full refund released booking B (REFUNDED) + slot B (AVAILABLE) — owner decision
  (unfulfilled flow, Addendum 5.4); session B remains factual SCHEDULED
  no in-app notification for a SUCCEEDED refund (R12 scope boundary)

P7b_PARTIAL_REFUND_NO_BOOKING_TRANSITION (PASS)
  third booking (control teacher, 1800.00) paid in mock mode
  OPS partial refund 500.00 -> REQUESTED (PARTIAL) -> approve -> provider success
  payment PARTIALLY_REFUNDED; booking stays BOOKED, slot stays BOOKED (Addendum 5.3)
  no in-app notification for a SUCCEEDED partial refund (R12 scope boundary)

P8_LEDGER_AND_SANITY (PASS)
  entire ledger balanced (total debit = total credit)
  event ledger contains: USER_REGISTERED, BOOKING_CREATED, PAYMENT_CONFIRMED,
  SESSION_COMPLETED, REVIEW_CREATED, TEACHER_VERIFIED, PAYOUT_PROCESSED,
  DISPUTE_OPENED, DISPUTE_RESOLVED, REFUND_SUCCEEDED
  server runtime env: REAL_PAYMENT_ENABLED=false, REAL_PAYOUT_ENABLED=false,
  MOCK_PAYMENT_PROVIDER_ENABLED=true
```

## 3. Findings

1. **Payout is report-gated (by design, confirmed at runtime).** A completed session is
   payout-ineligible with reason `NO_SESSION_REPORT` until the teacher creates the session
   report (`POST /sessions/:id/report`). The product flow therefore includes the report step
   (P4) before payout (P6). No code change — behavior matches the approved VS3/VS5
   eligibility rules.
2. **RESOLVED by owner decision (2026-08):** a fully **SUCCEEDED** full refund now
   transitions the booking to `REFUNDED` and releases its slot via the existing
   `trg_bookings_sync_slot_status` trigger (unfulfilled flow — session not
   `STARTED`/`COMPLETED`); a partial refund does NOT transition the booking. For
   post-session full refunds the approved Addendum v1.1 §5.4/§5.5 distinguishes: the
   booking keeps its factual `COMPLETED` state (forbidden `COMPLETED → REFUNDED` when the
   session factually occurred). See
   `EduTrust_Refund_Booking_Transition_Implementation_Report_v1.0.md`. The E2E now asserts
   the new behavior (P7) and the partial-refund non-transition (P7b).
3. **Missing per-slice E2E scripts for VS4–VS7 (pre-existing gap).** VS4/VS5/VS6/VS7 have
   E2E *reports* but no committed `tests/e2e_*.py` scripts (VS8/VS9/VS10/R7-A/R7-B do).
   The new `tests/e2e_product_flow.py` now provides a committed, runnable E2E that exercises
   the VS4 (review + dispute), VS5 (payout), VS6 (moderation), and VS7 (verification) paths
   inside the full journey.

## 4. Companion Verification (same tree)

```bash
./scripts/run_backend_tests.sh
# 287 passed in 578.37s (0 failed, 0 skipped) — fresh isolated cluster
```

## 5. Reproduce

```bash
PG_BIN=<pg bin dir> PATH=<venv>:<pg bin dir>:$PATH python tests/e2e_product_flow.py
# PRODUCT_FLOW_E2E=PASS, 61/61 checks
```

Strict boundaries (unchanged): real payment forbidden, real refund forbidden, real payout
forbidden, production forbidden.
  teacher in-app notification created (IN_APP/TEACHER_VERIFIED/PENDING,
  approved copy — R12 in-app core)
  control (unverified) teacher has no in-app notifications
