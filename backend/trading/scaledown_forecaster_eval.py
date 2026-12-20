"""Score the desk's own forecasts against what the tape did. Read-only.

`agent_predictions` records the direction a bot called and the price it saw.
The table cannot say whether the call was right — only the candles that came
after it can. This module joins the two: one row per prediction, the realized
return over `horizon_bars` bars, and whether the direction it bet on was the
one that paid. The same numbers are split by `source`, so "does ScaleDown's
classify beat the heuristic out of sample" is a measured figure rather than an
impression.

Both files are opened `mode=ro`. The app database is the owner's real records
and a report is not a writer: a missing file answers "nothing measured", and
neither file is ever created here. A prediction whose exit bar is not on the
tape yet is `unmatured` and contributes to no average — never a zero return,
which would read as a wrong call.

No order path is imported, and none is reachable: this module reads two SQLite
files and returns a dict.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import sqlite3
import sys
from collections import defaultdict

# The same two files `trading.scaledown_research` reads, named the same way.
ROOT = pathlib.Path(__file__).resolve().parent.parent
PREDICTIONS = pathlib.Path(os.environ.get("SCALEDOWN_APP_DB", ROOT / "data.db")).expanduser()
CANDLES = pathlib.Path(os.environ.get("SCALEDOWN_RESEARCH_DB", ROOT / "data" / "research.db")).expanduser()

DEFAULT_HORIZON_BARS = 4
MAX_HORIZON_BARS = 100
# Below this many matured rows a rate is a description of a handful of calls,
# not a measurement of a model. The caller is told rather than left to guess.
SMALL_SAMPLE_N = 30

# A direction and the sign it bets on. Anything else — `flat`, `neutral`, an
# unknown label — is not a directional call, so it is counted and skipped
# rather than scored as a miss.
_SIGN = {"up": 1.0, "long": 1.0, "down": -1.0, "short": -1.0}

# The desk's bar vocabulary, in seconds. Only needed to know whether the last
# bar on the tape has closed yet.
_BAR_SECONDS = {
    "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1_800,
    "1h": 3_600, "2h": 7_200, "4h": 14_400, "6h": 21_600, "8h": 28_800,
    "12h": 43_200, "1d": 86_400, "1w": 604_800,
}


def _ro(path: pathlib.Path) -> sqlite3.Connection | None:
    """A connection that cannot create the file or change a row, or None.

    `mode=ro` is the guarantee and not a convention: SQLite refuses to create
    a missing file or write through this handle, so a report can never be the
    reason a store exists.
    """
    if not path.is_file():
        return None
    try:
        return sqlite3.connect(
            f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5.0
        )
    except sqlite3.Error:
        return None


def _stamp(raw) -> dt.datetime | None:
    """A stored timestamp as an aware UTC datetime, or None if unreadable.

    The writers keep SQLite's `YYYY-MM-DD HH:MM:SS.ffffff` text; an ISO string
    with a `T` and an offset is read too, because a row written by hand is
    still a row.
    """
    if isinstance(raw, dt.datetime):
        at = raw
    else:
        text = str(raw or "").strip()
        if not text:
            return None
        try:
            at = dt.datetime.fromisoformat(text)
        except ValueError:
            return None
    return at if at.tzinfo else at.replace(tzinfo=dt.UTC)


def _literal(at: dt.datetime) -> str:
    """`at` in the format the candle writers store, for the query's floor.

    Only a floor: the match itself compares parsed datetimes, so a store with
    another format reads slower and never scores differently.
    """
    return at.astimezone(dt.UTC).strftime("%Y-%m-%d %H:%M:%S.%f")


def _bar_seconds(timeframe: str) -> int | None:
    return _BAR_SECONDS.get(str(timeframe or "").strip().lower())


def _preferred_venue(venues) -> str:
    """One tape per pair, by the desk's own preference order.

    The candles schema keeps a venue per row because spot, perp and fallback
    bars are three different tapes. Scoring a perp forecast against a spot
    close would measure an instrument nobody trades, so the choice is made
    once per pair and only that tape is scored.
    """
    from trading.storage import VENUE_PREFERENCE

    def rank(venue: str) -> int:
        return (
            VENUE_PREFERENCE.index(venue)
            if venue in VENUE_PREFERENCE
            else len(VENUE_PREFERENCE)
        )

    return min(venues, key=rank)


def _predictions(path: pathlib.Path) -> list[tuple]:
    """Every stored prediction, oldest first. A missing table reads as none."""
    connection = _ro(path)
    if connection is None:
        return []
    try:
        return connection.execute(
            "SELECT id, ts, bot, symbol, timeframe, direction, horizon_bars, source"
            " FROM agent_predictions ORDER BY ts, id"
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        connection.close()


def _tape(
    connection: sqlite3.Connection,
    symbol: str,
    timeframe: str,
    floor: dt.datetime,
    now: dt.datetime,
) -> list[tuple[dt.datetime, float]]:
    """The closed bars of one symbol/timeframe on the preferred venue, oldest first.

    A bar is closed once its own duration has run out; the newest bar on a
    live tape is usually still forming, and its close is a price in motion.
    """
    try:
        rows = connection.execute(
            "SELECT venue, open_time, close FROM candles"
            " WHERE symbol = ? AND timeframe = ? AND open_time >= ?"
            " ORDER BY open_time",
            (symbol, timeframe, _literal(floor)),
        ).fetchall()
    except sqlite3.Error:
        return []

    by_venue: dict[str, list[tuple[dt.datetime, float]]] = defaultdict(list)
    for venue, opened, close in rows:
        when = _stamp(opened)
        if when is None or close is None:
            continue
        by_venue[str(venue or "")].append((when, float(close)))
    if not by_venue:
        return []

    bars = sorted(by_venue[_preferred_venue(by_venue)], key=lambda bar: bar[0])
    span = _bar_seconds(timeframe)
    if span is None:
        # shortcut: an unknown timeframe cannot be dated to its close, so its
        # bars are taken as closed; add it to _BAR_SECONDS before trusting it.
        return bars
    duration = dt.timedelta(seconds=span)
    return [bar for bar in bars if bar[0] + duration <= now]


def _horizon(value) -> int:
    try:
        horizon = int(value)
    except (TypeError, ValueError):
        raise ValueError("horizon_bars must be a whole number of bars") from None
    if not 1 <= horizon <= MAX_HORIZON_BARS:
        raise ValueError(f"horizon_bars must be between 1 and {MAX_HORIZON_BARS}")
    return horizon


def _summary(rows: list[dict], horizon: int) -> dict:
    """Counts, hit rate and mean signed return over one set of scored rows."""
    matured = [row for row in rows if row["status"] == "matured"]
    directional = [row for row in matured if row["direction_correct"] is not None]
    return {
        "horizon_bars": horizon,
        "matured_n": len(matured),
        "unmatured_n": sum(1 for row in rows if row["status"] == "unmatured"),
        "no_candles_n": sum(1 for row in rows if row.get("reason") == "no_candles"),
        "directional_n": len(directional),
        "flat_n": len(matured) - len(directional),
        "hit_rate": (
            round(sum(row["direction_correct"] for row in directional) / len(directional), 4)
            if directional
            else None
        ),
        # A fraction of the entry close (0.01 is +1 %), signed by the call.
        "mean_signed_return": (
            round(sum(row["signed_return"] for row in directional) / len(directional), 6)
            if directional
            else None
        ),
        "small_sample": len(matured) < SMALL_SAMPLE_N,
    }


def evaluate(
    *,
    app_db: pathlib.Path | str | None = None,
    research_db: pathlib.Path | str | None = None,
    horizon_bars: int = DEFAULT_HORIZON_BARS,
    now: dt.datetime | None = None,
) -> dict:
    """Every prediction scored against the tape, overall and per `source`.

    The entry is the first closed bar that opened at or after the prediction's
    own timestamp — never a bar that opened before the call, so no future
    price can reach it — and the exit is `horizon_bars` bars later. The return
    is measured close to close, signed by the direction the bot called.

    A row with no exit bar on the tape is `unmatured`: it is counted and never
    averaged, because "not yet" is not "wrong".
    """
    horizon = _horizon(horizon_bars)
    at = now or dt.datetime.now(dt.UTC)
    if at.tzinfo is None:
        at = at.replace(tzinfo=dt.UTC)

    predictions = _predictions(pathlib.Path(app_db) if app_db else PREDICTIONS)

    pairs: dict[tuple[str, str], dt.datetime] = {}
    for _id, raw_ts, _bot, symbol, timeframe, _direction, _declared, _source in predictions:
        when = _stamp(raw_ts)
        if when is None:
            continue
        pair = (str(symbol or ""), str(timeframe or ""))
        if pair not in pairs or when < pairs[pair]:
            pairs[pair] = when

    tapes: dict[tuple[str, str], list[tuple[dt.datetime, float]]] = {}
    connection = _ro(pathlib.Path(research_db) if research_db else CANDLES)
    if connection is not None:
        try:
            for (symbol, timeframe), floor in pairs.items():
                tapes[(symbol, timeframe)] = _tape(connection, symbol, timeframe, floor, at)
        finally:
            connection.close()

    rows: list[dict] = []
    for prediction_id, raw_ts, bot, symbol, timeframe, direction, declared, source in predictions:
        label = str(direction or "").strip().lower()
        when = _stamp(raw_ts)
        row = {
            "id": prediction_id,
            "bot": bot,
            "symbol": symbol,
            "timeframe": timeframe,
            "at": when.isoformat() if when else None,
            "direction": label,
            "source": str(source or "unknown"),
            "horizon_bars": horizon,
            "declared_horizon_bars": declared,
            "status": "unmatured",
            "reason": None,
            "entry_at": None,
            "entry_close": None,
            "exit_at": None,
            "exit_close": None,
            "signed_return": None,
            "direction_correct": None,
        }
        rows.append(row)

        bars = tapes.get((str(symbol or ""), str(timeframe or "")), [])
        if when is None:
            row["reason"] = "no_timestamp"
            continue
        if not bars:
            row["reason"] = "no_candles"
            continue
        entry_index = next(
            (index for index, (opened, _close) in enumerate(bars) if opened >= when), None
        )
        exit_index = None if entry_index is None else entry_index + horizon
        if exit_index is None or exit_index >= len(bars):
            row["reason"] = "awaiting_exit"
            continue

        entry_at, entry_close = bars[entry_index]
        exit_at, exit_close = bars[exit_index]
        if not entry_close:
            # A zero close is not a price, and dividing by it would score the
            # call against arithmetic rather than against the tape.
            row["reason"] = "bad_tape"
            continue
        change = exit_close / entry_close - 1.0
        sign = _SIGN.get(label)
        row.update(
            {
                "status": "matured",
                "entry_at": entry_at.isoformat(),
                "entry_close": entry_close,
                "exit_at": exit_at.isoformat(),
                "exit_close": exit_close,
                # A flat call has no sign to bet, so its return is left out of
                # the average rather than counted as a zero.
                "signed_return": round(change * sign, 6) if sign is not None else None,
                "direction_correct": (
                    None if sign is None else 1 if change * sign > 0 else 0
                ),
            }
        )

    by_source = [
        {"source": name, **_summary([row for row in rows if row["source"] == name], horizon)}
        for name in sorted({row["source"] for row in rows})
    ]
    return {**_summary(rows, horizon), "by_source": by_source, "rows": rows}


def main(argv: list[str] | None = None) -> int:
    """Print the report for a shell, without being a writer.

    The same two stores `evaluate` reads, named on the command line so an
    operator never has to guess the default paths. Nothing is written: both
    files are opened `mode=ro`, a missing one answers "nothing measured", and
    an impossible horizon is refused before either is touched.
    """
    parser = argparse.ArgumentParser(
        description=(
            "Score stored agent predictions against the closed candle tape. "
            "Read-only; prints JSON to stdout."
        )
    )
    parser.add_argument(
        "--app-db",
        type=pathlib.Path,
        default=PREDICTIONS,
        help="agent_predictions store (default: %(default)s)",
    )
    parser.add_argument(
        "--research-db",
        type=pathlib.Path,
        default=CANDLES,
        help="candle store (default: %(default)s)",
    )
    parser.add_argument(
        "--horizon",
        type=int,
        default=DEFAULT_HORIZON_BARS,
        help=f"bars from entry to exit, 1..{MAX_HORIZON_BARS} (default: %(default)s)",
    )
    args = parser.parse_args(argv)
    try:
        report = evaluate(
            app_db=args.app_db,
            research_db=args.research_db,
            horizon_bars=args.horizon,
        )
    except ValueError as exc:
        print(f"scaledown_forecaster_eval: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
