# Hyperliquid equity opportunity screen

Run from `backend/` with the repo's locked environment. Set
`SEC_USER_AGENT` to your organization and a genuine contact email, per the
[SEC fair-access rules](https://www.sec.gov/search-filings/edgar-application-programming-interfaces).
Then run:

```sh
uv run --locked python -m trading.equity_screen > equity-screen.json
uv run --locked python -m trading.equity_screen AAPL MSFT CVX
```

Run on demand or schedule the first command after the U.S. close using your
local scheduler; no job is installed. Each run fetches new inputs, writes JSON
to stdout, and uses no wallet, keys, order endpoints, or app database. When
scheduling, write to a dated temporary file and publish it only on exit 0 so a
failed refresh does not replace the last successful report.

## What gets screened

- **Universe:** The [trade[XYZ] specification](https://docs.trade.xyz/perpetuals/specifications-and-schedules/specification-index)
  classifies underlyings; Hyperliquid's [public info endpoint](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint)
  confirms each XYZ contract is listed and not marked delisted. Only documented
  Nasdaq/NYSE common shares with USD references are in scope; this is not every
  global stock, USD depositary receipt, or Hyperliquid deployer. Exact ticker
  joins are checked against SEC issuer records and Yahoo's equity listing.
- **Fundamentals:** SEC EDGAR company facts and filing metadata. Earnings and
  cash flow are from the latest full fiscal year, plus current year-to-date
  minus comparable prior year-to-date if there is a newer 10-Q. Free cash flow
  is operating cash flow less purchases of PP&E, productive assets, or other
  PP&E, using one tag consistently across the window. The report links the
  filings, shows the earnings and capex tags so their scope can be checked,
  and links a recent 8-K when available for manual event review.
- **Market data:** Yahoo supplies underlying USD market cap, sector and
  split/dividend-adjusted closes. Hyperliquid funding, daily notional volume
  and mark/oracle difference are execution context, not stock valuation inputs.
  The report includes source links and separates filing, quote, and scan dates.

## Read the results

Earnings and free-cash-flow yields each contribute up to 45 points, linearly
from zero to a 12% yield. The adjusted return over 126 sessions contributes up
to 10 points, linearly from −20% to +20%. Candidates come first, then the
remaining scored names, then unranked names. A candidate must have both yields
positive and an average yield of at least 5%; the screen can return none.
Recent prices and a recent filing are required. Missing or ambiguous facts
are not treated as zero, and financial and real-estate sectors are excluded
because operating cash flow is not comparable. Check the coverage totals
before interpreting results; a partial result can include unavailable names.
The command exits nonzero if a required provider cannot start the screen,
rate-limits it, or no requested stock has enough data to evaluate.

This is a current-snapshot research heuristic, not an estimate of intrinsic
value, a backtest, or a buy signal. It does not normalize sector, cyclicality,
one-off earnings, leverage, or dilution; review these and recent filings
before advancing a candidate. Prices may be delayed. The underlying equity is
not the perpetual: funding, liquidity, fees, and any dislocation require
separate checks before paper execution.
