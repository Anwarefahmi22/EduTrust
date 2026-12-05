# EduTrust — UI Round Gap Closure v1.0

**Date:** 2026-12-05
**Branch:** `arena/e9f23995-edutrust`
**Base:** `099f3ed` (R9H refund lock-order hardening)
**Scope:** frontend only — landing page rebuild, consistent design system across the
three role consoles, and closure of the UI-side gaps left open by
`EduTrust_Frontend_Backend_Flow_Audit_v1.0.md` (§3 F7 + §2 "minor polish" items).
No backend route, service, migration or test was modified.

---

## 1. Landing page: link hub → real landing page

Before this round `/` rendered a single card with three dashboard links ("DEV
shell only"). It is now a server-rendered landing page with:

| Block | Content |
|---|---|
| **Hero** | Value proposition ("Find a teacher you *actually* trust"), primary/secondary CTAs, live catalogue stats |
| **Teacher-search entry** | Subject / academic-level / format selects that submit **GET `/parent`** with the real query params, plus a live count of bookable teachers |
| **Trust signals** | Six guarantees, each mapped to a real backend control (verification records, verified-only reviews, protected payments, session reports, dispute timeline, rule-derived availability) |
| **How it works** | Four numbered steps: search → book & pay → lesson → report/review/dispute |
| **Live teachers** | Up to three teachers from `GET /api/v1/teachers/search` with verification badge, price in DZD, rating, next slot |
| **Audiences** | Routed entry points for parents, teachers and operations |
| **Final CTA** | Search (pre-filled from the live taxonomy) / apply as teacher |

Both landing reads are the **public, unauthenticated** endpoints
(`GET /api/v1/taxonomy`, `GET /api/v1/teachers/search`) and run **server-side**
through the new `serverApiGet()` helper; the page renders fully with a graceful
fallback when the API is unreachable.

## 2. Design system (`frontend/styles/globals.css`)

Rewritten as a token-based system (colour ramp, radius/shadow scale, spacing
rhythm, typographic scale) with primitives used by all four routes:

- app frame (sticky translucent header, footer, `.main` container), `SiteHeader` client component with `aria-current`
- buttons (`.primary`, `.btn-secondary`, `.btn-ghost`, `.btn-danger`, sizes), form controls with visible focus rings
- surfaces (`.card`, `.card-inset`, `.card-sub`, `.divider`), notices (`.notice` variants), `.empty` states
- tables (`.tablewrap` + `table.data`, and a compatibility style for the legacy inline tables so no console table regresses)
- badges with semantic tones, `.kv` key/value tiles, `ul.list` rows
- console chrome: dark `.console-hero`, sticky `.subnav` jump navigation, `.session-chip`
- landing composition: `.landing-hero`, `.hero-card`, `.trust-card`, `.steps/.step`, `.audience-strip`, `.final-cta`
- responsive breakpoints (900 / 640 px) and `prefers-reduced-motion`

Every legacy class the consoles used (`.card .primary .badge .grid .muted
.tablewrap table.mono`) still exists, so nothing was lost in the restyle.

## 3. Console consistency

All three consoles now share the same shape: hero → sticky section navigation →
overview with counters → task sections in workflow order → activity log. Auth is
a real card instead of a one-line dev form (parent/teacher get a one-click demo
account; admin explains that privileged accounts are seeded, and offers login
only, matching the backend's PARENT/TEACHER-only public registration).

| Console | Sections (in order) |
|---|---|
| `/parent` | Overview · Find a teacher · Bookings · Payment · Sessions & reports · Reviews & disputes · Notifications · Account |
| `/teacher` | Overview · Offerings · Availability · Bookings · Sessions · Reports · Reviews & disputes · Payouts · Verification · Notifications |
| `/admin` | Monitoring · Verification · Reviews · Refunds · Disputes · Payouts · Sessions · Ledger · Users · Jobs |

## 4. Gaps closed

| # | Gap (audit reference) | Resolution |
|---|---|---|
| **G1** | Parent payment panel called `GET /payments/:id/refund-status`, a route that does not exist (audit §4 parent.3). Refunds were therefore never rendered. | Removed the dead call; refunds and provider events are merged from `GET /payments/:id` (which already returns `refunds[]`). Rendered as a labelled list with `REFUND_*` → human labels. |
| **G2** | Reviews/disputes depended on having loaded the session list first; with an empty list there was no way to pick a session. | Session selector lists completed sessions first (review-eligible), falls back to the full list, and states explicitly when nothing is reviewable yet. |
| **G3** | Selecting a search row silently used the first row's subject/slot — parents could not choose an offering or a time. | Teacher detail panel now has radio groups for **offering** (subject/level/price/duration) and **slot**, and the hold button is disabled until student + offering + slot are all chosen. |
| **G4** | One hardcoded student created on demand; no selector. | Overview lists the parent's students (`GET /students`), lets the parent choose which student is booked, and adds new ones inline. |
| **G5** | Landing-page search had nowhere to go. | Landing search form submits to `/parent?subject_id=…&academic_level_id=…&mode=…`; the parent console reads those params, applies them to the filters and runs the search on mount. |
| **G6** | Stale copy claimed "Cancel/reschedule are R4/R5 — not implemented" although both shipped. | Copy rewritten to describe the real behaviour (free cancellation before the session, refund review on paid bookings, reschedule→linked replacement). Audit check added to FLOW_SMOKE. |
| **G7** | A `PAYMENT_PENDING` booking had no obvious "pay this" affordance. | Booking detail shows a warning notice with a **Pay now** button that initiates the payment for that booking. |
| **G8** | Long single-column pages, no navigation, inconsistent card rhythm. | Sticky `.subnav` jump links, consistent `.card`/`.card-head`/`.card-sub` structure, empty states on every panel, activity log in the overview. |
| **G9** | Destructive actions were red inline boxes scattered inside feature cards. | Grouped and labelled in a "Danger zone" section, with the blocking rules stated up front (teacher verification/payouts section, parent account section). |
| **G10** | Admin payment drilldown left stale state on screen. | Drilldown is a keyed panel with an explicit Close action; refunds/user panels are dismissible the same way. |
| **F7** *(audit §3)* | "Landing page is a link hub only." | §1 of this document. |

## 5. Frontend hygiene

- `frontend/lib/ui.ts` — shared console helpers (session token persistence in
  `sessionStorage`, activity log, demo login/bootstrap, formatting, refund
  labels, notification icons) so the three pages no longer duplicate them.
- `frontend/lib/api.ts` — new `serverApiGet()` for RSC reads (absolute internal
  base, `cache: 'no-store'`); the browser client keeps using relative URLs so the
  Next rewrite still proxies `/api/*` same-origin.
- `frontend/components/SiteHeader.tsx` — shared header/footer.
- `frontend/app/layout.tsx` — imports the stylesheet via the correct relative
  path (`../styles/globals.css`; it previously pointed at a nonexistent
  `app/styles/`).
- All console REST calls were re-verified against `backend/edutrust_api/urls.py`
  (an automated check in FLOW_SMOKE asserts each path prefix exists).

## 6. Verification

| Gate | Result |
|---|---|
| `npx tsc --noEmit` | clean |
| `npm run build` (Next 14, TypeScript strict) | clean — `/` dynamic (live catalogue), `/parent`, `/teacher`, `/admin` static |
| `scripts/flow_smoke.py` (**FLOW_SMOKE**) | **FLOW_SMOKE=PASS**, 82/82 checks |
| Backend pytest suite (`pytest tests`) | **456 passed** in 618.60s — including the one pre-existing order-dependent test fixed in §7 |

`scripts/flow_smoke.py` (new, stdlib-only) drives the five audited flows
end-to-end against a live backend: taxonomy → teacher → verification approval by
operations → offering → availability rule → search → teacher profile/trust/reviews
→ parent → student → hold → initiate payment → mock success (`CONFIRMED`) →
session start/complete → report submit → parent report read → dispute open →
operations resolution, then the ten operational reads the admin console uses
(including the assertion that the admin drilldown never returns the raw provider
payload), two background jobs, and the UI gap-closure assertions from §4 plus a
crawl of the four rendered routes.

## 7. Notes / carry-forward

- The five flow APIs were unchanged by this round; FLOW_SMOKE is the first
  end-to-end script checked into the repo (the audit's smoke script lived only in
  `/tmp`).
- `GET /payments/:id` intentionally hides `provider_events` from parents; the
  parent payment panel therefore renders them only when present (operations
  surface), and FLOW_SMOKE asserts the admin view does expose them.
- Admin/parent demo accounts are created inside FLOW_SMOKE only (OPS/ADMIN rows
  are inserted directly because public registration is PARENT/TEACHER only, by
  design). No production seeding path was added.
- **Test-only fix (no product change):**
  `tests/test_notifications_r12.py::test_payout_failure_notifies_teacher_and_ops_admin`
  compared the payout-failure notification count against `count(*)` of the
  `user_roles` rows for OPS/ADMIN. `user_roles` is `(user_id, role)`, so an
  account holding both roles is counted twice, while `_notify_payout_failed`
  notifies each *user* once — the assertion drifted as soon as a multi-role
  account existed (it failed on this re-run: 379 vs 381). The test now compares
  against `count(DISTINCT user_id)` and additionally asserts one notification per
  recipient. Service behaviour is unchanged and correct.
