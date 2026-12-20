"""Prune already-aggregated orderflow_events from a research store, fail-closed.

Wave 4 ops: the Pi's `backend/data/research.db` carries ~1.4 GB of raw tick
evidence and its SD card is I/O-saturated by the collector. The hourly
`orderflow_bars` row already preserves each hour's signed flow, so the raw
events behind a *certified* hour are redundant — but only there. An event row
for symbol S in hour H is eligible for deletion only when BOTH hold:

  (a) its `ts_event` is strictly older than `now - keep_days` (UTC), and
  (b) an `orderflow_bars` row for the same (symbol, venue, H) at
      timeframe='1h' exists AND has a non-NULL `signed_volume`.

(b) is the whole safety property: a NULL `signed_volume` bar is exactly what
`repair-orderflow-signed` recomputes from the raw events. Deleting those
events would make the repair impossible and turn missing flow into a permanent
hole. A missing bar is equally protected — absence of the aggregate is not
evidence that the aggregate preserves anything.

Dry-run is the default and opens the store `mode=ro` (no writes, no byte
changes). `--apply` deletes in bounded per-batch transactions so live
collectors keep writing instead of facing one multi-million-row lock, and
`--vacuum` stays opt-in because it rewrites the entire file.

Usage:

    python3 scripts/prune_orderflow_events.py --db backend/data/research.db
    python3 scripts/prune_orderflow_events.py --db backend/data/research.db \\
        --apply --batch-size 20000
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sqlite3
import sys
from pathlib import Path

HOUR_NS = 3_600 * 1_000_000_000
BAR_TIMEFRAME = "1h"
DEFAULT_KEEP_DAYS = 60
# Below two weeks the aggregate cannot be trusted to have settled: the repair
# sweep and the candle reconciliation both lag, so a short window would delete
# evidence the store is still expected to consolidate. Refused, not warned.
MIN_KEEP_DAYS = 14
DEFAULT_BATCH_SIZE = 50_000
BUSY_TIMEOUT_S = 30.0
_EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
_ONE_US = dt.timedelta(microseconds=1)


class PruneRefused(RuntimeError):
    """Fail-closed refusal: this store or this request is not safe to prune."""


def _utcnow() -> dt.datetime:
    """The run's clock; a seam, so a test can pin the cutoff it asserts on."""
    return dt.datetime.now(dt.UTC)


def _ns(value: dt.datetime) -> int:
    """Exact epoch nanoseconds for an aware datetime (integer, never float)."""
    return (value - _EPOCH) // _ONE_US * 1_000


def hour_start_ns(ts_event: int) -> int:
    """The UTC hour containing an event, as epoch nanoseconds."""
    return ts_event - ts_event % HOUR_NS


def _bar_hour_ns(open_time) -> int:
    """The UTC hour a stored `orderflow_bars.open_time` names.

    SQLite holds the column as naive-UTC text (`2026-01-01 03:00:00.000000`);
    anything unparseable aborts the run, because a bar whose hour cannot be
    read cannot certify that hour.
    """
    if isinstance(open_time, bytes):
        open_time = open_time.decode()
    if isinstance(open_time, dt.datetime):
        parsed = open_time
    elif isinstance(open_time, str):
        text = open_time.strip()
        if text[-1:] in {"Z", "z"}:
            text = text[:-1] + "+00:00"
        try:
            parsed = dt.datetime.fromisoformat(text)
        except ValueError as exc:
            raise PruneRefused(f"unparseable orderflow_bars.open_time: {open_time!r}") from exc
    else:
        raise PruneRefused(f"unparseable orderflow_bars.open_time: {open_time!r}")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    return hour_start_ns(_ns(parsed.astimezone(dt.UTC)))


def _connect(db: Path, *, readonly: bool) -> sqlite3.Connection:
    """Open the store, refusing to create or repair anything.

    `mode=rw` rather than the default `rwc`: a mistyped path must fail, never
    materialise an empty database that then reports zero rows to delete.
    Autocommit (`isolation_level=None`) so each batch's transaction is the one
    this script opened, with no implicit transaction underneath it.
    """
    if not db.is_file():
        raise PruneRefused(f"database not found: {db}")
    mode = "ro" if readonly else "rw"
    conn = sqlite3.connect(
        f"{db.resolve().as_uri()}?mode={mode}", uri=True, timeout=BUSY_TIMEOUT_S, isolation_level=None
    )
    if readonly:
        conn.execute("PRAGMA query_only=ON")
    return conn


def _require_tables(conn: sqlite3.Connection) -> None:
    present = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table in ("orderflow_events", "orderflow_bars"):
        if table not in present:
            raise PruneRefused(f"{table} table absent; not an orderflow research store")


def certified_hours(conn: sqlite3.Connection) -> set[tuple[str, str, int]]:
    """(symbol, venue, hour) triples whose 1h bar already holds signed flow.

    Only these hours are redundant evidence. Everything else in the store —
    NULL `signed_volume`, missing bar — is the raw material a repair still
    needs.
    """
    return {
        (symbol, venue, _bar_hour_ns(open_time))
        for symbol, venue, open_time in conn.execute(
            "SELECT symbol, venue, open_time FROM orderflow_bars"
            " WHERE timeframe = ? AND signed_volume IS NOT NULL",
            (BAR_TIMEFRAME,),
        )
    }


