import Link from 'next/link'
import { serverApiGet } from '../lib/api'

// ---------------------------------------------------------------------------
// Landing page (UI round). Public route: reads only the unauthenticated surface
// — GET /api/v1/taxonomy and GET /api/v1/teachers/search (both
// @authentication_classes([])). Server-rendered so the page is real content
// (value proposition, trust signals, how it works, teacher-search entry), not a
// link hub; if the backend is unreachable the page still renders and the
// search entry falls back to free-text filters on /parent.
// ---------------------------------------------------------------------------

type Option = { id: string; code: string; name?: string | null; name_fr?: string | null }
type Taxonomy = { subjects: Option[]; academic_levels: Option[] }

const VERIFIED_STATUSES = ['IDENTITY_VERIFIED', 'QUALIFICATION_REVIEWED']
const CARD_TEACHERS = 3

type SearchRow = {
  teacher_id: string
  public_name: string
  verification_status: string
  subject_code: string
  academic_level_code: string
  price_amount: string
  currency: string
  verified_rating: string | null
  review_count: number
  completed_sessions_count: number
  starts_at: string
  mode: string
}

function label(o: Option) {
  return o.name_fr || o.name || o.code
}

function initials(name: string) {
  return name.split(/\s+/).slice(0, 2).map((p) => p[0]?.toUpperCase() ?? '').join('')
}

function when(iso: string) {
  // Stable, locale-independent rendering (no server/client hydration mismatch).
  return String(iso).replace('T', ' ').slice(0, 16)
}

async function loadPublic() {
  try {
    const tax = (await serverApiGet<{ data: Taxonomy }>('/api/v1/taxonomy'))?.data
    const subjects = (tax?.subjects || []).slice(0, 60)
    const levels = (tax?.academic_levels || []).slice(0, 60)
    let rows: SearchRow[] = []
    try {
      const res = await serverApiGet<{ data: SearchRow[] }>('/api/v1/teachers/search?mode=ONLINE')
      rows = res?.data || []
    } catch {
      rows = []
    }
    return { subjects, levels, rows, online: true }
  } catch {
    return { subjects: [] as Option[], levels: [] as Option[], rows: [] as SearchRow[], online: false }
  }
}

