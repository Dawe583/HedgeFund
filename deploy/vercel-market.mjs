// Live market data for the hosted dashboard's desk tab.
//
// The Vercel deployment serves a read-only Blob snapshot whose keys are fixed
// paths, so every parameterized /api/market/* route (search, history, options,
// macro, news, …) used to 404 there. This module answers those routes live
// from the same keyless public sources the paper host uses — Yahoo, Stooq,
// Nasdaq, TradingView, FRED, ECB, CoinGecko, Forex Factory, FINRA, SEC EDGAR
// and RSS — plus Hyperliquid for everything crypto (quotes, candles, the L2
// order book and the real-time SSE stream), since Binance is geo-blocked
// from cloud egress.
//
// One handler: handleMarketRequest(request, path) -> Response. JSON payloads
// match the frontend's desk wire types (src/api/market.ts); the SSE route
// streams text/event-stream.

const NO_STORE = 'private, no-store'
const UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36'
const SEC_UA = 'AurelioDesk hedgefund@localhost'
const TIMEOUT_MS = 12_000
const STREAM_MS = 270_000
const HL_INFO = 'https://api.hyperliquid.xyz/info'

class ProviderError extends Error {}

function problem(status, detail) {
  return Response.json({ detail }, { status, headers: { 'Cache-Control': NO_STORE } })
}

function json(data, headers = {}) {
  return Response.json(data, {
    headers: { 'Cache-Control': NO_STORE, 'X-Content-Type-Options': 'nosniff', ...headers },
  })
}

// ---------------------------------------------------------------------------
// TTL cache (per warm lambda instance, like OpenTerminal's process cache)
// ---------------------------------------------------------------------------

const cache = new Map()

async function cached(key, ttlMs, fn) {
  const now = Date.now()
  const hit = cache.get(key)
  if (hit && now - hit.at < ttlMs) return hit.value
  const value = await fn()
  cache.set(key, { at: now, value })
  if (cache.size > 400) cache.clear()
  return value
}

async function withFallback(providers) {
  const errors = []
  for (const [name, fn] of providers) {
    try {
      return await fn()
    } catch (e) {
      errors.push(`${name}: ${e?.message ?? e}`)
    }
  }
  throw new ProviderError(errors.join('; ') || 'no providers')
}

// ---------------------------------------------------------------------------
// HTTP plumbing
// ---------------------------------------------------------------------------

async function httpGet(url, headers = {}) {
  const res = await fetch(url, {
    headers: { 'User-Agent': UA, Accept: 'application/json', ...headers },
    signal: AbortSignal.timeout(TIMEOUT_MS),
    redirect: 'follow',
  })
  return res
}

async function getJson(url, headers = {}) {
  const res = await httpGet(url, headers)
  if (res.status !== 200) throw new ProviderError(`http ${res.status} for ${url}`)
  return res.json()
}

async function getText(url, headers = {}) {
  const res = await httpGet(url, headers)
  if (res.status !== 200) throw new ProviderError(`http ${res.status} for ${url}`)
  return res.text()
}

async function postJson(url, body, headers = {}) {
  const res = await fetch(url, {
    method: 'POST',
    headers: { 'User-Agent': UA, 'Content-Type': 'application/json', Accept: 'application/json', ...headers },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(TIMEOUT_MS),
  })
  if (res.status !== 200) throw new ProviderError(`http ${res.status} for ${url}`)
  return res.json()
}

const num = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : null)

// ---------------------------------------------------------------------------
// Yahoo (crumb session for v7, v8 chart works without)
// ---------------------------------------------------------------------------

let yahooSession = null // { cookie, crumb, at }
let yahooFailedUntil = 0
let yahooCooldownUntil = 0

async function yahooCrumb() {
  if (yahooSession && Date.now() - yahooSession.at < 30 * 60 * 1000) return yahooSession
  if (Date.now() < yahooFailedUntil) throw new ProviderError('yahoo: crumb fetch failed (cached)')
  try {
    const res = await fetch('https://fc.yahoo.com/', {
      headers: { 'User-Agent': UA }, redirect: 'manual', signal: AbortSignal.timeout(TIMEOUT_MS),
    })
    const cookie = (res.headers.get('set-cookie') || '').split(';')[0]
    if (!cookie) throw new ProviderError('yahoo: no session cookie')
    const crumbRes = await fetch('https://query2.finance.yahoo.com/v1/test/getcrumb', {
      headers: { 'User-Agent': UA, Cookie: cookie }, signal: AbortSignal.timeout(TIMEOUT_MS),
    })
    const crumb = (await crumbRes.text()).trim()
    if (crumbRes.status !== 200 || !crumb || crumb.includes('<')) throw new ProviderError('yahoo: crumb fetch failed')
    yahooSession = { cookie, crumb, at: Date.now() }
    return yahooSession
  } catch (e) {
    yahooFailedUntil = Date.now() + 60_000
    throw e
  }
}

async function yahooFetch(url, withCrumb = false) {
  if (Date.now() < yahooCooldownUntil) throw new ProviderError('yahoo rate-limited (cooling down)')
  const headers = { 'User-Agent': UA, Accept: 'application/json' }
  let full = url
  if (withCrumb) {
    const session = await yahooCrumb()
    headers.Cookie = session.cookie
    full += (url.includes('?') ? '&' : '?') + 'crumb=' + session.crumb
  }
  const res = await fetch(full, { headers, signal: AbortSignal.timeout(TIMEOUT_MS) })
  if (res.status === 429) {
    yahooCooldownUntil = Date.now() + 30_000
    throw new ProviderError('yahoo 429')
  }
  if (withCrumb && (res.status === 401 || res.status === 403)) yahooSession = null
  if (res.status !== 200) throw new ProviderError(`yahoo ${res.status} for ${url}`)
  return res.json()
}

function yahooQuoteRow(r) {
  return {
    symbol: r.symbol ?? null,
    name: r.longName || r.shortName || null,
    price: num(r.regularMarketPrice),
    change: num(r.regularMarketChange),
    changePercent: num(r.regularMarketChangePercent),
    open: num(r.regularMarketOpen),
    high: num(r.regularMarketDayHigh),
    low: num(r.regularMarketDayLow),
    previousClose: num(r.regularMarketPreviousClose),
    bid: num(r.bid),
    ask: num(r.ask),
    volume: num(r.regularMarketVolume),
    avgVolume: num(r.averageDailyVolume3Month),
    marketCap: num(r.marketCap),
    pe: num(r.trailingPE),
    eps: num(r.epsTrailingTwelveMonths),
    dividendYield: num(r.trailingAnnualDividendYield),
    week52High: num(r.fiftyTwoWeekHigh),
    week52Low: num(r.fiftyTwoWeekLow),
    beta: num(r.beta),
    sharesOutstanding: num(r.sharesOutstanding),
    currency: r.currency ?? null,
    exchange: r.fullExchangeName || r.exchange || null,
    marketState: r.marketState ?? null,
    time: r.regularMarketTime ? new Date(r.regularMarketTime * 1000).toISOString() : null,
    source: 'yahoo',
  }
}

function emptyQuote(symbol, source = '') {
  return { ...yahooQuoteRow({}), symbol, source }
}

async function yahooQuotes(symbols) {
  const url = 'https://query1.finance.yahoo.com/v7/finance/quote?symbols=' + encodeURIComponent(symbols.join(','))
  const body = await yahooFetch(url, true)
  return (body?.quoteResponse?.result ?? []).map(yahooQuoteRow)
}

async function yahooChartQuote(symbol) {
  const body = await yahooFetch(`https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(symbol)}?range=1d&interval=1d`)
  const meta = body?.chart?.result?.[0]?.meta
  if (!meta) throw new ProviderError(`yahoo chart: no meta for ${symbol}`)
  const price = num(meta.regularMarketPrice)
  const prev = num(meta.chartPreviousClose ?? meta.previousClose)
  return {
    ...emptyQuote(meta.symbol || symbol, 'yahoo-chart'),
    name: meta.longName || meta.shortName || null,
    price,
    change: price != null && prev != null ? price - prev : null,
    changePercent: price != null && prev ? ((price - prev) / prev) * 100 : null,
    high: num(meta.regularMarketDayHigh),
    low: num(meta.regularMarketDayLow),
    previousClose: prev,
    volume: num(meta.regularMarketVolume),
    week52High: num(meta.fiftyTwoWeekHigh),
    week52Low: num(meta.fiftyTwoWeekLow),
    currency: meta.currency ?? null,
    exchange: meta.fullExchangeName || meta.exchangeName || null,
    time: meta.regularMarketTime ? new Date(meta.regularMarketTime * 1000).toISOString() : null,
  }
}

