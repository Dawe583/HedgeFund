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

```sh
uv run --locked python -m scripts.sp500_risk_overlay historical > historical.json
uv run --locked python -m scripts.sp500_risk_overlay venue > venue.json
```

The cloud output SHA-256 hashes were
`b7f890a5622127abc01468be12941fe1c534f91453653fafb4acaaf98443cca0` (historical)
and `0ea447ab15b27b66d37b01db1634983c3be5f34531c8f9b1d0efd0f7e9415d85`
(venue). Each result reports code and market-data fingerprints. Provider
adjustments or revisions can change data hashes on a later download.
