"""Build an owner-local Hyperliquid comparison replay from public read-only data.

The output is real downloaded market data and stays in the ignored
`fixtures/terminal/hyperliquid-real-replay.local.json` path by default. Review
redistribution rights before sharing it. Run from backend/:

    uv run --locked python scripts/build_hyperliquid_replay.py
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Callable

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.schemas_terminal import (
    TERMINAL_CONTRACT_VERSION,
    ComparisonBar,
    Instrument,
    ProviderSymbol,
    TerminalBarSeries,
    TerminalMarketReplayPack,
    TerminalProvenance,
    TerminalQuery,
    TerminalReplaySource,
)

INFO_URL = "https://api.hyperliquid.xyz/info"
OUT = Path(__file__).resolve().parents[2] / "fixtures" / "terminal" / "hyperliquid-real-replay.local.json"
DAY_MS = 86_400_000
DEFAULT_SYMBOLS = ("xyz:SP500", "xyz:GOLD")


def post_info(payload: dict) -> object:
    response = httpx.post(INFO_URL, json=payload, timeout=20)
    response.raise_for_status()
    return response.json()


def provenance(now: dt.datetime, parameters: dict) -> TerminalProvenance:
    return TerminalProvenance(
        source="hyperliquid-info",
        provider="hyperliquid",
        license="unknown",
        access_tier="public",
        query=TerminalQuery(endpoint=INFO_URL, parameters=parameters),
        ingestion_time=now,
        first_known_time=now,
    )


def asset_class(symbol: str) -> str:
    leaf = symbol.split(":", 1)[1].upper()
    if leaf in {"GOLD", "SILVER", "COPPER", "OIL", "CL"}:
        return "commodity"
    if leaf in {"SP500", "XYZ100", "NDX", "SPX"}:
        return "index"
    return "equity"


def candle_query(symbol: str, start_ms: int, end_ms: int) -> dict:
    return {
        "type": "candleSnapshot",
        "req": {"coin": symbol, "interval": "1d", "startTime": start_ms, "endTime": end_ms},
    }


def numeric(row: dict, key: str) -> float:
    try:
        value = float(row[key])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Hyperliquid candle has no numeric {key}") from exc
    if not math.isfinite(value):
        raise ValueError(f"Hyperliquid candle has non-finite {key}")
    return value


def complete_daily_rows(rows: object, symbol: str, start_ms: int, end_ms: int, days: int) -> list[dict]:
    if not isinstance(rows, list):
        raise ValueError(f"Hyperliquid returned malformed candles for {symbol}")
    complete = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError(f"Hyperliquid returned a malformed candle for {symbol}")
        opened = int(row.get("t", -1))
        closed = int(row.get("T", -1))
        if opened < 0 or closed < 0:
            raise ValueError(f"Hyperliquid candle for {symbol} lacks open/close timestamps")
        if closed <= end_ms:
            complete.append(row)
    complete.sort(key=lambda row: int(row["t"]))
    expected = [start_ms + index * DAY_MS for index in range(days)]
    actual = [int(row["t"]) for row in complete]
    if actual != expected:
        raise ValueError(
            f"Hyperliquid returned {len(actual)} complete daily candles for {symbol}, not the requested contiguous {days}; no missing bar was filled"
        )
    return complete


def build_pack(
    meta: object,
    candles: dict[str, list[dict]],
    symbols: list[str],
    days: int,
    now: dt.datetime,
) -> TerminalMarketReplayPack:
    if not symbols or len(set(symbols)) != len(symbols):
        raise ValueError("symbols must be non-empty and unique")
    if days < 2:
        raise ValueError("at least two daily bars are required")
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if not isinstance(meta, list) or not meta or not isinstance(meta[0], dict):
        raise ValueError("Hyperliquid metaAndAssetCtxs response is malformed")
    universe = meta[0].get("universe")
    if not isinstance(universe, list):
        raise ValueError("Hyperliquid meta universe is malformed")
    known = {row.get("name") for row in universe if isinstance(row, dict)}
    unknown = [symbol for symbol in symbols if symbol not in known]
    if unknown:
        raise ValueError(f"unknown Hyperliquid xyz symbols: {', '.join(unknown)}")

    today_ms = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
    end_ms = today_ms - 1
    start_ms = today_ms - days * DAY_MS
    instruments: list[Instrument] = []
    bar_series: list[TerminalBarSeries] = []
    hash_input: dict[str, list[dict[str, object]]] = {}

    for symbol in symbols:
        instrument_id = "instrument:hyperliquid:" + symbol.split(":", 1)[1].lower().replace("_", "-")
        instruments.append(
            Instrument(
                schema_version=TERMINAL_CONTRACT_VERSION,
                instrument_id=instrument_id,
                canonical_symbol=symbol,
                display_name=f"Hyperliquid {symbol.split(':', 1)[1]} perpetual",
                asset_class=asset_class(symbol),
                currency="USD",
                exchange="Hyperliquid",
                venue="xyz",
                calendar="hyperliquid-24x7",
                market_timezone="UTC",
                provider_symbols=[ProviderSymbol(provider="hyperliquid", symbol=symbol, venue="xyz", confidence=1.0)],
                identity_confidence=1.0,
                provenance=provenance(now, {"type": "metaAndAssetCtxs", "dex": "xyz"}),
            )
        )
        rows = complete_daily_rows(candles.get(symbol), symbol, start_ms, end_ms, days)
        bars: list[ComparisonBar] = []
        hash_input[symbol] = []
        for row in rows:
            opened = dt.datetime.fromtimestamp(int(row["t"]) / 1000, tz=dt.timezone.utc)
            close = numeric(row, "c")
            volume = numeric(row, "v")
            if close <= 0 or volume < 0:
                raise ValueError(f"Hyperliquid candle for {symbol} has impossible close/volume")
            bars.append(ComparisonBar(time=opened, close=close, volume=volume))
            hash_input[symbol].append({"time": opened.isoformat(), "close": close, "volume": volume})
        bar_series.append(
            TerminalBarSeries(
                schema_version=TERMINAL_CONTRACT_VERSION,
                instrument_id=instrument_id,
                timeframe="1d",
                bars=bars,
                provenance=provenance(now, candle_query(symbol, start_ms, end_ms)),
            )
        )

    digest = hashlib.sha256(json.dumps(hash_input, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    return TerminalMarketReplayPack(
        schema_version=TERMINAL_CONTRACT_VERSION,
        replay_pack=f"terminal-hyperliquid-owner-{now.date().isoformat()}",
        generated_at=now,
        synthetic=False,
        source_dataset=TerminalReplaySource(
            name="Hyperliquid public metaAndAssetCtxs and complete daily candleSnapshot bars",
            urls=[INFO_URL],
            sha256=digest,
        ),
        instruments=instruments,
        bar_series=bar_series,
    )


def write_pack(
    out: Path,
    symbols: list[str],
    days: int,
    *,
    now: dt.datetime | None = None,
    poster: Callable[[dict], object] = post_info,
) -> TerminalMarketReplayPack:
    generated_at = now or dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    meta = poster({"type": "metaAndAssetCtxs", "dex": "xyz"})
    today_ms = int(generated_at.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000)
    end_ms = today_ms - 1
    start_ms = today_ms - days * DAY_MS
    candles = {symbol: poster(candle_query(symbol, start_ms, end_ms)) for symbol in symbols}
    pack = build_pack(meta, candles, symbols, days, generated_at)
    out.parent.mkdir(parents=True, exist_ok=True)
    temporary = out.with_suffix(out.suffix + ".tmp")
    temporary.write_text(json.dumps(pack.model_dump(mode="json"), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(out)
    return pack


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS), help="comma-separated Hyperliquid xyz symbols")
    parser.add_argument("--days", type=int, default=30, help="contiguous complete daily bars per symbol")
    parser.add_argument("--out", type=Path, default=OUT, help="owner-local output path")
    args = parser.parse_args()
    symbols = [item.strip() for item in args.symbols.split(",") if item.strip()]
    pack = write_pack(args.out, symbols, args.days)
    print(
        f"wrote {args.out} with {len(pack.bar_series[0].bars)} bars for {len(pack.instruments)} instruments, "
        f"sha256 {pack.source_dataset.sha256}; keep this market data out of Git"
    )


if __name__ == "__main__":
    main()
