'use client'
import { useState } from 'react'
import { apiGet, apiPatch, apiPost, apiRequest } from '../../lib/api'

export default function TeacherDashboardShell() {
  const [email, setEmail] = useState(`teacher-${Date.now()}@example.com`)
  const [password] = useState('StrongPassword123!')
  const [token, setToken] = useState('')
  const [subjectId, setSubjectId] = useState('')
  const [levelId, setLevelId] = useState('')
  const [sessionId, setSessionId] = useState('')
  const [log, setLog] = useState<string[]>([])
  const [myReviews, setMyReviews] = useState<any[]>([])
  const [myDisputes, setMyDisputes] = useState<any[]>([])
  const [disputeDetail, setDisputeDetail] = useState<any | null>(null)
  const [myPayouts, setMyPayouts] = useState<any[]>([])
  const [payoutDetail, setPayoutDetail] = useState<any | null>(null)
  const [verifType, setVerifType] = useState('IDENTITY')
  const [verifInstitution, setVerifInstitution] = useState('')
  const [verifGradYear, setVerifGradYear] = useState('')
  const [verifDocType, setVerifDocType] = useState('')
  const [myVerifs, setMyVerifs] = useState<any[]>([])
  const [verifResult, setVerifResult] = useState('')
  const [notifications, setNotifications] = useState<any[]>([])
  const [notifFilter, setNotifFilter] = useState('')
  // Frontend Flow Audit — teacher supply side: taxonomy picker, R9 rules,
  // slots table, bookings/sessions tables, session + report view.
  const [taxonomy, setTaxonomy] = useState<{ subjects: any[]; academic_levels: any[] }>({ subjects: [], academic_levels: [] })
  const [myRules, setMyRules] = useState<any[]>([])
  const [ruleForm, setRuleForm] = useState<any>({ day_of_week: '1', start_time: '14:00', end_time: '16:00', mode: 'ONLINE', timezone: 'Africa/Algiers', effective_from: '', effective_to: '', slot_duration_minutes: '60' })
  const [ruleEditId, setRuleEditId] = useState('')
  const [ruleResult, setRuleResult] = useState('')
  const [mySlots, setMySlots] = useState<any[]>([])
  const [mySubjects, setMySubjects] = useState<any[]>([])
  const [subjEditId, setSubjEditId] = useState('')
  const [subjPrice, setSubjPrice] = useState('')
  const [subjDuration, setSubjDuration] = useState('')
  const [bookingsRows, setBookingsRows] = useState<any[]>([])
  const [sessionsRows, setSessionsRows] = useState<any[]>([])
  const [tSessionId, setTSessionId] = useState('')
  const [tSessionDetail, setTSessionDetail] = useState<any | null>(null)
  const [tReportDetail, setTReportDetail] = useState<any | null>(null)
  // R14 — teacher report correction (PATCH /sessions/:id/report)
  const [repSessionId, setRepSessionId] = useState('')
  const [rep, setRep] = useState<any | null>(null)
  const [repEdit, setRepEdit] = useState<any>({})
  const addLog = (m: string) => setLog((l) => [m, ...l].slice(0, 12))
  // R12 in-app notifications (UI baseline T-44: list + filters by
  // booking/session/report/payout/verification) via the approved endpoints.
  const CATEGORY_ICON: Record<string, string> = {
    booking: '📅', payment: '💳', session: '📆', session_report: '📝',
    dispute: '⚖️', refund: '↩️', payout: '💰', teacher_verification: '✅',
  }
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
  async function registerLogin() { await apiPost('/api/v1/auth/register', { role:'TEACHER', full_name:'Teacher User', email, password }); const res:any=await apiPost('/api/v1/auth/login',{identifier:email,password}); setToken(res.data.access_token); addLog('Teacher logged in') }
  async function updateProfile() { const res:any=await apiPatch('/api/v1/teachers/me',{ bio:'Mathematics tutor', teaching_modes:['ONLINE']}, token); addLog(`Profile ${res.data.public_name}`) }
  // R-AD account deletion: soft delete + erasure (teacher listing is delisted
  // and anonymized). Blocked by active bookings / open disputes / pending payouts.
  async function deleteAccount() {
    const reason = window.prompt('Deletion reason (optional). This ERASES your identity data and delists your profile. Continue?')
    if (reason === null) return
    try {
      await apiPost('/api/v1/account/delete', { reason: reason.trim() || undefined }, token, `del-${crypto.randomUUID()}`)
      addLog('Account deleted — identity erased, listing delisted')
      setToken('')
    } catch (e: any) { addLog(`Account deletion rejected: ${e.message}`) }
  }
  async function addSubject() { const res:any=await apiPost('/api/v1/teachers/subjects',{subject_id:subjectId, academic_level_id:levelId, price:{amount:'2000.00'}, session_duration_minutes:60},token); addLog(`Subject added ${res.data.id}`) }
  async function createSlot() { const starts=new Date(Date.now()+7*86400000).toISOString(); const ends=new Date(Date.now()+7*86400000+3600000).toISOString(); const res:any=await apiPost('/api/v1/teachers/availability/slots',{starts_at:starts, ends_at:ends, mode:'ONLINE'},token); addLog(`Slot ${res.data.id}`) }
  async function bookings() { const res:any=await apiGet('/api/v1/bookings?scope=teacher',token); setBookingsRows(res.data || []); addLog(`Teacher bookings ${res.data.length}`) }
  async function sessions() { const res:any=await apiGet('/api/v1/sessions',token); setSessionsRows(res.data || []); addLog(`Sessions ${res.data.length}`); if(res.data[0]) setSessionId(res.data[0].id) }
  async function startSession() { const res:any=await apiPost(`/api/v1/sessions/${sessionId}/start`,{},token); addLog(`Session ${res.data.status}`) }
  async function completeSession() { const res:any=await apiPost(`/api/v1/sessions/${sessionId}/complete`,{},token); addLog(`Session ${res.data.status}`) }
  async function studentNoShow() { const res:any=await apiPost(`/api/v1/sessions/${sessionId}/no-show`,{no_show_type:'STUDENT'},token); addLog(`No-show ${res.data.status}`) }
  async function submitReport() { const res:any=await apiPost(`/api/v1/sessions/${sessionId}/report`,{topics_covered:['Linear equations'],skills_practiced:['Solving equations'],participation:'HIGH',teacher_observations:'Good work',homework:'Exercises 1-3',recommended_revision:'Review basics',next_objectives:['Functions']},token); addLog(`Report ${res.data.id}; progress ${res.data.progress_events_created}`) }
  // R14 — report correction: load an existing report, edit fields, PATCH.
  async function loadReport() {
    const res:any = await apiGet(`/api/v1/sessions/${repSessionId}/report`, token)
    setRep(res.data)
    setRepEdit({
      topics_covered: (res.data.topics_covered || []).join(', '),
      skills_practiced: (res.data.skills_practiced || []).join(', '),
      participation: res.data.participation || '',
      teacher_observations: res.data.teacher_observations || '',
      homework: res.data.homework || '',
      recommended_revision: res.data.recommended_revision || '',
      next_objectives: (res.data.next_objectives || []).join(', '),
      progress_indicator: res.data.progress_indicator ?? '',
    })
    addLog(`Report ${res.data.id} loaded (${(res.data.progress_events || []).length} progress events)`)
  }
  async function updateReport() {
    const list = (s: string) => (s || '').split(',').map(x => x.trim()).filter(Boolean)
    const body: any = {
      topics_covered: list(repEdit.topics_covered),
      skills_practiced: list(repEdit.skills_practiced),
      participation: repEdit.participation || null,
      teacher_observations: repEdit.teacher_observations || null,
      homework: repEdit.homework || null,
      recommended_revision: repEdit.recommended_revision || null,
      next_objectives: list(repEdit.next_objectives),
      progress_indicator: (repEdit.progress_indicator === '' || repEdit.progress_indicator === undefined) ? null : Number(repEdit.progress_indicator),
    }
    const res:any = await apiPatch(`/api/v1/sessions/${repSessionId}/report`, body, token)
    setRep(res.data)
    addLog(`Report updated — changed=${res.data.changed}${res.data.changed_fields && res.data.changed_fields.length ? ` (${res.data.changed_fields.join(', ')})` : ''}; ${res.data.progress_events_recreated ?? 0} progress events regenerated`)
  }

  async function loadMyReviews() {
    const res: any = await apiGet('/api/v1/reviews', token)
    setMyReviews(res.data || [])
    addLog(`Reviews on my sessions: ${res.data.length}`)
  }
  async function loadMyDisputes() {
    const res: any = await apiGet('/api/v1/disputes', token)
    setMyDisputes(res.data || [])
    addLog(`Disputes involving me: ${res.data.length}`)
  }
  async function viewDispute(id: string) {
    try {
      const res: any = await apiGet(`/api/v1/disputes/${id}`, token)
      setDisputeDetail(res.data)
    } catch (e: any) { addLog(`Dispute detail rejected: ${e.message}`) }
  }

  // R2 dispute completion (plan P5): the opener cancels their own OPEN dispute
  // (API enforces opener-or-ADMIN; SAFETY disputes are never cancellable).
  async function cancelDispute(id: string) {
    const reason = window.prompt('Cancellation reason (min 3 chars) — e.g. "Matter resolved directly with the parent."')
    if (!reason || reason.trim().length < 3) { addLog('Cancel needs a reason (min 3 chars)'); return }
    try {
      await apiPost(`/api/v1/disputes/${id}/cancel`, { reason: reason.trim() }, token, `disp-cancel-${crypto.randomUUID()}`)
      addLog(`Dispute ${id} cancelled`)
      await loadMyDisputes()
      await viewDispute(id)
    } catch (e: any) { addLog(`Cancel rejected: ${e.message}`) }
  }

  async function loadMyPayouts() {
    const res: any = await apiGet('/api/v1/teacher/payouts', token)
    setMyPayouts(res.data || [])
    addLog(`My payouts: ${res.data.length}`)
  }
  async function viewPayout(id: string) {
    const res: any = await apiGet(`/api/v1/teacher/payouts/${id}`, token)
    setPayoutDetail(res.data)
    addLog(`Payout ${res.data.status} — ${res.data.amount} ${res.data.currency}`)
  }

  async function submitVerification() {
    const metadata: any = {}
    if (verifInstitution.trim()) metadata.institution = verifInstitution.trim()
    if (verifGradYear.trim()) metadata.graduation_year = Number(verifGradYear) || null
    const documents = verifDocType.trim() ? [{ document_type: verifDocType.trim(), upload_token: `dev-upload-${crypto.randomUUID()}` }] : []
    try {
      const res: any = await apiPost('/api/v1/teachers/verifications', { verification_type: verifType, documents, metadata }, token, `verif-${crypto.randomUUID()}`)
      setVerifResult(`Verification ${res.data.verification.verification_type} submitted → ${res.data.profile_verification_status}`)
      addLog(`Verification submitted: ${res.data.verification.id}`)
      loadMyVerifs()
    } catch (e: any) { setVerifResult(`Submission rejected: ${e.message}`); addLog(`Verification rejected: ${e.message}`) }
  }
  async function loadMyVerifs() {
    const res: any = await apiGet('/api/v1/teachers/verifications', token)
    setMyVerifs(res.data.verifications || [])
    addLog(`My verifications: ${(res.data.verifications || []).length} (profile ${res.data.profile_verification_status})`)
  }

  // ---- Frontend Flow Audit: taxonomy / rules / slots / flows ----
  async function loadTaxonomy() {
    const res: any = await apiGet('/api/v1/taxonomy')
    setTaxonomy(res.data)
    addLog(`Taxonomy: ${res.data.subjects.length} subjects, ${res.data.academic_levels.length} levels`)
  }
  async function loadMySubjects() {
    const res: any = await apiGet('/api/v1/teachers/subjects', token)
    setMySubjects(res.data || [])
    addLog(`My subjects: ${(res.data || []).length}`)
  }
  function editSubject(s: any) {
    setSubjEditId(s.id); setSubjPrice(String(s.price_amount)); setSubjDuration(String(s.session_duration_minutes))
  }
  async function saveSubject() {
    if (!subjEditId) return
    try {
      await apiPatch(`/api/v1/teachers/subjects/${subjEditId}`,
        { price_amount: subjPrice, session_duration_minutes: Number(subjDuration) }, token)
      addLog(`Offering ${subjEditId.slice(0, 8)}… updated`)
      setSubjEditId('')
      await loadMySubjects()
    } catch (e: any) { addLog(`Offering update rejected: ${e.message}`) }
  }
  async function toggleSubject(id: string, active: boolean) {
    try {
      if (active) {
        await apiPatch(`/api/v1/teachers/subjects/${id}`, { is_active: true }, token)
        addLog(`Offering ${id.slice(0, 8)}… reactivated`)
      } else {
        const res: any = await apiRequest(`/api/v1/teachers/subjects/${id}`, { method: 'DELETE', token })
        addLog(`Offering ${id.slice(0, 8)}… deactivated${res.data.warning ? ` (${res.data.warning}, ${res.data.future_bookings_active} future booking(s) kept)` : ''}`)
      }
      await loadMySubjects()
    } catch (e: any) { addLog(`Offering action rejected: ${e.message}`) }
  }
  async function loadMyRules() {
    const res: any = await apiGet('/api/v1/teachers/availability/rules', token)
    setMyRules(res.data || [])
    addLog(`Availability rules: ${(res.data || []).length}`)
  }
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
      setRuleResult(`Rule created — ${res.data.slots_generated} slot(s) generated${res.data.skipped_overlaps?.length ? `, ${res.data.skipped_overlaps.length} overlap candidate(s) skipped` : ''}`)
      addLog(`Rule ${res.data.id.slice(0,8)}… created (${res.data.slots_generated} slots)`)
      await loadMyRules(); await loadMySlots()
    } catch (e: any) { setRuleResult(`Rule rejected: ${e.message}`); addLog(`Rule rejected: ${e.message}`) }
  }
  function editRule(r: any) {
    setRuleEditId(r.id)
    setRuleForm({
      day_of_week: String(r.day_of_week), start_time: String(r.start_time).slice(0, 5), end_time: String(r.end_time).slice(0, 5),
      mode: r.mode, timezone: r.timezone, effective_from: String(r.effective_from || '').slice(0, 10),
      effective_to: String(r.effective_to || '').slice(0, 10), slot_duration_minutes: '60',
    })
    addLog(`Rule ${r.id.slice(0,8)}… loaded into the form`)
  }
  async function updateRule() {
    if (!ruleEditId) return
    try {
      const res: any = await apiRequest(`/api/v1/teachers/availability/rules/${ruleEditId}`, { method: 'PATCH', body: JSON.stringify(ruleBody()), token })
      setRuleResult(`Rule updated — ${res.data.slots_generated} slot(s) regenerated; ${res.data.future_booked_kept} booked kept${res.data.warning ? ` (${res.data.warning})` : ''}`)
      addLog(`Rule ${ruleEditId.slice(0,8)}… updated`)
      await loadMyRules(); await loadMySlots()
    } catch (e: any) { setRuleResult(`Update rejected: ${e.message}`); addLog(`Rule update rejected: ${e.message}`) }
  }
  async function deactivateRule(id: string) {
    try {
      await apiRequest(`/api/v1/teachers/availability/rules/${id}`, { method: 'DELETE', token })
      setRuleResult(`Rule ${id.slice(0,8)}… deactivated (future AVAILABLE slots cancelled)`)
      addLog(`Rule ${id.slice(0,8)}… deactivated`)
      await loadMyRules(); await loadMySlots()
    } catch (e: any) { addLog(`Deactivate rejected: ${e.message}`) }
  }
  async function loadMySlots() {
    const res: any = await apiGet('/api/v1/teachers/availability/slots', token)
    setMySlots(res.data || [])
    addLog(`Slots: ${(res.data || []).length}`)
  }
  async function blockSlot(id: string, unblock: boolean) {
    try {
      await apiPost(`/api/v1/teachers/availability/slots/${id}/${unblock ? 'unblock' : 'block'}`, { reason: unblock ? undefined : 'Teacher blocked' }, token)
      addLog(`Slot ${id.slice(0,8)}… ${unblock ? 'unblocked' : 'blocked'}`)
      await loadMySlots()
    } catch (e: any) { addLog(`Slot action rejected: ${e.message}`) }
  }
  async function loadBookingsRows() {
    const res: any = await apiGet('/api/v1/bookings?scope=teacher', token)
    setBookingsRows(res.data || [])
    addLog(`Teacher bookings ${(res.data || []).length}`)
  }
  async function cancelBookingT(id: string) {
    const reason = window.prompt('Cancellation reason (min 3 characters):', 'Teacher unavailable')
    if (!reason || reason.trim().length < 3) return
    try {
      const res: any = await apiPost(`/api/v1/bookings/${id}/cancel`, { reason: reason.trim() }, token, `cancel-${crypto.randomUUID()}`)
      addLog(`Booking ${id.slice(0, 8)}… cancelled${res.data.session_cancelled_id ? ' (session cancelled)' : ''}`)
      await loadBookingsRows()
    } catch (e: any) { addLog(`Cancel rejected: ${e.message}`) }
  }
  async function rescheduleBookingT(id: string) {
    const slot = window.prompt('New slot id (same teacher, future AVAILABLE slot):')
    if (!slot || !slot.trim()) return
    const reason = window.prompt('Reschedule reason (min 3 characters):', 'Teacher conflict')
    if (!reason || reason.trim().length < 3) return
    try {
      const res: any = await apiPost(`/api/v1/bookings/${id}/reschedule`,
        { new_availability_slot_id: slot.trim(), reason: reason.trim() }, token, `resch-${crypto.randomUUID()}`)
      addLog(`Booking ${id.slice(0, 8)}… rescheduled → ${res.data.booking.id.slice(0, 8)}…`)
      await loadBookingsRows()
    } catch (e: any) { addLog(`Reschedule rejected: ${e.message}`) }
  }
  async function loadSessionsRows() {
    const res: any = await apiGet('/api/v1/sessions', token)
    setSessionsRows(res.data || [])
    addLog(`Sessions ${(res.data || []).length}`)
    if ((res.data || []).length) setTSessionId(res.data[0].id)
  }
  async function openTSession(id: string) {
    setTSessionId(id)
    try {
      const [s, r] = await Promise.all([
        apiGet(`/api/v1/sessions/${id}`, token),
        apiGet(`/api/v1/sessions/${id}/report`, token).catch(() => ({ data: null } as any)),
      ])
      setTSessionDetail((s as any).data)
      setTReportDetail((r as any).data)
      addLog(`Session ${id.slice(0,8)}… ${(s as any).data.status}${(r as any).data ? ' + report' : ' (no report)'}`)
    } catch (e: any) { addLog(`Session detail rejected: ${e.message}`) }
  }

  return <>
    <section className="card"><span className="badge warning">Teacher vertical slice</span><h1>Teacher Dashboard</h1><p className="muted">DEV only. Configure subject IDs from seeded taxonomy.</p></section>
    <section className="grid">
      <div className="card"><h2>1. Login</h2><input value={email} onChange={e=>setEmail(e.target.value)} style={{width:'100%',padding:8}}/><br/><br/><button className="primary" onClick={registerLogin}>Register/Login</button></div>
      <div className="card"><h2>2. Profile</h2><button className="primary" onClick={updateProfile} disabled={!token}>Update profile</button>
        <div style={{marginTop:16,border:'1px solid #e11',borderRadius:8,padding:10}}>
          <b style={{color:'#c22'}}>Danger zone — delete my account</b>
          <p className="muted">Soft delete with identity erasure; your listing is delisted and anonymized. Blocked while active bookings, open disputes or pending payouts exist. Cannot be undone.</p>
          <button onClick={deleteAccount} disabled={!token} style={{background:'#c22',color:'#fff',padding:'6px 12px',border:0,borderRadius:6}}>Delete my account</button>
        </div>
      </div>
      <div className="card"><h2>3. Subject/Pricing</h2>
        <button onClick={loadTaxonomy} disabled={!token}>Load taxonomy</button> <button onClick={loadMySubjects} disabled={!token}>My subjects</button>
        <br/><br/>
        <select value={subjectId} onChange={e=>setSubjectId(e.target.value)} style={{width:'100%',padding:8}}>
          <option value="">subject…</option>
          {taxonomy.subjects.map(s=><option key={s.id} value={s.id}>{s.code} — {s.name}</option>)}
        </select>
        <br/>
        <select value={levelId} onChange={e=>setLevelId(e.target.value)} style={{width:'100%',padding:8,marginTop:8}}>
          <option value="">academic level…</option>
          {taxonomy.academic_levels.map(l=><option key={l.id} value={l.id}>{l.code} — {l.name}</option>)}
        </select>
        <br/><br/><button className="primary" onClick={addSubject} disabled={!token||!subjectId||!levelId}>Add subject</button>
        {mySubjects.length > 0 && <table style={{width:'100%',marginTop:10,borderCollapse:'collapse'}}>
          <thead><tr style={{textAlign:'left',borderBottom:'1px solid #ccc'}}>
            <th style={{padding:6}}>Offering</th><th style={{padding:6}}>Price</th><th style={{padding:6}}>Min</th><th style={{padding:6}}>Active</th><th style={{padding:6}}></th>
          </tr></thead>
          <tbody>{mySubjects.map(s=><tr key={s.id} style={{borderBottom:'1px solid #eee'}}>
            <td style={{padding:6}} className="muted">{s.subject_code || s.subject_id?.slice(0,8)} / {s.academic_level_code || s.academic_level_id?.slice(0,8)}</td>
            <td style={{padding:6}}>{subjEditId === s.id
              ? <input value={subjPrice} onChange={e=>setSubjPrice(e.target.value)} style={{width:90,padding:6}}/>
              : `${s.price_amount} ${s.currency}`}</td>
            <td style={{padding:6}}>{subjEditId === s.id
              ? <input value={subjDuration} onChange={e=>setSubjDuration(e.target.value)} style={{width:60,padding:6}}/>
              : s.session_duration_minutes}</td>
            <td style={{padding:6}}>{s.is_active ? '✓' : '—'}</td>
            <td style={{padding:6}}>
              {subjEditId === s.id
                ? <button className="primary" onClick={saveSubject}>save</button>
                : <button onClick={()=>editSubject(s)}>edit</button>}
              {' '}{s.is_active
                ? <button onClick={()=>toggleSubject(s.id, false)}>deactivate</button>
                : <button onClick={()=>toggleSubject(s.id, true)}>reactivate</button>}
            </td>
          </tr>)}</tbody>
        </table>}
      </div>
      <div className="card"><h2>4. Availability rules (R9)</h2>
        <p className="muted">Recurring weekly rules generate concrete slots (28-day horizon). Edits are prospective — booked sessions are never altered.</p>
        <button onClick={loadMyRules} disabled={!token}>My rules</button> <button onClick={loadMySlots} disabled={!token}>My slots</button>
        <div style={{marginTop:8}}>
          <select value={ruleForm.day_of_week} onChange={e=>setRuleForm((p: any)=>({...p,day_of_week:e.target.value}))} style={{padding:8}}>
            {['Sunday','Monday','Tuesday','Wednesday','Thursday','Friday','Saturday'].map((d,i)=><option key={d} value={i}>{d}</option>)}
          </select>
          <input value={ruleForm.start_time} onChange={e=>setRuleForm((p: any)=>({...p,start_time:e.target.value}))} style={{width:80,padding:8,marginLeft:6}}/>
          <input value={ruleForm.end_time} onChange={e=>setRuleForm((p: any)=>({...p,end_time:e.target.value}))} style={{width:80,padding:8,marginLeft:6}}/>
          <select value={ruleForm.mode} onChange={e=>setRuleForm((p: any)=>({...p,mode:e.target.value}))} style={{padding:8,marginLeft:6}}>
            {['ONLINE','IN_PERSON','HYBRID'].map(m=><option key={m} value={m}>{m}</option>)}
          </select>
          <input placeholder="effective from YYYY-MM-DD" value={ruleForm.effective_from} onChange={e=>setRuleForm((p: any)=>({...p,effective_from:e.target.value}))} style={{width:170,padding:8,marginLeft:6}}/>
          <input placeholder="effective to (optional)" value={ruleForm.effective_to} onChange={e=>setRuleForm((p: any)=>({...p,effective_to:e.target.value}))} style={{width:160,padding:8,marginLeft:6}}/>
          <input type="number" min={5} max={240} value={ruleForm.slot_duration_minutes} onChange={e=>setRuleForm((p: any)=>({...p,slot_duration_minutes:e.target.value}))} style={{width:80,padding:8,marginLeft:6}}/>
        </div>
        <br/>
        <button className="primary" onClick={createRule} disabled={!token}>Create rule</button>
        {ruleEditId && <button onClick={updateRule} disabled={!token} style={{marginLeft:8}}>Update rule {ruleEditId.slice(0,8)}…</button>}
        {ruleResult && <p className="muted">{ruleResult}</p>}
        {myRules.length > 0 && <table style={{width:'100%',marginTop:10,borderCollapse:'collapse'}}>
          <thead><tr style={{textAlign:'left',borderBottom:'1px solid #ccc'}}>
            <th style={{padding:6}}>Day</th><th style={{padding:6}}>Window</th><th style={{padding:6}}>Mode</th><th style={{padding:6}}>Effective</th><th style={{padding:6}}>Active</th><th style={{padding:6}}></th>
          </tr></thead>
          <tbody>{myRules.map(r=><tr key={r.id} style={{borderBottom:'1px solid #eee'}}>
            <td style={{padding:6}}>{['Sun','Mon','Tue','Wed','Thu','Fri','Sat'][r.day_of_week]}</td>
            <td style={{padding:6}}>{String(r.start_time).slice(0,5)}–{String(r.end_time).slice(0,5)} {r.timezone}</td>
            <td style={{padding:6}}>{r.mode}</td>
            <td style={{padding:6}}>{String(r.effective_from).slice(0,10)}{r.effective_to ? ` → ${String(r.effective_to).slice(0,10)}` : ''}</td>
            <td style={{padding:6}}>{r.is_active ? '✓' : '—'}</td>
            <td style={{padding:6}}>
              <button onClick={()=>editRule(r)}>edit</button>{' '}
              {r.is_active && <button onClick={()=>deactivateRule(r.id)}>deactivate</button>}
            </td>
          </tr>)}</tbody>
        </table>}
        {mySlots.length > 0 && <table style={{width:'100%',marginTop:10,borderCollapse:'collapse'}}>
          <thead><tr style={{textAlign:'left',borderBottom:'1px solid #ccc'}}>
            <th style={{padding:6}}>Slot</th><th style={{padding:6}}>When</th><th style={{padding:6}}>Mode</th><th style={{padding:6}}>Status</th><th style={{padding:6}}></th>
          </tr></thead>
          <tbody>{mySlots.slice(0, 12).map(s=><tr key={s.id} style={{borderBottom:'1px solid #eee'}}>
            <td style={{padding:6}}>{s.id.slice(0,8)}…</td>
            <td style={{padding:6}}>{String(s.starts_at).slice(0,16)}</td>
            <td style={{padding:6}}>{s.mode}</td>
            <td style={{padding:6}}>{s.status}</td>
            <td style={{padding:6}}>
              {s.status === 'AVAILABLE' && <button onClick={()=>blockSlot(s.id, false)}>block</button>}
              {s.status === 'BLOCKED' && <button onClick={()=>blockSlot(s.id, true)}>unblock</button>}
            </td>
          </tr>)}</tbody>
        </table>}
      </div>
      <div className="card"><h2>5. Session lifecycle</h2><button onClick={loadBookingsRows} disabled={!token}>Bookings</button> <button onClick={loadSessionsRows} disabled={!token}>Sessions</button><br/><br/><input placeholder="session_id" value={sessionId} onChange={e=>setSessionId(e.target.value)} style={{width:'100%',padding:8}}/><br/><br/><button onClick={startSession} disabled={!sessionId}>Start</button> <button onClick={completeSession} disabled={!sessionId}>Complete</button> <button onClick={studentNoShow} disabled={!sessionId}>Student no-show</button> <button onClick={submitReport} disabled={!sessionId}>Submit report</button>
        {bookingsRows.length > 0 && <table style={{width:'100%',marginTop:10,borderCollapse:'collapse'}}>
          <thead><tr style={{textAlign:'left',borderBottom:'1px solid #ccc'}}>
            <th style={{padding:6}}>Booking</th><th style={{padding:6}}>Status</th><th style={{padding:6}}>Student</th><th style={{padding:6}}>When</th><th style={{padding:6}}>Price</th><th style={{padding:6}}></th>
          </tr></thead>
          <tbody>{bookingsRows.map(b=><tr key={b.id} style={{borderBottom:'1px solid #eee'}}>
            <td style={{padding:6}}>{b.id.slice(0,8)}…</td><td style={{padding:6}}>{b.status}</td>
            <td style={{padding:6}}>{b.student_display_name}</td><td style={{padding:6}}>{String(b.scheduled_start).slice(0,16)}</td>
            <td style={{padding:6}}>{b.price_amount} {b.currency}</td>
            <td style={{padding:6}}>{['HELD','PAYMENT_PENDING','BOOKED'].includes(b.status) && <button onClick={()=>cancelBookingT(b.id)}>cancel</button>}{' '}
              {['HELD','PAYMENT_PENDING','BOOKED'].includes(b.status) && <button onClick={()=>rescheduleBookingT(b.id)}>reschedule</button>}</td>
          </tr>)}</tbody>
        </table>}
        {sessionsRows.length > 0 && <table style={{width:'100%',marginTop:10,borderCollapse:'collapse'}}>
          <thead><tr style={{textAlign:'left',borderBottom:'1px solid #ccc'}}>
            <th style={{padding:6}}>Session</th><th style={{padding:6}}>Status</th><th style={{padding:6}}>Attendance</th><th style={{padding:6}}>Scheduled</th><th style={{padding:6}}></th>
          </tr></thead>
          <tbody>{sessionsRows.map(s=><tr key={s.id} style={{borderBottom:'1px solid #eee'}}>
            <td style={{padding:6}}>{s.id.slice(0,8)}…</td><td style={{padding:6}}>{s.status}</td>
            <td style={{padding:6}}>{s.attendance_status || '—'}</td><td style={{padding:6}}>{String(s.scheduled_start).slice(0,16)}</td>
            <td style={{padding:6}}><button onClick={()=>openTSession(s.id)}>open</button></td>
          </tr>)}</tbody>
        </table>}
        {tSessionDetail && <div style={{marginTop:10,borderTop:'1px solid #ccc',paddingTop:8}}>
          <h3>Session {tSessionDetail.id.slice(0,8)}… — {tSessionDetail.status}</h3>
          <p className="muted">attendance {tSessionDetail.attendance_status || '—'} · {String(tSessionDetail.scheduled_start).slice(0,16)}</p>
          {tReportDetail ? <div>
            <h4>Report{tReportDetail.is_corrected ? ' (corrected)' : ''}</h4>
            <p className="muted">Participation {tReportDetail.participation || '—'} · progress {tReportDetail.progress_indicator ?? '—'}</p>
            <p><b>Topics:</b> {(tReportDetail.topics_covered || []).join(', ') || '—'}</p>
            <p><b>Skills:</b> {(tReportDetail.skills_practiced || []).join(', ') || '—'}</p>
            <p><b>Observations:</b> {tReportDetail.teacher_observations || '—'}</p>
            <p><b>Homework:</b> {tReportDetail.homework || '—'} · <b>Revision:</b> {tReportDetail.recommended_revision || '—'}</p>
            <p><b>Next objectives:</b> {(tReportDetail.next_objectives || []).join(', ') || '—'}</p>
          </div> : <p className="muted">No report yet — submit one via the lifecycle card.</p>}
        </div>}
      </div>
      <div className="card"><h2>6. Report correction (R14)</h2><p className="muted">Load an existing report and PATCH it. Assigned teacher only; edits are audited (REPORT_UPDATED) and regenerate progress events to keep the student passport consistent.</p>
        <input placeholder="session_id (with report)" value={repSessionId} onChange={e=>setRepSessionId(e.target.value)} style={{width:'100%',padding:8}}/>
        <br/><button onClick={loadReport} disabled={!token||!repSessionId}>Load report</button>
        {rep && <div style={{marginTop:10}}>
          <label>Topics (comma-sep)<br/><input value={repEdit.topics_covered||''} onChange={e=>setRepEdit((p: any)=>({...p,topics_covered:e.target.value}))} style={{width:'100%',padding:8}}/></label>
          <br/><label>Skills (comma-sep)<br/><input value={repEdit.skills_practiced||''} onChange={e=>setRepEdit((p: any)=>({...p,skills_practiced:e.target.value}))} style={{width:'100%',padding:8}}/></label>
          <br/><label>Next objectives (comma-sep)<br/><input value={repEdit.next_objectives||''} onChange={e=>setRepEdit((p: any)=>({...p,next_objectives:e.target.value}))} style={{width:'100%',padding:8}}/></label>
          <br/><label>Participation<br/>
            <select value={repEdit.participation||''} onChange={e=>setRepEdit((p: any)=>({...p,participation:e.target.value}))} style={{width:'100%',padding:8}}>
              <option value="">(clear)</option>{['LOW','MEDIUM','HIGH','EXCELLENT'].map(v=><option key={v}>{v}</option>)}
            </select>
          </label>
          <br/><label>Teacher observations<br/><input value={repEdit.teacher_observations||''} onChange={e=>setRepEdit((p: any)=>({...p,teacher_observations:e.target.value}))} style={{width:'100%',padding:8}}/></label>
          <br/><label>Homework<br/><input value={repEdit.homework||''} onChange={e=>setRepEdit((p: any)=>({...p,homework:e.target.value}))} style={{width:'100%',padding:8}}/></label>
          <br/><label>Recommended revision<br/><input value={repEdit.recommended_revision||''} onChange={e=>setRepEdit((p: any)=>({...p,recommended_revision:e.target.value}))} style={{width:'100%',padding:8}}/></label>
          <br/><label>Progress indicator (-5..5)<br/><input type="number" min={-5} max={5} value={repEdit.progress_indicator??''} onChange={e=>setRepEdit((p: any)=>({...p,progress_indicator:e.target.value}))} style={{width:100,padding:8}}/></label>
          <br/><br/><button className="primary" onClick={updateReport} disabled={!token}>Update report</button>
        </div>}
      </div>
    </section>
    <section className="card"><span className="badge success">VS4 — Reviews + Dispute visibility</span><h2>VS4 · My Reviews &amp; Disputes</h2>
      <button className="primary" onClick={loadMyReviews} disabled={!token}>Load my reviews</button>
      <button onClick={loadMyDisputes} disabled={!token}>Load disputes involving me</button>
      <ul>{myReviews.map(r=><li key={r.id}>{r.rating}★ — {r.student_display_name || 'student'}: {r.comment || 'no comment'} (verified={r.is_verified}, {r.status})</li>)}</ul>
      <ul>{myDisputes.map(d=><li key={d.id}>{d.category} · {d.status} · priority {d.priority} — {d.description || ''} — <a href="#" onClick={(e) => { e.preventDefault(); viewDispute(d.id) }}>detail</a></li>)}</ul>
      {disputeDetail && <div>
        <h3>Dispute {disputeDetail.status} — {disputeDetail.category}</h3>
        <p className="muted">{disputeDetail.description || 'no description'}</p>
        {disputeDetail.resolution && <p><b>Resolution:</b> {disputeDetail.resolution}</p>}
        {disputeDetail.status === 'OPEN' && disputeDetail.category !== 'SAFETY' && (
          <button onClick={() => cancelDispute(disputeDetail.id)}>Cancel this dispute (opener only, reason required)</button>
        )}
      </div>}
    </section>
    <section className="card"><span className="badge success">VS5 — Payouts</span><h2>My Payouts</h2>
      <button className="primary" onClick={loadMyPayouts} disabled={!token}>Load my payouts</button>
      <ul>{myPayouts.map(p=><li key={p.id}>{p.status} · {p.amount} {p.currency} · items {p.item_count} — <a href="#" onClick={(e)=>{e.preventDefault();viewPayout(p.id)}}>details</a></li>)}</ul>
      {payoutDetail && <div><h3>Payout {payoutDetail.id} — {payoutDetail.status}</h3>
        <p className="muted">amount {payoutDetail.amount} {payoutDetail.currency} · eligible {payoutDetail.eligible_at} · paid {payoutDetail.paid_at || '—'}</p>
        <ul>{(payoutDetail.items||[]).map((it:any)=><li key={it.id}>session {it.session_id} — {it.amount} {it.currency}</li>)}</ul>
      </div>}
    </section>
    <section className="card"><span className="badge success">VS7 — Verification</span><h2>My Verification</h2>
      <select value={verifType} onChange={e=>setVerifType(e.target.value)} style={{padding:8}}>
        {['IDENTITY','QUALIFICATION','EXPERIENCE','BACKGROUND_CHECK'].map(t=><option key={t} value={t}>{t}</option>)}
      </select>
      <input placeholder="institution (metadata)" value={verifInstitution} onChange={e=>setVerifInstitution(e.target.value)} style={{width:'100%',padding:8,marginTop:8}}/>
      <input placeholder="graduation year (metadata)" value={verifGradYear} onChange={e=>setVerifGradYear(e.target.value)} style={{width:'100%',padding:8,marginTop:8}}/>
      <input placeholder="document type (e.g. degree_certificate) — metadata only, DEV" value={verifDocType} onChange={e=>setVerifDocType(e.target.value)} style={{width:'100%',padding:8,marginTop:8}}/>
      <br/><br/>
      <button className="primary" onClick={submitVerification} disabled={!token}>Submit verification</button>
      <button onClick={loadMyVerifs} disabled={!token}>My verifications</button>
      {verifResult && <p className="muted">{verifResult}</p>}
      <ul>{myVerifs.map(v=><li key={v.id}>{v.verification_type} · <b>{v.status}</b> · submitted {String(v.submitted_at).slice(0,10)}{v.rejection_reason ? ` — ${v.rejection_reason}` : ''}</li>)}</ul>
      <p className="muted">DEV: document metadata with synthetic storage key only — no real upload. Review is performed by OPS/ADMIN.</p>
    </section>
    <section className="card"><span className="badge success">R12 — In-app notifications</span><h2>Notifications</h2>
      <button className="primary" onClick={loadNotifications} disabled={!token}>Load notifications</button>
      <select value={notifFilter} onChange={e=>setNotifFilter(e.target.value)} style={{padding:8,marginLeft:8}}>
        <option value="">all</option>
        <option value="booking">booking</option>
        <option value="session">session</option>
        <option value="session_report">report</option>
        <option value="payout">payout</option>
        <option value="teacher_verification">verification</option>
      </select>
      <ul style={{marginTop:8}}>
        {notifications.filter(n => !notifFilter || n.entity_type === notifFilter).map(n => {
          const unread = n.status !== 'READ'
          return <li key={n.id} style={unread ? { fontWeight: 600 } : { opacity: 0.65 }}>
            {CATEGORY_ICON[n.entity_type] || '🔔'} {n.title} — <span className="muted">{n.body}</span> · {String(n.created_at).slice(0, 16)}
            {unread ? <button onClick={() => markRead(n.id)} style={{marginLeft:8}}>mark read</button> : <span className="badge" style={{marginLeft:8}}>read</span>}
          </li>
        })}
      </ul>
    </section>
    <section className="card"><h2>Activity</h2>{log.map((l,i)=><p key={i}>{l}</p>)}</section>
  </>
}
