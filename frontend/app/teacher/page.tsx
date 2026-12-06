'use client'
import Link from 'next/link'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { apiGet, apiPatch, apiPost, apiRequest, apiUpload } from '../../lib/api'
import {
  NOTIFICATION_ICON,
  attachSession,
  demoPassword,
  endSession,
  login as apiLogin,
  money,
  registerAndLogin,
  shortId,
  useActivity,
  useSessionToken,
  when,
} from '../../lib/ui'

// ---------------------------------------------------------------------------
// Teacher console (UI round).
//
// Supply side of the five audited flows: offerings + pricing, R9 availability
// rules → generated slots, booking list with cancel/reschedule, session
// lifecycle and reports (submit + R14 correction), plus reviews, disputes,
// payouts, VS7 verification and R12 notifications.
// UI-round gap closure (EduTrust_UI_Round_Gap_Closure_v1.0.md):
//   G2  session selection no longer depends on loading the list first
//   G3  report source clarified: this list shows the teacher's own sessions
//   G8  navigation, consistent cards, empty states, no "configure IDs" copy
//   G9  availability rules form grouped + validated (no silent half-rules)
// ---------------------------------------------------------------------------

type Opt = { id: string; code: string; name: string }

const SECTION_LINKS = [
  ['#overview', 'Overview'],
  ['#offerings', 'Offerings'],
  ['#availability', 'Availability'],
  ['#bookings', 'Bookings'],
  ['#sessions', 'Sessions'],
  ['#reports', 'Reports'],
  ['#quality', 'Reviews & disputes'],
  ['#earnings', 'Payouts'],
  ['#verification', 'Verification'],
  ['#notifications', 'Notifications'],
]

const DAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']

