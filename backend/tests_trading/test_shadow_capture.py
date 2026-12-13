import asyncio
import json
import sys
import types

import pyarrow.parquet as pq
import pytest

from trading import shadow_capture
from trading.shadow_capture import Capture, LowDisk, read_partition
from trading.shadow_tape import HOUR, replay

T = 480000 * HOUR
GOLD = "xyz:GOLD"


def prints(*ids, at=T + 10):
    return {"channel": "trades", "data": [
        {"coin": GOLD, "time": at, "tid": i, "px": "23.5", "sz": "2", "side": "B"}
        for i in ids
    ]}


def test_restart_replay_late_revision_and_fenced_publication(tmp_path):
    with Capture(tmp_path) as first:
        first.record(prints(1, 2), T + 20)
        with pytest.raises(BlockingIOError), Capture(tmp_path):
            pass
    with Capture(tmp_path) as second:
        second.record(prints(2, 3), T + 50)
        with pytest.raises(ValueError):
            second.publish(GOLD, T, T + HOUR - 1)
        manifest = second.publish(GOLD, T, T + HOUR)
        meta = json.loads(manifest.read_text())
        assert meta["gaps"] == [[T + 20, T + 50]]
        assert meta["certified"] is False
        assert meta["trade_count"] == 3
        assert second.publish(GOLD, T, T + HOUR + 1) == manifest
        second.record(prints(4), T + HOUR + 2)
        revised = second.publish(GOLD, T, T + HOUR + 3)
        assert revised != manifest
        assert json.loads(revised.read_text())["trade_count"] == 4
        rows = read_partition(manifest)
        bar, = replay(GOLD, T, T + HOUR, [json.loads(row["payload"]) for row in rows])
        assert bar["delta"] == "6"
        assert len(rows) == 4
        (tmp_path / meta["file"]).write_bytes(b"damaged")
        with pytest.raises(ValueError, match="digest"):
            read_partition(manifest)


def test_crash_before_manifest_and_quote_isolation(tmp_path, monkeypatch):
    with Capture(tmp_path) as capture:
        capture.record({"channel": "bbo", "data": {"coin": GOLD, "time": T, "bbo": [
            {"px": "99", "sz": "2"}, {"px": "101", "sz": "1"}]}}, T + 2)
        with monkeypatch.context() as patch:
            def fail(*args):
                raise OSError("power loss")
            patch.setattr(capture, "_publish_manifest", fail)
            with pytest.raises(OSError):
                capture.publish(GOLD, T, T + HOUR)
        assert not list(tmp_path.glob("*.json"))
        manifest = capture.publish(GOLD, T, T + HOUR)
        assert read_partition(manifest)[0]["channel"] == "bbo"
        assert json.loads(manifest.read_text())["issues"] == ["missing_hour"]
        assert not list(tmp_path.glob("*desk*"))


def test_live_publisher_cannot_overwrite_a_newer_revision(tmp_path, monkeypatch):
    with Capture(tmp_path) as writer, Capture(tmp_path, export_only=True) as reader:
        writer.record(prints(1), T + 10)
        publish = reader._publish_manifest

        def delayed(path, meta):
            writer.record(prints(2), T + HOUR + 1)
            with pytest.raises(BlockingIOError):
                writer.publish(GOLD, T, T + HOUR + 2)
            publish(path, meta)

        with monkeypatch.context() as patch:
            patch.setattr(reader, "_publish_manifest", delayed)
            first = reader.publish(GOLD, T, T + HOUR)
        second = reader.publish(GOLD, T, T + HOUR + 3)
        assert len(read_partition(first)) == 1
        assert len(read_partition(second)) == 2


def test_closed_hours_export_unattended_without_rereading(tmp_path, monkeypatch):
    writes, reads = [], []
    write_table, read_table = pq.write_table, pq.read_table
    monkeypatch.setattr(pq, "write_table", lambda *a, **k: writes.append(1) or write_table(*a, **k))
    monkeypatch.setattr(pq, "read_table", lambda *a, **k: reads.append(1) or read_table(*a, **k))
    with Capture(tmp_path) as capture:
        capture.record(prints(1), T + 20)
        capture.record(prints(2, at=T + HOUR + 10), T + HOUR + 20)
        assert [p.name for p in capture.publish_closed(T + HOUR + 30)] == [
            f"v1-GOLD-{T}-1-0.json"]
        assert [p.name for p in capture.publish_closed(T + 2 * HOUR + 30)] == [
            f"v1-GOLD-{T + HOUR}-2-0.json"]
        assert (len(writes), len(reads)) == (2, 0)
        assert capture.publish_closed(T + 3 * HOUR + 30) == []
        assert (len(writes), len(reads)) == (2, 0)
    with Capture(tmp_path) as capture:
        capture.record(prints(3), T + 3 * HOUR + 10)
        revised = capture.publish_closed(T + 3 * HOUR + 30)
        assert [p.name for p in revised] == [
            f"v1-GOLD-{T}-3-0.json", f"v1-GOLD-{T + HOUR}-2-1.json"]
        assert json.loads(revised[0].read_text())["trade_count"] == 2
        assert json.loads(revised[1].read_text())["gaps"] == [[T + HOUR + 20, T + 3 * HOUR + 10]]
        assert (len(writes), len(reads)) == (4, 0)


