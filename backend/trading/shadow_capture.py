"""Standalone HIP-3 shadow capture. Never connects to a desk or research store."""

import argparse
import asyncio
import fcntl
import hashlib
import json
import logging
import os
import sqlite3
import time
from contextlib import ExitStack
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import websockets

from trading.shadow_tape import HOUR, MARKETS, replay

log = logging.getLogger("shadow-capture")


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
        with self.db:
            if self.reconnected:
                previous = self.db.execute("SELECT received_ms FROM events ORDER BY id DESC LIMIT 1").fetchone()
                if previous:
                    self.db.execute("INSERT INTO gaps VALUES (?,?)", (previous[0], received))
            self.db.executemany(
                "INSERT INTO events(symbol,channel,event_ms,received_ms,payload) VALUES (?,?,?,?,?)", batch
            )
        self.reconnected = False

    def _publish_manifest(self, path, meta):
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(meta, sort_keys=True) + "\n")
        _commit_file(temp, path)

    def publish(self, symbol, start, now):
        # Readers can archive while capture continues. Keep one publisher
        # through the atomic rename; never hold a SQLite lock during compression.
        with (self.root / "publisher.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return self._publish(symbol, start, now)

    def _publish(self, symbol, start, now):
        end = start + HOUR
        if symbol not in MARKETS or start % HOUR or end > now:
            raise ValueError("expected a closed market hour")
        with self.db:
            self.db.execute("BEGIN")
            gaps = [list(r) for r in self.db.execute(
                "SELECT start_ms,end_ms FROM gaps WHERE start_ms < ? AND end_ms > ? ORDER BY start_ms",
                (end, start),
            )]
            rows = [dict(r) for r in self.db.execute(
                "SELECT * FROM events WHERE symbol=? AND event_ms>=? AND event_ms<? ORDER BY event_ms,id",
                (symbol, start, end),
            )]
        cursor = max((r["id"] for r in rows), default=0)
        stem = f"v1-{symbol[4:]}-{start}-{cursor}-{len(gaps)}"
        manifest = self.root / (stem + ".json")
        if manifest.exists():
            read_partition(manifest)
            return manifest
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
        return manifest


async def collect(capture):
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
                    message = json.loads(await asyncio.wait_for(ws.recv(), 60))
                    if message.get("channel") == "error":
                        raise ValueError("venue subscription error")
                    capture.record(message, now_ms())
        except (OSError, websockets.WebSocketException) as error:
            log.warning("stream interrupted: %s; reconnecting", error)
            await asyncio.sleep(3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--publish-hour-ms", type=int, help="export one closed hour instead of collecting")
    args = parser.parse_args()
    if args.seconds <= 0:
        parser.error("seconds must be positive")
    os.umask(0o077)
    with Capture(args.root, export_only=args.publish_hour_ms is not None) as capture:
        if args.publish_hour_ms is not None:
            for symbol in MARKETS:
                print(capture.publish(symbol, args.publish_hour_ms, now_ms()))
        else:
            before = capture.db.execute("SELECT coalesce(max(id),0) FROM events").fetchone()[0]
            async def run():
                try:
                    async with asyncio.timeout(args.seconds):
                        await collect(capture)
                except TimeoutError:
                    pass
            asyncio.run(run())
            rows = capture.db.execute(
                "SELECT symbol,channel,count(*) FROM events WHERE id>? GROUP BY symbol,channel", (before,)
            ).fetchall()
            for row in rows:
                print(*row)
            if len(rows) != len(MARKETS) * 2:
                raise SystemExit("incomplete run: expected trades and BBO for each market")


if __name__ == "__main__":
    main()
