# SPY Turn-of-the-Month and SPY/QQQ Uptrend Dip-Buying Evaluation (2026-11-30)

**Verdict: No pass (`cleared_historical_screen: false`).** None of the four locked calendar or uptrend dip-buying rules beat dividend-reinvested S&P 500 (`^SP500TR`) after stress costs in either development (2007–2018) or holdout (2019–2026), and none approached the +3 pp/year hurdle. Paper/research only; no live or paper promotion.

## Protocol and Rules

- **Universe & benchmark:** `SPY`, `QQQ` against `^SP500TR` with lagged `^IRX` financing on the frozen NYSE calendars from `backend/scripts/multi_asset_replay.py` (dev `2007-01-01` to `2019-01-01`, 3,020 sessions; holdout `2019-01-01` to `2026-11-01`, 1,969 sessions).
- **Costs & financing:** Base 5 bps/side + `max(^IRX, 0) + 250 bps` annual borrow spread; stress 15 bps/side + `max(^IRX, 0) + 450 bps` spread, $10,000 initial capital, 25% maintenance margin.
- **Locked candidates (zero parameter sweeps):**
  - `spy_tom_cash`: 100% `SPY` over the canonical 4-session turn-of-month window `[-1, +1, +2, +3]` (enter close of day `-2`, exit close of day `+3`), cash outside.
  - `spy_tom_overlay`: 100% `SPY` baseline boosted to 125% `SPY` during the same 4-session window.
  - `spy_qqq_rsi2_dip`: strictly causal Connors `RSI(2) < 10` entry while `Close > SMA(200)`, exit on `Close > SMA(5)` or `Close <= SMA(200)`, 50% cap per ETF (100% max gross).
  - `spy_qqq_dip_overlay`: `SPY` core (100% when `Close > SMA(200)`, else 50%) plus 25% `QQQ` during `QQQ` uptrend `RSI(2) < 10` dips (125% max gross).
- **LLM-agent repos skipped:** Trending GitHub LLM trading repos (`TradingAgents`, `Vibe-Trading`, `hypergrok-trading-desk`) were intentionally excluded from historical backtests because pre-cutoff LLM knowledge contaminates multi-year out-of-sample tests.

## Development Selection (2007-01-01 to 2019-01-01)

Benchmark `^SP500TR`: **7.12% CAGR**, 55.25% marked drawdown.

| Strategy | Base CAGR | Stress CAGR | Stress Excess | Adverse DD | 20d/60d 50%-DD Freq | Stress Fees / Fin | Eligible (<30% DD) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `spy_qqq_rsi2_dip` (locked winner) | 2.08% | 0.47% | −6.65 pp | 13.88% | 0.0% / 0.0% | $3,084 / $0 | Yes |
| `spy_tom_cash` | 0.18% | −2.22% | −9.34 pp | 27.08% | 0.0% / 0.0% | $3,820 / $0 | Yes |
| `spy_qqq_dip_overlay` | 7.05% | 6.19% | −0.94 pp | 39.28% | 0.0% / 0.0% | $1,847 / $233 | No |
| `spy_tom_overlay` | 6.79% | 6.01% | −1.11 pp | 58.49% | 0.1% / 0.4% | $1,476 / $416 | No |

## Holdout Test (2019-01-01 to 2026-11-01)

Benchmark `^SP500TR`: **16.97% CAGR**, 33.79% marked drawdown.

| Strategy | Base CAGR | Stress CAGR | Stress Excess | Adverse DD | 20d/60d 50%-DD Freq | Stress Fees / Fin | 95% LB (3m / 6m) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `spy_qqq_rsi2_dip` (locked) | 3.07% | 1.29% | −15.68 pp | 12.79% | 0.0% / 0.0% | $2,091 / $0 | −24.60 / −24.01 pp |
| `spy_tom_cash` (diag) | 2.80% | 0.34% | −16.63 pp | 19.77% | 0.0% / 0.0% | $2,946 / $0 | — |
| `spy_tom_overlay` (diag) | 17.23% | 16.37% | −0.60 pp | 34.40% | 0.1% / 0.0% | $1,485 / $577 | — |
| `spy_qqq_dip_overlay` (diag) | 14.91% | 14.01% | −2.95 pp | 24.10% | 0.0% / 0.0% | $1,506 / $306 | — |
| `passive_spy` (ref) | 16.85% | 16.82% | −0.15 pp | 35.11% | 0.1% / 0.0% | $66 / $0 | — |

## Findings and Reproducibility

- **Why standalone rules fail:** Sitting in cash 80%+ of sessions caps CAGR far below buy-and-hold while frequent entries/exits burn $2.1k–$3.8k in stress fees on a $10k account.
- **Why overlays still fail:** `spy_tom_overlay` edged `^SP500TR` by +0.26 pp in 2019–2026 base costs (17.23% vs 16.97%), but trailed in 2007–2018 (6.79% vs 7.12%) and fell to −0.60 pp under stress costs and margin financing, with 34.40%–58.49% adverse drawdown.
- **Determinism:** Both dev and holdout runs reproduced byte-for-byte offline via `--read-input`. Market-data snapshots remain in the research session, not in git; fresh Yahoo downloads may differ if restated.
- **Lock fingerprints:** `code_sha256=fad0d831a87ff589edb7ec0de69876d7572fb10ad5ee992d1b452f5736929322`, `development_sha256=097cd6da6ed7449cefc8f5f6c9ef1a031955ade2f43f2e7c17c1bf82187c4e8f`.

```bash
cd backend
uv run --locked python -m scripts.spy_calendar_dip_strategies develop --lock /tmp/cal_dip_run/lock.json --save-input /tmp/cal_dip_run/dev-inputs.json
uv run --locked python -m scripts.spy_calendar_dip_strategies test --lock /tmp/cal_dip_run/lock.json --disclose-all --save-input /tmp/cal_dip_run/test-inputs.json
```
