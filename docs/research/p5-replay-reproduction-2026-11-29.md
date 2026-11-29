# P5 reproduction record: independent carry replay

**Result: PASS.** The fixed replay in
[local-execution-handoff.md](../design/local-execution-handoff.md) package P5
reproduced the published
[independent profitability check](independent-profitability-2026-11-29.md)
to its reported precision on checksum-verified Binance Public Data at commit
[`f25f4f3`](https://github.com/Dawe583/HedgeFund/commit/f25f4f31dd0b5d4d0949950b9458651bad34519d).
This record confirms the published numbers, not new evidence: the window is not
a fresh holdout and this changes no verdict.

## What ran

- Tested commit: `f25f4f3` (main, clean checkout), Linux, Python 3.12 + uv.
- `cd backend && uv run --locked pytest -q tests_trading/test_independent_profitability.py
  tests_trading/test_carry.py tests_trading/test_carry_paper.py
  tests_trading/test_funding.py tests_trading/test_search.py` — **62 passed**.
- `uv run --locked python -m scripts.independent_profitability --cache <scratch>`
  in a fresh `mktemp` scratch archive; no API keys. Raw archive cache and JSON
  kept out of Git per the work contract.
- Artifacts (on the executing session's VM): scratch dir
  `/tmp/hedgefund-p5.PXhNor/` — `replay.json` (full JSON output),
  `replay.err` (stderr log), `archive/` (159 checksummed zips + FRED CSV).
  Scratch paths are ephemeral; the committed evidence is the fingerprints and
  tables below, which any re-run can regenerate.

## Fingerprints and window

| Check | Report | Reproduced |
|---|---|---|
| Binance archive (159 paths → verified digests) | `c35fa2b0…e03d0` | `c35fa2b0d6e6cad7ca5fbc46904aa253ac2e52245b1dba6ee4bd9eec9c2e03d0` |
| FRED DGS3MO CSV | `f2097b6f…d67e` | `f2097b6fcf904728507eb0c7bc3bec3b980a9756e15e6907de46be21c0b8d67e` |
| Window | 2025-11-01 → 2026-11-01 UTC (end exclusive) | identical |
| Funding events per symbol | 1,095 (8h grid, ≤1 min jitter) | 1,095; max jitter 26 ms |
| Cash reference (DGS3MO accrual) | +3.90% | +3.900% |

## Carry on committed capital (expected vs actual)

| Market | Metric | Report | Reproduced |
|---|---|---:|---:|
| BTCUSDT | funding / basis / base net / stress net | +1.264% / +0.004% / +1.07% / +0.88% | +1.264% / +0.004% / +1.07% / +0.88% |
| | base max drawdown, excess vs cash | −0.15%, −2.83 pp | −0.15%, −2.83 pp |
| | 28-day bootstrap CI (pp) | [−3.42, −2.29] | [−3.42, −2.29] |
| ETHUSDT | funding / base net / stress net | +0.884% / +0.70% / +0.52% | +0.884% / +0.70% / +0.52% |
| | base max drawdown, excess vs cash | −0.17%, −3.20 pp | −0.17%, −3.20 pp |
| | 28-day bootstrap CI (pp) | [−3.71, −2.74] | [−3.71, −2.74] |
| SOLUSDT | funding / base net / stress net | +0.025% / −0.15% / −0.31% | +0.025% / −0.15% / −0.31% |
| | base max drawdown, excess vs cash | −0.46%, −4.05 pp | −0.46%, −4.05 pp |
| | 28-day bootstrap CI (pp) | [−4.67, −3.49] | [−4.67, −3.49] |

Base costs charged 14/9 bps per side on spot/perp, stress 25/20 bps, entry and
exit — all returns on committed capital (spot purchase plus separate 1x perp
collateral). Base carry was positive in 3 of 4 quarters for BTC and ETH, as
reported. BTC spot buy-and-hold reproduced at −29.22% gross.

## Directional controls (expected vs actual)

| Control | Report | Reproduced |
|---|---:|---:|
| ScalpTrend base / stress | −1.47% (22) / −1.88% (21) | −1.47% (22) / −1.88% (21) |
| TrendMomentum base / stress | +6.75% (1) / +6.69% (1) | +6.75% (1) / +6.69% (1) |

## Verdict

`P5 / PASS` for the fixed-replay portion. Every published number, fingerprint,
count and interval reproduced at the precision the report publishes. Per the roadmap, the prospective
frozen-protocol decision note is **not** part of this package execution: it
needs David's sign-off (and resolution of the declared 3/5 bp vs coded
0.3/0.5 bp cost-band mismatch) before any prospective observation is collected.
No strategy, ledger, gate or deployment state changed.
