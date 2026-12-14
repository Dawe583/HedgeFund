# Carry paper book: capital accounting and the public-data tick

The independent profitability check (`docs/research/independent-profitability-2026-11-29.md`)
found that historical BTC/ETH carry was positive before cash and negative after
committed-capital framing. The evidence it asked for next is a prospective
paper record that logs both legs, fees, funding, collateral, the cash hurdle,
realized excess return and margin headroom. This change makes the offline carry
paper book produce that record. It is paper only, keyless, and is not a
validation gate or a promotion path.

## Capital accounting

A book is created with a `CarryCapitalConfig`:

| Field | Meaning |
| --- | --- |
| `risk_profile` | A profile from `trading.risk_policy`; required for perp leverage above 1x. |
| `perp_leverage` | Isolated margin on the short perp is `perp notional / perp_leverage`. Capped by the profile's `max_leverage` (8x under `crypto_high_risk`); the deployed carry experiment itself declares 2x. |
| `maintenance_margin_rate` | Used for headroom and the liquidation estimate; must be below `1 / perp_leverage`. |
| `cash_hurdle_apr` | What the committed capital would earn in cash; the hurdle accrues from entry to the valuation time. |

Committed capital is the fully paid spot leg, the perp margin, and the entry
fees. Return on capital, the hurdle and excess return are all measured on that
amount. Funding settles into the perp margin account. The liquidation price is
the isolated-margin estimate `(margin + q·entry + funding) / (q·(1 + mmr))`; it
ignores the venue's tiered margin and fees, and the dashboard says so.

Books created before this change have no capital table. They read as
`declared: false`, 1x, no profile and no hurdle; nothing is backfilled.

## Marks

`PaperCarryBook.mark` stores exit-side quotes (spot bid, perp ask) for an open
pair. A mark never books cash: the realized totals and event ledger are
unchanged, and marks share the quote-freshness and ledger-clock checks of
entries and exits. Without a mark an open pair reports `realized_only`.

## Tick

`python -m scripts.carry_paper_tick` operates the book on public Binance data:

```sh
uv run python -m scripts.carry_paper_tick init --symbol BTCUSDT --quantity 0.01 \
    --risk-profile crypto_high_risk --perp-leverage 2 --cash-hurdle-apr 0.04
uv run python -m scripts.carry_paper_tick tick --enter   # opens the pair once
uv run python -m scripts.carry_paper_tick tick           # cron: settle due funding, then mark
uv run python -m scripts.carry_paper_tick close          # explicit exit of both legs
```

Each tick settles every due 8h funding event in order. If a due settlement is
not published yet, the tick stops there, records nothing, and reports
`funding_pending`; `close` refuses in that state. A tick never closes the pair.
Spot quotes fall back from `api.binance.com` to `data-api.binance.vision`; the
USD-M endpoints have no public mirror, so a region that blocks
`fapi.binance.com` fails loudly with every host's error rather than
substituting data. `--perp-venue hyperliquid` instead uses the public
Hyperliquid book and sums its realized hourly funding inside each 8h book
settlement.

`deploy/systemd/hedgefund-carry-paper.service` plus its `.timer` prepare the
same experiment for the Pi: one keyless public-data tick every 15 minutes,
initializing the BTC Hyperliquid book only if the SQLite book is absent. The
service declares the validation primary's 2x isolated margin and a deliberately
conservative 5% maintenance estimate. The bootstrap installer installs the
legacy-checkout units, while `scripts/pi-release-install.sh` renders the same
timer against the immutable release and central state root. This is prospective
evidence collection,
not activation of a validated profit engine: the December 2026 holdout verdict
in `docs/research/hyperliquid-carry-fourth-2026-12-14.md` is rejection.

## Not in scope

No desk roster integration, order routing, legging or latency model. Those stay
on the runbook's blocked list. The systemd files are deployment preparation
only; installing or enabling them on the Pi remains a separate operator action.