async function yahooHistory(symbol, range, interval) {
  const url = `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(symbol)}?range=${range}&interval=${interval}&includePrePost=false`
  const body = await yahooFetch(url)
  const result = body?.chart?.result?.[0]
  if (!result) throw new ProviderError(`yahoo: no chart data for ${symbol}`)
  const ts = result.timestamp ?? []
  const q = result.indicators?.quote?.[0] ?? {}
  const candles = []
  for (let i = 0; i < ts.length; i++) {
    const [o, h, l, c] = [q.open?.[i], q.high?.[i], q.low?.[i], q.close?.[i]]
    if (o == null || h == null || l == null || c == null) continue
    candles.push({ time: ts[i], open: o, high: h, low: l, close: c, volume: q.volume?.[i] ?? 0 })
  }
  return candles
}

async function yahooSearch(query) {
  const url = `https://query2.finance.yahoo.com/v1/finance/search?q=${encodeURIComponent(query)}&quotesCount=12&newsCount=0`
  const body = await yahooFetch(url)
  return (body?.quotes ?? [])
    .filter((r) => r.symbol)
    .map((r) => ({
      symbol: r.symbol,
      name: r.longname || r.shortname || r.symbol,
      type: r.quoteType || r.typeDisp || '',
      exchange: r.exchDisp || r.exchange || '',
      region: null,
    }))
}

async function yahooOptions(symbol, date) {
  let url = `https://query2.finance.yahoo.com/v7/finance/options/${encodeURIComponent(symbol)}`
  if (date) url += `?date=${date}`
  const body = await yahooFetch(url, true)
  const result = body?.optionChain?.result?.[0]
  if (!result) throw new ProviderError(`yahoo: no option chain for ${symbol}`)
  const chain = result.options?.[0] ?? {}
  const pick = (o) => ({
    contractSymbol: o.contractSymbol ?? `${symbol}${o.strike}`,
    strike: num(o.strike),
    lastPrice: num(o.lastPrice),
    bid: num(o.bid),
    ask: num(o.ask),
    volume: num(o.volume),
    openInterest: num(o.openInterest),
    impliedVolatility: num(o.impliedVolatility),
    inTheMoney: o.inTheMoney == null ? null : Boolean(o.inTheMoney),
  })
  const expirations = (result.expirationDates ?? [])
    .map((d) => new Date(d * 1000).toISOString().slice(0, 10))
  const selected = chain.expirationDate ? new Date(chain.expirationDate * 1000).toISOString().slice(0, 10) : null
  return {
    expirations,
    expiration: selected,
    underlyingPrice: num(result.quote?.regularMarketPrice),
    calls: (chain.calls ?? []).map(pick),
    puts: (chain.puts ?? []).map(pick),
  }
}

// ---------------------------------------------------------------------------
// Stooq daily CSV
// ---------------------------------------------------------------------------

const STOOQ_INDEX_ALIASES = {
  '^gspc': '^spx', '^spx': '^spx', '^ndx': '^ndx', '^dji': '^dji', '^vix': '^vix',
  '^rut': '^rut', '^gdaxi': '^dax', '^dax': '^dax', '^ftse': '^ukx', '^ukx': '^ukx',
  '^fchi': '^cac', '^cac': '^cac', '^stoxx50e': '^sx5e', '^sx5e': '^sx5e',
  '^n225': '^nkx', '^nkx': '^nkx', '^hsi': '^hsi',
}

function stooqSymbol(symbol) {
  const s = symbol.toLowerCase()
  if (STOOQ_INDEX_ALIASES[s]) return STOOQ_INDEX_ALIASES[s]
  if (s.startsWith('^') || s.includes('.') || s.includes('=') || s.includes('-')) return s
  return `${s}.us`
}

async function stooqHistory(symbol) {
  const text = await getText(`https://stooq.com/q/d/l/?s=${stooqSymbol(symbol)}&i=d`)
  const lines = text.trim().split('\n')
  if (lines.length < 2 || !lines[0].startsWith('Date')) throw new ProviderError(`stooq: no data for ${symbol}`)
  const candles = []
  for (const line of lines.slice(1)) {
    const p = line.split(',')
    if (p.length < 6) continue
    const t = Math.floor(new Date(`${p[0]}T00:00:00Z`).getTime() / 1000)
    const close = parseFloat(p[4])
    if (!Number.isFinite(t) || !Number.isFinite(close)) continue
    candles.push({ time: t, open: parseFloat(p[1]), high: parseFloat(p[2]), low: parseFloat(p[3]), close, volume: parseFloat(p[5] || '0') })
  }
  return candles
}

async function stooqQuote(symbol) {
  const text = await getText(`https://stooq.com/q/l/?s=${stooqSymbol(symbol)}&f=sd2t2ohlcv&h&e=csv`)
  const lines = text.trim().split('\n')
  if (lines.length < 2) throw new ProviderError('stooq: empty quote')
  const p = lines[1].split(',')
  if (p.length < 8) throw new ProviderError(`stooq: bad row for ${symbol}`)
  const price = parseFloat(p[6])
  if (!Number.isFinite(price)) throw new ProviderError(`stooq: no quote for ${symbol}`)
  const f = (v) => (v && Number.isFinite(parseFloat(v)) ? parseFloat(v) : null)
  return {
    ...emptyQuote(symbol.toUpperCase(), 'stooq'),
    name: p[0],
    price,
    open: f(p[3]),
    high: f(p[4]),
    low: f(p[5]),
    volume: f(p[7]),
  }
}

// ---------------------------------------------------------------------------
// Nasdaq public API
// ---------------------------------------------------------------------------

const NASDAQ_HEADERS = {
  'User-Agent': UA,
  Accept: 'application/json',
  Origin: 'https://www.nasdaq.com',
  Referer: 'https://www.nasdaq.com/',
}
const NASDAQ_KNOWN_ETFS = new Set(['SPY', 'DIA', 'QQQ', 'GLD', 'USO', 'UUP', 'IWM', 'VTI', 'TLT', 'FEZ', 'IEUR', 'EWG', 'EWU', 'EWQ', 'EWI'])
const nasdaqAssetClass = new Map()

async function nasdaqFetch(url) {
  const body = await getJson(url, NASDAQ_HEADERS)
  const data = body?.data
  if (data == null) throw new ProviderError(`nasdaq: no data for ${url}`)
  return data
}

const nasdaqMoney = (s) => {
  if (typeof s !== 'string') return null
  const v = parseFloat(s.replace(/[$,]/g, ''))
  return Number.isFinite(v) ? v : null
}

async function nasdaqClassFor(symbol) {
  const sym = symbol.toUpperCase()
  if (nasdaqAssetClass.has(sym)) return nasdaqAssetClass.get(sym)
  try {
    const rows = await nasdaqFetch(`https://api.nasdaq.com/api/autocomplete/slookup/10?search=${encodeURIComponent(symbol)}&limit=10`)
    const match = (rows ?? []).find((r) => String(r.symbol ?? '').toUpperCase() === sym)
    if (match) {
      const klass = String(match.asset ?? '').toUpperCase() === 'ETF' ? 'etf' : 'stocks'
      nasdaqAssetClass.set(sym, klass)
      return klass
    }
  } catch { /* class lookup is best-effort */ }
  return NASDAQ_KNOWN_ETFS.has(sym) ? 'etf' : 'stocks'
}

async function nasdaqQuote(symbol) {
  const klass = await nasdaqClassFor(symbol)
  const info = await nasdaqFetch(`https://api.nasdaq.com/api/quote/${encodeURIComponent(symbol)}/info?assetclass=${klass}`)
  let summary = {}
  try {
    summary = await nasdaqFetch(`https://api.nasdaq.com/api/quote/${encodeURIComponent(symbol)}/summary?assetclass=${klass}`)
  } catch { /* summary is best-effort */ }
  const val = (k) => nasdaqMoney(summary?.summaryData?.[k]?.value)
  const price = nasdaqMoney(info?.primaryData?.lastSalePrice)
  const prev = val('PreviousClose')
  return {
    ...emptyQuote(symbol.toUpperCase(), 'nasdaq'),
    name: (info?.companyName || symbol).split(' Common Stock')[0],
    price,
    change: price != null && prev != null ? price - prev : null,
    changePercent: price != null && prev ? ((price - prev) / prev) * 100 : null,
    previousClose: prev,
    open: val('Open'),
    high: val('High'),
    low: val('Low'),
    volume: val('Volume'),
    marketCap: val('MarketCap'),
  }
}

const NASDAQ_RANGE_DAYS = { '1D': 5, '5D': 10, '1M': 35, '3M': 100, '6M': 190, YTD: 400, '1Y': 400, '5Y': 1900, MAX: 7300 }

