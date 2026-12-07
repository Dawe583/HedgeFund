# Private HedgeFund access on Vercel

Vercel hosts the complete Vite dashboard and a separate API relay. The Pi is
still authoritative: the existing FastAPI app, SQLite ledgers and 24/7 paper
worker all stay there. No database or exchange credential is copied to Vercel.
If the Pi or its tunnel goes offline, the hosted API is unavailable. Use the
private Pi dashboard for trading controls; the hosted API rejects trading
writes. Wealth writes and chat use the same FastAPI handlers as on the Pi.
Hosted chat and portfolio analysis can stream for just under five minutes;
use the private Pi dashboard for longer runs.

## Vercel projects

| Project | Repository root | Server environment (not `VITE_*`) |
| --- | --- | --- |
| `hedgefund-dashboard` | `frontend` | `HEDGEFUND_API_ORIGIN`, `HEDGEFUND_API_VERCEL_BYPASS`, `HEDGEFUND_RELAY_TOKEN` |
| `hedgefund-api` | `deploy/vercel-api` | `HEDGEFUND_PI_ORIGIN`, `CF_ACCESS_CLIENT_ID`, `CF_ACCESS_CLIENT_SECRET`, `HEDGEFUND_RELAY_TOKEN` |

1. Enable **Vercel Authentication → All Deployments** on both projects and
   allow build sources outside the selected root. Keep real Pi credentials off
   PR environments; only use them on deployments from a reviewed revision.
2. Set a shared random `HEDGEFUND_RELAY_TOKEN` on both projects. Generate an
   API-project [automation bypass](https://vercel.com/docs/deployment-protection/methods-to-bypass-deployment-protection/protection-bypass-automation)
   for the dashboard and set it only in the dashboard's server environment.
   Set `HEDGEFUND_API_ORIGIN` to the matching API deployment's HTTPS origin.
3. After configuring the tunnel, redeploy both projects. Signed-out requests to
   both URLs must return a Vercel authentication challenge. A signed-in
   dashboard request to `/api/health` must report `aurelio-backend`; direct API
   requests still need the server credential. Send a chat message and press
   Stop while it streams to verify browser writes and cancellation.

## Pi origin (requires a change to the access policy)

The current [deployment design](deployment-and-access.md#3-remote-access--tailscale-and-nothing-public)
limits Pi access to its private network and explicitly rules out Cloudflare
Tunnel. Do not enable the route below unless the owner approves an exception.
Without that change, keep the hosted API disconnected from the Pi; an
outbound data publisher is a separate integration.

1. Keep the Pi's existing systemd web and paper-desk services. Confirm
   `TRADING_LIVE_TRADING=false` and leave exchange signing credentials unset.
   Do not forward the web service port on the router.
2. Create a [named Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/)
   on the Pi. Route a dedicated hostname to `http://127.0.0.1:5830`, permitting
   only `/api/` on the tunnel and defaulting to `http_status:404` for unmatched
   requests. Do not use a temporary or unauthenticated tunnel.
3. Protect that entire hostname with a [self-hosted Access application](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/)
   and a Service Auth policy allowing only the Vercel API's
   [service token](https://developers.cloudflare.com/cloudflare-one/access-controls/service-credentials/service-tokens/).
   Enable [Protect with Access](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/configure-tunnels/origin-parameters/#access)
   on the tunnel origin to validate Access JWTs there too. Keep Cloudflare
   caching disabled for this hostname. Before connecting Vercel, verify the
   origin rejects an unauthenticated request to `/api/health`.
4. Store the token values as sensitive variables in the API project and set
   `HEDGEFUND_PI_ORIGIN` to the protected HTTPS origin. Never give either
   Vercel project the Pi's `TRADING_ENGINE_TOKEN`.

## Read-only snapshot mode

When no protected origin is reachable from Vercel (for example while the paper
desks run on a temporary host), the dashboard project can serve a read-only
snapshot instead of relaying:

1. Connect a **private** Vercel Blob store to the dashboard project with OIDC.
   Keep Vercel Deployment Protection on and verify unauthenticated requests
   cannot reach the dashboard API. Use that private store's write token on the Pi.
   The gateway listens on `127.0.0.1:5830`. The publisher runs as
   `hedgefund-snapshots.service` with `HEDGEFUND_SNAPSHOT_SOURCE` set accordingly.
   For manual use, the publisher command is:
   `BLOB_READ_WRITE_TOKEN=... HEDGEFUND_SNAPSHOT_PREFIX=<random 16+ chars> node deploy/snapshot-publisher.mjs`.
   It discovers every parameter-free JSON `GET` route from `/openapi.json`
   (plus explicit venue and paper-book views where supported), fetches them, and overwrites
   one bundle at `<prefix>/snapshot.json` every
   `HEDGEFUND_SNAPSHOT_INTERVAL_SECONDS` (default 60). The host only makes
   outbound HTTPS requests.
2. Set the dashboard's build-time `VITE_API_BASE_URL` to the Pi's private
   Tailscale origin. When direct reads fail or time out, the browser retries via
   its own Vercel origin. That relay tries the configured protected API first,
   then uses `HEDGEFUND_SNAPSHOT_URL` on a server error. If no protected API is
   configured it goes straight to the configured snapshot. Writes never use
   snapshots, and the UI labels the snapshot's publication time.

Set `HEDGEFUND_SNAPSHOT_URL` to the private delivery URL the first successful
publish returns. The dashboard function uses its server-side `VERCEL_OIDC_TOKEN`
for that host only; never copy that token to the browser. The old public URL is
not an authenticated store and must not be used for private ledger data. Never
enable Funnel just to connect the dashboard. Set a publish interval compatible
with the Blob operation budget.
