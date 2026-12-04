'use client'
import { useState } from 'react'
import { apiGet, apiPatch, apiPost } from '../../lib/api'

// Frontend Flow Audit v1.0 — the five named flows (search, book, pay,
// session report, disputes) are rendered end-to-end on this page against
// the existing backend surface (audit doc: EduTrust_Frontend_Backend_Flow_
// Audit_v1.0.md).
export default function ParentDashboardShell() {
  const [email, setEmail] = useState(`parent-${Date.now()}@example.com`)
  const [password] = useState('StrongPassword123!')
  const [token, setToken] = useState('')
  const [studentId, setStudentId] = useState('')
  const [log, setLog] = useState<string[]>([])
  const addLog = (m: string) => setLog((l) => [m, ...l].slice(0, 12))

  // ---- Search flow ----
  const VERIFIED_STATUSES = ['IDENTITY_VERIFIED', 'QUALIFICATION_REVIEWED']
  const [taxonomy, setTaxonomy] = useState<{ subjects: any[]; academic_levels: any[] }>({ subjects: [], academic_levels: [] })
  const [fMode, setFMode] = useState('')
  const [fSubject, setFSubject] = useState('')
  const [fLevel, setFLevel] = useState('')
  const [searchResults, setSearchResults] = useState<any[]>([])
  const [selectedTeacherId, setSelectedTeacherId] = useState('')
  const [teacherDetail, setTeacherDetail] = useState<any | null>(null)
  const [trustProfile, setTrustProfile] = useState<any | null>(null)
  const [teacherReviews, setTeacherReviews] = useState<any[]>([])
  const [teacherSubjectId, setTeacherSubjectId] = useState('')
  const [slotId, setSlotId] = useState('')

  // ---- Book flow ----
  const [bookingId, setBookingId] = useState('')
  const [bookings, setBookings] = useState<any[]>([])
  const [bookingDetail, setBookingDetail] = useState<any | null>(null)
  const [cancelReason, setCancelReason] = useState('')
  const [cancelRefund, setCancelRefund] = useState(false)
  const [cancelResult, setCancelResult] = useState('')
  const [rescheduleSlots, setRescheduleSlots] = useState<any[]>([])
  const [rescheduleSlotId, setRescheduleSlotId] = useState('')
  const [rescheduleReason, setRescheduleReason] = useState('')
  const [rescheduleResult, setRescheduleResult] = useState('')

  // ---- Pay flow ----
  const [paymentId, setPaymentId] = useState('')
  const [paymentDetail, setPaymentDetail] = useState<any | null>(null)

  // ---- Session report flow ----
  const [sessions, setSessions] = useState<any[]>([])
  const [sessionId, setSessionId] = useState('')
  const [sessionDetail, setSessionDetail] = useState<any | null>(null)
  const [reportDetail, setReportDetail] = useState<any | null>(null)

  // ---- Reviews & disputes ----
  const [reviewSessionId, setReviewSessionId] = useState('')
  const [rating, setRating] = useState('5')
  const [reviewComment, setReviewComment] = useState('')
  const [reviewState, setReviewState] = useState('')
  const [myReviews, setMyReviews] = useState<any[]>([])
  const [disputeCategory, setDisputeCategory] = useState('SESSION_QUALITY')
  const [disputeDesc, setDisputeDesc] = useState('')
  const [myDisputes, setMyDisputes] = useState<any[]>([])
  const [disputeDetail, setDisputeDetail] = useState<any | null>(null)

  // ---- Notifications ----
  const [notifications, setNotifications] = useState<any[]>([])
  const CATEGORY_ICON: Record<string, string> = {
    booking: '📅', payment: '💳', session: '📆', session_report: '📝',
    dispute: '⚖️', refund: '↩️', payout: '💰', teacher_verification: '✅',
  }
  const REFUND_PARENT_LABEL: Record<string, string> = {
    REQUESTED: 'Refund requested', APPROVED: 'Refund approved', PROVIDER_PENDING: 'Refund processing',
    SUCCEEDED: 'Refund completed', FAILED: 'Refund failed', REJECTED: 'Refund rejected', CANCELLED: 'Refund cancelled',
  }
  const refundLabel = (s: string) => (REFUND_PARENT_LABEL as Record<string, string>)[s] || s

  async function registerLogin() {
    await apiPost('/api/v1/auth/register', { role: 'PARENT', full_name: 'Parent User', email, password })
    const res: any = await apiPost('/api/v1/auth/login', { identifier: email, password })
    setToken(res.data.access_token); addLog('Parent logged in')
  }
  async function createStudent() {
    const res: any = await apiPost('/api/v1/students', { display_name: 'Ahmed' }, token)
    setStudentId(res.data.id); addLog(`Student created ${res.data.id}`)
  }
  async function loadTaxonomy() {
    const res: any = await apiGet('/api/v1/taxonomy')
    setTaxonomy(res.data)
    addLog(`Taxonomy: ${res.data.subjects.length} subjects, ${res.data.academic_levels.length} levels`)
  }

  // ---- Search + teacher detail (audit §4 parent.1) ----
  async function searchTeachers() {
    const qs = new URLSearchParams()
    if (fMode) qs.set('mode', fMode)
    if (fSubject) qs.set('subject_id', fSubject)
    if (fLevel) qs.set('academic_level_id', fLevel)
    const res: any = await apiGet(`/api/v1/teachers/search?${qs.toString()}`, token)
    const rows: any[] = res.data || []
    setSearchResults(rows)
    addLog(`Search: ${rows.length} teacher(s) with available slots`)
  }
  async function selectResult(r: any) {
    setSelectedTeacherId(r.teacher_id)
    setTeacherSubjectId(r.teacher_subject_id)
    setSlotId(r.slot_id)
    try {
      const [detail, trust, revs] = await Promise.all([
        apiGet(`/api/v1/teachers/${r.teacher_id}`, token),
        apiGet(`/api/v1/teachers/${r.teacher_id}/trust-profile`, token),
        apiGet(`/api/v1/teachers/${r.teacher_id}/reviews`, token),
      ])
      setTeacherDetail((detail as any).data)
      setTrustProfile((trust as any).data)
      setTeacherReviews((revs as any).data || [])
      addLog(`Teacher ${r.public_name} selected — trust profile + ${(revs as any).data.length} review(s) loaded`)
    } catch (e: any) { addLog(`Teacher detail rejected: ${e.message}`) }
  }

  // ---- Booking (audit §4 parent.2) ----
  async function holdBooking() {
    const res: any = await apiPost('/api/v1/bookings/hold', { student_id: studentId, teacher_subject_id: teacherSubjectId, availability_slot_id: slotId }, token, `hold-${crypto.randomUUID()}`)
    setBookingId(res.data.booking.id); addLog(`Booking held ${res.data.booking.id}`)
    await loadBookings()
  }
  async function loadBookings() {
    const res: any = await apiGet('/api/v1/bookings', token)
    setBookings(res.data || [])
    addLog(`Bookings: ${res.data.length}`)
  }
  async function viewBooking(id: string) {
    try {
      const res: any = await apiGet(`/api/v1/bookings/${id}`, token)
      setBookingDetail(res.data)
      addLog(`Booking ${id.slice(0, 8)}… ${res.data.status}`)
    } catch (e: any) { addLog(`Booking detail rejected: ${e.message}`) }
  }
  async function cancelBooking(id: string) {
    try {
      const res: any = await apiPost(`/api/v1/bookings/${id}/cancel`,
        { reason: cancelReason || 'Parent cancellation', requested_refund: cancelRefund }, token, `cancel-${crypto.randomUUID()}`)
      setCancelResult(`Cancelled${res.data.session_cancelled_id ? ' (session cancelled)' : ''}${res.data.refund_id ? ` · refund requested ${res.data.refund_id.slice(0, 8)}…` : ''}`)
      addLog(`Booking ${id.slice(0, 8)}… cancelled`)
      setCancelReason(''); setCancelRefund(false)
      await loadBookings(); await viewBooking(id)
    } catch (e: any) { setCancelResult(`Cancel rejected: ${e.message}`); addLog(`Cancel rejected: ${e.message}`) }
  }
  async function loadRescheduleSlots(teacherId: string) {
    try {
      const res: any = await apiGet(`/api/v1/teachers/${teacherId}`, token)
      setRescheduleSlots(res.data.available_slots || [])
      addLog(`Teacher slots for reschedule: ${(res.data.available_slots || []).length}`)
    } catch (e: any) { addLog(`Slots load rejected: ${e.message}`) }
  }
  async function rescheduleBooking(id: string, status?: string) {
    // R5 completion: rescheduling a BOOKED (paid) booking cancels its session
    // and requests a refund — the API requires explicit acknowledgement.
    let confirmActive = false
    if (status === 'BOOKED') {
      const ok = window.confirm('This booking is PAID with a scheduled lesson. Rescheduling cancels the lesson and requests a refund for the old payment (reviewed by OPS), and creates a new hold at the new time. Continue?')
      if (!ok) { setRescheduleResult('Reschedule cancelled — no changes made.'); return }
      confirmActive = true
    }
    try {
      const res: any = await apiPost(`/api/v1/bookings/${id}/reschedule`,
        { new_availability_slot_id: rescheduleSlotId, reason: rescheduleReason || 'Parent reschedule', confirm_active_bookings: confirmActive }, token, `resch-${crypto.randomUUID()}`)
      const newId = res.data.booking.id
      setRescheduleResult(`Rescheduled to ${String(res.data.booking.scheduled_start).slice(0, 16)} — new booking ${newId.slice(0, 8)}… (pay the new booking; a paid old booking gets refund review)`)
      addLog(`Booking ${id.slice(0, 8)}… rescheduled → ${newId.slice(0, 8)}…`)
      setRescheduleSlotId(''); setRescheduleReason(''); setRescheduleSlots([])
      await loadBookings(); await viewBooking(newId)
    } catch (e: any) { setRescheduleResult(`Reschedule rejected: ${e.message}`); addLog(`Reschedule rejected: ${e.message}`) }
  }

  // ---- Payment (audit §4 parent.3) ----
  async function initiatePayment() {
    const res: any = await apiPost('/api/v1/payments/initiate', { booking_id: bookingId, provider: 'OTHER' }, token, `pay-${crypto.randomUUID()}`)
    setPaymentId(res.data.payment.id); addLog(`Payment pending ${res.data.payment.id}`)
    await viewPayment(res.data.payment.id)
  }
  async function viewPayment(id?: string) {
    const pid = id || paymentId
    if (!pid) return
    try {
      const res: any = await apiGet(`/api/v1/payments/${pid}`, token)
      // refunds live on /payments/:id/refund-status; merge for one panel
      const refundsRes: any = await apiGet(`/api/v1/payments/${pid}/refund-status`, token).catch(() => ({ data: { refunds: [] } } as any))
      setPaymentDetail({ ...res.data, refunds: refundsRes.data?.refunds || [] })
      addLog(`Payment ${res.data.status} — ${res.data.amount} ${res.data.currency}`)
    } catch (e: any) { addLog(`Payment detail rejected: ${e.message}`) }
  }
  async function mockPaymentSuccess() {
    const res: any = await apiPost(`/api/v1/payments/${paymentId}/mock/succeed`, { provider_event_id: `evt-${crypto.randomUUID()}` }, token)
    setSessionId(res.data.session_id || ''); addLog(`Payment ${res.data.payment_status}; booking ${res.data.booking_status}; session ${res.data.session_id || 'none'}`)
    await viewPayment(); await loadBookings()
  }
  async function mockPaymentFailure() {
    const res: any = await apiPost(`/api/v1/payments/${paymentId}/mock/fail`, { provider_event_id: `evt-${crypto.randomUUID()}` }, token)
    addLog(`Payment ${res.data.payment_status}; booking ${res.data.booking_status}`)
    await viewPayment()
  }

  // ---- Sessions & reports (audit §4 parent.4) ----
  async function loadSessions() {
    const res: any = await apiGet('/api/v1/sessions', token)
    setSessions(res.data || [])
    addLog(`Sessions loaded: ${res.data.length}`)
  }
  async function selectSession(id: string) {
    setSessionId(id)
    try {
      const [s, r] = await Promise.all([
        apiGet(`/api/v1/sessions/${id}`, token),
        apiGet(`/api/v1/sessions/${id}/report`, token).catch(() => ({ data: null } as any)),
      ])
      setSessionDetail((s as any).data)
      setReportDetail((r as any).data)
      addLog(`Session ${id.slice(0, 8)}… ${(s as any).data.status}${(r as any).data ? ' + report' : ' (no report yet)'}`)
    } catch (e: any) { addLog(`Session detail rejected: ${e.message}`) }
  }

  // ---- Reviews & disputes (audit §4 parent.5) ----
  async function submitReview() {
    try {
      const res: any = await apiPost(`/api/v1/sessions/${reviewSessionId}/review`, { rating: Number(rating), comment: reviewComment }, token, `rev-${crypto.randomUUID()}`)
      setReviewState(`Review submitted (verified, id ${res.data.review.id})`)
      addLog(`Verified review created ${res.data.review.id}`)
      await loadMyReviews()
    } catch (e: any) { setReviewState(`Review rejected: ${e.message}`); addLog(`Review rejected: ${e.message}`) }
  }
  async function loadMyReviews() {
    const res: any = await apiGet('/api/v1/reviews', token)
    setMyReviews(res.data || [])
    addLog(`My reviews: ${res.data.length}`)
  }
  async function openDispute() {
    try {
      const res: any = await apiPost('/api/v1/disputes', { session_id: reviewSessionId, category: disputeCategory, description: disputeDesc }, token, `disp-${crypto.randomUUID()}`)
      addLog(`Dispute opened ${res.data.dispute.id} (${res.data.dispute.status}, priority ${res.data.dispute.priority})`)
      await loadMyDisputes()
    } catch (e: any) { addLog(`Dispute rejected: ${e.message}`) }
  }
  async function loadMyDisputes() {
    const res: any = await apiGet('/api/v1/disputes', token)
    setMyDisputes(res.data || [])
    addLog(`My disputes: ${res.data.length}`)
  }
  async function viewDispute(id: string) {
    try {
      const res: any = await apiGet(`/api/v1/disputes/${id}`, token)
      setDisputeDetail(res.data)
    } catch (e: any) { addLog(`Dispute detail rejected: ${e.message}`) }
  }

  // R2 dispute completion (plan P5): the opener cancels their own OPEN dispute
  // (reason required; SAFETY disputes can never be cancelled — they are
  // concluded via the reviewed resolve/reject path).
  async function cancelDispute(id: string) {
    const reason = window.prompt('Cancellation reason (min 3 chars) — e.g. "Issue resolved directly with the teacher."')
    if (!reason || reason.trim().length < 3) { addLog('Cancel needs a reason (min 3 chars)'); return }
    try {
      await apiPost(`/api/v1/disputes/${id}/cancel`, { reason: reason.trim() }, token, `disp-cancel-${crypto.randomUUID()}`)
      addLog(`Dispute ${id} cancelled`)
      await loadMyDisputes()
      await viewDispute(id)
    } catch (e: any) { addLog(`Cancel rejected: ${e.message}`) }
  }

  // ---- R8: account & dashboard ----
  const [profile, setProfile] = useState<any | null>(null)
  const [pLang, setPLang] = useState('ar')
  const [pName, setPName] = useState('')
  const [pPhone, setPPhone] = useState('')
  const [pEmail, setPEmail] = useState('')
  const [profileResult, setProfileResult] = useState('')
  const [dashboard, setDashboard] = useState<any | null>(null)

  async function loadProfile() {
    try {
      const res: any = await apiGet('/api/v1/parents/me', token)
      setProfile(res.data); setPLang(res.data.preferred_language || 'ar')
      setPName(res.data.full_name || ''); setPPhone(res.data.phone_e164 || ''); setPEmail(res.data.email || '')
      addLog('Parent profile loaded')
    } catch (e: any) { addLog(`Profile load rejected: ${e.message}`) }
  }
  async function saveProfile() {
    try {
      const res: any = await apiPatch('/api/v1/parents/me',
        { preferred_language: pLang, full_name: pName, phone_e164: pPhone || undefined, email: pEmail || undefined }, token)
      setProfile(res.data)
      setProfileResult('Profile saved' + (res.data.email ? ` · login email is now ${res.data.email}` : ''))
      addLog('Parent profile updated')
    } catch (e: any) { setProfileResult(`Save rejected: ${e.message}`); addLog(`Profile save rejected: ${e.message}`) }
  }
  // R-AD account deletion: soft delete + PII erasure. Blocked while active
  // bookings / open disputes / pending refunds exist (the API tells us which).
  async function deleteAccount() {
    const reason = window.prompt('Deletion reason (optional). This ERASES your identity data (name, email, phone) and cannot be undone. Continue?')
    if (reason === null) return
    try {
      await apiPost('/api/v1/account/delete', { reason: reason.trim() || undefined }, token, `del-${crypto.randomUUID()}`)
      addLog('Account deleted — identity erased, access revoked')
      setToken('')
    } catch (e: any) {
      setProfileResult(`Deletion blocked/rejected: ${e.message}`)
      addLog(`Account deletion rejected: ${e.message}`)
    }
  }
  async function loadDashboard() {
    try {
      const res: any = await apiGet('/api/v1/parents/me/dashboard', token)
      setDashboard(res.data)
      addLog(`Dashboard: ${res.data.students.count} student(s), ${res.data.bookings.action_required} action-required booking(s)`)
    } catch (e: any) { addLog(`Dashboard rejected: ${e.message}`) }
  }

  // ---- Notifications ----
  async function loadNotifications() {
    const res: any = await apiGet('/api/v1/notifications', token)
    setNotifications(res.data || [])
    addLog(`Notifications: ${(res.data || []).length}`)
  }
  async function markRead(id: string) {
    await apiPost(`/api/v1/notifications/${id}/read`, {}, token)
    setNotifications(ns => ns.map(n => (n.id === id ? { ...n, status: 'READ' } : n)))
    addLog('Notification marked read')
  }
  function openTarget(n: any) {
    if (n.entity_type === 'session' && n.entity_id) selectSession(n.entity_id)
    else if (n.entity_type === 'session_report' && n.entity_id) selectSession(n.entity_id)
    else if (n.entity_type === 'booking' && n.entity_id) viewBooking(n.entity_id)
    else addLog(`Target: ${n.entity_type || '—'} ${n.entity_id || ''}`)
  }

  return <>
    <section className="card"><span className="badge info">Parent vertical slice</span><h1>Parent Dashboard</h1>
      <p className="muted">DEV marketplace flow only. No real payment. Flow coverage: search → book → pay → session report → disputes (see the Frontend × Backend Flow Audit).</p>
    </section>
    <section className="grid">
      <div className="card"><h2>1. Login</h2><input value={email} onChange={e=>setEmail(e.target.value)} style={{width:'100%',padding:8}}/><br/><br/><button className="primary" onClick={registerLogin}>Register/Login</button></div>
      <div className="card"><h2>2. Student</h2><button className="primary" onClick={createStudent} disabled={!token}>Create student</button><p className="muted">{studentId || 'No student yet'}</p></div>
      <div className="card"><h2>3. Taxonomy</h2><button className="primary" onClick={loadTaxonomy}>Load subjects &amp; levels</button>
        <p className="muted">{taxonomy.subjects.length ? `${taxonomy.subjects.length} subjects · ${taxonomy.academic_levels.length} levels` : 'Loads the IDs used by search filters'}</p>
      </div>
    </section>

    {/* ---- R8: ACCOUNT & DASHBOARD ---- */}
    <section className="card"><span className="badge info">R8 — Account &amp; dashboard</span><h2>My account</h2>
      <p className="muted">Profile (name, phone/email, preferred language — ar/fr/en) and the parent dashboard summary (API §6.2–6.3). Changing email or phone changes your login identifier and is logged as a security event.</p>
      <button className="primary" onClick={loadProfile} disabled={!token}>Load profile</button>{' '}
      <button onClick={loadDashboard} disabled={!token}>Load dashboard</button>
      {profile && <div style={{marginTop:10}}>
        <select value={pLang} onChange={e=>setPLang(e.target.value)} style={{padding:8}}>
          {[['ar','العربية'],['fr','Français'],['en','English']].map(([v,l])=><option key={v} value={v}>{l} ({v})</option>)}
        </select>
        <input placeholder="full name" value={pName} onChange={e=>setPName(e.target.value)} style={{width:'28%',padding:8,marginLeft:6}}/>
        <input placeholder="phone (E.164)" value={pPhone} onChange={e=>setPPhone(e.target.value)} style={{width:'22%',padding:8,marginLeft:6}}/>
        <input placeholder="email" value={pEmail} onChange={e=>setPEmail(e.target.value)} style={{width:'28%',padding:8,marginLeft:6}}/>
        <br/><br/>
        <button className="primary" onClick={saveProfile} disabled={!pName.trim()}>Save profile</button>
        {profileResult && <p className="muted">{profileResult}</p>}
      </div>}
      <div style={{marginTop:16,border:'1px solid #e11',borderRadius:8,padding:10}}>
        <b style={{color:'#c22'}}>Danger zone — delete my account</b>
        <p className="muted">Soft delete with identity erasure (name, email, phone are removed; booking/payment history is kept for legal/finance records). Blocked while you have active bookings, open disputes or pending refunds — the rejection lists what to close first. Cannot be undone.</p>
        <button onClick={deleteAccount} disabled={!token} style={{background:'#c22',color:'#fff',padding:'6px 12px',border:0,borderRadius:6}}>Delete my account</button>
      </div>
      {dashboard && <table style={{width:'100%',marginTop:12,borderCollapse:'collapse'}}>
        <tbody>
          <tr style={{borderBottom:'1px solid #eee'}}><td style={{padding:6}}><b>Students</b></td><td style={{padding:6}} className="muted">{dashboard.students.count} active</td>
            <td style={{padding:6}}><b>Bookings</b></td><td style={{padding:6}} className="muted">{dashboard.bookings.upcoming} upcoming · {dashboard.bookings.action_required} action-required · {dashboard.bookings.completed} completed · {dashboard.bookings.cancelled} cancelled</td></tr>
          <tr style={{borderBottom:'1px solid #eee'}}><td style={{padding:6}}><b>Sessions</b></td><td style={{padding:6}} className="muted">{dashboard.sessions.scheduled} scheduled · {dashboard.sessions.completed} completed</td>
            <td style={{padding:6}}><b>Reviews pending</b></td><td style={{padding:6}} className="muted">{dashboard.reviews.pending}</td></tr>
          <tr style={{borderBottom:'1px solid #eee'}}><td style={{padding:6}}><b>Open disputes</b></td><td style={{padding:6}} className="muted">{dashboard.disputes.open}</td>
            <td style={{padding:6}}><b>Unread notifications</b></td><td style={{padding:6}} className="muted">{dashboard.notifications.unread}</td></tr>
          <tr><td style={{padding:6}}><b>Next session</b></td><td colSpan={3} style={{padding:6}} className="muted">{dashboard.next_session ? `${String(dashboard.next_session.scheduled_start).slice(0,16)} (${dashboard.next_session.status})` : 'none scheduled'}</td></tr>
        </tbody>
      </table>}
    </section>

    {/* ---- SEARCH FLOW ---- */}
    <section className="card"><span className="badge success">Flow · Search</span><h2>Find a teacher</h2>
      <p className="muted">Filterable search over teachers with available slots (subject, level, mode). Select a result to load the full teacher profile, trust profile and public reviews.</p>
      <select value={fMode} onChange={e=>setFMode(e.target.value)} style={{padding:8}}>
        <option value="">any mode</option>
        {['ONLINE','IN_PERSON','HYBRID'].map(m=><option key={m} value={m}>{m}</option>)}
      </select>
      <select value={fSubject} onChange={e=>setFSubject(e.target.value)} style={{padding:8,marginLeft:8}}>
        <option value="">any subject</option>
        {taxonomy.subjects.map(s=><option key={s.id} value={s.id}>{s.code} — {s.name}</option>)}
      </select>
      <select value={fLevel} onChange={e=>setFLevel(e.target.value)} style={{padding:8,marginLeft:8}}>
        <option value="">any level</option>
        {taxonomy.academic_levels.map(l=><option key={l.id} value={l.id}>{l.code} — {l.name}</option>)}
      </select>
      <button className="primary" onClick={searchTeachers} disabled={!token} style={{marginLeft:8}}>Search</button>
      {searchResults.length > 0 && <table style={{width:'100%',marginTop:12,borderCollapse:'collapse'}}>
        <thead><tr style={{textAlign:'left',borderBottom:'1px solid #ccc'}}>
          <th style={{padding:6}}>Teacher</th><th style={{padding:6}}>Verification</th><th style={{padding:6}}>Subject</th>
          <th style={{padding:6}}>Price</th><th style={{padding:6}}>Rating</th><th style={{padding:6}}>Next slot</th><th style={{padding:6}}></th>
        </tr></thead>
        <tbody>{searchResults.map(r => <tr key={r.teacher_id + r.slot_id} style={{borderBottom:'1px solid #eee'}}>
          <td style={{padding:6}}>{r.public_name}</td>
          <td style={{padding:6}}>{r.verification_status}{VERIFIED_STATUSES.includes(r.verification_status) ? ' ✓' : ''}</td>
          <td style={{padding:6}}>{r.subject_code} / {r.academic_level_code}</td>
          <td style={{padding:6}}>{r.price_amount} {r.currency}</td>
          <td style={{padding:6}}>{r.verified_rating ? `${r.verified_rating}★ (${r.completed_sessions_count} sessions)` : 'new'}</td>
          <td style={{padding:6}}>{String(r.starts_at).slice(0,16)}</td>
          <td style={{padding:6}}><button className={selectedTeacherId===r.teacher_id?'primary':''} onClick={()=>selectResult(r)}>select</button></td>
        </tr>)}</tbody>
      </table>}
      {teacherDetail && <div style={{marginTop:14,borderTop:'1px solid #ccc',paddingTop:10}}>
        <h3>{teacherDetail.public_name} <span className="muted">({teacherDetail.verification_status} · {teacherDetail.listing_status})</span></h3>
        <p className="muted">{teacherDetail.bio || 'no bio'}{teacherDetail.experience_years ? ` · ${teacherDetail.experience_years}y experience` : ''}{teacherDetail.languages?.length ? ` · ${teacherDetail.languages.join(', ')}` : ''}</p>
        {trustProfile && <p className="muted">Trust: {trustProfile.completed_sessions_count} sessions · rating {trustProfile.verified_rating ?? '—'} ({trustProfile.review_count} reviews) · attendance {trustProfile.attendance_rate ?? '—'}% · ID ✓ {trustProfile.identity_verified ? 'yes' : 'no'} / qual ✓ {trustProfile.qualifications_verified ? 'yes' : 'no'}</p>}
        <h4>Subjects</h4>
        <ul>{(teacherDetail.subjects||[]).map((s:any)=><li key={s.teacher_subject_id} className="muted">{s.subject_name} ({s.academic_level_name}) — {s.price_amount} {s.currency} / {s.session_duration_minutes}min</li>)}</ul>
        <h4>Next available slots</h4>
        <ul>{(teacherDetail.available_slots||[]).map((s:any)=><li key={s.id} className="muted">{String(s.starts_at).slice(0,16)} → {String(s.ends_at).slice(11,16)} ({s.mode}){s.id===slotId?' — selected':''}</li>)}</ul>
        <h4>Public reviews ({teacherReviews.length})</h4>
        <ul>{teacherReviews.map(r=><li key={r.id} className="muted">{r.rating}★ — {r.comment || 'no comment'} {r.is_verified?'✓ verified':''}</li>)}</ul>
        <p><b>Booking selection:</b> subject {teacherSubjectId ? teacherSubjectId.slice(0,8)+'…' : '—'} · slot {slotId ? slotId.slice(0,8)+'…' : '—'} (from the selected row)</p>
      </div>}
    </section>

    {/* ---- BOOK FLOW ---- */}
    <section className="card"><span className="badge success">Flow · Book</span><h2>Booking</h2>
      <p className="muted">Hold the selected slot (7-minute DEV hold), then continue to payment. History shows every booking with its status and refund summary. (Cancel/reschedule are R4/R5 — not implemented.)</p>
      <button className="primary" onClick={holdBooking} disabled={!studentId || !teacherSubjectId || !slotId}>Hold selected slot</button>{' '}
      <button onClick={loadBookings} disabled={!token}>Reload history</button>
      {bookings.length > 0 && <table style={{width:'100%',marginTop:12,borderCollapse:'collapse'}}>
        <thead><tr style={{textAlign:'left',borderBottom:'1px solid #ccc'}}>
          <th style={{padding:6}}>Booking</th><th style={{padding:6}}>Status</th><th style={{padding:6}}>Teacher</th><th style={{padding:6}}>When</th><th style={{padding:6}}>Price</th><th style={{padding:6}}></th>
        </tr></thead>
        <tbody>{bookings.map(b => <tr key={b.id} style={{borderBottom:'1px solid #eee'}}>
          <td style={{padding:6}}>{b.id.slice(0,8)}…</td>
          <td style={{padding:6}}>{b.status}</td>
          <td style={{padding:6}}>{b.teacher_name}</td>
          <td style={{padding:6}}>{String(b.scheduled_start).slice(0,16)}</td>
          <td style={{padding:6}}>{b.price_amount} {b.currency}</td>
          <td style={{padding:6}}><button onClick={()=>viewBooking(b.id)}>detail</button></td>
        </tr>)}</tbody>
      </table>}
      {bookingDetail && <div style={{marginTop:12,borderTop:'1px solid #ccc',paddingTop:10}}>
        <h3>Booking {bookingDetail.id.slice(0,8)}… — {bookingDetail.status}</h3>
        <p className="muted">{String(bookingDetail.scheduled_start).slice(0,16)} → {String(bookingDetail.scheduled_end).slice(11,16)} · {bookingDetail.price_amount} {bookingDetail.currency}</p>
        {bookingDetail.refund_summary?.has_refund_activity && <p className="muted">Refunds: {bookingDetail.refund_summary.active_refund_status ? refundLabel(bookingDetail.refund_summary.active_refund_status) + ' (active) · ' : ''}approved total {bookingDetail.refund_summary.total_approved_refund_amount} {bookingDetail.refund_summary.currency}</p>}
        {['HELD', 'PAYMENT_PENDING', 'BOOKED'].includes(bookingDetail.status) && <div style={{marginTop:8}}>
          <input placeholder="cancellation reason (min 3 chars)" value={cancelReason} onChange={e=>setCancelReason(e.target.value)} style={{width:'60%',padding:8}}/>
          <label style={{marginLeft:8}}><input type="checkbox" checked={cancelRefund} onChange={e=>setCancelRefund(e.target.checked)}/> request refund review</label>
          <br/><br/>
          <button onClick={()=>cancelBooking(bookingDetail.id)} disabled={cancelReason.trim().length < 3}>Cancel booking</button>
          <p className="muted">Free cancellation until the session start; after that only OPS/ADMIN. A requested refund on a paid booking enters the OPS review flow (R4).</p>
        </div>}
        {cancelResult && <p className="muted">{cancelResult}</p>}
        {['HELD', 'PAYMENT_PENDING', 'BOOKED'].includes(bookingDetail.status) && <div style={{marginTop:10,borderTop:'1px dashed #ddd',paddingTop:8}}>
          <b>Reschedule (R5)</b> — cancel this booking and create a replacement on another slot (same teacher), linked for audit. Paid bookings get refund review automatically.
          <br/><br/>
          <button onClick={()=>loadRescheduleSlots(bookingDetail.teacher_id)} disabled={!token}>Load teacher slots</button>{' '}
          <select value={rescheduleSlotId} onChange={e=>setRescheduleSlotId(e.target.value)} style={{padding:8}} disabled={!rescheduleSlots.length}>
            <option value="">new slot…</option>
            {rescheduleSlots.map(s=><option key={s.id} value={s.id}>{String(s.starts_at).slice(0,16)} ({s.mode})</option>)}
          </select>
          <input placeholder="reschedule reason (min 3 chars)" value={rescheduleReason} onChange={e=>setRescheduleReason(e.target.value)} style={{width:'38%',padding:8,marginLeft:6}}/>
          <br/><br/>
          <button onClick={()=>rescheduleBooking(bookingDetail.id, bookingDetail.status)} disabled={!rescheduleSlotId || rescheduleReason.trim().length < 3}>Reschedule booking</button>
        </div>}
        {rescheduleResult && <p className="muted">{rescheduleResult}</p>}
      </div>}
    </section>

    {/* ---- PAY FLOW ---- */}
    <section className="card"><span className="badge success">Flow · Pay</span><h2>Payment</h2>
      <p className="muted">Initiate a DEV mock payment for the held booking, then simulate the provider outcome. The detail panel renders the payment state and its refunds (provider payloads stay redacted server-side).</p>
      <button className="primary" onClick={initiatePayment} disabled={!bookingId}>Initiate payment</button>{' '}
      <button onClick={mockPaymentSuccess} disabled={!paymentId}>Mock success</button>{' '}
      <button onClick={mockPaymentFailure} disabled={!paymentId}>Mock fail</button>{' '}
      <button onClick={()=>viewPayment()} disabled={!paymentId}>Refresh detail</button>
      {paymentDetail && <div style={{marginTop:12,borderTop:'1px solid #ccc',paddingTop:10}}>
        <h3>Payment {paymentDetail.id.slice(0,8)}… — {paymentDetail.status}</h3>
        <p className="muted">{paymentDetail.amount} {paymentDetail.currency} · provider {paymentDetail.provider} · booking {String(paymentDetail.booking_id).slice(0,8)}… ({paymentDetail.booking_status})</p>
        <p className="muted">initiated {String(paymentDetail.initiated_at).slice(0,16)}{paymentDetail.confirmed_at ? ` · confirmed ${String(paymentDetail.confirmed_at).slice(11,16)}` : ''}{paymentDetail.failed_at ? ` · failed ${String(paymentDetail.failed_at).slice(11,16)}` : ''}</p>
        {(paymentDetail.refunds || []).length > 0
          ? <ul>{(paymentDetail.refunds as any[]).map(r=><li key={r.id}>{refundLabel(r.status)}{r.approved_amount ? ` — ${r.approved_amount} ${r.currency}` : ''}</li>)}</ul>
          : <p className="muted">No refunds on this payment.</p>}
      </div>}
    </section>

    {/* ---- SESSION REPORT FLOW ---- */}
    <section className="card"><span className="badge success">Flow · Session report</span><h2>Sessions &amp; reports</h2>
      <p className="muted">Every session with its lifecycle state; select one to see the detail and the teacher's report (topics, skills, participation, homework, revision, objectives, progress events).</p>
      <button className="primary" onClick={loadSessions} disabled={!token}>Load sessions</button>
      {sessions.length > 0 && <table style={{width:'100%',marginTop:12,borderCollapse:'collapse'}}>
        <thead><tr style={{textAlign:'left',borderBottom:'1px solid #ccc'}}>
          <th style={{padding:6}}>Session</th><th style={{padding:6}}>Status</th><th style={{padding:6}}>Attendance</th><th style={{padding:6}}>Scheduled</th><th style={{padding:6}}></th>
        </tr></thead>
        <tbody>{sessions.map(s => <tr key={s.id} style={{borderBottom:'1px solid #eee'}}>
          <td style={{padding:6}}>{s.id.slice(0,8)}…</td>
          <td style={{padding:6}}>{s.status}</td>
          <td style={{padding:6}}>{s.attendance_status || '—'}</td>
          <td style={{padding:6}}>{String(s.scheduled_start).slice(0,16)}</td>
          <td style={{padding:6}}><button className={sessionId===s.id?'primary':''} onClick={()=>selectSession(s.id)}>open</button></td>
        </tr>)}</tbody>
      </table>}
      {sessionDetail && <div style={{marginTop:12,borderTop:'1px solid #ccc',paddingTop:10}}>
        <h3>Session {sessionDetail.id.slice(0,8)}… — {sessionDetail.status}</h3>
        <p className="muted">attendance {sessionDetail.attendance_status || '—'} · {String(sessionDetail.scheduled_start).slice(0,16)} → {String(sessionDetail.scheduled_end).slice(11,16)}{sessionDetail.actual_start ? ` · actual ${String(sessionDetail.actual_start).slice(11,16)}` : ''}</p>
        {reportDetail ? <div>
          <h4>Teacher report {reportDetail.is_corrected ? '(corrected)' : ''}</h4>
          <p className="muted">Participation {reportDetail.participation || '—'} · progress indicator {reportDetail.progress_indicator ?? '—'}</p>
          <p><b>Topics:</b> {(reportDetail.topics_covered || []).join(', ') || '—'}</p>
          <p><b>Skills:</b> {(reportDetail.skills_practiced || []).join(', ') || '—'}</p>
          <p><b>Observations:</b> {reportDetail.teacher_observations || '—'}</p>
          <p><b>Homework:</b> {reportDetail.homework || '—'}</p>
          <p><b>Revision:</b> {reportDetail.recommended_revision || '—'}</p>
          <p><b>Next objectives:</b> {(reportDetail.next_objectives || []).join(', ') || '—'}</p>
          {(reportDetail.progress_events || []).length > 0 && <ul>{(reportDetail.progress_events as any[]).map(pe=><li key={pe.id} className="muted">progress: {pe.topic || pe.event_type}{pe.note ? ` — ${pe.note}` : ''}</li>)}</ul>}
        </div> : <p className="muted">No report submitted for this session yet.</p>}
      </div>}
    </section>

    {/* ---- DISPUTES FLOW ---- */}
    <section className="card"><span className="badge success">Flow · Review &amp; dispute</span><h2>Review &amp; Dispute</h2>
      <p className="muted">Completed sessions are review-eligible (server checks booking/payment state). Disputes open on a selected session and move to OPS/ADMIN resolution; the detail shows the timeline and any linked refunds.</p>
      <select value={reviewSessionId} onChange={e=>setReviewSessionId(e.target.value)} style={{padding:8}}>
        <option value="">select session…</option>
        {sessions.map(s=><option key={s.id} value={s.id}>{s.status} — {s.id.slice(0,8)}…</option>)}
      </select>
      <select value={rating} onChange={e=>setRating(e.target.value)} style={{padding:8}}>{[5,4,3,2,1].map(n=><option key={n} value={n}>{n}</option>)}</select>
      <input placeholder="review comment" value={reviewComment} onChange={e=>setReviewComment(e.target.value)} style={{width:'100%',padding:8,marginTop:8}}/>
      <br/><br/>
      <button className="primary" onClick={submitReview} disabled={!token || !reviewSessionId}>Submit verified review</button>
      {reviewState && <p className="muted">{reviewState}</p>}
      <br/><br/>
      <span className="muted">Dispute (open issue) on selected session:</span>
      <select value={disputeCategory} onChange={e=>setDisputeCategory(e.target.value)} style={{padding:8}}>
        {['SESSION_QUALITY','TEACHER_NO_SHOW','STUDENT_NO_SHOW','PAYMENT_REFUND','SAFETY','REPORT_ISSUE','OTHER'].map(c=><option key={c} value={c}>{c}</option>)}
      </select>
      <input placeholder="dispute description" value={disputeDesc} onChange={e=>setDisputeDesc(e.target.value)} style={{width:'100%',padding:8,marginTop:8}}/>
      <br/><br/>
      <button onClick={openDispute} disabled={!token || !reviewSessionId}>Open dispute</button>
      <button onClick={loadMyReviews} disabled={!token}>My reviews</button>
      <button onClick={loadMyDisputes} disabled={!token}>My disputes</button>
      <ul>{myReviews.map(r=><li key={r.id}>{r.rating}★ {r.teacher_public_name || ''} — verified={r.is_verified} ({r.comment || 'no comment'})</li>)}</ul>
      <ul>{myDisputes.map(d=><li key={d.id}>{d.category} · {d.status} · priority {d.priority} — {d.description || ''} — <a href="#" onClick={(e) => { e.preventDefault(); viewDispute(d.id) }}>timeline</a></li>)}</ul>
      {disputeDetail && <div>
        <h3>Dispute {disputeDetail.status} — {disputeDetail.category}</h3>
        <p className="muted">opened {String(disputeDetail.created_at).slice(0,16)}{disputeDetail.resolved_at ? ` · resolved ${String(disputeDetail.resolved_at).slice(0,16)}` : ''} · priority {disputeDetail.priority}</p>
        <p className="muted">{disputeDetail.description || 'no description'}</p>
        {disputeDetail.resolution && <p><b>Resolution:</b> {disputeDetail.resolution}{disputeDetail.resolution_action ? ` (${disputeDetail.resolution_action})` : ''}</p>}
        {disputeDetail.status === 'OPEN' && disputeDetail.category !== 'SAFETY' && (
          <button onClick={() => cancelDispute(disputeDetail.id)}>Cancel this dispute (reason required)</button>
        )}
        {disputeDetail.status === 'OPEN' && disputeDetail.category === 'SAFETY' && (
          <p className="muted">SAFETY disputes cannot be cancelled — the platform must review and conclude them.</p>
        )}
        {(disputeDetail.linked_refunds || []).length > 0 && (
          <ul>{(disputeDetail.linked_refunds as any[]).map(r => <li key={r.refund_id}>{refundLabel(r.status)}{r.approved_amount ? ` (${r.approved_amount} ${r.currency})` : ''}</li>)}</ul>
        )}
      </div>}
    </section>

    {/* ---- Notifications ---- */}
    <section className="card"><span className="badge success">R12 — In-app notifications</span><h2>Notifications</h2>
      <p className="muted">Unread entries are bold; mark them read or open the related target.</p>
      <button className="primary" onClick={loadNotifications} disabled={!token}>Load notifications</button>
      <ul style={{marginTop:8}}>
        {notifications.map(n => {
          const unread = n.status !== 'READ'
          return <li key={n.id} style={unread ? { fontWeight: 600 } : { opacity: 0.65 }}>
            {CATEGORY_ICON[n.entity_type] || '🔔'} {n.title} — <span className="muted">{n.body}</span> · {String(n.created_at).slice(0, 16)}
            {n.entity_id && <a href="#" onClick={(e) => { e.preventDefault(); openTarget(n) }} style={{marginLeft:8}}>open</a>}
            {unread ? <button onClick={() => markRead(n.id)} style={{marginLeft:8}}>mark read</button> : <span className="badge" style={{marginLeft:8}}>read</span>}
          </li>
        })}
      </ul>
    </section>
    <section className="card"><h2>Activity</h2>{log.map((l,i)=><p key={i}>{l}</p>)}</section>
  </>
}
