"""Build a real direction dataset from BTCUSDT 4h candles for ScaleDown tuning.

The production forecaster receives live features and asks a frontier model for a
direction. AgentPrediction rows are empty in this checkout, so this harness uses
realized 4-bar direction as the baseline label and the same feature family the
forecaster sees. It is a proxy, not the frontier model's own label.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "backend" / "data" / "research.db"
OUT = Path(__file__).resolve().parent / "samples.jsonl"
COUNT = 40
THRESHOLD = 0.005


def main() -> None:
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    df = pd.read_sql_query(
        "select open_time, open, high, low, close, volume from candles "
        "where symbol='BTCUSDT' and timeframe='4h' order by open_time",
        con,
    )
    con.close()
    df["ret1"] = df["close"].pct_change()
    df["ret4"] = df["close"].pct_change(4)
    delta = df["close"].diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = (-delta.clip(upper=0)).rolling(14).mean()
    df["rsi"] = 100 - 100 / (1 + gain / loss)
    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - df["close"].shift()).abs(),
            (df["low"] - df["close"].shift()).abs(),
        ],
        axis=1,
    ).max(axis=1)
    df["atr_pct"] = tr.rolling(14).mean() / df["close"] * 100
    df["rvol"] = df["volume"] / df["volume"].rolling(20).mean()
    ema = df["close"].ewm(span=20).mean()
    df["slope"] = (ema / ema.shift(5) - 1) * 100
    df["fwd4"] = df["close"].shift(-4) / df["close"] - 1
    df["label"] = "flat"
    df.loc[df["fwd4"] > THRESHOLD, "label"] = "up"
    df.loc[df["fwd4"] < -THRESHOLD, "label"] = "down"
    usable = df.dropna().tail(1000)
    step = max(1, len(usable) // COUNT)
    rows = []
    for i, row in enumerate(usable.iloc[::step].head(COUNT).itertuples()):
        text = (
            f"symbol: BTCUSDT timeframe: 4h\n"
            f"close: {row.close:.2f}\n"
            f"return_1: {row.ret1 * 100:.3f}%\n"
            f"return_4: {row.ret4 * 100:.3f}%\n"
            f"rsi: {row.rsi:.1f}\n"
            f"atr_pct: {row.atr_pct:.3f}%\n"
            f"rvol: {row.rvol:.3f}\n"
            f"ema20_slope: {row.slope:.3f}%"
        )
        rows.append(
            {
                "id": f"btc4h-{i}",
                "input_text": text,
                "baseline_output": row.label,
                "synthetic": False,
            }
        )
    OUT.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    counts = pd.Series([r["baseline_output"] for r in rows]).value_counts().to_dict()
    print(f"wrote {len(rows)} samples to {OUT}")
    print("labels:", counts)


if __name__ == "__main__":
    main()
