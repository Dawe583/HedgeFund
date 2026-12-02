# Aurelio fund workspace

The default **Fund** page adds six connected views without replacing the existing wealth ledger, trading control plane, market terminal, or intelligence screens. All surfaces use Aurelio's existing theme tokens and six theme choices.

| View | Source and behavior |
| --- | --- |
| Overview | Ledger net worth and history, separately reported engine equity, allocation, open positions, reconciliation, and entry controls |
| Capital & accounts | Recorded assets, debts, cash flow, account directory, and links to the editable records |
| Risk monitor | Selected venue's entry notionals, per-strategy rails, recent interventions, and server-enforced policy defaults |
| Strategy lab | Selected venue's lifecycle versions and the latest 50 default-database backtests; approvals remain in Trading |
| Operations | Computed attention queue, operating review links, and an explicitly browser-local operator notebook |
| Reports & exports | JSON briefing and CSV position, capital, research, and risk-event exports |

## Data contract

- Hyperliquid is selected initially. Switching to Default desk changes venue-scoped status, positions, rails, and registry reads, not the wealth ledger, shared-ledger engine equity, or default-database research archive. The existing backtest endpoint returns the latest 50 runs from the default trading database; it does not aggregate venue databases.
- Reads settle independently; failed or timed-out sources show unknown values, never fabricated zeroes. Refresh clears previous readings. Visible, connected workspaces refresh every minute and after reconnection.
- The page is an oversight surface. Existing server-validated trading writes, approval fingerprints, tokens, and kill-switch rules are unchanged.
- Net worth is not a time-weighted return. Entry notional is not current marked-to-market exposure, margin, or P&L. Engine equity is not added to ledger wealth.
- Unconverted currency and omitted-position notices link to the existing detailed ledger explanations.
- The operator notebook is localStorage-only, versioned and exportable. It is not synced, backed up by the server, or an engine instruction queue.
- CSV export escapes formula-like strings before spreadsheet use. Exports reflect the loaded readings and are not database backups.

## PWA behavior

Production builds emit a manifest, PNG icons, and a versioned service worker. The worker precaches the shell, the fund workspace's static dependency graph, and self-hosted fonts. Other visited hashed assets are cached on demand; heavy terminal/WASM screens are not eagerly downloaded.

API requests, writes, and cross-origin resources are never intercepted or cached. Offline navigation opens the cached shell with a visible connection warning. Any data still mounted when connectivity drops is labeled as pre-disconnect data; a reload does not recover financial payloads. Writes still require the live API.

Install using the in-app action where the browser supports it, the browser's install menu, or Share → Add to Home Screen on iOS. Use HTTPS, or localhost for development; a plain HTTP LAN address is not an installable service-worker origin. No Pi deployment settings are changed here.

Updates wait for an explicit **Update available · reload** action instead of replacing the application during an operator workflow. Service workers register only in production builds; use a production build/preview or the existing same-origin FastAPI static mount when checking offline behavior.
