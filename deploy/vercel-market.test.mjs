import assert from 'node:assert/strict'
import { test } from 'node:test'

import { _internals, handleMarketRequest } from './vercel-market.mjs'

function get(path) {
  const url = new URL(`http://localhost${path}`)
  return { request: new Request(url), path: url.pathname }
}

test('returns null for non-market paths', async () => {
  const { request, path } = get('/api/portfolio')
  assert.equal(await handleMarketRequest(request, path), null)
})

test('toCoin normalizes crypto symbols', () => {
  const { toCoin } = _internals
  assert.equal(toCoin('BTC-USD'), 'BTC')
  assert.equal(toCoin('btc-usd'), 'BTC')
  assert.equal(toCoin('BTCUSDT'), 'BTC')
  assert.equal(toCoin('ETH-PERP'), 'ETH')
  assert.equal(toCoin('SOL'), 'SOL')
  assert.equal(toCoin('BTC.USD'), null)
})

test('stooqSymbol maps index aliases and equities', () => {
  const { stooqSymbol } = _internals
  assert.equal(stooqSymbol('^GSPC'), '^spx')
  assert.equal(stooqSymbol('^VIX'), '^vix')
  assert.equal(stooqSymbol('AAPL'), 'aapl.us')
  assert.equal(stooqSymbol('^GDAXI'), '^dax')
})

test('parseRss extracts items with dates', () => {
  const { parseRss } = _internals
  const xml = `<?xml version="1.0"?><rss><channel>
    <item><title>Hello &amp; bye</title><link>https://x/1</link>
      <description><![CDATA[<p>body</p>]]></description>
      <pubDate>Mon, 01 Dec 2026 10:00:00 GMT</pubDate>
      <source url="https://y">Src</source></item>
    <item><title>Second</title><link>https://x/2</link></item>
  </channel></rss>`
  const items = parseRss(xml, 5)
  assert.equal(items.length, 2)
  assert.equal(items[0].title, 'Hello & bye')
  assert.equal(items[0].publisher, 'Src')
  assert.equal(items[0].publishedAt, '2026-12-01T10:00:00.000Z')
  assert.equal(items[1].publishedAt, null)
})

test('quotes route serves crypto via the quote pipeline', async (t) => {
  const orig = globalThis.fetch
  globalThis.fetch = async (url, opts) => {
    if (String(url).includes('api.hyperliquid.xyz')) {
      const body = JSON.parse(opts.body)
      if (body.type === 'metaAndAssetCtxs') {
        return new Response(JSON.stringify([
          { universe: [{ name: 'BTC' }] },
          [{ markPx: '60000', prevDayPx: '59000', dayNtlVlm: '1e9', openInterest: '500', funding: '0.0001' }],
        ]))
      }
    }
    throw new Error(`unexpected fetch ${url}`)
  }
  t.after(() => { globalThis.fetch = orig })
  const { request, path } = get('/api/market/quotes?symbols=BTC-USD')
  const res = await handleMarketRequest(request, path)
  assert.equal(res.status, 200)
  const quotes = await res.json()
  assert.equal(quotes[0].symbol, 'BTC')
  assert.equal(quotes[0].price, 60000)
  assert.ok(Math.abs(quotes[0].changePercent - (1000 / 59000) * 100) < 0.01)
})

test('orderbook route spreads bids/asks', async (t) => {
  const orig = globalThis.fetch
  globalThis.fetch = async (url, opts) => {
    if (String(url).includes('api.hyperliquid.xyz')) {
      const body = JSON.parse(opts.body)
      if (body.type === 'metaAndAssetCtxs') {
        return new Response(JSON.stringify([{ universe: [{ name: 'BTC' }] }, []]))
      }
      if (body.type === 'l2Book') {
        return new Response(JSON.stringify({ coin: 'BTC', levels: [
          [{ px: '60000', sz: '1.5', n: 1 }],
          [{ px: '60002', sz: '2.0', n: 1 }],
        ] }))
      }
    }
    throw new Error(`unexpected fetch ${url}`)
  }
  t.after(() => { globalThis.fetch = orig })
  const { request, path } = get('/api/market/crypto/orderbook/BTC-USD')
  const res = await handleMarketRequest(request, path)
  assert.equal(res.status, 200)
  const book = await res.json()
  assert.equal(book.symbol, 'BTC')
  assert.deepEqual(book.bids[0], [60000, 1.5])
  assert.deepEqual(book.asks[0], [60002, 2.0])
  assert.equal(book.spread, 2)
})

test('provider failure surfaces as a 502 problem', async (t) => {
  const orig = globalThis.fetch
  globalThis.fetch = async () => { throw new Error('offline') }
  t.after(() => { globalThis.fetch = orig })
  const { request, path } = get('/api/market/news')
  const res = await handleMarketRequest(request, path)
  assert.equal(res.status, 502)
  const body = await res.json()
  assert.ok(body.detail)
})

test('crypto stream emits quote events over SSE', async (t) => {
  const orig = globalThis.fetch
  let calls = 0
  globalThis.fetch = async (url, opts) => {
    const body = JSON.parse(opts.body)
    calls += 1
    if (body.type === 'metaAndAssetCtxs') {
      return new Response(JSON.stringify([
        { universe: [{ name: 'BTC' }] },
        [{ markPx: '60000', prevDayPx: '59000', dayNtlVlm: '1e9', openInterest: '500', funding: '0.0001' }],
      ]))
    }
    if (body.type === 'l2Book') {
      return new Response(JSON.stringify({ levels: [[{ px: '1', sz: '1' }], [{ px: '2', sz: '1' }]] }))
    }
    if (body.type === 'candleSnapshot') {
      return new Response(JSON.stringify([{ t: 1, o: 1, h: 2, l: 1, c: 2, v: 10 }]))
    }
    throw new Error('unexpected')
  }
  t.after(() => { globalThis.fetch = orig })
  const { request, path } = get('/api/market/crypto/stream/BTC')
  const res = await handleMarketRequest(request, path)
  assert.equal(res.status, 200)
  assert.match(res.headers.get('content-type'), /text\/event-stream/)
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let text = ''
  const deadline = Date.now() + 8000
  while (!text.includes('event: quote') && Date.now() < deadline) {
    const { value } = await reader.read()
    if (value) text += decoder.decode(value)
  }
  await reader.cancel()
  assert.match(text, /event: quote/)
  assert.match(text, /"coin":"BTC"/)
  assert.ok(calls > 0)
})
