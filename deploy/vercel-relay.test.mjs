import assert from 'node:assert/strict'
import { test } from 'node:test'
import api from './vercel-api/api/relay.mjs'
import dashboard from '../frontend/api/relay.mjs'
import { snapshot } from './vercel-relay.mjs'

test('only the authenticated same-origin dashboard can relay API requests', async (t) => {
  Object.assign(process.env, {
    HEDGEFUND_API_ORIGIN: 'https://service.example',
    HEDGEFUND_RELAY_TOKEN: 'service-test-token',
    HEDGEFUND_API_VERCEL_BYPASS: 'bypass-test-token',
    HEDGEFUND_PI_ORIGIN: 'https://pi.example',
    CF_ACCESS_CLIENT_ID: 'access-test-client',
    CF_ACCESS_CLIENT_SECRET: 'access-test-secret',
  })

  let piRequests = 0
  let piChatSignal
  t.mock.method(globalThis, 'fetch', async (target, options) => {
    const request = new Request(target, options)
    if (target.hostname === 'service.example') {
      assert.equal(request.headers.get('x-vercel-protection-bypass'), 'bypass-test-token')
      return api.fetch(request)
    }
    piRequests++
    assert.equal(target.origin, 'https://pi.example')
    assert.equal(request.headers.get('cf-access-client-id'), 'access-test-client')
    assert.equal(request.headers.get('authorization'), null)
    assert.equal(request.headers.get('cookie'), null)
    if (target.pathname === '/api/redirect') return Response.redirect('https://other.example')
    if (target.pathname === '/api/html') return new Response('<html>Access denied</html>', {
      status: 403, headers: { 'Content-Type': 'text/html' },
    })
    if (target.pathname === '/api/chat') {
      assert.deepEqual(await request.json(), { message: 'hello' })
      piChatSignal = request.signal
      return new Response('data: ok\n\n', { headers: { 'Content-Type': 'text/event-stream' } })
    }
    if (target.pathname === '/api/image') {
      return new Response(new Uint8Array([255, 216, 255]), { headers: { 'Content-Type': 'image/jpeg' } })
    }
    return Response.json({ path: target.pathname, query: target.search }, {
      headers: { 'Set-Cookie': 'upstream=private', 'Cache-Control': 'public' },
    })
  })

  const browser = (path, init) => dashboard.fetch(new Request(`http://dashboard.example${path}`, init))
  const service = (path, init) => api.fetch(new Request(`https://service.example${path}`, init))
  const privateHeaders = { authorization: 'Bearer service-test-token' }
  assert.equal((await service('/api/health')).status, 401)
  assert.equal((await browser('/api/holdings', { method: 'POST' })).status, 403)
  assert.equal((await browser('/api/holdings', {
    method: 'POST', headers: { Origin: 'https://other.example' },
  })).status, 403)
  for (const path of ['/api/trading/kill-switch', '/api/relay?__hedgefund_path=trading%2Fkill-switch']) {
    assert.equal((await service(path, { method: 'POST', headers: privateHeaders })).status, 405)
  }
  assert.equal((await service('/api/trading%2fkill-switch', { method: 'POST', headers: privateHeaders })).status, 404)
  assert.equal(piRequests, 0)

  const status = await browser('/api/relay?__hedgefund_path=trading%2Fstatus&venue=paper', {
    headers: { Authorization: 'Bearer client-token', Cookie: 'web=session' },
  })
  assert.deepEqual(await status.json(), { path: '/api/trading/status', query: '?venue=paper' })
  assert.equal(status.headers.get('cache-control'), 'private, no-store')
  assert.equal(status.headers.get('set-cookie'), null)

  const stream = await browser('/api/chat', {
    method: 'POST',
    headers: { Origin: 'https://dashboard.example', 'Content-Type': 'application/json' },
    body: JSON.stringify({ message: 'hello' }),
  })
  assert.equal(stream.headers.get('content-type'), 'text/event-stream')
  assert.equal(await stream.text(), 'data: ok\n\n')

  const stop = new AbortController()
  const stoppedStream = await browser('/api/chat', {
    method: 'POST',
    headers: { Origin: 'https://dashboard.example', 'Content-Type': 'application/json' },
    body: JSON.stringify({ message: 'hello' }),
    signal: stop.signal,
  })
  assert.equal(piChatSignal.aborted, false)
  stop.abort()
  assert.equal(piChatSignal.aborted, true)
  await stoppedStream.body.cancel()

  const image = await browser('/api/image')
  assert.equal(image.status, 200)
  assert.equal(image.headers.get('content-type'), 'image/jpeg')
  assert.deepEqual([...new Uint8Array(await image.arrayBuffer())], [255, 216, 255])

  assert.equal((await browser('/api/redirect')).status, 502)
  assert.equal((await browser('/api/html')).status, 502)

  delete process.env.CF_ACCESS_CLIENT_SECRET
  assert.equal((await browser('/api/health')).status, 503)
})

