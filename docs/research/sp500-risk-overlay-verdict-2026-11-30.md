# S&P 500 risk overlay: lower drawdown, no excess return

The [frozen overlay](sp500-risk-overlay-protocol.md) missed the **+3 pp/year**
hurdle. It lowered drawdown in the long historical test at the expense of
return. The separate Hyperliquid screen also lagged its passive control.
Neither replay placed orders.

## S&P 500 Total Return benchmark, 2007–2025

The ETF and index aligned on 4,780 sessions from Jan 3, 2007, through
Dec 31, 2025. The overlay set half exposure at 1,027 closes before the
terminal exit. The two SPY strategies include dividend reinvestment and fees;
the index includes dividend reinvestment but charges no fees.

| Run | Net CAGR | Excess vs index | Close/open drawdown | Adverse drawdown | Modeled 50% loss, 7/14-session blocks |
| --- | ---: | ---: | ---: | ---: | ---: |
| S&P 500 Total Return | 10.76% | — | 55.25% (close only) | — | 0.10% / 0% |
| Passive SPY, base | 10.67% | −0.10 pp | 55.42% | 55.98% | 0.10% / 0% |
| Overlay, base | 9.43% | −1.33 pp | 37.85% | 38.24% | 0% / 0% |
| Passive SPY, stress | 10.65% | −0.11 pp | 55.42% | 55.98% | 0.10% / 0% |
| Overlay, stress | 9.08% | −1.68 pp | 38.58% | 38.96% | 0% / 0% |

The historical stress overlay needed 13.76% CAGR, so it finished 4.68 pp
below the hurdle. No 50% historical drawdown occurred for the overlay;
0% in the resamples is not evidence of zero future risk. The historical
test models ETF costs, not perpetual funding, and is not a forward test.

## Hyperliquid `xyz:SP500`, Nov 1–29, 2026 (UTC, end exclusive)

The same rule set half exposure on nine UTC days. Both accounts had no
modeled maintenance breach. These are 28-day returns, not annualized and
not returns against the cash total-return index.

| Run | Net return | Marked drawdown | Adverse drawdown | Modeled 50% loss, 7/14-day blocks |
| --- | ---: | ---: | ---: | ---: |
| Passive perp, base | −4.67% | 9.97% | 10.79% | 53.00% / 41.45% |
| Overlay, base | −5.35% | 8.59% | 9.00% | 64.90% / 73.15% |
| Passive perp, stress | −5.30% | 9.97% | 10.79% | 65.80% / 71.60% |
| Overlay, stress | −5.98% | 8.74% | 9.15% | 78.15% / 94.55% |

The venue resamples repeatedly reuse just four observed weeks. Their high
simulated drawdown frequencies do not estimate real-world probabilities or
establish a difference in risk between the strategies. Funding and trading
costs for each run are in the replay output; actual fills and market depth
were not verified.

## Reproduce from `backend/`

Download each frozen window once, then replay your archived inputs offline:

```sh
(
  set -e
  for phase in historical venue; do
    uv run --locked python -m scripts.sp500_risk_overlay "$phase" --save-input "$phase-inputs.json" > "$phase.json"
    uv run --locked python -m scripts.sp500_risk_overlay "$phase" --read-input "$phase-inputs.json" > "$phase-replayed.json"
    test -s "$phase.json"
    cmp "$phase.json" "$phase-replayed.json"
  done
)
```

Both offline cloud runs reproduced their archived outputs byte-for-byte.
Market-data snapshots are retained in the research session, not distributed
in the repository. Updated provider data can change the hashes on download.
Each output includes code and individual source hashes.

| Phase | Input archive SHA-256 | Output SHA-256 |
| --- | --- | --- |
| Historical | `a70e2803da69d9820513fa285baf4a4d2a0bb3179b8a4aa775f4b409245d48b3` | `6079fefd8d08c046e6a41c4a36a2914b1967ad9f7489230ac2b985e1b1b759a5` |
| Venue | `21adb24ae0da7f6c6d684f5a28e52551c6360af4e700a2b238b6114553259773` | `6c9c51478ddd088ddbf739d25b941f8be8b145a0c4cb1682197f2cfc79a44578` |
