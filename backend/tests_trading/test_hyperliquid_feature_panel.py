import json

import numpy as np
import pandas as pd
import pytest

from scripts import hyperliquid_feature_panel as panel_script
from scripts.hyperliquid_feature_panel import asof_features, build_panel, reference_releases
from scripts.hyperliquid_leverage import BAR, Tape, digest, ms


def utc(*values):
    return pd.to_datetime(list(values), format="mixed", utc=True)


def test_asof_excludes_equal_time_and_masks_stale_features():
    published = utc("2026-11-02 02:00", "2026-11-02 06:00").as_unit("us")
    releases = pd.DataFrame({
        "observed_at": published - pd.Timedelta(hours=1),
        "feature": [10., 20.],
    }, index=published)
    decisions = utc(
        "2026-11-02 02:00", "2026-11-02 06:00", "2026-11-02 06:00:00.000000001", "2026-11-02 12:00",
    ).as_unit("ns")
    result = asof_features(decisions, releases, pd.Timedelta(hours=5))
    assert result["fresh"].tolist() == [False, True, True, False]
    assert result.iloc[1:3]["feature"].tolist() == [10., 20.]
    assert pd.isna(result.iloc[0]["available_at"])
    assert pd.isna(result.iloc[-1]["feature"])
    assert result.iloc[-1]["available_at"] == published[-1]


def test_asof_rejects_impossible_publication():
    published = utc("2026-11-02 02:00")
    releases = pd.DataFrame({"observed_at": published + pd.Timedelta(seconds=1)}, index=published)
    with pytest.raises(ValueError, match="observation times"):
        asof_features(published, releases, pd.Timedelta(days=1))


def test_panel_uses_only_predecision_venue_bars_and_previous_cash_close():
    dates = pd.bdate_range("2026-10-26", "2026-11-04")
    sp500 = pd.Series(np.arange(100., 108.), index=dates)
    vix = pd.Series(np.arange(10., 18.), index=dates)
    times = np.arange(ms("2026-10-23"), ms("2026-11-05"), BAR)
    prices = np.tile([100., 100., 100., 100., 1.], (len(times), 1))
    prices[:, 4] = np.arange(len(times)) + 1.
    funding = np.full((len(times), 4), .0001)
    cutoff = ms("2026-11-03T04:00")
    funding[times == cutoff - BAR] = .25
    decision = utc("2026-11-03 04:00")
    first = build_panel(decision, Tape(times, prices, funding), sp500, vix).iloc[0]
    assert first["venue_funding_24h_bps"] == pytest.approx(24.)
    assert first["venue_realized_vol_24h_pct"] == 0.
    assert first["venue_observed_at"] == utc("2026-11-03")[0]
    assert first["sp500_return_5_sessions_pct"] == pytest.approx(5.)
    assert first["vix_close"] == 15.
    sp500.loc["2026-11-03":] *= 10
    vix.loc["2026-11-03":] *= 10
    second = build_panel(decision, Tape(times, prices, funding), sp500, vix).iloc[0]
    pd.testing.assert_series_equal(first, second)
    prices[times == cutoff - 2 * BAR, 4] = 0.
    missing_trade = build_panel(decision, Tape(times, prices, funding), sp500, vix).iloc[0]
    assert pd.isna(missing_trade["venue_realized_vol_24h_pct"])
    assert missing_trade["venue_traded_bars_24h"] == 5.


def test_reference_rejects_duplicate_session_dates():
    index = utc("2026-11-03", "2026-11-03 12:00")
    with pytest.raises(ValueError, match="invalid reference series"):
        reference_releases(pd.Series([10., 11.], index=index), "close")


def test_archive_preserves_separate_calendars_and_refuses_broadcast(monkeypatch):
    times = list(range(ms(panel_script.VENUE_START), ms(panel_script.WINDOW[1]), BAR))
    sp500_days = ["2026-11-25", "2026-11-27"]
    vix_days = ["2026-11-25", "2026-11-26", "2026-11-27"]
    monkeypatch.setattr(panel_script, "REFERENCE_DATES", {
        "yahoo:^GSPC": digest(sp500_days), "cboe:VIX": digest(vix_days),
    })
    inputs = {
        "xyz:SP500": [times, [[10., 11., 9., 10., 1.]] * len(times), [[0.] * 4] * len(times)],
        "yahoo:^GSPC": [sp500_days, [100., 101.]],
        "cboe:VIX": [vix_days, [10., 11., 12.]],
    }
    parsed = panel_script.report(json.loads(json.dumps(inputs)))
    assert parsed == panel_script.report(inputs)
    assert parsed["rows"][-2]["vix_close"] == 11.
    assert parsed["rows"][-2]["sp500_observed_at"].startswith("2026-11-25")
    inputs["cboe:VIX"] = [sp500_days, [10., 12.]]
    with pytest.raises(ValueError, match="cboe:VIX.*calendar"):
        panel_script.report(inputs)
    inputs["xyz:SP500"][1] = inputs["xyz:SP500"][1][:1]
    with pytest.raises(ValueError, match="venue tape.*shape"):
        panel_script.report(inputs)
