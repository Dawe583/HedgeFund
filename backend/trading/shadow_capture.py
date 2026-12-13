"""Standalone HIP-3 shadow capture. Never connects to a desk or research store."""

import argparse
import asyncio
import fcntl
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import time
from contextlib import ExitStack
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import websockets

from trading.shadow_tape import HOUR, MARKETS, replay

log = logging.getLogger("shadow-capture")

RECV_TIMEOUT = 60  # silence means a quiet market, not the end of the run
RECONNECT_DELAY = 3


class LowDisk(RuntimeError):
    """Capture stops rather than fill the filesystem."""


def now_ms():
    return time.time_ns() // 1_000_000


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _commit_file(temp, path):
    with temp.open("rb") as f:
        os.fsync(f.fileno())
    temp.replace(path)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def read_partition(manifest):
    meta = json.loads(manifest.read_text())
    path = manifest.with_name(meta["file"])
    if digest(path) != meta["sha256"]:
        raise ValueError("partition digest mismatch")
    return pq.read_table(path).to_pylist()


class Capture(ExitStack):
    """One local writer across all markets. Each committed frame advances the cursor."""

    def __init__(self, root, *, export_only=False):
        super().__init__()
        self.root = root
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            path = root / "shadow.sqlite"
            if export_only:
                self.db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
            else:
                lock = self.enter_context((root / "writer.lock").open("a"))
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.db = sqlite3.connect(path)
            self.callback(self.db.close)
            self.db.row_factory = sqlite3.Row
            if export_only:
                return
            self.db.executescript("""
                PRAGMA journal_mode=WAL;
                PRAGMA synchronous=FULL;
                CREATE TABLE IF NOT EXISTS events(
                    id INTEGER PRIMARY KEY, symbol TEXT, channel TEXT,
                    event_ms INTEGER, received_ms INTEGER, payload TEXT);
                CREATE INDEX IF NOT EXISTS partition_idx ON events(symbol,event_ms,id);
                CREATE TABLE IF NOT EXISTS gaps(start_ms INTEGER,end_ms INTEGER);
            """)
            self.reconnected = True
        except BaseException:
            self.close()
            raise

    def record(self, message, received):
        channel = message.get("channel")
        if channel not in ("trades", "bbo"):
            return
        events = message["data"] if channel == "trades" else [message["data"]]
        batch = []
        for item in events:
            if item["coin"] not in MARKETS or type(item["time"]) is not int:
                raise ValueError("invalid HIP-3 event")
            batch.append((item["coin"], channel, item["time"], received,
                          json.dumps(item, separators=(",", ":"), sort_keys=True, allow_nan=False)))
        if not batch:
            return
        gap = None
        with self.db:
            if self.reconnected:
                previous = self.db.execute("SELECT received_ms FROM events ORDER BY id DESC LIMIT 1").fetchone()
                if previous:
                    gap = (previous[0], received)
                    self.db.execute("INSERT INTO gaps VALUES (?,?)", gap)
            self.db.executemany(
                "INSERT INTO events(symbol,channel,event_ms,received_ms,payload) VALUES (?,?,?,?,?)", batch
            )
        if gap:
            log.warning("capture gap %d..%d (%d ms)", gap[0], gap[1], gap[1] - gap[0])
        self.reconnected = False

    def _revision(self, symbol, start):
        """Cheap revision key: highest stored row id and gaps overlapping the hour."""
        end = start + HOUR
        cursor = self.db.execute(
            "SELECT coalesce(max(id),0) FROM events WHERE symbol=? AND event_ms>=? AND event_ms<?",
            (symbol, start, end),
        ).fetchone()[0]
        gaps = [list(r) for r in self.db.execute(
            "SELECT start_ms,end_ms FROM gaps WHERE start_ms<? AND end_ms>? ORDER BY start_ms",
            (end, start),
        )]
        return cursor, gaps

    def _publish_manifest(self, path, meta):
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(meta, sort_keys=True) + "\n")
        _commit_file(temp, path)

    def publish(self, symbol, start, now):
        # Readers can archive while capture continues. Keep one publisher
        # through the atomic rename; never hold a SQLite lock during compression.
        with (self.root / "publisher.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return self._publish(symbol, start, now)[0]

    def _publish(self, symbol, start, now, revision=None):
        """Write one immutable revision; returns (manifest, wrote)."""
        end = start + HOUR
        if symbol not in MARKETS or start % HOUR or end > now:
            raise ValueError("expected a closed market hour")
        cursor, gaps = self._revision(symbol, start) if revision is None else revision
        stem = f"v1-{symbol[4:]}-{start}-{cursor}-{len(gaps)}"
        manifest = self.root / (stem + ".json")
        if manifest.exists():
            # The stem pins cursor and gap count, so a stat replaces a full
            # Parquet reread. Consumers verify the digest when they read.
            if not manifest.with_suffix(".parquet").is_file():
                raise ValueError("published partition missing")
            return manifest, False
        # A concurrent writer can append late events after reading the cursor.
        rows = [dict(r) for r in self.db.execute(
            "SELECT * FROM events WHERE symbol=? AND event_ms>=? AND event_ms<? AND id<=? ORDER BY event_ms,id",
            (symbol, start, end, cursor),
        )]
        bar, = replay(symbol, start, end, (
            json.loads(r["payload"]) for r in rows if r["channel"] == "trades"
        ))
        path = manifest.with_suffix(".parquet")
        temp = path.with_suffix(".part")
        schema = pa.schema([
            ("id", pa.int64()), ("symbol", pa.string()), ("channel", pa.string()),
            ("event_ms", pa.int64()), ("received_ms", pa.int64()), ("payload", pa.string()),
        ])
        pq.write_table(pa.Table.from_pylist(rows, schema=schema), temp, compression="zstd")
        _commit_file(temp, path)
        self._publish_manifest(manifest, {
            "schema": 1, "venue": "hyperliquid", "instrument": "perp", "symbol": symbol,
            "start_ms": start, "end_ms": end, "published_ms": now, "cursor": cursor,
            "file": path.name, "sha256": digest(path), "raw_count": len(rows),
            "trade_count": len(bar["ids"]), "issues": bar["issues"], "gaps": gaps,
            "certified": False,
        })
        return manifest, True

    def publish_closed(self, now, *, lookback_hours=96):
        """Export every closed hour whose revision moved, inside one bounded window."""
        end = now - now % HOUR
        floor = end - lookback_hours * HOUR
        published = []
        with (self.root / "publisher.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            for symbol in MARKETS:
                # A global max cursor can skip earlier missed hours after a crash.
                for hour in range(floor, end, HOUR):
                    cursor, gaps = self._revision(symbol, hour)
                    # Never invent a partition for an hour that captured nothing.
                    if not cursor:
                        continue
                    manifest, wrote = self._publish(symbol, hour, now, (cursor, gaps))
                    if wrote:
                        published.append(manifest)
        return published


def exporter(capture, *, lookback_hours=96, min_free_mb=1024):
    """Sweep once per closed hour, and only while the filesystem has room."""
    swept = None
    next_check = 0

    def tick(now):
        nonlocal swept, next_check
        if now < next_check and now // HOUR == swept:
            return
        free = shutil.disk_usage(capture.root).free
        if free < min_free_mb * 1024 * 1024:
            raise LowDisk(f"{free // 1024 // 1024} MiB free, floor is {min_free_mb} MiB")
        next_check = now + 30_000
        if now // HOUR == swept:
            return
        try:
            published = capture.publish_closed(now, lookback_hours=lookback_hours)
        except (OSError, ValueError, sqlite3.Error) as error:
            raise RuntimeError("archive sweep failed") from error
        swept = now // HOUR
        for manifest in published:
            log.info("published %s", manifest.name)

    return tick


async def collect(capture, tick=None):
    while True:
        capture.reconnected = True
        try:
            async with websockets.connect("wss://api.hyperliquid.xyz/ws", max_queue=32) as ws:
                for coin in MARKETS:
                    for channel in ("trades", "bbo"):
                        await ws.send(json.dumps({"method": "subscribe", "subscription": {
                            "type": channel, "coin": coin,
                        }}))
                while True:
                    try:
                        message = json.loads(await asyncio.wait_for(ws.recv(), RECV_TIMEOUT))
                    except TimeoutError:
                        message = None  # quiet market; the subscription stays open
                    if message is not None:
                        if message.get("channel") == "error":
                            raise ValueError("venue subscription error")
                        capture.record(message, now_ms())
                    if tick is not None:
                        tick(now_ms())
        except (OSError, websockets.WebSocketException) as error:
            log.warning("stream interrupted: %s; reconnecting", error)
            await asyncio.sleep(RECONNECT_DELAY)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--seconds", type=int, default=60, help="collection duration; 0 runs until stopped")
    parser.add_argument("--publish-hour-ms", type=int, help="export one closed hour instead of collecting")
    parser.add_argument("--publish-closed", action="store_true",
                        help="export every closed hour in the window instead of collecting")
    parser.add_argument("--lookback-hours", type=int, default=96,
                        help="bounded late-revision window for closed-hour export")
    parser.add_argument("--min-free-mb", type=int, default=1024,
                        help="stop capture when free space falls below this floor")
    args = parser.parse_args()
    if args.seconds < 0:
        parser.error("seconds must be nonnegative")
    if not 1 <= args.lookback_hours <= 96:
        parser.error("lookback-hours must be within 1-96")
    if args.min_free_mb <= 0:
        parser.error("min-free-mb must be positive")
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    one_shot = args.publish_hour_ms is not None or args.publish_closed
    with Capture(args.root, export_only=one_shot) as capture:
        if args.publish_hour_ms is not None:
            for symbol in MARKETS:
                print(capture.publish(symbol, args.publish_hour_ms, now_ms()))
        elif args.publish_closed:
            for manifest in capture.publish_closed(now_ms(), lookback_hours=args.lookback_hours):
                print(manifest)
        else:
            before = capture.db.execute("SELECT coalesce(max(id),0) FROM events").fetchone()[0]
            tick = exporter(capture, lookback_hours=args.lookback_hours, min_free_mb=args.min_free_mb)

            async def run():
                try:
                    async with asyncio.timeout(args.seconds or None):
                        await collect(capture, tick)
                except TimeoutError:
                    pass

            status = 0
            try:
                tick(now_ms())
                asyncio.run(run())
            except LowDisk as error:
                log.error("stopping capture: %s", error)
                status = 2
            try:
                tick(now_ms())
            except LowDisk as error:
                log.error("skipping final export: %s", error)
                status = status or 2
            rows = capture.db.execute(
                "SELECT symbol,channel,count(*) FROM events WHERE id>? GROUP BY symbol,channel", (before,)
            ).fetchall()
            for row in rows:
                print(*row)
            if status:
                raise SystemExit(status)
            if len(rows) != len(MARKETS) * 2:
                raise SystemExit("incomplete run: expected trades and BBO for each market")


if __name__ == "__main__":
    main()
