# Pi evidence, 2026-12-13 UTC

No promotion. Default research gate and costs. These are individual historical replays, not portfolio returns or a forecast. The final fifth is a diagnostic replay, not a new independent trading sample.

Pi research snapshot SHA256 `db9720cd38a64c15287bc4f88f7153004de82d202d45120609b6027ebced2aa1` (3,040,223 candles). Six additional Binance settlements through 16:00 UTC were added to a disposable copy. Crypto: 4h except FundingCarry 1h. HIP-3: 30 days hourly, 5,577 context observations across 46 series, 674,901 Pi events in the source tape. Only 83/78/73 bars met the signed volume coverage bounds for GOLD/SILVER/XYZ100; no 96-bar continuous window. Historical macro revisions are not vintage-certified.

| Bot | Symbol | Trades | Net % | Tail % | Sharpe | CI low | Profitable folds / 5 | Ambiguous exits | Verdict |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| breakout | BTCUSDT | 7 | -6.53 | -13.87 | -0.567 | -1.8019 | 0 | 0 | rejected |
| breakout | ETHUSDT | 10 | -8.0 | -8.81 | -0.589 | -1.6111 | 0 | 3 | untestable |
| breakout | SOLUSDT | 65 | 19.49 | -0.62 | 0.5364 | -0.4275 | 1 | 9 | untestable |
| fundingcarry | BTCUSDT | 5 | -10.74 | -1.49 | -1.1944 | -1.8265 | 0 | 0 | rejected |
| fundingcarry | ETHUSDT | 5 | -10.77 | -2.17 | -1.2167 | -1.8434 | 0 | 1 | untestable |
| fundingcarry | SOLUSDT | 6 | 12.17 | -4.65 | 0.3262 | -1.5038 | 1 | 0 | rejected |
| hft | BTCUSDT | 33 | 2.69 | 1.7 | 0.1317 | -0.9532 | 1 | 7 | untestable |
| hft | ETHUSDT | 72 | 38.33 | 4.46 | 0.7092 | -0.3038 | 2 | 9 | untestable |
| hft | SOLUSDT | 6 | -6.48 | 3.21 | -0.5308 | -1.7085 | 0 | 0 | rejected |
| meanrev | BTCUSDT | 16 | -7.85 | -9.61 | -0.4216 | -2.07 | 0 | 4 | untestable |
| meanrev | ETHUSDT | 15 | -4.94 | -6.74 | -0.255 | -1.671 | 0 | 1 | untestable |
| meanrev | SOLUSDT | 19 | -10.4 | -8.97 | -0.5399 | -1.4255 | 0 | 1 | untestable |
| modeldecision | BTCUSDT | 10 | 9.99 | -6.87 | 0.292 | -2.0287 | 2 | 2 | untestable |
| modeldecision | ETHUSDT | 7 | 0.61 | -2.04 | 0.0639 | -1.9168 | 1 | 0 | rejected |
| modeldecision | SOLUSDT | 7 | 0.57 | -2.19 | 0.0627 | -1.8704 | 1 | 2 | untestable |
| rustquant | BTCUSDT | 9 | 11.55 | -8.12 | 0.3246 | -1.9606 | 1 | 1 | untestable |
| rustquant | ETHUSDT | 7 | 17.35 | -6.27 | 0.453 | -1.794 | 1 | 2 | untestable |
| rustquant | SOLUSDT | 6 | 20.77 | -8.68 | 0.5233 | -1.6471 | 1 | 0 | rejected |
| scalp | BTCUSDT | 19 | -9.04 | -5.88 | -0.4035 | -1.5494 | 0 | 4 | untestable |
| scalp | ETHUSDT | 18 | -5.47 | 31.77 | -0.2318 | -1.3898 | 0 | 3 | untestable |
| scalp | SOLUSDT | 9 | -2.08 | 21.89 | -0.117 | -1.3994 | 0 | 1 | untestable |
| tradflow | xyz:GOLD | 0 | 0.0 | 0.0 | 0.0 | 0.0 | 0 | 0 | rejected |
| tradflow | xyz:SILVER | 0 | 0.0 | 0.0 | 0.0 | 0.0 | 0 | 0 | rejected |
| tradflow | xyz:XYZ100 | 0 | 0.0 | 0.0 | 0.0 | 0.0 | 0 | 0 | rejected |

## Paper experiments

Hyperliquid 192 hourly bars ending 2026-12-13 15:00 UTC, default kernel costs (0.045% fee, 2 bps slippage floor). Realized returns only, no funding tape in this diagnostic. Same 192-bar window for warmup and measurement. Stored confirmation history predates the closed-bar and synchronized rank fixes. Use only to diagnose, not to select parameters.

| Instrument | EMA only % | With stored confirmation % | Random control % |
|---|---:|---:|---:|
| BTC | 0 | -5.75 | -1.26 |
| ETH | 0 | 0 | 0.25 |
| SOL | -4.59 | -6.82 | -1.98 |
| GOLD | -9.86 | -2.71 | -8.58 |
| NVDA | -0.90 | -4.48 | -6.15 |
| SP500 | -2.12 | 6.37 | -8.29 |

ScaleDown: 156 raw event items in 24 cached responses spanning less than one day. No backdating, no directional signal, no claim of predictive power. Accumulate first-seen timestamps prospectively before testing incremental value against a frozen control. Random control remains a control.
