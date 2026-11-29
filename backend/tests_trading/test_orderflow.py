import pytest

pytest.importorskip("trading.feeds.hyperliquid")

from trading.feeds.hyperliquid import OrderFlowTracker, book_features, parse_l2


@pytest.mark.asyncio
@pytest.mark.parametrize("end_minutes", [2, None, 10])
async def test_hyperliquid_backfill_excludes_the_forming_bar(monkeypatch, end_minutes):
    import datetime as dt
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from trading.feeds import hyperliquid

    start = dt.datetime(2026, 1, 1, 15, 40, tzinfo=dt.UTC)

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return (start + dt.timedelta(minutes=2, seconds=30)).astimezone(tz)

    monkeypatch.setattr(hyperliquid, "dt", SimpleNamespace(datetime=Clock, timedelta=dt.timedelta, UTC=dt.UTC))
    bar = {"o": "100", "h": "101", "l": "99", "c": "100", "v": "1"}
    response = Mock()
    response.json.return_value = [
        dict(bar, t=int((start + dt.timedelta(minutes=i)).timestamp() * 1000))
        for i in range(3)
    ]
    monkeypatch.setattr(hyperliquid, "_post_with_retry", AsyncMock(return_value=response))
    rows = await hyperliquid.fetch_candles(
        interval="1m", start=start, end=start + dt.timedelta(minutes=end_minutes) if end_minutes else None,
    )
    assert [row["open_time"] for row in rows] == [start, start + dt.timedelta(minutes=1)]


def _msg(bids, asks):
    return {
        "channel": "l2Book",
        "data": {
            "coin": "BTC",
            "time": 1_700_000_000_000,
            "levels": [[{"px": str(p), "sz": str(s)} for p, s in bids],
                       [{"px": str(p), "sz": str(s)} for p, s in asks]],
        },
    }


def test_parse_l2_normalizes_and_sorts():
    book = parse_l2(_msg([(100.0, 1.0), (99.5, 2.0)], [(101.0, 1.5), (100.5, 3.0)]))
    assert book is not None
    assert book["bids"][0] == (100.0, 1.0)  # best bid first
    assert book["asks"][0] == (100.5, 3.0)  # best ask first


def test_book_features_math():
    feats = book_features(parse_l2(_msg([(100.0, 2.0), (99.0, 2.0)], [(100.1, 2.0), (101.0, 2.0)])))
    assert feats["mid"] == pytest.approx(100.05)
    assert feats["spread_bps"] == pytest.approx(0.1 / 100.05 * 10_000)  # 9.995
    assert feats["imbalance"] == 0.0  # symmetric book
    # microprice: weighted by opposite size -> closer to ask when ask size > bid size
    assert 0 <= feats["micro_skew_bps"] <= feats["spread_bps"]


def test_imbalance_sign():
    bid_heavy = book_features(parse_l2(_msg([(100.0, 8.0)], [(100.1, 2.0)])))
    ask_heavy = book_features(parse_l2(_msg([(100.0, 2.0)], [(100.1, 8.0)])))
    assert bid_heavy["imbalance"] == pytest.approx(0.6)
    assert ask_heavy["imbalance"] == pytest.approx(-0.6)


def test_tracker_pressure_direction():
    t = OrderFlowTracker(window=6)
    out = None
    for _ in range(6):
        f = book_features(parse_l2(_msg([(100.0, 9.0)], [(100.1, 1.0)])))
        out = t.update(f)
    assert out is not None
    assert out["ofi_mean"] > 0
    assert out["pressure"] > 0
