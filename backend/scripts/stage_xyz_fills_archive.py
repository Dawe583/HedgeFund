"""Stage the Hydromancer Hyperliquid fill archive into a research database.

The Hydromancer reservoir (CC BY 4.0, `hydromancer.xyz`) mirrors every
Hyperliquid and HIP-3 fill as daily parquet files on Hugging Face. Each fill
is one counterparty's side of an execution, so every trade appears twice:
exactly one fill carries `crossed=true` (the taker) and its side is the
aggressor side of the print. This script reconstructs the venue trade tape
from those fills — one row per trade, signed by the taker — and stages it
beside the official candles so `certify-tradflow-tape` can certify the
reconstruction the same way it certifies a live-collected tape.

The reconstruction is self-validating: any missing or corrupted fill breaks
the exact trade-count/volume reconciliation against the official candle.
Liquidation prints carry `is_liquidation` evidence because Hyperliquid
excludes them from candle high/low while counting them in count/volume.

Usage:
    python scripts/stage_xyz_fills_archive.py \
        --db /path/research.db --start 2026-11-14 --end 2026-11-17 \
        --work-dir /path/work

Files are cached under `--work-dir` (`filt_<dex>_<date>.parquet` keeps only the
target markets); raw downloads are deleted after filtering unless
`--keep-raw` is passed. The Hugging Face mirror typically lags the present
by weeks; days without a published file are skipped with a warning, because
a silently missing day would later fail certification as an incomplete grid.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import logging
import subprocess
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from trading.feeds.hyperliquid import fetch_candles  # noqa: E402
from trading.models import init_schema, make_engine, make_session_factory  # noqa: E402
from trading.storage import upsert_candles, upsert_orderflow_bars, upsert_orderflow_events  # noqa: E402

log = logging.getLogger("stage_xyz_fills_archive")

TRADFLOW_SYMBOLS = ("xyz:GOLD", "xyz:SILVER", "xyz:XYZ100")
FILL_COLUMNS = ["coin", "price", "size", "side", "timestamp", "trade_id", "crossed", "is_liquidation"]
HF_RESOLVE = "https://huggingface.co/datasets/Hydromancer/hyperliquid-reservoir/resolve/main/fills_perp"


def filter_day(day: dt.date, work_dir: Path, *, keep_raw: bool, dex: str, coins: tuple[str, ...]) -> tuple[str, int | None]:
    """Download one day and reduce it to the target markets. Rows kept or None."""
    import pyarrow.parquet as pq

    stamp = day.isoformat()
    filtered = work_dir / f"filt_{dex}_{stamp}.parquet"
    if filtered.exists():
        return stamp, len(pd.read_parquet(filtered))
    raw = work_dir / f"fills_{dex}_{stamp}.parquet"
    url = f"{HF_RESOLVE}/{dex}/fills_perp_{dex}_{stamp}.parquet"
    result = subprocess.run(
        ["curl", "-sfL", "-m", "600", "-o", str(raw), url], capture_output=True,
    )
    if result.returncode != 0:
        raw.unlink(missing_ok=True)
        return stamp, None
    table = pq.read_table(raw, columns=FILL_COLUMNS, filters=[("coin", "in", list(coins))])
    frame = table.to_pandas()
    frame.to_parquet(filtered)
    if not keep_raw:
        raw.unlink()
    return stamp, len(frame)


def reconstruct_events(frame: pd.DataFrame, symbol: str) -> list[dict]:
    """One aggressor-signed event per trade, with liquidation evidence attached.

    Every trade has exactly two fills and exactly one of them crossed the
    spread; the assertion is structural — if the archive ever violates it,
    the tape is not reconstructible and must not be staged silently.
    """
    sub = frame[frame["coin"] == symbol]
    taker = sub[sub["crossed"]]
    if not taker["trade_id"].is_unique:
        raise ValueError(f"{symbol}: duplicate crossed fills — archive structure violated")
    liquidated = set(sub[sub["is_liquidation"] == True]["trade_id"])  # noqa: E712
    events = []
    for row in taker.itertuples():
        ts_ns = int(pd.Timestamp(row.timestamp).value)
        events.append({
            "ts_event": ts_ns,
            "event_type": "trade",
            "price": float(row.price),
            "size": float(row.size),
            "side": "buyer" if row.side == "buy" else "seller",
            "event_key": f"{ts_ns}:{int(row.trade_id)}",
            "source": "hydromancer-reservoir:fills",
            "is_liquidation": bool(row.trade_id in liquidated),
        })
    return events


async def stage(args: argparse.Namespace) -> dict:
    work_dir = Path(args.work_dir).expanduser().resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    start = dt.date.fromisoformat(args.start)
    end = dt.date.fromisoformat(args.end)
    days = []
    day = start
    while day <= end:
        days.append(day)
        day += dt.timedelta(days=1)

    # Days stream through one at a time: on liquid markets a single filtered
    # day is already hundreds of MB in memory, so the frames must not
    # accumulate across the window.
    stamps: list[str] = []
    missing = []
    for day in days:
        stamp, rows = filter_day(day, work_dir, keep_raw=args.keep_raw, dex=args.dex, coins=tuple(args.symbols))
        if rows is None:
            log.warning("%s: archive file unavailable — day skipped (certification will fail its grid)", stamp)
            missing.append(stamp)
            continue
        stamps.append(stamp)
        log.info("%s: %d filtered fill rows", stamp, rows)

    engine = make_engine(args.db)
    init_schema(engine)
    session = make_session_factory(engine)()
    summary: dict[str, dict] = {}
    try:
        candles_by: dict[str, list[dict]] = {}
        candle_start = dt.datetime.combine(start, dt.time(0), tzinfo=dt.UTC)
        candle_end = dt.datetime.combine(end + dt.timedelta(days=1), dt.time(0), tzinfo=dt.UTC)
        for symbol in args.symbols:
            for tf in args.timeframes:
                rows = await fetch_candles(symbol, tf, start=candle_start, end=candle_end)
                if tf == "1h":
                    candles_by[symbol] = rows
                upserted = upsert_candles(session, symbol, tf, rows, venue="hyperliquid", instrument_type="perp")
                summary.setdefault(symbol, {})["candles"] = summary.get(symbol, {}).get("candles", 0) + len(rows)
                log.info("%s %s: %d official candles (%d new)", symbol, tf, len(rows), upserted)

        written = 0
        # Hourly signed totals accumulate per day so the event dicts — millions
        # of rows on liquid markets — are freed after each day's upsert instead
        # of accumulating for the whole window.
        hourly_totals: dict[str, dict] = {symbol: {} for symbol in args.symbols}
        for stamp in sorted(stamps):
            frame = pd.read_parquet(work_dir / f"filt_{args.dex}_{stamp}.parquet")
            for symbol in args.symbols:
                events = reconstruct_events(frame, symbol)
                written += upsert_orderflow_events(
                    session, symbol, events, venue="hyperliquid", instrument_type="perp",
                )
                slots = hourly_totals[symbol]
                for event in events:
                    hour = dt.datetime.fromtimestamp(event["ts_event"] / 1e9, dt.UTC).replace(minute=0, second=0, microsecond=0, tzinfo=None)
                    slot = slots.setdefault(hour, {"buy_volume": 0.0, "sell_volume": 0.0})
                    key = "buy_volume" if event["side"] == "buyer" else "sell_volume"
                    slot[key] += float(event["size"])
                summary[symbol]["events"] = summary[symbol].get("events", 0) + len(events)
            del frame
        log.info("staged %d reconstructed prints", written)

        for symbol in args.symbols:
            # Signed flow aggregated from the same prints the certification
            # reconciles, so signed coverage is measured rather than assumed:
            # buyer/seller volume per hour, coverage against the official
            # candle volume. Coverage below one marks missing prints.
            hourly = hourly_totals[symbol]
            rows = []
            for candle in candles_by[symbol]:
                hour = candle["open_time"].replace(tzinfo=None)
                signed = hourly.get(hour, {"buy_volume": 0.0, "sell_volume": 0.0})
                measured = signed["buy_volume"] + signed["sell_volume"]
                volume = float(candle["volume"])
                rows.append({
                    "open_time": candle["open_time"],
                    "volume": volume,
                    "trade_count": candle["trade_count"],
                    "buy_volume": signed["buy_volume"],
                    "sell_volume": signed["sell_volume"],
                    "signed_volume": signed["buy_volume"] - signed["sell_volume"],
                    "signed_coverage": measured / volume if volume else None,
                    "source": "hydromancer-reservoir:fills",
                })
            upsert_orderflow_bars(session, symbol, "1h", rows, venue="hyperliquid", instrument_type="perp")
            summary[symbol]["bars"] = len(rows)
    finally:
        session.close()
        engine.dispose()
    return {"symbols": summary, "missing_days": missing}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, help="research database URL or sqlite path")
    parser.add_argument("--start", required=True, help="first archive day, ISO date")
    parser.add_argument("--end", required=True, help="last archive day, ISO date (inclusive)")
    parser.add_argument("--work-dir", default="/tmp/hydromancer-fills", help="download/filter cache directory")
    parser.add_argument("--symbols", nargs="+", default=list(TRADFLOW_SYMBOLS))
    parser.add_argument("--dex", default="xyz", help="archive dex directory (xyz for HIP-3 markets, hyperliquid for main-dex perps)")
    parser.add_argument("--timeframes", nargs="+", default=["1h"], help="signal timeframes whose official candles are staged alongside the tape")
    parser.add_argument("--keep-raw", action="store_true", help="keep the unfiltered daily parquets")
    args = parser.parse_args(argv)
    if not args.db.startswith("sqlite"):
        args.db = f"sqlite:///{args.db}"
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    summary = asyncio.run(stage(args))
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