export default function TeacherConsole() {
  const [token, setToken] = useSessionToken('edutrust.teacher.token')
  const { activity, push } = useActivity()

  // auth
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState(demoPassword())
  const [authBusy, setAuthBusy] = useState(false)
  const [authError, setAuthError] = useState('')

  // profile / taxonomy / offerings
  const [profile, setProfile] = useState<any | null>(null)
  const [bio, setBio] = useState('')
  const [taxonomy, setTaxonomy] = useState<{ subjects: Opt[]; academic_levels: Opt[] }>({ subjects: [], academic_levels: [] })
  const [subjectId, setSubjectId] = useState('')
  const [levelId, setLevelId] = useState('')
  const [newPrice, setNewPrice] = useState('2000')
  const [newDuration, setNewDuration] = useState('60')
  const [mySubjects, setMySubjects] = useState<any[]>([])
  const [subjEditId, setSubjEditId] = useState('')
  const [subjPrice, setSubjPrice] = useState('')
  const [subjDuration, setSubjDuration] = useState('')

  // availability
  const [ruleForm, setRuleForm] = useState<any>({
    day_of_week: '1', start_time: '14:00', end_time: '16:00', mode: 'ONLINE',
    timezone: 'Africa/Algiers', effective_from: '', effective_to: '', slot_duration_minutes: '60',
  })
  const [ruleEditId, setRuleEditId] = useState('')
  const [ruleResult, setRuleResult] = useState('')
  const [myRules, setMyRules] = useState<any[]>([])
  const [mySlots, setMySlots] = useState<any[]>([])

  // bookings
  const [bookings, setBookings] = useState<any[]>([])
  const [bookingFilter, setBookingFilter] = useState('')

  // sessions & reports
  const [sessions, setSessions] = useState<any[]>([])
  const [sessionId, setSessionId] = useState('')
  const [sessionDetail, setSessionDetail] = useState<any | null>(null)
  const [sessionReport, setSessionReport] = useState<any | null>(null)
  const [reportDraft, setReportDraft] = useState<any>({
    topics_covered: '', skills_practiced: '', participation: 'HIGH', teacher_observations: '',
    homework: '', recommended_revision: '', next_objectives: '', progress_indicator: '',
  })

  // quality
  const [myReviews, setMyReviews] = useState<any[]>([])
  const [myDisputes, setMyDisputes] = useState<any[]>([])
  const [disputeDetail, setDisputeDetail] = useState<any | null>(null)

  // earnings / verification / notifications
  const [payouts, setPayouts] = useState<any[]>([])
  const [payoutDetail, setPayoutDetail] = useState<any | null>(null)
  const [verifType, setVerifType] = useState('IDENTITY')
  const [verifInstitution, setVerifInstitution] = useState('')
  const [verifGradYear, setVerifGradYear] = useState('')
  const [verifDocType, setVerifDocType] = useState('NATIONAL_ID')
  // documents uploaded in this session, linked to the verification on submit
  const [verifUploads, setVerifUploads] = useState<{ document_type: string; upload_token: string; name: string; size: number }[]>([])
  const [uploadBusy, setUploadBusy] = useState(false)
  const [myVerifs, setMyVerifs] = useState<any[]>([])
  const [verifResult, setVerifResult] = useState('')
  const [notifications, setNotifications] = useState<any[]>([])
  const [notifFilter, setNotifFilter] = useState('')

  // ------------------------------------------------------------------ loading
  const loadProfile = useCallback(async () => {
    try {
      const res: any = await apiGet('/api/v1/teachers/me', token)
      setProfile(res.data)
      setBio(res.data.bio || '')
    } catch (e: any) { push(`Profile rejected: ${e.message}`) }
  }, [token, push])

  const loadTaxonomy = useCallback(async () => {
    try {
      const res: any = await apiGet('/api/v1/taxonomy')
      setTaxonomy({ subjects: res.data.subjects || [], academic_levels: res.data.academic_levels || [] })
    } catch (e: any) { push(`Taxonomy rejected: ${e.message}`) }
  }, [push])

  const loadMySubjects = useCallback(async () => {
    try {
      const res: any = await apiGet('/api/v1/teachers/subjects', token)
      setMySubjects(res.data || [])
    } catch (e: any) { push(`Offerings rejected: ${e.message}`) }
  }, [token, push])

  const loadMyRules = useCallback(async () => {
    try {
      const res: any = await apiGet('/api/v1/teachers/availability/rules', token)
      setMyRules(res.data || [])
    } catch (e: any) { push(`Rules rejected: ${e.message}`) }
  }, [token, push])

  const loadMySlots = useCallback(async () => {
    try {
      const res: any = await apiGet('/api/v1/teachers/availability/slots', token)
      setMySlots(res.data || [])
    } catch (e: any) { push(`Slots rejected: ${e.message}`) }
  }, [token, push])

  const loadBookings = useCallback(async () => {
    try {
      const res: any = await apiGet('/api/v1/bookings?scope=teacher', token)
      setBookings(res.data || [])
    } catch (e: any) { push(`Bookings rejected: ${e.message}`) }
  }, [token, push])

  const loadSessions = useCallback(async () => {
    try {
      const res: any = await apiGet('/api/v1/sessions', token)
      const rows = res.data || []
      setSessions(rows)
      setSessionId((cur) => cur || rows[0]?.id || '')
    } catch (e: any) { push(`Sessions rejected: ${e.message}`) }
  }, [token, push])

  const loadPayouts = useCallback(async () => {
    try {
      const res: any = await apiGet('/api/v1/teacher/payouts', token)
      setPayouts(res.data || [])
    } catch (e: any) { push(`Payouts rejected: ${e.message}`) }
  }, [token, push])

  const loadMyVerifs = useCallback(async () => {
    try {
      const res: any = await apiGet('/api/v1/teachers/verifications', token)
      setMyVerifs(res.data.verifications || [])
    } catch (e: any) { push(`Verifications rejected: ${e.message}`) }
  }, [token, push])

  const loadNotifications = useCallback(async () => {
    try {
      const res: any = await apiGet('/api/v1/notifications', token)
      setNotifications(res.data || [])
    } catch (e: any) { push(`Notifications rejected: ${e.message}`) }
  }, [token, push])

  useEffect(() => {
    void loadTaxonomy()
  }, [loadTaxonomy])

  useEffect(() => {
    if (!token) return
    void loadProfile(); void loadMySubjects(); void loadMyRules(); void loadMySlots()
    void loadBookings(); void loadSessions(); void loadPayouts(); void loadMyVerifs(); void loadNotifications()
  }, [token]) // eslint-disable-line react-hooks/exhaustive-deps

  // -------------------------------------------------------------------- auth
  async function loginExisting() {
    setAuthBusy(true); setAuthError('')
    try {
      const { token: tk, refreshToken } = await apiLogin(email.trim() || 'teacher-dev@example.com', password)
      setToken(tk)
      attachSession(refreshToken, setToken, () => setToken(''))
      push('Signed in')
    } catch (e: any) { setAuthError(e.message) } finally { setAuthBusy(false) }
  }

  async function demoSignIn() {
    setAuthBusy(true); setAuthError('')
    const nextEmail = email.trim() || `teacher-${Date.now()}@example.com`
    setEmail(nextEmail)
    try {
      const { token: tk, refreshToken } = await registerAndLogin('TEACHER', nextEmail, 'Teacher User')
      setToken(tk)
      attachSession(refreshToken, setToken, () => setToken(''))
      push('Demo teacher account created and signed in')
    } catch (e: any) { setAuthError(e.message) } finally { setAuthBusy(false) }
  }

  async function signOut() {
    await endSession(token)
    setToken('')
    setProfile(null); setMySubjects([]); setMyRules([]); setMySlots([]); setBookings([]); setSessions([])
    push('Signed out')
  }

  // ---------------------------------------------------------------- offerings
  async function updateProfile() {
    try {
      const res: any = await apiPatch('/api/v1/teachers/me', { bio: bio.trim() || null }, token)
      setProfile(res.data)
      push('Public bio updated')
    } catch (e: any) { push(`Profile update rejected: ${e.message}`) }
  }

  async function addSubject() {
    if (!subjectId || !levelId) return
    try {
      const res: any = await apiPost('/api/v1/teachers/subjects', {
        subject_id: subjectId,
        academic_level_id: levelId,
        price: { amount: newPrice, currency: 'DZD' },
        session_duration_minutes: Number(newDuration) || 60,
      }, token)
      push(`Offering added — ${shortId(res.data.id)}`)
      await loadMySubjects()
    } catch (e: any) { push(`Offering rejected: ${e.message}`) }
  }

  function editSubject(s: any) {
    setSubjEditId(s.id)
    setSubjPrice(String(s.price_amount))
    setSubjDuration(String(s.session_duration_minutes))
  }

  async function saveSubject() {
    if (!subjEditId) return
    try {
      await apiPatch(`/api/v1/teachers/subjects/${subjEditId}`, {
        price_amount: subjPrice,
        session_duration_minutes: Number(subjDuration),
      }, token)
      setSubjEditId('')
      push('Offering updated')
      await loadMySubjects()
    } catch (e: any) { push(`Offering update rejected: ${e.message}`) }
  }

  async function toggleSubject(s: any) {
    try {
      if (!s.is_active) {
        await apiPatch(`/api/v1/teachers/subjects/${s.id}`, { is_active: true }, token)
        push('Offering reactivated')
      } else {
        const res: any = await apiRequest(`/api/v1/teachers/subjects/${s.id}`, { method: 'DELETE', token })
        push(`Offering deactivated${res.data?.warning ? ` — ${res.data.warning}` : ''}`)
      }
      await loadMySubjects()
    } catch (e: any) { push(`Offering action rejected: ${e.message}`) }
  }

  // -------------------------------------------------------------- availability
  function ruleBody() {
    return {
      day_of_week: Number(ruleForm.day_of_week),
      start_time: ruleForm.start_time,
      end_time: ruleForm.end_time,
      mode: ruleForm.mode,
      timezone: ruleForm.timezone || 'Africa/Algiers',
      effective_from: ruleForm.effective_from || undefined,
      effective_to: ruleForm.effective_to || undefined,
      slot_duration_minutes: Number(ruleForm.slot_duration_minutes) || 60,
    }
  }

  async function createRule() {
    try {
      const res: any = await apiPost('/api/v1/teachers/availability/rules', ruleBody(), token)
      setRuleResult(`Rule created — ${res.data.slots_generated} slot(s) generated${res.data.skipped_overlaps?.length ? `, ${res.data.skipped_overlaps.length} overlap(s) skipped` : ''}`)
      await loadMyRules(); await loadMySlots()
    } catch (e: any) { setRuleResult(`Rule rejected: ${e.message}`) }
  }

  function editRule(r: any) {
    setRuleEditId(r.id)
    setRuleForm({
      day_of_week: String(r.day_of_week),
      start_time: String(r.start_time).slice(0, 5),
      end_time: String(r.end_time).slice(0, 5),
      mode: r.mode,
      timezone: r.timezone,
      effective_from: String(r.effective_from || '').slice(0, 10),
      effective_to: String(r.effective_to || '').slice(0, 10),
      slot_duration_minutes: '60',
    })
    push('Rule loaded into the form')
  }

  async function updateRule() {
    if (!ruleEditId) return
    try {
      const res: any = await apiRequest(`/api/v1/teachers/availability/rules/${ruleEditId}`, {
        method: 'PATCH', body: JSON.stringify(ruleBody()), token,
      })
      setRuleResult(`Rule updated — ${res.data.slots_generated} slot(s) regenerated; ${res.data.future_booked_kept} booked kept${res.data.warning ? ` (${res.data.warning})` : ''}`)
      setRuleEditId('')
      await loadMyRules(); await loadMySlots()
    } catch (e: any) { setRuleResult(`Update rejected: ${e.message}`) }
  }

  async function deactivateRule(id: string) {
    try {
      await apiRequest(`/api/v1/teachers/availability/rules/${id}`, { method: 'DELETE', token })
      setRuleResult('Rule deactivated — its future open slots were cancelled')
      await loadMyRules(); await loadMySlots()
    } catch (e: any) { push(`Deactivate rejected: ${e.message}`) }
  }

  async function blockSlot(id: string, unblock: boolean) {
    try {
      await apiPost(`/api/v1/teachers/availability/slots/${id}/${unblock ? 'unblock' : 'block'}`, {
        reason: unblock ? undefined : 'Teacher blocked',
      }, token)
      await loadMySlots()
    } catch (e: any) { push(`Slot action rejected: ${e.message}`) }
  }

  // ----------------------------------------------------------------- bookings
  async function cancelBooking(id: string) {
    const reason = window.prompt('Cancellation reason (at least 3 characters):', 'Teacher unavailable')
    if (!reason || reason.trim().length < 3) return
    try {
      const res: any = await apiPost(`/api/v1/bookings/${id}/cancel`, { reason: reason.trim() }, token, `cancel-${crypto.randomUUID()}`)
      push(`Booking ${shortId(id)} cancelled${res.data.session_cancelled_id ? ' · session cancelled' : ''}`)
      await loadBookings()
    } catch (e: any) { push(`Cancel rejected: ${e.message}`) }
  }

  async function rescheduleBooking(id: string) {
    const slot = window.prompt('New slot id (a future AVAILABLE slot of yours):')
    if (!slot || !slot.trim()) return
    const reason = window.prompt('Reschedule reason (at least 3 characters):', 'Teacher conflict')
    if (!reason || reason.trim().length < 3) return
    try {
      const res: any = await apiPost(`/api/v1/bookings/${id}/reschedule`, {
        new_availability_slot_id: slot.trim(), reason: reason.trim(),
      }, token, `resch-${crypto.randomUUID()}`)
      push(`Booking ${shortId(id)} rescheduled → ${shortId(res.data.booking.id)}`)
      await loadBookings()
    } catch (e: any) { push(`Reschedule rejected: ${e.message}`) }
  }

  // ----------------------------------------------------------------- sessions
  async function openSession(id: string) {
    setSessionId(id)
    try {
      const [s, r] = await Promise.all([
        apiGet(`/api/v1/sessions/${id}`, token),
        apiGet(`/api/v1/sessions/${id}/report`, token).catch(() => ({ data: null } as any)),
      ])
      setSessionDetail((s as any).data)
      const rep = (r as any).data
      setSessionReport(rep)
      if (rep) {
        setReportDraft({
          topics_covered: (rep.topics_covered || []).join(', '),
          skills_practiced: (rep.skills_practiced || []).join(', '),
          participation: rep.participation || '',
          teacher_observations: rep.teacher_observations || '',
          homework: rep.homework || '',
          recommended_revision: rep.recommended_revision || '',
          next_objectives: (rep.next_objectives || []).join(', '),
          progress_indicator: rep.progress_indicator ?? '',
        })
      }
    } catch (e: any) { push(`Session detail rejected: ${e.message}`) }
  }

  async function sessionAction(action: 'start' | 'complete' | 'no-show') {
    if (!sessionId) return
    try {
      const body = action === 'no-show' ? { no_show_type: 'STUDENT' } : {}
      const res: any = await apiPost(`/api/v1/sessions/${sessionId}/${action}`, body, token)
      push(`Session → ${res.data.status}`)
      await openSession(sessionId)
      await loadSessions()
    } catch (e: any) { push(`Action rejected: ${e.message}`) }
  }

  function reportBody(draft: any) {
    const list = (s: string) => (s || '').split(',').map((x) => x.trim()).filter(Boolean)
    return {
      topics_covered: list(draft.topics_covered),
      skills_practiced: list(draft.skills_practiced),
      participation: draft.participation || null,
      teacher_observations: draft.teacher_observations || null,
      homework: draft.homework || null,
      recommended_revision: draft.recommended_revision || null,
      next_objectives: list(draft.next_objectives),
    }
  }

  async function submitReport() {
    if (!sessionId) return
    try {
      const res: any = await apiPost(`/api/v1/sessions/${sessionId}/report`, reportBody(reportDraft), token)
      push(`Report submitted — ${res.data.progress_events_created ?? 0} progress event(s) created`)
      await openSession(sessionId)
    } catch (e: any) { push(`Report rejected: ${e.message}`) }
  }

  async function correctReport() {
    if (!sessionId || !sessionReport) return
    const body: any = reportBody(reportDraft)
    body.progress_indicator = reportDraft.progress_indicator === '' ? null : Number(reportDraft.progress_indicator)
    try {
      const res: any = await apiPatch(`/api/v1/sessions/${sessionId}/report`, body, token)
      push(`Report corrected${res.data.changed_fields?.length ? ` — ${res.data.changed_fields.join(', ')}` : ''}; ${res.data.progress_events_recreated ?? 0} progress event(s) regenerated`)
      await openSession(sessionId)
    } catch (e: any) { push(`Correction rejected: ${e.message}`) }
  }

  // ------------------------------------------------------------------ quality
  async function loadMyReviews() {
    try {
      const res: any = await apiGet('/api/v1/reviews', token)
      setMyReviews(res.data || [])
    } catch (e: any) { push(`Reviews rejected: ${e.message}`) }
  }

  async function loadMyDisputes() {
    try {
      const res: any = await apiGet('/api/v1/disputes', token)
      setMyDisputes(res.data || [])
    } catch (e: any) { push(`Disputes rejected: ${e.message}`) }
  }

  async function viewDispute(id: string) {
    try {
      const res: any = await apiGet(`/api/v1/disputes/${id}`, token)
      setDisputeDetail(res.data)
    } catch (e: any) { push(`Dispute rejected: ${e.message}`) }
  }

  async function cancelDispute(id: string) {
    const reason = window.prompt('Cancellation reason (at least 3 characters):')
    if (!reason || reason.trim().length < 3) return
    try {
      await apiPost(`/api/v1/disputes/${id}/cancel`, { reason: reason.trim() }, token, `disp-cancel-${crypto.randomUUID()}`)
      await loadMyDisputes(); await viewDispute(id)
      push('Dispute cancelled')
    } catch (e: any) { push(`Cancel rejected: ${e.message}`) }
  }

  // ------------------------------------------------------- payouts/verif/notif
  async function viewPayout(id: string) {
    try {
      const res: any = await apiGet(`/api/v1/teacher/payouts/${id}`, token)
      setPayoutDetail(res.data)
    } catch (e: any) { push(`Payout rejected: ${e.message}`) }
  }

  async function uploadVerificationDocument(file: File) {
    if (!token) return
    setUploadBusy(true)
    try {
      const res: any = await apiUpload(
        `/api/v1/teachers/verifications/documents?document_type=${encodeURIComponent(verifDocType)}`,
        file,
        token,
      )
      const d = res.data
      setVerifUploads((prev) => [...prev, {
        document_type: d.document_type,
        upload_token: d.upload_token,
        name: file.name,
        size: d.file_size_bytes,
      }])
      setVerifResult(`Uploaded ${file.name} (${Math.round(d.file_size_bytes / 1024)} KB, ${d.file_mime_type}). Submit the verification to attach it.`)
    } catch (e: any) {
      setVerifResult(`Upload rejected: ${e.message}`)
    } finally { setUploadBusy(false) }
  }

  async function submitVerification() {
    const metadata: any = {}
    if (verifInstitution.trim()) metadata.institution = verifInstitution.trim()
    if (verifGradYear.trim()) metadata.graduation_year = Number(verifGradYear) || null
    // Real uploads only: the API rejects an unknown/already-used token, so a
    // verification can never reference a document that was not stored.
    const documents = verifUploads.map((u) => ({ document_type: u.document_type, upload_token: u.upload_token }))
    try {
      const res: any = await apiPost('/api/v1/teachers/verifications', { verification_type: verifType, documents, metadata }, token, `verif-${crypto.randomUUID()}`)
      setVerifResult(`Submitted — profile verification status: ${res.data.profile_verification_status}`)
      setVerifUploads([])
      await loadMyVerifs()
    } catch (e: any) { setVerifResult(`Submission rejected: ${e.message}`) }
  }

  async function markRead(id: string) {
    try {
      await apiPost(`/api/v1/notifications/${id}/read`, {}, token)
      setNotifications((ns) => ns.map((n) => (n.id === id ? { ...n, status: 'READ' } : n)))
    } catch (e: any) { push(`Mark read rejected: ${e.message}`) }
  }

  async function deleteAccount() {
    const reason = window.prompt('Deletion reason (optional). This erases your identity data and delists you. Continue to confirm; Cancel to abort.')
    if (reason === null) return
    try {
      await apiPost('/api/v1/account/delete', { reason: reason.trim() || undefined }, token, `del-${crypto.randomUUID()}`)
      setToken('')
      push('Account deleted — identity erased and listing delisted')
    } catch (e: any) { push(`Account deletion blocked: ${e.message}`) }
  }

  // ------------------------------------------------------------------ derived
  const activeRules = myRules.filter((r) => r.is_active).length
  const openSlots = mySlots.filter((s) => s.status === 'AVAILABLE').length
  const completedSessions = sessions.filter((s) => s.status === 'COMPLETED').length
  const upcoming = useMemo(
    () => [...bookings]
      .filter((b) => ['HELD', 'PAYMENT_PENDING', 'BOOKED'].includes(b.status))
      .sort((a, b) => String(a.scheduled_start).localeCompare(String(b.scheduled_start))),
    [bookings],
  )
  const filteredBookings = bookingFilter ? bookings.filter((b) => b.status === bookingFilter) : bookings
  const filteredNotifications = notifFilter ? notifications.filter((n) => n.entity_type === notifFilter) : notifications
  const unread = notifications.filter((n) => n.status !== 'READ').length
  const ruleValid = Boolean(ruleForm.start_time && ruleForm.end_time && ruleForm.start_time < ruleForm.end_time)

  // ------------------------------------------------------------------- render
  return (
    <>
      <section className="console-hero">
        <span className="eyebrow">Teacher console</span>
        <h1>Publish your teaching, get booked on proof</h1>
        <p>
          Set your offerings and prices, publish recurring availability, run each lesson through its lifecycle and file
          the report parents rely on. Your verification status and earnings are always visible.
        </p>
        <div className="hero-meta">
          <span className="badge plain">{token ? 'Signed in' : 'Not signed in'}</span>
          {profile && <span className="badge plain">{profile.public_name}</span>}
          {profile && <span className="badge plain">{String(profile.verification_status || 'UNVERIFIED').replace(/_/g, ' ')}</span>}
          {unread > 0 && <span className="badge warning">{unread} unread</span>}
        </div>
      </section>

      <nav className="subnav" aria-label="Console sections">
        {SECTION_LINKS.map(([href, label]) => <a key={href} href={href}>{label}</a>)}
        {token
          ? <span className="session-chip"><span className="dot on" aria-hidden="true" /> Signed in <button className="btn-ghost btn-sm" onClick={signOut} style={{ padding: '2px 6px' }}>Sign out</button></span>
          : <span className="session-chip"><span className="dot" aria-hidden="true" /> Demo mode</span>}
      </nav>

      {!token && (
        <section className="card">
          <div className="card-head">
            <h2>Sign in to the teacher console</h2>
            <span className="badge info">DEV environment</span>
          </div>
          <p className="card-sub">Create a disposable demo teacher account in one click, or sign in with an existing one.</p>
          <div className="grid-2">
            <div className="stack">
              <div className="field">
                <label htmlFor="t-email">Email</label>
                <input id="t-email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="you@example.com" />
              </div>
              <div className="field">
                <label htmlFor="t-password">Password</label>
                <input id="t-password" type="password" value={password} onChange={(e) => setPassword(e.target.value)} />
              </div>
              <div className="cta-row">
                <button className="primary" onClick={demoSignIn} disabled={authBusy}>Create demo account &amp; sign in</button>
                <button onClick={loginExisting} disabled={authBusy}>Sign in with this account</button>
              </div>
              {authError && <div className="notice danger"><span><b>Sign-in failed.</b> {authError}</span></div>}
            </div>
            <div className="card-inset" style={{ marginTop: 0 }}>
              <h4>Your supply-side checklist</h4>
              <ul className="list">
                <li>Add at least one subject offering with a price</li>
                <li>Publish a weekly availability rule</li>
                <li>Submit identity and qualification verification</li>
                <li>File a report after every completed lesson</li>
              </ul>
            </div>
          </div>
        </section>
      )}

      {/* ------------------------------------------------------------ overview */}
      <section className="card" id="overview">
        <div className="card-head">
          <h2>Overview</h2>
          <button className="btn-sm" onClick={loadProfile} disabled={!token}>Refresh profile</button>
        </div>
        <p className="card-sub">Where your supply stands right now.</p>
        <div className="grid-4">
          <div className="kv"><div><dt>Active offerings</dt><dd>{mySubjects.filter((s) => s.is_active).length}</dd></div></div>
          <div className="kv"><div><dt>Active rules</dt><dd>{activeRules}</dd></div></div>
          <div className="kv"><div><dt>Open slots</dt><dd>{openSlots}</dd></div></div>
          <div className="kv"><div><dt>Completed sessions</dt><dd>{completedSessions}</dd></div></div>
        </div>
        {upcoming.length > 0 && (
          <>
            <hr className="divider" />
            <h4>Next bookings</h4>
            <ul className="list">
              {upcoming.slice(0, 4).map((b) => (
                <li key={b.id}>
                  <span><b>{when(b.scheduled_start)}</b> <span className="muted small">· {b.student_display_name || 'student'} · {money(b.price_amount, b.currency)}</span></span>
                  <span className="badge info">{b.status}</span>
                </li>
              ))}
            </ul>
          </>
        )}
        <hr className="divider" />
        <div className="grid-2">
          <div>
            <h4>Public profile</h4>
            <div className="stack">
              <div className="field">
                <label htmlFor="t-bio">Bio shown to parents</label>
                <input id="t-bio" value={bio} onChange={(e) => setBio(e.target.value)} placeholder="How you teach, and who you teach best" />
              </div>
              <button className="primary" onClick={updateProfile} disabled={!token}>Save bio</button>
            </div>
          </div>
          <div>
            <h4>Activity</h4>
            {activity.length === 0
              ? <div className="empty">Nothing logged yet in this tab.</div>
              : <ul className="list">{activity.map((a, i) => <li key={i}><span className="small">{a}</span></li>)}</ul>}
          </div>
        </div>
      </section>

      {/* ----------------------------------------------------------- offerings */}
      <section className="card" id="offerings">
        <div className="card-head">
          <h2>Offerings &amp; pricing</h2>
          <button className="btn-sm" onClick={loadMySubjects} disabled={!token}>Refresh</button>
        </div>
        <p className="card-sub">
          An offering pairs a subject with an academic level and a fixed price in DZD. Parents can only book what is
          listed here and active.
        </p>
        <div className="toolbar">
          <select value={subjectId} onChange={(e) => setSubjectId(e.target.value)} aria-label="Subject">
            <option value="">Subject…</option>
            {taxonomy.subjects.map((s) => <option key={s.id} value={s.id}>{s.code} — {s.name}</option>)}
          </select>
          <select value={levelId} onChange={(e) => setLevelId(e.target.value)} aria-label="Academic level">
            <option value="">Academic level…</option>
            {taxonomy.academic_levels.map((l) => <option key={l.id} value={l.id}>{l.code} — {l.name}</option>)}
          </select>
          <input style={{ width: 120 }} value={newPrice} onChange={(e) => setNewPrice(e.target.value)} placeholder="price DZD" aria-label="Price" />
          <input style={{ width: 110 }} value={newDuration} onChange={(e) => setNewDuration(e.target.value)} placeholder="minutes" aria-label="Session duration" />
          <button className="primary" onClick={addSubject} disabled={!token || !subjectId || !levelId}>Add offering</button>
        </div>

        {mySubjects.length === 0
          ? <div className="empty">No offering yet — add your first subject above.</div>
          : (
            <div className="tablewrap">
              <table className="data">
                <thead><tr><th>Offering</th><th>Price</th><th>Duration</th><th>Status</th><th /></tr></thead>
                <tbody>
                  {mySubjects.map((s) => (
                    <tr key={s.id}>
                      <td>{s.subject_code || shortId(s.subject_id)} · {s.academic_level_code || shortId(s.academic_level_id)}</td>
                      <td className="nowrap">
                        {subjEditId === s.id
                          ? <input style={{ width: 100 }} value={subjPrice} onChange={(e) => setSubjPrice(e.target.value)} aria-label="Price" />
                          : money(s.price_amount, s.currency)}
                      </td>
                      <td className="nowrap">
                        {subjEditId === s.id
                          ? <input style={{ width: 70 }} value={subjDuration} onChange={(e) => setSubjDuration(e.target.value)} aria-label="Duration" />
                          : `${s.session_duration_minutes} min`}
                      </td>
                      <td><span className={`badge ${s.is_active ? 'success' : 'muted'}`}>{s.is_active ? 'active' : 'inactive'}</span></td>
                      <td className="nowrap">
                        {subjEditId === s.id
                          ? <><button className="primary btn-sm" onClick={saveSubject}>Save</button>{' '}<button className="btn-sm" onClick={() => setSubjEditId('')}>Cancel</button></>
                          : <><button className="btn-sm" onClick={() => editSubject(s)}>Edit</button>{' '}<button className="btn-sm" onClick={() => toggleSubject(s)}>{s.is_active ? 'Deactivate' : 'Reactivate'}</button></>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
      </section>

      {/* -------------------------------------------------------- availability */}
      <section className="card" id="availability">
        <div className="card-head">
          <h2>Availability rules &amp; slots</h2>
          <div className="row">
            <button className="btn-sm" onClick={loadMyRules} disabled={!token}>Refresh rules</button>
            <button className="btn-sm" onClick={loadMySlots} disabled={!token}>Refresh slots</button>
          </div>
        </div>
        <p className="card-sub">
          A recurring weekly rule generates concrete bookable slots on a rolling 28-day horizon. Edits are prospective:
          booked lessons are never changed silently.
        </p>
        <div className="card-inset" style={{ marginTop: 0 }}>
          <div className="grid-3">
            <div className="field">
              <label htmlFor="r-day">Day</label>
              <select id="r-day" value={ruleForm.day_of_week} onChange={(e) => setRuleForm((p: any) => ({ ...p, day_of_week: e.target.value }))}>
                {DAYS.map((d, i) => <option key={d} value={i}>{d}</option>)}
              </select>
            </div>
            <div className="field">
              <label htmlFor="r-start">From</label>
              <input id="r-start" type="time" value={ruleForm.start_time} onChange={(e) => setRuleForm((p: any) => ({ ...p, start_time: e.target.value }))} />
            </div>
            <div className="field">
              <label htmlFor="r-end">To</label>
              <input id="r-end" type="time" value={ruleForm.end_time} onChange={(e) => setRuleForm((p: any) => ({ ...p, end_time: e.target.value }))} />
            </div>
            <div className="field">
              <label htmlFor="r-mode">Format</label>
              <select id="r-mode" value={ruleForm.mode} onChange={(e) => setRuleForm((p: any) => ({ ...p, mode: e.target.value }))}>
                {['ONLINE', 'IN_PERSON', 'HYBRID'].map((m) => <option key={m} value={m}>{m.replace(/_/g, ' ')}</option>)}
              </select>
            </div>
            <div className="field">
              <label htmlFor="r-dur">Slot length (min)</label>
              <input id="r-dur" type="number" min={5} max={240} value={ruleForm.slot_duration_minutes} onChange={(e) => setRuleForm((p: any) => ({ ...p, slot_duration_minutes: e.target.value }))} />
            </div>
            <div className="field">
              <label htmlFor="r-tz">Timezone</label>
              <input id="r-tz" value={ruleForm.timezone} onChange={(e) => setRuleForm((p: any) => ({ ...p, timezone: e.target.value }))} />
            </div>
            <div className="field">
              <label htmlFor="r-from">Effective from (optional)</label>
              <input id="r-from" type="date" value={ruleForm.effective_from} onChange={(e) => setRuleForm((p: any) => ({ ...p, effective_from: e.target.value }))} />
            </div>
            <div className="field">
              <label htmlFor="r-to">Effective to (optional)</label>
              <input id="r-to" type="date" value={ruleForm.effective_to} onChange={(e) => setRuleForm((p: any) => ({ ...p, effective_to: e.target.value }))} />
            </div>
          </div>
          <div className="row" style={{ marginTop: 14 }}>
            <button className="primary" onClick={createRule} disabled={!token || !ruleValid}>Create rule</button>
            {ruleEditId && <button onClick={updateRule} disabled={!token || !ruleValid}>Update rule {shortId(ruleEditId)}</button>}
            {ruleEditId && <button className="btn-sm" onClick={() => setRuleEditId('')}>Cancel edit</button>}
            {!ruleValid && <span className="hint">The end time must be after the start time.</span>}
          </div>
          {ruleResult && <p className="hint" style={{ marginTop: 10 }}>{ruleResult}</p>}
        </div>

        <h4 style={{ marginTop: 18 }}>Rules</h4>
        {myRules.length === 0
          ? <div className="empty">No rule yet — create one above to generate slots.</div>
          : (
            <div className="tablewrap">
              <table className="data">
                <thead><tr><th>Day</th><th>Window</th><th>Format</th><th>Effective</th><th>Status</th><th /></tr></thead>
                <tbody>
                  {myRules.map((r) => (
                    <tr key={r.id}>
                      <td>{DAYS[r.day_of_week]}</td>
                      <td className="nowrap">{String(r.start_time).slice(0, 5)}–{String(r.end_time).slice(0, 5)} <span className="muted small">{r.timezone}</span></td>
                      <td>{r.mode}</td>
                      <td className="nowrap">{String(r.effective_from).slice(0, 10)}{r.effective_to ? ` → ${String(r.effective_to).slice(0, 10)}` : ''}</td>
                      <td><span className={`badge ${r.is_active ? 'success' : 'muted'}`}>{r.is_active ? 'active' : 'inactive'}</span></td>
                      <td className="nowrap">
                        <button className="btn-sm" onClick={() => editRule(r)}>Edit</button>{' '}
                        {r.is_active && <button className="btn-sm" onClick={() => deactivateRule(r.id)}>Deactivate</button>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

        <h4 style={{ marginTop: 18 }}>Generated slots ({mySlots.length})</h4>
        {mySlots.length === 0
          ? <div className="empty">No slot generated yet.</div>
          : (
            <div className="tablewrap">
              <table className="data">
                <thead><tr><th>Slot</th><th>Starts</th><th>Format</th><th>Status</th><th /></tr></thead>
                <tbody>
                  {mySlots.slice(0, 24).map((s) => (
                    <tr key={s.id}>
                      <td className="mono">{shortId(s.id)}</td>
                      <td className="nowrap">{when(s.starts_at)}</td>
                      <td>{s.mode}</td>
                      <td><span className={`badge ${s.status === 'AVAILABLE' ? 'success' : s.status === 'BLOCKED' ? 'muted' : 'info'}`}>{s.status}</span></td>
                      <td>
                        {s.status === 'AVAILABLE' && <button className="btn-sm" onClick={() => blockSlot(s.id, false)}>Block</button>}
                        {s.status === 'BLOCKED' && <button className="btn-sm" onClick={() => blockSlot(s.id, true)}>Unblock</button>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        {mySlots.length > 24 && <p className="hint">Showing the first 24 of {mySlots.length} slots.</p>}
      </section>

      {/* ------------------------------------------------------------ bookings */}
      <section className="card" id="bookings">
        <div className="card-head">
          <h2>Bookings</h2>
          <div className="row">
            <select value={bookingFilter} onChange={(e) => setBookingFilter(e.target.value)} aria-label="Filter by status">
              <option value="">All statuses</option>
              {['HELD', 'PAYMENT_PENDING', 'BOOKED', 'CANCELLED', 'COMPLETED', 'NO_SHOW'].map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
            <button className="btn-sm" onClick={loadBookings} disabled={!token}>Refresh</button>
          </div>
        </div>
        <p className="card-sub">Lessons parents have reserved with you. Cancel or reschedule while the booking is still open.</p>
        {filteredBookings.length === 0
          ? <div className="empty">No booking in this view.</div>
          : (
            <div className="tablewrap">
              <table className="data">
                <thead><tr><th>Booking</th><th>Status</th><th>Student</th><th>When</th><th>Price</th><th /></tr></thead>
                <tbody>
                  {filteredBookings.map((b) => (
                    <tr key={b.id}>
                      <td className="mono">{shortId(b.id)}</td>
                      <td><span className={`badge ${b.status === 'BOOKED' ? 'success' : b.status === 'CANCELLED' ? 'muted' : 'warning'}`}>{b.status}</span></td>
                      <td>{b.student_display_name || '—'}</td>
                      <td className="nowrap">{when(b.scheduled_start)}</td>
                      <td className="nowrap">{money(b.price_amount, b.currency)}</td>
                      <td className="nowrap">
                        {['HELD', 'PAYMENT_PENDING', 'BOOKED'].includes(b.status) && (
                          <>
                            <button className="btn-sm" onClick={() => cancelBooking(b.id)}>Cancel</button>{' '}
                            <button className="btn-sm" onClick={() => rescheduleBooking(b.id)}>Reschedule</button>
                          </>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
      </section>

      {/* ------------------------------------------------------------ sessions */}
      <section className="card" id="sessions">
        <div className="card-head">
          <h2>Sessions</h2>
          <button className="btn-sm" onClick={loadSessions} disabled={!token}>Refresh</button>
        </div>
        <p className="card-sub">
          Run each lesson through its lifecycle: start it, complete it, or record a student no-show. Select a session to
          load its state and any existing report.
        </p>
        {sessions.length === 0
          ? <div className="empty">No session yet — sessions appear when a parent’s payment is confirmed.</div>
          : (
            <div className="tablewrap">
              <table className="data">
                <thead><tr><th>Session</th><th>Status</th><th>Attendance</th><th>Scheduled</th><th /></tr></thead>
                <tbody>
                  {sessions.map((s) => (
                    <tr key={s.id}>
                      <td className="mono">{shortId(s.id)}</td>
                      <td><span className={`badge ${s.status === 'COMPLETED' ? 'success' : s.status === 'CANCELLED' ? 'muted' : 'info'}`}>{s.status}</span></td>
                      <td>{s.attendance_status ? s.attendance_status.replace(/_/g, ' ') : '—'}</td>
                      <td className="nowrap">{when(s.scheduled_start)}</td>
                      <td><button className={sessionId === s.id ? 'primary btn-sm' : 'btn-sm'} onClick={() => openSession(s.id)}>Open</button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

        <div className="toolbar" style={{ marginTop: 14 }}>
          <input placeholder="session id or pick a row above" value={sessionId} onChange={(e) => setSessionId(e.target.value)} aria-label="Session id" style={{ minWidth: 260 }} />
          <button onClick={() => sessionAction('start')} disabled={!token || !sessionId}>Start</button>
          <button onClick={() => sessionAction('complete')} disabled={!token || !sessionId}>Complete</button>
          <button onClick={() => sessionAction('no-show')} disabled={!token || !sessionId}>Student no-show</button>
        </div>

        {sessionDetail && (
          <div className="card-inset">
            <div className="card-head" style={{ marginBottom: 8 }}>
              <h3 style={{ margin: 0 }}>Session {shortId(sessionDetail.id)}</h3>
              <span className="badge info">{sessionDetail.status}</span>
            </div>
            <p className="hint">
              attendance {sessionDetail.attendance_status ? sessionDetail.attendance_status.replace(/_/g, ' ') : '—'} · {when(sessionDetail.scheduled_start)}
            </p>
          </div>
        )}
      </section>

      {/* ------------------------------------------------------------- reports */}
      <section className="card" id="reports">
        <div className="card-head">
          <h2>Session report</h2>
          <div className="row">
            <span className="badge info">R14 corrections</span>
            {sessionReport && <span className="badge success">report loaded</span>}
          </div>
        </div>
        <p className="card-sub">
          The report is what the parent reads afterwards. Submit it once the lesson is complete; later corrections are
          audited and regenerate the student’s progress events.
        </p>
        {!sessionDetail
          ? <div className="empty">Open a session above to write or correct its report.</div>
          : (
            <>
              <div className="grid-2">
                <div className="stack">
                  <div className="field">
                    <label htmlFor="rep-topics">Topics covered (comma separated)</label>
                    <input id="rep-topics" value={reportDraft.topics_covered} onChange={(e) => setReportDraft((p: any) => ({ ...p, topics_covered: e.target.value }))} placeholder="Linear equations, factorisation" />
                  </div>
                  <div className="field">
                    <label htmlFor="rep-skills">Skills practiced (comma separated)</label>
                    <input id="rep-skills" value={reportDraft.skills_practiced} onChange={(e) => setReportDraft((p: any) => ({ ...p, skills_practiced: e.target.value }))} placeholder="Solving equations, checking work" />
                  </div>
                  <div className="field">
                    <label htmlFor="rep-next">Next objectives (comma separated)</label>
                    <input id="rep-next" value={reportDraft.next_objectives} onChange={(e) => setReportDraft((p: any) => ({ ...p, next_objectives: e.target.value }))} placeholder="Functions, graphs" />
                  </div>
                  <div className="field">
                    <label htmlFor="rep-part">Participation</label>
                    <select id="rep-part" value={reportDraft.participation} onChange={(e) => setReportDraft((p: any) => ({ ...p, participation: e.target.value }))}>
                      <option value="">(not recorded)</option>
                      {['LOW', 'MEDIUM', 'HIGH', 'EXCELLENT'].map((v) => <option key={v} value={v}>{v}</option>)}
                    </select>
                  </div>
                </div>
                <div className="stack">
                  <div className="field">
                    <label htmlFor="rep-obs">Observations</label>
                    <input id="rep-obs" value={reportDraft.teacher_observations} onChange={(e) => setReportDraft((p: any) => ({ ...p, teacher_observations: e.target.value }))} placeholder="Confident with the method, needs practice on signs" />
                  </div>
                  <div className="field">
                    <label htmlFor="rep-hw">Homework</label>
                    <input id="rep-hw" value={reportDraft.homework} onChange={(e) => setReportDraft((p: any) => ({ ...p, homework: e.target.value }))} placeholder="Exercises 1–3" />
                  </div>
                  <div className="field">
                    <label htmlFor="rep-rev">Recommended revision</label>
                    <input id="rep-rev" value={reportDraft.recommended_revision} onChange={(e) => setReportDraft((p: any) => ({ ...p, recommended_revision: e.target.value }))} placeholder="Revisit basic identities" />
                  </div>
                  <div className="field">
                    <label htmlFor="rep-prog">Progress indicator (−5 to 5, corrections only)</label>
                    <input id="rep-prog" type="number" min={-5} max={5} value={reportDraft.progress_indicator} onChange={(e) => setReportDraft((p: any) => ({ ...p, progress_indicator: e.target.value }))} disabled={!sessionReport} />
                  </div>
                </div>
              </div>
              <div className="row" style={{ marginTop: 14 }}>
                <button className="primary" onClick={submitReport} disabled={!token || Boolean(sessionReport)}>Submit report</button>
                <button onClick={correctReport} disabled={!token || !sessionReport}>Save correction</button>
                <button className="btn-sm" onClick={() => openSession(sessionId)} disabled={!token || !sessionId}>Reload report</button>
              </div>
              {sessionReport && (
                <p className="hint" style={{ marginTop: 8 }}>
                  Existing report {shortId(sessionReport.id)}{sessionReport.is_corrected ? ' (already corrected)' : ''} — submitted reports are immutable
                  through the POST route; use the correction route.
                </p>
              )}
            </>
          )}
        {sessionReport?.progress_events?.length > 0 && (
          <>
            <h4 style={{ marginTop: 16 }}>Progress events</h4>
            <ul className="list">
              {(sessionReport.progress_events as any[]).map((pe) => (
                <li key={pe.id}><span className="small muted">{pe.topic || pe.event_type}{pe.note ? ` — ${pe.note}` : ''}</span></li>
              ))}
            </ul>
          </>
        )}
      </section>

      {/* -------------------------------------------------------------- quality */}
      <section className="card" id="quality">
        <div className="card-head">
          <h2>Reviews &amp; disputes</h2>
          <div className="row">
            <button className="btn-sm" onClick={loadMyReviews} disabled={!token}>Load reviews</button>
            <button className="btn-sm" onClick={loadMyDisputes} disabled={!token}>Load disputes</button>
          </div>
        </div>
        <p className="card-sub">Verified reviews on your completed lessons, and any dispute where you are the teacher.</p>
        <div className="grid-2">
          <div>
            <h4>Reviews ({myReviews.length})</h4>
            {myReviews.length === 0
              ? <div className="empty">No review loaded — press “Load reviews”.</div>
              : (
                <ul className="list">
                  {myReviews.map((r) => (
                    <li key={r.id}>
                      <span>{'★'.repeat(Math.max(0, Number(r.rating) || 0))} <span className="muted small">{r.comment || 'No comment'}</span></span>
                      <span className={`badge ${r.is_verified ? 'success' : 'muted'}`}>{r.status?.toLowerCase() || 'pending'}</span>
                    </li>
                  ))}
                </ul>
              )}
          </div>
          <div>
            <h4>Disputes ({myDisputes.length})</h4>
            {myDisputes.length === 0
              ? <div className="empty">No dispute involving you.</div>
              : (
                <ul className="list">
                  {myDisputes.map((d) => (
                    <li key={d.id}>
                      <span><b>{d.category.replace(/_/g, ' ')}</b> <span className={`badge ${d.status === 'OPEN' ? 'warning' : 'success'}`}>{d.status}</span></span>
                      <button className="btn-sm" onClick={() => viewDispute(d.id)}>Open</button>
                    </li>
                  ))}
                </ul>
              )}
          </div>
        </div>
        {disputeDetail && (
          <div className="card-inset">
            <div className="card-head" style={{ marginBottom: 8 }}>
              <h3 style={{ margin: 0 }}>Dispute {disputeDetail.category.replace(/_/g, ' ')}</h3>
              <span className={`badge ${disputeDetail.status === 'OPEN' ? 'warning' : 'success'}`}>{disputeDetail.status}</span>
            </div>
            <p>{disputeDetail.description || 'No description provided.'}</p>
            {disputeDetail.resolution && <div className="notice success"><span><b>Resolution:</b> {disputeDetail.resolution}</span></div>}
            {disputeDetail.status === 'OPEN' && disputeDetail.category !== 'SAFETY' && (
              <button className="btn-sm" onClick={() => cancelDispute(disputeDetail.id)}>Cancel this dispute</button>
            )}
          </div>
        )}
      </section>

      {/* ------------------------------------------------------------- earnings */}
      <section className="card" id="earnings">
        <div className="card-head">
          <h2>Payouts</h2>
          <button className="btn-sm" onClick={loadPayouts} disabled={!token}>Refresh</button>
        </div>
        <p className="card-sub">Eligible sessions are grouped into payouts processed by operations (mocked in this environment).</p>
        {payouts.length === 0
          ? <div className="empty">No payout yet.</div>
          : (
            <ul className="list">
              {payouts.map((p) => (
                <li key={p.id}>
                  <span><b>{money(p.amount, p.currency)}</b> <span className="muted small">· {p.item_count} session(s) · {shortId(p.id)}</span></span>
                  <span className="row" style={{ gap: 6 }}>
                    <span className={`badge ${p.status === 'PAID' ? 'success' : p.status === 'FAILED' ? 'danger' : 'info'}`}>{p.status}</span>
                    <button className="btn-sm" onClick={() => viewPayout(p.id)}>Detail</button>
                  </span>
                </li>
              ))}
            </ul>
          )}
        {payoutDetail && (
          <div className="card-inset">
            <h3 style={{ marginTop: 0 }}>Payout {shortId(payoutDetail.id)} — {payoutDetail.status}</h3>
            <p className="hint">
              {money(payoutDetail.amount, payoutDetail.currency)} · eligible {when(payoutDetail.eligible_at)} · paid{' '}
              {payoutDetail.paid_at ? when(payoutDetail.paid_at) : '—'}
            </p>
            <ul className="list">
              {(payoutDetail.items || []).map((it: any) => (
                <li key={it.id}><span className="small">session {shortId(it.session_id)}</span><span className="small">{money(it.amount, it.currency)}</span></li>
              ))}
            </ul>
          </div>
        )}
      </section>

      {/* --------------------------------------------------------- verification */}
      <section className="card" id="verification">
        <div className="card-head">
          <h2>Verification</h2>
          <div className="row">
            <button className="btn-sm" onClick={loadMyVerifs} disabled={!token}>Refresh</button>
          </div>
        </div>
        <p className="card-sub">
          Identity and qualification checks are what put the “verified” badge on your public profile. Upload a
          photo or PDF of each document — it is stored encrypted, and only the reviewer you are matched with can
          open it through a short-lived signed link. Accepted: JPEG, PNG, WebP, PDF up to 8 MB.
        </p>
        <div className="grid-2">
          <div className="stack">
            <div className="field">
              <label htmlFor="v-type">Verification type</label>
              <select id="v-type" value={verifType} onChange={(e) => setVerifType(e.target.value)}>
                {['IDENTITY', 'QUALIFICATION', 'EXPERIENCE', 'BACKGROUND_CHECK'].map((t) => <option key={t} value={t}>{t.replace(/_/g, ' ')}</option>)}
              </select>
            </div>
            <div className="field">
              <label htmlFor="v-inst">Institution (optional)</label>
              <input id="v-inst" value={verifInstitution} onChange={(e) => setVerifInstitution(e.target.value)} placeholder="University of Algiers" />
            </div>
            <div className="field">
              <label htmlFor="v-year">Graduation year (optional)</label>
              <input id="v-year" value={verifGradYear} onChange={(e) => setVerifGradYear(e.target.value)} placeholder="2019" />
            </div>
            <div className="field">
              <label htmlFor="v-doc">Document type</label>
              <select id="v-doc" value={verifDocType} onChange={(e) => setVerifDocType(e.target.value)}>
                {['NATIONAL_ID', 'PASSPORT', 'DEGREE_CERTIFICATE', 'TEACHING_LICENSE', 'EXPERIENCE_LETTER', 'BACKGROUND_CHECK', 'SELFIE'].map((t) => (
                  <option key={t} value={t}>{t.replace(/_/g, ' ').toLowerCase()}</option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor="v-file">Upload document</label>
              <input
                id="v-file"
                type="file"
                accept="image/jpeg,image/png,image/webp,application/pdf"
                disabled={!token || uploadBusy}
                onChange={(e) => {
                  const f = e.target.files?.[0]
                  if (f) uploadVerificationDocument(f)
                  e.target.value = ''
                }}
              />
              <span className="small muted">
                {uploadBusy ? 'Uploading…' : 'Choose a JPEG, PNG, WebP or PDF (max 8 MB).'}
              </span>
            </div>
            {verifUploads.length > 0 && (
              <ul className="list">
                {verifUploads.map((u, i) => (
                  <li key={i} className="small">
                    <span className="badge success">uploaded</span>{' '}
                    {u.document_type.replace(/_/g, ' ').toLowerCase()} — {u.name} ({Math.round(u.size / 1024)} KB)
                    <button className="btn-ghost btn-sm" style={{ marginLeft: 8 }}
                      onClick={() => setVerifUploads((prev) => prev.filter((_, j) => j !== i))}>
                      Remove
                    </button>
                  </li>
                ))}
              </ul>
            )}
            <button className="primary" onClick={submitVerification} disabled={!token}>Submit for review</button>
            {verifResult && <p className="hint">{verifResult}</p>}
          </div>
          <div>
            <h4>Submitted checks ({myVerifs.length})</h4>
            {myVerifs.length === 0
              ? <div className="empty">No verification submitted yet.</div>
              : (
                <ul className="list">
                  {myVerifs.map((v) => (
                    <li key={v.id}>
                      <span><b>{v.verification_type.replace(/_/g, ' ')}</b> <span className="muted small">· {when(v.submitted_at)}</span></span>
                      <span className={`badge ${v.status === 'APPROVED' ? 'success' : v.status === 'REJECTED' ? 'danger' : 'warning'}`}>{v.status}</span>
                    </li>
                  ))}
                </ul>
              )}
            <p className="hint" style={{ marginTop: 12 }}>Review is performed by operations or admin.</p>
          </div>
        </div>
        <hr className="divider" />
        <h4>Danger zone</h4>
        <div className="card-inset" style={{ marginTop: 0, borderColor: '#FECACA', background: 'var(--danger-50)' }}>
          <p className="hint" style={{ color: 'var(--danger-700)' }}>
            Deleting your account erases your identity data, delists your profile and cannot be undone. It is blocked
            while you have active bookings, open disputes or pending payouts.
          </p>
          <button className="btn-danger" onClick={deleteAccount} disabled={!token}>Delete my account</button>
        </div>
      </section>

      {/* -------------------------------------------------------- notifications */}
      <section className="card" id="notifications">
        <div className="card-head">
          <h2>Notifications</h2>
          <div className="row">
            <select value={notifFilter} onChange={(e) => setNotifFilter(e.target.value)} aria-label="Filter">
              <option value="">All categories</option>
              {['booking', 'session', 'session_report', 'payout', 'teacher_verification', 'dispute'].map((c) => (
                <option key={c} value={c}>{c.replace(/_/g, ' ')}</option>
              ))}
            </select>
            <button className="btn-sm" onClick={loadNotifications} disabled={!token}>Refresh</button>
          </div>
        </div>
        <p className="card-sub">Bookings, sessions, reports, payouts and verification updates.</p>
        {filteredNotifications.length === 0
          ? <div className="empty">No notification in this view.</div>
          : (
            <ul className="list">
              {filteredNotifications.map((n) => {
                const read = n.status === 'READ'
                return (
                  <li key={n.id} style={read ? { opacity: 0.62 } : { fontWeight: 600 }}>
                    <span>
                      <span aria-hidden="true">{NOTIFICATION_ICON[n.entity_type] || '🔔'}</span> {n.title}
                      <span className="muted small" style={{ fontWeight: 400 }}> — {n.body} · {when(n.created_at)}</span>
                    </span>
                    {!read && <button className="btn-sm" onClick={() => markRead(n.id)}>Mark read</button>}
                  </li>
                )
              })}
            </ul>
          )}
      </section>

      <p className="hint" style={{ textAlign: 'center' }}>
        Looking for the family side? <Link href="/parent">Open the parent console</Link>.
      </p>
    </>
  )
}
