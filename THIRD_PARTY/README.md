# Third-party code

## OpenTerminal

- Upstream: https://github.com/ErTasselli/OpenTerminal
- License: MIT — full text in `OpenTerminal-LICENSE` (Copyright (c) 2026
  OpenTerminal contributors)
- Upstream files read: `server/src` (market data providers and router),
  `web/lib/indicators.ts`

The desk's market data layer and its indicator math are ports, not copies:
rewritten against this app's conventions (provider helpers a test can
monkeypatch, Pydantic wire shapes, the Aurelio sheet UI) while keeping
OpenTerminal's provider choices and formulas. Files carrying the notice:

- `backend/app/market.py` — providers, TTL cache, fallback chains
- `backend/app/routers/market.py` — the `/api/market/*` endpoints
- `backend/app/schemas_market.py` — wire shapes mirroring upstream payloads
- `frontend/src/components/desk/panels.tsx` — desk screens rebuilt in the app's style
- `frontend/src/indicators.ts` — indicator math ported unchanged in behaviour

MIT requires the copyright and permission notice to travel with the copies and
substantial portions, which is why the notice lines above the code point here.
