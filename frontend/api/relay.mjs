import { problem, relay, snapshot } from '../../deploy/vercel-relay.mjs'

export default {
  async fetch(request) {
    const {
      HEDGEFUND_API_ORIGIN, HEDGEFUND_RELAY_TOKEN, HEDGEFUND_API_VERCEL_BYPASS, HEDGEFUND_SNAPSHOT_URL,
      VERCEL_OIDC_TOKEN,
    } = process.env
    if (!HEDGEFUND_RELAY_TOKEN || !HEDGEFUND_API_VERCEL_BYPASS) {
      if (HEDGEFUND_SNAPSHOT_URL) return snapshot(request, HEDGEFUND_SNAPSHOT_URL, { token: VERCEL_OIDC_TOKEN })
      return problem(503, 'The HedgeFund API is not connected.')
    }
    const canFallBack = HEDGEFUND_SNAPSHOT_URL && ['GET', 'HEAD'].includes(request.method)
    const live = await relay(request, HEDGEFUND_API_ORIGIN, {
      Authorization: `Bearer ${HEDGEFUND_RELAY_TOKEN}`,
      'x-vercel-protection-bypass': HEDGEFUND_API_VERCEL_BYPASS,
    }, { browser: true, timeoutMs: canFallBack ? 4_000 : undefined })
    if (!canFallBack || live.status < 500 || request.signal.aborted) return live
    await live.body?.cancel()
    return snapshot(request, HEDGEFUND_SNAPSHOT_URL, { token: VERCEL_OIDC_TOKEN })
  },
}
