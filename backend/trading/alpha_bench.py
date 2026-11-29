"""Alpha bench — the vendored factor zoos measured on OUR universes.

The Vibe-Trading CSI 300 study's rank IC and practical effect thresholds
are retained. Inference uses Newey–West standard errors across bars and
Holm correction across the factor family, not the study's IID t-statistic.
This is a factor screen, not a trading or out-of-sample validation gate.

The honest differences from their study, declared: our universes are small
(10 crypto / 6 equity-index-metals vs CSI 300), so cross-sectional ranks
carry less information per bar and the power is correspondingly lower —
the bench measures what the alpha does on OUR tape, not theirs, which is
the only question this program ever asks. Alphas needing factor extras
(mkt_ret/smb/hml) get cross-sectionally constructed proxies: mkt_ret is
the equal-weight universe return, smb/hml are decomposition proxies
documented in the panel builder — a step below Fama-French construction
and the honest ceiling for a 6-16 asset universe.
"""

from __future__ import annotations

import argparse
import importlib
import json
import pkgutil

import numpy as np
import pandas as pd

import trading.factors.zoo.alpha101 as alpha101_pkg
import trading.factors.zoo.gtja191 as gtja191_pkg
from trading.search import OOS_SPLIT

METHODOLOGY = "rank-ic-hac-holm-phase-a-v2"
YAHOO_US_DAILY = {"SPY", "QQQ", "IWM", "DIA", "GLD", "SLV"}


def phase_a_open_cutoff(timeframe: str, venues: dict[str, str | None]) -> pd.Timestamp:
    if not isinstance(timeframe, str):
        raise ValueError("timeframe must be a positive fixed bar duration")
    duration = pd.Timedelta(timeframe.removesuffix("d") + "D" if timeframe.endswith("d") else timeframe)
    if pd.isna(duration) or duration <= pd.Timedelta(0):
        raise ValueError("timeframe must be a positive fixed bar duration")
    # Yahoo labels these daily US sessions by date, and they close the same UTC day.
    if (
        duration == pd.Timedelta(days=1) and venues.keys() <= YAHOO_US_DAILY
        and set(venues.values()) == {"yahoo"}
    ):
        return OOS_SPLIT
    # A candle that closes at the split is excluded along with later candles.
    return OOS_SPLIT - duration


def load_panel(
    research_db: str, symbols: list[str], timeframe: str, *, venue: str | None = None,
    open_before: pd.Timestamp | None = None,
) -> dict[str, pd.DataFrame]:
    """Wide OHLCV panel: column per symbol, aligned on the union index,
    forward-filled — the zoo's input contract. Rows where fewer than half
    the universe has data are dropped rather than filled into fiction."""
    from trading.models import make_engine, make_session_factory
    from trading.storage import load_candles_df

    engine = make_engine(research_db)
    sf = make_session_factory(engine)
    frames = {}
    with sf() as session:
        for sym in symbols:
            df = load_candles_df(
                session, sym, timeframe, venue=venue,
                open_before=open_before.to_pydatetime() if open_before is not None else None,
            )
            if not df.empty:
                frames[sym] = df
    engine.dispose()
    if len(frames) < 2:
        raise SystemExit(f"panel needs >= 2 symbols with data, got {list(frames)}")

    union = pd.DatetimeIndex(sorted(set().union(*[f.index for f in frames.values()])))
    panel: dict[str, pd.DataFrame] = {}
    for col in ("open", "high", "low", "close", "volume"):
        wide = pd.DataFrame({s: f[col].reindex(union, method="ffill") for s, f in frames.items()})
        panel[col] = wide
    # rows where less than half the universe trades: crypto trades 24/7,
    # equities don't — the intersection rows are the honest shared tape
    coverage = panel["close"].notna().mean(axis=1)
    keep = coverage >= 0.5
    panel = {c: w.loc[keep] for c, w in panel.items()}
    # drop still-empty columns (asset never overlaps)
    alive_cols = panel["close"].notna().any()
    live = list(alive_cols[alive_cols].index)
    panel = {c: w[live] for c, w in panel.items()}

    # cross-sectional extras: equal-weight market return + smb/hml proxies
    rets = panel["close"].pct_change(fill_method=None)
    mkt = rets.mean(axis=1)
    spread = rets.std(axis=1)
    for name, series in (("mkt_ret", mkt), ("smb", spread), ("hml", mkt.rolling(20).mean() - mkt)):
        panel[name] = pd.DataFrame({s: series for s in live}, index=panel["close"].index)
    panel["close"].attrs["instrument_types"] = {s: frames[s].attrs["instrument_type"] for s in live}
    panel["close"].attrs["venues"] = {s: frames[s].attrs["venue"] for s in live}
    return panel


