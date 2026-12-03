"""Backtest both HedgeFund engines against realized direction.

HFT = 1h BTCUSDT, SCALP = 4h BTCUSDT. For each sampled bar it compares the
deterministic heuristic the forecaster already falls back to with ScaleDown
`classify`, and writes both rows into `agent_predictions` in a scratch DB.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import scaledown_client  # noqa: E402
from trading.agents.forecaster import Forecaster  # noqa: E402
from trading.models import AgentPrediction, init_schema, make_engine, make_session_factory  # noqa: E402

DB = ROOT / "backend" / "data" / "research.db"
SCRATCH = Path("/tmp/hedgefund-scaledown-test.db")
COUNT = 20
LABELS = [
    {"name": "up", "rubric": "Does the evidence point to the next bars closing higher?"},
    {"name": "down", "rubric": "Does the evidence point to the next bars closing lower?"},
    {"name": "flat", "rubric": "Do the signals conflict or point to no directional move?"},
]
ENGINES = [("hft", "1h", 0.003), ("scalp", "4h", 0.005)]


def load(timeframe: str) -> pd.DataFrame:
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    df = pd.read_sql_query(
        "select open_time, open, high, low, close, volume from candles "
        f"where symbol='BTCUSDT' and timeframe='{timeframe}' order by open_time",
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
    return df.dropna().tail(1200)


def label(fwd: float, threshold: float) -> str:
    if fwd > threshold:
        return "up"
    if fwd < -threshold:
        return "down"
    return "flat"


def main() -> None:
    SCRATCH.unlink(missing_ok=True)
    engine = make_engine(f"sqlite:///{SCRATCH}")
    init_schema(engine)
    Session = make_session_factory(engine)
    report = {}
    for bot, timeframe, threshold in ENGINES:
        df = load(timeframe)
        step = max(1, len(df) // COUNT)
        rows = list(df.iloc[::step].head(COUNT).itertuples())
        truth, heuristic, scaledown = [], [], []
        with Session() as session:
            for row in rows:
                ctx = {
                    "price": round(float(row.close), 2),
                    "trend_strength": round(float(row.slope), 3),
                    "rsi": round(float(row.rsi), 1),
                    "atr_pct": round(float(row.atr_pct) * 100, 3),
                    "rvol": round(float(row.rvol), 3),
                    "regime": round(float(row.ret4) * 100, 4),
                }
                text = f"bot: {bot} timeframe: {timeframe}\nmetrics: {json.dumps(ctx)}"
                actual = label(float(row.fwd4), threshold)
                h = Forecaster._heuristic(ctx)
                result = scaledown_client.classify(text, LABELS) or {}
                s = str(result.get("top_label") or "flat")
                if s not in ("up", "down", "flat"):
                    s = "flat"
                truth.append(actual)
                heuristic.append(h)
                scaledown.append(s)
                for source, direction in (("heuristic", h), ("scaledown", s)):
                    session.add(
                        AgentPrediction(
                            bot=bot,
                            symbol="BTCUSDT",
                            timeframe=timeframe,
                            direction=direction,
                            confidence=Forecaster._heuristic_conf(ctx, direction),
                            expected_move_pct=Forecaster._heuristic_move(ctx, direction),
                            horizon_bars=4,
                            price_at_ts=float(row.close),
                            reasoning=f"[backtest:{source}] {json.dumps(ctx)}",
                            signal_confidence=0.0,
                            source=source,
                        )
                    )
            session.commit()

        def score(pred: list[str]) -> float:
            return round(sum(1 for t, p in zip(truth, pred) if t == p) / len(truth), 3)

        report[bot] = {
            "timeframe": timeframe,
            "samples": len(rows),
            "actual": {k: truth.count(k) for k in ("up", "down", "flat")},
            "heuristic_accuracy": score(heuristic),
            "scaledown_accuracy": score(scaledown),
            "heuristic_calls": {k: heuristic.count(k) for k in ("up", "down", "flat")},
            "scaledown_calls": {k: scaledown.count(k) for k in ("up", "down", "flat")},
        }
    (Path(__file__).resolve().parent / "engine_backtest.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