async function nasdaqHistory(symbol, rangeKey) {
  const days = NASDAQ_RANGE_DAYS[rangeKey] ?? 190
  const to = new Date()
  const from = new Date(to.getTime() - days * 86400_000)
  const klass = await nasdaqClassFor(symbol)
  const data = await nasdaqFetch(
    `https://api.nasdaq.com/api/quote/${encodeURIComponent(symbol)}/chart?assetclass=${klass}` +
    `&fromdate=${from.toISOString().slice(0, 10)}&todate=${to.toISOString().slice(0, 10)}`,
  )
  const candles = []
  for (const p of data?.chart ?? []) {
    const z = p.z ?? {}
    const [o, h, l, c] = [z.open, z.high, z.low, z.close].map(nasdaqMoney)
    if (o == null || h == null || l == null || c == null) continue
    candles.push({ time: Math.floor((p.x ?? 0) / 1000), open: o, high: h, low: l, close: c, volume: nasdaqMoney(z.volume) ?? 0 })
  }
  if (!candles.length) throw new ProviderError(`nasdaq: no chart for ${symbol}`)
  return candles
}

async function nasdaqOptions(symbol, expiry) {
  const to = new Date(Date.now() + 60 * 86400_000).toISOString().slice(0, 10)
  const from = new Date().toISOString().slice(0, 10)
  const data = await nasdaqFetch(
    `https://api.nasdaq.com/api/quote/${encodeURIComponent(symbol)}/option-chain?assetclass=stocks&limit=2000&fromdate=${from}&todate=${to}`,
  )
  const rows = (data?.table?.rows ?? []).filter((r) => r.strike)
  const dates = [...new Set(rows.map((r) => r.expiryDate).filter(Boolean))].sort()
  const selected = dates.includes(expiry) ? expiry : dates[0] ?? null
  const sel = rows.filter((r) => r.expiryDate === selected)
  const n = (s) => (typeof s === 'string' && s !== '--' ? nasdaqMoney(s) : null)
  const side = (r, p) => ({
    contractSymbol: `${symbol} ${selected} ${r.strike}${p === 'c' ? 'C' : 'P'}`,
    strike: n(r.strike),
    lastPrice: n(r[`${p}_Last`]),
    bid: n(r[`${p}_Bid`]),
    ask: n(r[`${p}_Ask`]),
    volume: n(r[`${p}_Volume`]),
    openInterest: n(r[`${p}_Openinterest`]),
    impliedVolatility: null,
    inTheMoney: Boolean(r[`${p}_colour`]),
  })
  const m = /\$([\d.,]+)/.exec(String(data?.lastTrade ?? ''))
  return {
    expirations: dates,
    expiration: selected,
    underlyingPrice: m ? parseFloat(m[1].replace(/,/g, '')) : null,
    calls: sel.map((r) => side(r, 'c')),
    puts: sel.map((r) => side(r, 'p')),
  }
}

async function nasdaqEarningsSurprise(symbol) {
  const data = await nasdaqFetch(`https://api.nasdaq.com/api/company/${encodeURIComponent(symbol)}/earnings-surprise`)
  const rows = data?.earningsSurpriseTable?.rows ?? []
  const out = []
  for (const r of rows) {
    const parts = String(r.dateReported ?? '').split('/').map((x) => parseInt(x, 10))
    if (parts.length !== 3 || parts.some((x) => !Number.isFinite(x))) continue
    const [mo, d, y] = parts
    out.push({
      date: new Date(Date.UTC(y, mo - 1, d)).toISOString().slice(0, 10),
      epsActual: r.eps == null ? null : nasdaqMoney(String(r.eps)),
      epsEstimate: r.consensusForecast == null ? null : nasdaqMoney(String(r.consensusForecast)),
      surprisePercent: r.percentageSurprise == null ? null : nasdaqMoney(String(r.percentageSurprise)),
      _reported: Math.floor(Date.UTC(y, mo - 1, d) / 1000),
    })
  }
  return out
}

// ---------------------------------------------------------------------------
// TradingView scanner
// ---------------------------------------------------------------------------

const TV_HEADERS = {
  'User-Agent': UA,
  Referer: 'https://www.tradingview.com/',
  Origin: 'https://www.tradingview.com',
}

async function tvSearch(query) {
  const body = await getJson(
    `https://symbol-search.tradingview.com/symbol_search/?text=${encodeURIComponent(query)}&hl=1&exchange=&lang=en&search_type=undefined&domain=production`,
    TV_HEADERS,
  )
  const rows = Array.isArray(body) ? body : body?.symbols ?? []
  return rows
    .filter((r) => r.symbol)
    .slice(0, 12)
    .map((r) => ({
      symbol: r.symbol,
      name: r.description || r.symbol,
      type: r.type || '',
      exchange: r.exchange || '',
      region: null,
    }))
}

function tvScanRows(body, market) {
  const rows = []
  for (const r of body?.data ?? []) {
    const [name, close, change, cap, sector, vol, exchOrCcy] = r.d
    const symbol = r.s.split(':')[1]
    if (!symbol) continue
    if (!market && exchOrCcy === 'OTC') continue
    rows.push({
      symbol,
      name: name || symbol,
      price: num(close),
      changePercent: num(change),
      marketCap: num(cap),
      sector: sector || 'Other',
      volume: num(vol),
      exchange: market ? market.exchange : exchOrCcy || '',
      _currency: market ? exchOrCcy || null : null,
    })
  }
  return rows
}

async function tvUsScan(limit = 1500) {
  const body = await postJson('https://scanner.tradingview.com/america/scan', {
    columns: ['description', 'close', 'change', 'market_cap_basic', 'sector', 'volume', 'exchange'],
    filter: [
      { left: 'type', operation: 'equal', right: 'stock' },
      { left: 'typespecs', operation: 'has', right: ['common'] },
    ],
    sort: { sortBy: 'market_cap_basic', sortOrder: 'desc' },
    range: [0, limit],
  }, TV_HEADERS)
  return tvScanRows(body, null)
}

const TV_EUROPE_MARKETS = [
  { region: 'uk', exchange: 'LSE', country: 'United Kingdom' },
  { region: 'germany', exchange: 'XETR', country: 'Germany' },
  { region: 'france', exchange: 'EURONEXT', country: 'France' },
  { region: 'netherlands', exchange: 'EURONEXT', country: 'Netherlands' },
  { region: 'switzerland', exchange: 'SIX', country: 'Switzerland' },
  { region: 'italy', exchange: 'MIL', country: 'Italy' },
  { region: 'spain', exchange: 'BME', country: 'Spain' },
  { region: 'sweden', exchange: 'OMXSTO', country: 'Sweden' },
  { region: 'belgium', exchange: 'EURONEXT', country: 'Belgium' },
]

async function tvEuropeScan(limit = 1500) {
  const rows = []
  for (const m of TV_EUROPE_MARKETS) {
    try {
      const body = await postJson(`https://scanner.tradingview.com/${m.region}/scan`, {
        columns: ['description', 'close', 'change', 'market_cap_basic', 'sector', 'volume', 'fundamental_currency_code'],
        filter: [
          { left: 'type', operation: 'equal', right: 'stock' },
          { left: 'typespecs', operation: 'has', right: ['common'] },
          { left: 'country', operation: 'equal', right: m.country },
          { left: 'exchange', operation: 'equal', right: m.exchange },
        ],
        sort: { sortBy: 'market_cap_basic', sortOrder: 'desc' },
        range: [0, 300],
      }, TV_HEADERS)
      rows.push(...tvScanRows(body, m))
    } catch { /* one market down keeps the rest */ }
  }
  rows.sort((a, b) => (b.marketCap ?? 0) - (a.marketCap ?? 0))
  return rows.slice(0, limit)
}

async function tvEarningsCalendar(days = 14) {
  const body = await postJson('https://scanner.tradingview.com/america/scan', {
    columns: ['name', 'description', 'earnings_release_next_date', 'earnings_per_share_forecast_next_fq', 'total_revenue_yoy_growth'],
    filter: [
      { left: 'type', operation: 'equal', right: 'stock' },
      { left: 'typespecs', operation: 'has', right: ['common'] },
      { left: 'earnings_release_next_date', operation: 'egreater', right: Math.floor(Date.now() / 1000) - 86400 },
      { left: 'earnings_release_next_date', operation: 'less', right: Math.floor(Date.now() / 1000) + days * 86400 },
    ],
    sort: { sortBy: 'market_cap_basic', sortOrder: 'desc' },
    range: [0, 60],
  }, TV_HEADERS)
  return (body?.data ?? [])
    .map((r) => {
      const [symbol, company, date, eps, _rev] = r.d
      return {
        symbol: symbol || r.s.split(':')[1],
        company: company || null,
        date: date ? new Date(date * 1000).toISOString().slice(0, 10) : null,
        epsEstimate: num(eps),
        revenueEstimate: null,
      }
    })
    .filter((e) => e.date)
}

// ---------------------------------------------------------------------------
// FRED / ECB
// ---------------------------------------------------------------------------

async function fredSeries(seriesId, lastN = 260) {
  const text = await getText(`https://fred.stlouisfed.org/graph/fredgraph.csv?id=${seriesId}`)
  const points = []
  for (const line of text.trim().split('\n').slice(1)) {
    const [date, raw] = line.split(',')
    const value = parseFloat(raw)
    if (date && Number.isFinite(value)) points.push({ date, value })
  }
  return points.slice(-lastN)
}