def _scan_and_prune(
    conn: sqlite3.Connection,
    certified: set[tuple[str, str, int]],
    *,
    cutoff_ns: int,
    batch_size: int,
    apply: bool,
) -> tuple[dict[str, int], int, int]:
    """Walk events by primary key, counting and (when applying) deleting.

    The id cursor advances before each batch is deleted, so no row is skipped
    and no row is visited twice.
    """
    counts = {"eligible_rows": 0, "protected_null_or_missing_bar_rows": 0, "kept_recent_rows": 0}
    deleted = batches = 0
    last_id = 0
    while True:
        rows = conn.execute(
            "SELECT id, symbol, venue, ts_event FROM orderflow_events WHERE id > ? ORDER BY id LIMIT ?",
            (last_id, batch_size),
        ).fetchall()
        if not rows:
            break
        last_id = rows[-1][0]
        doomed = []
        for event_id, symbol, venue, ts_event in rows:
            if ts_event is None:
                # Cannot be placed in time, so it can never be evidence for deletion.
                counts["protected_null_or_missing_bar_rows"] += 1
            elif ts_event >= cutoff_ns:
                counts["kept_recent_rows"] += 1
            elif (symbol, venue, hour_start_ns(ts_event)) in certified:
                doomed.append((event_id,))
            else:
                counts["protected_null_or_missing_bar_rows"] += 1
        counts["eligible_rows"] += len(doomed)
        if apply and doomed:
            # One bounded transaction per batch: the write lock is held for
            # `batch_size` deletes, never for the whole store.
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany("DELETE FROM orderflow_events WHERE id = ?", doomed)
            conn.execute("COMMIT")
            deleted += len(doomed)
            batches += 1
    return counts, deleted, batches


def prune(
    db: Path,
    *,
    keep_days: int = DEFAULT_KEEP_DAYS,
    batch_size: int = DEFAULT_BATCH_SIZE,
    apply: bool = False,
    vacuum: bool = False,
    now: dt.datetime | None = None,
) -> dict:
    """Validate, scan, and (only with `apply`) delete; returns the report."""
    if not isinstance(keep_days, int) or isinstance(keep_days, bool):
        raise PruneRefused(f"--keep-days must be an integer, got {keep_days!r}")
    if keep_days < MIN_KEEP_DAYS:
        raise PruneRefused(f"--keep-days {keep_days} is below the {MIN_KEEP_DAYS}-day floor; refusing")
    if not isinstance(batch_size, int) or isinstance(batch_size, bool) or batch_size < 1:
        raise PruneRefused(f"--batch-size must be a positive integer, got {batch_size!r}")
    if vacuum and not apply:
        raise PruneRefused("--vacuum requires --apply; a dry-run never rewrites the store")
    now = now or _utcnow()
    if now.tzinfo is None:
        raise PruneRefused("now must be timezone-aware UTC")
    cutoff = now.astimezone(dt.UTC) - dt.timedelta(days=keep_days)

    conn = _connect(Path(db), readonly=not apply)
    try:
        _require_tables(conn)
        certified = certified_hours(conn)
        counts, deleted, batches = _scan_and_prune(
            conn, certified, cutoff_ns=_ns(cutoff), batch_size=batch_size, apply=apply
        )
        if apply and vacuum:
            conn.execute("VACUUM")
    finally:
        conn.close()

    report = {
        "dry_run": not apply,
        "eligible_rows": counts["eligible_rows"],
        "protected_null_or_missing_bar_rows": counts["protected_null_or_missing_bar_rows"],
        "kept_recent_rows": counts["kept_recent_rows"],
        "cutoff_utc": cutoff.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "db": str(db),
        "keep_days": keep_days,
        "batch_size": batch_size,
    }
    if apply:
        report["deleted_rows"] = deleted
        report["batches"] = batches
        report["vacuumed"] = vacuum
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Prune aggregated orderflow_events (fail-closed).")
    parser.add_argument("--db", type=Path, required=True, help="research store with orderflow_events/orderflow_bars")
    parser.add_argument(
        "--keep-days",
        type=int,
        default=DEFAULT_KEEP_DAYS,
        help=f"keep events newer than this many days (floor: {MIN_KEEP_DAYS})",
    )
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE, help="rows per delete transaction")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="delete the eligible rows")
    mode.add_argument("--dry-run", dest="apply", action="store_false", help="count only (default)")
    parser.add_argument("--vacuum", action="store_true", help="VACUUM after deleting; rewrites the whole file")
    parser.set_defaults(apply=False)
    args = parser.parse_args(argv)
    try:
        report = prune(
            args.db,
            keep_days=args.keep_days,
            batch_size=args.batch_size,
            apply=args.apply,
            vacuum=args.vacuum,
        )
    except PruneRefused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
