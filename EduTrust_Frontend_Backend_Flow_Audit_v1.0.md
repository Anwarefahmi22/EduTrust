# EduTrust — Frontend × Backend Flow Audit v1.0

**Date:** 2026-08-24
**Branch:** `arena/01a03280-edutrust`
**Scope:** audit of the 4-page DEV frontend (`/`, `/parent`, `/teacher`,
`/admin`) against the implemented backend surface (60+ routes), focused on
the five named user flows — **search, book, pay, session report,
disputes** — followed by the frontend work that closes the gaps (this
commit).

---

## 1. Method

Every route in `backend/edutrust_api/urls.py` was mapped to the frontend
calls in `frontend/app/{admin,parent,teacher}/page.tsx` (`lib/api.ts`
helper; `/api/*` proxied same-origin by `next.config.mjs`). A flow counts
as covered only if the UI both calls the endpoint **and renders** its data
(a button that only logs a count is not coverage).

## 2. Coverage matrix (the five named flows)

| Flow | Backend surface | Parent | Teacher | Admin | Verdict before this commit |
|---|---|---|---|---|---|
| **Search** | `GET /teachers/search` (filters subject_id/academic_level_id/mode; rows carry teacher + subject + slot + trust metrics), `GET /teachers/match`, `GET /teachers/:id` (public profile + subjects + available slots), `GET /teachers/:id/trust-profile`, `GET /teachers/:id/reviews` | one hardcoded `?mode=ONLINE` button, auto-picks first row; no filter form; no row selection; no teacher detail / trust / reviews views | — | — | **PARTIAL** (search UX missing) |
| **Book** | `POST /bookings/hold`, `GET /bookings`, `GET /bookings/:id` (+refund_summary), `POST /bookings/:id/confirm` (OPS). *(cancel/reschedule are R4/R5 — not implemented)* | hold ✓; history logs a count only; no rows/detail | bookings logs a count only | `GET /admin/bookings` monitoring ✓ | **PARTIAL** (no rendered booking lists/details; teacher side empty) |
| **Pay** | `POST /payments/initiate`, `GET /payments/:id`, `mock/succeed`, `mock/fail`, `POST /payments/:id/refund` (OPS/ADMIN), admin payments + refunds + redacted drilldown | initiate + mock ✓; refund status as one text line; payment detail not rendered | — | monitoring + refunds + drilldown ✓ | **Parent PARTIAL**, admin complete |
| **Session report** | `GET /sessions`, `GET /sessions/:id`, `start/complete/no-show`, `POST/GET/PATCH /sessions/:id/report` | view session/report log-only | lifecycle + submit + R14 PATCH ✓, but no session/report **view**; sessions list is a count | sessions list is a count; no report viewer | **PARTIAL** (report content never rendered for anyone) |
| **Disputes** | `POST/GET /disputes`, `GET /disputes/:id` (incl. linked_refunds), `GET /admin/disputes`, `POST /admin/disputes/:id/resolve` | open/list/detail ✓ | list/detail ✓ | list + resolve (VS9) ✓ | **COVERED** (minor polish only) |

## 3. Audit findings beyond the five flows

| # | Finding | Severity | Action in this commit |
|---|---|---|---|
| F1 | **No taxonomy endpoint**: `teachers/search` filters take `subject_id`/`academic_level_id` UUIDs, but no route lists subjects/academic_levels — filters are unusable (teacher page even says "configure subject IDs from seeded taxonomy"). | HIGH (blocks search filters) | Added `GET /api/v1/taxonomy` (public; subjects + academic_levels with id/code/names) |
| F2 | **R9 availability rules have no UI** — the teacher-side supply loop (rules → generated slots → parent booking) is invisible. | HIGH | Rules CRUD card on `/teacher` (create/list/update/deactivate) |
| F3 | Teacher slots: `GET /teachers/availability/slots` + `block/unblock` unused. | MED | Slots table with block/unblock on `/teacher` |
| F4 | `GET /admin/ledger/transactions` + detail unused (pay/audit story). | MED | Ledger card on `/admin` |
| F5 | Contract `GET /availability/search` (API §10.2) is **not implemented** in the backend; `teachers/search` covers the need (rows embed `slot_id`). | INFO | Noted; no backend change (search rows are the approved mechanism) |
| F6 | Booking cancel / reschedule (API §11): **both implemented** — R4 `POST /bookings/:id/cancel` and R5 `POST /bookings/:id/reschedule` (cancel + linked new booking, §11.7 option 1) with UI on all three pages (`EduTrust_R4_Cancellation_Implementation_Report_v1.0.md`, `EduTrust_R5_Reschedule_Implementation_Report_v1.0.md`). | INFO | shipped |
| F7 | Landing page is a link hub only (acceptable for the DEV shell). | INFO | unchanged |

## 4. Built in this commit (gap closure)

**Parent (`/parent`)** — the five flows end-to-end:
1. **Search:** filter form (mode / subject / level from `GET /taxonomy`),
   rendered results table with row selection, and a **teacher detail
   panel** (profile + subjects + next slots + trust profile + public
   reviews), with "use this teacher/slot" wiring into booking.
2. **Book:** booking history **table** + booking detail panel (status,
   times, price, refund summary).
3. **Pay:** payment detail panel (status — note the API's terminal success
   is `CONFIRMED`, not `SUCCEEDED`; amounts, provider, provider events
   redacted server-side, refunds merged from `GET /payments/:id/refund-status`
   with parent-facing labels) beside the mock controls.
4. **Session report:** sessions table → session detail + **full report
   rendering** (topics, skills, participation, observations, homework,
   revision, objectives, progress indicator + progress events).
5. **Disputes:** detail timeline polish (opened/resolved dates).

**Teacher (`/teacher`)** — the supply side of the flows:
1. **Availability rules** CRUD card (R9 endpoints, F2).
2. **Slots** table with block/unblock (F3).
3. Subject picker from taxonomy (F1) + subjects list; bookings and
   sessions **tables**; session detail + report **view** next to the
   existing lifecycle/report forms.

**Admin (`/admin`)** — the operational side of the flows:
1. **Session & report viewer** (feeds the dispute workflow).
2. **Ledger** transactions + detail card (F4).
3. Sessions list rendered as rows.

**Backend:** `GET /api/v1/taxonomy` only (services + view + URL + tests).
Everything else is frontend against the existing surface.

## 5. Testing

- `tests/test_taxonomy_endpoint.py` (new, 2 tests): public access + shape
  (active rows, id/code/name keys) and active-only filtering (with
  self-cleanup — plain-function tests run in autocommit).
- Frontend: `npm run build` clean (TypeScript strict), three builds during
  development; all four routes prerender with the new flow panels.
- Full backend suite: first run 365 passed / 1 failed — the failure was the
  taxonomy test's own leftover row colliding on a unique code (fixture bug,
  no product defect); test rewritten collision-proof + self-cleaning, module
  re-verified 2/2, full suite re-run clean: **366 passed in 636.04s
  (0:10:36)**.
- Live smoke on the DEV deployment (`/tmp/flowsmoke.py`, **FLOW_SMOKE=PASS**):
  taxonomy 200 public (2273 subjects / 2281 levels); parent search with
  filter + fallback rows=50; teacher profile + trust-profile + reviews 200;
  hold → booking detail → payment initiate → mock success (`CONFIRMED`) →
  payment detail → sessions list → session detail → report read (404 on a
  fresh scheduled session renders as "no report yet" in the UI). The built
  pages serve all four routes on :3000 with the new flow panels
  ("Find a teacher", "Availability rules (R9)", "Session & report viewer",
  "Ledger transactions" verified in the built chunks).
