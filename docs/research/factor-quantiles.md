# Factor quantile diagnostic

Use Alphalens Reloaded to see whether one declared factor separates subsequent
returns across its score buckets, and how quickly the bucket members change.
This complements Statsmodels IC screening; it does not make a significance or
promotion decision.

From `backend/`, using a frozen local SQLite research database:

```sh
uv run --locked --group research --with alphalens-reloaded==0.5.1 \
  python -m trading.factor_quantiles \
  --db /absolute/path/to/research.db --scores /absolute/path/to/scores.csv \
  --holding-days 1 --quantiles 2
```

The CSV uses one UTC signal day per row and one Binance spot USDT symbol per
column. Example layout (illustrative score values):

```csv
signal_day,BTCUSDT,ETHUSDT,SOLUSDT,BNBUSDT
2025-01-08,0.01,-0.02,0.05,0.02
2025-01-09,0.03,0.04,-0.04,0.01
```

Declare the factor, universe, dates and holding period before evaluating.
Each score must be available at the signal day's close; the tool does not
produce scores or certify their provenance. It enters at the next UTC open,
exits at the open after the declared holding period, and rejects phase-B
exits, gaps, missing scores, or buckets with fewer than two names.

Each day's return is equal-weight within the bucket, and days are weighted
equally in the summary. Membership turnover is the share of names new to a
bucket versus the previous signal day; it is not notional turnover. The
top-minus-bottom figure subtracts gross bucket returns, not trading P&L.
For multi-day holds the observations overlap. The diagnostic does not
model fees, funding, market impact, position constraints, or execution.

The report records the input fingerprints, sample bounds, library version,
and bucket summaries. It reads the database without writing to the ledger
or changing paper/live behavior.

Alphalens is installed only in the command's temporary environment: its
Empyrical dependency constrains Peewee below the backend's locked version.

An input smoke test used SHA-256-verified Binance Public Data monthly spot
`1d` archives for the four symbols above, with a complete January 2025
grid. Scores were close divided by close seven days earlier minus one;
the run used 22 signals (Jan 8–29), two buckets and one holding day.
Both buckets averaged 9.52% daily membership turnover. This small
single-month run verifies the input path, not the factor's predictive value.
