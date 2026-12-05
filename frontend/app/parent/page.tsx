'use client'
import Link from 'next/link'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { apiGet, apiPatch, apiPost } from '../../lib/api'
import {
  NOTIFICATION_ICON,
  VERIFIED_STATUSES,
  attachSession,
  demoPassword,
  endSession,
  login as apiLogin,
  money,
  refundLabel,
  registerAndLogin,
  shortId,
  useActivity,
  useSessionToken,
  when,
  timeOnly,
} from '../../lib/ui'

// ---------------------------------------------------------------------------
// Parent console (UI round).
//
// Preserves every capability the Frontend × Backend Flow Audit v1.0 shipped
// (search → teacher detail → hold → pay → session report → disputes, plus R8
// account/dashboard and R12 notifications) and closes the UI-side gaps listed
// in EduTrust_UI_Round_Gap_Closure_v1.0.md:
//   G1  unreadable payment "refunds" (dead /payments/:id/refund-status call)
//   G2  no session selector for reviews/disputes when the list is empty
//   G3  teacher pick degraded to the first search row (no subject/slot choice)
//   G4  no student selector (single hardcoded student)
//   G5  landing-page search params (?subject_id/?academic_level_id/?mode) ignored
//   G6  stale copy ("Cancel/reschedule are R4/R5 — not implemented")
//   G7  no pending-payment affordance on a PAYMENT_PENDING booking
//   G8  navigation/jump links for a long page
// ---------------------------------------------------------------------------

type Opt = { id: string; code: string; name: string }

type TeacherRow = {
  teacher_id: string
  public_name: string
  verification_status: string
  teacher_subject_id: string
  subject_code: string
  academic_level_code: string
  price_amount: string
  currency: string
  slot_id: string
  starts_at: string
  ends_at: string
  mode: string
  completed_sessions_count: number
  verified_rating: string | null
  review_count: number
  attendance_rate: string | null
}

const SECTIONS = [
  ['#overview', 'Overview'],
  ['#search', 'Find a teacher'],
  ['#bookings', 'Bookings'],
  ['#payment', 'Payment'],
  ['#sessions', 'Sessions & reports'],
  ['#disputes', 'Reviews & disputes'],
  ['#notifications', 'Notifications'],
  ['#account', 'Account'],
]

