import datetime as dt
import json

import pytest

from app.schemas_terminal import TerminalMarketReplayPack
from scripts import build_hyperliquid_replay as builder

NOW = dt.datetime(2026, 12, 16, 12, 34, tzinfo=dt.timezone.utc)
DAY_MS = builder.DAY_MS


def meta(symbols=("xyz:SP500", "xyz:GOLD")):
    return [{"universe": [{"name": symbol} for symbol in symbols]}, []]


def candle_rows(symbol: str, days: int = 3, *, include_current: bool = False) -> list[dict]:
    today_ms = int(NOW.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
    start_ms = today_ms - days * DAY_MS
    rows = []
    for index in range(days):
        opened = start_ms + index * DAY_MS
        rows.append(
            {
                "t": opened,
                "T": opened + DAY_MS - 1,
                "s": symbol,
                "i": "1d",
                "o": "100",
                "h": "101",
                "l": "99",
                "c": str(100 + index),
                "v": str(1000 + index),
                "n": 10,
            }
        )
    if include_current:
        rows.append(rows[-1] | {"t": today_ms, "T": today_ms + DAY_MS - 1, "c": "999", "v": "1"})
    return rows


def test_build_pack_validates_schema_and_drops_incomplete_current_day():
    symbols = ["xyz:SP500", "xyz:GOLD"]
    candles = {symbol: candle_rows(symbol, include_current=True) for symbol in symbols}

    pack = builder.build_pack(meta(symbols), candles, symbols, 3, NOW)

    assert isinstance(pack, TerminalMarketReplayPack)
    assert pack.synthetic is False
    assert [instrument.canonical_symbol for instrument in pack.instruments] == symbols
    for series in pack.bar_series:
        assert len(series.bars) == 3
        assert series.bars[-1].time == dt.datetime(2026, 12, 15, tzinfo=dt.timezone.utc)
        assert series.bars[-1].close != 999
        assert series.provenance.query.parameters["type"] == "candleSnapshot"
        assert series.provenance.query.endpoint == builder.INFO_URL
    assert len(pack.source_dataset.sha256) == 64


def test_missing_contiguous_day_fails_instead_of_becoming_filled():
    rows = candle_rows("xyz:SP500")
    del rows[1]
    candles = {"xyz:SP500": rows, "xyz:GOLD": candle_rows("xyz:GOLD")}

    with pytest.raises(ValueError, match="no missing bar was filled"):
        builder.build_pack(meta(), candles, ["xyz:SP500", "xyz:GOLD"], 3, NOW)


def test_write_pack_uses_exact_public_queries_and_writes_loadable_owner_file(tmp_path):
    calls = []

    def poster(payload):
        calls.append(payload)
        if payload["type"] == "metaAndAssetCtxs":
            return meta()
        return candle_rows(payload["req"]["coin"])

    out = tmp_path / "hyperliquid-real-replay.local.json"
    pack = builder.write_pack(out, ["xyz:SP500", "xyz:GOLD"], 3, now=NOW, poster=poster)

    assert calls[0] == {"type": "metaAndAssetCtxs", "dex": "xyz"}
    assert [call["req"]["coin"] for call in calls[1:]] == ["xyz:SP500", "xyz:GOLD"]
    expected_start = int(dt.datetime(2026, 12, 13, tzinfo=dt.timezone.utc).timestamp() * 1000)
    expected_end = int(dt.datetime(2026, 12, 16, tzinfo=dt.timezone.utc).timestamp() * 1000) - 1
    assert {call["req"]["startTime"] for call in calls[1:]} == {expected_start}
    assert {call["req"]["endTime"] for call in calls[1:]} == {expected_end}
    loaded = TerminalMarketReplayPack.model_validate(json.loads(out.read_text(encoding="utf-8")))
    assert loaded == pack


def test_unknown_symbol_and_malformed_candles_fail_explicitly():
    with pytest.raises(ValueError, match="unknown Hyperliquid xyz symbols"):
        builder.build_pack(meta(("xyz:GOLD",)), {"xyz:SP500": candle_rows("xyz:SP500")}, ["xyz:SP500"], 3, NOW)

    with pytest.raises(ValueError, match="malformed candles"):
        builder.build_pack(meta(), {"xyz:SP500": None, "xyz:GOLD": candle_rows("xyz:GOLD")}, ["xyz:SP500", "xyz:GOLD"], 3, NOW)