async function fredLatest(seriesId) {
  const points = await fredSeries(seriesId, 5)
  return points[points.length - 1] ?? null
}

async function ecbSeries(flowRef, key, lastN = 260) {
  const url = `https://data-api.ecb.europa.eu/service/data/${flowRef}/${key}?format=csvdata&lastNObservations=${lastN}`
  const text = await getText(url)
  const lines = text.trim().split('\n')
  if (lines.length < 2) return []
  const header = lines[0].split(',')
  const ti = header.indexOf('TIME_PERIOD')
  const vi = header.indexOf('OBS_VALUE')
  if (ti < 0 || vi < 0) return []
  const points = []
  for (const line of lines.slice(1)) {
    const cols = line.split(',')
    const date = cols[ti]
    const value = parseFloat(cols[vi])
    if (date && Number.isFinite(value)) points.push({ date, value })
  }
  return points.slice(-lastN)
}

async function ecbLatest(flowRef, key) {
  const points = await ecbSeries(flowRef, key, 5)
  return points[points.length - 1] ?? null
}

// ---------------------------------------------------------------------------
// Hyperliquid (quotes, candles, L2 book, live stream) + CoinGecko
// ---------------------------------------------------------------------------

const HL_NAMES = {
  BTC: 'Bitcoin', ETH: 'Ethereum', SOL: 'Solana', BNB: 'BNB', XRP: 'XRP', ADA: 'Cardano',
  DOGE: 'Dogecoin', AVAX: 'Avalanche', DOT: 'Polkadot', LINK: 'Chainlink', LTC: 'Litecoin',
  MATIC: 'Polygon', HYPE: 'Hyperliquid',
}

// "BTC-USD", "BTCUSD", "BTCUSDT", "BTC" -> "BTC"
function toCoin(symbol) {
  let s = decodeURIComponent(String(symbol)).trim().toUpperCase()
  s = s.replace(/-PERP$/, '').replace(/-USD$/, '').replace(/USDT$/, '').replace(/USD$/, '')
  return /^[A-Z0-9]{1,15}$/.test(s) ? s : null
}

async function hlInfo(body) {
  const res = await fetch(HL_INFO, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'User-Agent': UA },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(TIMEOUT_MS),
  })
  if (res.status !== 200) throw new ProviderError(`hyperliquid ${res.status}`)
  return res.json()
}

async function hlMetaCtxs() {
  const [meta, ctxs] = await hlInfo({ type: 'metaAndAssetCtxs' })
  return { universe: meta?.universe ?? [], ctxs: ctxs ?? [] }
}

async function hlCoin(symbol) {
  const coin = toCoin(symbol)
  if (!coin) throw new ProviderError(`unsupported crypto symbol ${symbol}`)
  const { universe } = await cached('hl:meta', 300_000, hlMetaCtxs)
  if (!universe.some((u) => u.name === coin)) throw new ProviderError(`hyperliquid: no perp ${coin}`)
  return coin
}

async function hlQuote(symbol) {
  const coin = await hlCoin(symbol)
  const { universe, ctxs } = await cached('hl:meta', 300_000, hlMetaCtxs)
  const idx = universe.findIndex((u) => u.name === coin)
  if (idx < 0) throw new ProviderError(`hyperliquid: no perp ${coin}`)
  const ctx = ctxs[idx] ?? {}
  const mark = parseFloat(ctx.markPx ?? '0')
  const prev = parseFloat(ctx.prevDayPx ?? '0')
  return {
    ...emptyQuote(coin, 'hyperliquid'),
    name: HL_NAMES[coin] ?? coin,
    price: Number.isFinite(mark) ? mark : null,
    change: prev ? mark - prev : null,
    changePercent: prev ? ((mark - prev) / prev) * 100 : null,
    previousClose: prev || null,
    bid: num(ctx.impactPxs?.[0] ? parseFloat(ctx.impactPxs[0]) : null),
    ask: num(ctx.impactPxs?.[1] ? parseFloat(ctx.impactPxs[1]) : null),
    volume: num(parseFloat(ctx.dayNtlVlm ?? 'NaN')),
    currency: 'USD',
    exchange: 'Hyperliquid',
    marketState: 'Open',
    time: new Date().toISOString(),
  }
}

const HL_RANGE = {
  '1D': { interval: '15m', bars: 96 },
  '5D': { interval: '1h', bars: 120 },
  '1M': { interval: '4h', bars: 180 },
  '3M': { interval: '12h', bars: 180 },
  '6M': { interval: '1d', bars: 180 },
  YTD: { interval: '1d', bars: 365 },
  '1Y': { interval: '1d', bars: 365 },
  '5Y': { interval: '1w', bars: 260 },
  MAX: { interval: '1w', bars: 400 },
}

async function hlHistory(symbol, rangeKey) {
  const coin = await hlCoin(symbol)
  const cfg = HL_RANGE[rangeKey] ?? HL_RANGE['6M']
  const end = Date.now()
  const spanMs = { '15m': 900_000, '1h': 3_600_000, '4h': 14_400_000, '12h': 43_200_000, '1d': 86_400_000, '1w': 604_800_000 }[cfg.interval]
  const body = await hlInfo({
    type: 'candleSnapshot',
    req: { coin, interval: cfg.interval, startTime: end - cfg.bars * spanMs, endTime: end },
  })
  const candles = (body ?? []).map((k) => ({
    time: Math.floor(k.t / 1000),
    open: parseFloat(k.o),
    high: parseFloat(k.h),
    low: parseFloat(k.l),
    close: parseFloat(k.c),
    volume: parseFloat(k.v ?? '0'),
  }))
  if (!candles.length) throw new ProviderError(`hyperliquid: no candles for ${coin}`)
  return candles
}

async function hlOrderBook(symbol) {
  const coin = await hlCoin(symbol)
  const body = await hlInfo({ type: 'l2Book', coin })
  const levels = body?.levels ?? [[], []]
  const bids = (levels[0] ?? []).map((l) => [parseFloat(l.px), parseFloat(l.sz)])
  const asks = (levels[1] ?? []).map((l) => [parseFloat(l.px), parseFloat(l.sz)])
  const bestBid = bids[0]?.[0]
  const bestAsk = asks[0]?.[0]
  const spread = bestBid != null && bestAsk != null ? bestAsk - bestBid : null
  return {
    symbol: coin,
    bids,
    asks,
    spread,
    spreadPercent: spread != null && bestBid ? (spread / bestBid) * 100 : null,
  }
}

async function coinGeckoMarkets(perPage = 50) {
  const url = `https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&order=market_cap_desc&per_page=${perPage}&page=1&sparkline=true&price_change_percentage=24h`
  const rows = await getJson(url)
  return (rows ?? []).map((r) => ({
    id: r.id,
    symbol: (r.symbol ?? '').toUpperCase(),
    name: r.name,
    price: r.current_price,
    changePercent24H: num(r.price_change_percentage_24h),
    marketCap: num(r.market_cap),
    volume24h: num(r.total_volume),
    rank: r.market_cap_rank ?? null,
    sparkline: r.sparkline_in_7d?.price ?? [],
  }))
}

async function hlMarkets() {
  const { universe, ctxs } = await hlMetaCtxs()
  const rows = universe
    .map((u, i) => {
      const ctx = ctxs[i] ?? {}
      const mark = parseFloat(ctx.markPx ?? '0')
      const prev = parseFloat(ctx.prevDayPx ?? '0')
      return {
        id: u.name,
        symbol: u.name,
        name: HL_NAMES[u.name] ?? u.name,
        price: Number.isFinite(mark) ? mark : null,
        changePercent24H: prev ? ((mark - prev) / prev) * 100 : null,
        marketCap: null,
        volume24h: num(parseFloat(ctx.dayNtlVlm ?? 'NaN')),
        rank: null,
        sparkline: [],
      }
    })
    .filter((r) => r.price)
  rows.sort((a, b) => (b.volume24h ?? 0) - (a.volume24h ?? 0))
  return rows.slice(0, 50)
}

async function coinGeckoGlobal() {
  const d = (await getJson('https://api.coingecko.com/api/v3/global'))?.data ?? {}
  return {
    totalMarketCap: d.total_market_cap?.usd ?? null,
    totalVolume24h: d.total_volume?.usd ?? null,
    btcDominance: d.market_cap_percentage?.btc ?? null,
    ethDominance: d.market_cap_percentage?.eth ?? null,
    marketCapChange24h: num(d.market_cap_change_percentage_24h_usd),
  }
}

// ---------------------------------------------------------------------------
// News (RSS)
// ---------------------------------------------------------------------------

