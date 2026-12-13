import json

import pytest

from trading.shadow_capture import Capture, read_partition
from trading.shadow_tape import HOUR, replay

T = 480000 * HOUR
GOLD = "xyz:GOLD"


def prints(*ids):
    return {"channel": "trades", "data": [
        {"coin": GOLD, "time": T + 10, "tid": i, "px": "23.5", "sz": "2", "side": "B"}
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
