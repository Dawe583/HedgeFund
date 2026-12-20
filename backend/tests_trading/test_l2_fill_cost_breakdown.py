"""Cost wiring for the L2 fill comparison: measured spread beside the modeled one.

`scripts/compare_l2_fills.py` is a fill simulator; `trading.costs` supplies the
measured twin of a modeled spread. These tests pin what a report reader must be
able to trust: a two-sided quote yields a signed gap, a missing or crossed quote
yields None — never a 0 that would read as free execution — and the report keys,
`compare` signature and CLI flags that callers already use stay intact.

The replay engines are not installed in the backend environment, so the script
is loaded by path and `compare` is exercised with its two venue calls stubbed.
"""

from __future__ import annotations

import importlib.util
import inspect
import statistics
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from trading.costs import measured_half_spread_bps

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "compare_l2_fills.py"
SPEC = importlib.util.spec_from_file_location("compare_l2_fills", SCRIPT)
l2 = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(l2)

TICK = Decimal("0.1")
FIRST = 1_700_000_000_000_000_000


def _tape(*rows):
    """Events in tape order: (offset_ns, kind, side, price_ticks, quantity_lots)."""
    return [l2.Event(FIRST + offset, kind, side, ticks, lots) for offset, kind, side, ticks, lots in rows]


def _two_sided_tape():
    """Six book states: two one-sided snapshot rows, then four two-sided quotes."""
    return _tape(
        (0, "snapshot", "bid", 99990, 5),     # 9999.0
        (0, "snapshot", "bid", 99970, 5),     # 9997.0
        (0, "snapshot", "ask", 100010, 10),   # 10001.0
        (0, "snapshot", "ask", 100030, 10),   # 10003.0
        (1, "depth", "ask", 100010, 0),       # best ask -> 10003.0
        (2, "depth", "bid", 99990, 0),        # best bid -> 9997.0
    )


def _fill_tape():
    """A tape `compare` accepts: one two-sided snapshot, a trade, a depth update."""
    return _tape(
        (0, "snapshot", "bid", 99999, 3),
        (0, "snapshot", "ask", 100001, 10),
        (1_000_000, "trade", "sell", 99999, 20),
        (2_000_000, "depth", "bid", 99999, 5),
    )


@pytest.fixture
def stubbed_engines(monkeypatch):
    """Both venue calls and the wheel version, so `compare` runs without either engine."""
    monkeypatch.setattr(l2, "version", lambda name: "test")
    monkeypatch.setattr(l2, "_nautilus_fill", lambda *args, **kwargs: l2._result(2, 10000.1))
    monkeypatch.setattr(l2, "_hft_fill", lambda *args, **kwargs: l2._result(0, None))


def test_two_sided_quotes_aggregate_mean_and_median_measured_spread():
    report = l2.cost_report(_two_sided_tape(), TICK, fee_bps=2.0, modeled_slip_bps=4.0)
    measured = [1.0, 1.0, measured_half_spread_bps(9999.0, 10003.0), 3.0]
    assert report["quotes"] == 6
    assert report["quotes_measured"] == 4
    # the two snapshot rows that landed before the ask side arrived
    assert report["quotes_unmeasured"] == 2
    assert report["measured_half_spread_bps"]["mean"] == pytest.approx(statistics.fmean(measured))
    assert report["measured_half_spread_bps"]["median"] == pytest.approx(statistics.median(measured))
    assert report["fee_bps"] == 2.0
    assert report["modeled_slip_bps"] == 4.0


def test_spread_gap_is_signed_against_the_declared_assumption():
    tape = _two_sided_tape()
    overcharged = l2.cost_report(tape, TICK, fee_bps=2.0, modeled_slip_bps=4.0)
    measured_mean = overcharged["measured_half_spread_bps"]["mean"]
    assert overcharged["spread_gap_bps"]["mean"] == pytest.approx(measured_mean - 4.0, abs=1e-6)
    assert overcharged["spread_gap_bps"]["median"] < 0  # the model charged more than the book asked

    undercharged = l2.cost_report(tape, TICK, fee_bps=2.0, modeled_slip_bps=0.5)
    assert undercharged["spread_gap_bps"]["mean"] == pytest.approx(measured_mean - 0.5, abs=1e-6)
    assert undercharged["spread_gap_bps"]["median"] > 0  # the book was worse than the model believed


