'use client'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { apiGet, apiPatch, apiPost } from '../../lib/api'
import {
  attachSession,
  demoPassword,
  endSession,
  login as apiLogin,
  money,
  refundLabel,
  shortId,
  useActivity,
  useSessionToken,
  when,
} from '../../lib/ui'

// ---------------------------------------------------------------------------
// Admin / OPS console (UI round).
//
// Every operational surface from the audited slices is preserved: teacher
// verification (VS7), review moderation (VS6), refunds (VS8 incl. reconcile),
// dispute resolution (VS9), payouts (VS5), monitoring (A-49/A-50), session &
// report viewer (VS4/VS9), ledger (R11), user management (R10/R10M), background
// job triggers (R15) and the notification worker (R12).
// UI-round gap closure (EduTrust_UI_Round_Gap_Closure_v1.0.md):
//   G8  sections, jump navigation, consistent tables/badges, no inline styling
//       for structural elements, empty states on every panel
//   G9  destructive actions are grouped in one Danger zone instead of being
//       scattered as red inline blocks
//   G10 payment detail opens in a dedicated panel/keyed list, clearing on close
// ---------------------------------------------------------------------------

const SECTION_LINKS = [
  ['#monitoring', 'Monitoring'],
  ['#verification', 'Verification'],
  ['#moderation', 'Reviews'],
  ['#refunds', 'Refunds'],
  ['#disputes', 'Disputes'],
  ['#payouts', 'Payouts'],
  ['#sessions', 'Sessions'],
  ['#ledger', 'Ledger'],
  ['#users', 'Users'],
  ['#jobs', 'Jobs'],
]

const PAYMENT_STATUSES = ['NOT_STARTED', 'INITIATED', 'PENDING', 'CONFIRMED', 'FAILED', 'REFUND_PENDING', 'REFUNDED', 'PARTIALLY_REFUNDED', 'DISPUTED']
const BOOKING_STATUSES = ['HELD', 'PAYMENT_PENDING', 'BOOKED', 'CANCELLED', 'COMPLETED', 'NO_SHOW']
const PROVIDERS = ['CIB', 'EDAHABIA', 'CASH_PILOT', 'BANK_TRANSFER', 'OTHER']

function statusTone(status?: string | null) {
  const s = String(status || '').toUpperCase()
  if (['CONFIRMED', 'BOOKED', 'PAID', 'APPROVED', 'COMPLETED', 'ACTIVE', 'REACTIVATED', 'SUCCEEDED', 'RESOLVED'].includes(s)) return 'success'
  if (['FAILED', 'REJECTED', 'CANCELLED', 'SUSPENDED', 'DELETED'].includes(s)) return 'danger'
  if (['PENDING', 'PROCESSING', 'HELD', 'PAYMENT_PENDING', 'OPEN', 'SUBMITTED', 'REQUESTED', 'PROVIDER_PENDING'].includes(s)) return 'warning'
  return 'info'
}

