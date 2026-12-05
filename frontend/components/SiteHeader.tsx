'use client'
import Link from 'next/link'
import { usePathname } from 'next/navigation'
import type { ReactNode } from 'react'

// Global chrome for the four routes. Client component only for the active-link
// state; no data fetching here (the landing page owns its own public calls).
const NAV = [
  { href: '/parent', label: 'Parent' },
  { href: '/teacher', label: 'Teacher' },
  { href: '/admin', label: 'Admin / OPS' },
]

export default function SiteHeader() {
  const pathname = usePathname()
  return (
    <header className="header">
      <div className="header-inner">
        <Link className="brand" href="/" aria-label="EduTrust home">
          <span className="brand-mark" aria-hidden="true">E</span>
          <span>EduTrust</span>
          <span className="brand-tag">Algeria</span>
        </Link>
        <nav className="nav" aria-label="Main">
          <Link href="/">Home</Link>
          {NAV.map((n) => (
            <Link key={n.href} href={n.href} aria-current={pathname === n.href ? 'page' : undefined}>
              {n.label}
            </Link>
          ))}
        </nav>
      </div>
    </header>
  )
}

export function SiteFooter({ children }: { children?: ReactNode }) {
  return (
    <footer className="footer">
      <div className="footer-inner">
        <span>© {new Date().getFullYear()} EduTrust — trust-first tutoring marketplace for Algeria.</span>
        <span className="row">
          <Link href="/parent">Find a teacher</Link>
          <Link href="/teacher">Teach on EduTrust</Link>
          <Link href="/admin">Operations</Link>
        </span>
      </div>
      {children}
    </footer>
  )
}
