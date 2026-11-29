import { timingSafeEqual } from 'node:crypto'
import { problem, relay } from '../../vercel-relay.mjs'

export default {
  fetch(request) {
    const { HEDGEFUND_RELAY_TOKEN, HEDGEFUND_PI_ORIGIN, CF_ACCESS_CLIENT_ID, CF_ACCESS_CLIENT_SECRET } = process.env
    if (!HEDGEFUND_RELAY_TOKEN) return problem(503, 'The HedgeFund API is not connected.')

    const expected = Buffer.from(`Bearer ${HEDGEFUND_RELAY_TOKEN}`)
    const supplied = Buffer.from(request.headers.get('authorization') ?? '')
    if (supplied.length !== expected.length || !timingSafeEqual(supplied, expected)) {
      return problem(401, 'Dashboard service authentication required.')
    }
    if (!CF_ACCESS_CLIENT_ID || !CF_ACCESS_CLIENT_SECRET) {
      return problem(503, 'The HedgeFund API is not connected to the Pi.')
    }
    return relay(request, HEDGEFUND_PI_ORIGIN, {
      'CF-Access-Client-Id': CF_ACCESS_CLIENT_ID,
      'CF-Access-Client-Secret': CF_ACCESS_CLIENT_SECRET,
    })
  },
}