def test_backlog_survives_later_hour_being_published_first(tmp_path):
    with Capture(tmp_path) as capture:
        capture.record(prints(1), T + 20)
        capture.record(prints(2, at=T + 4 * HOUR), T + 4 * HOUR + 10)
        capture.publish(GOLD, T + 4 * HOUR, T + 5 * HOUR)
    with Capture(tmp_path) as capture:
        recovered, = capture.publish_closed(T + 6 * HOUR)
        assert json.loads(recovered.read_text())["start_ms"] == T


def test_exporter_sweeps_once_per_closed_hour_and_stops_on_low_disk(tmp_path, monkeypatch):
    free = [10 * 1024**3]
    monkeypatch.setattr(shadow_capture.shutil, "disk_usage",
                        lambda path: types.SimpleNamespace(free=free[0]))
    with Capture(tmp_path) as capture:
        capture.record(prints(1), T + 20)
        tick = shadow_capture.exporter(capture, lookback_hours=96, min_free_mb=1024)
        tick(T + HOUR + 30)
        assert len(list(tmp_path.glob("*.json"))) == 1
        tick(T + HOUR + 90)
        assert len(list(tmp_path.glob("*.json"))) == 1
        free[0] = 1024**2
        with pytest.raises(LowDisk):
            tick(T + HOUR + 60_000)
        assert len(list(tmp_path.glob("*.json"))) == 1


def test_main_stops_before_collecting_when_disk_is_low(tmp_path, monkeypatch):
    monkeypatch.setattr(shadow_capture.shutil, "disk_usage",
                        lambda path: types.SimpleNamespace(free=1024**2))
    monkeypatch.setattr(shadow_capture.os, "umask", lambda mode: 0)
    monkeypatch.setattr(shadow_capture.logging, "basicConfig", lambda **kwargs: None)
    monkeypatch.setattr(sys, "argv", ["shadow_capture", "--root", str(tmp_path), "--seconds", "1"])
    monkeypatch.setattr(shadow_capture, "websockets", types.SimpleNamespace(
        connect=lambda *args, **kwargs: pytest.fail("capture must not start"), WebSocketException=OSError))
    with pytest.raises(SystemExit) as stop:
        shadow_capture.main()
    assert stop.value.code == 2
    assert not list(tmp_path.glob("*.json"))


def test_collect_keeps_capturing_across_quiet_stream_and_reconnect(tmp_path, monkeypatch):
    clock = [T + 20]

    def tick_clock():
        clock[0] += 10
        return clock[0]

    class Socket:
        def __init__(self, tid):
            self.tid = tid
            self.calls = 0
            self.sent = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def send(self, raw):
            self.sent.append(json.loads(raw))

        async def recv(self):
            self.calls += 1
            if self.calls == 1:
                return json.dumps(prints(self.tid))
            if self.calls < 4:
                await asyncio.sleep(1)
            raise OSError("stream closed")

    sockets = []

    def connect(*args, **kwargs):
        sockets.append(Socket(len(sockets) + 1))
        return sockets[-1]

    monkeypatch.setattr(shadow_capture.websockets, "connect", connect)
    monkeypatch.setattr(shadow_capture, "now_ms", tick_clock)
    monkeypatch.setattr(shadow_capture, "RECV_TIMEOUT", 0.01)
    monkeypatch.setattr(shadow_capture, "RECONNECT_DELAY", 0.05)
    with Capture(tmp_path) as capture:
        sweeps = []

        async def run():
            async with asyncio.timeout(0.5):
                await shadow_capture.collect(capture, sweeps.append)

        with pytest.raises(TimeoutError):
            asyncio.run(run())
        assert len(sockets) >= 2
        assert len(sockets[0].sent) == 6
        assert capture.db.execute("SELECT count(*) FROM events").fetchone()[0] >= 2
        start, end = capture.db.execute("SELECT start_ms,end_ms FROM gaps").fetchone()
        assert start < end
        assert len(sweeps) >= 3