def iter_zoo():
    """(alpha_id, compute_fn, meta) for every alpha in both vendored zoos."""
    for pkg, prefix in ((alpha101_pkg, "alpha101"), (gtja191_pkg, "gtja191")):
        for m in pkgutil.iter_modules(pkg.__path__):
            if not m.name.startswith("alpha"):
                continue
            mod = importlib.import_module(f"{pkg.__name__}.{m.name}")
            compute = getattr(mod, "compute", None)
            if compute is not None:
                yield f"{prefix}_{m.name.split('_')[-1]}", compute, getattr(mod, "__alpha_meta__", {})


def rank_ic_series(alpha_out: pd.DataFrame, fwd: pd.DataFrame) -> pd.Series:
    """Per-bar Spearman rank correlation between alpha values and forward
    returns. Rank only jointly observed assets, keeping missing bars as NaN."""
    alpha = alpha_out.reindex_like(fwd)
    paired = np.isfinite(alpha) & np.isfinite(fwd)
    ar = alpha.where(paired).rank(axis=1)
    fr = fwd.where(paired).rank(axis=1)
    ar = ar.sub(ar.mean(axis=1), axis=0)
    fr = fr.sub(fr.mean(axis=1), axis=0)
    denom = np.sqrt(ar.pow(2).sum(axis=1) * fr.pow(2).sum(axis=1))
    return (ar * fr).sum(axis=1).div(denom.where((paired.sum(axis=1) >= 4) & (denom > 0)))


def _measure_ic(ic: pd.Series, horizon: int) -> dict:
    from statsmodels.regression.linear_model import OLS

    observed = ic.notna()
    measured = ic[observed]
    n = len(measured)
    # shortcut: a minimum of five horizons is a screening floor, not calibrated power.
    minimum = max(30, 5 * horizon)
    if n < minimum:
        return {"verdict": "untestable", "n_periods": n, "reason": f"fewer than {minimum} measured periods"}

    lags = max(horizon - 1, int(4 * (n / 100) ** (2 / 9)))
    # Zero-weight missing bars so they do not enter the mean or collapse time lags.
    fit = OLS(ic.fillna(0.0).to_numpy(), observed.to_numpy(dtype=float)).fit(
        cov_type="HAC", cov_kwds={"maxlags": lags}, use_t=False,
    )
    if not np.isfinite(fit.bse[0]) or fit.bse[0] <= 1e-12:
        return {"verdict": "untestable", "n_periods": n, "reason": "degenerate HAC standard error"}
    return {
        "mean_ic": float(fit.params[0]), "tstat": float(fit.tvalues[0]),
        "p_value": float(fit.pvalues[0]), "hac_lags": lags, "n_periods": n,
        "positive_share": float((measured > 0).mean()),
        "negative_share": float((measured < 0).mean()),
    }


