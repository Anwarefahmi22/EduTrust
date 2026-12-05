/** @type {import('next').NextConfig} */
// Preview-friendly API routing: the browser talks to the SAME origin and
// Next proxies /api/* to the backend server-side (the user's browser is not
// the sandbox, so browser-facing code must never call localhost directly).
// BACKEND_PROXY_TARGET overrides the backend origin (default localhost:8000).
const BACKEND = process.env.BACKEND_PROXY_TARGET || 'http://localhost:8000'
const nextConfig = {
  output: 'standalone',
  env: {
    // Relative by default: fetch('/api/v1/...') hits this same origin and is
    // proxied by the rewrite below. Set NEXT_PUBLIC_API_BASE_URL to a full
    // origin only when running the frontend against a separate backend host.
    NEXT_PUBLIC_API_BASE_URL: process.env.NEXT_PUBLIC_API_BASE_URL ?? '',
  },
  async rewrites() {
    return [
      { source: '/api/:path*', destination: `${BACKEND}/api/:path*` },
    ]
  },
}
export default nextConfig