test('snapshot mode serves GET views from the published bundle and rejects writes', async (t) => {
  const { snapshot, snapshotKey } = await import('./vercel-relay.mjs')
  const bundle = {
    published_at: '2026-12-02T00:00:00Z',
    responses: {
      '/api/health': { status: 'ok' },
      '/api/trading/status': { venue: 'default' },
      '/api/trading/status?venue=hyperliquid': { venue: 'hyperliquid' },
    },
  }
  let fetches = 0
  t.mock.method(globalThis, 'fetch', async (target) => {
    fetches++
    assert.equal(String(target), 'https://store.example/prefix/snapshot.json')
    return Response.json(bundle)
  })
  const url = 'https://store.example/prefix/snapshot.json'
  const get = (path) => snapshot(new Request(`https://dash.example${path}`), url)

  assert.equal(snapshotKey('/api/x', new URLSearchParams('b=2&a=1&__hedgefund_path=x')), '/api/x?a=1&b=2')
  let response = await get('/api/relay?__hedgefund_path=trading/status&venue=hyperliquid')
  assert.deepEqual(await response.json(), { venue: 'hyperliquid' })
  assert.equal(response.headers.get('x-hedgefund-snapshot-at'), '2026-12-02T00:00:00Z')
  assert.equal(response.headers.get('cache-control'), 'private, no-store')
  response = await get('/api/trading/status?venue=hyperliquid&limit=5')
  assert.deepEqual(await response.json(), { venue: 'hyperliquid' })
  response = await get('/api/health?refresh=true')
  assert.deepEqual(await response.json(), { status: 'ok' })
  assert.equal((await get('/api/missing')).status, 404)
  assert.equal((await get('/api/%2e%2e/secret')).status, 404)
  assert.equal(fetches, 1)

  response = await snapshot(new Request('https://dash.example/api/trading/kill-switch', { method: 'POST' }), url)
  assert.equal(response.status, 405)
  assert.equal((await snapshot(new Request('https://dash.example/api/health'), 'http://store.example/x')).status, 503)
})

/* The hosted dashboard's live-then-snapshot path. Each test owns its env and
   its own snapshot URL: `loadSnapshot` caches per URL for 15 s, so two tests
   sharing a URL would see the first test's bundle. */
function relayEnv(t, snapshotUrl) {
  const wanted = {
    HEDGEFUND_API_ORIGIN: 'https://service.example',
    HEDGEFUND_RELAY_TOKEN: 'service-test-token',
    HEDGEFUND_API_VERCEL_BYPASS: 'bypass-test-token',
    HEDGEFUND_SNAPSHOT_URL: snapshotUrl,
  }
  const before = Object.fromEntries(Object.keys(wanted).map((key) => [key, process.env[key]]))
  Object.assign(process.env, wanted)
  t.after(() => {
    for (const [key, value] of Object.entries(before)) {
      if (value === undefined) delete process.env[key]
      else process.env[key] = value
    }
  })
}

const bundle = (responses) => ({ published_at: '2026-12-02T00:00:00Z', responses })
const statusView = 'http://dashboard.example/api/relay?__hedgefund_path=trading%2Fstatus&venue=paper'

test('a healthy live answer is relayed and the snapshot is never read', async (t) => {
  relayEnv(t, 'https://store.example/live/healthy.json')
  let snapshotFetches = 0
  t.mock.method(globalThis, 'fetch', async (target) => {
    const url = new URL(target)
    if (url.hostname === 'store.example') {
      snapshotFetches++
      return Response.json(bundle({}))
    }
    assert.equal(url.origin, 'https://service.example')
    assert.equal(url.pathname, '/api/trading/status')
    return Response.json({ venue: 'live' })
  })

  const response = await dashboard.fetch(new Request(statusView))
  assert.equal(response.status, 200)
  assert.deepEqual(await response.json(), { venue: 'live' })
  assert.equal(response.headers.get('x-hedgefund-snapshot-at'), null)
  assert.equal(snapshotFetches, 0)
})

test('a live server error on a read is answered from the snapshot, marked as such', async (t) => {
  relayEnv(t, 'https://store.example/live/server-error.json')
  let liveCalls = 0
  t.mock.method(globalThis, 'fetch', async (target) => {
    const url = new URL(target)
    if (url.hostname === 'store.example') {
      return Response.json(bundle({ '/api/trading/status?venue=paper': { venue: 'snapshot' } }))
    }
    liveCalls++
    return new Response('{"detail":"boom"}', { status: 502, headers: { 'Content-Type': 'application/json' } })
  })

  const response = await dashboard.fetch(new Request(statusView))
  assert.equal(liveCalls, 1)
  assert.equal(response.status, 200)
  assert.deepEqual(await response.json(), { venue: 'snapshot' })
  assert.equal(response.headers.get('x-hedgefund-snapshot-at'), '2026-12-02T00:00:00Z')
})

