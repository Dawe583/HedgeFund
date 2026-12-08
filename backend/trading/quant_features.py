"""Advanced causal quant features used by the traditional-asset engine.

Everything here is computed only from rows up to the current bar. These are
measurements, not evidence by themselves; expensive microstructure fields stay
absent unless the collector measured them.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def _wilder_adx(df: pd.DataFrame, n: int = 14) -> pd.Series:
    up = df["high"].diff()
    down = -df["low"].diff()
    plus_dm = pd.Series(np.where((up > down) & (up > 0), up, 0.0), index=df.index)
    minus_dm = pd.Series(np.where((down > up) & (down > 0), down, 0.0), index=df.index)
    prev_close = df["close"].shift(1)
    tr = pd.concat(
        [df["high"] - df["low"], (df["high"] - prev_close).abs(), (df["low"] - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    atr = tr.ewm(alpha=1 / n, adjust=False).mean().replace(0, np.nan)
    plus_di = 100 * plus_dm.ewm(alpha=1 / n, adjust=False).mean() / atr
    minus_di = 100 * minus_dm.ewm(alpha=1 / n, adjust=False).mean() / atr
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    return dx.ewm(alpha=1 / n, adjust=False).mean()


def _rolling_hurst(returns: pd.Series, window: int = 96) -> pd.Series:
    result = np.full(len(returns), np.nan)
    if len(returns) >= window:
        windows = np.lib.stride_tricks.sliding_window_view(returns.to_numpy(), window)
        log_window = np.log(window)
        # Keep temporary arrays bounded even for long backtests.
        for start in range(0, len(windows), 2048):
            batch = windows[start:start + 2048]
            finite = np.isfinite(batch).all(axis=1)
            values = batch[finite]
            scale = values.std(axis=1, ddof=1)
            spread = np.ptp((values - values.mean(axis=1, keepdims=True)).cumsum(axis=1), axis=1)
            good = (scale > 0) & (spread > 0)
            indices = start + window - 1 + np.flatnonzero(finite)[good]
            result[indices] = np.log(spread[good] / scale[good]) / log_window
    return pd.Series(result, index=returns.index)


def add_quant_features(out: pd.DataFrame) -> pd.DataFrame:
    """Add market, volatility, trend-memory and external-context features."""
    original_attrs = dict(out.attrs)
    close = out["close"].astype(float)
    high = out["high"].astype(float)
    low = out["low"].astype(float)
    volume = out["volume"].astype(float)
    typical = (high + low + close) / 3.0

    rolling_volume = volume.rolling(24).sum().replace(0, np.nan)
    out["vwap_24"] = (typical * volume).rolling(24).sum() / rolling_volume
    out["vwap_dev"] = close / out["vwap_24"] - 1.0
    out["rel_volume"] = volume / volume.rolling(96).mean().replace(0, np.nan)
    dollar_volume = typical * volume
    out["dollar_volume"] = dollar_volume
    out["dollar_volume_z"] = (
        (dollar_volume - dollar_volume.rolling(96).mean()) / dollar_volume.rolling(96).std()
    )
    out["sma20_ratio"] = close / close.rolling(20).mean() - 1.0
    out["sma50_ratio"] = close / close.rolling(50).mean() - 1.0

    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    out["macd"] = ema12 - ema26
    out["macd_signal"] = out["macd"].ewm(span=9, adjust=False).mean()
    out["macd_hist"] = out["macd"] - out["macd_signal"]
    lowest14 = low.rolling(14).min()
    highest14 = high.rolling(14).max()
    out["stoch_k"] = 100 * (close - lowest14) / (highest14 - lowest14).replace(0, np.nan)
    out["stoch_d"] = out["stoch_k"].rolling(3).mean()
    out["roc_12"] = close.pct_change(12)
    out["roc_24"] = close.pct_change(24)
    mean20 = typical.rolling(20).mean()
    mean_dev = (typical - mean20).abs().rolling(20).mean().replace(0, np.nan)
    out["cci20"] = (typical - mean20) / (0.015 * mean_dev)

    mid = close.rolling(20).mean()
    sd = close.rolling(20).std().replace(0, np.nan)
    out["bb_z"] = (close - mid) / sd
    atr14 = out.get("atr_pct")
    if atr14 is not None:
        atr_abs = atr14.astype(float) * close
        out["keltner_pos"] = (close - mid) / (2 * atr_abs).replace(0, np.nan)
    don_hi = high.rolling(48).max()
    don_lo = low.rolling(48).min()
    out["donchian_pos"] = (close - don_lo) / (don_hi - don_lo).replace(0, np.nan)
    out["adx14"] = _wilder_adx(out, 14)
    rets = close.pct_change()
    out["ret_autocorr_1"] = rets.rolling(96).corr(rets.shift(1))
    out["ret_autocorr_5"] = rets.rolling(96).corr(rets.shift(5))

    log_hl = np.log(high / low.replace(0, np.nan))
    out["rv_parkinson"] = np.sqrt((log_hl**2).rolling(48).mean() / (4 * np.log(2)))
    log_co = np.log(close / out["open"].replace(0, np.nan))
    out["rv_garman_klass"] = np.sqrt(
        (0.5 * log_hl**2 - (2 * np.log(2) - 1) * log_co**2).rolling(48).mean().clip(lower=0)
    )
    log_ho = np.log(high / out["open"].replace(0, np.nan))
    log_lo = np.log(low / out["open"].replace(0, np.nan))
    log_hc = np.log(high / close.replace(0, np.nan))
    log_lc = np.log(low / close.replace(0, np.nan))
    rs = log_ho * log_hc + log_lo * log_lc
    out["rv_rogers_satchell"] = np.sqrt(rs.rolling(48).mean().clip(lower=0))
    # Hurst is a memory statistic of returns, not price levels: applying
    # rescaled range directly to a nonstationary close makes ordinary trends
    # look permanently persistent and can veto nearly every absorption entry.
    log_returns = np.log(close / close.shift(1).replace(0, np.nan))
    out["hurst_96"] = _rolling_hurst(log_returns)

    # External macro/context inputs are slow-moving observations attached by
    # availability time. Their 24h changes are causal and comparable across assets.
    additions = {}
    for column in (
        "macro_rate_2y", "macro_rate_10y", "macro_real_10y", "macro_breakeven_10y",
        "macro_sofr", "macro_rrp", "macro_hy_oas", "macro_ig_oas", "macro_nfci",
        "macro_dollar", "vol_vix", "vol_vxn", "venue_funding", "venue_open_interest",
        "venue_premium", "venue_day_notional_volume", "cot_spec_net_oi", "cot_open_interest",
        "news_attention_24h", "news_sentiment",
    ):
        if column in out:
            numeric = pd.to_numeric(out[column], errors="coerce").ffill()
            out = out.drop(columns=[column])
            additions[column] = numeric
            rolling = numeric.diff(24)
            additions[f"{column}_chg24"] = rolling
            if column.startswith(("macro_", "vol_", "cot_")):
                # Daily and weekly releases: 96 hourly rows hold about four
                # distinct daily changes, so that z-score is a four-point
                # statistic. Standardise at the release cadence instead, and
                # let a series that stopped updating lapse to no opinion.
                # shortcut: a release that repeats the previous value is not
                # seen as a release; upgrade when release times reach the frame.
                change = numeric[numeric.ne(numeric.shift())].dropna().diff()
                spread = change.rolling(20, min_periods=10)
                additions[f"{column}_z96"] = (
                    ((change - spread.mean()) / spread.std()).reindex(numeric.index).ffill(limit=192)
                )
                continue
            additions[f"{column}_z96"] = (rolling - rolling.rolling(96).mean()) / rolling.rolling(96).std()
    if additions:
        out = pd.concat([out, pd.DataFrame(additions, index=out.index)], axis=1)
    # pandas concat does not propagate attrs; venue/instrument provenance is
    # what lets funding certification distinguish a perp tape from cash equity.
    out.attrs.update(original_attrs)
    return out
