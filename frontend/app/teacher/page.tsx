'use client'
import { useState } from 'react'
import { apiGet, apiPatch, apiPost } from '../../lib/api'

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
  async function addSubject() { const res:any=await apiPost('/api/v1/teachers/subjects',{subject_id:subjectId, academic_level_id:levelId, price:{amount:'2000.00'}, session_duration_minutes:60},token); addLog(`Subject added ${res.data.id}`) }
  async function createSlot() { const starts=new Date(Date.now()+7*86400000).toISOString(); const ends=new Date(Date.now()+7*86400000+3600000).toISOString(); const res:any=await apiPost('/api/v1/teachers/availability/slots',{starts_at:starts, ends_at:ends, mode:'ONLINE'},token); addLog(`Slot ${res.data.id}`) }
  async function bookings() { const res:any=await apiGet('/api/v1/bookings?scope=teacher',token); addLog(`Teacher bookings ${res.data.length}`) }
  async function sessions() { const res:any=await apiGet('/api/v1/sessions',token); addLog(`Sessions ${res.data.length}`); if(res.data[0]) setSessionId(res.data[0].id) }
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

  return <>
    <section className="card"><span className="badge warning">Teacher vertical slice</span><h1>Teacher Dashboard</h1><p className="muted">DEV only. Configure subject IDs from seeded taxonomy.</p></section>
    <section className="grid">
      <div className="card"><h2>1. Login</h2><input value={email} onChange={e=>setEmail(e.target.value)} style={{width:'100%',padding:8}}/><br/><br/><button className="primary" onClick={registerLogin}>Register/Login</button></div>
      <div className="card"><h2>2. Profile</h2><button className="primary" onClick={updateProfile} disabled={!token}>Update profile</button></div>
      <div className="card"><h2>3. Subject/Pricing</h2><input placeholder="subject_id" value={subjectId} onChange={e=>setSubjectId(e.target.value)} style={{width:'100%',padding:8}}/><br/><input placeholder="academic_level_id" value={levelId} onChange={e=>setLevelId(e.target.value)} style={{width:'100%',padding:8,marginTop:8}}/><br/><br/><button className="primary" onClick={addSubject} disabled={!token||!subjectId||!levelId}>Add subject</button></div>
      <div className="card"><h2>4. Availability</h2><button className="primary" onClick={createSlot} disabled={!token}>Create slot</button> <button onClick={bookings} disabled={!token}>Bookings</button> <button onClick={sessions} disabled={!token}>Sessions</button><br/><br/><input placeholder="session_id" value={sessionId} onChange={e=>setSessionId(e.target.value)} style={{width:'100%',padding:8}}/><br/><br/><button onClick={startSession} disabled={!sessionId}>Start</button> <button onClick={completeSession} disabled={!sessionId}>Complete</button> <button onClick={studentNoShow} disabled={!sessionId}>Student no-show</button> <button onClick={submitReport} disabled={!sessionId}>Submit report</button></div>
      <div className="card"><h2>5. Report correction (R14)</h2><p className="muted">Load an existing report and PATCH it. Assigned teacher only; edits are audited (REPORT_UPDATED) and regenerate progress events to keep the student passport consistent.</p>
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
