import assert from 'node:assert/strict'
import { test } from 'node:test'
import api from './vercel-api/api/relay.mjs'
import dashboard from '../frontend/api/relay.mjs'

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
