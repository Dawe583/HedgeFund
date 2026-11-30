"""Read-only multi-source feature panel for the Hyperliquid S&P 500 perp."""

import argparse
from io import StringIO
import json
from pathlib import Path
import time

import httpx
import numpy as np
import pandas as pd
import yfinance as yf

from scripts.hyperliquid_leverage import BAR, Tape, digest, fetch_tape, ms

WINDOW = ("2026-11-01", "2026-11-29")
VENUE_START = "2026-10-24"
REFERENCE_START = "2026-10-02"
VIX_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
REFERENCE_DATES = {
    "yahoo:^GSPC": "107a7835b7391bc2e124963f33ff0a9f5b134e27b77ef299c988612aa19a68d7",
    "cboe:VIX": "35c4080ec5bf6f505c58f18713dabdd51e52f2708f1e406295ba2b000e89870e",
}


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
    available.index = available.index.tz_convert("UTC").as_unit("ns").rename("available_at")
    available["observed_at"] = observed.tz_convert("UTC").as_unit("ns")
    joined = pd.merge_asof(
        pd.DataFrame({"decision_at": decisions.tz_convert("UTC").as_unit("ns")}),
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


def download_vix(start, end):
    with httpx.Client(timeout=30) as client:
        response = client.get(VIX_URL, follow_redirects=True)
        response.raise_for_status()
        vix = pd.read_csv(StringIO(response.text), usecols=["DATE", "CLOSE"])
    vix.index = pd.to_datetime(vix["DATE"], format="%m/%d/%Y")
    return vix.loc[(vix.index >= start) & (vix.index < end), "CLOSE"]


def download_inputs():
    vix = download_vix(REFERENCE_START, WINDOW[1])
    sp500 = yf.Ticker("^GSPC").history(start=REFERENCE_START, end=WINDOW[1], auto_adjust=False)["Close"]
    with httpx.Client(timeout=30, event_hooks={"request": [lambda _: time.sleep(2.5)]}) as client:
        tape = fetch_tape(client, "xyz:SP500", ms(VENUE_START), ms(WINDOW[1]))
    return {
        "xyz:SP500": [tape.time.tolist(), tape.ohlcv.tolist(), tape.funding.tolist()],
        **{name: [series.index.strftime("%Y-%m-%d").tolist(), series.tolist()]
           for name, series in (("yahoo:^GSPC", sp500), ("cboe:VIX", vix))},
    }


def decode_tape(rows, start, end):
    times, prices, funding = map(np.asarray, rows)
    grid = np.arange(ms(start), ms(end), BAR)
    if (times.dtype.kind not in "iu" or not np.array_equal(times, grid)
            or prices.shape != (len(grid), 5) or funding.shape != (len(grid), 4)
            or not all(a.dtype.kind in "fiu" and np.isfinite(a).all() for a in (prices, funding))):
        raise ValueError("invalid venue tape grid or shape")
    o, h, low, c, v = prices.T
    if np.any((low <= 0) | (low > np.minimum(o, c)) | (np.maximum(o, c) > h) | (v < 0)):
        raise ValueError("invalid venue OHLCV")
    return Tape(times, prices, funding)


def decode_reference(rows, expected, name):
    days, values = rows
    values = np.asarray(values)
    if digest(days) != expected or values.shape != (len(days),) or values.dtype.kind not in "fiu":
        raise ValueError(f"{name}: invalid prices or incomplete session calendar")
    return pd.Series(values, index=pd.to_datetime(days, format="%Y-%m-%d"))


def report(inputs):
    tape = decode_tape(inputs["xyz:SP500"], VENUE_START, WINDOW[1])
    references = []
    for name, expected in REFERENCE_DATES.items():
        references.append(decode_reference(inputs[name], expected, name))
    start, end = map(pd.Timestamp, WINDOW)
    decisions = pd.date_range(start + pd.Timedelta(hours=4), end, freq="D", tz="UTC", inclusive="left")
    panel = build_panel(decisions, tape, *references)
    features = panel.select_dtypes(include="number")
    return {
        "window": WINDOW,
        "source_sha256": {name: digest(inputs[name]) for name in ("xyz:SP500", *REFERENCE_DATES)},
        "fresh_decisions": {key: int(panel[f"{key}_fresh"].sum()) for key in ("venue", "sp500", "vix")},
        "nonmissing_features": features.count().to_dict(),
        "rows": json.loads(panel.reset_index().to_json(orient="records", date_format="iso", double_precision=15)),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    archive = parser.add_mutually_exclusive_group()
    archive.add_argument("--save-input", type=Path)
    archive.add_argument("--read-input", type=Path)
    args = parser.parse_args()
    inputs = json.loads(args.read_input.read_text()) if args.read_input else download_inputs()
    output = report(inputs)
    if args.save_input:
        with args.save_input.open("x") as stream:
            json.dump(inputs, stream, allow_nan=False, separators=(",", ":"))
    print(json.dumps(output, allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
