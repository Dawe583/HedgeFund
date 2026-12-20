"""Feature engineering — pure pandas/numpy, shared by backtest, paper and ML."""

import numpy as np
import pandas as pd

try:
    from hedgefund_native import barrier_labels as _native_barrier_labels
except ModuleNotFoundError as exc:
    if exc.name != "hedgefund_native":
        raise
    _native_barrier_labels = None

TF_MINUTES = {"1m": 1, "5m": 5, "15m": 15, "1h": 60, "4h": 240, "1d": 1440}


def candles_to_df(rows: list[dict]) -> pd.DataFrame:
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df["open_time"] = pd.to_datetime(df["open_time"], utc=True)
    df = df.set_index("open_time").sort_index()
    cols = ["open", "high", "low", "close", "volume"]
    if "trade_count" in df.columns:
        cols.append("trade_count")
    return df[cols]


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    out = 100 - 100 / (1 + rs)
    out = out.where(~((loss == 0) & (gain > 0)), 100.0)
    return out.fillna(50.0)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - prev_close).abs(),
            (df["low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def realized_vol(close: pd.Series, n: int = 48) -> pd.Series:
    rets = np.log(close / close.shift(1))
    return rets.rolling(n).std() * np.sqrt(n)


def regime_score(close: pd.Series) -> pd.Series:
    """+1 strong trend up .. -1 strong trend down, via EMA separation."""
    fast, slow = ema(close, 21), ema(close, 89)
    sep = (fast - slow) / slow.replace(0, np.nan)
    return sep.fillna(0).clip(-1, 1)


def build_features(df: pd.DataFrame) -> pd.DataFrame:
    """Attach all model features to an OHLCV frame."""
    out = df.copy()
    c = out["close"]
    out["ret_1"] = c.pct_change()
    out["ret_8"] = c.pct_change(8)
    out["ret_32"] = c.pct_change(32)
    out["ema_fast"] = ema(c, 21)
    out["ema_slow"] = ema(c, 89)
    out["ema_sep"] = (out["ema_fast"] - out["ema_slow"]) / out["ema_slow"]
    out["rsi"] = rsi(c, 14)
    out["atr_pct"] = atr(out, 14) / c
    out["rvol"] = realized_vol(c, 48)
    out["vol_z"] = (
        (out["volume"] - out["volume"].rolling(96).mean()) / out["volume"].rolling(96).std()
    )
    out["regime"] = regime_score(c)
    out["trend_strength"] = (
        out["regime"] / out["atr_pct"].replace(0, np.nan)
    ).clip(-5, 5)
    out["body_pct"] = (c - out["open"]) / out["open"]
    out["range_pos"] = (c - out["low"]) / (out["high"] - out["low"]).replace(0, np.nan)

    if "trade_count" in out:
        trades = out["trade_count"].astype(float)
        out["avg_trade_size"] = out["volume"] / trades.replace(0, np.nan)
        # Trade counts are right-skewed and seasonal: US-session hours carry
        # 2-4x the overnight count and weekends about a third (measured on the
        # HIP-3 tape, tradflow-estimator-audit-2026-12-07.md). A raw z-score
        # therefore fires on the clock; measure the log count against the same
        # hour of the week over the previous four weeks instead.
        activity = trades
        if "asset_class" in out and isinstance(out.index, pd.DatetimeIndex):
            activity = np.log1p(trades.where(trades >= 0))
            slot = out.index.dayofweek * 24 + out.index.hour
            activity = activity - activity.groupby(slot).transform(
                lambda s: s.shift(1).rolling(4, min_periods=3).median()
            )
        out["trade_intensity_z"] = (
            (activity - activity.rolling(96).mean()) / activity.rolling(96).std()
        )
    if {"buy_volume", "sell_volume", "volume"}.issubset(out.columns):
        observed = out["buy_volume"].astype(float) + out["sell_volume"].astype(float)
        out["signed_coverage"] = observed / out["volume"].replace(0, np.nan)
    if "signed_volume" in out:
        signed = out["signed_volume"].astype(float)
        if "signed_coverage" in out:
            # One partial or duplicated hour must not bias the historical
            # baseline, even when the current hour has adequate coverage.
            signed = signed.where(out["signed_coverage"].between(0.80, 1.000001))
        ratio = signed / out["volume"].replace(0, np.nan)
        out["flow_delta_ratio"] = ratio.clip(-1, 1)
        out["flow_delta_z"] = (
            (ratio - ratio.rolling(96).mean()) / ratio.rolling(96).std()
        )
        rolling_signed = signed.rolling(24).sum()
        rolling_volume = out["volume"].rolling(24).sum().replace(0, np.nan)
        out["flow_cvd_ratio"] = (rolling_signed / rolling_volume).clip(-1, 1)
        if "asset_class" in out and isinstance(out.index, pd.DatetimeIndex):
            hourly_step = out.index.to_series().diff().eq(pd.Timedelta(hours=1))
            for name, window in (("flow_delta_z", 96), ("flow_cvd_ratio", 24)):
                continuous = hourly_step.rolling(window - 1).sum().eq(window - 1)
                out[name] = out[name].where(continuous)
    if "book_imbalance" in out:
        out["book_imbalance_mean"] = out["book_imbalance"].astype(float).rolling(12).mean()
    if "book_micro_skew_bps" in out:
        out["book_micro_skew_mean"] = out["book_micro_skew_bps"].astype(float).rolling(12).mean()
    if "book_spread_bps" in out:
        spread = out["book_spread_bps"].astype(float)
        out["book_spread_z"] = (spread - spread.rolling(96).mean()) / spread.rolling(96).std()
    quant_inputs = {
        "asset_class", "signed_volume", "buy_volume", "sell_volume", "book_imbalance",
        "macro_rate_10y", "venue_funding", "cot_spec_net_oi", "news_attention_24h",
    }
    if quant_inputs & set(out.columns):
        from trading.quant_features import add_quant_features

        return add_quant_features(out)
    return out


def make_labels(df: pd.DataFrame, horizon: int = 6, rr: float = 1.5) -> pd.Series:
    """ATR-band labels over the next `horizon` bars, not first-touch labels.

    An upper hit wins even if the lower band was hit earlier in the window.
    Incomplete forward windows and windows with no hit are labelled zero.
    """
    a = atr(df, 14)
    hi, lo, c = df["high"], df["low"], df["close"]
    values = c.to_numpy()
    highs, lows = hi.to_numpy(), lo.to_numpy()
    atrs, n = a.to_numpy(), len(c)
    h = int(horizon)
    if _native_barrier_labels is not None and 0 < h < n and type(rr) is float:
        arrays = (values, highs, lows, atrs)
        if all(array.dtype == np.float64 and array.flags.aligned for array in arrays):
            labels = _native_barrier_labels(*arrays, h, rr)
            return pd.Series(labels, index=df.index, dtype=int)

    labels = pd.Series(0, index=df.index, dtype=int)
    for i in range(n - h):
        entry = values[i]
        up, dn = entry + rr * atrs[i], entry - rr * atrs[i]
        win_h = highs[i + 1 : i + 1 + h]
        win_l = lows[i + 1 : i + 1 + h]
        hit_up = win_h >= up
        hit_dn = win_l <= dn
        if hit_up.any():
            labels.iloc[i] = 1
        elif hit_dn.any():
            labels.iloc[i] = -1
    return labels
