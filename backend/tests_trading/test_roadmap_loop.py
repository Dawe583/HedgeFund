import json
import runpy
from pathlib import Path
from subprocess import CompletedProcess

import pytest

ROOT = Path(__file__).resolve().parents[2]
LOOP = runpy.run_path(str(ROOT / "scripts/roadmap_loop.py"))


def test_branch_join_cannot_bypass_power_check():
    text = (ROOT / "tasks/todo.md").read_text()
    for node in ("1B", "1C", "1D"):
        text = text.replace(f"[x] {node} ", f"[ ] {node} ")
    text = text.replace("[ ] 1B Extract", "[x] 1B Extract")
    assert LOOP["roadmap"](text)["1D"]["blocked_by"] == ["1C"]
    with pytest.raises(ValueError, match="closed before"):
        LOOP["roadmap"](text.replace("[ ] 1D ", "[x] 1D "))


def test_failed_verifier_resumes_without_repeating_passes(tmp_path, monkeypatch):
    revision = "a"
    calls = []

    def check(args, **kwargs):
        calls.append(args[-1])
        return CompletedProcess(args, int(len(calls) == 2), stdout=b"1 passed")

    monkeypatch.setattr("subprocess.check_output", lambda args, **kw: revision if args[1] == "rev-parse" else b"")
    monkeypatch.setattr("subprocess.run", check)
    nodes = ["1A", "1B"]
    assert LOOP["run"](nodes, tmp_path) == 1
    assert LOOP["run"](nodes, tmp_path, resume=True) == 0
    assert len(calls) == 3 and calls[1] == calls[2]
    revision = "b"
    assert LOOP["run"](nodes, tmp_path, resume=True) == 0
    assert len(calls) == 5
    assert len((tmp_path / "history.jsonl").read_text().splitlines()) == 5
    graph = json.loads((tmp_path / "graph.json").read_text())
    assert graph["tasks"]["1B"]["status"] != "accepted"
