"""Execute a bounded, synthetic Nautilus replay and publish an idempotent receipt."""

import argparse
import hashlib
import json
import subprocess
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np
import pandas as pd

from trading.backtest.engine import BTConfig
from trading.bots import ScalpTrend
from trading.features import build_features
from trading.kernel import run_kernel_backtest


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def replay_receipt():
    root = Path(__file__).resolve().parents[1]
    rev = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    dirty = subprocess.check_output(
        ["git", "status", "--porcelain", "--", "backend/trading", "backend/uv.lock", str(Path(__file__).resolve())],
        cwd=root,
    )
    if dirty:
        raise ValueError("commit replay inputs before producing a revision-pinned receipt")
    seed = 5
    rng = np.random.default_rng(seed)
    n = 400
    close = np.cumsum(rng.normal(2.0, 60, n)) + 40_000
    opened = np.r_[close[0], close[:-1]]
    frame = pd.DataFrame(
        {"open": opened, "close": close,
         "high": np.maximum(opened, close) * (1 + abs(rng.normal(0, 0.002, n))),
         "low": np.minimum(opened, close) * (1 - abs(rng.normal(0, 0.002, n))),
         "volume": abs(rng.normal(1000, 100, n))},
        index=pd.date_range("2025-01-01", periods=n, freq="4h", tz="UTC"),
    )
    cfg = BTConfig(confidence_min=0.5, max_bars_in_trade=10)
    result = run_kernel_backtest(build_features(frame), ScalpTrend(), cfg, "4h")
    trades = [[row[k] for k in ("signal_bar", "entry_bar", "exit_bar", "side", "qty", "reason")]
              + [round(float(row[k]), 8) for k in ("entry_price", "exit_price", "fees", "funding_pnl", "pnl")]
              for row in result.trades]
    if not trades or any(row[0] >= row[1] for row in trades):
        raise ValueError("synthetic execution produced no trades or violated signal timing")
    manifest = {
        "commit": rev, "lock": digest((root / "backend/uv.lock").read_bytes()),
        "versions": {name: version(name) for name in ("nautilus-trader", "numpy", "pandas")},
        "fixture": "synthetic-scalp-v1", "seed": seed,
        "input": digest(frame.to_csv(float_format="%.12g").encode()),
        "config": asdict(cfg), "timeframe": "4h",
    }
    return {"manifest": manifest, "id": digest(canonical(manifest)), "trades": trades,
            "result_sha256": digest(canonical(trades)), "promotion": "none"}


def publish(receipt, root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / (receipt["id"] + ".json")
    content = canonical(receipt) + b"\n"
    with NamedTemporaryFile(dir=root) as tmp:
        tmp.write(content)
        tmp.flush()
        try:
            path.hardlink_to(tmp.name)
        except FileExistsError:
            if path.read_bytes() != content:
                raise ValueError("replay drift: immutable receipt already exists") from None
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path)
    output = publish(replay_receipt(), parser.parse_args().output_dir)
    print(output.read_text(), end="")
