'use client'
import { useState } from 'react'
import { apiGet, apiPost, apiPatch } from '../../lib/api'

export default function AdminDashboardShell() {
  const [email, setEmail] = useState('admin-dev@example.com')
  const [password] = useState('StrongPassword123!')
  const [token, setToken] = useState('')
  const [log, setLog] = useState<string[]>([])
  const [reviews, setReviews] = useState<any[]>([])
  const [disputes, setDisputes] = useState<any[]>([])
  const [payouts, setPayouts] = useState<any[]>([])
  const [payoutTeacherId, setPayoutTeacherId] = useState('')
  const [payoutSessionIds, setPayoutSessionIds] = useState('')
  const [forceFail, setForceFail] = useState(false)
  const [payoutResult, setPayoutResult] = useState('')
  const [modReviews, setModReviews] = useState<any[]>([])
  const [modAction, setModAction] = useState('')
  const [modReason, setModReason] = useState('')
  const [modResult, setModResult] = useState('')
  const [pendingTeachers, setPendingTeachers] = useState<any[]>([])
  const [verifDetail, setVerifDetail] = useState<any | null>(null)
  const [verifNote, setVerifNote] = useState('')
  const [verifResult, setVerifResult] = useState('')
  const [refunds, setRefunds] = useState<any[]>([])
  const [refundDetail, setRefundDetail] = useState<any | null>(null)
  const [rApprove, setRApprove] = useState('')
  const [rTeacherAdj, setRTeacherAdj] = useState('')
  const [rPlatformAdj, setRPlatformAdj] = useState('')
  const [rReason, setRReason] = useState('')
  const [rReconcileResult, setRReconcileResult] = useState('SUCCEEDED')
  const [rReconcileRef, setRReconcileRef] = useState('')
  const [refundResult, setRefundResult] = useState('')
  const [adminDisputes, setAdminDisputes] = useState<any[]>([])
  const [dStatusFilter, setDStatusFilter] = useState('')
  // A-49 / A-50 (High-Fidelity UI Design v1.0) admin monitoring screens
  const [bmStatus, setBmStatus] = useState('')
  const [bmRows, setBmRows] = useState<any[]>([])
  const [bmMeta, setBmMeta] = useState('')
  const [pmProvider, setPmProvider] = useState('')
  const [pmStatus, setPmStatus] = useState('')
  const [pmRows, setPmRows] = useState<any[]>([])
  const [pmMeta, setPmMeta] = useState('')
  const [payDetail, setPayDetail] = useState<any | null>(null)
  const [payDetailFor, setPayDetailFor] = useState('')
  const [payDetailError, setPayDetailError] = useState('')
  const [notifyResult, setNotifyResult] = useState('')
  // R10M admin user management (list/detail/update) + R10 status ops.
  const [umQ, setUmQ] = useState('')
  const [umStatus, setUmStatus] = useState('')
  const [umRole, setUmRole] = useState('')
  const [umRows, setUmRows] = useState<any[]>([])
  const [umMeta, setUmMeta] = useState('')
  const [umDetail, setUmDetail] = useState<any | null>(null)
  const [umName, setUmName] = useState('')
  const [umReason, setUmReason] = useState('')
  const [umResult, setUmResult] = useState('')

  async function loadUsers() {
    const qs = new URLSearchParams()
    if (umQ.trim()) qs.set('q', umQ.trim())
    if (umStatus) qs.set('status', umStatus)
    if (umRole) qs.set('role', umRole)
    const s = qs.toString()
    try {
      const res: any = await apiGet(`/api/v1/admin/users${s ? `?${s}` : ''}`, token)
      setUmRows(res.data || [])
      const p = res.pagination || {}
      setUmMeta(`${res.data?.length || 0} shown · keyset pagination${p.has_more ? ' (has_more)' : ''} — reads audited`)
      addLog(`Users loaded: ${res.data?.length || 0} — access audited`)
    } catch (e: any) { setUmResult(`Load rejected: ${e.message}`); addLog(`Users load rejected: ${e.message}`) }
  }

  async function viewUser(uid: string) {
    try {
      const res: any = await apiGet(`/api/v1/admin/users/${uid}`, token)
      setUmDetail(res.data)
      setUmName(res.data.full_name || '')
    } catch (e: any) { setUmResult(`Detail rejected: ${e.message}`); addLog(`User detail rejected: ${e.message}`) }
  }

  // R10 user status ops (ADMIN only). Suspended users are rejected on every
  // authenticated request immediately (existing sessions included); login is
  // blocked until reactivation. Sessions are not revoked.
  async function userStatusAction(action: 'suspend' | 'reactivate', uid: string) {
    const body: any = umReason.trim() ? { reason: umReason.trim() } : {}
    try {
      const res: any = await apiPost(`/api/v1/admin/users/${uid}/${action}`, body, token)
      const d = res.data || {}
      setUmResult(`${action} → ${d.user?.status || 'unknown'}${d.changed ? '' : ' (no change)'}`)
      addLog(`User ${action}: ${uid.slice(0, 8)}… → ${d.user?.status}${d.changed ? '' : ' (no change)'} — access audited`)
      await loadUsers()
      await viewUser(uid)
    } catch (e: any) { setUmResult(`${action} rejected: ${e.message}`); addLog(`User ${action} rejected: ${e.message}`) }
  }

  // R10M: admin correction of full_name (the only mutable field — roles/email/
  // phone are immutable by contract; status changes go through the R10 ops).
  async function renameUser(uid: string) {
    if (umName.trim().length < 3) { setUmResult('full_name must be at least 3 characters'); return }
    try {
      await apiPatch(`/api/v1/admin/users/${uid}`, { full_name: umName.trim() }, token)
      setUmResult(`full_name updated → "${umName.trim()}"`)
      addLog(`User ${uid.slice(0, 8)}… renamed — USER_UPDATED audited`)
      await loadUsers()
      await viewUser(uid)
    } catch (e: any) { setUmResult(`Update rejected: ${e.message}`); addLog(`User update rejected: ${e.message}`) }
  }

  // R-AD: ADMIN account deletion (soft delete + erasure). ADMIN targets are
  // guarded server-side (no admin-kicks-admin); blocked while obligations exist.
  async function deleteUser(uid: string) {
    const reason = window.prompt('Deletion reason (optional). This ERASES the user identity (name, email, phone) and cannot be undone. Continue?')
    if (reason === null) return
    try {
      const res: any = await apiPost(`/api/v1/admin/users/${uid}/delete`, { reason: reason.trim() || undefined }, token, `del-${crypto.randomUUID()}`)
      const d = res.data || {}
      setUmResult(`delete → ${d.user?.status || 'unknown'}${d.changed ? ' (identity erased)' : ' (no change)'}`)
      addLog(`User ${uid.slice(0, 8)}… deleted — ACCOUNT_DELETED audited`)
      setUmDetail(null)
      await loadUsers()
    } catch (e: any) { setUmResult(`Delete rejected: ${e.message}`); addLog(`User delete rejected: ${e.message}`) }
  }
  const [jobResult, setJobResult] = useState('')
  const [dResolution, setDResolution] = useState('')
  const [dAction, setDAction] = useState('')
  const [dRefundAmount, setDRefundAmount] = useState('')
  const [dResolveTarget, setDResolveTarget] = useState('')
  const [dResolveResult, setDResolveResult] = useState('')
  const [dOutcome, setDOutcome] = useState('RESOLVED')
  const [dTargetUid, setDTargetUid] = useState('')
  // Frontend Flow Audit — admin: session/report viewer (dispute workflow) + ledger reads
  const [sessionRows, setSessionRows] = useState<any[]>([])
  const [viewerSessionId, setViewerSessionId] = useState('')
  const [viewerSession, setViewerSession] = useState<any | null>(null)
  const [viewerReport, setViewerReport] = useState<any | null>(null)
  const [ledgerRows, setLedgerRows] = useState<any[]>([])
  const [ledgerDetail, setLedgerDetail] = useState<any | null>(null)
  const addLog = (m: string) => setLog((l) => [m, ...l].slice(0, 12))
  async function loginOnly() { const res:any=await apiPost('/api/v1/auth/login',{identifier:email,password}); setToken(res.data.access_token); addLog('Admin logged in') }
  async function securityEvents() { const res:any=await apiGet('/api/v1/admin/security-events',token); addLog(`Security events ${res.data.count}`) }
  async function events() { const res:any=await apiGet('/api/v1/admin/events',token); addLog(`Event ledger ${res.data.length}`) }
  async function sessions() { const res:any=await apiGet('/api/v1/sessions',token); setSessionRows(res.data || []); addLog(`Operational sessions ${res.data.length}`) }
  async function openSessionViewer(id?: string) {
    const sid = id || viewerSessionId
    if (!sid) return
    setViewerSessionId(sid)
    try {
      const [s, r] = await Promise.all([
        apiGet(`/api/v1/sessions/${sid}`, token),
        apiGet(`/api/v1/sessions/${sid}/report`, token).catch(() => ({ data: null } as any)),
      ])
      setViewerSession((s as any).data)
      setViewerReport((r as any).data)
      addLog(`Session viewer: ${sid.slice(0,8)}… ${(s as any).data.status} (READ_SESSION audited)`)
    } catch (e: any) { addLog(`Session viewer rejected: ${e.message}`) }
  }
  async function loadLedger() {
    try {
      const res: any = await apiGet('/api/v1/admin/ledger/transactions', token)
      setLedgerRows(res.data || [])
      addLog(`Ledger transactions: ${(res.data || []).length}`)
    } catch (e: any) { addLog(`Ledger rejected: ${e.message}`) }
  }
  async function viewLedgerTx(id: string) {
    try {
      const res: any = await apiGet(`/api/v1/admin/ledger/transactions/${id}`, token)
      setLedgerDetail(res.data)
      addLog(`Ledger tx ${id.slice(0,8)}… ${res.data.status || ''}`)
    } catch (e: any) { addLog(`Ledger detail rejected: ${e.message}`) }
  }
  async function operationalReviews() {
    const res: any = await apiGet('/api/v1/reviews', token)
    setReviews(res.data || [])
    addLog(`Operational reviews ${res.data.length}`)
  }
  async function operationalDisputes() {
    const res: any = await apiGet('/api/v1/disputes', token)
    setDisputes(res.data || [])
    addLog(`Operational disputes ${res.data.length}`)
  }

  async function loadPayouts() {
    const res: any = await apiGet('/api/v1/admin/payouts', token)
    setPayouts(res.data || [])
    addLog(`Payouts (operational): ${res.data.length} — access audited`)
  }
  async function processPayout() {
    const ids = payoutSessionIds.split(',').map(s=>s.trim()).filter(Boolean)
    if (!payoutTeacherId || ids.length === 0) { addLog('Enter teacher_id and session_ids (comma-separated)'); return }
    try {
      const res: any = await apiPost('/api/v1/admin/payouts/process', { teacher_id: payoutTeacherId, session_ids: ids, force_mock_failure: forceFail }, token, `payout-${crypto.randomUUID()}`)
      setPayoutResult(`Payout ${res.data.payout.id} → ${res.data.result} (status ${res.data.payout.status}, ledger ${res.data.ledger.status})`)
      addLog(`Payout processed (mock): ${res.data.result}, total ${res.data.payout.amount} ${res.data.payout.currency}`)
      loadPayouts()
    } catch (e: any) { setPayoutResult(`Payout rejected: ${e.message}`); addLog(`Payout rejected: ${e.message}`) }
  }

  async function loadModReviews() {
    const res: any = await apiGet('/api/v1/admin/reviews', token)
    setModReviews(res.data || [])
    addLog(`Reviews (operational): ${res.data.length} — access audited`)
  }
  async function moderate(reviewId: string, action: string) {
    if (!modReason.trim()) { setModResult('Enter a reason before moderating'); return }
    try {
      const res: any = await apiPost(`/api/v1/admin/reviews/${reviewId}/moderate`, { action, reason: modReason.trim() }, token, `mod-${crypto.randomUUID()}`)
      setModResult(`Moderation ${action} applied → status ${res.data.review.status} (audited)`)
      addLog(`Moderated review ${reviewId}: ${action} → ${res.data.review.status}`)
      loadModReviews()
    } catch (e: any) { setModResult(`Moderation rejected: ${e.message}`); addLog(`Moderation rejected: ${e.message}`) }
  }

  async function loadPending() {
    const res: any = await apiGet('/api/v1/admin/teachers/pending-verification', token)
    setPendingTeachers(res.data.teachers || [])
    addLog(`Pending verifications: ${(res.data.teachers || []).length} teachers — access audited`)
  }
  async function loadVerifDetail(teacherId: string) {
    const res: any = await apiGet(`/api/v1/admin/teachers/${teacherId}/verifications`, token)
    setVerifDetail(res.data)
    addLog(`Verification detail loaded for ${res.data.teacher.public_name} — access audited`)
  }
  async function reviewVerif(action: string) {
    if (!verifDetail) return
    const v = (verifDetail.verifications || []).find((x: any) => x.status === 'SUBMITTED')
    if (!v) { setVerifResult('No SUBMITTED verification in this detail view'); return }
    const body: any = action === 'verify' ? { verification_id: v.id, reviewer_note: verifNote } : { verification_id: v.id, rejection_reason: verifNote }
    try {
      const res: any = await apiPost(`/api/v1/admin/teachers/${verifDetail.teacher.id}/${action}`, body, token)
      setVerifResult(`${action === 'verify' ? 'Approved' : 'Rejected'} → profile ${res.data.profile_verification_status}`)
      addLog(`Verification ${action}: ${v.id} (${v.verification_type}) — audited`)
      loadVerifDetail(verifDetail.teacher.id)
    } catch (e: any) { setVerifResult(`Review failed: ${e.message}`); addLog(`Review failed: ${e.message}`) }
  }

  async function loadRefunds() {
    const res: any = await apiGet('/api/v1/admin/refunds', token)
    setRefunds(res.data || [])
    addLog(`Refunds (operational): ${res.data.length}`)
  }
  async function loadRefundDetail(refundId: string) {
    const res: any = await apiGet(`/api/v1/admin/refunds/${refundId}`, token)
    setRefundDetail(res.data)
    addLog(`Refund detail loaded ${refundId} — access audited`)
  }
  async function refundAction(action: string) {
    if (!refundDetail) return
    const id = refundDetail.refund_id
    const body: any = {}
    try {
      if (action === 'approve') {
        const approved = rApprove || refundDetail.requested_amount
        if (!rTeacherAdj || !rPlatformAdj) { setRefundResult('Enter teacher + platform allocation (must sum to approved amount)'); return }
        body.approved_amount = approved
        body.teacher_adjustment_amount = rTeacherAdj
        body.platform_adjustment_amount = rPlatformAdj
        if (rReason.trim()) body.reason_code = rReason.trim()
      } else if (action === 'reject' || action === 'cancel') {
        if (!rReason.trim()) { setRefundResult('Enter a reason before rejecting/cancelling'); return }
        body.reason = rReason.trim()
      } else if (action === 'reconcile') {
        if (!rReconcileRef.trim()) { setRefundResult('Enter a reconciliation reference'); return }
        body.result = rReconcileResult
        body.reconciliation_source = 'MANUAL_RECONCILIATION'
        body.reconciliation_reference = rReconcileRef.trim()
        body.reconciled_at = new Date().toISOString()
        body.reason = rReason.trim() || 'Manual reconciliation recorded.'
      } else if (action === 'mock_succeed' || action === 'mock_fail') {
        body.provider_event_id = `rfevt-${crypto.randomUUID()}`
      }
      const res: any = await apiPost(`/api/v1/admin/refunds/${id}/${action === 'mock_succeed' ? 'mock/succeed' : action === 'mock_fail' ? 'mock/fail' : action}`, body, token, `ref-${crypto.randomUUID()}`)
      setRefundResult(`${action} → refund ${res.data.refund?.status || res.data.refund_status}, payment ${res.data.payment_status || res.data.refund?.payment_status}`)
      addLog(`Refund ${action}: ${id} → ${res.data.refund?.status || res.data.refund_status}`)
      loadRefundDetail(id)
      loadRefunds()
    } catch (e: any) { setRefundResult(`${action} rejected: ${e.message}`); addLog(`Refund ${action} rejected: ${e.message}`) }
  }

  const DISPUTE_ACTIONS = ['NO_ACTION', 'WARNING', 'FULL_REFUND', 'PARTIAL_REFUND', 'PAYOUT_BLOCKED', 'PAYOUT_RELEASED', 'TEACHER_NO_SHOW_CONFIRMED', 'STUDENT_NO_SHOW_CONFIRMED', 'REPORT_CORRECTION_REQUIRED', 'ACCOUNT_SUSPENSION_RECOMMENDED', 'ACCOUNT_SUSPENDED']
  async function loadAdminDisputes() {
    const qs = dStatusFilter ? `?status=${encodeURIComponent(dStatusFilter)}` : ''
    const res: any = await apiGet(`/api/v1/admin/disputes${qs}`, token)
    setAdminDisputes(res.data || [])
    addLog(`Admin disputes ${res.data.length} — access audited`)
  }
  async function resolveDispute() {
    const target = dResolveTarget || (adminDisputes.find((d: any) => d.status === 'OPEN' || d.status === 'UNDER_REVIEW') || {}).id
    if (!target) { setDResolveResult('Select an OPEN/UNDER_REVIEW dispute to resolve'); return }
    if (!dResolution.trim()) { setDResolveResult('Enter a resolution (required, min 3 chars)'); return }
    if (!dAction) { setDResolveResult('Select a resolution action'); return }
    const body: any = { resolution: dResolution.trim(), action: dAction }
    if (dOutcome === 'REJECTED') {
      if (dAction && dAction !== 'NO_ACTION') { setDResolveResult('REJECTED outcome requires action NO_ACTION (no consequences)'); return }
      body.action = 'NO_ACTION'
      body.outcome = 'REJECTED'
    }
    if (dAction === 'FULL_REFUND' || dAction === 'PARTIAL_REFUND') {
      if (!dRefundAmount.trim()) { setDResolveResult('Enter the refund_amount for refund actions'); return }
      body.refund_amount = dRefundAmount.trim()
    }
    if (dAction === 'ACCOUNT_SUSPENDED' || dAction === 'ACCOUNT_SUSPENSION_RECOMMENDED') {
      if (dTargetUid.trim()) body.target_user_id = dTargetUid.trim()
    }
    try {
      const res: any = await apiPost(`/api/v1/admin/disputes/${target}/resolve`, body, token, `dispute-${crypto.randomUUID()}`)
      const r = res.data.refund
      setDResolveResult(`Resolved (${dOutcome === 'REJECTED' ? 'REJECTED' : dAction}) → ${dOutcome === 'REJECTED' ? 'REJECTED' : 'RESOLVED'}${r ? ` · refund ${r.refund_id} ${r.status} — next: approve it with allocation in the Refunds section (two-step, P1)` : ''}`)
      addLog(`Dispute ${target} resolved: ${dOutcome === 'REJECTED' ? 'REJECTED' : dAction}${r ? ` → refund ${r.refund_id}` : ''}`)
      loadAdminDisputes()
    } catch (e: any) { setDResolveResult(`Resolve rejected: ${e.message}`); addLog(`Dispute resolve rejected: ${e.message}`) }
  }

  // R2 dispute completion (plan P5): OPEN -> UNDER_REVIEW (self-assignment).
  async function reviewDispute(did: string) {
    try {
      await apiPost(`/api/v1/admin/disputes/${did}/review`, {}, token, `dispute-review-${crypto.randomUUID()}`)
      addLog(`Dispute ${did} → UNDER_REVIEW (assigned to you)`)
      loadAdminDisputes()
    } catch (e: any) { setDResolveResult(`Review rejected: ${e.message}`); addLog(`Dispute review rejected: ${e.message}`) }
  }

  // A-49 Booking Monitoring: filterable table (status), booking/payment/session/
  // dispute columns + status badges. Sensitive drilldown (payment detail) is audited.
  async function loadBookingMonitoring() {
    const qs = bmStatus ? `?status=${encodeURIComponent(bmStatus)}` : ''
    try {
      const res: any = await apiGet(`/api/v1/admin/bookings${qs}`, token)
      setBmRows(res.data || [])
      const p = res.pagination || {}
      setBmMeta(`${res.data?.length || 0} shown · keyset pagination${p.has_more ? ' (has_more)' : ''} — access audited`)
      addLog(`Booking monitoring loaded (${res.data?.length || 0}) — access audited`)
    } catch (e: any) { setBmMeta(`load failed: ${e.message}`); addLog(`Booking monitoring failed: ${e.message}`) }
  }
  // R4 — OPS/ADMIN operational cancel (override with reason).
  async function cancelBookingA(id: string) {
    const reason = window.prompt('Cancellation reason (min 3 characters):', 'Operational cancellation')
    if (!reason || reason.trim().length < 3) return
    try {
      await apiPost(`/api/v1/bookings/${id}/cancel`, { reason: reason.trim() }, token, `cancel-${crypto.randomUUID()}`)
      addLog(`Booking ${id.slice(0, 8)}… cancelled (OPS override)`)
      await loadBookingMonitoring()
    } catch (e: any) { addLog(`Cancel rejected: ${e.message}`) }
  }
  // R5 — OPS/ADMIN operational reschedule (cancel + linked new booking).
  async function rescheduleBookingA(id: string) {
    const slot = window.prompt('New slot id (same teacher, future AVAILABLE slot):')
    if (!slot || !slot.trim()) return
    const reason = window.prompt('Reschedule reason (min 3 characters):', 'Operational reschedule')
    if (!reason || reason.trim().length < 3) return
    try {
      const res: any = await apiPost(`/api/v1/bookings/${id}/reschedule`,
        { new_availability_slot_id: slot.trim(), reason: reason.trim() }, token, `resch-${crypto.randomUUID()}`)
      addLog(`Booking ${id.slice(0, 8)}… rescheduled → ${res.data.booking.id.slice(0, 8)}… (OPS override)`)
      await loadBookingMonitoring()
    } catch (e: any) { addLog(`Reschedule rejected: ${e.message}`) }
  }
  // A-50 Payment Monitoring: payments table + provider/status filters +
  // refund/reconciliation indicators. Raw provider payload hidden by default.
  async function loadPaymentMonitoring() {
    const parts: string[] = []
    if (pmProvider) parts.push(`provider=${encodeURIComponent(pmProvider)}`)
    if (pmStatus) parts.push(`status=${encodeURIComponent(pmStatus)}`)
    const qs = parts.length ? `?${parts.join('&')}` : ''
    try {
      const res: any = await apiGet(`/api/v1/admin/payments${qs}`, token)
      setPmRows(res.data || [])
      setPmMeta(`${res.data?.length || 0} shown (cap 100) — access audited`)
      addLog(`Payment monitoring loaded (${res.data?.length || 0}) — access audited`)
    } catch (e: any) { setPmMeta(`load failed: ${e.message}`); addLog(`Payment monitoring failed: ${e.message}`) }
  }
  // Sensitive redacted drilldown for both monitoring screens (GET /admin/payments/:id,
  // OPS/ADMIN, audited; raw provider payload is never returned).
  async function openPaymentDetail(paymentId: string, label: string) {
    setPayDetail(null); setPayDetailError('')
    try {
      const res: any = await apiGet(`/api/v1/admin/payments/${paymentId}`, token)
      setPayDetail(res.data)
      setPayDetailFor(label || paymentId)
      addLog(`Payment detail opened (${label || paymentId.slice(0, 8)}) — access audited, payload redacted`)
    } catch (e: any) { setPayDetailError(e.message); addLog(`Payment detail failed: ${e.message}`) }
  }
  const badgeFor = (s: string | null | undefined) => {
    if (!s) return <span className="muted">—</span>
    const ok = ['CONFIRMED', 'BOOKED', 'COMPLETED', 'RESOLVED', 'SUCCEEDED', 'VISIBLE', 'PRESENT', 'DELIVERED', 'READ'].includes(s)
    const bad = ['FAILED', 'CANCELLED', 'EXPIRED', 'REJECTED', 'REFUND_PENDING', 'NO_SHOW_STUDENT', 'NO_SHOW_TEACHER', 'FLAGGED', 'HIDDEN'].includes(s)
    return <span className={`badge ${ok ? 'success' : bad ? 'danger' : 'info'}`}>{s}</span>
  }

  // R15 notification dispatch worker trigger (Architecture 20.4, OPS/ADMIN,
  // manual in DEV — no separate internal service identity). Drains PENDING
  // in-app notifications to DELIVERED; disabled channels -> FAILED; future
  // scheduled_for is kept. Idempotent and audited.
  async function triggerNotificationWorker() {
    try {
      const res: any = await apiPost('/api/v1/internal/notifications/send-pending', {}, token)
      const d = res.data || {}
      setNotifyResult(`Delivered ${d.delivered ?? 0} · failed ${d.failed ?? 0} · kept (scheduled) ${d.skipped_scheduled ?? 0}`)
      addLog(`Notification worker: delivered ${d.delivered ?? 0}, failed ${d.failed ?? 0}, scheduled ${d.skipped_scheduled ?? 0} — access audited`)
    } catch (e: any) { setNotifyResult(`Worker rejected: ${e.message}`); addLog(`Notification worker rejected: ${e.message}`) }
  }

  // R15 job 1 (Planning §11): hold expiry — expire stale HELD bookings past
  // their hold_expires_at and release their slots. Manual DEV trigger (no
  // scheduler; recurring execution is R21 infra). Idempotent, audited.
  async function runHoldExpiryJob() {
    try {
      const res: any = await apiPost('/api/v1/internal/jobs/expire-held-bookings', {}, token)
      const d = res.data || {}
      setJobResult(`Hold expiry: ${d.expired ?? 0} booking(s) expired, slot(s) released${(d.ids || []).length ? ` (${d.ids.length} id(s))` : ''}`)
      addLog(`Hold-expiry job: expired ${d.expired ?? 0} — access audited`)
    } catch (e: any) { setJobResult(`Hold-expiry job rejected: ${e.message}`); addLog(`Hold-expiry job rejected: ${e.message}`) }
  }
  async function runPaymentTimeoutJob() {
    try {
      const res: any = await apiPost('/api/v1/internal/jobs/payment-timeout', {}, token)
      const d = res.data || {}
      setJobResult(`Payment timeout: ${d.expired_bookings ?? 0} booking(s) expired, ${d.failures_reconciled ?? 0} payment(s) reconciled to FAILED (provider proof), ${d.stale_open_payments ?? 0} stale pending payment(s) detected${(d.reconciliation_required || []).length ? `, ${d.reconciliation_required.length} reconciliation-required` : ''}`)
      addLog(`Payment-timeout job: expired ${d.expired_bookings ?? 0}, stale ${d.stale_open_payments ?? 0}, recon-required ${(d.reconciliation_required || []).length} — access audited`)
    } catch (e: any) { setJobResult(`Payment-timeout job rejected: ${e.message}`); addLog(`Payment-timeout job rejected: ${e.message}`) }
  }
  async function runTrustMetricsJob() {
    try {
      const res: any = await apiPost('/api/v1/internal/jobs/recalc-trust-metrics', {}, token)
      const d = res.data || {}
      setJobResult(`Trust metrics: ${d.teachers_updated ?? 0} teacher profile(s) recalculated (sessions/reviews/bookings/disputes) — derived-table write guard satisfied`)
      addLog(`Trust-metrics job: ${d.teachers_updated ?? 0} teacher(s) recalculated — access audited`)
    } catch (e: any) { setJobResult(`Trust-metrics job rejected: ${e.message}`); addLog(`Trust-metrics job rejected: ${e.message}`) }
  }
  async function runPayoutEligibilityJob() {
    try {
      const res: any = await apiPost('/api/v1/internal/jobs/payout-eligibility', {}, token)
      const d = res.data || {}
      setJobResult(`Payout eligibility: ${d.payouts_created ?? 0} ELIGIBLE draft payout(s) created covering ${d.sessions_identified ?? 0} session(s)${Object.keys(d.skipped || {}).length ? `, ${JSON.stringify(d.skipped)} skipped` : ''}`)
      addLog(`Payout-eligibility job: ${d.payouts_created ?? 0} draft(s) / ${d.sessions_identified ?? 0} session(s) — access audited`)
    } catch (e: any) { setJobResult(`Payout-eligibility job rejected: ${e.message}`); addLog(`Payout-eligibility job rejected: ${e.message}`) }
  }
  async function runProviderReconciliationJob() {
    try {
      const res: any = await apiPost('/api/v1/internal/jobs/provider-reconciliation', {}, token)
      const d = res.data || {}
      const pp = (d.payment || {}) as any; const rr = (d.refund || {}) as any; const yy = (d.payout || {}) as any
      setJobResult(`Provider reconciliation: ${d.total_mismatches ?? 0} mismatch(es) — payment ${pp.mismatches?.length ?? 0}/${pp.checked ?? 0} checked, refund ${rr.mismatches?.length ?? 0}/${rr.checked ?? 0}, payout ${yy.mismatches?.length ?? 0}/${yy.checked ?? 0} (verification only — corrections stay manual)` + (d.total_mismatches ? `: ${JSON.stringify((pp.mismatches || []).concat(rr.mismatches || [], yy.mismatches || []).slice(0, 5))}` : ''))
      addLog(`Provider-reconciliation job: ${d.total_mismatches ?? 0} mismatch(es) — access audited`)
    } catch (e: any) { setJobResult(`Provider-reconciliation job rejected: ${e.message}`); addLog(`Provider-reconciliation job rejected: ${e.message}`) }
  }
  async function runCleanupJob() {
    try {
      const res: any = await apiPost('/api/v1/internal/jobs/cleanup', {}, token)
      const d = res.data || {}
      setJobResult(`Cleanup: ${d.idempotency_keys_expired ?? 0} expired idempotency key(s) deleted (${d.stuck_processing_reclaimed ?? 0} stuck PROCESSING reclaimed), ${d.auth_sessions_expired ?? 0} expired auth session(s) deleted — audit/ledger history preserved`)
      addLog(`Cleanup job: ${d.idempotency_keys_expired ?? 0} key(s) / ${d.auth_sessions_expired ?? 0} session(s) expired — access audited`)
    } catch (e: any) { setJobResult(`Cleanup job rejected: ${e.message}`); addLog(`Cleanup job rejected: ${e.message}`) }
  }
  async function runSlotGenerationJob() {
    try {
      const res: any = await apiPost('/api/v1/internal/jobs/generate-slots', {}, token)
      const d = res.data || {}
      setJobResult(`Slot generation: ${d.slots_generated ?? 0} new slot(s) generated across ${d.rules_processed ?? 0} active rule(s)${(d.skipped_overlaps || []).length ? `, ${d.skipped_overlaps.length} overlap candidate(s) skipped` : ''} — existing slots never altered`)
      addLog(`Slot-generation job: ${d.slots_generated ?? 0} slot(s) / ${d.rules_processed ?? 0} rule(s) — access audited`)
    } catch (e: any) { setJobResult(`Slot-generation job rejected: ${e.message}`); addLog(`Slot-generation job rejected: ${e.message}`) }
  }

  return <>
    <section className="card"><span className="badge warning">Admin / OPS shell</span><h1>Admin Dashboard</h1><p className="muted">Admin users are seeded/created outside public registration. Sensitive access is logged.</p></section>
    <section className="grid"><div className="card"><h2>Login</h2><input value={email} onChange={e=>setEmail(e.target.value)} style={{width:'100%',padding:8}}/><br/><br/><button className="primary" onClick={loginOnly}>Login existing admin</button></div><div className="card"><h2>Audit</h2><button className="primary" onClick={securityEvents} disabled={!token}>Read security events</button> <button onClick={events} disabled={!token}>Event ledger</button> <button onClick={sessions} disabled={!token}>Sessions</button><p className="muted">This access will be logged.</p></div></section>
    <section className="card"><span className="badge warning">VS4 — Operational review &amp; dispute</span><h2>VS4 · Operational Views</h2>
      <button className="primary" onClick={operationalReviews} disabled={!token}>Review list</button>
      <button onClick={operationalDisputes} disabled={!token}>Dispute list</button>
      <ul>{reviews.map(r=><li key={r.id}>★{r.rating} {r.teacher_public_name || ''} / {r.student_display_name || ''} — {r.status} verified={r.is_verified}</li>)}</ul>
      <ul>{disputes.map(d=><li key={d.id}>{d.category} · {d.status} · p{d.priority} — {d.student_display_name || ''}</li>)}</ul>
      <p className="muted">These reads are audited (ADMIN_ACTION + security events).</p>
    </section>
    <section className="card"><span className="badge warning">VS5 — Payouts (DEV mock)</span><h2>Payouts (operational)</h2>
      <button className="primary" onClick={loadPayouts} disabled={!token}>Load payouts</button>
      <ul>{payouts.map(p=><li key={p.id}>{p.teacher_public_name} · {p.status} · {p.amount} {p.currency} · items {p.item_count} · ref {p.provider_reference || '—'}</li>)}</ul>
      <h3>Process payout (mock/manual-ops)</h3>
      <input placeholder="teacher_id" value={payoutTeacherId} onChange={e=>setPayoutTeacherId(e.target.value)} style={{width:'100%',padding:8}}/>
      <input placeholder="session_ids (comma-separated)" value={payoutSessionIds} onChange={e=>setPayoutSessionIds(e.target.value)} style={{width:'100%',padding:8,marginTop:8}}/>
      <label style={{marginTop:8}}><input type="checkbox" checked={forceFail} onChange={e=>setForceFail(e.target.checked)}/> force mock failure</label>
      <br/><br/>
      <button onClick={processPayout} disabled={!token}>Process payout (mock)</button>
      {payoutResult && <p className="muted">{payoutResult}</p>}
      <p className="muted">No real payout provider, no real money. Idempotency-Key sent automatically; reads are audited.</p>
    </section>
    <section className="card"><span className="badge warning">VS6 — Review Moderation</span><h2>Review Moderation (operational)</h2>
      <button className="primary" onClick={loadModReviews} disabled={!token}>Load reviews</button>
      <ul>{modReviews.map(r => {
        const actions = r.status === 'VISIBLE' ? ['FLAG', 'REMOVE'] : r.status === 'FLAGGED' ? ['HIDE', 'RESTORE', 'REMOVE'] : r.status === 'HIDDEN' ? ['RESTORE', 'REMOVE'] : []
        return <li key={r.id}>
          ★{r.rating} {r.teacher_public_name || ''} / {r.student_display_name || ''} — <b>{r.status}</b> (verified={r.is_verified})<br/>
          <span className="muted">"{r.comment || ''}"</span>
          {actions.length > 0 && <>
            <select value={modAction && modAction.startsWith(r.id) ? modAction.split('|')[1] : ''} onChange={(e)=>setModAction(`${r.id}|${e.target.value}`)} style={{padding:4}}>
              <option value="">action…</option>
              {actions.map(a=><option key={a} value={a}>{a}</option>)}
            </select>
            <button onClick={()=>moderate(r.id, modAction.split('|')[1])} disabled={!modAction || !modAction.startsWith(r.id + '|') || modAction.split('|')[1]===''}>Moderate</button>
          </>}
        </li>
      })}</ul>
      <input placeholder="moderation reason (required)" value={modReason} onChange={e=>setModReason(e.target.value)} style={{width:'100%',padding:8}}/>
      {modResult && <p className="muted">{modResult}</p>}
      <p className="muted">REMOVE is ADMIN-only. Moderation is audited (ADMIN_ACTION + security events). Reviews are never physically deleted; public visibility follows the VISIBLE+verified filter.</p>
    </section>
    <section className="card"><span className="badge warning">VS7 — Verification Queue</span><h2>Teacher Verification (operational)</h2>
      <button className="primary" onClick={loadPending} disabled={!token}>Load pending</button>
      <ul>{pendingTeachers.map(t => <li key={t.id}>{t.public_name} · profile {t.verification_status} — {t.pending.map((p: any) => p.verification_type).join(', ')} — <a href="#" onClick={(e) => { e.preventDefault(); loadVerifDetail(t.id) }}>review</a></li>)}</ul>
      {verifDetail && <div>
        <h3>{verifDetail.teacher.public_name} — {verifDetail.teacher.verification_status}</h3>
        <ul>{(verifDetail.verifications || []).map((v: any) => <li key={v.id}>{v.verification_type} · <b>{v.status}</b> · submitted {String(v.submitted_at).slice(0,10)}
          {(v.documents || []).map((d: any) => <span key={d.id}> [doc: {d.document_type} ({d.status})]</span>)}
          {v.metadata && Object.keys(v.metadata).length > 0 ? ` · ${JSON.stringify(v.metadata)}` : ''}
          {v.reviewer_note ? ` · note: ${v.reviewer_note}` : ''}
          {v.rejection_reason ? ` · rejected: ${v.rejection_reason}` : ''}</li>)}</ul>
        <input placeholder="reviewer note (verify) / rejection reason (reject)" value={verifNote} onChange={e=>setVerifNote(e.target.value)} style={{width:'100%',padding:8}}/>
        <br/><br/>
        <button onClick={()=>reviewVerif('verify')}>Approve</button> <button onClick={()=>reviewVerif('reject')}>Reject</button>
        {verifResult && <p className="muted">{verifResult}</p>}
      </div>}
      <p className="muted">Documents are metadata-only in DEV (no real storage). All actions are logged (ADMIN_ACTION + security events).</p>
    </section>
    <section className="card"><span className="badge warning">VS8 — Refund Operations (DEV mock)</span><h2>Refunds (operational)</h2>
      <button className="primary" onClick={loadRefunds} disabled={!token}>Load refunds</button>
      <ul>{refunds.map(r => (
        <li key={r.refund_id}>{r.status} · {r.refund_type} · {r.requested_amount}{r.approved_amount ? ` → ${r.approved_amount}` : ''} {r.currency} — <a href="#" onClick={(e) => { e.preventDefault(); loadRefundDetail(r.refund_id) }}>detail</a></li>
      ))}</ul>
      {refundDetail && <div>
        <h3>Refund {refundDetail.status} (payment {refundDetail.payment_status})</h3>
        <p className="muted">requested {refundDetail.requested_amount} {refundDetail.currency} · type {refundDetail.refund_type} · reason: {refundDetail.reason}{refundDetail.reason_code ? ` (${refundDetail.reason_code})` : ''}</p>
        {refundDetail.approved_amount && <p>
          Allocation: approved <b>{refundDetail.approved_amount}</b> = teacher <b>{refundDetail.teacher_adjustment_amount}</b> + platform <b>{refundDetail.platform_adjustment_amount}</b>
          {' '}(total equals approved amount)
        </p>}
        {refundDetail.timeline && <p className="muted">timeline: created {String(refundDetail.timeline.created_at).slice(0,16)}{refundDetail.timeline.approved_at ? ` · approved ${String(refundDetail.timeline.approved_at).slice(11,16)}` : ''}{refundDetail.timeline.provider_submitted_at ? ` · submitted ${String(refundDetail.timeline.provider_submitted_at).slice(11,16)}` : ''}{refundDetail.timeline.completed_at ? ` · completed ${String(refundDetail.timeline.completed_at).slice(11,16)}` : ''}{refundDetail.timeline.failed_at ? ` · failed ${String(refundDetail.timeline.failed_at).slice(11,16)}` : ''}</p>}
        {refundDetail.reconciliation && <p>Reconciliation: {refundDetail.reconciliation.source} / {refundDetail.reconciliation.reference} @ {String(refundDetail.reconciliation.reconciled_at).slice(0,16)}</p>}
        <p className="muted">provider events: {(refundDetail.provider_event_summary || []).map((e: any) => `${e.event_type}(${e.status})`).join(', ') || 'none'}</p>
        {refundDetail.status === 'REQUESTED' && <div>
          <input placeholder="approved_amount (default requested)" value={rApprove} onChange={e=>setRApprove(e.target.value)} style={{width:180,padding:8}}/>
          <input placeholder="teacher adjustment" value={rTeacherAdj} onChange={e=>setRTeacherAdj(e.target.value)} style={{width:140,padding:8}}/>
          <input placeholder="platform adjustment" value={rPlatformAdj} onChange={e=>setRPlatformAdj(e.target.value)} style={{width:140,padding:8}}/>
          <input placeholder="reason_code (optional)" value={rReason} onChange={e=>setRReason(e.target.value)} style={{width:180,padding:8}}/>
          <br/><br/>
          <button onClick={()=>refundAction('approve')}>Approve (allocation required)</button>
          <button onClick={()=>refundAction('reject')}>Reject</button>
          <button onClick={()=>refundAction('cancel')}>Cancel</button>
        </div>}
        {refundDetail.status === 'PROVIDER_PENDING' && <div>
          <label><input type="checkbox" defaultChecked={false}/> DEV mock provider result: </label>
          <button onClick={()=>refundAction('mock_succeed')}>Mock success</button>
          <button onClick={()=>refundAction('mock_fail')}>Mock failure</button>
          <span className="muted"> or reconcile manually: </span>
          <select value={rReconcileResult} onChange={e=>setRReconcileResult(e.target.value)} style={{padding:4}}>
            <option value="SUCCEEDED">SUCCEEDED</option>
            <option value="FAILED">FAILED</option>
          </select>
          <input placeholder="reconciliation reference (e.g. BANK-REF-123)" value={rReconcileRef} onChange={e=>setRReconcileRef(e.target.value)} style={{width:240,padding:8}}/>
          <input placeholder="reason" value={rReason} onChange={e=>setRReason(e.target.value)} style={{width:180,padding:8}}/>
          <button onClick={()=>refundAction('reconcile')}>Reconcile</button>
          <br/><br/>
          <button onClick={()=>refundAction('cancel')}>Cancel (pre-success)</button>
        </div>}
        {(refundDetail.status === 'SUCCEEDED' || refundDetail.status === 'FAILED' || refundDetail.status === 'REJECTED' || refundDetail.status === 'CANCELLED') && <p className="muted">Terminal state — no further transitions.</p>}
        {refundResult && <p className="muted">{refundResult}</p>}
      </div>}
      <p className="muted">DEV mock only: no real refund provider, no real money. Allocation is actor-supplied (no automatic formula). All actions are audited (ADMIN_ACTION + security events); REFUND_ISSUED is never emitted.</p>
    </section>
    <section className="card"><span className="badge warning">VS9 — Dispute Resolution (CORE)</span><h2>Disputes (operational)</h2>
      <select value={dStatusFilter} onChange={e=>setDStatusFilter(e.target.value)} style={{padding:4}}>
        <option value="">all statuses</option>
        {['OPEN', 'UNDER_REVIEW', 'RESOLVED', 'REJECTED', 'CANCELLED'].map(s=><option key={s} value={s}>{s}</option>)}
      </select>
      <button className="primary" onClick={loadAdminDisputes} disabled={!token}>Load admin disputes</button>
      <ul>{adminDisputes.map(d => (
        <li key={d.id}>{d.category} · <b>{d.status}</b> · p{d.priority} — {d.teacher_public_name || ''} / {d.student_display_name || ''} — {(d.description || '').slice(0, 80)}
          {(d.status === 'OPEN' || d.status === 'UNDER_REVIEW') && <label style={{marginLeft:8}}><input type="radio" name="dresolve" checked={dResolveTarget === d.id} onChange={() => setDResolveTarget(d.id)}/> resolve</label>}
          {d.status === 'OPEN' && <button style={{marginLeft:6,padding:'2px 8px'}} onClick={() => reviewDispute(d.id)}>review → UNDER_REVIEW</button>}
          {d.resolution ? <div className="muted">resolution ({d.assigned_admin_user_id ? 'audited' : ''}): {d.resolution}{(d.linked_refunds || []).map((r: any) => ` · refund ${r.refund_id} ${r.status}`)}</div> : null}
        </li>
      ))}</ul>
      <h3>Resolve (RESOLVED / REJECTED paths)</h3>
      <input placeholder="resolution text (required)" value={dResolution} onChange={e=>setDResolution(e.target.value)} style={{width:'100%',padding:8}}/>
      <select value={dOutcome} onChange={e=>setDOutcome(e.target.value)} style={{padding:8}}>
        <option value="RESOLVED">outcome: RESOLVED</option>
        <option value="REJECTED">outcome: REJECTED (claim invalid — action NO_ACTION)</option>
      </select>
      <select value={dAction} onChange={e=>setDAction(e.target.value)} style={{padding:8}}>
        <option value="">action…</option>
        {DISPUTE_ACTIONS.map(a=><option key={a} value={a}>{a}</option>)}
      </select>
      {(dAction === 'FULL_REFUND' || dAction === 'PARTIAL_REFUND') && <input placeholder="refund_amount (FULL = payment amount; PARTIAL < payment amount)" value={dRefundAmount} onChange={e=>setDRefundAmount(e.target.value)} style={{width:320,padding:8}}/>}
      {(dAction === 'ACCOUNT_SUSPENDED' || dAction === 'ACCOUNT_SUSPENSION_RECOMMENDED') && <input placeholder="target_user_id (optional — defaults to the non-opener party)" value={dTargetUid} onChange={e=>setDTargetUid(e.target.value)} style={{width:360,padding:8}}/>}
      <br/><br/>
      <button onClick={resolveDispute} disabled={!token}>Resolve dispute</button>
      {dResolveResult && <p className="muted">{dResolveResult}</p>}
      <p className="muted">OPS/ADMIN only (SAFETY disputes and full refund after a completed session require ADMIN; ACCOUNT_SUSPENDED is ADMIN-only). Refund actions are two-step: this creates the refund REQUESTED; approval with allocation happens in the Refunds section above. R2 completion: review assigns the dispute to you (UNDER_REVIEW); REJECTED stores the reason with no consequences; account actions recommend (record-only) or suspend (R10 primitive, target defaults to the non-opener party). Opener-side CANCEL lives on the parent/teacher dashboards (opener or ADMIN, never SAFETY). All actions audited (ADMIN_ACTION + DISPUTE_RESOLVED); list reads audited.</p>
    </section>
    <section className="card"><span className="badge warning">A-49 — Booking Monitoring</span><h2>Booking Monitoring</h2>
      <p className="muted">Filterable monitoring table (booking / payment / session / dispute). The dispute column shows the ACTIVE dispute only (OPEN / UNDER_REVIEW).</p>
      <select value={bmStatus} onChange={e=>setBmStatus(e.target.value)} style={{padding:4}}>
        <option value="">all statuses</option>
        {['HELD', 'PAYMENT_PENDING', 'BOOKED', 'COMPLETED', 'CANCELLED', 'DISPUTED', 'REFUNDED', 'EXPIRED'].map(s=><option key={s} value={s}>{s}</option>)}
      </select>{' '}
      <button className="primary" onClick={loadBookingMonitoring} disabled={!token}>Load bookings</button>
      {bmMeta && <p className="muted">{bmMeta}</p>}
      {bmRows.length > 0 && <div className="tablewrap"><table className="mono">
        <thead><tr>{['Booking #', 'Status', 'Parent', 'Student', 'Teacher', 'Subject', 'Payment', 'Session', 'Dispute', ''].map(h=><th key={h}>{h}</th>)}</tr></thead>
        <tbody>{bmRows.map((b: any) => <tr key={b.id}>
          <td className="id">{b.booking_number || b.id}</td>
          <td>{badgeFor(b.status)}</td>
          <td>{b.parent_display_name || '—'}</td>
          <td>{b.student_display_name || '—'}</td>
          <td>{b.teacher_public_name || '—'}</td>
          <td>{b.subject_name || b.subject_code || '—'}</td>
          <td>{b.payment_id ? <>{badgeFor(b.payment_status)} {b.payment_amount ? `${b.payment_amount} ${b.currency || ''}` : ''}</> : <span className="muted">no payment</span>}</td>
          <td>{badgeFor(b.session_status)}</td>
          <td>{b.dispute_id ? badgeFor(b.dispute_status) : <span className="muted">—</span>}</td>
          <td>{b.payment_id && <a href="#" onClick={(e) => { e.preventDefault(); openPaymentDetail(b.payment_id, b.booking_number || b.id) }}>detail</a>}</td>
          <td>{['HELD', 'PAYMENT_PENDING', 'BOOKED'].includes(b.status) && <a href="#" onClick={(e) => { e.preventDefault(); cancelBookingA(b.id) }}>cancel</a>}
            {['HELD', 'PAYMENT_PENDING', 'BOOKED'].includes(b.status) && <> · <a href="#" onClick={(e) => { e.preventDefault(); rescheduleBookingA(b.id) }}>reschedule</a></>}</td>
        </tr>)}</tbody>
      </table></div>}
      <p className="muted">List read is audited (ADMIN_ACTION + ADMIN_ACCESS). The payment detail drilldown is the sensitive, audited read — raw provider payload is never exposed.</p>
    </section>
    <section className="card"><span className="badge warning">A-50 — Payment Monitoring</span><h2>Payment Monitoring</h2>
      <p className="muted">Payments table with provider/status filters and refund / reconciliation indicators. Raw provider payload hidden by default (presence boolean only).</p>
      <select value={pmProvider} onChange={e=>setPmProvider(e.target.value)} style={{padding:4}}>
        <option value="">all providers</option>
        {['CIB', 'EDAHABIA', 'CASH_PILOT', 'BANK_TRANSFER', 'OTHER'].map(s=><option key={s} value={s}>{s}</option>)}
      </select>{' '}
      <select value={pmStatus} onChange={e=>setPmStatus(e.target.value)} style={{padding:4}}>
        <option value="">all statuses</option>
        {['NOT_STARTED', 'INITIATED', 'PENDING', 'CONFIRMED', 'FAILED', 'REFUND_PENDING', 'REFUNDED', 'PARTIALLY_REFUNDED', 'DISPUTED'].map(s=><option key={s} value={s}>{s}</option>)}
      </select>{' '}
      <button className="primary" onClick={loadPaymentMonitoring} disabled={!token}>Load payments</button>
      {pmMeta && <p className="muted">{pmMeta}</p>}
      {pmRows.length > 0 && <div className="tablewrap"><table className="mono">
        <thead><tr>{['Payment', 'Provider', 'Amount', 'Status', 'Booking', 'Refunds', 'Reconciliation', 'Provider payload', ''].map(h=><th key={h}>{h}</th>)}</tr></thead>
        <tbody>{pmRows.map((p: any) => <tr key={p.id}>
          <td className="id">{p.id.slice(0, 8)}…</td>
          <td>{p.provider}</td>
          <td>{p.amount} {p.currency}</td>
          <td>{badgeFor(p.status)}</td>
          <td>{badgeFor(p.booking_status)}</td>
          <td>{p.refund_count ? `${p.refund_count} · ${p.latest_refund_status}` : <span className="muted">—</span>}</td>
          <td>{p.has_reconciliation ? <span className="badge success">reconciled</span> : <span className="muted">—</span>}</td>
          <td>{p.raw_provider_payload_present ? <span className="badge info">present (redacted)</span> : <span className="muted">none</span>}</td>
          <td><a href="#" onClick={(e) => { e.preventDefault(); openPaymentDetail(p.id, `payment ${p.id.slice(0, 8)}…`) }}>detail</a></td>
        </tr>)}</tbody>
      </table></div>}
      <p className="muted">List read is audited (ADMIN_ACTION). Sensitive drilldown (redacted payment detail) is OPS/ADMIN and audited (ADMIN_ACTION + ADMIN_ACCESS).</p>
    </section>
    <section className="card"><span className="badge warning">Flow · Session report</span><h2>Session &amp; report viewer</h2>
      <p className="muted">Operational read for the dispute workflow: full session state and the teacher's report (reads are audited — READ_SESSION / READ_SESSION_REPORT).</p>
      <button onClick={sessions} disabled={!token}>Load session list</button>{' '}
      <input placeholder="session UUID" value={viewerSessionId} onChange={e=>setViewerSessionId(e.target.value)} style={{width:280,padding:8}}/>{' '}
      <button className="primary" onClick={()=>openSessionViewer()} disabled={!token || !viewerSessionId}>Open</button>
      {sessionRows.length > 0 && <table style={{width:'100%',marginTop:12,borderCollapse:'collapse'}}>
        <thead><tr style={{textAlign:'left',borderBottom:'1px solid #ccc'}}>
          <th style={{padding:6}}>Session</th><th style={{padding:6}}>Status</th><th style={{padding:6}}>Attendance</th><th style={{padding:6}}>Scheduled</th><th style={{padding:6}}></th>
        </tr></thead>
        <tbody>{sessionRows.slice(0, 10).map(s => <tr key={s.id} style={{borderBottom:'1px solid #eee'}}>
          <td style={{padding:6}}>{s.id.slice(0,8)}…</td>
          <td style={{padding:6}}>{s.status}</td>
          <td style={{padding:6}}>{s.attendance_status || '—'}</td>
          <td style={{padding:6}}>{String(s.scheduled_start).slice(0,16)}</td>
          <td style={{padding:6}}><button onClick={()=>openSessionViewer(s.id)}>open</button></td>
        </tr>)}</tbody>
      </table>}
      {viewerSession && <div style={{marginTop:12,borderTop:'1px solid #ccc',paddingTop:10}}>
        <h3>Session {viewerSession.id.slice(0,8)}… — {viewerSession.status}</h3>
        <p className="muted">attendance {viewerSession.attendance_status || '—'} · booking {String(viewerSession.booking_id).slice(0,8)}… · {String(viewerSession.scheduled_start).slice(0,16)} → {String(viewerSession.scheduled_end).slice(11,16)}</p>
        {viewerReport ? <div>
          <h4>Teacher report{viewerReport.is_corrected ? ' (corrected)' : ''}</h4>
          <p className="muted">Participation {viewerReport.participation || '—'} · progress indicator {viewerReport.progress_indicator ?? '—'}</p>
          <p><b>Topics:</b> {(viewerReport.topics_covered || []).join(', ') || '—'}</p>
          <p><b>Skills:</b> {(viewerReport.skills_practiced || []).join(', ') || '—'}</p>
          <p><b>Observations:</b> {viewerReport.teacher_observations || '—'}</p>
          <p><b>Homework:</b> {viewerReport.homework || '—'} · <b>Revision:</b> {viewerReport.recommended_revision || '—'}</p>
          <p><b>Next objectives:</b> {(viewerReport.next_objectives || []).join(', ') || '—'}</p>
          {(viewerReport.progress_events || []).length > 0 && <ul>{(viewerReport.progress_events as any[]).map((pe: any)=><li key={pe.id} className="muted">progress: {pe.topic || pe.event_type}{pe.note ? ` — ${pe.note}` : ''}</li>)}</ul>}
        </div> : <p className="muted">No report submitted for this session.</p>}
      </div>}
    </section>
    <section className="card"><span className="badge warning">Flow · Pay / audit</span><h2>Ledger transactions</h2>
      <p className="muted">Internal marketplace ledger reads (§14.5). Every transaction and its entries; POSTED/DRAFT/VOIDED states; detail access is audited.</p>
      <button className="primary" onClick={loadLedger} disabled={!token}>Load transactions</button>
      {ledgerRows.length > 0 && <table style={{width:'100%',marginTop:12,borderCollapse:'collapse'}}>
        <thead><tr style={{textAlign:'left',borderBottom:'1px solid #ccc'}}>
          <th style={{padding:6}}>Transaction</th><th style={{padding:6}}>Type</th><th style={{padding:6}}>Status</th><th style={{padding:6}}>Created</th><th style={{padding:6}}></th>
        </tr></thead>
        <tbody>{ledgerRows.slice(0, 10).map(t => <tr key={t.id} style={{borderBottom:'1px solid #eee'}}>
          <td style={{padding:6}}>{t.id.slice(0,8)}…</td>
          <td style={{padding:6}}>{t.transaction_type}</td>
          <td style={{padding:6}}>{t.status}</td>
          <td style={{padding:6}}>{String(t.created_at).slice(0,16)}</td>
          <td style={{padding:6}}><button onClick={()=>viewLedgerTx(t.id)}>detail</button></td>
        </tr>)}</tbody>
      </table>}
      {ledgerDetail && <div style={{marginTop:12,borderTop:'1px solid #ccc',paddingTop:10}}>
        <h3>Transaction {ledgerDetail.id.slice(0,8)}… — {ledgerDetail.transaction_type} ({ledgerDetail.status})</h3>
        <ul>{(ledgerDetail.entries || ledgerDetail.ledger_entries || []).map((e: any)=><li key={e.id} className="muted">{e.direction} {e.amount} {e.currency} — {e.account_type || e.account || ''} {e.entry_type || ''}</li>)}</ul>
      </div>}
    </section>
    <section className="card"><span className="badge warning">R15 — Notification dispatch (DEV worker)</span><h2>Notification worker</h2>
      <p className="muted">Manual OPS/ADMIN trigger for the in-app dispatch worker (Architecture 20.4 <code>/internal/notifications/send-pending</code>). Drains PENDING in-app notifications to DELIVERED; disabled channels are marked FAILED; a future <code>scheduled_for</code> is kept for the next run. Idempotent and audited.</p>
      <button className="primary" onClick={triggerNotificationWorker} disabled={!token}>Send pending notifications</button>
      {notifyResult && <p className="muted">{notifyResult}</p>}
      <p className="muted">Run is audited (ADMIN_ACTION + ADMIN_ACCESS). No external SMS/email/push in non-production (OPS-POL-009: in-app only).</p>
    </section>
    <section className="card"><span className="badge warning">R10M — User management (ADMIN/SUPPORT/OPS reads)</span><h2>User management</h2>
      <p className="muted">Find and manage users (list/detail reads: SUPPORT/OPS/ADMIN, audited; mutations: ADMIN only). Suspension takes effect immediately — the user is rejected on every authenticated request (existing sessions included) and cannot log in until reactivated. Sessions are not revoked, so reactivation restores access without re-login. <code>full_name</code> is the only editable field (roles/email/phone immutable by contract; status changes go through suspend/reactivate).</p>
      <input placeholder="search name or email…" value={umQ} onChange={e=>setUmQ(e.target.value)} style={{width:260,padding:8}}/>{' '}
      <select value={umStatus} onChange={e=>setUmStatus(e.target.value)} style={{padding:8}}>
        <option value="">any status</option>
        {['PENDING', 'ACTIVE', 'SUSPENDED', 'DELETED'].map(s=><option key={s} value={s}>{s}</option>)}
      </select>{' '}
      <select value={umRole} onChange={e=>setUmRole(e.target.value)} style={{padding:8}}>
        <option value="">any role</option>
        {['TEACHER', 'PARENT', 'SUPPORT', 'OPS', 'ADMIN'].map(r=><option key={r} value={r}>{r}</option>)}
      </select>{' '}
      <button className="primary" onClick={loadUsers} disabled={!token}>Load users</button>
      {umMeta && <p className="muted">{umMeta}</p>}
      <ul>{umRows.map(u => (
        <li key={u.id}>{u.full_name} — <code>{u.email}</code> · <b>{u.status}</b> · {(u.roles || []).join(',')}
          {' '}<a href="#" onClick={(e)=>{e.preventDefault();viewUser(u.id)}}>detail</a>
          {' '}<a href="#" onClick={(e)=>{e.preventDefault();userStatusAction('suspend', u.id)}}>suspend</a>
          {' '}<a href="#" onClick={(e)=>{e.preventDefault();userStatusAction('reactivate', u.id)}}>reactivate</a>
          {!(u.roles || []).includes('ADMIN') && <>{' '}<a href="#" onClick={(e)=>{e.preventDefault();deleteUser(u.id)}}>delete</a></>}
        </li>
      ))}</ul>
      {umDetail && <div>
        <h3>{umDetail.full_name} — {umDetail.status}</h3>
        <p className="muted">id <code>{umDetail.id}</code> · email <code>{umDetail.email}</code> · phone {umDetail.phone_e164 || '—'} · roles {(umDetail.roles || []).join(',')} · joined {String(umDetail.created_at).slice(0,10)}</p>
        <p className="muted">
          {umDetail.parent_profile ? `parent profile ${umDetail.parent_profile.id.slice(0,8)}… · ` : ''}
          {umDetail.teacher_profile ? `teacher profile ${umDetail.teacher_profile.id.slice(0,8)}… (verification: ${umDetail.teacher_profile.verification_status}, listing: ${umDetail.teacher_profile.listing_status}) · ` : ''}
          bookings {umDetail.counts?.bookings_count} · sessions {umDetail.counts?.sessions_count} · disputes opened {umDetail.counts?.disputes_opened} (open: {umDetail.counts?.disputes_open})
        </p>
        <input value={umName} onChange={e=>setUmName(e.target.value)} style={{width:280,padding:8}}/>{' '}
        <button onClick={()=>renameUser(umDetail.id)} disabled={!token}>Update full_name</button>
        {!(umDetail.roles || []).includes('ADMIN') && (
          <button onClick={()=>deleteUser(umDetail.id)} disabled={!token} style={{background:'#c22',color:'#fff',padding:'6px 12px',border:0,borderRadius:6,marginLeft:8}}>Delete account</button>
        )}
      </div>}
      <br/>
      <input placeholder="reason for suspend/reactivate (optional, audited)" value={umReason} onChange={e=>setUmReason(e.target.value)} style={{width:'100%',padding:8}}/>
      {umResult && <p className="muted">{umResult}</p>}
    </section>
    <section className="card"><span className="badge warning">R15 — Background jobs (DEV triggers)</span><h2>Jobs</h2>
      <p className="muted">Manual OPS/ADMIN triggers for the Planning §11 background jobs (no scheduler in DEV — recurring execution is R21 infrastructure). Each run is idempotent and safe to retry, and audited (ADMIN_ACTION + ADMIN_ACCESS). All 8 jobs are implemented; 7 are triggered here (job 4 notification dispatch lives at <code>/internal/notifications/send-pending</code>).</p>
      <p><b>Hold expiry</b> — expire HELD bookings past their <code>hold_expires_at</code> and release their slots (PAYMENT_PENDING bookings are out of scope — separate payment-timeout job).</p>
      <button onClick={runHoldExpiryJob} disabled={!token}>Expire held bookings</button>
      <br/><br/>
      <p><b>Payment timeout / reconciliation</b> — expire stale PAYMENT_PENDING bookings past their hold, release their slots, reconcile open payments against stored provider proof (failed proof → payment FAILED; confirmed proof on an open payment → flagged <code>reconciliation_required</code>, never auto-confirmed), and report lingering stale pending payments.</p>
      <button onClick={runPaymentTimeoutJob} disabled={!token}>Run payment timeout / reconciliation</button>
      <br/><br/>
      <p><b>Trust metrics (R16)</b> — recalculate <code>teacher_trust_metrics</code> for every teacher from sessions / reviews / bookings / disputes (the only path allowed to write the derived table — DB trigger guard). Pure recalculation: idempotent, and it always mirrors the source tables.</p>
      <button onClick={runTrustMetricsJob} disabled={!token}>Recalculate trust metrics</button>
      <br/><br/>
      <p><b>Payout eligibility</b> — identify payout-eligible sessions (completed + report + confirmed payment + no open dispute + no full refund), compute net (refund exposure + commission included per Planning §10.5) and create ELIGIBLE payout drafts with a DRAFT ledger. Identification only — mock provider execution stays a manual act (<code>POST /admin/payouts/process</code>).</p>
      <button onClick={runPayoutEligibilityJob} disabled={!token}>Identify eligible payouts</button>
      <br/><br/>
      <p><b>Provider reconciliation</b> — cross-check the stored payment / refund / payout states against the stored provider proof (PROCESSED provider events; payout <code>provider_reference</code>). Verification only — it reports mismatches but makes no state changes; corrections stay the manual paths (job 2 for stale open payments, refund reconcile, manual payout processing).</p>
      <button onClick={runProviderReconciliationJob} disabled={!token}>Run provider reconciliation</button>
      <br/><br/>
      <p><b>Cleanup</b> — expire idempotency keys and auth sessions past their <code>expires_at</code> retention (24h keys; refresh-token TTL sessions), including stuck PROCESSING keys whose attempt never completed. Audit/ledger history is never touched.</p>
      <button onClick={runCleanupJob} disabled={!token}>Run cleanup</button>
      <br/><br/>
      <p><b>Slot generation</b> — extend every active availability rule's concrete slots through the next 4 weeks (API §10.3 bounded horizon). Insert-only: it never alters booked/held slots; overlap candidates are skipped and reported (API §10.5).</p>
      <button onClick={runSlotGenerationJob} disabled={!token}>Generate slots from rules</button>
      {jobResult && <p className="muted">{jobResult}</p>}
    </section>
    {payDetail && <section className="card"><span className="badge info">Redacted drilldown — access audited</span><h2>Payment detail {payDetailFor}</h2>
      {(() => { const pm = payDetail.payment; const bk = payDetail.booking
        return <div>
          <p>Payment: <b>{pm.status}</b> · {pm.amount} {pm.currency} · provider {pm.provider} · initiated {String(pm.initiated_at).slice(0, 16)}{pm.confirmed_at ? ` · confirmed ${String(pm.confirmed_at).slice(11, 16)}` : ''}{pm.failed_at ? ` · failed ${String(pm.failed_at).slice(11, 16)}` : ''}{pm.refunded_at ? ` · refunded ${String(pm.refunded_at).slice(11, 16)}` : ''}{pm.provider_fee_amount ? ` · fee ${pm.provider_fee_amount}` : ''}</p>
          <p className="muted">Booking {bk.booking_number} · {bk.status} · {bk.teacher_public_name} / {bk.student_display_name} · {bk.subject_name} ({bk.academic_level_name})</p>
          <p className="muted">Raw provider payload: {pm.raw_provider_payload_present ? 'present — NOT returned (redacted by default)' : 'none'}</p>
          <h3>Refunds</h3>
          <ul>{(payDetail.refunds || []).length ? (payDetail.refunds as any[]).map((r: any) => <li key={r.id}>{r.refund_type} · <b>{r.status}</b> · requested {r.requested_amount}{r.approved_amount ? ` → approved ${r.approved_amount}` : ''} {r.currency}</li>) : <li className="muted">none</li>}</ul>
          <h3>Provider events</h3>
          <ul>{(payDetail.provider_events || []).length ? (payDetail.provider_events as any[]).map((e: any) => <li key={e.id}>{e.event_type} · {e.status} · {e.amount} {e.currency} · {String(e.received_at).slice(0, 16)}{e.normalized_payload_present ? ' · normalized payload present (redacted)' : ''}</li>) : <li className="muted">none</li>}</ul>
          <p className="muted">The raw provider payload and normalized event payloads are never returned at any role — presence booleans only. This read is audited (ADMIN_ACTION READ_PAYMENT_DETAIL + ADMIN_ACCESS).</p>
        </div>
      })()}
    </section>}
    {payDetailError && <section className="card"><span className="badge danger">Detail error</span><p>{payDetailError}</p></section>}
    <section className="card"><h2>Activity</h2>{log.map((l,i)=><p key={i}>{l}</p>)}</section>
  </>
}