def run_bench(
    research_db: str,
    symbols: list[str],
    timeframe: str,
    *,
    horizon: int = 1,
    alpha_ids: list[str] | None = None,
    venue: str | None = None,
) -> list[dict]:
    """Screen one declared factor family on phase-A forward `horizon`-bar returns."""
    from statsmodels.stats.multitest import multipletests

    if horizon < 1:
        raise ValueError("horizon must be positive")
    if len(set(symbols)) < 4:
        raise ValueError("at least four distinct symbols are required")
    zoo = list(iter_zoo())
    wanted = set(alpha_ids) if alpha_ids is not None else {alpha_id for alpha_id, _, _ in zoo}
    unknown = wanted - {alpha_id for alpha_id, _, _ in zoo}
    if unknown:
        raise ValueError(f"unknown alphas: {sorted(unknown)}")
    open_before = phase_a_open_cutoff(timeframe, dict.fromkeys(symbols, venue))
    panel = load_panel(research_db, symbols, timeframe, venue=venue, open_before=open_before)
    close = panel["close"]
    missing = set(symbols) - set(close.columns)
    if missing:
        raise ValueError(f"unavailable symbols on declared tape: {sorted(missing)}")
    instrument_types = set(close.attrs.get("instrument_types", {}).values())
    if instrument_types and instrument_types <= {"spot", "perp"}:
        if not close.index.to_series().diff().iloc[1:].eq(pd.Timedelta(timeframe)).all():
            raise ValueError(f"missing or misaligned bars on continuous {timeframe} tape; use a contiguous sample")
    fwd = close.shift(-horizon) / close - 1.0
    tape = {
        "timeframe": timeframe, "symbols": list(close.columns),
        "phase": "A",
        "venues": close.attrs.get("venues", dict.fromkeys(close.columns, venue)),
        "first_bar": str(close.index[0]), "last_bar": str(close.index[-1]),
    }
    rows = []
    for alpha_id, compute, meta in zoo:
        if alpha_id not in wanted:
            continue
        try:
            out = compute(panel)
            if not isinstance(out, pd.DataFrame):
                rows.append({"alpha": alpha_id, "verdict": "untestable", "reason": "non-frame output"})
                continue
            finite_share = float(np.isfinite(out.values).mean())
            if finite_share < 0.1:
                rows.append({"alpha": alpha_id, "verdict": "untestable", "reason": f"finite share {finite_share:.2f}"})
                continue
            ic = rank_ic_series(out, fwd)
            stats = _measure_ic(ic, horizon)
            stats["alpha"] = alpha_id
            stats["theme"] = ",".join(meta["theme"][:2]) if isinstance(meta.get("theme"), list) else ""
            rows.append(stats)
        except Exception as exc:
            rows.append({"alpha": alpha_id, "verdict": "untestable", "reason": f"{type(exc).__name__}: {str(exc)[:80]}"})
    if not rows:
        return rows
    # Untestable factors still count toward the prespecified family size.
    rejected, adjusted, _, _ = multipletests([r.get("p_value", 1.0) for r in rows], method="holm")
    for row, significant, p_adjusted in zip(rows, rejected, adjusted, strict=True):
        row.update(methodology=METHODOLOGY, family_size=len(rows), horizon=horizon, tape=tape)
        if "p_value" not in row:
            continue
        row["p_value_adjusted"] = float(p_adjusted)
        if significant and row["mean_ic"] > 0.02 and row["positive_share"] >= 0.55:
            row["verdict"] = "alive"
        elif significant and row["mean_ic"] < -0.02 and row["negative_share"] >= 0.55:
            row["verdict"] = "reversed"
        else:
            row["verdict"] = "dead"
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, help="SQLAlchemy URL for the research database")
    parser.add_argument("--symbols", required=True, help="comma-separated symbols")
    parser.add_argument("--timeframe", required=True)
    parser.add_argument("--venue", required=True, help="use one venue for the entire universe")
    parser.add_argument("--horizon", type=int, default=1, help="forward return in bars")
    args = parser.parse_args()
    symbols = list(dict.fromkeys(s.strip().upper() for s in args.symbols.split(",") if s.strip()))
    try:
        rows = run_bench(args.db, symbols, args.timeframe, horizon=args.horizon, venue=args.venue)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(rows, allow_nan=False))


if __name__ == "__main__":
    main()
