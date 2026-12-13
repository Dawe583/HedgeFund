"""Run bounded, offline evidence checks and project tasks/todo.md into a local graph."""

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
GRAPH = ROOT / "graphify-out" / "roadmap"
CHECKS = {
    "1A": "test_shadow_tape",
    "1B": "test_shadow_capture",
    "1C": "../tests/test_backup_command",
    "1D": "test_rearm_failures",
    "2A": "test_tradflow_readiness",
    "2B": "test_trad_asset_orderflow",
    "3A": "test_features",
    "3B": "test_native_flow",
    "3C": "test_rust_quant",
    "4A": "test_trad_asset_orderflow",
    "4B": "test_news_event_study",
    "5A": "test_position_marks",
    "5B": "test_fund_budget",
    "7B": "test_research",
}


def roadmap(text):
    tasks = {}
    for done, node, title in re.findall(r"^- \[([x ])\] (\d[A-Z]) (.+)$", text, re.MULTILINE):
        if title.startswith(("tooling:", "pilot:")):
            continue
        if node in tasks:
            raise ValueError(f"duplicate task {node}")
        deps = list(tasks)[-1:]
        if node == "1C":
            deps = []
        if node == "1D":
            deps = ["1B", "1C"]
        if any(dep not in tasks for dep in deps):
            raise ValueError(f"missing prerequisite for {node}")
        blocked = [dep for dep in deps if tasks[dep]["status"] != "accepted"]
        if done == "x" and blocked:
            raise ValueError(f"{node} closed before {blocked}")
        tasks[node] = {
            "title": title, "depends_on": deps, "blocked_by": blocked,
            "status": "accepted" if done == "x" else "blocked" if blocked else "open",
        }
    if list(tasks) != [f"{stage}{step}" for stage, steps in enumerate(
        ("ABCD", "AB", "ABC", "AB", "AB", "AB", "AB"), 1
    ) for step in steps]:
        raise ValueError("roadmap structure changed; review dependencies before running")
    return tasks


def save(path, state):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n")
    tmp.replace(path)


def run(nodes, directory=GRAPH, *, resume=False):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "loop.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        text = (ROOT / "tasks/todo.md").read_text()
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        dirty = subprocess.check_output(
            ["git", "status", "--porcelain", "--", "scripts", "tasks", "backend/trading",
             "backend/native", "backend/tests", "backend/tests_trading"], cwd=ROOT,
        )
        state = {"revision": revision, "dirty": bool(dirty), "tasks": roadmap(text),
                 "plan_sha256": hashlib.sha256(text.encode()).hexdigest(), "checks": {}}
        path = directory / "graph.json"
        if resume and path.is_file() and not dirty:
            old = json.loads(path.read_text())
            if old["revision"] == revision and not old["dirty"] and old["plan_sha256"] == state["plan_sha256"]:
                state["checks"] = old["checks"]
        save(path, state)
        failures = 0
        for node in nodes:
            if state["checks"].get(node, {}).get("result") == "pass":
                continue
            target = f"tests_trading/{CHECKS[node]}.py"
            record = {"node": node, "revision": revision, "dirty": bool(dirty), "target": target,
                      "start": dt.datetime.now(dt.UTC).isoformat(), "result": "running"}
            state["checks"][node] = record
            save(path, state)
            try:
                check = subprocess.run(
                    [sys.executable, "-m", "pytest", "-q", target], cwd=BACKEND,
                    capture_output=True, timeout=180, check=False,
                )
                record.update(exit=check.returncode, digest=hashlib.sha256(check.stdout).hexdigest())
                counts = re.findall(rb"(\d+) passed", check.stdout)
                passed = int(counts[-1]) if counts else 0
                skipped = re.findall(rb"(\d+) skipped", check.stdout)
                skip_count = int(skipped[-1]) if skipped else 0
                ok = check.returncode == 0 and passed and not skip_count
                record.update(passed=passed, skipped=skip_count, result="pass" if ok else "fail")
            except subprocess.TimeoutExpired:
                record["result"] = "timeout"
            except KeyboardInterrupt:
                record["result"] = "cancelled"
                raise
            finally:
                record["end"] = dt.datetime.now(dt.UTC).isoformat()
                with (directory / "history.jsonl").open("a") as log:
                    log.write(json.dumps(record) + "\n")
                save(path, state)
            print(node, record["result"], record.get("passed", 0), flush=True)
            failures += record["result"] != "pass"
        return int(failures > 0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", choices=CHECKS, action="append")
    parser.add_argument("--resume", action="store_true", help="reuse passes only on the same clean revision")
    args = parser.parse_args()
    sys.exit(run(args.check or CHECKS, resume=args.resume))