test('an unreachable live API on a read is answered from the snapshot', async (t) => {
  relayEnv(t, 'https://store.example/live/unreachable.json')
  let liveCalls = 0
  t.mock.method(globalThis, 'fetch', async (target) => {
    if (new URL(target).hostname === 'store.example') {
      return Response.json(bundle({ '/api/trading/status?venue=paper': { venue: 'snapshot' } }))
    }
    liveCalls++
    throw new TypeError('network down')
  })

  const response = await dashboard.fetch(new Request(statusView))
  assert.equal(liveCalls, 1)
  assert.equal(response.status, 200)
  assert.deepEqual(await response.json(), { venue: 'snapshot' })
  assert.equal(response.headers.get('x-hedgefund-snapshot-at'), '2026-12-02T00:00:00Z')
})

test('a write that fails upstream is never answered from the snapshot', async (t) => {
  relayEnv(t, 'https://store.example/live/write.json')
  let liveCalls = 0
  let snapshotFetches = 0
  t.mock.method(globalThis, 'fetch', async (target) => {
    if (new URL(target).hostname === 'store.example') {
      snapshotFetches++
      return Response.json(bundle({}))
    }
    liveCalls++
    throw new TypeError('network down')
  })

  const response = await dashboard.fetch(new Request('http://dashboard.example/api/holdings', {
    method: 'POST',
    headers: { Origin: 'https://dashboard.example', 'Content-Type': 'application/json' },
    body: JSON.stringify({ asset_name: 'Desk basket' }),
  }))
  assert.equal(liveCalls, 1)
  assert.equal(response.status, 502)
  assert.equal((await response.json()).detail, 'The HedgeFund API is unavailable.')
  assert.equal(snapshotFetches, 0)
})

test('a paper-book view is never answered with another book or the bare path', async (t) => {
  const bareOnly = bundle({ '/api/trading/status': { book: 'main' } })
  const exact = bundle({
    '/api/trading/status': { book: 'main' },
    '/api/trading/status?book=tradflow': { book: 'tradflow' },
  })
  t.mock.method(globalThis, 'fetch', async (target) => {
    const url = new URL(target)
    return Response.json(url.pathname.endsWith('/bare.json') ? bareOnly : exact)
  })
  const ask = (url) => snapshot(new Request('https://dash.example/api/trading/status?book=tradflow'), url)

  assert.equal((await ask('https://store.example/books/bare.json')).status, 404)
  const served = await ask('https://store.example/books/exact.json')
  assert.equal(served.status, 200)
  assert.deepEqual(await served.json(), { book: 'tradflow' })
})

test('snapshot publisher discovers exact paper book views without fetching a nested snapshot', async (t) => {
  const { discoverRequests } = await import('./snapshot-publisher.mjs')
  const get = (names) => ({ get: {
    parameters: names.map((name) => ({ name })),
    responses: { 200: { content: { 'application/json': {} } } },
  } })
  t.mock.method(globalThis, 'fetch', async () => Response.json({ paths: {
    '/api/hosted/snapshot': get([]),
    '/api/trading/status': get(['book']),
    '/api/trading/positions/recent-trades': get(['book', 'limit']),
  } }))
  const views = await discoverRequests('http://localhost:5830')
  assert.ok(!views.includes('/api/hosted/snapshot'))
  for (const book of ['main', 'crypto', 'tradflow']) {
    assert.ok(views.includes(`/api/trading/status?book=${book}`))
    assert.ok(views.includes(`/api/trading/positions/recent-trades?book=${book}&limit=500`))
  }
})

test('private snapshots use server-side auth and never send it to another host', async (t) => {
  const { snapshot } = await import('./vercel-relay.mjs')
  const request = new Request('https://dash.example/api/trading/status?book=tradflow')
  const source = 'https://storeid.private.blob.vercel-storage.com/test/snapshot.json'
  const fetchBlob = t.mock.method(globalThis, 'fetch', async (target, options) => {
    assert.equal(target, source)
    assert.equal(options.headers.Authorization, 'Bearer oidc-test')
    assert.equal(options.redirect, 'error')
    return Response.json({
      responses: { '/api/trading/status?book=tradflow': { book: 'tradflow' } },
    })
  })
  assert.equal((await snapshot(request, source)).status, 503)
  assert.equal((await snapshot(request, 'https://other.example/x', { token: 'oidc-test' })).status, 503)
  assert.equal(fetchBlob.mock.callCount(), 0)
  const response = await snapshot(request, source, { token: 'oidc-test' })
  assert.deepEqual(await response.json(), { book: 'tradflow' })
  assert.equal(response.headers.get('authorization'), null)
  assert.equal(fetchBlob.mock.callCount(), 1)
})

test('Pi publisher requests private Blob storage explicitly', async (t) => {
  const { upload } = await import('./snapshot-publisher.mjs')
  t.mock.method(globalThis, 'fetch', async (_target, options) => {
    assert.equal(options.headers['x-vercel-blob-access'], 'private')
    assert.equal(options.headers.authorization, 'Bearer publisher-test')
    return Response.json({ url: 'https://storeid.private.blob.vercel-storage.com/test/snapshot.json' })
  })
  assert.match(await upload('publisher-test', 'test/snapshot.json', {}), /\.private\.blob\.vercel-storage\.com/)
})
