import { handleMarketRequest } from './vercel-market.mjs'

const NO_STORE = 'private, no-store'
const ROUTE = '__hedgefund_path'
const SAFE_METHODS = new Set(['GET', 'HEAD'])
const WRITE_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE'])

export function problem(status, detail) {
  return Response.json({ detail }, { status, headers: { 'Cache-Control': NO_STORE } })
}

function apiPath(url) {
  const paths = url.searchParams.getAll(ROUTE)
  const pathname = url.pathname === '/api/relay' && paths.length === 1
    ? `/api/${paths[0]}`
    : url.pathname
  const path = pathname.replace(/\/$/, '')
  // Only canonical API paths can reach the Pi; in particular no encoded separators.
  return path === '/api/relay' || !/^\/api(?:\/[\w-]+)+$/.test(path) ? null : path
}

// Snapshot keys are the API path plus its sorted query, so the publisher and
// the relay agree on one name per GET request.
export function snapshotKey(path, params = new URLSearchParams()) {
  const query = [...params].filter(([name]) => name !== ROUTE)
    .sort(([a, x], [b, y]) => (a === b ? (x < y ? -1 : 1) : (a < b ? -1 : 1)))
  return query.length ? `${path}?${new URLSearchParams(query)}` : path
}

let cachedSnapshot = { at: 0, url: '', body: null }

async function loadSnapshot(url, token) {
  if (cachedSnapshot.url === url && Date.now() - cachedSnapshot.at < 15_000) return cachedSnapshot.body
  const response = await fetch(url, {
    headers: token ? { Authorization: `Bearer ${token}` } : undefined,
    redirect: 'error', cache: 'no-store', signal: AbortSignal.timeout(10_000),
  })
  if (!response.ok) throw new Error(`snapshot ${response.status}`)
  const body = await response.json()
  cachedSnapshot = { at: Date.now(), url, body }
  return body
}

// Serves GET requests from the read-only snapshot the paper host publishes to
// Vercel Blob, so the hosted dashboard never needs a route into that host.
export async function snapshot(request, snapshotUrl, { token } = {}) {
  const url = new URL(request.url)
  const path = apiPath(url)
  if (!path) return problem(404, 'API route not found.')
  if (!SAFE_METHODS.has(request.method)) {
    return problem(405, 'This Vercel dashboard is a read-only live snapshot. Use the private dashboard to make changes.')
  }
  // The desk's parameterized market routes are never in the static bundle:
  // they answer live from public providers instead of the snapshot.
  if (request.method === 'GET' && path.startsWith('/api/market/')) {
    const live = await handleMarketRequest(request, path)
    if (live) return live
  }
  let source
  try {
    source = new URL(snapshotUrl)
  } catch {
    return problem(503, 'The HedgeFund snapshot is not connected.')
  }
  if (source.protocol !== 'https:' || source.username || source.password) {
    return problem(503, 'The HedgeFund snapshot is not connected.')
  }
  const privateBlob = /^[a-z0-9]+\.private\.blob\.vercel-storage\.com$/.test(source.hostname)
  if (privateBlob !== Boolean(token) || (privateBlob && source.port)) {
    return problem(503, 'The HedgeFund snapshot is not connected.')
  }
  let body
  try {
    body = await loadSnapshot(source.href, token)
  } catch {
    return problem(502, 'The HedgeFund snapshot is unavailable.')
  }
  const responses = body?.responses ?? {}
  const venue = url.searchParams.get('venue')
  const candidates = [snapshotKey(path, url.searchParams)]
  if (!url.searchParams.has('book')) {
    if (venue) candidates.push(snapshotKey(path, new URLSearchParams({ venue })))
    else candidates.push(path)
  }
  const key = candidates.find((candidate) => Object.hasOwn(responses, candidate))
  if (!key) return problem(404, 'This view is not in the latest live snapshot.')
  return Response.json(responses[key], {
    headers: {
      'Cache-Control': NO_STORE,
      'X-Content-Type-Options': 'nosniff',
      'X-HedgeFund-Snapshot-At': String(body.published_at ?? ''),
    },
  })
}

export async function relay(request, origin, credentials, { browser = false, timeoutMs = 290_000 } = {}) {
  const url = new URL(request.url)
  const path = apiPath(url)
  if (!path) return problem(404, 'API route not found.')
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
      signal: AbortSignal.any([request.signal, AbortSignal.timeout(timeoutMs)]),
    })
    const type = response.headers.get('content-type') ?? ''
    if ((response.status >= 300 && response.status < 400)
        || (!/^(application\/json|text\/event-stream|image\/jpeg)(?:;|$)/i.test(type)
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
