# Hyperliquid price-spread reversal: no pass

No pair beat cash after stress costs in the
[frozen 84-day screen](hyperliquid-price-spread-protocol.md). The only
positive base case, TSLA / XYZ100, traded twice; stress fees and slippage
exceeded its gross basis and funding gain. None met the replication screen.

| Pair | Costs | Active weeks | 84-day net | Basis P&L | Funding | Fees + slippage | Adverse drawdown | Modeled ruin, 7d / 14d |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| NVDA / XYZ100 | Base | 4 | −7.98% | −$663.95 | −$27.26 | $106.64 | 9.34% | 0% / 0% |
| NVDA / XYZ100 | Stress | 4 | −10.37% | −$657.33 | −$26.59 | $353.38 | 10.58% | 1.30% / 1.15% |
| TSLA / XYZ100 | Base | 2 | +0.94% | +$149.83 | +$0.08 | $55.87 | 3.12% | 0% / 0% |
| TSLA / XYZ100 | Stress | 2 | −0.38% | +$148.65 | +$0.06 | $186.33 | 3.23% | 0% / 0% |
| GOLD / SILVER | Base | 5 | −9.37% | −$782.24 | −$15.63 | $139.48 | 16.25% | 16.85% / 16.45% |
| GOLD / SILVER | Stress | 5 | −12.34% | −$758.22 | −$15.45 | $460.74 | 17.24% | 35.60% / 37.10% |

Stress 30-day geometric equivalents were −3.84% for NVDA / XYZ100,
−0.13% for TSLA / XYZ100, and −4.60% for GOLD / SILVER. These normalize
the observed window to 30 days; they are not monthly forecasts. No modeled
leg was wiped. Ruin is a 50% peak-to-trough loss in 365-day resamples of this
same tape, not a real-world probability. Rates of zero do not imply safety.

All five frozen contracts had complete four-hour prices and hourly funding.
The short pre-April SP500 history was excluded before replay, so this did
not test a broad-index-versus-index spread. Equal entry notionals hedge
dollars, not betas; different underlyings can keep diverging. The paper
simulator uses separate trade candles rather than executable simultaneous
quotes, venue mark/oracle history, or observed market impact. No actual
orders were submitted, and the untouched window should not be retuned.

Reproduce from the backend directory:

```sh
uv run --locked --group research python -m scripts.hyperliquid_price_spread > price-spreads.json
```

Cloud JSON SHA-256: `ff0a21cd8f47f6480a294961bad60e30f30a81cb94f387e0fdb3d609f2ebc713`.
It includes source tape digests, weekly directions, and base/stress risk
and P&L for each pair. The public API's historical retention limits apply.
