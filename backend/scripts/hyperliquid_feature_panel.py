"""Read-only multi-source feature panel for the Hyperliquid S&P 500 perp."""

import json
import time

import httpx
import numpy as np
import pandas as pd
import yfinance as yf

from scripts.hyperliquid_leverage import BAR, digest, fetch_tape, ms

WINDOW = ("2026-11-01", "2026-11-29")
EXPECTED_REFERENCE_SESSIONS = "107a7835b7391bc2e124963f33ff0a9f5b134e27b77ef299c988612aa19a68d7"


def asof_features(decisions, releases, max_age):
    """Join the last strictly available release; stale values remain missing."""
    ordered = (decisions, releases.index)
    observed = pd.DatetimeIndex(releases["observed_at"])
    if (any(d.tz is None or not d.is_unique or not d.is_monotonic_increasing or d.hasnans
            for d in ordered)
            or observed.tz is None or observed.hasnans
            or (observed > releases.index).any() or max_age <= pd.Timedelta(0)):
        raise ValueError("need ordered aware releases, observation times and positive freshness")
    available = releases.copy()
    available.index = available.index.tz_convert("UTC").rename("available_at")
    available["observed_at"] = observed.tz_convert("UTC")
    joined = pd.merge_asof(
        pd.DataFrame({"decision_at": decisions.tz_convert("UTC")}),
        available.reset_index(), left_on="decision_at", right_on="available_at",
        allow_exact_matches=False,
    ).set_index("decision_at")
    joined["fresh"] = (joined.index - joined["observed_at"]) <= max_age
    columns = releases.columns.drop("observed_at")
    joined.loc[~joined["fresh"], columns] = np.nan
    return joined


def venue_releases(tape):
    end = pd.to_datetime(tape.time + BAR, unit="ms", utc=True)
    close = pd.Series(tape.ohlcv[:, 3])
    volume = pd.Series(tape.ohlcv[:, 4])
    past = volume.shift().rolling(42)
    scale = past.std(ddof=0).replace(0., np.nan)
    traded = (volume > 0).rolling(7).sum() == 7
    volatility = np.sqrt(np.log(close).diff().pow(2).rolling(6).sum()).where(traded)
    return pd.DataFrame({
        "observed_at": end,
        "funding_24h_bps": pd.Series(tape.funding.sum(axis=1)).rolling(6).sum().to_numpy() * 10_000,
        "realized_vol_24h_pct": volatility.to_numpy() * 100,
        "volume_z_7d": ((volume - past.mean()) / scale).to_numpy(),
        "traded_bars_24h": (volume > 0).rolling(6).sum().to_numpy(),
    }, index=end + pd.Timedelta(minutes=1))


def reference_releases(close, column, *, return_sessions=None):
    days = close.index.tz_localize(None).normalize().tz_localize("UTC")
    values = close.to_numpy(dtype=float)
    if (not len(days) or not days.is_unique or not days.is_monotonic_increasing or days.hasnans
            or not np.isfinite(values).all() or (values <= 0).any()):
        raise ValueError(f"invalid reference series: {column}")
    if return_sessions is not None:
        values = close.pct_change(periods=return_sessions, fill_method=None).to_numpy() * 100
    # US cash sessions end before this conservative UTC availability boundary.
    return pd.DataFrame({"observed_at": days, column: values}, index=days + pd.Timedelta(days=1))


def build_panel(decisions, tape, sp500, vix):
    sources = {
        "venue": (venue_releases(tape), pd.Timedelta(hours=8)),
        "sp500": (reference_releases(sp500, "return_5_sessions_pct", return_sessions=5),
                  pd.Timedelta(days=5)),
        "vix": (reference_releases(vix, "close"), pd.Timedelta(days=5)),
    }
    return pd.concat(
        [asof_features(decisions, frame, age).add_prefix(f"{name}_")
         for name, (frame, age) in sources.items()], axis=1,
    )


def main():
    start, end = map(pd.Timestamp, WINDOW)
    decisions = pd.date_range(start + pd.Timedelta(hours=4), end, freq="D", tz="UTC", inclusive="left")
    warmup = (start - pd.Timedelta(days=8)).strftime("%Y-%m-%d")
    reference_start = (start - pd.Timedelta(days=30)).strftime("%Y-%m-%d")
    with httpx.Client(timeout=30, event_hooks={"request": [lambda _: time.sleep(2.5)]}) as client:
        tape = fetch_tape(client, "xyz:SP500", ms(warmup), ms(WINDOW[1]))
    sp500, vix = [
        yf.Ticker(symbol).history(start=reference_start, end=WINDOW[1], auto_adjust=False)["Close"]
        for symbol in ("^GSPC", "^VIX")
    ]
    if any(digest(series.index.strftime("%Y-%m-%d").tolist()) != EXPECTED_REFERENCE_SESSIONS
           for series in (sp500, vix)):
        raise ValueError("reference data did not cover the frozen NYSE session calendar")
    panel = build_panel(decisions, tape, sp500, vix)
    features = panel.select_dtypes(include="number")
    print(json.dumps({
        "window": WINDOW,
        "source_sha256": {
            "xyz:SP500": tape.digest(),
            **{symbol: digest([series.index.strftime("%Y-%m-%d").tolist(), series.tolist()])
               for symbol, series in (("^GSPC", sp500), ("^VIX", vix))},
        },
        "fresh_decisions": {key: int(panel[f"{key}_fresh"].sum()) for key in ("venue", "sp500", "vix")},
        "nonmissing_features": features.count().to_dict(),
        "rows": json.loads(panel.reset_index().to_json(orient="records", date_format="iso", double_precision=15)),
    }, allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