function xmlText(block, tag) {
  const m = block.match(new RegExp(`<${tag}[^>]*>([\\s\\S]*?)</${tag}>`))
  if (!m) return null
  return m[1]
    .replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, '$1')
    .replace(/<[^>]+>/g, '')
    .replace(/&#(\d+);/g, (_, n) => String.fromCodePoint(Number(n)))
    .replace(/&amp;/g, '&').replace(/&lt;/g, '<').replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"').replace(/&apos;|&#39;/g, "'")
    .replace(/&nbsp;/g, ' ')
    .trim() || null
}

function parseRss(text, publisher, symbol) {
  const items = []
  for (const m of text.matchAll(/<item>([\s\S]*?)<\/item>/g)) {
    const block = m[1]
    const title = xmlText(block, 'title')
    const link = xmlText(block, 'link')
    if (!title || !link) continue
    items.push({
      title,
      link,
      publisher: xmlText(block, 'source') || publisher,
      publishedAt: (() => {
        const raw = xmlText(block, 'pubDate')
        const t = raw ? Date.parse(raw) : NaN
        return Number.isFinite(t) ? new Date(t).toISOString() : null
      })(),
      symbol,
    })
  }
  if (!items.length) throw new ProviderError('rss: no items')
  return items
}

async function symbolNews(symbol) {
  const text = await getText(`https://feeds.finance.yahoo.com/rss/2.0/headline?s=${encodeURIComponent(symbol)}&region=US&lang=en-US`, { Accept: 'application/rss+xml, text/xml' })
  return parseRss(text, 'Yahoo Finance', symbol)
}

async function topNews(query = 'stock market') {
  const text = await getText(`https://news.google.com/rss/search?q=${encodeURIComponent(query)}&hl=en-US&gl=US&ceid=US:en`, { Accept: 'application/rss+xml, text/xml' })
  return parseRss(text, 'Google News', null)
}

function newsDedupe(lists) {
  const seen = new Set()
  const out = []
  for (const items of lists) {
    for (const item of items) {
      const key = item.title.toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim().slice(0, 80)
      if (seen.has(key)) continue
      seen.add(key)
      out.push(item)
    }
  }
  out.sort((a, b) => String(b.publishedAt ?? '').localeCompare(String(a.publishedAt ?? '')))
  return out
}

// ---------------------------------------------------------------------------
// Econ calendar (Forex Factory weekly + FRED actuals)
// ---------------------------------------------------------------------------

const FF_MATCHERS = [
  { test: (t, c) => c === 'USD' && /federal funds rate/i.test(t), seriesId: 'DFEDTARU', kind: 'level', cadence: 'rate' },
  { test: (t, c) => c === 'EUR' && /main refinancing rate/i.test(t), seriesId: 'ECBMRRFR', kind: 'level', cadence: 'rate' },
  { test: (t, c) => c === 'EUR' && /deposit facility rate/i.test(t), seriesId: 'ECBDFR', kind: 'level', cadence: 'rate' },
  { test: (t, c) => c === 'USD' && /non-?farm employment change/i.test(t), seriesId: 'PAYEMS', kind: 'change', cadence: 'monthly' },
  { test: (t, c) => c === 'USD' && /^unemployment rate$/i.test(t), seriesId: 'UNRATE', kind: 'level', cadence: 'monthly' },
  { test: (t, c) => c === 'USD' && /^core cpi y\/y$/i.test(t), seriesId: 'CPILFESL', kind: 'yoy_pct', cadence: 'monthly' },
  { test: (t, c) => c === 'USD' && /^core cpi m\/m$/i.test(t), seriesId: 'CPILFESL', kind: 'mom_pct', cadence: 'monthly' },
  { test: (t, c) => c === 'USD' && /^cpi y\/y$/i.test(t), seriesId: 'CPIAUCSL', kind: 'yoy_pct', cadence: 'monthly' },
  { test: (t, c) => c === 'USD' && /^cpi m\/m$/i.test(t), seriesId: 'CPIAUCSL', kind: 'mom_pct', cadence: 'monthly' },
]

async function ffActualFor(title, country, eventDate) {
  if (eventDate.getTime() > Date.now()) return null
  const matcher = FF_MATCHERS.find((m) => m.test(title, country))
  if (!matcher) return null
  try {
    const points = await cached(`fred:${matcher.seriesId}`, 3600_000, () => fredSeries(matcher.seriesId, 24))
    if (!points?.length) return null
    const last = points[points.length - 1]
    const lastDate = new Date(`${last.date}T00:00:00Z`)
    if (matcher.cadence === 'rate') {
      if (lastDate.getTime() < eventDate.getTime() - 3 * 86400_000) return null
    } else {
      const ref = new Date(Date.UTC(eventDate.getUTCFullYear(), eventDate.getUTCMonth(), 1) - 86400_000)
      if (lastDate.getUTCFullYear() !== ref.getUTCFullYear() || lastDate.getUTCMonth() !== ref.getUTCMonth()) return null
    }
    if (matcher.kind === 'level') return `${last.value.toFixed(2)}%`
    const prev = points.length >= 2 ? points[points.length - 2] : null
    if (matcher.kind === 'change') return prev ? `${Math.round(last.value - prev.value)}K` : null
    if (matcher.kind === 'mom_pct') return prev ? `${(((last.value - prev.value) / prev.value) * 100).toFixed(1)}%` : null
    const yearAgo = [...points].reverse().find((p) => lastDate - new Date(`${p.date}T00:00:00Z`) >= 360 * 86400_000)
    return yearAgo ? `${(((last.value - yearAgo.value) / yearAgo.value) * 100).toFixed(1)}%` : null
  } catch {
    return null
  }
}

async function weeklyEconEvents() {
  const raw = await getJson('https://nfs.faireconomy.media/ff_calendar_thisweek.json', { 'User-Agent': 'Mozilla/5.0' })
  const events = []
  for (const e of Array.isArray(raw) ? raw : []) {
    const date = new Date(e.date)
    if (Number.isNaN(date.getTime())) continue
    events.push({
      title: e.title ?? '',
      country: e.country ?? '',
      date: date.toISOString(),
      impact: e.impact || 'Low',
      forecast: e.forecast || null,
      previous: e.previous || null,
      actual: await ffActualFor(e.title ?? '', e.country ?? '', date),
    })
  }
  events.sort((a, b) => a.date.localeCompare(b.date))
  return events
}

// ---------------------------------------------------------------------------
// FINRA short volume + SEC EDGAR insider
// ---------------------------------------------------------------------------

async function finraDay(dateStr) {
  const res = await httpGet(`https://cdn.finra.org/equity/regsho/daily/CNMSshvol${dateStr}.txt`)
  if (res.status !== 200) return null
  const text = await res.text()
  const out = {}
  for (const line of text.trim().split('\n').slice(1)) {
    const p = line.split('|')
    if (p.length < 5) continue
    const [date, symbol, sv, se, tv] = p
    const shortVolume = parseInt(sv, 10)
    const totalVolume = parseInt(tv, 10)
    if (!Number.isFinite(shortVolume) || !Number.isFinite(totalVolume)) continue
    out[symbol] = { date, shortVolume, shortExemptVolume: parseInt(se || '0', 10) || 0, totalVolume }
  }
  return out
}

async function finraShortVolume(symbol, daysBack = 10) {
  const rows = []
  const today = Date.now()
  for (let i = 0; i < 14 && rows.length < daysBack; i++) {
    const d = new Date(today - i * 86400_000)
    const stamp = d.toISOString().slice(0, 10).replace(/-/g, '')
    const day = await cached(`finra:${stamp}`, 6 * 3600_000, () => finraDay(stamp))
    const row = day?.[symbol]
    if (row) rows.push({ ...row, shortRatio: row.totalVolume ? row.shortVolume / row.totalVolume : 0 })
  }
  return rows
}

let edgarTickerMap = null

async function edgarFetch(url) {
  const res = await fetch(url, {
    headers: { 'User-Agent': SEC_UA, Accept: 'application/json' },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  })
  if (res.status !== 200) throw new ProviderError(`sec edgar ${res.status} for ${url}`)
  return res.json()
}

async function edgarCik(symbol) {
  if (!edgarTickerMap) {
    const data = await edgarFetch('https://www.sec.gov/files/company_tickers.json')
    edgarTickerMap = new Map(Object.values(data).map((r) => [String(r.ticker).toUpperCase(), String(r.cik_str).padStart(10, '0')]))
  }
  return edgarTickerMap.get(symbol.toUpperCase()) ?? null
}

