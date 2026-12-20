"""Export the three paper books' equity onto one explicit UTC hourly grid.

The books are three separate SQLite files written by three processes, so a
shared timeline is the only way to compare them — and a filled one would invent
the comparison. Each hour carries the LAST portfolio equity point a book
printed inside that hour; an hour with no print stays null. Nothing is carried
forward, so a gap in the export is a gap in the book, not a flat return.

Every file is opened read-only (`mode=ro` plus `PRAGMA query_only`) and the
JSON records the provenance: which paths were read, the exact grid, how many
points each book had, how many could not be read, and where its holes are.

Usage:

    python3 scripts/export_equity_curves.py \
      --book main=/srv/paper/data/hyperliquid-paper/desk.db \
      --book crypto=/srv/paper/data-crypto/hyperliquid-paper/desk.db \
      --out /tmp/equity_curves.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import sqlite3
import sys
from pathlib import Path

HOUR = 3_600
RULE = (
    "each UTC hour carries the last equity point printed inside that hour; "
    "an hour with no print is null and is never carried forward"
)


def _readonly(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise FileNotFoundError(f"database not found: {path}")
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.execute("PRAGMA query_only=ON")
    return conn


def _utc(value) -> dt.datetime | None:
    """Equity points are UTC as written and naive as stored."""
    try:
        parsed = value if isinstance(value, dt.datetime) else dt.datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return parsed.astimezone(dt.UTC) if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)


def _stamp(hour: int) -> str:
    return dt.datetime.fromtimestamp(hour, dt.UTC).isoformat()


def hourly_equity(path: Path) -> dict:
    """The last portfolio equity print per UTC hour, and what was not readable.

    An hour the book never printed in is absent from `hours` — never 0 and
    never the previous hour's value.
    """
    conn = _readonly(path)
    try:
        rows = conn.execute(
            "select ts, equity from equity_points where bot='portfolio' order by ts, id"
        ).fetchall()
    finally:
        conn.close()
    hours: dict[int, float] = {}
    points = rejected = 0
    for ts, equity in rows:
        points += 1
        at = _utc(ts)
        if at is None or not isinstance(equity, (int, float)) or not math.isfinite(equity):
            rejected += 1
            continue
        hours[int(at.timestamp()) // HOUR * HOUR] = float(equity)
    return {"hours": hours, "points": points, "rejected": rejected}


def _gaps(grid: list[int], values: list[float | None]) -> list[dict]:
    """Runs of hours a book did not print in, so a hole is stated as one."""
    runs: list[dict] = []
    for hour, value in zip(grid, values):
        if value is not None:
            continue
        if runs and runs[-1]["to"] == _stamp(hour - HOUR):
            runs[-1].update(to=_stamp(hour), hours=runs[-1]["hours"] + 1)
        else:
            runs.append({"from": _stamp(hour), "to": _stamp(hour), "hours": 1})
    return runs


def export(books: dict[str, Path]) -> dict:
    curves = {name: hourly_equity(path) for name, path in books.items()}
    observed = [hour for curve in curves.values() for hour in curve["hours"]]
    grid = list(range(min(observed), max(observed) + HOUR, HOUR)) if observed else []
    series = {name: [curve["hours"].get(hour) for hour in grid] for name, curve in curves.items()}
    provenance = {
        name: {
            "source": str(books[name].resolve()),
            "points_read": curve["points"],
            "points_rejected": curve["rejected"],
            "hours_observed": sum(value is not None for value in series[name]),
            "hours_missing": sum(value is None for value in series[name]),
            "first": _stamp(min(curve["hours"])) if curve["hours"] else None,
            "last": _stamp(max(curve["hours"])) if curve["hours"] else None,
        }
        for name, curve in curves.items()
    }
    return {
        "generated_at": dt.datetime.now(dt.UTC).isoformat(),
        "alignment": {
            "grid": "utc_hourly",
            "interval_seconds": HOUR,
            "start": _stamp(grid[0]) if grid else None,
            "end": _stamp(grid[-1]) if grid else None,
            "hours": len(grid),
            "rule": RULE,
        },
        "books": provenance,
        "grid": [_stamp(hour) for hour in grid],
        "series": series,
        "gaps": {name: _gaps(grid, series[name]) for name in series},
    }


def _books(pairs: list[str]) -> dict[str, Path]:
    books: dict[str, Path] = {}
    for pair in pairs:
        name, sep, path = pair.partition("=")
        if not sep or not name or not path:
            raise ValueError(f"expected --book NAME=PATH, got {pair!r}")
        if name in books:
            raise ValueError(f"duplicate book name {name!r}")
        books[name] = Path(path).expanduser()
    return books


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--book", action="append", default=[], metavar="NAME=PATH",
                        help="one book's SQLite file; repeat for each book")
    parser.add_argument("--out", type=Path, required=True, help="JSON file to write")
    args = parser.parse_args(argv)
    try:
        books = _books(args.book)
        if not books:
            raise ValueError("at least one --book is required")
        report = export(books)
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for name, meta in report["books"].items():
        print(f"{name}: {meta['hours_observed']} observed, {meta['hours_missing']} missing, "
              f"{meta['points_rejected']} rejected of {meta['points_read']} points")
    print(f"grid: {report['alignment']['hours']} UTC hours "
          f"{report['alignment']['start']} .. {report['alignment']['end']}")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
