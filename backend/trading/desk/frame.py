"""Incremental feature frame for the paper desk — the live twin of the
backtest's precomputed frame.

Parity contract: features come from `trading.features.build_features`, the
one implementation, recomputed over the whole retained window whenever a bar
closes. Never an incremental approximation of it — a second feature
computation is a second truth, and parity dies there first.

Bars are never dropped within a run: the harness contract hands the strategy
`frame.iloc[:i+1]` keyed by *global* bar index, so pruning history would
shift positions and silently misalign signal bars. Memory is bounded in
practice by worker restarts; the numbers (a 1m bar row ≈ 200 B, ~1 MB per
instrument-day-year) make this a non-issue at desk cadences.

What a closed bar may NOT do is be invalid. A row that is not a price series
(non-finite, non-positive, inverted, negative volume) is refused before its
key is committed, on every entry path — seeded history, REST backfill, live
stream. NaN is not a degraded input here: it flows through every EMA, rvol
and vol_z built on it, and the strategy reads those as decision inputs. A
refused live bar leaves its slot unowned, so the next bar's gap check
recovers it from REST; an unrecoverable one counts as missed, exactly like a
bar the stream never delivered. A refused history or backfill row is the same
hole and is counted on its own path — `missed_bars` therefore means "bars
absent from the frame", however they went missing, and no entry path loses a
bar silently.
"""

import logging
from math import isfinite

import numpy as np
import pandas as pd

from trading.features import build_features

log = logging.getLogger(__name__)

FLOW_COLUMNS = frozenset({
    "trade_count", "buy_volume", "sell_volume", "signed_volume", "signed_coverage",
    "book_imbalance", "book_spread_bps", "book_micro_skew_bps", "book_bid_depth",
    "book_ask_depth", "book_samples",
})