async function edgarInsider(symbol, limit = 20) {
  const cik = await edgarCik(symbol)
  if (!cik) throw new ProviderError(`sec edgar: no CIK for ${symbol}`)
  const data = await edgarFetch(`https://data.sec.gov/submissions/CIK${cik}.json`)
  const recent = data?.filings?.recent ?? {}
  const forms = recent.form ?? []
  const out = []
  let seen = 0
  for (let i = 0; i < forms.length && seen < limit && out.length < limit; i++) {
    if (forms[i] !== '4') continue
    seen++
    const accession = (recent.accessionNumber?.[i] ?? '').replace(/-/g, '')
    const filename = (recent.primaryDocument?.[i] ?? '').split('/').pop()
    const filingDate = recent.filingDate?.[i]
    if (!accession || !filename) continue
    try {
      const res = await fetch(`https://www.sec.gov/Archives/edgar/data/${parseInt(cik, 10)}/${accession}/${filename}`, {
        headers: { 'User-Agent': SEC_UA }, signal: AbortSignal.timeout(TIMEOUT_MS),
      })
      if (res.status !== 200) continue
      const text = await res.text()
      const owner = /<reportingOwner>([\s\S]*?)<\/reportingOwner>/.exec(text)?.[1] ?? ''
      const rptName = xmlText(owner, 'rptOwnerName')
      const officerTitle = xmlText(owner, 'officerTitle')
      const role = officerTitle
        || (xmlText(owner, 'isDirector') === '1' || xmlText(owner, 'isDirector') === 'true' ? 'Director' : null)
        || (xmlText(owner, 'isTenPercentOwner') === '1' || xmlText(owner, 'isTenPercentOwner') === 'true' ? '10% owner' : null)
      for (const tm of text.matchAll(/<(?:nonDerivative|derivative)Transaction>([\s\S]*?)<\/(?:nonDerivative|derivative)Transaction>/g)) {
        const b = tm[1]
        const shares = parseFloat(xmlText(b, 'transactionShares')?.replace(/<[^>]+>/g, '') ?? xmlText(b, 'transactionShares') ?? 'NaN')
        const price = parseFloat(xmlText(b, 'transactionPricePerShare') ?? 'NaN')
        const code = xmlText(b, 'transactionCode')
        const owned = parseFloat(xmlText(b, 'sharesOwnedFollowingTransaction') ?? 'NaN')
        out.push({
          insider: rptName,
          role,
          type: code ?? xmlText(b, 'transactionAcquiredDisposedCode') ?? '',
          shares: Number.isFinite(shares) ? shares : 0,
          price: Number.isFinite(price) ? price : null,
          value: Number.isFinite(shares) && Number.isFinite(price) ? shares * price : null,
          date: xmlText(b, 'transactionDate') || filingDate,
          ownership: Number.isFinite(owned) ? String(Math.round(owned)) : null,
        })
      }
    } catch { /* one bad filing keeps the rest */ }
  }
  out.sort((a, b) => String(b.date).localeCompare(String(a.date)))
  return out.slice(0, limit)
}

// ---------------------------------------------------------------------------
// Quotes fan-out
// ---------------------------------------------------------------------------

function isCryptoSymbol(s) {
  const coin = toCoin(s)
  return Boolean(coin && (s.toUpperCase().includes('-USD') || s.toUpperCase().endsWith('USDT') || coin in HL_NAMES))
}

const isVix = (s) => ['VIX', '^VIX'].includes(s.toUpperCase())

async function vixQuote() {
  const points = await fredSeries('VIXCLS', 5)
  const latest = points[points.length - 1]
  if (!latest) throw new ProviderError('fred: no VIX')
  const prev = points.length >= 2 ? points[points.length - 2].value : null
  return {
    ...emptyQuote('^VIX', 'fred'),
    name: 'CBOE Volatility Index',
    price: latest.value,
    change: prev != null ? latest.value - prev : null,
    changePercent: prev ? ((latest.value - prev) / prev) * 100 : null,
    previousClose: prev,
    currency: 'USD',
    exchange: 'CBOE',
    time: latest.date,
  }
}

async function quotesFor(symbols) {
  const out = []
  const crypto = []
  const rest = []
  for (const s of symbols) (isCryptoSymbol(s) ? crypto : rest).push(s)
  for (const s of crypto) {
    try {
      out.push(await hlQuote(s))
    } catch { /* unknown coin skips */ }
  }
  const vix = rest.filter(isVix)
  const others = rest.filter((s) => !isVix(s))
  for (const s of vix) {
    try {
      out.push(await vixQuote())
    } catch { /* FRED down skips VIX */ }
  }
  if (others.length) {
    let missing = others
    try {
      const rows = await yahooQuotes(others)
      out.push(...rows)
      const got = new Set(rows.map((r) => r.symbol))
      missing = others.filter((s) => !got.has(s))
    } catch { /* fall through to per-symbol chain */ }
    for (const s of missing) {
      try {
        out.push(await yahooChartQuote(s))
      } catch {
        try {
          out.push(await stooqQuote(s))
        } catch {
          try {
            out.push(await nasdaqQuote(s))
          } catch { /* symbol has no provider */ }
        }
      }
    }
  }
  return out
}

const YAHOO_RANGES = {
  '1D': ['1d', '5m'], '5D': ['5d', '15m'], '1M': ['1mo', '1d'], '3M': ['3mo', '1d'],
  '6M': ['6mo', '1d'], YTD: ['ytd', '1d'], '1Y': ['1y', '1d'], '5Y': ['5y', '1wk'], MAX: ['max', '1mo'],
}

async function vixHistory() {
  const points = await fredSeries('VIXCLS', 365)
  return points.map((p) => ({
    time: Math.floor(new Date(`${p.date}T00:00:00Z`).getTime() / 1000),
    open: p.value, high: p.value, low: p.value, close: p.value, volume: 0,
  }))
}

async function historyFor(symbol, rangeKey) {
  if (isVix(symbol)) return vixHistory()
  if (isCryptoSymbol(symbol)) return hlHistory(symbol, rangeKey)
  const [range, interval] = YAHOO_RANGES[rangeKey] ?? YAHOO_RANGES['6M']
  return withFallback([
    ['yahoo', () => yahooHistory(symbol, range, interval)],
    ['nasdaq', () => nasdaqHistory(symbol, rangeKey)],
    ['stooq', () => stooqHistory(symbol)],
  ])
}

// ---------------------------------------------------------------------------
// Macro board
// ---------------------------------------------------------------------------

const US_YIELDS = [
  { id: 'DGS3MO', label: 'US 3M' },
  { id: 'DGS5', label: 'US 5Y' },
  { id: 'DGS10', label: 'US 10Y' },
  { id: 'DGS30', label: 'US 30Y' },
]
const US_INDEX_PROXIES = {
  SPY: 'S&P 500 (SPY)', DIA: 'Dow Jones (DIA)', QQQ: 'Nasdaq 100 (QQQ)', IWM: 'Russell 2000 (IWM)',
  GLD: 'Gold (GLD)', USO: 'WTI Crude (USO)', TLT: '20Y+ Treasury (TLT)', UUP: 'Dollar Index (UUP)',
}
const EU_YIELDS = [
  { flowRef: 'YC', key: 'B.U2.EUR.4F.G_N_A.SV_C_YM.SR_3M', label: 'EU 3M' },
  { flowRef: 'YC', key: 'B.U2.EUR.4F.G_N_A.SV_C_YM.SR_5Y', label: 'EU 5Y' },
  { flowRef: 'YC', key: 'B.U2.EUR.4F.G_N_A.SV_C_YM.SR_10Y', label: 'EU 10Y' },
  { flowRef: 'YC', key: 'B.U2.EUR.4F.G_N_A.SV_C_YM.SR_30Y', label: 'EU 30Y' },
]
const EU_POLICY = { flowRef: 'FM', key: 'D.U2.EUR.4F.KR.DFR.LEV', label: 'ECB deposit' }
const EU_INFLATION = { flowRef: 'ICP', key: 'M.U2.N.000000.4.ANR', label: 'HICP YoY' }
const EU_INDEX_PROXIES = {
  FEZ: 'Euro Stoxx 50 (FEZ)', IEUR: 'MSCI Europe (IEUR)', EWG: 'Germany (EWG)',
  EWU: 'UK (EWU)', EWQ: 'France (EWQ)', EWI: 'Italy (EWI)',
}
const EU_FX = {
  GBP: { flowRef: 'EXR', key: 'D.GBP.EUR.SP00.A' },
  SEK: { flowRef: 'EXR', key: 'D.SEK.EUR.SP00.A' },
  CHF: { flowRef: 'EXR', key: 'D.CHF.EUR.SP00.A' },
}

async function eurFxRates() {
  const rates = { EUR: 1 }
  for (const [ccy, s] of Object.entries(EU_FX)) {
    try {
      const pt = await cached(`ecb:fx:${ccy}`, 3600_000, () => ecbLatest(s.flowRef, s.key))
      if (pt) rates[ccy] = pt.value
    } catch { /* missing fx leg */ }
  }
  return rates
}

