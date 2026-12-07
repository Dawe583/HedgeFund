// Publishes read-only snapshots of the paper host's GET API to Vercel Blob.
//
// The hosted dashboard reads one bundle (`<prefix>/snapshot.json`) through
// `frontend/api/relay.mjs`, so the host only makes outbound HTTPS requests and
// no API or trading port is exposed. Usage:
//   BLOB_READ_WRITE_TOKEN=... HEDGEFUND_SNAPSHOT_PREFIX=<random> \
//     node deploy/snapshot-publisher.mjs [--once]
import { snapshotKey } from './vercel-relay.mjs'

const VENUES = ['default', 'hyperliquid']
const BOOKS = ['main', 'crypto', 'tradflow']
const BLOB_API = 'https://blob.vercel-storage.com'

export async function discoverRequests(source) {
  const spec = await (await fetch(new URL('/openapi.json', source), {
    signal: AbortSignal.timeout(10_000),
  })).json()
  const requests = []
  for (const [path, ops] of Object.entries(spec.paths ?? {})) {
    const op = ops.get
    if (!op || path.includes('{') || !path.startsWith('/api/') || path.startsWith('/api/hosted/')) continue
    const params = op.parameters ?? []
    if (params.some((param) => param.required)) continue
    const types = Object.keys(op.responses?.['200']?.content ?? {})
    if (!types.includes('application/json')) continue
    requests.push(snapshotKey(path))
    if (params.some((param) => param.name === 'venue')) {
      for (const venue of VENUES.slice(1)) requests.push(snapshotKey(path, new URLSearchParams({ venue })))
    }
    if (params.some((param) => param.name === 'book')) {
      for (const book of BOOKS) {
        const query = new URLSearchParams({ book })
        if (path === '/api/trading/positions/recent-trades') query.set('limit', '500')
        requests.push(snapshotKey(path, query))
      }
    }
  }
  return requests
}

export async function collect(source, requests) {
  const responses = {}
  const failed = []
  for (const key of requests) {
    try {
      const response = await fetch(new URL(key, source), {
        headers: { accept: 'application/json' }, signal: AbortSignal.timeout(60_000),
      })
      if (response.ok && /^application\/json/.test(response.headers.get('content-type') ?? '')) {
        responses[key] = await response.json()
      } else {
        failed.push(`${key} ${response.status}`)
      }
    } catch (error) {
      failed.push(`${key} ${error.name}`)
    }
  }
  return { published_at: new Date().toISOString(), responses, failed }
}

export async function upload(token, pathname, body) {
  const response = await fetch(`${BLOB_API}/${pathname}`, {
    method: 'PUT',
    headers: {
      authorization: `Bearer ${token}`,
      'x-api-version': '12',
      'x-vercel-blob-access': 'private',
      'x-content-type': 'application/json',
      'x-add-random-suffix': '0',
      'x-allow-overwrite': '1',
      'x-cache-control-max-age': '60',
    },
    body: JSON.stringify(body),
  })
  if (!response.ok) throw new Error(`blob upload ${response.status}: ${await response.text()}`)
  return (await response.json()).url
}

async function main() {
  const token = process.env.BLOB_READ_WRITE_TOKEN
  const prefix = process.env.HEDGEFUND_SNAPSHOT_PREFIX
  const source = process.env.HEDGEFUND_SNAPSHOT_SOURCE ?? 'http://127.0.0.1:8000'
  const intervalMs = Number(process.env.HEDGEFUND_SNAPSHOT_INTERVAL_SECONDS ?? 60) * 1000
  if (!token || !prefix || !/^[\w-]{16,}$/.test(prefix)) {
    console.error('BLOB_READ_WRITE_TOKEN and a random HEDGEFUND_SNAPSHOT_PREFIX (16+ chars) are required')
    process.exit(2)
  }
  let requests = []
  for (let cycle = 0; ; cycle++) {
    const started = Date.now()
    try {
      if (cycle % 30 === 0 || !requests.length) requests = await discoverRequests(source)
      const bundle = await collect(source, requests)
      const url = await upload(token, `${prefix}/snapshot.json`, bundle)
      console.log(JSON.stringify({
        published_at: bundle.published_at, views: Object.keys(bundle.responses).length,
        failed: bundle.failed, ...(cycle === 0 ? { url } : {}),
      }))
    } catch (error) {
      console.error(JSON.stringify({ at: new Date().toISOString(), error: String(error) }))
    }
    if (process.argv.includes('--once')) return
    await new Promise((resolve) => setTimeout(resolve, Math.max(1000, intervalMs - (Date.now() - started))))
  }
}

if (import.meta.url === `file://${process.argv[1]}`) await main()
