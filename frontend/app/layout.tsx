import '../styles/globals.css'
import type { ReactNode } from 'react'
import SiteHeader, { SiteFooter } from '../components/SiteHeader'

export const metadata = {
  title: 'EduTrust — trusted tutoring in Algeria',
  description:
    'EduTrust connects Algerian families with identity-verified teachers: verified profiles, transparent pricing in DZD, structured session reports and protected payments.',
}

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>
        <div className="shell">
          <SiteHeader />
          <main className="main">{children}</main>
          <SiteFooter />
        </div>
      </body>
    </html>
  )
}