export default function ParentConsole() {
  const [token, setToken] = useSessionToken('edutrust.parent.token')
  const { activity, push } = useActivity()

  // auth
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState(demoPassword())
  const [authBusy, setAuthBusy] = useState(false)
  const [authError, setAuthError] = useState('')

  // student / taxonomy / search
  const [students, setStudents] = useState<any[]>([])
  const [studentId, setStudentId] = useState('')
  const [newStudentName, setNewStudentName] = useState('')
  const [taxonomy, setTaxonomy] = useState<{ subjects: Opt[]; academic_levels: Opt[] }>({ subjects: [], academic_levels: [] })
  const [fMode, setFMode] = useState('')
  const [fSubject, setFSubject] = useState('')
  const [fLevel, setFLevel] = useState('')
  const [results, setResults] = useState<TeacherRow[] | null>(null)
  const [searchBusy, setSearchBusy] = useState(false)

  // teacher detail + chosen offer
  const [selected, setSelected] = useState<TeacherRow | null>(null)
  const [teacherDetail, setTeacherDetail] = useState<any | null>(null)
  const [trustProfile, setTrustProfile] = useState<any | null>(null)
  const [teacherReviews, setTeacherReviews] = useState<any[]>([])
  const [detailBusy, setDetailBusy] = useState(false)
  const [offerId, setOfferId] = useState('')
  const [slotId, setSlotId] = useState('')

  // bookings
  const [bookings, setBookings] = useState<any[]>([])
  const [bookingDetail, setBookingDetail] = useState<any | null>(null)
  const [cancelReason, setCancelReason] = useState('')
  const [cancelRefund, setCancelRefund] = useState(false)
  const [cancelResult, setCancelResult] = useState('')
  const [rescheduleSlots, setRescheduleSlots] = useState<any[]>([])
  const [rescheduleSlotId, setRescheduleSlotId] = useState('')
  const [rescheduleReason, setRescheduleReason] = useState('')
  const [rescheduleResult, setRescheduleResult] = useState('')

  // payments
  const [payments, setPayments] = useState<any[]>([])
  const [paymentDetail, setPaymentDetail] = useState<any | null>(null)

  // sessions
  const [sessions, setSessions] = useState<any[]>([])
  const [sessionId, setSessionId] = useState('')
  const [sessionDetail, setSessionDetail] = useState<any | null>(null)
  const [reportDetail, setReportDetail] = useState<any | null>(null)

  // reviews / disputes
  const [reviewSessionId, setReviewSessionId] = useState('')
  const [rating, setRating] = useState('5')
  const [reviewComment, setReviewComment] = useState('')
  const [reviewFeedback, setReviewFeedback] = useState('')
  const [myReviews, setMyReviews] = useState<any[]>([])
  const [disputeCategory, setDisputeCategory] = useState('SESSION_QUALITY')
  const [disputeDesc, setDisputeDesc] = useState('')
  const [myDisputes, setMyDisputes] = useState<any[]>([])
  const [disputeDetail, setDisputeDetail] = useState<any | null>(null)

  // notifications / account
  const [notifications, setNotifications] = useState<any[]>([])
  const [profile, setProfile] = useState<any | null>(null)
  const [dashboard, setDashboard] = useState<any | null>(null)
  const [pName, setPName] = useState('')
  const [pPhone, setPPhone] = useState('')
  const [pEmail, setPEmail] = useState('')
  const [pLang, setPLang] = useState('ar')
  const [profileResult, setProfileResult] = useState('')

  // ------------------------------------------------------------------ helpers
  const loadStudents = useCallback(async (tk = token) => {
    if (!tk) return
    try {
      const res: any = await apiGet('/api/v1/students', tk)
      const rows = res.data || []
      setStudents(rows)
      setStudentId((cur) => cur || rows[0]?.id || '')
      push(`Students: ${rows.length}`)
    } catch (e: any) {
      push(`Students rejected: ${e.message}`)
    }
  }, [token, push])

  const loadTaxonomy = useCallback(async () => {
    try {
      const res: any = await apiGet('/api/v1/taxonomy')
      setTaxonomy({ subjects: res.data.subjects || [], academic_levels: res.data.academic_levels || [] })
      return res.data
    } catch (e: any) {
      push(`Taxonomy rejected: ${e.message}`)
      return null
    }
  }, [push])

  const searchTeachers = useCallback(async (overrides?: { mode?: string; subject?: string; level?: string }) => {
    const mode = overrides?.mode ?? fMode
    const subject = overrides?.subject ?? fSubject
    const level = overrides?.level ?? fLevel
    const qs = new URLSearchParams()
    if (mode) qs.set('mode', mode)
    if (subject) qs.set('subject_id', subject)
    if (level) qs.set('academic_level_id', level)
    setSearchBusy(true)
    try {
      const res: any = await apiGet(`/api/v1/teachers/search?${qs.toString()}`, token)
      const rows: TeacherRow[] = res.data || []
      setResults(rows)
      push(`Search: ${rows.length} teacher(s) with an open slot`)
    } catch (e: any) {
      push(`Search rejected: ${e.message}`)
      setResults([])
    } finally {
      setSearchBusy(false)
    }
  }, [fMode, fSubject, fLevel, token, push])

  // G5: honour the landing page's ?subject_id / ?academic_level_id / ?mode
  useEffect(() => {
    const params = new URLSearchParams(window.location.search)
    const subject = params.get('subject_id') || ''
    const level = params.get('academic_level_id') || ''
    const mode = params.get('mode') || ''
    setFSubject(subject)
    setFLevel(level)
    setFMode(mode)
    void loadTaxonomy()
    if (mode || subject || level) {
      void searchTeachers({ subject, level, mode })
      push('Search filters applied from the landing page')
    }
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (token) {
      void loadStudents(token)
      void loadBookings(token)
      void loadSessions(token)
      void loadNotifications(token)
    }
  }, [token]) // eslint-disable-line react-hooks/exhaustive-deps

  async function loginExisting() {
    setAuthBusy(true); setAuthError('')
    try {
      const { token: tk, refreshToken } = await apiLogin(email.trim() || 'parent-dev@example.com', password)
      setToken(tk)
      attachSession(refreshToken, setToken, () => setToken(''))
      push('Signed in')
    } catch (e: any) {
      setAuthError(e.message)
    } finally {
      setAuthBusy(false)
    }
  }

  async function demoSignIn() {
    setAuthBusy(true); setAuthError('')
    const nextEmail = email.trim() || `parent-${Date.now()}@example.com`
    setEmail(nextEmail)
    try {
      const { token: tk, refreshToken } = await registerAndLogin('PARENT', nextEmail, 'Parent User')
      setToken(tk)
      attachSession(refreshToken, setToken, () => setToken(''))
      push('Demo parent account created and signed in')
    } catch (e: any) {
      setAuthError(e.message)
    } finally {
      setAuthBusy(false)
    }
  }

  async function signOut() {
    // Revoke the session server-side before dropping local state (the console
    // used to leave a live refresh token behind on "Sign out").
    await endSession(token)
    setToken('')
    setProfile(null); setDashboard(null); setBookings([]); setSessions([]); setNotifications([])
    push('Signed out')
  }

  async function createStudent() {
    const name = newStudentName.trim() || 'Ahmed'
    try {
      const res: any = await apiPost('/api/v1/students', { display_name: name }, token)
      setNewStudentName('')
      await loadStudents()
      setStudentId(res.data.id)
      push(`Student “${name}” created`)
    } catch (e: any) { push(`Student rejected: ${e.message}`) }
  }

  async function selectTeacher(r: TeacherRow) {
    setSelected(r)
    setOfferId(r.teacher_subject_id)
    setSlotId(r.slot_id)
    setTeacherDetail(null); setTrustProfile(null); setTeacherReviews([])
    setDetailBusy(true)
    try {
      const [detail, trust, revs] = await Promise.all([
        apiGet(`/api/v1/teachers/${r.teacher_id}`, token),
        apiGet(`/api/v1/teachers/${r.teacher_id}/trust-profile`, token),
        apiGet(`/api/v1/teachers/${r.teacher_id}/reviews`, token),
      ])
      setTeacherDetail((detail as any).data)
      setTrustProfile((trust as any).data)
      setTeacherReviews((revs as any).data || [])
      push(`${r.public_name}: profile, trust metrics and reviews loaded`)
    } catch (e: any) {
      push(`Teacher detail rejected: ${e.message}`)
    } finally {
      setDetailBusy(false)
    }
  }

  async function holdBooking() {
    if (!studentId || !offerId || !slotId) return
    try {
      const res: any = await apiPost(
        '/api/v1/bookings/hold',
        { student_id: studentId, teacher_subject_id: offerId, availability_slot_id: slotId },
        token,
        `hold-${crypto.randomUUID()}`,
      )
      push(`Slot held — booking ${shortId(res.data.booking.id)} (pay within the hold window)`)
      await loadBookings()
      await viewBooking(res.data.booking.id)
      document.getElementById('payment')?.scrollIntoView({ behavior: 'smooth' })
    } catch (e: any) { push(`Hold rejected: ${e.message}`) }
  }

  const loadBookings = useCallback(async (tk = token) => {
    if (!tk) return
    try {
      const res: any = await apiGet('/api/v1/bookings', tk)
      setBookings(res.data || [])
    } catch (e: any) { push(`Bookings rejected: ${e.message}`) }
  }, [token, push])

  const loadSessions = useCallback(async (tk = token) => {
    if (!tk) return
    try {
      const res: any = await apiGet('/api/v1/sessions', tk)
      const rows = res.data || []
      setSessions(rows)
      setReviewSessionId((cur) => cur || rows[0]?.id || '')
    } catch (e: any) { push(`Sessions rejected: ${e.message}`) }
  }, [token, push])

  async function viewBooking(id: string) {
    try {
      const res: any = await apiGet(`/api/v1/bookings/${id}`, token)
      setBookingDetail(res.data)
      push(`Booking ${shortId(id)} — ${res.data.status}`)
    } catch (e: any) { push(`Booking detail rejected: ${e.message}`) }
  }

  async function cancelBooking(id: string) {
    try {
      const res: any = await apiPost(
        `/api/v1/bookings/${id}/cancel`,
        { reason: cancelReason || 'Parent cancellation', requested_refund: cancelRefund },
        token,
        `cancel-${crypto.randomUUID()}`,
      )
      setCancelResult(`Cancelled${res.data.session_cancelled_id ? ' · session cancelled' : ''}${res.data.refund_id ? ` · refund review ${shortId(res.data.refund_id)}` : ''}`)
      setCancelReason(''); setCancelRefund(false)
      await loadBookings(); await viewBooking(id)
    } catch (e: any) { setCancelResult(`Cancel rejected: ${e.message}`) }
  }

  async function loadRescheduleSlots(teacherId: string) {
    try {
      const res: any = await apiGet(`/api/v1/teachers/${teacherId}`, token)
      setRescheduleSlots(res.data.available_slots || [])
      push(`Teacher slots for reschedule: ${(res.data.available_slots || []).length}`)
    } catch (e: any) { push(`Slots rejected: ${e.message}`) }
  }

  async function rescheduleBooking(id: string, status?: string) {
    let confirmActive = false
    if (status === 'BOOKED') {
      const ok = window.confirm(
        'This booking is paid and has a scheduled lesson. Rescheduling cancels the lesson and requests a refund review for the old payment, then creates a new hold at the new time. Continue?',
      )
      if (!ok) { setRescheduleResult('Reschedule cancelled — nothing changed.'); return }
      confirmActive = true
    }
    try {
      const res: any = await apiPost(
        `/api/v1/bookings/${id}/reschedule`,
        { new_availability_slot_id: rescheduleSlotId, reason: rescheduleReason || 'Parent reschedule', confirm_active_bookings: confirmActive },
        token,
        `resch-${crypto.randomUUID()}`,
      )
      const newId = res.data.booking.id
      setRescheduleResult(`Rescheduled to ${when(res.data.booking.scheduled_start)} — new booking ${shortId(newId)} (pay it to confirm)`)
      setRescheduleSlotId(''); setRescheduleReason(''); setRescheduleSlots([])
      await loadBookings(); await viewBooking(newId)
    } catch (e: any) { setRescheduleResult(`Reschedule rejected: ${e.message}`) }
  }

  async function loadPayments() {
    try {
      const res: any = await apiGet('/api/v1/bookings', token)
      // The parent-facing payment list is the set of payments reachable from
      // this parent's bookings (GET /payments is ADMIN-only by contract).
      const rows: any[] = []
      for (const b of res.data || []) {
        try {
          const detail: any = await apiGet(`/api/v1/bookings/${b.id}`, token)
          if (detail.data?.payment_id) rows.push({ ...detail.data.payment_summary, booking_id: b.id, booking_status: b.status })
        } catch { /* ignore per-booking read errors */ }
      }
      setPayments(rows)
      push(`Payments reachable from your bookings: ${rows.length}`)
    } catch (e: any) { push(`Payments rejected: ${e.message}`) }
  }

  async function initiatePayment(bookingId?: string) {
    const bid = bookingId || bookingDetail?.id
    if (!bid) return
    try {
      const res: any = await apiPost('/api/v1/payments/initiate', { booking_id: bid, provider: 'OTHER' }, token, `pay-${crypto.randomUUID()}`)
      push(`Payment ${shortId(res.data.payment.id)} pending — simulate the provider outcome`)
      await viewPayment(res.data.payment.id)
      await loadBookings()
    } catch (e: any) { push(`Payment initiate rejected: ${e.message}`) }
  }

  async function viewPayment(id?: string) {
    const pid = id || paymentDetail?.id
    if (!pid) return
    try {
      // G1: the single source of truth is GET /payments/:id — it already
      // includes refunds[] and provider_events[] (both merged below).
      const res: any = await apiGet(`/api/v1/payments/${pid}`, token)
      setPaymentDetail(res.data)
      push(`Payment ${res.data.status} — ${money(res.data.amount, res.data.currency)}`)
    } catch (e: any) { push(`Payment detail rejected: ${e.message}`) }
  }

  async function mockOutcome(kind: 'succeed' | 'fail') {
    if (!paymentDetail?.id) return
    try {
      const res: any = await apiPost(
        `/api/v1/payments/${paymentDetail.id}/mock/${kind}`,
        { provider_event_id: `evt-${crypto.randomUUID()}` },
        token,
      )
      push(`Mock ${kind}: payment ${res.data.payment_status}, booking ${res.data.booking_status}${res.data.session_id ? `, session created ${shortId(res.data.session_id)}` : ''}`)
      await viewPayment(paymentDetail.id)
      await loadBookings(); await loadSessions()
    } catch (e: any) { push(`Mock ${kind} rejected: ${e.message}`) }
  }

  async function openSession(id: string) {
    setSessionId(id)
    try {
      const [s, r] = await Promise.all([
        apiGet(`/api/v1/sessions/${id}`, token),
        apiGet(`/api/v1/sessions/${id}/report`, token).catch(() => ({ data: null } as any)),
      ])
      setSessionDetail((s as any).data)
      setReportDetail((r as any).data)
    } catch (e: any) { push(`Session detail rejected: ${e.message}`) }
  }

  async function submitReview() {
    if (!reviewSessionId) return
    try {
      const res: any = await apiPost(`/api/v1/sessions/${reviewSessionId}/review`, { rating: Number(rating), comment: reviewComment }, token, `rev-${crypto.randomUUID()}`)
      setReviewFeedback(`Review submitted (verified) — ${shortId(res.data.review.id)}`)
      setReviewComment('')
      await Promise.all([loadMyReviews(), loadSessions()])
    } catch (e: any) { setReviewFeedback(`Review rejected: ${e.message}`) }
  }

  async function loadMyReviews() {
    try {
      const res: any = await apiGet('/api/v1/reviews', token)
      setMyReviews(res.data || [])
    } catch (e: any) { push(`Reviews rejected: ${e.message}`) }
  }

  async function openDispute() {
    if (!reviewSessionId) return
    try {
      const res: any = await apiPost('/api/v1/disputes', { session_id: reviewSessionId, category: disputeCategory, description: disputeDesc }, token, `disp-${crypto.randomUUID()}`)
      push(`Dispute opened (${res.data.dispute.status}, priority ${res.data.dispute.priority})`)
      setDisputeDesc('')
      await loadMyDisputes()
      await viewDispute(res.data.dispute.id)
    } catch (e: any) { push(`Dispute rejected: ${e.message}`) }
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
    } catch (e: any) { push(`Dispute detail rejected: ${e.message}`) }
  }

  async function cancelDispute(id: string) {
    const reason = window.prompt('Cancellation reason (min 3 characters):')
    if (!reason || reason.trim().length < 3) return
    try {
      await apiPost(`/api/v1/disputes/${id}/cancel`, { reason: reason.trim() }, token, `disp-cancel-${crypto.randomUUID()}`)
      await loadMyDisputes(); await viewDispute(id)
      push('Dispute cancelled')
    } catch (e: any) { push(`Cancel rejected: ${e.message}`) }
  }

  const loadNotifications = useCallback(async (tk = token) => {
    if (!tk) return
    try {
      const res: any = await apiGet('/api/v1/notifications', tk)
      setNotifications(res.data || [])
    } catch (e: any) { push(`Notifications rejected: ${e.message}`) }
  }, [token, push])

  async function markRead(id: string) {
    try {
      await apiPost(`/api/v1/notifications/${id}/read`, {}, token)
      setNotifications((ns) => ns.map((n) => (n.id === id ? { ...n, status: 'READ' } : n)))
    } catch (e: any) { push(`Mark read rejected: ${e.message}`) }
  }

  function openNotificationTarget(n: any) {
    if (n.entity_type === 'session' || n.entity_type === 'session_report') {
      void openSession(n.entity_id)
      document.getElementById('sessions')?.scrollIntoView({ behavior: 'smooth' })
    } else if (n.entity_type === 'booking') {
      void viewBooking(n.entity_id)
      document.getElementById('bookings')?.scrollIntoView({ behavior: 'smooth' })
    } else {
      push(`Target: ${n.entity_type || '—'} ${shortId(n.entity_id)}`)
    }
  }

  async function loadProfile() {
    try {
      const res: any = await apiGet('/api/v1/parents/me', token)
      setProfile(res.data)
      setPName(res.data.full_name || ''); setPPhone(res.data.phone_e164 || '')
      setPEmail(res.data.email || ''); setPLang(res.data.preferred_locale || 'ar')
    } catch (e: any) { setProfileResult(`Profile rejected: ${e.message}`) }
  }

  async function saveProfile() {
    try {
      const res: any = await apiPatch('/api/v1/parents/me', {
        full_name: pName.trim(),
        phone_e164: pPhone.trim() || null,
        email: pEmail.trim() || null,
        preferred_locale: pLang,
      }, token)
      setProfile(res.data)
      setProfileResult('Profile saved — a login-identifier change is logged as a security event.')
    } catch (e: any) { setProfileResult(`Save rejected: ${e.message}`) }
  }

  async function loadDashboard() {
    try {
      const res: any = await apiGet('/api/v1/parents/me/dashboard', token)
      setDashboard(res.data)
    } catch (e: any) { push(`Dashboard rejected: ${e.message}`) }
  }

  async function deleteAccount() {
    const reason = window.prompt('Deletion reason (optional). This erases your identity data and cannot be undone. Type nothing and press OK to skip the reason; Cancel to abort.')
    if (reason === null) return
    try {
      await apiPost('/api/v1/account/delete', { reason: reason.trim() || undefined }, token, `del-${crypto.randomUUID()}`)
      push('Account deleted — identity erased')
      setToken('')
    } catch (e: any) { setProfileResult(`Deletion blocked: ${e.message}`) }
  }

  // ------------------------------------------------------------------ derived
  const selectedOffers = useMemo(() => (teacherDetail?.subjects || []) as any[], [teacherDetail])
  const selectedSlots = useMemo(() => (teacherDetail?.available_slots || []) as any[], [teacherDetail])
  const chosenOffer = selectedOffers.find((o) => o.teacher_subject_id === offerId)
  const unread = notifications.filter((n) => n.status !== 'READ').length
  const canHold = Boolean(studentId && offerId && slotId)
  const pendingBooking = bookingDetail && ['HELD', 'PAYMENT_PENDING'].includes(bookingDetail.status) ? bookingDetail : null
  const reviewableSessions = sessions.filter((s) => s.status === 'COMPLETED')

  const subjectLabel = (id: string) => {
    const s = taxonomy.subjects.find((x) => x.id === id)
    return s ? `${s.code} — ${s.name}` : shortId(id)
  }

  // ------------------------------------------------------------------- render
  return (
    <>
      <section className="console-hero">
        <span className="eyebrow">Parent console</span>
        <h1>Everything from search to session report</h1>
        <p>
          Search verified teachers, hold a slot, pay the fixed price and follow the lesson through to the teacher’s
          written report. Disputes and refunds stay visible at every step.
        </p>
        <div className="hero-meta">
          <span className="badge plain">{token ? 'Signed in' : 'Not signed in'}</span>
          {selected && <span className="badge plain">{selected.public_name} selected</span>}
          {studentId && <span className="badge plain">Student {shortId(studentId)}</span>}
          {unread > 0 && <span className="badge warning">{unread} unread notification{unread === 1 ? '' : 's'}</span>}
        </div>
      </section>

      <nav className="subnav" aria-label="Console sections">
        {SECTIONS.map(([href, label]) => <a key={href} href={href}>{label}</a>)}
        {token
          ? <span className="session-chip"><span className="dot on" aria-hidden="true" /> Signed in <button className="btn-ghost btn-sm" onClick={signOut} style={{ padding: '2px 6px' }}>Sign out</button></span>
          : <span className="session-chip"><span className="dot" aria-hidden="true" /> Demo mode</span>}
      </nav>

      {!token && (
        <section className="card">
          <div className="card-head">
            <h2>Sign in to the parent console</h2>
            <span className="badge info">DEV environment</span>
          </div>
          <p className="card-sub">
            Create a disposable demo parent account in one click, or sign in with an existing account. No real payment
            is ever taken here — the provider is mocked.
          </p>
          <div className="grid-2">
            <div className="stack">
              <div className="field">
                <label htmlFor="parent-email">Email</label>
                <input id="parent-email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="you@example.com" />
              </div>
              <div className="field">
                <label htmlFor="parent-password">Password</label>
                <input id="parent-password" type="password" value={password} onChange={(e) => setPassword(e.target.value)} />
              </div>
              <div className="cta-row">
                <button className="primary" onClick={demoSignIn} disabled={authBusy}>Create demo account &amp; sign in</button>
                <button onClick={loginExisting} disabled={authBusy}>Sign in with this account</button>
              </div>
              {authError && <div className="notice danger"><span><b>Sign-in failed.</b> {authError}</span></div>}
            </div>
            <div className="card-inset" style={{ marginTop: 0 }}>
              <h4>What you can do here</h4>
              <ul className="list">
                <li>Filter teachers by subject, level and format</li>
                <li>Inspect trust metrics and verified reviews</li>
                <li>Hold a slot and walk the mocked payment</li>
                <li>Read the session report and open a dispute</li>
              </ul>
            </div>
          </div>
        </section>
      )}

      {/* ------------------------------------------------------------ overview */}
      <section className="card" id="overview">
        <div className="card-head">
          <h2>Overview</h2>
          <div className="row">
            <button className="btn-sm" onClick={loadDashboard} disabled={!token}>Load dashboard</button>
            <button className="btn-sm" onClick={() => loadStudents()} disabled={!token}>Reload students</button>
          </div>
        </div>
        <p className="card-sub">Students you manage, plus the bookings, sessions, reviews and disputes waiting on you.</p>
        <div className="grid-4">
          <div className="kv"><div><dt>Students</dt><dd>{dashboard?.students?.count ?? students.length}</dd></div></div>
          <div className="kv"><div><dt>Upcoming bookings</dt><dd>{dashboard?.bookings?.upcoming ?? '—'}</dd></div></div>
          <div className="kv"><div><dt>Action required</dt><dd>{dashboard?.bookings?.action_required ?? '—'}</dd></div></div>
          <div className="kv"><div><dt>Unread</dt><dd>{dashboard?.notifications?.unread ?? unread}</dd></div></div>
        </div>
        {dashboard?.next_session && (
          <p className="hint" style={{ marginTop: 12 }}>
            Next session: {when(dashboard.next_session.scheduled_start)} ({dashboard.next_session.status})
          </p>
        )}
        <hr className="divider" />
        <div className="grid-2">
          <div>
            <h4>Your students</h4>
            {students.length === 0
              ? <div className="empty">No students yet — add one below, it takes a second.</div>
              : (
                <ul className="list">
                  {students.map((s) => (
                    <li key={s.id}>
                      <span>
                        <b>{s.display_name}</b>
                        <span className="muted small"> · {shortId(s.id)}</span>
                      </span>
                      <button
                        className={studentId === s.id ? 'primary btn-sm' : 'btn-sm'}
                        onClick={() => setStudentId(s.id)}
                        disabled={studentId === s.id}
                      >
                        {studentId === s.id ? 'Selected for booking' : 'Use for booking'}
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            <div className="row" style={{ marginTop: 12 }}>
              <input placeholder="student display name" value={newStudentName} onChange={(e) => setNewStudentName(e.target.value)} />
              <button onClick={createStudent} disabled={!token}>Add student</button>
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

      {/* -------------------------------------------------------------- search */}
      <section className="card" id="search">
        <div className="card-head">
          <h2>Find a teacher</h2>
          <span className="badge info">Flow · Search</span>
        </div>
        <p className="card-sub">
          Results only include teachers with a genuinely open slot. Pick a result to load the full profile, trust
          metrics and public reviews, then choose the subject offering and slot before holding.
        </p>
        <div className="toolbar">
          <select value={fMode} onChange={(e) => setFMode(e.target.value)} aria-label="Format">
            <option value="">Any format</option>
            {['ONLINE', 'IN_PERSON', 'HYBRID'].map((m) => <option key={m} value={m}>{m}</option>)}
          </select>
          <select value={fSubject} onChange={(e) => setFSubject(e.target.value)} aria-label="Subject">
            <option value="">Any subject</option>
            {taxonomy.subjects.map((s) => <option key={s.id} value={s.id}>{s.code} — {s.name}</option>)}
          </select>
          <select value={fLevel} onChange={(e) => setFLevel(e.target.value)} aria-label="Academic level">
            <option value="">Any level</option>
            {taxonomy.academic_levels.map((l) => <option key={l.id} value={l.id}>{l.code} — {l.name}</option>)}
          </select>
          <button className="primary" onClick={() => searchTeachers()} disabled={searchBusy}>
            {searchBusy ? 'Searching…' : 'Search'}
          </button>
          <button onClick={() => { setFMode(''); setFSubject(''); setFLevel(''); setResults(null) }}>Clear</button>
        </div>

        {results !== null && (
          results.length === 0
            ? <div className="empty">No teacher currently matches those filters. Try widening the subject or level.</div>
            : (
              <div className="tablewrap">
                <table className="data">
                  <thead>
                    <tr><th>Teacher</th><th>Verification</th><th>Offering</th><th>Price</th><th>Rating</th><th>Next slot</th><th /></tr>
                  </thead>
                  <tbody>
                    {results.map((r) => (
                      <tr key={`${r.teacher_id}-${r.slot_id}`}>
                        <td><b>{r.public_name}</b></td>
                        <td><span className={`badge ${VERIFIED_STATUSES.includes(r.verification_status) ? 'success' : 'muted'}`}>{r.verification_status.replace(/_/g, ' ')}</span></td>
                        <td>{r.subject_code} · {r.academic_level_code}</td>
                        <td className="nowrap">{money(r.price_amount, r.currency)}</td>
                        <td className="nowrap">{r.verified_rating ? `${Number(r.verified_rating).toFixed(1)}★ (${r.completed_sessions_count})` : 'new'}</td>
                        <td className="nowrap">{when(r.starts_at)}</td>
                        <td><button className={selected?.teacher_id === r.teacher_id ? 'primary btn-sm' : 'btn-sm'} onClick={() => selectTeacher(r)}>Select</button></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )
        )}

        {selected && (
          <div className="card-inset">
            {detailBusy && <p className="hint">Loading profile…</p>}
            {teacherDetail && (
              <>
                <div className="card-head" style={{ marginBottom: 8 }}>
                  <h3 style={{ margin: 0 }}>{teacherDetail.public_name}</h3>
                  <div className="row">
                    <span className="badge info">{teacherDetail.verification_status.replace(/_/g, ' ')}</span>
                    <span className="badge muted">{teacherDetail.listing_status}</span>
                  </div>
                </div>
                <p className="hint">
                  {teacherDetail.bio || 'No bio yet'}
                  {teacherDetail.experience_years ? ` · ${teacherDetail.experience_years} years' experience` : ''}
                  {teacherDetail.languages?.length ? ` · speaks ${teacherDetail.languages.join(', ')}` : ''}
                </p>
                {trustProfile && (
                  <dl className="kv" style={{ margin: '12px 0' }}>
                    <div><dt>Completed sessions</dt><dd>{trustProfile.completed_sessions_count}</dd></div>
                    <div><dt>Verified rating</dt><dd>{trustProfile.verified_rating ? `${Number(trustProfile.verified_rating).toFixed(1)} / 5` : 'New'}</dd></div>
                    <div><dt>Reviews</dt><dd>{trustProfile.review_count}</dd></div>
                    <div><dt>Attendance</dt><dd>{trustProfile.attendance_rate ?? '—'}{trustProfile.attendance_rate ? '%' : ''}</dd></div>
                    <div><dt>Identity</dt><dd>{trustProfile.identity_verified ? 'Verified' : 'Pending'}</dd></div>
                    <div><dt>Qualifications</dt><dd>{trustProfile.qualifications_verified ? 'Verified' : 'Pending'}</dd></div>
                  </dl>
                )}
                <div className="grid-2">
                  <div>
                    <h4>Choose the offering</h4>
                    {selectedOffers.length === 0
                      ? <p className="hint">No active offering.</p>
                      : (
                        <div className="stack">
                          {selectedOffers.map((o) => (
                            <label key={o.teacher_subject_id} className="row" style={{ gap: 10, fontWeight: 500, cursor: 'pointer' }}>
                              <input
                                type="radio"
                                name="offer"
                                checked={offerId === o.teacher_subject_id}
                                onChange={() => setOfferId(o.teacher_subject_id)}
                              />
                              <span>
                                <b>{o.subject_name}</b> · {o.academic_level_name} — {money(o.price_amount, o.currency)} / {o.session_duration_minutes} min
                              </span>
                            </label>
                          ))}
                        </div>
                      )}
                  </div>
                  <div>
                    <h4>Choose the slot</h4>
                    {selectedSlots.length === 0
                      ? <p className="hint">No open slot right now.</p>
                      : (
                        <div className="stack">
                          {selectedSlots.map((s) => (
                            <label key={s.id} className="row" style={{ gap: 10, fontWeight: 500, cursor: 'pointer' }}>
                              <input type="radio" name="slot" checked={slotId === s.id} onChange={() => setSlotId(s.id)} />
                              <span>{when(s.starts_at)} → {timeOnly(s.ends_at)} <span className="muted small">({s.mode})</span></span>
                            </label>
                          ))}
                        </div>
                      )}
                  </div>
                </div>
                <hr className="divider" />
                <div className="row" style={{ justifyContent: 'space-between' }}>
                  <p className="hint" style={{ margin: 0 }}>
                    Booking for <b>{students.find((s) => s.id === studentId)?.display_name || 'no student selected'}</b>
                    {chosenOffer ? <> · {chosenOffer.subject_name} at {money(chosenOffer.price_amount, chosenOffer.currency)}</> : null}
                    {' · '}slot {slotId ? shortId(slotId) : 'not chosen'}
                  </p>
                  <button className="primary" onClick={holdBooking} disabled={!canHold}>
                    Hold this slot
                  </button>
                </div>
                {!studentId && <div className="notice warning"><span>Add or select a student above before holding a slot.</span></div>}

                <hr className="divider" />
                <h4>Public reviews ({teacherReviews.length})</h4>
                {teacherReviews.length === 0
                  ? <p className="hint">No public review yet.</p>
                  : (
                    <ul className="list">
                      {teacherReviews.map((r) => (
                        <li key={r.id}>
                          <span>{'★'.repeat(Math.max(0, Math.min(5, Number(r.rating) || 0)))}{'☆'.repeat(Math.max(0, 5 - (Number(r.rating) || 0)))} <span className="muted small">{r.comment || 'No comment'}</span></span>
                          {r.is_verified && <span className="badge success">verified</span>}
                        </li>
                      ))}
                    </ul>
                  )}
              </>
            )}
          </div>
        )}
      </section>

      {/* ------------------------------------------------------------ bookings */}
      <section className="card" id="bookings">
        <div className="card-head">
          <h2>Bookings</h2>
          <div className="row">
            <span className="badge info">Flow · Book</span>
            <button className="btn-sm" onClick={() => loadBookings()} disabled={!token}>Reload</button>
          </div>
        </div>
        <p className="card-sub">Every booking with its state, price and refund summary. Cancel or reschedule from the detail panel.</p>
        {bookings.length === 0
          ? <div className="empty">No booking yet — search for a teacher and hold a slot.</div>
          : (
            <div className="tablewrap">
              <table className="data">
                <thead><tr><th>Booking</th><th>Status</th><th>Teacher</th><th>When</th><th>Price</th><th /></tr></thead>
                <tbody>
                  {bookings.map((b) => (
                    <tr key={b.id}>
                      <td className="mono">{shortId(b.id)}</td>
                      <td><span className={`badge ${b.status === 'BOOKED' ? 'success' : b.status === 'CANCELLED' ? 'muted' : 'warning'}`}>{b.status}</span></td>
                      <td>{b.teacher_name}</td>
                      <td className="nowrap">{when(b.scheduled_start)}</td>
                      <td className="nowrap">{money(b.price_amount, b.currency)}</td>
                      <td><button className="btn-sm" onClick={() => viewBooking(b.id)}>Open</button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

        {bookingDetail && (
          <div className="card-inset">
            <div className="card-head" style={{ marginBottom: 8 }}>
              <h3 style={{ margin: 0 }}>Booking {shortId(bookingDetail.id)}</h3>
              <span className="badge info">{bookingDetail.status}</span>
            </div>
            <p className="hint">
              {when(bookingDetail.scheduled_start)} → {timeOnly(bookingDetail.scheduled_end)} · {money(bookingDetail.price_amount, bookingDetail.currency)}
            </p>
            {bookingDetail.refund_summary?.has_refund_activity && (
              <div className="notice info">
                <span>
                  <b>Refund:</b> {refundLabel(bookingDetail.refund_summary.active_refund_status)}
                  {bookingDetail.refund_summary.active_refund_status ? ' (active)' : ''} · approved total{' '}
                  {money(bookingDetail.refund_summary.total_approved_refund_amount, bookingDetail.refund_summary.currency)}
                </span>
              </div>
            )}

            {/* G7: pending-payment affordance */}
            {pendingBooking && (
              <div className="notice warning">
                <span style={{ flex: 1 }}>
                  <b>This booking needs a payment.</b> It is held ({pendingBooking.status}) — complete the mocked payment to confirm the lesson.
                </span>
                <button className="primary btn-sm" onClick={() => initiatePayment(pendingBooking.id)} disabled={!token}>Pay now</button>
              </div>
            )}

            {['HELD', 'PAYMENT_PENDING', 'BOOKED'].includes(bookingDetail.status) && (
              <div className="grid-2" style={{ marginTop: 12 }}>
                <div>
                  <h4>Cancel</h4>
                  <div className="stack">
                    <input placeholder="reason (min 3 characters)" value={cancelReason} onChange={(e) => setCancelReason(e.target.value)} />
                    <label className="row" style={{ fontWeight: 500, gap: 8 }}>
                      <input type="checkbox" checked={cancelRefund} onChange={(e) => setCancelRefund(e.target.checked)} />
                      Ask for a refund review (paid bookings only)
                    </label>
                    <button className="btn-danger" onClick={() => cancelBooking(bookingDetail.id)} disabled={cancelReason.trim().length < 3}>
                      Cancel booking
                    </button>
                    <p className="hint">
                      Free cancellation until the session starts; afterwards operations handles it. A refund request on a
                      paid booking enters the reviewed refund workflow.
                    </p>
                    {cancelResult && <p className="hint">{cancelResult}</p>}
                  </div>
                </div>
                <div>
                  <h4>Reschedule</h4>
                  <div className="stack">
                    <button className="btn-sm" onClick={() => loadRescheduleSlots(bookingDetail.teacher_id)} disabled={!token}>
                      Load this teacher’s open slots
                    </button>
                    <select value={rescheduleSlotId} onChange={(e) => setRescheduleSlotId(e.target.value)} disabled={!rescheduleSlots.length}>
                      <option value="">Choose a new slot…</option>
                      {rescheduleSlots.map((s) => (
                        <option key={s.id} value={s.id}>{when(s.starts_at)} ({s.mode})</option>
                      ))}
                    </select>
                    <input placeholder="reason (min 3 characters)" value={rescheduleReason} onChange={(e) => setRescheduleReason(e.target.value)} />
                    <button
                      onClick={() => rescheduleBooking(bookingDetail.id, bookingDetail.status)}
                      disabled={!rescheduleSlotId || rescheduleReason.trim().length < 3}
                    >
                      Reschedule booking
                    </button>
                    <p className="hint">Rescheduling cancels this booking and creates a linked replacement; a paid lesson triggers a refund review.</p>
                    {rescheduleResult && <p className="hint">{rescheduleResult}</p>}
                  </div>
                </div>
              </div>
            )}
          </div>
        )}
      </section>

      {/* ------------------------------------------------------------- payment */}
      <section className="card" id="payment">
        <div className="card-head">
          <h2>Payment</h2>
          <span className="badge info">Flow · Pay</span>
        </div>
        <p className="card-sub">
          Payments are mocked in this environment: initiate, then simulate the provider outcome. The panel renders the
          authoritative payment state with its refunds and, for operations, its provider events.
        </p>
        <div className="toolbar">
          <button
            className="primary"
            onClick={() => initiatePayment()}
            disabled={!token || !(bookingDetail && ['HELD', 'PAYMENT_PENDING'].includes(bookingDetail.status))}
          >
            Initiate payment for the open booking
          </button>
          <button onClick={() => mockOutcome('succeed')} disabled={!paymentDetail || paymentDetail.status === 'CONFIRMED'}>Mock success</button>
          <button onClick={() => mockOutcome('fail')} disabled={!paymentDetail || paymentDetail.status !== 'PENDING'}>Mock failure</button>
          <button onClick={() => viewPayment()} disabled={!paymentDetail}>Refresh</button>
        </div>
        {!paymentDetail
          ? <div className="empty">No payment open. Hold a booking, then initiate the payment.</div>
          : (
            <div className="card-inset">
              <div className="card-head" style={{ marginBottom: 8 }}>
                <h3 style={{ margin: 0 }}>Payment {shortId(paymentDetail.id)}</h3>
                <span className={`badge ${paymentDetail.status === 'CONFIRMED' ? 'success' : paymentDetail.status === 'FAILED' ? 'danger' : 'warning'}`}>
                  {paymentDetail.status}
                </span>
              </div>
              <dl className="kv" style={{ marginBottom: 12 }}>
                <div><dt>Amount</dt><dd>{money(paymentDetail.amount, paymentDetail.currency)}</dd></div>
                <div><dt>Provider</dt><dd>{paymentDetail.provider}</dd></div>
                <div><dt>Booking</dt><dd>{shortId(paymentDetail.booking_id)} ({paymentDetail.booking_status})</dd></div>
                <div><dt>Initiated</dt><dd style={{ fontSize: 13 }}>{when(paymentDetail.initiated_at)}</dd></div>
                <div><dt>Confirmed</dt><dd style={{ fontSize: 13 }}>{paymentDetail.confirmed_at ? when(paymentDetail.confirmed_at) : '—'}</dd></div>
                <div><dt>Failed</dt><dd style={{ fontSize: 13 }}>{paymentDetail.failed_at ? when(paymentDetail.failed_at) : '—'}</dd></div>
              </dl>
              <h4>Refunds</h4>
              {(paymentDetail.refunds || []).length === 0
                ? <p className="hint">No refund on this payment.</p>
                : (
                  <ul className="list">
                    {(paymentDetail.refunds as any[]).map((r) => (
                      <li key={r.refund_id || r.id}>
                        <span>{refundLabel(r.status)} <span className="muted small">· {r.refund_type || 'refund'} {shortId(r.refund_id || r.id)}</span></span>
                        <span className="small">{r.approved_amount ? money(r.approved_amount, r.currency) : `requested ${money(r.requested_amount, r.currency)}`}</span>
                      </li>
                    ))}
                  </ul>
                )}
              {(paymentDetail.provider_events || []).length > 0 && (
                <>
                  <h4 style={{ marginTop: 14 }}>Provider events</h4>
                  <ul className="list">
                    {(paymentDetail.provider_events as any[]).map((e) => (
                      <li key={e.id}>
                        <span>{e.event_type} <span className="muted small">· {e.status}</span></span>
                        <span className="mono small">{when(e.received_at)}</span>
                      </li>
                    ))}
                  </ul>
                </>
              )}
              <p className="hint" style={{ marginTop: 10 }}>
                Terminal success is reported as <code>CONFIRMED</code>. Raw provider payloads are never exposed by the API.
              </p>
            </div>
          )}
        <div className="row" style={{ marginTop: 10 }}>
          <button className="btn-sm" onClick={loadPayments} disabled={!token}>Refresh payment index</button>
          {payments.length > 0 && <span className="hint">{payments.length} payment(s) reachable from your bookings</span>}
        </div>
      </section>

      {/* ------------------------------------------------------------ sessions */}
      <section className="card" id="sessions">
        <div className="card-head">
          <h2>Sessions &amp; reports</h2>
          <div className="row">
            <span className="badge info">Flow · Session report</span>
            <button className="btn-sm" onClick={() => loadSessions()} disabled={!token}>Reload</button>
          </div>
        </div>
        <p className="card-sub">Select a session to read its lifecycle state and the teacher’s report: topics, skills, participation, homework, revision and objectives.</p>
        {sessions.length === 0
          ? <div className="empty">No session yet. A session is created when a payment is confirmed.</div>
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
        {sessionDetail && (
          <div className="card-inset">
            <div className="card-head" style={{ marginBottom: 8 }}>
              <h3 style={{ margin: 0 }}>Session {shortId(sessionDetail.id)}</h3>
              <span className="badge info">{sessionDetail.status}</span>
            </div>
            <p className="hint">
              attendance {sessionDetail.attendance_status ? sessionDetail.attendance_status.replace(/_/g, ' ') : '—'} · {when(sessionDetail.scheduled_start)} → {timeOnly(sessionDetail.scheduled_end)}
              {sessionDetail.actual_start ? ` · started ${timeOnly(sessionDetail.actual_start)}` : ''}
            </p>
            {reportDetail ? (
              <>
                <h4>Teacher report {reportDetail.is_corrected ? '(corrected)' : ''}</h4>
                <dl className="kv" style={{ marginBottom: 12 }}>
                  <div><dt>Participation</dt><dd>{reportDetail.participation || '—'}</dd></div>
                  <div><dt>Progress indicator</dt><dd>{reportDetail.progress_indicator ?? '—'}</dd></div>
                </dl>
                <div className="grid-2">
                  <div>
                    <p><b>Topics covered:</b> {(reportDetail.topics_covered || []).join(', ') || '—'}</p>
                    <p><b>Skills practiced:</b> {(reportDetail.skills_practiced || []).join(', ') || '—'}</p>
                    <p><b>Next objectives:</b> {(reportDetail.next_objectives || []).join(', ') || '—'}</p>
                  </div>
                  <div>
                    <p><b>Observations:</b> {reportDetail.teacher_observations || '—'}</p>
                    <p><b>Homework:</b> {reportDetail.homework || '—'}</p>
                    <p><b>Recommended revision:</b> {reportDetail.recommended_revision || '—'}</p>
                  </div>
                </div>
                {(reportDetail.progress_events || []).length > 0 && (
                  <ul className="list">
                    {(reportDetail.progress_events as any[]).map((pe) => (
                      <li key={pe.id}><span className="small muted">progress · {pe.topic || pe.event_type}{pe.note ? ` — ${pe.note}` : ''}</span></li>
                    ))}
                  </ul>
                )}
              </>
            ) : (
              <div className="notice"><span>No report submitted for this session yet — the teacher files it after the lesson.</span></div>
            )}
          </div>
        )}
      </section>

      {/* ------------------------------------------------------ reviews/disputes */}
      <section className="card" id="disputes">
        <div className="card-head">
          <h2>Reviews &amp; disputes</h2>
          <span className="badge info">Flow · Review &amp; dispute</span>
        </div>
        <p className="card-sub">
          Only completed sessions can be reviewed, so your review is a record of a real lesson. A dispute opens on a
          selected session and is resolved by operations with a recorded decision.
        </p>
        {reviewableSessions.length === 0 && (
          <div className="notice warning">
            <span>No completed session to review yet — reviews unlock once a lesson is completed.</span>
          </div>
        )}
        <div className="grid-2">
          <div>
            <h4>Leave a verified review</h4>
            <div className="stack">
              <select value={reviewSessionId} onChange={(e) => setReviewSessionId(e.target.value)} aria-label="Session">
                <option value="">Select a session…</option>
                {(reviewableSessions.length ? reviewableSessions : sessions).map((s) => (
                  <option key={s.id} value={s.id}>{s.status} · {shortId(s.id)} · {when(s.scheduled_start)}</option>
                ))}
              </select>
              <select value={rating} onChange={(e) => setRating(e.target.value)} aria-label="Rating">
                {[5, 4, 3, 2, 1].map((n) => <option key={n} value={n}>{'★'.repeat(n)} ({n})</option>)}
              </select>
              <input placeholder="What stood out about the lesson?" value={reviewComment} onChange={(e) => setReviewComment(e.target.value)} />
              <div className="row">
                <button className="primary" onClick={submitReview} disabled={!token || !reviewSessionId}>Submit review</button>
                <button className="btn-sm" onClick={loadMyReviews} disabled={!token}>My reviews</button>
              </div>
              {reviewFeedback && <p className="hint">{reviewFeedback}</p>}
            </div>
          </div>
          <div>
            <h4>Open a dispute</h4>
            <div className="stack">
              <select value={disputeCategory} onChange={(e) => setDisputeCategory(e.target.value)} aria-label="Dispute category">
                {['SESSION_QUALITY', 'TEACHER_NO_SHOW', 'STUDENT_NO_SHOW', 'PAYMENT_REFUND', 'SAFETY', 'REPORT_ISSUE', 'OTHER'].map((c) => (
                  <option key={c} value={c}>{c.replace(/_/g, ' ')}</option>
                ))}
              </select>
              <input placeholder="What happened? (required)" value={disputeDesc} onChange={(e) => setDisputeDesc(e.target.value)} />
              <div className="row">
                <button onClick={openDispute} disabled={!token || !reviewSessionId || disputeDesc.trim().length < 3}>Open dispute</button>
                <button className="btn-sm" onClick={loadMyDisputes} disabled={!token}>My disputes</button>
              </div>
            </div>
          </div>
        </div>

        {myReviews.length > 0 && (
          <>
            <hr className="divider" />
            <h4>My reviews</h4>
            <ul className="list">
              {myReviews.map((r) => (
                <li key={r.id}>
                  <span>{'★'.repeat(Math.max(0, Number(r.rating) || 0))} <span className="muted small">{r.comment || 'No comment'}</span></span>
                  <span className={`badge ${r.is_verified ? 'success' : 'muted'}`}>{r.is_verified ? 'verified' : r.status || 'pending'}</span>
                </li>
              ))}
            </ul>
          </>
        )}

        {myDisputes.length > 0 && (
          <>
            <hr className="divider" />
            <h4>My disputes</h4>
            <ul className="list">
              {myDisputes.map((d) => (
                <li key={d.id}>
                  <span>
                    <b>{d.category.replace(/_/g, ' ')}</b> <span className={`badge ${d.status === 'OPEN' ? 'warning' : d.status === 'RESOLVED' ? 'success' : 'muted'}`}>{d.status}</span>
                    <span className="muted small"> · priority {d.priority} · {when(d.created_at)}</span>
                  </span>
                  <button className="btn-sm" onClick={() => viewDispute(d.id)}>Timeline</button>
                </li>
              ))}
            </ul>
          </>
        )}

        {disputeDetail && (
          <div className="card-inset">
            <div className="card-head" style={{ marginBottom: 8 }}>
              <h3 style={{ margin: 0 }}>Dispute {disputeDetail.category.replace(/_/g, ' ')}</h3>
              <span className={`badge ${disputeDetail.status === 'OPEN' ? 'warning' : 'success'}`}>{disputeDetail.status}</span>
            </div>
            <p className="hint">
              opened {when(disputeDetail.created_at)}
              {disputeDetail.resolved_at ? ` · resolved ${when(disputeDetail.resolved_at)}` : ''} · priority {disputeDetail.priority}
            </p>
            <p>{disputeDetail.description || 'No description provided.'}</p>
            {disputeDetail.resolution && (
              <div className="notice success">
                <span><b>Resolution:</b> {disputeDetail.resolution}{disputeDetail.resolution_action ? ` (${disputeDetail.resolution_action})` : ''}</span>
              </div>
            )}
            {(disputeDetail.linked_refunds || []).length > 0 && (
              <ul className="list">
                {(disputeDetail.linked_refunds as any[]).map((r) => (
                  <li key={r.refund_id}>
                    <span>{refundLabel(r.status)}</span>
                    <span className="small">{r.approved_amount ? money(r.approved_amount, r.currency) : '—'}</span>
                  </li>
                ))}
              </ul>
            )}
            {disputeDetail.status === 'OPEN' && disputeDetail.category !== 'SAFETY' && (
              <button className="btn-sm" onClick={() => cancelDispute(disputeDetail.id)}>Cancel this dispute</button>
            )}
            {disputeDetail.status === 'OPEN' && disputeDetail.category === 'SAFETY' && (
              <p className="hint">Safety disputes cannot be withdrawn — the platform must review and conclude them.</p>
            )}
          </div>
        )}
      </section>

      {/* ------------------------------------------------------- notifications */}
      <section className="card" id="notifications">
        <div className="card-head">
          <h2>Notifications</h2>
          <button className="btn-sm" onClick={() => loadNotifications()} disabled={!token}>Refresh</button>
        </div>
        <p className="card-sub">Unread entries are emphasised. Open the related booking or session directly.</p>
        {notifications.length === 0
          ? <div className="empty">No notification yet.</div>
          : (
            <ul className="list">
              {notifications.map((n) => {
                const read = n.status === 'READ'
                return (
                  <li key={n.id} style={read ? { opacity: 0.62 } : { fontWeight: 600 }}>
                    <span>
                      <span aria-hidden="true">{NOTIFICATION_ICON[n.entity_type] || '🔔'}</span> {n.title}
                      <span className="muted small" style={{ fontWeight: 400 }}> — {n.body} · {when(n.created_at)}</span>
                    </span>
                    <span className="row" style={{ gap: 6 }}>
                      {n.entity_id && <button className="btn-sm btn-ghost" onClick={() => openNotificationTarget(n)}>Open</button>}
                      {!read && <button className="btn-sm" onClick={() => markRead(n.id)}>Mark read</button>}
                    </span>
                  </li>
                )
              })}
            </ul>
          )}
      </section>

      {/* ------------------------------------------------------------ account */}
      <section className="card" id="account">
        <div className="card-head">
          <h2>Account</h2>
          <div className="row">
            <button className="btn-sm" onClick={loadProfile} disabled={!token}>Load profile</button>
          </div>
        </div>
        <p className="card-sub">
          Name, contact details and preferred language (ar / fr / en). Changing email or phone changes your login
          identifier and is recorded as a security event.
        </p>
        <div className="grid-2">
          <div className="stack">
            <div className="field">
              <label htmlFor="p-name">Full name</label>
              <input id="p-name" value={pName} onChange={(e) => setPName(e.target.value)} placeholder="Load your profile first" />
            </div>
            <div className="field">
              <label htmlFor="p-phone">Phone (E.164)</label>
              <input id="p-phone" value={pPhone} onChange={(e) => setPPhone(e.target.value)} placeholder="+213…" />
            </div>
            <div className="field">
              <label htmlFor="p-email">Email</label>
              <input id="p-email" value={pEmail} onChange={(e) => setPEmail(e.target.value)} />
            </div>
            <div className="field">
              <label htmlFor="p-lang">Preferred language</label>
              <select id="p-lang" value={pLang} onChange={(e) => setPLang(e.target.value)}>
                {[['ar', 'العربية'], ['fr', 'Français'], ['en', 'English']].map(([v, l]) => (
                  <option key={v} value={v}>{l}</option>
                ))}
              </select>
            </div>
            <button className="primary" onClick={saveProfile} disabled={!token || !pName.trim()}>Save profile</button>
            {profileResult && <p className="hint">{profileResult}</p>}
          </div>
          <div>
            <h4>Danger zone</h4>
            <div className="card-inset" style={{ marginTop: 0, borderColor: '#FECACA', background: 'var(--danger-50)' }}>
              <p className="hint" style={{ color: 'var(--danger-700)' }}>
                Deleting your account removes your identity data (name, email, phone) and cannot be undone.
                Binding/payment history is retained for legal and finance records. Deletion is blocked while you have
                active bookings, open disputes or pending refunds — the rejection lists what to close first.
              </p>
              <button className="btn-danger" onClick={deleteAccount} disabled={!token}>Delete my account</button>
            </div>
            <p className="hint" style={{ marginTop: 14 }}>
              Need a different role? <Link href="/teacher">Open the teacher console</Link> or{' '}
              <Link href="/">go back to the landing page</Link>.
            </p>
          </div>
        </div>
      </section>
    </>
  )
}
