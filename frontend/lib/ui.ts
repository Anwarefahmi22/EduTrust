'use client'
// Shared client-side helpers for the three consoles (UI round).
//
// The consoles are DEV surfaces: they need a bearer token from
// POST /api/v1/auth/login. This module keeps the token in memory *and* in
// sessionStorage so it survives an in-tab navigation or reload, and exposes the
// small demo helpers the consoles use to bootstrap a role account.
import { useCallback, useEffect, useState } from 'react'
import { apiPost, clearSessionAuth, registerSessionAuth } from './api'

export function demoPassword() {
  return 'StrongPassword123!'
}

export function shortId(id?: string | null, len = 8) {
  return id ? `${String(id).slice(0, len)}…` : '—'
}

export function when(iso?: string | null) {
  // Server + client must agree on the string (no locale formatting here).
  if (!iso) return '—'
  return String(iso).replace('T', ' ').slice(0, 16)
}

export function timeOnly(iso?: string | null) {
  if (!iso) return '—'
  return String(iso).replace('T', ' ').slice(11, 16)
}

export function money(amount?: string | number | null, currency = 'DZD') {
  if (amount === null || amount === undefined || amount === '') return '—'
  return `${amount} ${currency}`
}

/** In-tab persistence so the console survives a reload without a login form. */
export function useSessionToken(storageKey: string) {
  const [token, setTokenState] = useState('')

  useEffect(() => {
    try {
      const stored = window.sessionStorage.getItem(storageKey)
      if (stored) setTokenState(stored)
    } catch {
      /* sessionStorage unavailable — stay in memory */
    }
  }, [storageKey])

  const setToken = useCallback(
    (next: string) => {
      setTokenState(next)
      try {
        if (next) window.sessionStorage.setItem(storageKey, next)
        else window.sessionStorage.removeItem(storageKey)
      } catch {
        /* ignore */
      }
    },
    [storageKey],
  )

  return [token, setToken] as const
}

export function useActivity(limit = 12) {
  const [activity, setActivity] = useState<string[]>([])
  const push = useCallback(
    (message: string) => setActivity((prev) => [message, ...prev].slice(0, limit)),
    [limit],
  )
  return { activity, push }
}

/** Register + login a DEV account for a role (PARENT/TEACHER only publicly). */
export async function registerAndLogin(role: 'PARENT' | 'TEACHER', email: string, fullName: string) {
  await apiPost('/api/v1/auth/register', {
    role,
    full_name: fullName,
    email,
    password: demoPassword(),
  })
  const res = (await apiPost('/api/v1/auth/login', {
    identifier: email,
    password: demoPassword(),
  })) as any
  return {
    token: res.data.access_token as string,
    refreshToken: res.data.refresh_token as string | undefined,
    userId: res.data.user_id as string,
  }
}

export async function login(identifier: string, password: string) {
  const res = (await apiPost('/api/v1/auth/login', { identifier, password })) as any
  return {
    token: res.data.access_token as string,
    refreshToken: res.data.refresh_token as string | undefined,
    roles: res.data.roles as string[],
  }
}

/**
 * Wire the R6 refresh-on-expiry hook for the current session.
 *
 * The consoles are long-lived (a tutor keeps one open during lessons), so the
 * short-lived access token must rotate instead of ejecting the user: one
 * in-flight refresh, one retry, logged-out state on the second failure
 * (lib/api.ts). Tokens stay in memory only — nothing is written to storage.
 */
export function attachSession(
  refreshToken: string | undefined,
  onToken: (accessToken: string) => void,
  onSignedOut: () => void,
) {
  if (!refreshToken) return
  registerSessionAuth(refreshToken, (access, nextRefresh) => {
    if (access) onToken(access)
    else onSignedOut()
    if (nextRefresh) registerSessionAuth(nextRefresh, () => undefined)
  })
}

/**
 * End the session on the server too, not just in the browser.
 *
 * POST /auth/logout revokes the current session; clearing only local state left
 * a live refresh token behind. Failures are non-fatal — the UI signs out anyway.
 */
export async function endSession(token: string) {
  clearSessionAuth()
  if (!token) return
  await apiPost('/api/v1/auth/logout', {}, token).catch(() => undefined)
}

/** Reads the response `data` from an envelope, tolerating list endpoints. */
export function dataOf<T = any>(res: any): T {
  return (res?.data ?? res) as T
}

export const VERIFIED_STATUSES = ['IDENTITY_VERIFIED', 'QUALIFICATION_REVIEWED']

export const REFUND_LABEL: Record<string, string> = {
  REQUESTED: 'Refund requested',
  APPROVED: 'Refund approved',
  PROVIDER_PENDING: 'Refund processing',
  SUCCEEDED: 'Refund completed',
  FAILED: 'Refund failed',
  REJECTED: 'Refund rejected',
  CANCELLED: 'Refund cancelled',
}

export function refundLabel(status?: string | null) {
  if (!status) return '—'
  return REFUND_LABEL[status] || status
}

export const NOTIFICATION_ICON: Record<string, string> = {
  booking: '📅',
  payment: '💳',
  session: '📆',
  session_report: '📝',
  dispute: '⚖️',
  refund: '↩️',
  payout: '💰',
  teacher_verification: '✅',
}