class IncrementalFrame:
    """Frame source for the kernel harness strategy in a live node.

    Seeded with historical candles (feature warm-up needs ~130 bars before
    vol_z and the EMAs converge — a cold node must never trade on noise),
    then extended one row per closed bar by the strategy itself, before any
    evaluation, inside `on_bar`.
    """

    def __init__(self, interval_ns: int | None = None, backfill=None, enrich=None, flow_writer=None, flow_event_writer=None):
        """
        interval_ns: the bar interval in nanoseconds. When given, incoming
        bar timestamps are normalized to the bar-open key and missing bars
        are counted. The desk always passes it; plain construction keeps the
        raw pass-through behavior for isolated users of the class.

        backfill: optional callable (after_open_ns, before_open_ns) ->
        list of candle dicts covering the open times strictly between the
        two keys. Wired in production to the binance REST fetcher; the bars
        a live stream can never deliver are the ones that closed while the
        socket was still connecting — recovering them before first use is
        what makes "no missed tick" an achievable acceptance rather than a
        boot-time lottery.
        """
        self._pending_rows: list[dict] = []
        self._index: list[int] = []
        self._raw_frame: pd.DataFrame | None = None
        self._frame: pd.DataFrame = build_features(self._empty())
        self._last_open_ns: int | None = None
        self._interval_ns = interval_ns
        self._backfill = backfill
        self._enrich = enrich
        self._flow_writer = flow_writer
        self._flow_event_writer = flow_event_writer
        self._flow_buckets: dict[int, dict] = {}
        self.missed_bars = 0  # bars absent from the frame — the soak's failure metric
        self.backfilled_bars = 0  # closed bars the stream missed but REST recovered

    @staticmethod
    def _empty() -> pd.DataFrame:
        return pd.DataFrame(
            {"open": [], "high": [], "low": [], "close": [], "volume": []},
            index=pd.DatetimeIndex([], tz="UTC"),
        )

    def _base_row(self, r) -> dict | None:
        """OHLCV of one bar, or None when it is not a valid price series.

        The one conversion point every bar passes — seeded history, REST
        backfill, live stream — so validation lives here once instead of
        three times. The callers account for a refusal; this only refuses.
        """
        getter = r.get if isinstance(r, dict) else lambda key, default=None: getattr(r, key, default)
        try:
            row = {
                "open": float(getter("open")),
                "high": float(getter("high")),
                "low": float(getter("low")),
                "close": float(getter("close")),
                "volume": float(getter("volume", 0.0) or 0.0),
            }
        except (TypeError, ValueError):  # field absent or not a number
            return None
        if not all(isfinite(value) for value in row.values()):
            return None
        if min(row["open"], row["high"], row["low"], row["close"]) <= 0 or row["volume"] < 0:
            return None
        # OHLC envelope: range_pos = (close - low) / (high - low) is only
        # meaningful while the body sits inside the wick range
        if row["low"] > min(row["open"], row["close"]) or row["high"] < max(row["open"], row["close"]):
            return None
        return row

    def _extra_row(self, ts: pd.Timestamp, seed_row: dict | None = None) -> dict:
        extra = {k: v for k, v in (seed_row or {}).items() if k not in {"open_time", "open", "high", "low", "close", "volume"}}
        if self._enrich is not None:
            try:
                for key, value in (self._enrich(ts) or {}).items():
                    if value is not None:
                        extra[key] = value
            except Exception:
                log.exception("frame enrichment failed at %s", ts)
        return extra

    def _flow_bucket(self, open_ns: int) -> dict:
        return self._flow_buckets.setdefault(open_ns, {
            "buy_volume": 0.0, "sell_volume": 0.0, "trade_count": 0, "trade_ids": set(),
            "imb_sum": 0.0, "spread_sum": 0.0, "skew_sum": 0.0,
            "bid_depth_sum": 0.0, "ask_depth_sum": 0.0, "book_samples": 0,
        })

    def add_trade_flow(
        self,
        ts_event: int,
        size: float,
        buyer_initiated: bool | None,
        price: float | None = None,
        event_key: str | None = None,
    ) -> None:
        """Record one live aggressive trade in its containing bar."""
        if self._interval_ns is None or not isfinite(size) or size <= 0:
            return
        open_ns = (int(ts_event) // self._interval_ns) * self._interval_ns
        closed = self._last_open_ns is not None and open_ns <= self._last_open_ns
        bucket = None if closed else self._flow_bucket(open_ns)
        if bucket is not None and event_key is not None:
            identity = (ts_event, event_key)
            if identity in bucket["trade_ids"]:
                return
            bucket["trade_ids"].add(identity)
        if self._flow_event_writer is not None and price is not None and isfinite(price) and price > 0:
            side = None
            if buyer_initiated is True:
                side = "buyer"
            elif buyer_initiated is False:
                side = "seller"
            try:
                self._flow_event_writer({
                    "ts_event": int(ts_event),
                    "event_type": "trade",
                    "price": float(price),
                    "size": float(size),
                    "side": side,
                    "event_key": event_key,
                    "source": "hyperliquid_live:trades",
                })
            except Exception:
                log.exception("order-flow event persistence failed at %s", ts_event)
        if bucket is None:
            return
        if buyer_initiated is True:
            bucket["buy_volume"] += float(size)
        elif buyer_initiated is False:
            bucket["sell_volume"] += float(size)
        bucket["trade_count"] += 1

    def add_quote_flow(self, ts_event: int, bid: float, ask: float, bid_size: float, ask_size: float) -> None:
        """Record one L1 quote as executable microstructure evidence."""
        if (self._interval_ns is None or not all(map(isfinite, (bid, ask, bid_size, ask_size)))
                or bid <= 0 or ask <= bid or min(bid_size, ask_size) < 0):
            return
        open_ns = (int(ts_event) // self._interval_ns) * self._interval_ns
        if self._last_open_ns is not None and open_ns <= self._last_open_ns:
            return
        bucket = self._flow_bucket(open_ns)
        denom = bid_size + ask_size
        if denom <= 0:
            return
        mid = (bid + ask) / 2
        micro = (bid * ask_size + ask * bid_size) / denom
        bucket["imb_sum"] += (bid_size - ask_size) / denom
        bucket["spread_sum"] += (ask - bid) / mid * 10_000
        bucket["skew_sum"] += (micro - mid) / mid * 10_000
        bucket["bid_depth_sum"] += bid_size
        bucket["ask_depth_sum"] += ask_size
        bucket["book_samples"] += 1

    def _flow_extra(self, open_ns: int) -> dict:
        bucket = self._flow_buckets.get(open_ns)
        if not bucket:
            return {}
        samples = bucket["book_samples"]
        buy = bucket["buy_volume"]
        sell = bucket["sell_volume"]
        has_signed_flow = buy + sell > 0
        out = {
            "trade_count": bucket["trade_count"] or None,
            "buy_volume": buy if has_signed_flow else None,
            "sell_volume": sell if has_signed_flow else None,
            "signed_volume": buy - sell if has_signed_flow else None,
        }
        if samples:
            out.update({
                "book_imbalance": bucket["imb_sum"] / samples,
                "book_spread_bps": bucket["spread_sum"] / samples,
                "book_micro_skew_bps": bucket["skew_sum"] / samples,
                "book_bid_depth": bucket["bid_depth_sum"] / samples,
                "book_ask_depth": bucket["ask_depth_sum"] / samples,
                "book_samples": samples,
            })
        return out

    def seed(self, rows: list[dict]) -> None:
        """Bulk-load history before the node starts. Rows carry open_time,
        open, high, low, close, volume — the candle shape `build_features`
        already eats. Duplicates of bars already present are dropped, and the
        rows are ordered by open time first: the positional contract
        (`frame.iloc[:i+1]` is global bar i) holds only while the key array
        ascends, so a history source handing bars out of order is reordered
        here instead of silently misaligning every later signal. Keys at or
        below the last committed one are refused for the same reason. An
        invalid row leaves the hole the live and backfill paths already count
        as missed; the seed path must count it too or history loses bars
        silently."""
        existing = set(self._index)
        for r in sorted(rows, key=lambda row: self._key_ns(row["open_time"])):
            key = self._key_ns(r["open_time"])
            if key in existing or (self._last_open_ns is not None and key <= self._last_open_ns):
                continue
            row = self._base_row(r)
            if row is None:
                # refused, never recovered: the same hole a stream gap leaves
                self.missed_bars += 1
                log.error("seed bar refused — not a valid price series at %s",
                          pd.Timestamp(key, unit="ns", tz="UTC"))
                continue
            self._index.append(key)
            row.update(self._extra_row(pd.Timestamp(key, unit="ns", tz="UTC"), r))
            self._pending_rows.append(row)
            existing.add(key)
        if self._index:
            self._last_open_ns = self._index[-1]
        self._rebuild()

    @staticmethod
    def _key_ns(open_time) -> int:
        """Bar-open key in nanoseconds from a seed/backfill row timestamp —
        the same key space the normalized bar stream uses."""
        ts = pd.Timestamp(open_time)
        if ts.tzinfo is None:
            ts = ts.tz_localize("UTC")
        return int(ts.value)

    def _check_gap(self, open_ns: int, prev_ns: int) -> int:
        """Count bars skipped between consecutive keys and try to recover
        them. The arithmetic is the honest sequence check a closed-bar
        stream offers: the kline WS publishes no sequence id, and bar k's
        absence is knowable only when bar k+1 (or later) arrives — detection
        is one bar late by construction. Recovery runs BEFORE the triggering
        bar's append so insertion stays order-safe; whatever REST cannot
        recover is what `missed_bars` counts."""
        if self._interval_ns is None:
            return 0
        gap = (open_ns - prev_ns) // self._interval_ns - 1
        if gap <= 0:
            return 0
        unrecovered = self._recover_gap(prev_ns, open_ns)
        if unrecovered > 0:
            self.missed_bars += unrecovered
            log.error(
                "bar stream gap: %d closed bar(s) unrecovered before open %s",
                unrecovered,
                pd.Timestamp(open_ns, unit="ns", tz="UTC"),
            )
        return unrecovered

    def _insert_backfilled(self, rows: list[dict]) -> int:
        """Insert recovered bars BEFORE the live append. Order-safe by
        construction: every backfilled key is strictly greater than the last
        key already present (the window starts after it) and strictly less
        than the incoming bar's key, so appending them now keeps both arrays
        sorted ascending without any positional arithmetic."""
        existing = set(self._index)
        n = 0
        for r in rows:
            key = self._key_ns(r["open_time"])
            if key in existing:
                continue
            row = self._base_row(r)
            if row is None:
                # not recovered: _recover_gap counts it as missed, loud
                log.error("backfilled bar refused — not a valid price series at %s",
                          pd.Timestamp(key, unit="ns", tz="UTC"))
                continue
            self._index.append(key)
            row.update(self._extra_row(pd.Timestamp(key, unit="ns", tz="UTC"), r))
            self._pending_rows.append(row)
            existing.add(key)
            n += 1
        return n

    def _recover_gap(self, after_open_ns: int, before_open_ns: int) -> int:
        """Attempt REST backfill of the gap between two consecutive keys.
        Returns the number of unrecovered bars. Failure modes are loud, not
        silent: a fetch exception leaves the gap counted as missed and is
        logged — a desk that cannot recover history must know it."""
        missing = (before_open_ns - after_open_ns) // self._interval_ns - 1
        if self._backfill is None:
            return missing
        try:
            rows = self._backfill(after_open_ns, before_open_ns) or []
        except Exception:
            log.exception("backfill fetch failed — gap stays missed")
            return missing
        # REST windows can include the boundary bars; only count slots inside the gap.
        on_grid = []
        for row in rows:
            key = self._key_ns(row["open_time"])
            if (
                after_open_ns < key < before_open_ns
                and (key - after_open_ns) % self._interval_ns == 0
            ):
                on_grid.append((key, row))
        on_grid.sort(key=lambda item: item[0])
        recovered = self._insert_backfilled([row for _, row in on_grid])
        self.backfilled_bars += recovered
        if recovered:
            log.warning(
                "backfilled %d bar(s) the stream missed before open %s",
                recovered,
                pd.Timestamp(before_open_ns, unit="ns", tz="UTC"),
            )
        return missing - recovered

    def on_bar_close(self, bar) -> None:
        """Append the kernel bar that just closed — the strategy calls this
        before evaluating, so the frame and the bar stream can never drift
        apart. The frame's key is the bar OPEN.

        Timestamp normalization: the kernel/harness convention (replay,
        `kernel.build_bars`) stamps ts_event AT the open; the Binance
        adapter stamps it at the close (kline.T — see the adapter's
        `parse_to_binance_bar`). Flooring to the interval boundary is the
        identity for open-stamped feeds and maps close-stamped feeds onto
        the open for every T strictly inside the interval — Binance's T is
        the interval's last millisecond, never the boundary. A close-stamped
        feed whose T landed exactly on the boundary would key one bar ahead;
        that failure mode is documented, not silently absent."""
        open_ns = int(bar.ts_event)
        if self._interval_ns is not None:
            open_ns = (open_ns // self._interval_ns) * self._interval_ns
        row = self._base_row(bar)
        if row is None:
            # Refused BEFORE the key is committed. An invalid print must not
            # own its slot: a later valid delivery of the same bar is then
            # accepted rather than dropped as a duplicate, and the next bar's
            # gap check can recover the slot from REST. Committing first
            # would freeze the corruption as frame truth for that key.
            log.error("bar refused — not a valid price series at %s",
                      pd.Timestamp(open_ns, unit="ns", tz="UTC"))
            return False
        if self._last_open_ns is not None:
            if open_ns <= self._last_open_ns:
                return False  # duplicate or out-of-order delivery — never append twice
            self._check_gap(open_ns, self._last_open_ns)
        self._last_open_ns = open_ns
        ts = pd.Timestamp(open_ns, unit="ns", tz="UTC")
        self._index.append(open_ns)
        flow = self._flow_extra(open_ns)
        if flow.get("signed_volume") is not None and row["volume"]:
            flow["signed_coverage"] = ((flow.get("buy_volume") or 0.0) + (flow.get("sell_volume") or 0.0)) / row["volume"]
        row.update(flow)
        if self._flow_writer is not None:
            # Match research: tape intensity is based on the venue candle's
            # total count, not the count the local connection happened to see.
            row["trade_count"] = None
            if flow.get("trade_count") or flow.get("book_samples"):
                try:
                    baseline = self._flow_writer(ts, {**row, **flow, "open_time": ts})
                    if baseline is not None:
                        trade_count, venue_volume = baseline
                        # the venue baseline overwrites the wire volume, so it
                        # passes the same gate the wire bar just passed
                        if isfinite(venue_volume) and venue_volume >= 0:
                            row["trade_count"], row["volume"] = trade_count, venue_volume
                except Exception:
                    log.exception("order-flow persistence failed at %s", ts)
        flush_events = getattr(self._flow_event_writer, "flush", None)
        if flush_events is not None:
            try:
                flush_events()
            except Exception:
                log.exception("order-flow event flush failed at %s", ts)
        for key, value in self._extra_row(ts, None).items():
            # A cached partial collector bucket must not replace the live decision inputs.
            if key not in FLOW_COLUMNS:
                row.setdefault(key, value)
        self._pending_rows.append(row)
        # The closed bucket is immutable once its bar has been appended; drop
        # older fragments so partial/restart data cannot silently improve later.
        for key in list(self._flow_buckets):
            if key <= open_ns:
                del self._flow_buckets[key]
        self._rebuild()
        return True

    def frame_upto(self, count: int) -> pd.DataFrame:
        return self._frame.iloc[:count]

    def frame(self) -> pd.DataFrame:
        return self._frame

    def __len__(self) -> int:
        return len(self._frame)

    def _rebuild(self) -> None:
        if not self._index:
            return
        raw = self._raw_frame
        pending_count = len(self._index) - (len(raw) if raw is not None else 0)
        if len(self._pending_rows) != pending_count:
            raise RuntimeError("incremental frame row materialization drifted")
        if not self._pending_rows:
            return
        if raw is None:
            index = pd.DatetimeIndex(np.asarray(self._index, dtype=np.int64)).tz_localize("UTC")
            raw = pd.DataFrame(self._pending_rows, index=index)
        else:
            start = len(raw)
            keys = np.asarray(self._index[start:], dtype=np.int64)
            index = pd.DatetimeIndex(keys).tz_localize("UTC")
            rows = [
                {key: (np.nan if value is None else value) for key, value in row.items()}
                for row in self._pending_rows
            ]
            raw = pd.concat([raw, pd.DataFrame(rows, index=index)])
        self._raw_frame = raw
        self._pending_rows.clear()
        self._frame = build_features(raw)
