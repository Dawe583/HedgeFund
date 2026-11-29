# Hyperliquid funding spreads: November paper screen

**No evidence to promote a strategy.** On the frozen November 1–29, 2026 UTC
window, both testable fixed hedges lost money after costs. The funding rule did
not clear the base round-trip hurdle in any week on either pair. The three
frozen equity pairs could not be evaluated; this does not rule out an equity
funding edge. No broad-index pair qualified for the original universe.

| Fixed hedge | Cost case | 28-day net | Basis P&L | Funding P&L | Costs | Adverse drawdown | Modeled ruin, 7d / 14d |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| GOLD / PAXG, 1× | Base | −1.21% | −$31.51 | +$3.57 | $92.65 | 2.63% | 0% / 0% |
| GOLD / PAXG, 1× | Stress | −3.07% | −$31.39 | +$3.46 | $279.00 | 4.23% | 0% / 0% |
| GOLD / PAXG, 2× | Base | −2.40% | −$62.93 | +$6.98 | $183.93 | 5.22% | 0% / 0% |
| GOLD / PAXG, 2× | Stress | −6.04% | −$62.48 | +$6.55 | $548.19 | 8.30% | 100% / 100% |
| BTC / UBTC spot, 1× (control) | Base | −0.52% | +$4.84 | +$26.03 | $83.05 | 3.40% | 0% / 0% |
| BTC / UBTC spot, 1× (control) | Stress | −1.67% | +$4.80 | +$25.91 | $197.78 | 4.36% | 0% / 0% |

No historical leg breached the modeled maintenance threshold. Ruin here is a
50% drawdown in 365 days resampled from these same 28 days, not an estimated
real-world probability. Flat rules trivially produce zero modeled losses;
neither zero nor 100% on this sample establishes safety or certainty.
The fill model uses separate trade-candle prices and fixed slippage, not
simultaneous L2 quotes. Positive bar volume does not prove both legs could
fill together. Funding and adverse risk marks also use trade ranges, not
venue mark-price histories. GOLD and PAXG are proxy hedges.

| Excluded pair | Coverage failure |
| --- | --- |
| `xyz:NVDA / io:NVDA` | Missing `io:NVDA` funding in signal warm-up |
| `xyz:AAPL / io:AAPL` | `io:AAPL` had 158 of 168 expected 4h prices |
| `xyz:SMH / para:SMH` | At least one leg had no trades in a scheduled entry or exit bar |

Reproduce with public data only, from the repository's backend directory:

```sh
uv run --locked --group research python -m scripts.hyperliquid_funding_spread > funding-spreads.json
```

Cloud output SHA-256: `aae35f0dd6c7b27d30036b8f5de984820c6a942ba3e52cd9013472028287dfea`.
The replay includes source hashes for the complete pairs. Reproduction depends
on continued public retention and unchanged vendor history. Freeze a new test
before changing entry timing or costs; if it targets equities, first verify
funding coverage and synchronized executable quotes for both legs.