export default function AdminConsole() {
  const [token, setToken] = useSessionToken('edutrust.admin.token')
  const { activity, push } = useActivity()

  // auth (admins are seeded outside public registration — login only)
  const [identifier, setIdentifier] = useState('')
  const [password, setPassword] = useState(demoPassword())
  const [authBusy, setAuthBusy] = useState(false)
  const [authError, setAuthError] = useState('')
  const [roles, setRoles] = useState<string[]>([])

  // monitoring
  const [bmStatus, setBmStatus] = useState('')
  const [bmRows, setBmRows] = useState<any[]>([])
  const [pmProvider, setPmProvider] = useState('')
  const [pmStatus, setPmStatus] = useState('')
  const [pmRows, setPmRows] = useState<any[]>([])
  const [payDetail, setPayDetail] = useState<any | null>(null)

  // verification
  const [pendingTeachers, setPendingTeachers] = useState<any[]>([])
  const [verifDetail, setVerifDetail] = useState<any | null>(null)
  // Readiness §3.4: the documents behind the verification being reviewed
  const [verifDocs, setVerifDocs] = useState<any[]>([])
  const [verifDocsBusy, setVerifDocsBusy] = useState(false)
  const [verifNote, setVerifNote] = useState('')
  const [verifResult, setVerifResult] = useState('')

  // moderation
  const [modReviews, setModReviews] = useState<any[]>([])
  const [modReason, setModReason] = useState('')
  const [modResult, setModResult] = useState('')

  // refunds
  const [refunds, setRefunds] = useState<any[]>([])
  const [refundDetail, setRefundDetail] = useState<any | null>(null)
  const [rApprove, setRApprove] = useState('')
  const [rTeacherAdj, setRTeacherAdj] = useState('')
  const [rPlatformAdj, setRPlatformAdj] = useState('')
  const [rReason, setRReason] = useState('')
  const [rReconcileResult, setRReconcileResult] = useState('SUCCEEDED')
  const [rReconcileRef, setRReconcileRef] = useState('')
  const [refundResult, setRefundResult] = useState('')

  // disputes
  const [adminDisputes, setAdminDisputes] = useState<any[]>([])
  const [dStatus, setDStatus] = useState('')
  const [dDetail, setDDetail] = useState<any | null>(null)
  const [dAction, setDAction] = useState('REFUND_FULL')
  const [dResolution, setDResolution] = useState('')
  const [dResult, setDResult] = useState('')

  // payouts
  const [payouts, setPayouts] = useState<any[]>([])
  const [payoutTeacherId, setPayoutTeacherId] = useState('')
  const [payoutSessionIds, setPayoutSessionIds] = useState('')
  const [forceFail, setForceFail] = useState(false)
  const [payoutResult, setPayoutResult] = useState('')

  // sessions + ledger
  const [sessionRows, setSessionRows] = useState<any[]>([])
  const [viewerSessionId, setViewerSessionId] = useState('')
  const [viewerSession, setViewerSession] = useState<any | null>(null)
  const [viewerReport, setViewerReport] = useState<any | null>(null)
  const [ledgerRows, setLedgerRows] = useState<any[]>([])
  const [ledgerDetail, setLedgerDetail] = useState<any | null>(null)

  // users
  const [umQ, setUmQ] = useState('')
  const [umStatus, setUmStatus] = useState('')
  const [umRole, setUmRole] = useState('')
  const [umRows, setUmRows] = useState<any[]>([])
  const [umMeta, setUmMeta] = useState('')
  const [umDetail, setUmDetail] = useState<any | null>(null)
  const [umName, setUmName] = useState('')
  const [umReason, setUmReason] = useState('')
  const [umResult, setUmResult] = useState('')

  // jobs / audit
  const [jobResult, setJobResult] = useState('')
  const [jobRows, setJobRows] = useState<any[]>([])
  const [jobHeartbeat, setJobHeartbeat] = useState<any | null>(null)
  const [jobRuns, setJobRuns] = useState<any[]>([])
  const [jobScheduler, setJobScheduler] = useState<{ enabled: boolean; poll: number } | null>(null)
  const [jobBusy, setJobBusy] = useState('')
  const [notifyResult, setNotifyResult] = useState('')
  const [securityRows, setSecurityRows] = useState<any[]>([])
  const [eventRows, setEventRows] = useState<any[]>([])

  // ------------------------------------------------------------------- auth
  async function signIn() {
    setAuthBusy(true); setAuthError('')
    try {
      const { token: tk, refreshToken, roles: rs } = await apiLogin(identifier.trim(), password)
      setToken(tk); setRoles(rs || [])
      attachSession(refreshToken, setToken, () => { setToken(''); setRoles([]) })
      push('Signed in')
    } catch (e: any) {
      setAuthError(e.message)
    } finally { setAuthBusy(false) }
  }

  async function signOut() {
    await endSession(token)
    setToken(''); setRoles([])
    setBmRows([]); setPmRows([]); setPendingTeachers([]); setRefunds([]); setAdminDisputes([]); setPayouts([])
    setSessionRows([]); setLedgerRows([]); setUmRows([]); setSecurityRows([]); setEventRows([])
    push('Signed out')
  }

  async function call<T = any>(path: string, method: 'GET' | 'POST' | 'PATCH' = 'GET', body?: any, key?: string) {
    if (method === 'GET') return await apiGet<T>(path, token)
    if (method === 'PATCH') return await apiPatch<T>(path, body ?? {}, token)
    return await apiPost<T>(path, body ?? {}, token, key)
  }

  // ------------------------------------------------------------- monitoring
  const loadBookings = useCallback(async () => {
    try {
      const qs = bmStatus ? `?status=${bmStatus}` : ''
      const res: any = await apiGet(`/api/v1/admin/bookings${qs}`, token)
      setBmRows(res.data || [])
      push(`Bookings loaded: ${(res.data || []).length} (access audited)`)
    } catch (e: any) { push(`Bookings rejected: ${e.message}`) }
  }, [bmStatus, token, push])

  const loadPayments = useCallback(async () => {
    try {
      const qs = new URLSearchParams()
      if (pmProvider) qs.set('provider', pmProvider)
      if (pmStatus) qs.set('status', pmStatus)
      const s = qs.toString()
      const res: any = await apiGet(`/api/v1/admin/payments${s ? `?${s}` : ''}`, token)
      setPmRows(res.data || [])
      push(`Payments loaded: ${(res.data || []).length} (access audited)`)
    } catch (e: any) { push(`Payments rejected: ${e.message}`) }
  }, [pmProvider, pmStatus, token, push])

  async function openPayment(id: string) {
    try {
      const res: any = await apiGet(`/api/v1/admin/payments/${id}`, token)
      setPayDetail(res.data)
      push(`Payment ${shortId(id)} detail opened (sensitive read — audited)`)
    } catch (e: any) { push(`Payment detail rejected: ${e.message}`) }
  }

  // ----------------------------------------------------------- verification
  const loadPending = useCallback(async () => {
    try {
      const res: any = await call('/api/v1/admin/teachers/pending-verification')
      setPendingTeachers(res.data || [])
    } catch (e: any) { push(`Pending verification rejected: ${e.message}`) }
  }, [token]) // eslint-disable-line react-hooks/exhaustive-deps

  async function openVerif(teacherId: string) {
    try {
      const res: any = await call(`/api/v1/admin/teachers/${teacherId}/verifications`)
      setVerifDetail({ teacher_id: teacherId, ...(res.data || {}) })
      setVerifNote('')
      setVerifDocs([])
      await loadVerifDocs(teacherId)
    } catch (e: any) { push(`Verification detail rejected: ${e.message}`) }
  }

  // Documents get their own call because it mints signed URLs (audited). If it
  // fails the review panel still opens — an operator can approve a verification
  // with no documents attached, but not one whose documents they cannot see.
  async function loadVerifDocs(teacherId: string) {
    setVerifDocsBusy(true)
    try {
      const res: any = await call(`/api/v1/admin/teachers/${teacherId}/documents`)
      setVerifDocs(res.data?.documents || [])
    } catch (e: any) { push(`Documents rejected: ${e.message}`) }
    finally { setVerifDocsBusy(false) }
  }

  async function decideVerification(decision: 'verify' | 'reject') {
    const verificationId = verifDetail?.pending_verifications?.[0]?.id || verifDetail?.verification_id || verifDetail?.verifications?.[0]?.id
    if (!verifDetail?.teacher_id || !verificationId) { setVerifResult('No pending verification to decide.'); return }
    try {
      const res: any = await call(`/api/v1/admin/teachers/${verifDetail.teacher_id}/${decision}`, 'POST', {
        verification_id: verificationId,
        reviewer_note: verifNote || undefined,
        rejection_reason: decision === 'reject' ? (verifNote || 'Documents do not meet requirements') : undefined,
      })
      setVerifResult(`${decision === 'verify' ? 'Approved' : 'Rejected'} — profile status ${res.data?.profile_verification_status || res.data?.verification?.status || 'updated'}`)
      await loadPending()
      await openVerif(verifDetail.teacher_id)
    } catch (e: any) { setVerifResult(`Decision rejected: ${e.message}`) }
  }

  // -------------------------------------------------------------- moderation
  const loadModReviews = useCallback(async () => {
    try {
      const res: any = await call('/api/v1/admin/reviews')
      setModReviews(res.data || [])
    } catch (e: any) { push(`Reviews rejected: ${e.message}`) }
  }, [token]) // eslint-disable-line react-hooks/exhaustive-deps

  async function moderate(reviewId: string, action: string) {
    if (!modReason.trim()) { setModResult('A moderation reason is required (min 3 characters).'); return }
    try {
      const res: any = await call(`/api/v1/admin/reviews/${reviewId}/moderate`, 'POST', { action, reason: modReason.trim() })
      setModResult(`Review ${shortId(reviewId)} → ${res.data?.status || action}`)
      setModReason('')
      await loadModReviews()
    } catch (e: any) { setModResult(`Moderation rejected: ${e.message}`) }
  }

  // ----------------------------------------------------------------- refunds
  const loadRefunds = useCallback(async () => {
    try {
      const res: any = await call('/api/v1/admin/refunds')
      setRefunds(res.data || [])
    } catch (e: any) { push(`Refunds rejected: ${e.message}`) }
  }, [token]) // eslint-disable-line react-hooks/exhaustive-deps

  async function openRefund(id: string) {
    try {
      const res: any = await call(`/api/v1/admin/refunds/${id}`)
      setRefundDetail(res.data)
      setRApprove(String(res.data?.requested_amount ?? ''))
      setRTeacherAdj('')
      setRPlatformAdj('')
      setRReason('')
    } catch (e: any) { push(`Refund detail rejected: ${e.message}`) }
  }

  async function refundAction(action: string, body?: any) {
    if (!refundDetail?.id) return
    try {
      const res: any = await call(`/api/v1/admin/refunds/${refundDetail.id}/${action}`, 'POST', body ?? {}, `refund-${action}-${crypto.randomUUID()}`)
      setRefundResult(`${action} — now ${res.data?.status || 'updated'}`)
      await loadRefunds()
      await openRefund(refundDetail.id)
    } catch (e: any) { setRefundResult(`${action} rejected: ${e.message}`) }
  }

  // ---------------------------------------------------------------- disputes
  const loadAdminDisputes = useCallback(async () => {
    try {
      const qs = dStatus ? `?status=${dStatus}` : ''
      const res: any = await call(`/api/v1/admin/disputes${qs}`)
      setAdminDisputes(res.data || [])
    } catch (e: any) { push(`Disputes rejected: ${e.message}`) }
  }, [dStatus, token]) // eslint-disable-line react-hooks/exhaustive-deps

  async function resolveDispute() {
    if (!dDetail?.id) return
    try {
      const res: any = await call(`/api/v1/admin/disputes/${dDetail.id}/resolve`, 'POST', {
        action: dAction,
        resolution: dResolution || undefined,
      }, `resolve-${crypto.randomUUID()}`)
      setDResult(`Dispute resolved — ${res.data?.status || 'RESOLVED'}`)
      await loadAdminDisputes()
    } catch (e: any) { setDResult(`Resolution rejected: ${e.message}`) }
  }

  // ----------------------------------------------------------------- payouts
  const loadPayouts = useCallback(async () => {
    try {
      const res: any = await call('/api/v1/admin/payouts')
      setPayouts(res.data || [])
    } catch (e: any) { push(`Payouts rejected: ${e.message}`) }
  }, [token]) // eslint-disable-line react-hooks/exhaustive-deps

  async function processPayout() {
    try {
      const ids = payoutSessionIds.split(',').map((s) => s.trim()).filter(Boolean)
      if (!payoutTeacherId.trim() || ids.length === 0) { setPayoutResult('teacher_id and at least one session_id are required.'); return }
      const res: any = await call('/api/v1/admin/payouts/process', 'POST', {
        teacher_id: payoutTeacherId.trim(),
        session_ids: ids,
        force_failure: forceFail,
      }, `payout-${crypto.randomUUID()}`)
      setPayoutResult(`Payout ${shortId(res.data?.payout?.id || res.data?.id)} — ${res.data?.payout?.status || res.data?.status || 'processed'}`)
      await loadPayouts()
    } catch (e: any) { setPayoutResult(`Payout rejected: ${e.message}`) }
  }

  // -------------------------------------------------------- sessions + ledger
  const loadSessions = useCallback(async () => {
    try {
      const res: any = await apiGet('/api/v1/sessions', token)
      setSessionRows(res.data || [])
    } catch (e: any) { push(`Sessions rejected: ${e.message}`) }
  }, [token, push])

  async function openSessionViewer(id: string) {
    if (!id) return
    setViewerSessionId(id)
    try {
      const [s, r] = await Promise.all([
        apiGet(`/api/v1/sessions/${id}`, token),
        apiGet(`/api/v1/sessions/${id}/report`, token).catch(() => ({ data: null } as any)),
      ])
      setViewerSession((s as any).data)
      setViewerReport((r as any).data)
    } catch (e: any) { push(`Session viewer rejected: ${e.message}`) }
  }

  const loadLedger = useCallback(async () => {
    try {
      const res: any = await call('/api/v1/admin/ledger/transactions')
      setLedgerRows(res.data || [])
    } catch (e: any) { push(`Ledger rejected: ${e.message}`) }
  }, [token]) // eslint-disable-line react-hooks/exhaustive-deps

  async function viewLedgerTx(id: string) {
    try {
      const res: any = await call(`/api/v1/admin/ledger/transactions/${id}`)
      setLedgerDetail(res.data)
    } catch (e: any) { push(`Ledger detail rejected: ${e.message}`) }
  }

  // ------------------------------------------------------------------- users
  const loadUsers = useCallback(async () => {
    try {
      const qs = new URLSearchParams()
      if (umQ.trim()) qs.set('q', umQ.trim())
      if (umStatus) qs.set('status', umStatus)
      if (umRole) qs.set('role', umRole)
      const s = qs.toString()
      const res: any = await call(`/api/v1/admin/users${s ? `?${s}` : ''}`)
      setUmRows(res.data || [])
      setUmMeta(`${(res.data || []).length} shown${res.pagination?.has_more ? ' · more available (keyset pagination)' : ''} — reads audited`)
    } catch (e: any) { setUmResult(`Users rejected: ${e.message}`) }
  }, [umQ, umStatus, umRole, token]) // eslint-disable-line react-hooks/exhaustive-deps

  async function viewUser(id: string) {
    try {
      const res: any = await call(`/api/v1/admin/users/${id}`)
      setUmDetail(res.data)
      setUmName(res.data.full_name || '')
    } catch (e: any) { setUmResult(`User detail rejected: ${e.message}`) }
  }

  async function renameUser(id: string) {
    try {
      await call(`/api/v1/admin/users/${id}`, 'PATCH', { full_name: umName.trim() })
      setUmResult('Full name updated')
      await viewUser(id); await loadUsers()
    } catch (e: any) { setUmResult(`Update rejected: ${e.message}`) }
  }

  async function userStatus(action: 'suspend' | 'reactivate' | 'delete', id: string) {
    if (action !== 'reactivate' && !window.confirm(`Confirm ${action} for user ${shortId(id)}? This is audited and takes effect immediately.`)) return
    try {
      const res: any = await call(`/api/v1/admin/users/${id}/${action}`, 'POST', { reason: umReason || undefined }, `${action}-${crypto.randomUUID()}`)
      setUmResult(`${action} — status ${res.data?.status || 'updated'}`)
      await loadUsers()
      if (umDetail?.id === id) await viewUser(id)
    } catch (e: any) { setUmResult(`${action} rejected: ${e.message}`) }
  }

  // -------------------------------------------------------------- jobs/audit
  const loadJobs = useCallback(async () => {
    try {
      const res: any = await apiGet('/api/v1/admin/jobs', token)
      const d = res.data || {}
      setJobRows(d.jobs || [])
      setJobHeartbeat(d.heartbeat || null)
      setJobRuns(d.recent_runs || [])
      setJobScheduler({ enabled: !!d.scheduler_enabled, poll: d.poll_interval_seconds || 0 })
    } catch (e: any) { push(`Scheduler status rejected: ${e.message}`) }
  }, [token, push])

  async function runJob(path: string, label: string) {
    // path is the legacy /internal/jobs/<x> slug; the scheduler keys differ only
    // in spelling for the notification worker, handled by the caller.
    const jobKey = path.replace(/^jobs\//, '')
    setJobBusy(jobKey)
    try {
      const res: any = await apiPost(`/api/v1/admin/jobs/${jobKey}/run`, {}, token,
        `job-${jobKey}-${crypto.randomUUID()}`)
      const d = res.data || {}
      setJobResult(`${label}: ${d.status} (${d.duration_ms}ms)${d.error ? ` — ${d.error}` : ''}`)
      push(`${label} ${d.status === 'SUCCESS' ? 'executed' : d.status.toLowerCase()}`)
      await loadJobs()
    } catch (e: any) { setJobResult(`${label} rejected: ${e.message}`) }
    finally { setJobBusy('') }
  }

  async function setJobEnabled(jobKey: string, enabled: boolean) {
    setJobBusy(jobKey)
    try {
      await apiPatch(`/api/v1/admin/jobs/${jobKey}`, { is_enabled: enabled }, token)
      push(`${jobKey} ${enabled ? 'enabled' : 'disabled'}`)
      await loadJobs()
    } catch (e: any) { push(`Could not update ${jobKey}: ${e.message}`) }
    finally { setJobBusy('') }
  }

  async function resetJob(jobKey: string) {
    setJobBusy(jobKey)
    try {
      await apiPatch(`/api/v1/admin/jobs/${jobKey}`, { action: 'reset' }, token)
      push(`${jobKey} unpaused`)
      await loadJobs()
    } catch (e: any) { push(`Could not reset ${jobKey}: ${e.message}`) }
    finally { setJobBusy('') }
  }

  async function setJobInterval(jobKey: string, seconds: number) {
    if (!Number.isFinite(seconds) || seconds < 60) { push('Interval must be at least 60 seconds'); return }
    setJobBusy(jobKey)
    try {
      await apiPatch(`/api/v1/admin/jobs/${jobKey}`, { interval_seconds: Math.round(seconds) }, token)
      push(`${jobKey} interval set to ${Math.round(seconds)}s`)
      await loadJobs()
    } catch (e: any) { push(`Could not change cadence: ${e.message}`) }
    finally { setJobBusy('') }
  }

  async function runNotificationWorker() {
    try {
      const res: any = await call('/api/v1/internal/notifications/send-pending', 'POST', {}, `notif-${crypto.randomUUID()}`)
      setNotifyResult(`Drained: ${JSON.stringify(res.data).slice(0, 200)}`)
    } catch (e: any) { setNotifyResult(`Worker rejected: ${e.message}`) }
  }

  async function loadSecurityEvents() {
    try {
      const res: any = await call('/api/v1/admin/security-events')
      setSecurityRows(res.data || [])
      push('Security events read (audited)')
    } catch (e: any) { push(`Security events rejected: ${e.message}`) }
  }

  async function loadEvents() {
    try {
      const res: any = await call('/api/v1/admin/events')
      setEventRows(res.data || [])
      push('Event ledger read (audited)')
    } catch (e: any) { push(`Events rejected: ${e.message}`) }
  }

  useEffect(() => {
    if (!token) return
    void loadBookings(); void loadPayments(); void loadPending(); void loadRefunds()
    void loadAdminDisputes(); void loadPayouts(); void loadSessions(); void loadLedger(); void loadUsers()
  }, [token]) // eslint-disable-line react-hooks/exhaustive-deps

  // ------------------------------------------------------------------ derived
  const summary = useMemo(() => ({
    bookings: bmRows.length,
    payments: pmRows.length,
    pendingVerifications: pendingTeachers.length,
    refundsOpen: refunds.filter((r) => ['REQUESTED', 'APPROVED', 'PROVIDER_PENDING'].includes(r.status)).length,
    disputesOpen: adminDisputes.filter((d) => d.status === 'OPEN').length,
    users: umRows.length,
  }), [bmRows, pmRows, pendingTeachers, refunds, adminDisputes, umRows])

  // ------------------------------------------------------------------- render
  return (
    <>
      <section className="console-hero">
        <span className="eyebrow">Operations &amp; admin console</span>
        <h1>Keep the marketplace trustworthy</h1>
        <p>
          Verify teachers, moderate reviews, resolve disputes, run refunds and payouts, and watch payments and the
          ledger. Every sensitive read and mutation here is audited.
        </p>
        <div className="hero-meta">
          <span className="badge plain">{token ? 'Signed in' : 'Not signed in'}</span>
          {roles.length > 0 && <span className="badge plain">{roles.join(' · ')}</span>}
          <span className="badge plain">Access is logged</span>
        </div>
      </section>

      <nav className="subnav" aria-label="Console sections">
        {SECTION_LINKS.map(([href, label]) => <a key={href} href={href}>{label}</a>)}
        {token
          ? <span className="session-chip"><span className="dot on" aria-hidden="true" /> Signed in <button className="btn-ghost btn-sm" onClick={signOut} style={{ padding: '2px 6px' }}>Sign out</button></span>
          : <span className="session-chip"><span className="dot" aria-hidden="true" /> Locked</span>}
      </nav>

      {!token && (
        <section className="card">
          <div className="card-head">
            <h2>Sign in</h2>
            <span className="badge warning">Privileged access</span>
          </div>
          <p className="card-sub">
            Admin, OPS and SUPPORT accounts are seeded outside public registration. Sign in with a seeded account —
            there is no self-service admin sign-up by design.
          </p>
          <div className="grid-2">
            <div className="stack">
              <div className="field">
                <label htmlFor="a-id">Email or phone</label>
                <input id="a-id" value={identifier} onChange={(e) => setIdentifier(e.target.value)} placeholder="ops@example.com" />
              </div>
              <div className="field">
                <label htmlFor="a-pw">Password</label>
                <input id="a-pw" type="password" value={password} onChange={(e) => setPassword(e.target.value)} />
              </div>
              <button className="primary" onClick={signIn} disabled={authBusy || !identifier.trim()}>
                {authBusy ? 'Signing in…' : 'Sign in'}
              </button>
              {authError && <div className="notice danger"><span><b>Sign-in failed.</b> {authError}</span></div>}
            </div>
            <div className="card-inset" style={{ marginTop: 0 }}>
              <h4>What this console can do</h4>
              <ul className="list">
                <li>Approve or reject teacher verification</li>
                <li>Moderate reviews, resolve disputes</li>
                <li>Approve, reject, reconcile refunds</li>
                <li>Monitor payments, bookings and the ledger</li>
                <li>Trigger the background jobs manually</li>
              </ul>
            </div>
          </div>
        </section>
      )}

      {/* ----------------------------------------------------------- monitoring */}
      <section className="card" id="monitoring">
        <div className="card-head">
          <h2>Monitoring</h2>
          <div className="row">
            <button className="btn-sm" onClick={loadSecurityEvents} disabled={!token}>Security events</button>
            <button className="btn-sm" onClick={loadEvents} disabled={!token}>Event ledger</button>
          </div>
        </div>
        <p className="card-sub">Live operational counts, then bookings and payments with their filters.</p>
        <div className="grid-4">
          <div className="kv"><div><dt>Bookings</dt><dd>{summary.bookings}</dd></div></div>
          <div className="kv"><div><dt>Payments</dt><dd>{summary.payments}</dd></div></div>
          <div className="kv"><div><dt>Pending verifications</dt><dd>{summary.pendingVerifications}</dd></div></div>
          <div className="kv"><div><dt>Open disputes</dt><dd>{summary.disputesOpen}</dd></div></div>
          <div className="kv"><div><dt>Open refunds</dt><dd>{summary.refundsOpen}</dd></div></div>
          <div className="kv"><div><dt>Users in view</dt><dd>{summary.users}</dd></div></div>
        </div>

        <hr className="divider" />
        <h3>Booking monitoring</h3>
        <div className="toolbar">
          <select value={bmStatus} onChange={(e) => setBmStatus(e.target.value)} aria-label="Booking status">
            <option value="">All statuses</option>
            {BOOKING_STATUSES.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
          <button className="primary" onClick={loadBookings} disabled={!token}>Load bookings</button>
        </div>
        {bmRows.length === 0
          ? <div className="empty">No booking loaded.</div>
          : (
            <div className="tablewrap">
              <table className="data">
                <thead><tr><th>Booking</th><th>Status</th><th>Teacher</th><th>Student</th><th>Scheduled</th><th>Price</th></tr></thead>
                <tbody>
                  {bmRows.slice(0, 40).map((b) => (
                    <tr key={b.id}>
                      <td className="mono">{shortId(b.id)}</td>
                      <td><span className={`badge ${statusTone(b.status)}`}>{b.status}</span></td>
                      <td>{b.teacher_public_name || b.teacher_name || '—'}</td>
                      <td>{b.student_display_name || '—'}</td>
                      <td className="nowrap">{when(b.scheduled_start)}</td>
                      <td className="nowrap">{money(b.price_amount, b.currency)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

        <hr className="divider" />
        <h3>Payment monitoring</h3>
        <div className="toolbar">
          <select value={pmProvider} onChange={(e) => setPmProvider(e.target.value)} aria-label="Provider">
            <option value="">All providers</option>
            {PROVIDERS.map((p) => <option key={p} value={p}>{p}</option>)}
          </select>
          <select value={pmStatus} onChange={(e) => setPmStatus(e.target.value)} aria-label="Payment status">
            <option value="">All statuses</option>
            {PAYMENT_STATUSES.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
          <button className="primary" onClick={loadPayments} disabled={!token}>Load payments</button>
        </div>
        {pmRows.length === 0
          ? <div className="empty">No payment loaded.</div>
          : (
            <div className="tablewrap">
              <table className="data">
                <thead><tr><th>Payment</th><th>Provider</th><th>Amount</th><th>Status</th><th>Booking</th><th>Refunds</th><th>Reconciled</th><th>Payload</th><th /></tr></thead>
                <tbody>
                  {pmRows.map((p) => (
                    <tr key={p.id}>
                      <td className="mono">{shortId(p.id)}</td>
                      <td>{p.provider}</td>
                      <td className="nowrap">{money(p.amount, p.currency)}</td>
                      <td><span className={`badge ${statusTone(p.status)}`}>{p.status}</span></td>
                      <td><span className={`badge ${statusTone(p.booking_status)}`}>{p.booking_status}</span></td>
                      <td className="nowrap">{p.refund_count ? `${p.refund_count} · ${refundLabel(p.latest_refund_status)}` : '—'}</td>
                      <td>{p.has_reconciliation ? <span className="badge success">reconciled</span> : '—'}</td>
                      <td>{p.raw_provider_payload_present ? <span className="badge info">present (redacted)</span> : '—'}</td>
                      <td><button className="btn-sm" onClick={() => openPayment(p.id)}>Detail</button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        {payDetail && (
          <div className="card-inset">
            <div className="card-head" style={{ marginBottom: 8 }}>
              <h3 style={{ margin: 0 }}>Payment {shortId(payDetail.id)}</h3>
              <div className="row">
                <span className={`badge ${statusTone(payDetail.status)}`}>{payDetail.status}</span>
                <button className="btn-sm" onClick={() => setPayDetail(null)}>Close</button>
              </div>
            </div>
            <dl className="kv">
              <div><dt>Amount</dt><dd>{money(payDetail.amount, payDetail.currency)}</dd></div>
              <div><dt>Provider</dt><dd>{payDetail.provider}</dd></div>
              <div><dt>Booking</dt><dd>{shortId(payDetail.booking_id)} · {payDetail.booking_status}</dd></div>
              <div><dt>Teacher</dt><dd>{payDetail.teacher_public_name || '—'}</dd></div>
              <div><dt>Student</dt><dd>{payDetail.student_display_name || '—'}</dd></div>
              <div><dt>Initiated</dt><dd style={{ fontSize: 13 }}>{when(payDetail.initiated_at)}</dd></div>
            </dl>
            {(payDetail.refunds || []).length > 0 && (
              <>
                <h4 style={{ marginTop: 12 }}>Refunds</h4>
                <ul className="list">
                  {(payDetail.refunds as any[]).map((r) => (
                    <li key={r.id}>
                      <span>{refundLabel(r.status)} <span className="muted small">· {r.refund_type}</span></span>
                      <span className="small">{r.approved_amount ? money(r.approved_amount, r.currency) : `requested ${money(r.requested_amount, r.currency)}`}</span>
                    </li>
                  ))}
                </ul>
              </>
            )}
            <p className="hint">Raw provider payloads are never returned — only their presence as a boolean.</p>
          </div>
        )}
        {(securityRows.length > 0 || eventRows.length > 0) && (
          <>
            <hr className="divider" />
            <div className="grid-2">
              {securityRows.length > 0 && (
                <div>
                  <h4>Security events ({securityRows.length})</h4>
                  <ul className="list">
                    {securityRows.slice(0, 12).map((s) => (
                      <li key={s.id}>
                        <span><b>{s.event_type}</b> <span className="muted small">· severity {s.severity}</span></span>
                        <span className="small muted">{when(s.created_at)}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {eventRows.length > 0 && (
                <div>
                  <h4>Event ledger ({eventRows.length})</h4>
                  <ul className="list">
                    {eventRows.slice(0, 12).map((ev) => (
                      <li key={ev.id}>
                        <span><b>{ev.event_type}</b> <span className="muted small">· {ev.entity_type || '—'}</span></span>
                        <span className="small muted">{when(ev.created_at)}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          </>
        )}
      </section>

      {/* --------------------------------------------------------- verification */}
      <section className="card" id="verification">
        <div className="card-head">
          <h2>Teacher verification</h2>
          <button className="btn-sm" onClick={loadPending} disabled={!token}>Refresh queue</button>
        </div>
        <p className="card-sub">
          Approval here is what puts “identity verified” or “qualifications verified” on a public teacher profile.
          Rejections require a reason the teacher can act on.
        </p>
        {pendingTeachers.length === 0
          ? <div className="empty">The verification queue is empty.</div>
          : (
            <div className="tablewrap">
              <table className="data">
                <thead><tr><th>Teacher</th><th>Status</th><th>Submitted</th><th /></tr></thead>
                <tbody>
                  {pendingTeachers.map((t) => (
                    <tr key={t.teacher_id || t.id}>
                      <td>{t.public_name || shortId(t.teacher_id || t.id)}</td>
                      <td><span className={`badge ${statusTone(t.verification_status || t.status)}`}>{t.verification_status || t.status || 'SUBMITTED'}</span></td>
                      <td className="nowrap">{when(t.submitted_at || t.created_at)}</td>
                      <td><button className="btn-sm" onClick={() => openVerif(t.teacher_id || t.id)}>Review</button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        {verifDetail && (
          <div className="card-inset">
            <h3 style={{ marginTop: 0 }}>Review teacher {shortId(verifDetail.teacher_id)}</h3>
            {(verifDetail.verifications || verifDetail.pending_verifications || []).length > 0 && (
              <ul className="list">
                {(verifDetail.verifications || verifDetail.pending_verifications || []).map((v: any) => (
                  <li key={v.id}>
                    <span><b>{String(v.verification_type).replace(/_/g, ' ')}</b> <span className="muted small">· {v.institution || v.metadata?.institution || 'no institution'}</span></span>
                    <span className={`badge ${statusTone(v.status)}`}>{v.status}</span>
                  </li>
                ))}
              </ul>
            )}
            <div style={{ marginTop: 14 }}>
              <div className="row" style={{ alignItems: 'baseline' }}>
                <b style={{ fontSize: 14 }}>Documents</b>
                <button className="btn-sm" disabled={verifDocsBusy}
                  onClick={() => loadVerifDocs(verifDetail.teacher_id)}>
                  {verifDocsBusy ? 'Loading…' : 'Refresh links'}
                </button>
              </div>
              <p className="small muted" style={{ marginTop: 4 }}>
                Opening a document is logged (DOCUMENT_ACCESS) and links expire after 5 minutes.
              </p>
              {verifDocs.length === 0
                ? (
                  <div className="notice warning" style={{ marginTop: 8 }}>
                    <span>
                      <b>No document attached.</b> You are approving a claim with no evidence — only do this if the
                      teacher verified identity some other way.
                    </span>
                  </div>
                )
                : (
                  <ul className="list">
                    {verifDocs.map((d) => (
                      <li key={d.id}>
                        <span>
                          <b>{String(d.document_type).replace(/_/g, ' ').toLowerCase()}</b>{' '}
                          <span className="small muted">
                            {d.file_mime_type} · {d.file_size_bytes ? `${Math.round(d.file_size_bytes / 1024)} KB` : 'size unknown'}
                            {d.verification_type ? ` · ${String(d.verification_type).replace(/_/g, ' ')}` : ''}
                            {d.access_count > 0 ? ` · opened ${d.access_count}×` : ''}
                          </span>
                        </span>
                        <span className="badge plain">{d.status}</span>
                        <a className="btn-sm" href={d.signed_url?.url} target="_blank" rel="noopener noreferrer"
                          style={{ textDecoration: 'none', marginLeft: 8 }}>
                          Open
                        </a>
                      </li>
                    ))}
                  </ul>
                )}
            </div>
            <div className="field" style={{ marginTop: 12 }}>
              <label htmlFor="v-note">Reviewer note / rejection reason</label>
              <input id="v-note" value={verifNote} onChange={(e) => setVerifNote(e.target.value)} placeholder="Required for a rejection" />
            </div>
            <div className="row" style={{ marginTop: 12 }}>
              <button className="primary" onClick={() => decideVerification('verify')}>Approve</button>
              <button className="btn-danger" onClick={() => decideVerification('reject')} disabled={!verifNote.trim()}>Reject</button>
              <button className="btn-sm" onClick={() => setVerifDetail(null)}>Close</button>
            </div>
            {verifResult && <p className="hint" style={{ marginTop: 8 }}>{verifResult}</p>}
          </div>
        )}
      </section>

      {/* ----------------------------------------------------------- moderation */}
      <section className="card" id="moderation">
        <div className="card-head">
          <h2>Review moderation</h2>
          <button className="btn-sm" onClick={loadModReviews} disabled={!token}>Load reviews</button>
        </div>
        <p className="card-sub">Flag, hide, restore or remove reviews. A reason is required for every action and is recorded.</p>
        <div className="toolbar">
          <input placeholder="moderation reason (min 3 characters)" value={modReason} onChange={(e) => setModReason(e.target.value)} style={{ minWidth: 320 }} />
        </div>
        {modReviews.length === 0
          ? <div className="empty">No review loaded.</div>
          : (
            <ul className="list">
              {modReviews.slice(0, 30).map((r) => {
                const actions = r.status === 'VISIBLE' ? ['FLAG', 'REMOVE']
                  : r.status === 'FLAGGED' ? ['HIDE', 'RESTORE', 'REMOVE']
                  : r.status === 'HIDDEN' ? ['RESTORE', 'REMOVE'] : []
                return (
                  <li key={r.id}>
                    <span>
                      {'★'.repeat(Math.max(0, Number(r.rating) || 0))} <b>{r.teacher_public_name || 'teacher'}</b>
                      <span className="muted small"> — “{r.comment || 'no comment'}” · {r.is_verified ? 'verified' : 'unverified'}</span>
                    </span>
                    <span className="row" style={{ gap: 6 }}>
                      <span className={`badge ${statusTone(r.status)}`}>{r.status}</span>
                      {actions.map((a) => (
                        <button
                          key={a}
                          className={a === 'REMOVE' ? 'btn-sm btn-danger' : 'btn-sm'}
                          onClick={() => moderate(r.id, a)}
                          disabled={!modReason.trim()}
                        >
                          {a.toLowerCase()}
                        </button>
                      ))}
                    </span>
                  </li>
                )
              })}
            </ul>
          )}
        {modResult && <p className="hint" style={{ marginTop: 8 }}>{modResult}</p>}
      </section>

      {/* -------------------------------------------------------------- refunds */}
      <section className="card" id="refunds">
        <div className="card-head">
          <h2>Refunds</h2>
          <button className="btn-sm" onClick={loadRefunds} disabled={!token}>Refresh</button>
        </div>
        <p className="card-sub">
          The refund state machine: requested → approved → provider pending → succeeded / failed. Every transition is
          audited and drives the payment state.
        </p>
        {refunds.length === 0
          ? <div className="empty">No refund yet.</div>
          : (
            <div className="tablewrap">
              <table className="data">
                <thead><tr><th>Refund</th><th>Status</th><th>Type</th><th>Requested</th><th>Approved</th><th /></tr></thead>
                <tbody>
                  {refunds.map((r) => (
                    <tr key={r.id}>
                      <td className="mono">{shortId(r.id)}</td>
                      <td><span className={`badge ${statusTone(r.status)}`}>{refundLabel(r.status)}</span></td>
                      <td>{r.refund_type || '—'}</td>
                      <td className="nowrap">{money(r.requested_amount, r.currency)}</td>
                      <td className="nowrap">{r.approved_amount ? money(r.approved_amount, r.currency) : '—'}</td>
                      <td><button className="btn-sm" onClick={() => openRefund(r.id)}>Open</button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        {refundDetail && (
          <div className="card-inset">
            <div className="card-head" style={{ marginBottom: 8 }}>
              <h3 style={{ margin: 0 }}>Refund {shortId(refundDetail.id)}</h3>
              <div className="row">
                <span className={`badge ${statusTone(refundDetail.status)}`}>{refundLabel(refundDetail.status)}</span>
                <button className="btn-sm" onClick={() => { setRefundDetail(null); setRefundResult('') }}>Close</button>
              </div>
            </div>
            <dl className="kv" style={{ marginBottom: 12 }}>
              <div><dt>Requested</dt><dd>{money(refundDetail.requested_amount, refundDetail.currency)}</dd></div>
              <div><dt>Type</dt><dd>{refundDetail.refund_type || '—'}</dd></div>
              <div><dt>Reason code</dt><dd>{refundDetail.reason_code || '—'}</dd></div>
              <div><dt>Provider ref</dt><dd className="mono">{refundDetail.provider_refund_id || '—'}</dd></div>
            </dl>
            <p className="hint">{refundDetail.reason || 'No free-text reason recorded.'}</p>
            <div className="grid-3" style={{ marginTop: 12 }}>
              <div className="field">
                <label htmlFor="r-appr">Approved amount</label>
                <input id="r-appr" value={rApprove} onChange={(e) => setRApprove(e.target.value)} placeholder={String(refundDetail.requested_amount || '')} />
              </div>
              <div className="field">
                <label htmlFor="r-tadj">Teacher adjustment (optional)</label>
                <input id="r-tadj" value={rTeacherAdj} onChange={(e) => setRTeacherAdj(e.target.value)} />
              </div>
              <div className="field">
                <label htmlFor="r-padj">Platform adjustment (optional)</label>
                <input id="r-padj" value={rPlatformAdj} onChange={(e) => setRPlatformAdj(e.target.value)} />
              </div>
            </div>
            <div className="field" style={{ marginTop: 10 }}>
              <label htmlFor="r-why">Decision reason</label>
              <input id="r-why" value={rReason} onChange={(e) => setRReason(e.target.value)} placeholder="Required for reject/cancel" />
            </div>
            <div className="row" style={{ marginTop: 12 }}>
              <button
                className="primary"
                onClick={() => refundAction('approve', {
                  approved_amount: rApprove || undefined,
                  teacher_adjustment_amount: rTeacherAdj || undefined,
                  platform_adjustment_amount: rPlatformAdj || undefined,
                  reason: rReason || undefined,
                })}
                disabled={refundDetail.status !== 'REQUESTED'}
              >
                Approve
              </button>
              <button onClick={() => refundAction('reject', { reason: rReason || 'Does not meet refund policy' })} disabled={refundDetail.status !== 'REQUESTED'}>
                Reject
              </button>
              <button onClick={() => refundAction('cancel', { reason: rReason || 'Cancelled by operations' })} disabled={!['REQUESTED', 'APPROVED'].includes(refundDetail.status)}>
                Cancel
              </button>
              <button className="primary" onClick={() => refundAction('mock/succeed')} disabled={refundDetail.status !== 'PROVIDER_PENDING'}>
                Mock provider success
              </button>
              <button onClick={() => refundAction('mock/fail')} disabled={refundDetail.status !== 'PROVIDER_PENDING'}>
                Mock provider failure
              </button>
            </div>
            <hr className="divider" />
            <h4>Reconciliation</h4>
            <div className="toolbar">
              <select value={rReconcileResult} onChange={(e) => setRReconcileResult(e.target.value)} aria-label="Reconcile result">
                <option value="SUCCEEDED">SUCCEEDED</option>
                <option value="FAILED">FAILED</option>
              </select>
              <input value={rReconcileRef} onChange={(e) => setRReconcileRef(e.target.value)} placeholder="provider reference" aria-label="Provider reference" style={{ minWidth: 240 }} />
              <button onClick={() => refundAction('reconcile', { result: rReconcileResult, provider_refund_id: rReconcileRef || undefined })} disabled={!rReconcileRef.trim()}>
                Reconcile
              </button>
            </div>
            {refundResult && <p className="hint">{refundResult}</p>}
          </div>
        )}
      </section>

      {/* ------------------------------------------------------------- disputes */}
      <section className="card" id="disputes">
        <div className="card-head">
          <h2>Disputes</h2>
          <div className="row">
            <select value={dStatus} onChange={(e) => setDStatus(e.target.value)} aria-label="Dispute status">
              <option value="">All statuses</option>
              {['OPEN', 'UNDER_REVIEW', 'RESOLVED', 'CANCELLED'].map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
            <button className="btn-sm" onClick={loadAdminDisputes} disabled={!token}>Refresh</button>
          </div>
        </div>
        <p className="card-sub">Open disputes, their linked refunds, and the recorded resolution.</p>
        {adminDisputes.length === 0
          ? <div className="empty">No dispute in this view.</div>
          : (
            <ul className="list">
              {adminDisputes.map((d) => (
                <li key={d.id}>
                  <span>
                    <b>{String(d.category).replace(/_/g, ' ')}</b>{' '}
                    <span className={`badge ${statusTone(d.status)}`}>{d.status}</span>
                    <span className="muted small"> · priority {d.priority} · {d.student_display_name || 'student'} · {when(d.created_at)}</span>
                  </span>
                  <button className="btn-sm" onClick={() => { setDDetail(d); setDResult('') }}>Resolve</button>
                </li>
              ))}
            </ul>
          )}
        {dDetail && (
          <div className="card-inset">
            <div className="card-head" style={{ marginBottom: 8 }}>
              <h3 style={{ margin: 0 }}>Dispute {String(dDetail.category).replace(/_/g, ' ')}</h3>
              <div className="row">
                <span className={`badge ${statusTone(dDetail.status)}`}>{dDetail.status}</span>
                <button className="btn-sm" onClick={() => setDDetail(null)}>Close</button>
              </div>
            </div>
            <p>{dDetail.description || 'No description provided.'}</p>
            <div className="grid-2">
              <div className="field">
                <label htmlFor="d-action">Resolution action</label>
                <select id="d-action" value={dAction} onChange={(e) => setDAction(e.target.value)}>
                  {['REFUND_FULL', 'REFUND_PARTIAL', 'NO_ACTION', 'WARN_TEACHER', 'SUSPEND_TEACHER'].map((a) => (
                    <option key={a} value={a}>{a.replace(/_/g, ' ')}</option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label htmlFor="d-res">Resolution note</label>
                <input id="d-res" value={dResolution} onChange={(e) => setDResolution(e.target.value)} placeholder="What was decided and why" />
              </div>
            </div>
            <div className="row" style={{ marginTop: 12 }}>
              <button className="primary" onClick={resolveDispute} disabled={dDetail.status !== 'OPEN'}>Resolve dispute</button>
              <button onClick={() => call(`/api/v1/admin/disputes/${dDetail.id}/review`, 'POST', {})} disabled={dDetail.status !== 'OPEN'}>Mark under review</button>
            </div>
            {dResult && <p className="hint" style={{ marginTop: 8 }}>{dResult}</p>}
          </div>
        )}
      </section>

      {/* -------------------------------------------------------------- payouts */}
      <section className="card" id="payouts">
        <div className="card-head">
          <h2>Payouts</h2>
          <button className="btn-sm" onClick={loadPayouts} disabled={!token}>Refresh</button>
        </div>
        <p className="card-sub">Group eligible completed sessions into a payout and run it through the mocked provider.</p>
        <div className="grid-3">
          <div className="field">
            <label htmlFor="po-teacher">Teacher id</label>
            <input id="po-teacher" value={payoutTeacherId} onChange={(e) => setPayoutTeacherId(e.target.value)} placeholder="teacher UUID" />
          </div>
          <div className="field">
            <label htmlFor="po-sessions">Session ids (comma separated)</label>
            <input id="po-sessions" value={payoutSessionIds} onChange={(e) => setPayoutSessionIds(e.target.value)} placeholder="uuid, uuid" />
          </div>
          <div className="field">
            <label htmlFor="po-fail">Provider outcome</label>
            <label htmlFor="po-fail" className="row" style={{ fontWeight: 500, gap: 8 }}>
              <input id="po-fail" type="checkbox" checked={forceFail} onChange={(e) => setForceFail(e.target.checked)} />
              force a mocked failure
            </label>
          </div>
        </div>
        <div className="row" style={{ marginTop: 12 }}>
          <button className="primary" onClick={processPayout} disabled={!token}>Process payout (mocked)</button>
        </div>
        {payoutResult && <p className="hint" style={{ marginTop: 8 }}>{payoutResult}</p>}
        {payouts.length > 0 && (
          <>
            <h4 style={{ marginTop: 14 }}>Recent payouts</h4>
            <ul className="list">
              {payouts.slice(0, 20).map((p) => (
                <li key={p.id}>
                  <span><b>{p.teacher_public_name || shortId(p.teacher_id)}</b> <span className="muted small">· {money(p.amount, p.currency)} · {p.item_count} item(s)</span></span>
                  <span className={`badge ${statusTone(p.status)}`}>{p.status}</span>
                </li>
              ))}
            </ul>
          </>
        )}
      </section>

      {/* ------------------------------------------------------------- sessions */}
      <section className="card" id="sessions">
        <div className="card-head">
          <h2>Session &amp; report viewer</h2>
          <button className="btn-sm" onClick={loadSessions} disabled={!token}>Load sessions</button>
        </div>
        <p className="card-sub">
          Operational read used by the dispute workflow: the full session state plus the teacher’s report. Reads are
          audited.
        </p>
        <div className="toolbar">
          <input placeholder="session UUID" value={viewerSessionId} onChange={(e) => setViewerSessionId(e.target.value)} aria-label="Session id" style={{ minWidth: 280 }} />
          <button className="primary" onClick={() => openSessionViewer(viewerSessionId)} disabled={!token || !viewerSessionId}>Open</button>
        </div>
        {sessionRows.length > 0 && (
          <div className="tablewrap">
            <table className="data">
              <thead><tr><th>Session</th><th>Status</th><th>Attendance</th><th>Scheduled</th><th /></tr></thead>
              <tbody>
                {sessionRows.slice(0, 20).map((s) => (
                  <tr key={s.id}>
                    <td className="mono">{shortId(s.id)}</td>
                    <td><span className={`badge ${statusTone(s.status)}`}>{s.status}</span></td>
                    <td>{s.attendance_status ? String(s.attendance_status).replace(/_/g, ' ') : '—'}</td>
                    <td className="nowrap">{when(s.scheduled_start)}</td>
                    <td><button className="btn-sm" onClick={() => openSessionViewer(s.id)}>Open</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {viewerSession && (
          <div className="card-inset">
            <div className="card-head" style={{ marginBottom: 8 }}>
              <h3 style={{ margin: 0 }}>Session {shortId(viewerSession.id)}</h3>
              <span className={`badge ${statusTone(viewerSession.status)}`}>{viewerSession.status}</span>
            </div>
            <p className="hint">
              attendance {viewerSession.attendance_status ? String(viewerSession.attendance_status).replace(/_/g, ' ') : '—'} · booking {shortId(viewerSession.booking_id)} · {when(viewerSession.scheduled_start)}
            </p>
            {viewerReport ? (
              <>
                <h4>Teacher report {viewerReport.is_corrected ? '(corrected)' : ''}</h4>
                <div className="grid-2">
                  <div>
                    <p><b>Topics:</b> {(viewerReport.topics_covered || []).join(', ') || '—'}</p>
                    <p><b>Skills:</b> {(viewerReport.skills_practiced || []).join(', ') || '—'}</p>
                    <p><b>Next objectives:</b> {(viewerReport.next_objectives || []).join(', ') || '—'}</p>
                  </div>
                  <div>
                    <p><b>Observations:</b> {viewerReport.teacher_observations || '—'}</p>
                    <p><b>Homework:</b> {viewerReport.homework || '—'}</p>
                    <p><b>Revision:</b> {viewerReport.recommended_revision || '—'}</p>
                  </div>
                </div>
              </>
            ) : <p className="hint">No report submitted for this session.</p>}
          </div>
        )}
      </section>

      {/* --------------------------------------------------------------- ledger */}
      <section className="card" id="ledger">
        <div className="card-head">
          <h2>Ledger transactions</h2>
          <button className="btn-sm" onClick={loadLedger} disabled={!token}>Load transactions</button>
        </div>
        <p className="card-sub">Internal marketplace ledger: every transaction with its entries and posting state.</p>
        {ledgerRows.length === 0
          ? <div className="empty">No transaction loaded.</div>
          : (
            <div className="tablewrap">
              <table className="data">
                <thead><tr><th>Transaction</th><th>Type</th><th>Status</th><th>Created</th><th /></tr></thead>
                <tbody>
                  {ledgerRows.slice(0, 20).map((t) => (
                    <tr key={t.id}>
                      <td className="mono">{shortId(t.id)}</td>
                      <td>{t.transaction_type}</td>
                      <td><span className={`badge ${statusTone(t.status)}`}>{t.status}</span></td>
                      <td className="nowrap">{when(t.created_at)}</td>
                      <td><button className="btn-sm" onClick={() => viewLedgerTx(t.id)}>Detail</button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        {ledgerDetail && (
          <div className="card-inset">
            <div className="card-head" style={{ marginBottom: 8 }}>
              <h3 style={{ margin: 0 }}>Transaction {shortId(ledgerDetail.id)}</h3>
              <span className="badge info">{ledgerDetail.transaction_type} · {ledgerDetail.status}</span>
            </div>
            <ul className="list">
              {((ledgerDetail.entries || ledgerDetail.ledger_entries || []) as any[]).map((e) => (
                <li key={e.id}>
                  <span>{e.direction} {e.account_type || e.account || e.entry_type || 'entry'}</span>
                  <span className="small">{money(e.amount, e.currency)}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </section>

      {/* ---------------------------------------------------------------- users */}
      <section className="card" id="users">
        <div className="card-head">
          <h2>User management</h2>
          <span className="badge info">Reads audited</span>
        </div>
        <p className="card-sub">
          Search and inspect accounts. Suspension takes effect immediately for existing sessions; reactivation restores
          access without re-login. Only <code>full_name</code> is editable — roles and login identifiers are immutable by
          contract.
        </p>
        <div className="toolbar">
          <input placeholder="search name or email…" value={umQ} onChange={(e) => setUmQ(e.target.value)} aria-label="Search users" />
          <select value={umStatus} onChange={(e) => setUmStatus(e.target.value)} aria-label="Status">
            <option value="">Any status</option>
            {['PENDING', 'ACTIVE', 'SUSPENDED', 'DELETED'].map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
          <select value={umRole} onChange={(e) => setUmRole(e.target.value)} aria-label="Role">
            <option value="">Any role</option>
            {['TEACHER', 'PARENT', 'SUPPORT', 'OPS', 'ADMIN'].map((r) => <option key={r} value={r}>{r}</option>)}
          </select>
          <button className="primary" onClick={loadUsers} disabled={!token}>Search</button>
        </div>
        {umMeta && <p className="hint">{umMeta}</p>}
        {umRows.length === 0
          ? <div className="empty">No user in view.</div>
          : (
            <div className="tablewrap">
              <table className="data">
                <thead><tr><th>Name</th><th>Email</th><th>Roles</th><th>Status</th><th /></tr></thead>
                <tbody>
                  {umRows.map((u) => (
                    <tr key={u.id}>
                      <td>{u.full_name}</td>
                      <td className="mono">{u.email || '—'}</td>
                      <td>{(u.roles || []).join(', ')}</td>
                      <td><span className={`badge ${statusTone(u.status)}`}>{u.status}</span></td>
                      <td><button className="btn-sm" onClick={() => viewUser(u.id)}>Open</button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        <div className="field" style={{ marginTop: 12 }}>
          <label htmlFor="um-reason">Reason for the next status change (audited)</label>
          <input id="um-reason" value={umReason} onChange={(e) => setUmReason(e.target.value)} placeholder="Optional context saved with the action" />
        </div>
        {umResult && <p className="hint">{umResult}</p>}
        {umDetail && (
          <div className="card-inset">
            <div className="card-head" style={{ marginBottom: 8 }}>
              <h3 style={{ margin: 0 }}>{umDetail.full_name}</h3>
              <span className={`badge ${statusTone(umDetail.status)}`}>{umDetail.status}</span>
            </div>
            <dl className="kv" style={{ marginBottom: 12 }}>
              <div><dt>Email</dt><dd style={{ fontSize: 13 }}>{umDetail.email || '—'}</dd></div>
              <div><dt>Phone</dt><dd style={{ fontSize: 13 }}>{umDetail.phone_e164 || '—'}</dd></div>
              <div><dt>Roles</dt><dd>{(umDetail.roles || []).join(', ')}</dd></div>
              <div><dt>Joined</dt><dd style={{ fontSize: 13 }}>{when(umDetail.created_at)}</dd></div>
              <div><dt>Bookings</dt><dd>{umDetail.counts?.bookings_count ?? '—'}</dd></div>
              <div><dt>Sessions</dt><dd>{umDetail.counts?.sessions_count ?? '—'}</dd></div>
            </dl>
            {umDetail.teacher_profile && (
              <p className="hint">
                Teacher profile {shortId(umDetail.teacher_profile.id)} · verification {umDetail.teacher_profile.verification_status} · listing {umDetail.teacher_profile.listing_status}
              </p>
            )}
            <div className="row" style={{ marginTop: 12 }}>
              <input value={umName} onChange={(e) => setUmName(e.target.value)} placeholder="full name" aria-label="Full name" />
              <button onClick={() => renameUser(umDetail.id)} disabled={!umName.trim()}>Save name</button>
              <button onClick={() => userStatus('suspend', umDetail.id)} disabled={umDetail.status === 'SUSPENDED'}>Suspend</button>
              <button onClick={() => userStatus('reactivate', umDetail.id)} disabled={umDetail.status === 'ACTIVE'}>Reactivate</button>
              {!(umDetail.roles || []).includes('ADMIN') && (
                <button className="btn-danger" onClick={() => userStatus('delete', umDetail.id)}>Delete account</button>
              )}
            </div>
          </div>
        )}
      </section>

      {/* ----------------------------------------------------------------- jobs */}
      <section className="card" id="jobs">
        <div className="card-head">
          <h2>Background jobs &amp; scheduler</h2>
          <div className="row">
            <span className={`badge ${jobHeartbeat?.healthy === false ? 'danger' : 'success'}`}>
              {jobHeartbeat?.healthy === false ? 'Heartbeat needs attention' : 'Heartbeat OK'}
            </span>
            <button className="btn-sm" onClick={loadJobs} disabled={!token}>Refresh</button>
          </div>
        </div>
        <p className="card-sub">
          The scheduler (<code>manage.py run_scheduler</code>) runs the eight Planning §11 jobs on their own
          cadence. Every job is idempotent and single-runner (a Postgres advisory lock), so a manual run
          here is always safe — it just happens now instead of at the next tick.
        </p>

        {jobScheduler && !jobScheduler.enabled && (
          <div className="notice warning">
            <span>
              <b>No scheduler process is deployed.</b> Jobs only run when someone clicks Run — holds will not
              expire and payments will not reconcile on their own.
            </span>
          </div>
        )}
        {jobHeartbeat && jobHeartbeat.stale?.length > 0 && (
          <div className="notice danger">
            <span>
              <b>{jobHeartbeat.stale.length} job(s) overdue.</b>{' '}
              {jobHeartbeat.stale.map((j: any) => `${j.job_key} by ${Math.round(j.stale_for_seconds / 60)}m`).join(', ')}
              {' '}— the runner may be down.
            </span>
          </div>
        )}
        {jobHeartbeat && jobHeartbeat.paused?.length > 0 && (
          <div className="notice danger">
            <span>
              <b>{jobHeartbeat.paused.length} job(s) paused after repeated failures.</b>{' '}
              {jobHeartbeat.paused.map((j: any) => j.job_key).join(', ')} — fix the cause, then Reset.
            </span>
          </div>
        )}

        {jobRows.length === 0
          ? <div className="empty">Sign in and press Refresh to load the schedule.</div>
          : (
            <div className="tablewrap">
              <table className="data">
                <thead>
                  <tr>
                    <th>Job</th><th>Every</th><th>Enabled</th><th>Last run</th><th>Next run</th>
                    <th>Result</th><th>Failures</th><th />
                  </tr>
                </thead>
                <tbody>
                  {jobRows.map((j) => {
                    const paused = j.is_paused || j.is_paused_by_failures
                    return (
                      <tr key={j.job_key}>
                        <td>
                          <b>{j.display_name}</b>
                          <div className="small muted mono">{j.job_key}</div>
                        </td>
                        <td className="nowrap">
                          <input
                            aria-label={`Interval for ${j.job_key}`}
                            type="number"
                            min={60}
                            step={30}
                            defaultValue={j.interval_seconds}
                            onBlur={(e) => {
                              const next = Number(e.target.value)
                              if (next !== j.interval_seconds) setJobInterval(j.job_key, next)
                            }}
                            style={{ width: 90 }}
                            disabled={!token || jobBusy === j.job_key}
                          />
                          <span className="small muted">s</span>
                        </td>
                        <td>
                          <input
                            type="checkbox"
                            aria-label={`Enable ${j.job_key}`}
                            checked={!!j.is_enabled}
                            disabled={!token || jobBusy === j.job_key}
                            onChange={(e) => setJobEnabled(j.job_key, e.target.checked)}
                          />
                        </td>
                        <td className="nowrap small">{j.last_run_at ? when(j.last_run_at) : <span className="muted">never</span>}</td>
                        <td className="nowrap small">
                          {j.is_enabled && !paused
                            ? <span className={j.is_due ? 'badge warning' : ''}>{j.is_due ? 'due now' : when(j.next_run_at)}</span>
                            : <span className="muted">—</span>}
                        </td>
                        <td>
                          {j.last_status
                            ? <span className={`badge ${j.last_status === 'SUCCESS' ? 'success' : 'danger'}`}>{j.last_status}</span>
                            : <span className="badge muted">no runs</span>}
                          {j.last_error && <div className="small muted" style={{ maxWidth: 260 }}>{j.last_error}</div>}
                        </td>
                        <td>
                          {j.consecutive_failures > 0
                            ? <span className="badge danger">{j.consecutive_failures}/{j.failure_threshold}</span>
                            : <span className="muted">0</span>}
                          {paused && <div className="small" style={{ color: 'var(--danger-700)' }}>paused</div>}
                        </td>
                        <td className="nowrap">
                          <button className="btn-sm" onClick={() => runJob(j.job_key, j.job_key)}
                            disabled={!token || jobBusy === j.job_key}>
                            {jobBusy === j.job_key ? 'Working…' : 'Run now'}
                          </button>
                          {paused && (
                            <button className="btn-sm" style={{ marginLeft: 6 }}
                              onClick={() => resetJob(j.job_key)} disabled={!token || jobBusy === j.job_key}>
                              Reset
                            </button>
                          )}
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}

        <div className="row" style={{ marginTop: 12 }}>
          <button className="btn-sm" onClick={() => runJob('send-pending-notifications', 'notification dispatch')} disabled={!token}>Run notification worker</button>
          <span className="small muted">In-app delivery only (OPS-POL-009).</span>
        </div>
        {jobResult && <p className="hint" style={{ marginTop: 10 }}>{jobResult}</p>}
        {notifyResult && <p className="hint">{notifyResult}</p>}

        <hr className="divider" />
        <div className="card-head">
          <h3 style={{ margin: 0, fontSize: 16 }}>Recent runs</h3>
          <span className="badge plain">Append-only history</span>
        </div>
        {jobRuns.length === 0
          ? <div className="empty">No runs recorded yet.</div>
          : (
            <div className="tablewrap">
              <table className="data">
                <thead><tr><th>Job</th><th>Trigger</th><th>Status</th><th>Started</th><th>Took</th><th>Error</th></tr></thead>
                <tbody>
                  {jobRuns.slice(0, 25).map((r) => (
                    <tr key={r.id}>
                      <td className="mono small">{r.job_key}</td>
                      <td><span className={`badge ${r.trigger === 'SCHEDULED' ? 'info' : 'plain'}`}>{r.trigger}</span></td>
                      <td><span className={`badge ${r.status === 'SUCCESS' ? 'success' : r.status === 'FAILED' ? 'danger' : 'muted'}`}>{r.status}</span></td>
                      <td className="nowrap small">{when(r.started_at)}</td>
                      <td className="nowrap small">{r.duration_ms != null ? `${r.duration_ms}ms` : '—'}</td>
                      <td className="small muted" style={{ maxWidth: 320 }}>{r.error_message || '—'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

        <hr className="divider" />
        <h4>Activity</h4>
        {activity.length === 0
          ? <div className="empty">Nothing logged yet in this tab.</div>
          : <ul className="list">{activity.map((a, i) => <li key={i}><span className="small">{a}</span></li>)}</ul>}
      </section>
    </>
  )
}
