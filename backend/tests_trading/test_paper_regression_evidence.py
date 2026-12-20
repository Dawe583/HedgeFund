import datetime as dt
import json
import sqlite3

import pytest

from scripts.paper_regression_evidence import write_evidence
from trading.portfolio_replay import fingerprint


def synthetic_tape(path):
    start = dt.datetime(2026, 11, 3, tzinfo=dt.UTC)
    payload = {"BTC": [], "xyz:SP500": []}
    for index in range(258):
        opened = start + dt.timedelta(hours=4 * index)
        ms = int(opened.timestamp() * 1000)
        for symbol, base, step in (("BTC", 100.0, 0.2), ("xyz:SP500", 50.0, 0.05)):
            close = base + index * step
            open_price = close - step / 2
            payload[symbol].append([
                ms,
                open_price,
                close + 1.0,
                min(open_price, close) - 1.0,
                close,
                100.0 + index,
                0.000001,
                0.000001,
                0.000001,
                0.000001,
            ])
    raw = json.dumps(payload, separators=(",", ":")).encode()
    path.write_bytes(raw)
    return raw


def test_populated_paper_regression_evidence_is_offline_and_reproducible(tmp_path):
    tape_path = tmp_path / "owner-tape.json"
    raw = synthetic_tape(tape_path)
    digest = fingerprint(raw)
    scratch = tmp_path / "scratch"
    manifest = write_evidence(scratch, tape_path, expected_sha256=digest, force=True)

    assert manifest["price_source"]["tape_sha256"] == digest
    assert manifest["fill_model"]["not_venue_executions"] is True
    assert manifest["fill_model"]["no_live_orders"] is True
    assert manifest["paper_positions"]["closed_realized_net_pnl"] != 0
    assert len(manifest["paper_positions"]["open"]) == 2
    assert {row["symbol"] for row in manifest["paper_positions"]["open"]} == {"BTC", "xyz:SP500"}
    assert "insufficient evidence" in manifest["portfolio_replay"]["missing_outcome"]

    first_report = (scratch / "portfolio-replay.json").read_bytes()
    report = json.loads(first_report)
    assert report["source"] == "cached"
    assert report["evidence"] == "insufficient_data"
    assert report["input_sha256"] == digest
    assert report["bars"] == 90
    assert any(row["stress"]["fees_slippage"] > 0 for row in report["cases"])

    with sqlite3.connect(scratch / "trading.db") as db:
        count, pnl, fees = db.execute("select count(*), sum(pnl), sum(fees) from trades").fetchone()
        assert count == 2
        assert pnl == pytest.approx(manifest["paper_positions"]["closed_realized_net_pnl"])
        assert fees > 0
        assert db.execute("select count(*) from open_positions").fetchone() == (2,)
        assert db.execute("select distinct mode from trades").fetchall() == [("paper",)]
        assert db.execute("select distinct gate_source from open_positions").fetchall() == [("simulated",)]

    with sqlite3.connect(scratch / "research.db") as db:
        assert db.execute("select symbol, count(*) from candles group by symbol order by symbol").fetchall() == [
            ("BTC", 258), ("xyz:SP500", 258),
        ]
        assert db.execute("select close from candles where symbol='BTC' order by open_time desc limit 1").fetchone()[0] > 0

    write_evidence(scratch, tape_path, expected_sha256=digest, force=True)
    assert (scratch / "portfolio-replay.json").read_bytes() == first_report


def test_owner_tape_digest_mismatch_is_rejected(tmp_path):
    tape_path = tmp_path / "owner-tape.json"
    synthetic_tape(tape_path)
    with pytest.raises(ValueError, match="digest"):
        write_evidence(tmp_path / "scratch", tape_path, expected_sha256="0" * 64, force=True)
