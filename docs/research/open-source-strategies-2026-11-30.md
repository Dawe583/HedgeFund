# Open-source GitHub trading strategies: multi-year evaluation

**Verdict: no pass.** None of the five credible open-source GitHub strategies
cleared the **+3 pp/year** excess CAGR hurdle over dividend-reinvested S&P 500
(`^SP500TR`) in the 2019–2026 holdout after realistic costs. The frozen
development winner (`quantjourney_vol_trend`) returned **+8.80% stress CAGR**
versus **+16.97%** for `^SP500TR` (**−8.17 pp/yr**, 95% lower bounds
**−13.99 / −13.67 pp**, adverse drawdown **34.20%**). Paper/research only; no
live or paper desk changes were made.

## Open-source GitHub survey

Selected candidates are distinct, published, rule-based strategies from active
open-source repositories targeting equity indices, sectors/stocks, and gold.
No GPL code was vendored into this MIT repository; every rule was implemented
cleanly from its published equations.

| Strategy | GitHub provenance & license | Core rule | Status |
| --- | --- | --- | --- |
| `pysystemtrade_ewmac` | [pst-group/pysystemtrade](https://github.com/pst-group/pysystemtrade) (GPLv3 design reference; clean-room MIT impl) | Multi-speed EWMAC(16/64, 64/256) vol-normalized trend forecasts (`[-20, 20]`, FDM 1.08), long-only, inverse 25d vol sizing to 15% target vol, capped at 1.0× | Tested |
| `keller_vaa` | [SimonKreis/keller-strategies](https://github.com/SimonKreis/keller-strategies), [penny-vault/vigilant-asset-allocation](https://github.com/penny-vault/vigilant-asset-allocation) (MIT / SSRN 2017) | Monthly `13612W` weighted momentum; 100% top offensive (`SPY, QQQ, IWM, XLF, GLD`) if all offensive > 0, else 100% top positive defensive (`TLT, XLU`) or cash | Tested |
| `quantjourney_vol_trend` | [QuantJourneyOrg/quantjourney-bt](https://github.com/QuantJourneyOrg/quantjourney-bt) (`example_weights_17_vol_target_trend.py`, Apache 2.0) | Monthly `SMA(50) > SMA(200)` active basket (equal weight capped at 34%/asset), scaled to 15% 63d realized portfolio vol, capped at 1.25× gross | Tested (dev winner) |
| `tsmom_moskowitz` | [FrancoisRost1/tsmom-engine](https://github.com/FrancoisRost1/tsmom-engine), [pandyclaw/quant-portfolio](https://github.com/pandyclaw/quant-portfolio) (MIT; Moskowitz et al. 2012) | Monthly long-only 252-session return sign, sized inversely to 60d EWM annualized volatility targeting 15% sum-of-component vol, capped at 1.0× | Tested |
| `qc_ibs_trend` | [QuantConnect/Lean](https://github.com/QuantConnect/Lean) (`GlobalEquityMeanReversionIBSAlpha.py`, Apache 2.0) | Daily Internal Bar Strength `(C-L)/(H-L)` mean reversion on `SPY, QQQ, IWM, GLD`: enter when `Close > SMA(200)` and `IBS < 0.25`, exit on `IBS > 0.75` or trend break | Tested |
| HFT / L2 MM & Hyperliquid arb bots | `xsa-dev/hyperliquid-backtest`, Hummingbot, grid bots | Require tick/L2 queue-position and latency simulation; daily/4h OHLCV replays cannot validate fills (see [l2-fill-comparison.md](l2-fill-comparison.md)) | Excluded |
| Crypto-only & GA/RL bots | `freqtrade-strategies`, FinRL defaults, hyperopt/GA repos | High-turnover altcoin indicator rules or unvalidated black-box optimization prone to severe overfitting; outside indices/stocks/gold mandate | Excluded |

## Protocol

- **Universe:** `SPY`, `QQQ`, `IWM`, `XLF`, `XLU`, `GLD`, `TLT` (liquid
  longstanding ETF proxies for indices, sectors, gold, and defensive duration;
  avoids hindsight-selected single stocks, though still not survivorship-free).
  Benchmark: Yahoo `^SP500TR` (dividend-reinvested S&P 500, zero fees).
  Financing reference: Yahoo `^IRX` (13-week T-bill yield, lagged 2 NYSE
  sessions, max 7-day staleness).
- **Chronological split:** **Development** 2007-01-01 to 2019-01-01 (3,020
  NYSE sessions, warm-up from 2005-12-01); **Holdout** 2019-01-01 to
  2026-11-01 (1,969 NYSE sessions, warm-up from 2017-10-01). Both windows
  verify exact frozen NYSE session calendars. Prior S&P 500 studies in this
  repo overlap 2019–2026, so this is a chronological split for these
  candidates, not wholly untouched market history.
- **Anti-lookahead & locking:** Every rule uses strictly prior session OHLC
  (`shift(1)`), verified by future-truncation unit tests. The CLI refuses to
  download or score the `test` window without a `develop` `--lock` file whose
  `code_sha256` matches the running code.
- **Costs, financing, and risk:** 5 / 15 bps per side (base / stress) on all
  traded notional including entry and terminal liquidation; borrowed cash
  (`cash < 0`) accrues `max(^IRX, 0) + 250 / 450 bps` annualized over calendar
  days. Simultaneous-low adverse marks bound intrabar drawdown and trigger a
  modeled wipe at 25% maintenance on borrowing books. Cash earns 0%.
- **Selection & decision gate:** Pick the single development strategy with
  highest stress CAGR among those with no wipe and stress adverse drawdown
  `< 30%`. Holdout passage requires `development_eligible`, no wipe, stress
  adverse drawdown `< 30%`, and **both** one-sided 95% paired circular
  block-bootstrap lower bounds (3- and 6-month blocks, 20,000 draws) on stress
  excess CAGR vs `^SP500TR` to exceed **+3.00 pp/yr**.

## Development selection (2007–2018, frozen before test)

`^SP500TR` returned **7.12% CAGR** with **55.25%** marked drawdown over 3,020
sessions. `quantjourney_vol_trend` was the sole candidate to beat the index
under stress while staying under the 30% adverse-drawdown cap and was locked
before downloading any test data.

| Candidate | Base CAGR | Stress CAGR | Stress excess | Stress adverse DD | Modeled 50%-DD ruin (20 / 60d) | Stress fees / financing | Eligible |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| **`quantjourney_vol_trend`** | 8.93% | **8.15%** | +1.03 pp | 25.33% | 0.0% / 0.0% | $1,095 / $2,016 | **Yes — selected** |
| `tsmom_moskowitz` | 6.76% | 6.55% | −0.57 pp | 13.64% | 0.0% / 0.0% | $587 / $0 | Yes |
| `keller_vaa` | 7.99% | 6.49% | −0.64 pp | 26.72% | 0.0% / 0.0% | $4,014 / $0 | Yes |
| `pysystemtrade_ewmac` | 5.36% | 4.90% | −2.22 pp | 14.24% | 0.0% / 0.0% | $1,065 / $0 | Yes |
| `qc_ibs_trend` | 0.19% | −4.17% | −11.30 pp | 41.36% | 0.0% / 0.0% | $6,654 / $0 | No (DD > 30%) |

## Holdout result (2019–2026): no candidate beat S&P 500

January 2, 2019–October 30, 2026 (1,969 NYSE sessions). `^SP500TR` returned
**16.97% CAGR**, **33.79%** marked drawdown, and **0.1% / 0.0%** conditional
1-year 50%-drawdown frequency. The formal test evaluates only the locked
winner; the remaining four candidates are disclosed below for transparency,
not to select a new winner.

| Book | Base CAGR | Stress CAGR | Stress excess | Stress adverse DD | Modeled 50%-DD ruin (20 / 60d) | Stress fees / financing |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `^SP500TR` (benchmark) | 16.97% | 16.97% | — | 33.79% (marked) | 0.1% / 0.0% | — |
| `passive_spy` (control) | 16.85% | 16.82% | −0.15 pp | 35.11% | 0.1% / 0.0% | $66 / $0 |
| `equal_weight` (control) | 13.12% | 13.05% | −3.91 pp | 27.65% | 0.0% / 0.0% | $124 / $0 |
| **`quantjourney_vol_trend` (locked)** | **9.57%** | **8.80%** | **−8.17 pp** | **34.20%** | **0.0% / 0.1%** | **$624 / $1,398** |
| *Diagnostic disclosure (not eligible for selection):* | | | | | | |
| `tsmom_moskowitz` | 6.56% | 6.35% | −10.62 pp | 18.11% | 0.0% / 0.0% | $297 / $0 |
| `pysystemtrade_ewmac` | 6.49% | 5.99% | −10.98 pp | 13.73% | 0.0% / 0.0% | $695 / $0 |
| `qc_ibs_trend` | 4.85% | −0.40% | −17.37 pp | 16.75% | 0.0% / 0.0% | $6,121 / $0 |
| `keller_vaa` | 0.26% | −1.17% | −18.14 pp | 52.30% | 0.0% / 0.0% | $1,633 / $0 |

- **Locked winner inference (`quantjourney_vol_trend`):** 95% one-sided paired
  circular block-bootstrap lower bounds on stress excess CAGR were **−13.99 pp**
  (3-month blocks) and **−13.67 pp** (6-month blocks), far below the +3.00 pp
  hurdle. Stress adverse drawdown (34.20%) also exceeded the 30% cap. No wipe
  occurred.
- **Why each family failed the +3 pp/yr return hurdle:**
  - `quantjourney_vol_trend` de-risked during V-shaped volatility spikes
    (2020) and paid $1,398 in margin financing during 2023–2025 high-rate
    periods.
  - `pysystemtrade_ewmac` and `tsmom_moskowitz` cut stress adverse drawdown
    roughly in half (13.73% and 18.11% vs 33.79% for the index) with 0%
    modeled 50%-DD ruin, but conservative 15% vol-budgeted sizing left large
    zero-yield cash balances during a strong equity bull run.
  - `qc_ibs_trend` daily mean reversion was positive before heavy costs
    (+4.85% base in 2019–2026) but turned negative under 15 bps stress
    (−0.40%, $6,121 fees on $10,000 initial capital).
  - `keller_vaa` suffered a 52.30% stress adverse drawdown (−1.17% CAGR) when
    the 2022–2023 rate-hike bear market hit both equities and its `TLT`
    defensive leg simultaneously.
- **Hyperliquid primary transfer caveat:** This ETF proxy test models 5/15 bps
  costs and zero perpetual funding. On Hyperliquid HIP-3 equity/gold perps
  (`xyz:SP500`, `xyz:XYZ100`, `xyz:NVDA`, `xyz:TSLA`, `xyz:GOLD`), venue
  history only begins in March/April 2026 (~8 months, insufficient for a
  multi-year split) and carries higher modeled fills (14/47 bps) plus signed
  hourly funding; strategies that already trail `^SP500TR` by 8–18 pp/yr on
  cheaper ETF proxies are not candidates for Hyperliquid deployment without a
  new, validated edge.

## Reproduce from `backend/`

```sh
(
  set -e
  out=$(mktemp -d "$PWD/oss-eval.XXXXXX")
  uv run --locked python -m scripts.open_source_strategies develop --lock "$out/lock.json" --save-input "$out/dev-inputs.json" > "$out/dev-report.json"
  uv run --locked python -m scripts.open_source_strategies develop --lock "$out/lock.json" --read-input "$out/dev-inputs.json" > "$out/dev-replayed.json"
  cmp "$out/dev-report.json" "$out/dev-replayed.json"
  uv run --locked python -m scripts.open_source_strategies test --lock "$out/lock.json" --save-input "$out/test-inputs.json" > "$out/test-report.json"
  uv run --locked python -m scripts.open_source_strategies test --lock "$out/lock.json" --read-input "$out/test-inputs.json" > "$out/test-replayed.json"
  cmp "$out/test-report.json" "$out/test-replayed.json"
  uv run --locked pytest -q tests_trading/test_open_source_strategies.py
)
```

Both development and holdout runs reproduced byte-for-byte offline from their
archived inputs. Market-data snapshots are retained in the research session, not
distributed in the repository; fresh downloads from Yahoo may produce different
hashes if provider data is restated, while `--read-input` verifies offline
determinism against any saved archive:

| Artifact | SHA-256 |
| --- | --- |
| Code (`code_sha256` in lock) | `04ad6ec42d6fd82a8c438e32d224491eedf602640f09d272221df3a2bf534195` |
| Development source roster (`development_sha256`) | `c313ff1c33cd5d6c6dd66dd8875fc738f931d46c80336cc850cfcb8e66a18116` |
| Development input archive | `c2e38e72bb8309423b7dc3cc9d76a475fed05139c78c7a452c87de10d041e36d` |
| Development report | `65805be40ad8f197b498916b0d581ed9998d393e011404379c0552b611bd2c81` |
| Holdout input archive | `668e432d2d492e66ca10f3e17b8f630d9659f8dfba8df615f2986926a37a80f8` |
| Holdout report (locked) | `628caea17fcfe077a5b23622cac8f276cb880ebecdc7b5b3ecc62b1fe6bfd918` |
| Holdout report (`--disclose-all`) | `a88b44aa881e7492154e8dc8990905e564ff7df0d8bb96ac8199f20d9884abab` |