async function marketRows(market) {
  if (market === 'eu') {
    return cached('marketscan:eu', 300_000, async () => {
      const rows = await tvEuropeScan(1500)
      const fx = await eurFxRates()
      for (const r of rows) {
        const rate = fx[r._currency] ?? null
        if (rate && r.marketCap) r.marketCap = r.marketCap / rate
        delete r._currency
      }
      return rows
    })
  }
  return cached('marketscan:us', 180_000, async () => {
    const rows = await tvUsScan(1500)
    for (const r of rows) delete r._currency
    return rows
  })
}

async function macroBoard(region) {
  if (region === 'eu') {
    const yields = []
    for (const s of EU_YIELDS) {
      try {
        const pt = await cached(`ecb:${s.key}`, 300_000, () => ecbLatest(s.flowRef, s.key))
        if (pt) yields.push({ label: s.label, value: pt.value, date: pt.date, unit: '%' })
      } catch { /* one tenor down keeps the rest */ }
    }
    const extras = []
    try {
      const policy = await cached(`ecb:${EU_POLICY.key}`, 300_000, () => ecbLatest(EU_POLICY.flowRef, EU_POLICY.key))
      if (policy) extras.push({ label: EU_POLICY.label, value: policy.value, date: policy.date, unit: '%' })
    } catch { /* optional */ }
    try {
      const hicp = await cached(`ecb:${EU_INFLATION.key}`, 300_000, () => ecbLatest(EU_INFLATION.flowRef, EU_INFLATION.key))
      if (hicp) extras.push({ label: EU_INFLATION.label, value: hicp.value, date: hicp.date, unit: '%' })
    } catch { /* optional */ }
    const quotes = await quotesFor(Object.keys(EU_INDEX_PROXIES))
    const indexes = quotes.map((q) => ({ ...q, name: EU_INDEX_PROXIES[q.symbol] ?? q.name }))
    if (!yields.length && !indexes.length) throw new ProviderError('no EU macro data from any provider')
    return { yields: [...yields, ...extras], vix: null, indexes }
  }
  const yields = []
  for (const s of US_YIELDS) {
    try {
      const pt = await cached(`fred:${s.id}`, 300_000, () => fredLatest(s.id))
      if (pt) yields.push({ label: s.label, value: pt.value, date: pt.date, unit: '%' })
    } catch { /* one tenor down keeps the rest */ }
  }
  const vix = await cached('fred:VIXCLS', 300_000, () => fredLatest('VIXCLS')).catch(() => null)
  const quotes = await quotesFor(Object.keys(US_INDEX_PROXIES))
  const indexes = quotes.map((q) => ({ ...q, name: US_INDEX_PROXIES[q.symbol] ?? q.name }))
  if (!yields.length && !indexes.length) throw new ProviderError('no macro data from any provider')
  return { yields, vix: vix?.value ?? null, indexes }
}

// ---------------------------------------------------------------------------
// Recap
// ---------------------------------------------------------------------------

const fmtPct = (n) => (n == null ? 'flat' : `${n >= 0 ? '+' : ''}${n.toFixed(2)}%`)

async function recap() {
  const quotes = await quotesFor(Object.keys(US_INDEX_PROXIES))
  const vix = await cached('fred:VIXCLS', 300_000, () => fredLatest('VIXCLS')).catch(() => null)
  const rows = await marketRows('us')
  let headlines = []
  try {
    headlines = await cached('news:recap', 300_000, async () =>
      newsDedupe(await Promise.all([topNews('stock market'), topNews('federal reserve economy')])))
  } catch { /* news is optional */ }
  const indexes = quotes.map((q) => ({ ...q, name: US_INDEX_PROXIES[q.symbol] ?? q.name }))
  const ranked = rows.filter((r) => (r.marketCap ?? 0) > 2e9 && r.changePercent != null)
  const gainers = [...ranked].sort((a, b) => b.changePercent - a.changePercent).slice(0, 5)
  const losers = [...ranked].sort((a, b) => a.changePercent - b.changePercent).slice(0, 5)
  const sectorMap = new Map()
  for (const r of rows) {
    if (r.changePercent == null || !r.sector) continue
    const list = sectorMap.get(r.sector) ?? []
    list.push(r.changePercent)
    sectorMap.set(r.sector, list)
  }
  const sectors = [...sectorMap.entries()]
    .map(([sector, vs]) => ({ sector, changePercent: vs.reduce((a, b) => a + b, 0) / vs.length }))
    .sort((a, b) => b.changePercent - a.changePercent)
  const best = sectors[0]
  const worst = sectors[sectors.length - 1]
  const spy = indexes.find((i) => i.symbol === 'SPY')
  const qqq = indexes.find((i) => i.symbol === 'QQQ')
  const dia = indexes.find((i) => i.symbol === 'DIA')
  const spyChange = spy?.changePercent ?? 0
  const direction = spyChange > 0.15 ? 'trading higher' : spyChange < -0.15 ? 'trading lower' : 'little changed'
  const parts = [
    `US stocks are ${direction}, with the S&P 500 ${fmtPct(spy?.changePercent)}, the Nasdaq 100 ${fmtPct(qqq?.changePercent)} and the Dow ${fmtPct(dia?.changePercent)}.`,
  ]
  if (best && worst && best.sector !== worst.sector) {
    parts.push(`${best.sector} is leading sector performance (${fmtPct(best.changePercent)}), while ${worst.sector} lags (${fmtPct(worst.changePercent)}).`)
  }
  if (gainers.length && losers.length) {
    parts.push(`${gainers[0].name} paces advancers, up ${fmtPct(gainers[0].changePercent)}, while ${losers[0].name} is the biggest decliner, down ${fmtPct(losers[0].changePercent)}.`)
  }
  if (vix?.value != null) parts.push(`The VIX volatility index is at ${vix.value.toFixed(2)}.`)
  return {
    summary: parts.join(' '),
    updatedAt: new Date().toISOString(),
    indexes,
    vix: vix?.value ?? null,
    gainers,
    losers,
    sectors: sectors.slice(0, 3).concat(sectors.length > 3 ? sectors.slice(-3) : []),
    news: headlines.slice(0, 6),
  }
}

// ---------------------------------------------------------------------------
// Earnings history (Nasdaq surprises + day-after move)
// ---------------------------------------------------------------------------

async function earningsHistory(symbol) {
  const surprises = await nasdaqEarningsSurprise(symbol)
  const candles = await withFallback([
    ['nasdaq', () => nasdaqHistory(symbol, '1Y')],
    ['yahoo', () => yahooHistory(symbol, '1y', '1d')],
    ['stooq', () => stooqHistory(symbol)],
  ])
  const ordered = [...candles].sort((a, b) => a.time - b.time)
  const idxOnOrAfter = (unix) => ordered.findIndex((c) => c.time >= unix - 3 * 86400)
  return surprises.map((s) => {
    const idx = idxOnOrAfter(s._reported)
    const dayAfter = idx >= 0 && idx + 1 < ordered.length
      ? ((ordered[idx + 1].close - ordered[idx].close) / ordered[idx].close) * 100
      : null
    const { _reported, ...rest } = s
    return { ...rest, dayAfterChangePercent: dayAfter }
  })
}

// ---------------------------------------------------------------------------
// Real-time SSE stream: quote + latest candle + L2 book from Hyperliquid
// ---------------------------------------------------------------------------

function sseEvent(event, data) {
  return `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`
}

async function cryptoStream(symbol) {
  const coin = await hlCoin(symbol)
  const encoder = new TextEncoder()
  let timer = null
  const stream = new ReadableStream({
    async start(controller) {
      const send = (event, data) => {
        try {
          controller.enqueue(encoder.encode(sseEvent(event, data)))
        } catch { /* client gone */ }
      }
      const deadline = Date.now() + STREAM_MS
      let candleAt = 0
      const tick = async () => {
        if (Date.now() >= deadline) {
          clearInterval(timer)
          try {
            controller.enqueue(encoder.encode(': bye\n\n'))
            controller.close()
          } catch { /* already closed */ }
          return
        }
        try {
          const [book, meta] = await Promise.all([
            hlInfo({ type: 'l2Book', coin }),
            hlInfo({ type: 'metaAndAssetCtxs' }),
          ])
          const [metaU, ctxs] = meta
          const idx = (metaU?.universe ?? []).findIndex((u) => u.name === coin)
          const ctx = ctxs?.[idx] ?? {}
          const mark = parseFloat(ctx.markPx ?? '0')
          const prev = parseFloat(ctx.prevDayPx ?? '0')
          send('quote', {
            coin,
            price: Number.isFinite(mark) ? mark : null,
            previousDay: prev || null,
            changePercent: prev ? ((mark - prev) / prev) * 100 : null,
            volume24h: num(parseFloat(ctx.dayNtlVlm ?? 'NaN')),
            openInterest: num(parseFloat(ctx.openInterest ?? 'NaN')),
            funding: num(parseFloat(ctx.funding ?? 'NaN')),
            time: new Date().toISOString(),
          })
          const levels = book?.levels ?? [[], []]
          send('book', {
            coin,
            bids: (levels[0] ?? []).map((l) => [parseFloat(l.px), parseFloat(l.sz)]),
            asks: (levels[1] ?? []).map((l) => [parseFloat(l.px), parseFloat(l.sz)]),
            time: new Date().toISOString(),
          })
          if (Date.now() - candleAt > 10_000) {
            candleAt = Date.now()
            try {
              const candles = await hlInfo({
                type: 'candleSnapshot',
                req: { coin, interval: '1m', startTime: candleAt - 300_000, endTime: candleAt },
              })
              const last = candles?.[candles.length - 1]
              if (last) {
                send('candle', {
                  coin,
                  candle: {
                    time: Math.floor(last.t / 1000),
                    open: parseFloat(last.o),
                    high: parseFloat(last.h),
                    low: parseFloat(last.l),
                    close: parseFloat(last.c),
                    volume: parseFloat(last.v ?? '0'),
                  },
                })
              }
            } catch { /* candle is best-effort */ }
          }
        } catch (e) {
          send('error', { detail: e?.message ?? 'provider error' })
        }
      }
      await tick()
      timer = setInterval(tick, 1500)
      // Keep the poll off the event-loop's critical path: a cancelled stream or
      // a finished function shouldn't be kept alive by the interval alone.
      timer.unref?.()
    },
    cancel() {
      if (timer) clearInterval(timer)
    },
  })
  return new Response(stream, {
    headers: {
      'Content-Type': 'text/event-stream',
      'Cache-Control': 'no-cache, no-store',
      'X-Content-Type-Options': 'nosniff',
      'X-Accel-Buffering': 'no',
    },
  })
}

