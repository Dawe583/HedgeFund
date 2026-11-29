const NO_STORE = 'private, no-store'
const ROUTE = '__hedgefund_path'
const SAFE_METHODS = new Set(['GET', 'HEAD'])
const WRITE_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE'])

export function problem(status, detail) {
  return Response.json({ detail }, { status, headers: { 'Cache-Control': NO_STORE } })
}

export async function relay(request, origin, credentials, { browser = false } = {}) {
  const url = new URL(request.url)
  const paths = url.searchParams.getAll(ROUTE)
  const pathname = url.pathname === '/api/relay' && paths.length === 1
    ? `/api/${paths[0]}`
    : url.pathname
  const path = pathname.replace(/\/$/, '')
  // Only canonical API paths can reach the Pi; in particular no encoded separators.
  if (path === '/api/relay' || !/^\/api(?:\/[\w-]+)+$/.test(path)) {
    return problem(404, 'API route not found.')
  }
  const method = request.method
  if (!SAFE_METHODS.has(method)) {
    if (!WRITE_METHODS.has(method) || /^\/api\/trading(?:\/|$)/.test(path)) {
      return problem(405, 'Trading controls are read-only on Vercel. Use the private Pi dashboard.')
    }
    // Vercel can report the internal HTTP scheme; the browser origin is HTTPS.
    if (browser && request.headers.get('origin') !== new URL(`https://${url.host}`).origin) {
      return problem(403, 'Requests that change data must come from this dashboard.')
    }
  }
  let upstream
  try {
    upstream = new URL(origin)
  } catch {
    return problem(503, 'The HedgeFund API is not connected.')
  }
  if (upstream.protocol !== 'https:' || upstream.username || upstream.password
      || upstream.pathname !== '/' || upstream.search || upstream.hash) {
    return problem(503, 'The HedgeFund API is not connected.')
  }
  url.searchParams.delete(ROUTE)
  upstream.pathname = path
  upstream.search = url.search
  const headers = new Headers(credentials)
  for (const name of ['accept', 'content-type']) {
    const value = request.headers.get(name)
    if (value) headers.set(name, value)
  }
  try {
    const response = await fetch(upstream, {
      method, headers, redirect: 'manual',
      body: SAFE_METHODS.has(method) ? undefined : request.body,
      duplex: 'half',
      signal: AbortSignal.any([request.signal, AbortSignal.timeout(290_000)]),
    })
    const type = response.headers.get('content-type') ?? ''
    if ((response.status >= 300 && response.status < 400)
        || (!/^(application\/json|text\/event-stream)(?:;|$)/i.test(type)
          && ![204, 205].includes(response.status))) {
      await response.body?.cancel()
      return problem(502, 'The HedgeFund API is unavailable.')
    }
    return new Response(response.body, {
      status: response.status,
      headers: { 'Content-Type': type, 'Cache-Control': NO_STORE, 'X-Content-Type-Options': 'nosniff' },
    })
  } catch {
    return problem(502, 'The HedgeFund API is unavailable.')
  }
}
