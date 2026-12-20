"""Lessons from closed paper trades. Reads the desk's ledger, writes nothing back.

Each run: the most recent closed trades from the paper desk's own database,
read through a connection opened `mode=ro`, summarized into a short set of
lessons, and kept in `backend/data/scaledown_ops.db` (table `postmortems`).
A batch is keyed by a hash of the trades in it, so the same batch is one row
and one paid call however often the loop wakes.

`mode=ro` is the guarantee, not a convention: SQLite itself refuses an INSERT,
UPDATE or DELETE on this handle, so no later edit here can turn a read into an
order or a position. The module has no writer to reach one with, and no import
from the order path (see `docs/scaledown-p1.md`).

Without `SCALEDOWN_API_KEY` the ledger is not even read: there would be no
lessons to write.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import pathlib
import sqlite3
import time
from contextlib import closing

import scaledown_client
from scaledown.store import DATA_DIR, connect
from trading.config import get_settings

OPS_DB = DATA_DIR / "scaledown_ops.db"
BATCH = 20

PROMPT = (
    "These are closed paper trades from a crypto perpetuals desk. Write at "
    "most four short lessons: what the entries and exits did, which pattern "
    "repeated, and what to measure next. Use only the rows given. No advice, "
    "no profit promise, no new trade."
)

TRADE_FIELDS = (
    "id",
    "bot",
    "symbol",
    "side",
    "qty",
    "entry_price",
    "exit_price",
    "entry_time",
    "exit_time",
    "pnl",
    "fees",
)


def _stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def desk_db() -> pathlib.Path:
    """The desk's SQLite file, read from the desk's own setting.

    The desk is SQLite in this repo (`trading.config`); a managed Postgres URL
    is refused rather than guessed at, because a half-read ledger would be a
    wrong answer dressed as a right one.
    """
    url = get_settings().database_url
    if not url.startswith("sqlite:///"):
        raise RuntimeError(f"the paper desk is SQLite here, not {url.split(':', 1)[0]}")
    return pathlib.Path(url[len("sqlite:///") :])


def _desk(path: pathlib.Path | str | None = None) -> sqlite3.Connection:
    """A read-only connection to the desk's ledger.

    `as_uri` percent-encodes the path, so a `#` or a `?` in a directory name is
    a path SQLite opens rather than a URI fragment it silently drops.
    """
    path = pathlib.Path(path or desk_db())
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)


def closed_trades(
    limit: int = BATCH,
    path: pathlib.Path | str | None = None,
) -> list[dict]:
    """The most recent closed trades, newest first.

    A desk that has never traded has no `trades` table yet; that is no closed
    trades, not a failure. Any other read error is raised, never smoothed over.
    """
    path = pathlib.Path(path or desk_db())
    if not path.exists():
        return []
    try:
        with closing(_desk(path)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"SELECT {', '.join(TRADE_FIELDS)} FROM trades"
                " ORDER BY exit_time DESC, id DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc):
            return []
        raise
    return [dict(row) for row in rows]


def batch_hash(trades: list[dict]) -> str:
    """The identity of a batch: which trades, closed when."""
    identity = "|".join(f"{t['id']}:{t.get('exit_time') or ''}" for t in trades)
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _summary(pnls: list[float]) -> dict:
    """The arithmetic of one set of closed trades: what it made and how often."""
    wins = [pnl for pnl in pnls if pnl > 0]
    losses = [pnl for pnl in pnls if pnl < 0]
    total = sum(pnls)
    return {
        "trades": len(pnls),
        "wins": len(wins),
        "losses": len(losses),
        "flat": sum(1 for pnl in pnls if pnl == 0),
        "pnl": round(total, 6),
        # Expectancy is the mean result per trade — the figure a bot is kept or
        # retired on. `avg` is the same number under the name the lessons use.
        "avg": round(total / len(pnls), 6) if pnls else 0.0,
        "expectancy": round(total / len(pnls), 6) if pnls else 0.0,
        "win_rate": round(len(wins) / len(pnls), 6) if pnls else 0.0,
        "avg_win": round(sum(wins) / len(wins), 6) if wins else 0.0,
        "avg_loss": round(sum(losses) / len(losses), 6) if losses else 0.0,
    }


def stats(trades: list[dict]) -> dict:
    """The arithmetic the lessons rest on, computed here and not by a model.

    The `bot` column exists in the desk's schema (`trading.models.Trade`), so
    each bot is also summarized on its own: a desk's two engines are not one
    strategy, and a lesson that averages them measures neither.
    """
    numbers = _summary([float(trade.get("pnl") or 0.0) for trade in trades])
    bots: dict[str, list[float]] = {}
    for trade in trades:
        bot = str(trade.get("bot") or "").strip()
        if bot:
            bots.setdefault(bot, []).append(float(trade.get("pnl") or 0.0))
    if bots:
        numbers["bots"] = {bot: _summary(pnls) for bot, pnls in sorted(bots.items())}
    return numbers


def _window(trades: list[dict]) -> tuple[str | None, str | None]:
    exits = [str(trade.get("exit_time")) for trade in trades if trade.get("exit_time")]
    return (min(exits), max(exits)) if exits else (None, None)


def _lessons(trades: list[dict], numbers: dict) -> tuple[str, str]:
    """(text, model) — the summarizer's lessons, or the statistics alone."""
    rows = json.dumps(
        [{field: trade.get(field) for field in TRADE_FIELDS} for trade in trades],
        default=str,
    )
    written = scaledown_client.summarize(PROMPT + "\n\n" + rows)
    if written:
        return written.strip(), "summarize"
    return "model unavailable — statistics only: " + json.dumps(numbers), "stats"