// ---------------------------------------------------------------------------
// Router
// ---------------------------------------------------------------------------

async function route(url, path) {
  const sub = path.slice('/api/market'.length)
  const p = url.searchParams

  if (sub === '/quotes') {
    const symbols = (p.get('symbols') ?? '').split(',').map((s) => s.trim()).filter(Boolean).slice(0, 60)
    if (!symbols.length) return problem(400, 'symbols required')
    return json(await quotesFor(symbols))
  }
  const historyMatch = sub.match(/^\/history\/(.+)$/)
  if (historyMatch) {
    const symbol = historyMatch[1]
    const range = p.get('range') ?? '6M'
    return json(await cached(`hist:${symbol}:${range}`, 60_000, () => historyFor(symbol, range)))
  }
  if (sub === '/search') {
    const q = (p.get('q') ?? '').trim()
    if (!q) return json([])
    return json(await cached(`search:${q}`, 30_000, () => withFallback([
      ['yahoo', () => yahooSearch(q)],
      ['tradingview', () => tvSearch(q)],
    ])))
  }
  if (sub === '/news') {
    const symbol = p.get('symbol')
    const topic = p.get('topic')
    if (symbol) {
      return json(await cached(`news:${symbol}`, 300_000, () => withFallback([
        ['yahoo', () => symbolNews(symbol)],
        ['google', () => topNews(symbol)],
      ])))
    }
    const query = topic || 'stock market'
    return json(await cached(`news:top:${query}`, 300_000, () => topNews(query)))
  }
  if (sub === '/econ-calendar') {
    return json(await cached('econcal', 3600_000, weeklyEconEvents))
  }
  const optionsMatch = sub.match(/^\/options\/(.+)$/)
  if (optionsMatch) {
    const symbol = optionsMatch[1].toUpperCase()
    const date = p.get('date')
    const expiry = p.get('expiry') ?? p.get('expiration')
    // Yahoo wants the expiration as a unix date; the desk sends YYYY-MM-DD.
    const yahooDate = date
      ? parseInt(date, 10)
      : expiry && /^\d{4}-\d{2}-\d{2}$/.test(expiry)
        ? Math.floor(new Date(`${expiry}T00:00:00Z`).getTime() / 1000)
        : null
    return json(await cached(`options:${symbol}:${date ?? expiry ?? 'first'}`, 60_000, () => withFallback([
      ['yahoo', () => yahooOptions(symbol, yahooDate)],
      ['nasdaq', () => nasdaqOptions(symbol, expiry)],
    ])))
  }
  if (sub === '/crypto') {
    return json(await cached('crypto:board', 60_000, () => withFallback([
      ['coingecko', () => coinGeckoMarkets()],
      ['hyperliquid', () => hlMarkets()],
    ])))
  }
  if (sub === '/crypto/global') {
    return json(await cached('crypto:global', 300_000, coinGeckoGlobal))
  }
  const bookMatch = sub.match(/^\/crypto\/orderbook\/(.+)$/)
  if (bookMatch) {
    const symbol = bookMatch[1]
    return json(await cached(`orderbook:${toCoin(symbol)}`, 5_000, () => hlOrderBook(symbol)))
  }
  const streamMatch = sub.match(/^\/crypto\/stream\/(.+)$/)
  if (streamMatch) return cryptoStream(streamMatch[1])
  if (sub === '/macro') {
    const region = p.get('region') ?? 'us'
    return json(await cached(`macro:${region}`, 120_000, () => macroBoard(region)))
  }
  if (sub === '/heatmap') {
    const market = p.get('market') ?? 'us'
    const rows = await marketRows(market)
    return json(rows.filter((r) => r.marketCap).slice(0, 150))
  }
  if (sub === '/screener') {
    const market = p.get('market') ?? 'us'
    let rows = await marketRows(market)
    const sector = p.get('sector')
    const capMin = p.get('marketCapMin') ? parseFloat(p.get('marketCapMin')) : null
    const chMin = p.get('changeMin') ? parseFloat(p.get('changeMin')) : null
    const chMax = p.get('changeMax') ? parseFloat(p.get('changeMax')) : null
    const volMin = p.get('volumeMin') ? parseFloat(p.get('volumeMin')) : null
    const sort = p.get('sort') ?? 'marketCap'
    const dir = p.get('dir') === 'asc' ? 1 : -1
    const limit = p.get('limit') ? parseInt(p.get('limit'), 10) : 500
    rows = rows.filter((r) =>
      (!sector || r.sector === sector) &&
      (capMin == null || (r.marketCap ?? 0) >= capMin) &&
      (chMin == null || (r.changePercent ?? -1e18) >= chMin) &&
      (chMax == null || (r.changePercent ?? 1e18) <= chMax) &&
      (volMin == null || (r.volume ?? 0) >= volMin))
    rows.sort((a, b) => {
      const va = typeof a[sort] === 'number' ? a[sort] : -1e18
      const vb = typeof b[sort] === 'number' ? b[sort] : -1e18
      return (vb - va) * dir
    })
    return json(rows.slice(0, limit))
  }
  if (sub === '/sectors') {
    const market = p.get('market') ?? 'us'
    const rows = await marketRows(market).catch(() => [])
    const avg = new Map()
    for (const r of rows) {
      const sector = r.sector || 'Other'
      const acc = avg.get(sector) ?? { sum: 0, n: 0 }
      if (r.changePercent != null) { acc.sum += r.changePercent; acc.n += 1 }
      avg.set(sector, acc)
    }
    return json([...avg.entries()]
      .map(([sector, a]) => ({ sector, changePercent: a.n ? a.sum / a.n : null }))
      .sort((x, y) => x.sector.localeCompare(y.sector)))
  }
  if (sub === '/recap') {
    return json(await cached('recap:full', 60_000, recap))
  }
  if (sub === '/calendar') {
    const days = p.get('days') ? parseInt(p.get('days'), 10) : 14
    return json(await cached(`calendar:${days}`, 3600_000, () => tvEarningsCalendar(days)))
  }
  const earningsMatch = sub.match(/^\/earnings-history\/(.+)$/)
  if (earningsMatch) {
    const symbol = earningsMatch[1].toUpperCase()
    return json(await cached(`earnings-history:${symbol}`, 3600_000, () => earningsHistory(symbol)))
  }
  const shortMatch = sub.match(/^\/short-volume\/(.+)$/)
  if (shortMatch) {
    const symbol = shortMatch[1].toUpperCase()
    return json(await cached(`shortvol:${symbol}`, 3600_000, () => finraShortVolume(symbol)))
  }
  const insiderMatch = sub.match(/^\/insider\/(.+)$/)
  if (insiderMatch) {
    const symbol = insiderMatch[1].toUpperCase()
    return json(await cached(`insider:${symbol}`, 3600_000, () => edgarInsider(symbol)))
  }
  return null
}

/** Serves one /api/market/* request live. Returns null when the path is not a
    desk route, so the caller can fall back to its own handling. */
export async function handleMarketRequest(request, path) {
  if (!path.startsWith('/api/market/')) return null
  const url = new URL(request.url)
  try {
    return await route(url, path)
  } catch (e) {
    if (e instanceof ProviderError) return problem(502, e.message)
    return problem(502, 'Market data is unavailable right now.')
  }
}

export const _internals = { toCoin, parseRss, stooqSymbol, isCryptoSymbol, sseEvent }
