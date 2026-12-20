"""Desk provenance — the DB is the record, kernel state is derived.

Two rules the whole desk obeys:

1. Kernel state (positions, orders) is IN-MEMORY and dies with the process.
   SQLite rows written synchronously inside the fill event itself — never
   batched, never end-of-run. A crash loses at most the in-flight event,
   and the restart logic treats kernel truth as nonexistent anyway.

2. Rows are written in the node loop's thread (the hook fires inside the
   kernel's event dispatch). SQLite writes at bar cadence are microseconds;
   blocking risk is nil, and correctness demands no queue in between.

Timestamps: entry/exit times come from the FILL's ts_event (kernel fact),
converted with the bar-interval convention — a fill stamped at a bar close
belongs to that bar's open key. The interval is the CALLING SPEC's own: a
desk mixing 1h and 4h bots keys each row on the bars that produced it, never
on the roster's first timeframe. `signal_time` is the frame timestamp of the
signal bar; it is what restart rebuilds the timeout counting from, because
bar indices are meaningless across processes.
"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import delete, select

from trading.models import EquityPoint, OpenPosition, SignalRecord, Trade


def _utc_from_ns(ts_ns: int) -> dt.datetime:
    return dt.datetime.fromtimestamp(ts_ns / 1e9, tz=dt.UTC)


def frame_time_at(df, pos: int) -> dt.datetime:
    """Frame-index timestamp as a tz-aware datetime — the signal bar's own
    clock, immune to arrival-time drift."""
    ts = df.index[pos]
    if getattr(ts, "tzinfo", None) is None:
        ts = ts.tz_localize("UTC")
    return ts.to_pydatetime()


class DeskLedger:
    """Writes position lifecycle events into the shared trading tables.
    One instance per desk (not per strategy) — SQLite serializes anyway.
    The bar interval is a per-call argument because one desk can run several
    timeframes at once."""

    def __init__(self, session_factory):
        self._sf = session_factory

    def fill_time(self, ts_event_ns: int, interval_ns: int) -> dt.datetime:
        # kernel fills are stamped at the CLOSE of the filling bar (plus
        # chain latency on a live clock — measured ~200ms in the smoke). The
        # bar-open key is the frame's indexing convention everywhere else:
        # floor(ts - interval) lands on the open for both the exact close
        # stamp and the few-hundred-ms-late live one, where plain subtraction
        # would key the row mid-bar.
        return _utc_from_ns((ts_event_ns - interval_ns) // interval_ns * interval_ns)

    def entry_opened(self, bot: str, spec: dict, pos: dict, interval_ns: int) -> int:
        """INSERT the open position the moment its entry fills. Returns the
        row id so the close path updates instead of searching."""
        fill = pos["entry_fill"]
        session = self._sf()
        try:
            row = OpenPosition(
                bot=bot,
                symbol=spec["symbol"],
                side=pos["side"],
                qty=pos["qty"],
                entry_price=fill["price"],
                stop_loss=pos["stop_loss"],
                take_profit=pos["take_profit"],
                opened_at=self.fill_time(fill["ts_event"], interval_ns),
                signal_time=pos.get("signal_time"),
                confidence=pos["confidence"],
                gate_source="kernel",
                # entry divergence evidence, measured in the node's hook where
                # the frame and the instrument tick size live; None stays None
                entry_dev_ticks=pos.get("entry_dev_ticks"),
                entry_ref_price=pos.get("entry_ref_price"),
                entry_lag_bars=pos.get("entry_lag_bars"),
            )
            session.add(row)
            session.commit()
            return row.id
        finally:
            session.close()

    def position_closed(self, bot: str, spec: dict, pos: dict, interval_ns: int) -> None:
        """Write the completed trade and remove the open row — atomically in
        one transaction, so the DB never shows a position that is both open
        and traded."""
        entry = pos["entry_fill"]
        exit_ = pos["exit_fill"]
        session = self._sf()
        try:
            # a rearmed position's entry drift evidence never survives the
            # restart into the kernel's pos dict — it lives on the open row
            # this transaction is about to delete. Recover it there, in the
            # same transaction, instead of dropping the original entry's
            # measurement: the trade row is the audit surface.
            entry_dev = pos.get("entry_dev_ticks")
            entry_lag = pos.get("entry_lag_bars")
            row_id = pos.get("ledger_row_id")
            if entry_dev is None and row_id is not None:
                open_row = session.get(OpenPosition, row_id)
                if open_row is not None:
                    entry_dev = open_row.entry_dev_ticks
                    entry_lag = open_row.entry_lag_bars
            trade = Trade(
                bot=bot,
                symbol=spec["symbol"],
                side=pos["side"],
                qty=pos["qty"],
                entry_price=pos["entry_price_net"],
                exit_price=pos["exit_price_net"],
                entry_time=self.fill_time(entry["ts_event"], interval_ns),
                exit_time=self.fill_time(exit_["ts_event"], interval_ns),
                pnl=pos["pnl"],
                fees=pos["fees"],
                confidence=pos["confidence"],
                mode="paper",
                gate_source="kernel",
                entry_dev_ticks=entry_dev,
                exit_dev_ticks=pos.get("exit_dev_ticks"),
                entry_lag_bars=entry_lag,
                # the provenance chain's anchor: the trade points at the
                # signal bar it came from, which is what the signals table
                # keys on — trade → signal → sizing chain is walkable in SQL
                signal_time=pos.get("signal_time"),
                exit_reason=exit_.get("role"),
                stop_loss_at_exit=pos.get("stop_loss"),
                take_profit_at_exit=pos.get("take_profit"),
            )
            session.add(trade)
            if row_id is not None:
                session.execute(delete(OpenPosition).where(OpenPosition.id == row_id))
            session.commit()
        finally:
            session.close()

    def equity_point(self, equity: float, bot: str = "portfolio") -> None:
        session = self._sf()
        try:
            session.add(EquityPoint(bot=bot, equity=equity))
            session.commit()
        finally:
            session.close()

    def signal_observed(self, bot: str, spec: dict, record: dict) -> None:
        """INSERT one row per non-None emission — the M3 acceptance seam:
        every signal recorded, including the rejections. Written inside the
        bar event like every other provenance row: the DB is the record, the
        kernel's memory is not. `bar_time` is the signal bar's own timestamp,
        never the arrival clock — the row must survive restarts pointing at
        the same bar it was decided on."""
        import json as _json

        session = self._sf()
        try:
            session.add(
                SignalRecord(
                    bot=bot,
                    symbol=spec["symbol"],
                    timeframe=spec.get("timeframe", ""),
                    bar_time=record["bar_time"],
                    side=record["side"],
                    confidence=record["confidence"],
                    outcome=record["outcome"],
                    details_json=_json.dumps(record.get("details") or {}, default=str),
                )
            )
            session.commit()
        finally:
            session.close()

    def open_positions(self, bot: str) -> list[OpenPosition]:
        session = self._sf()
        try:
            return list(
                session.execute(
                    select(OpenPosition).where(OpenPosition.bot == bot)
                ).scalars()
            )
        finally:
            session.close()