def ensure(db: pathlib.Path | str) -> None:
    with closing(connect(db)) as conn, conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS postmortems ("
            " id INTEGER PRIMARY KEY,"
            " batch_hash TEXT NOT NULL UNIQUE,"
            " trades_n INTEGER NOT NULL,"
            " wins_n INTEGER NOT NULL,"
            " losses_n INTEGER NOT NULL,"
            " pnl REAL NOT NULL,"
            " window_start TEXT,"
            " window_end TEXT,"
            " lessons TEXT NOT NULL,"
            " model TEXT NOT NULL,"
            " created_at TEXT NOT NULL)"
        )


def seen(digest: str, db: pathlib.Path | str | None = None) -> bool:
    db = db or OPS_DB
    if not pathlib.Path(db).exists():
        return False
    ensure(db)
    with closing(connect(db)) as conn:
        return (
            conn.execute(
                "SELECT 1 FROM postmortems WHERE batch_hash = ?", (digest,)
            ).fetchone()
            is not None
        )


def save(
    digest: str,
    trades: list[dict],
    numbers: dict,
    lessons: str,
    model: str,
    db: pathlib.Path | str | None = None,
) -> bool:
    """Keep one batch's lessons. False when that batch was already kept."""
    db = db or OPS_DB
    ensure(db)
    window_start, window_end = _window(trades)
    with closing(connect(db)) as conn, conn:
        return (
            conn.execute(
                "INSERT OR IGNORE INTO postmortems"
                " (batch_hash, trades_n, wins_n, losses_n, pnl, window_start,"
                " window_end, lessons, model, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    digest,
                    numbers["trades"],
                    numbers["wins"],
                    numbers["losses"],
                    numbers["pnl"],
                    window_start,
                    window_end,
                    lessons,
                    model,
                    _stamp(),
                ),
            ).rowcount
            > 0
        )


def run_once(
    batch: int = BATCH,
    db: pathlib.Path | str | None = None,
    path: pathlib.Path | str | None = None,
) -> dict:
    """One batch's postmortem. A disabled desk reads no ledger."""
    if not scaledown_client.enabled():
        return {"status": "disabled"}

    db = pathlib.Path(db or OPS_DB)
    trades = closed_trades(batch, path)
    if not trades:
        return {"status": "no_trades", "db": str(db)}

    digest = batch_hash(trades)
    if seen(digest, db):
        return {"status": "unchanged", "trades": len(trades), "db": str(db)}

    numbers = stats(trades)
    lessons, model = _lessons(trades, numbers)
    save(digest, trades, numbers, lessons, model, db)
    return {
        "status": "written",
        "trades": len(trades),
        "model": model,
        "pnl": numbers["pnl"],
        "db": str(db),
    }


def main() -> None:
    parser = argparse.ArgumentParser(prog="trading.scaledown_postmortem")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=int, default=3600)
    parser.add_argument("--batch", type=int, default=BATCH)
    args = parser.parse_args()
    while True:
        try:
            print(json.dumps(run_once(args.batch)), flush=True)
        except Exception as exc:  # noqa: BLE001 — the loop must survive one bad read
            print(f"cycle failed: {type(exc).__name__}: {exc}", flush=True)
        if args.once:
            return
        time.sleep(max(60, args.interval))


if __name__ == "__main__":
    main()
