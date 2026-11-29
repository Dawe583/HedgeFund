# L2 fill comparison: Nautilus and HftBacktest

Use this offline diagnostic to compare simulated fills without changing
Nautilus, the research ledger, or any trading or promotion gate. It runs
each order in its own replay: a buy IOC at the initial ask and a post-only
buy at the initial bid. HftBacktest uses its risk-adverse queue model;
Nautilus uses its L2 queue-position and liquidity-consumption modes.

From the repository root, with Tardis CSV files for the same Binance USD-M
BTCUSDT capture:

```sh
uv run --script scripts/compare_l2_fills.py \
  --depth incremental_book_L2.csv.gz --trades trades.csv.gz \
  --duration-ms 5000 --lots 10
```

The depth file must start with one two-sided snapshot. Both files must cover
the requested window. Use daily exports starting at their original capture
start: a trade CSV alone cannot prove that its beginning was not clipped.
Use the venue's price tick for that capture (`--tick-size 0.01` for a
cent-tick capture; the default is `0.1`). Both engines use the recorded receiver timestamps as
their only clock, with zero simulated latency. Trades precede depth
updates on receiver-time ties. The JSON hashes the ordered normalized rows
`timestamp_ns,kind,side,price_ticks,quantity_lots`, one per line.

## Recorded sample

The first five seconds from the initial snapshot at 00:00:01.007999 UTC
on 2025-08-01 produced 14,414 normalized events from Tardis's Binance USD-M
BTCUSDT [book updates][book] and [trades][trades]. The first 2 MiB
of each gzip (HTTP byte range `0-2097151`) covered the window. No raw data
is included in this repo. Normalized event SHA-256:
`1b2a48cbad72929ce56971e1a2af64c7d40bcaaa5c362f5e1fd34afa1209d0c9`.

| Separate buy probe | Nautilus 1.231.0 | HftBacktest 2.4.4 |
|---|---:|---:|
| IOC at the ask | 0.010 BTC at 115,697.4 USDT | 0.010 BTC at 115,697.4 USDT |
| Post-only at the bid | 0.010 BTC at 115,697.3 USDT | 0.010 BTC at 115,697.3 USDT |

This is one replay smoke test, not validation of either model against
actual execution. L2 does not reveal individual queue positions. Neither
the receive-time approximation nor simulated fill agreement measures
exchange or order latency, fees, market impact, or profitability.

Synthetic checks cover both filled probes, partial and unfilled resting
bids, empty snapshot levels, alternate ticks, and invalid timing or size:

```sh
uv run --python 3.12 --with hftbacktest==2.4.4 --with nautilus-trader==1.231.0 \
  python -m unittest scripts.test_compare_l2_fills
```

[book]: https://datasets.tardis.dev/v1/binance-futures/incremental_book_L2/2025/08/01/BTCUSDT.csv.gz
[trades]: https://datasets.tardis.dev/v1/binance-futures/trades/2025/08/01/BTCUSDT.csv.gz