def test_missing_or_crossed_quotes_stay_none_never_zero():
    one_sided = _tape((0, "snapshot", "bid", 99990, 5), (1, "depth", "bid", 99990, 0))
    report = l2.cost_report(one_sided, TICK, fee_bps=2.0, modeled_slip_bps=1.0)
    assert report["quotes"] == 2
    assert report["quotes_measured"] == 0
    assert report["measured_half_spread_bps"] == {"mean": None, "median": None}
    assert report["spread_gap_bps"] == {"mean": None, "median": None}

    crossed = _tape((0, "snapshot", "bid", 100010, 5), (0, "snapshot", "ask", 100000, 10))
    crossed_report = l2.cost_report(crossed, TICK, fee_bps=2.0, modeled_slip_bps=1.0)
    assert crossed_report["quotes_measured"] == 0
    assert crossed_report["measured_half_spread_bps"]["mean"] is None
    assert crossed_report["spread_gap_bps"]["median"] is None

    empty = l2.cost_report([], TICK, fee_bps=2.0, modeled_slip_bps=1.0)
    assert empty["quotes"] == 0
    assert empty["measured_half_spread_bps"]["mean"] is None
    assert empty["spread_gap_bps"]["mean"] is None


def test_cost_report_attaches_every_documented_key():
    assert set(l2.cost_report(_two_sided_tape(), TICK)) == {
        "fee_bps", "modeled_slip_bps", "quotes", "quotes_measured", "quotes_unmeasured",
        "measured_half_spread_bps", "spread_gap_bps",
    }


def test_report_keeps_every_existing_key_and_only_adds_costs(stubbed_engines):
    report = l2.compare(_fill_tape(), lots=2)
    assert set(report) == {
        "symbol", "first_ns", "last_ns", "events", "events_sha256", "order_lots",
        "price_tick_usdt", "initial_bid_lots", "initial_ask_lots",
        "hftbacktest_version", "nautilus_version", "marketable", "resting", "costs",
    }
    assert report["marketable"] == {
        "limit_usdt": 10000.1,
        "nautilus": {"filled_lots": 2, "average_price_usdt": 10000.1},
        "hftbacktest": {"filled_lots": 0, "average_price_usdt": None},
    }
    assert report["resting"]["limit_usdt"] == 9999.9
    # 9999.9 / 10000.1 against a 10000.0 mid is a tenth of a bp
    assert report["costs"]["measured_half_spread_bps"]["mean"] == pytest.approx(0.1)
    assert report["costs"]["quotes_measured"] == 2


def test_compare_keeps_its_keyword_only_contract():
    params = inspect.signature(l2.compare).parameters
    assert list(params) == ["events", "lots", "tick", "fee_bps", "modeled_slip_bps"]
    assert params["lots"].kind is inspect.Parameter.KEYWORD_ONLY
    assert params["tick"].default == TICK


def test_cli_keeps_its_flags_and_forwards_the_declared_costs(monkeypatch, tmp_path):
    seen = {}

    def fake_read(path, *, trades, **kwargs):
        return [l2.Event(FIRST, "trade", "sell", 99999, 1)] if trades else _fill_tape()[:2]

    def fake_compare(events, **kwargs):
        seen.update(kwargs)
        return {"ok": True}

    monkeypatch.setattr(l2, "_read", fake_read)
    monkeypatch.setattr(l2, "compare", fake_compare)
    monkeypatch.setattr(sys, "argv", [
        "compare_l2_fills.py",
        "--depth", str(tmp_path / "depth.csv.gz"),
        "--trades", str(tmp_path / "trades.csv.gz"),
        "--duration-ms", "5000",
        "--lots", "2",
        "--tick-size", "0.1",
        "--fee-bps", "3",
        "--modeled-slip-bps", "1.5",
    ])
    l2.main()
    assert seen == {"lots": 2, "tick": TICK, "fee_bps": 3.0, "modeled_slip_bps": 1.5}