export default async function LandingPage() {
  const { subjects, levels, rows, online } = await loadPublic()
  // Browse results for a real visitor; the tutorial links (what the "Try" links
  // in the hero card target) are appended as static query params instead.
  const featured = rows.slice(0, CARD_TEACHERS)
  const verified = rows.filter((r) => VERIFIED_STATUSES.includes(r.verification_status))
  const firstSubject = subjects[0]
  const firstLevel = levels[0]
  const searchHref = firstSubject
    ? `/parent?subject_id=${firstSubject.id}${firstLevel ? `&academic_level_id=${firstLevel.id}` : ''}`
    : '/parent'

  return (
    <>
      {/* ---------------------------------------------------------------- hero */}
      <section className="landing-hero">
        <div className="landing-hero-grid">
          <div>
            <span className="eyebrow">Verified tutoring · Algeria</span>
            <h1 className="display">
              Find a teacher you can <em>actually</em> trust.
            </h1>
            <p className="lede">
              EduTrust is the tutoring marketplace built on proof instead of promises: every teacher is
              identity-checked, every price is fixed before you book in DZD, lessons end with a structured
              report, and payments are protected until the lesson is confirmed.
            </p>
            <div className="cta-row">
              <Link className="primary btn btn-lg" href="/parent">
                Find a teacher
              </Link>
              <Link className="btn btn-lg btn-secondary" href="/teacher">
                Teach on EduTrust
              </Link>
            </div>
            <div className="hero-stats">
              <div className="hero-stat">
                <strong>{online && subjects.length ? `${subjects.length}` : 'Multi'}</strong>
                <span>subjects covered by the catalogue</span>
              </div>
              <div className="hero-stat">
                <strong>DZD</strong>
                <span>fixed price agreed before you book</span>
              </div>
              <div className="hero-stat">
                <strong>{online && rows.length ? `${rows.length}` : 'Verified'}</strong>
                <span>{online && rows.length ? 'teachers with an open slot now' : 'identity-checked teachers only'}</span>
              </div>
            </div>
          </div>

          {/* teacher-search entry — the landing page's primary conversion path */}
          <div className="hero-card" id="search">
            <h2>Start with what your child needs</h2>
            <form className="landing-search" action="/parent" method="get">
              <div>
                <label htmlFor="subject_id">Subject</label>
                <select id="subject_id" name="subject_id" defaultValue={firstSubject?.id ?? ''} disabled={!subjects.length}>
                  {subjects.length === 0 && <option value="">Subject list unavailable</option>}
                  {subjects.map((s) => (
                    <option key={s.id} value={s.id}>{s.code} — {label(s)}</option>
                  ))}
                </select>
              </div>
              <div>
                <label htmlFor="academic_level_id">Academic level</label>
                <select id="academic_level_id" name="academic_level_id" defaultValue={firstLevel?.id ?? ''} disabled={!levels.length}>
                  {levels.length === 0 && <option value="">Level list unavailable</option>}
                  {levels.map((l) => (
                    <option key={l.id} value={l.id}>{l.code} — {label(l)}</option>
                  ))}
                </select>
              </div>
              <div>
                <label htmlFor="mode">Format</label>
                <select id="mode" name="mode" defaultValue="ONLINE">
                  <option value="ONLINE">Online</option>
                  <option value="IN_PERSON">In person</option>
                  <option value="HYBRID">Hybrid</option>
                </select>
              </div>
              <button className="primary btn" type="submit">Search verified teachers</button>
            </form>
            <p className="hint" style={{ marginTop: 12 }}>
              {online
                ? `Live catalogue: ${rows.length} teacher${rows.length === 1 ? '' : 's'} with an open slot right now.`
                : 'Catalogue syncing — you can still search by keyword inside the parent console.'}
            </p>
          </div>
        </div>
      </section>

      {/* ------------------------------------------------------- trust signals */}
      <section className="section" id="trust">
        <div className="section-head">
          <span className="eyebrow" style={{ color: 'var(--trust-blue-700)' }}>Why families trust EduTrust</span>
          <h2>Trust you can inspect, not trust you have to assume</h2>
          <p>
            Each control below maps to a real backend guarantee: verification records, trust metrics,
            priced offerings, session reports and protected payment states.
          </p>
        </div>
        <div className="grid-3">
          <article className="trust-card">
            <div className="trust-icon" aria-hidden="true">🪪</div>
            <h3>Identity &amp; qualification checks</h3>
            <p>Teachers are reviewed by operations before they appear: identity documents and qualifications are approved in a recorded verification trail.</p>
          </article>
          <article className="trust-card">
            <div className="trust-icon" aria-hidden="true">📊</div>
            <h3>Verified ratings only</h3>
            <p>Reviews can only be written for a completed, paid session — so a rating is a record of a real lesson, not a marketing claim.</p>
          </article>
          <article className="trust-card">
            <div className="trust-icon" aria-hidden="true">🔒</div>
            <h3>Protected payments in DZD</h3>
            <p>You book a hold, pay the fixed price, and the lesson is only confirmed when the payment resolves. Refunds follow a reviewed, auditable path.</p>
          </article>
          <article className="trust-card">
            <div className="trust-icon" aria-hidden="true">📝</div>
            <h3>Evidence after every lesson</h3>
            <p>Teachers submit a structured report — topics, skills, participation, homework and next objectives — visible to the parent afterwards.</p>
          </article>
          <article className="trust-card">
            <div className="trust-icon" aria-hidden="true">⚖️</div>
            <h3>Disputes with a paper trail</h3>
            <p>If something goes wrong you open a dispute on the session; operations resolve it with a recorded decision and any linked refunds.</p>
          </article>
          <article className="trust-card">
            <div className="trust-icon" aria-hidden="true">🎯</div>
            <h3>Transparent availability</h3>
            <p>Teachers publish recurring availability rules; the slots you see are generated from those rules, so what is bookable is genuinely open.</p>
          </article>
        </div>
      </section>

      {/* --------------------------------------------------------- how it works */}
      <section className="section" id="how-it-works">
        <div className="section-head">
          <span className="eyebrow" style={{ color: 'var(--trust-blue-700)' }}>How it works</span>
          <h2>Four steps from first search to a report in your inbox</h2>
        </div>
        <div className="steps">
          <article className="step">
            <h3>Search by subject and level</h3>
            <p>Filter by subject, academic level and format. Every result already has an open slot and carries its trust metrics.</p>
          </article>
          <article className="step">
            <h3>Book and pay the fixed price</h3>
            <p>Reserve the slot with a short hold, then confirm the price in DZD. No hidden fees, no negotiated rates.</p>
          </article>
          <article className="step">
            <h3>Have the lesson</h3>
            <p>Join online or in person. The session moves through its lifecycle — scheduled, started, completed — and is logged.</p>
          </article>
          <article className="step">
            <h3>Read the report, review, dispute</h3>
            <p>See what was covered and what comes next, leave a verified review, or open a dispute if the lesson did not happen as agreed.</p>
          </article>
        </div>
      </section>

      {/* ------------------------------------------------------- live teachers */}
      <section className="section" id="teachers">
        <div className="section-head">
          <h2>Teachers with an open slot right now</h2>
          <p>
            {featured.length > 0
              ? 'Pulled live from the public teacher search. Full profiles, trust metrics and reviews open inside the parent console.'
              : 'The live catalogue is not reachable from this environment right now — the parent console still lets you search once you are signed in.'}
          </p>
        </div>
        {featured.length > 0 ? (
          <div className="grid-3">
            {featured.map((t) => (
              <article className="trust-card" key={`${t.teacher_id}-${t.starts_at}`}>
                <div className="row" style={{ justifyContent: 'space-between' }}>
                  <div className="row">
                    <span
                      aria-hidden="true"
                      style={{
                        width: 38, height: 38, borderRadius: '50%', display: 'grid', placeItems: 'center',
                        background: 'var(--trust-blue-50)', border: '1px solid #DBEAFE', fontWeight: 800,
                        color: 'var(--trust-blue-700)', fontSize: 13,
                      }}
                    >
                      {initials(t.public_name)}
                    </span>
                    <div>
                      <h3 style={{ margin: 0 }}>{t.public_name}</h3>
                      <p className="small" style={{ margin: 0 }}>{t.subject_code} · {t.academic_level_code}</p>
                    </div>
                  </div>
                  <span className={`badge ${VERIFIED_STATUSES.includes(t.verification_status) ? 'success' : 'muted'}`}>
                    {VERIFIED_STATUSES.includes(t.verification_status) ? 'Verified' : 'In review'}
                  </span>
                </div>
                <dl className="kv" style={{ marginTop: 14 }}>
                  <div>
                    <dt>Price</dt>
                    <dd>{t.price_amount} {t.currency}</dd>
                  </div>
                  <div>
                    <dt>Rating</dt>
                    <dd>{t.verified_rating ? `${Number(t.verified_rating).toFixed(1)} / 5` : 'New'}</dd>
                  </div>
                  <div>
                    <dt>Next slot</dt>
                    <dd style={{ fontSize: 13 }}>{when(t.starts_at)}</dd>
                  </div>
                </dl>
                <p className="hint" style={{ marginTop: 12 }}>
                  {t.completed_sessions_count} completed session{t.completed_sessions_count === 1 ? '' : 's'}
                  {t.review_count ? ` · ${t.review_count} verified review${t.review_count === 1 ? '' : 's'}` : ''} · {t.mode}
                </p>
                <Link className="go" href="/parent" style={{ fontWeight: 700, fontSize: 13 }}>Open the parent console →</Link>
              </article>
            ))}
          </div>
        ) : (
          <div className="empty">No live teacher rows were returned by the public search endpoint.</div>
        )}
        <p className="hint" style={{ marginTop: 12 }}>
          {online
            ? `${verified.length} of ${rows.length} listed teacher${rows.length === 1 ? '' : 's'} currently hold an identity or qualification approval.`
            : 'Verification counts appear here once the API is reachable.'}
        </p>
      </section>

      {/* ------------------------------------------------------------ audiences */}
      <section className="section" id="roles">
        <div className="section-head">
          <h2>Built for the three sides of a lesson</h2>
          <p>Each console exposes the workflows its role is allowed to perform — nothing more.</p>
        </div>
        <div className="audience-strip">
          <div>
            <h3><span aria-hidden="true">👨‍👩‍👧</span> Parents</h3>
            <p>Search verified teachers, hold and pay for a slot, follow sessions, read reports, review and dispute.</p>
            <p style={{ marginTop: 10 }}><Link href="/parent">Open parent console →</Link></p>
          </div>
          <div>
            <h3><span aria-hidden="true">🧑‍🏫</span> Teachers</h3>
            <p>Publish offerings and pricing, set recurring availability, run session lifecycles and file reports.</p>
            <p style={{ marginTop: 10 }}><Link href="/teacher">Open teacher console →</Link></p>
          </div>
          <div>
            <h3><span aria-hidden="true">🛡️</span> Operations &amp; admin</h3>
            <p>Verify teachers, moderate reviews, resolve disputes, run refunds and payouts, monitor payments and ledger.</p>
            <p style={{ marginTop: 10 }}><Link href="/admin">Open admin console →</Link></p>
          </div>
        </div>
      </section>

      {/* ------------------------------------------------------------ final CTA */}
      <section className="final-cta">
        <div>
          <h2>Ready to book a lesson you can verify afterwards?</h2>
          <p>Start with a subject and level — we will show you who is available and what they cost.</p>
        </div>
        <div className="cta-row">
          <Link className="primary btn btn-lg" href={searchHref}>Search teachers</Link>
          <Link className="btn btn-lg btn-secondary" href="/teacher">Apply as a teacher</Link>
        </div>
      </section>
    </>
  )
}
