"""Continuous paper research loop for ScaleDown tools. Never trades.

Each cycle asks `sd_toolcall` which HedgeFund research tool to use, runs it,
then asks `sd_summarize` for a short note. Notes append to
`docs/research/scaledown-notes.md`. The loop is paper-only: it has no order
path and never touches the live gate.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sqlite3
import time
from pathlib import Path

import scaledown_client
from trading.researcher_agent import bench_results, ledger_summary

ROOT = Path(__file__).resolve().parent.parent
CANDLES = ROOT / "data" / "research.db"
APP_DB = ROOT / "data.db"
NOTES = ROOT.parent / "docs" / "research" / "scaledown-notes.md"


def market_snapshot(symbol: str = "BTCUSDT", timeframe: str = "4h") -> str:
    con = sqlite3.connect(f"file:{CANDLES}?mode=ro", uri=True)
    rows = con.execute(
        "select open_time, close, volume from candles where symbol=? and timeframe=? "
        "order by open_time desc limit 20",
        (symbol, timeframe),
    ).fetchall()
    con.close()
    if not rows:
        return f"no candles for {symbol} {timeframe}"
    lines = [f"{t} close={c} volume={v}" for t, c, v in reversed(rows)]
    return f"{symbol} {timeframe} last 20 bars:\n" + "\n".join(lines)


def family_verdicts() -> str:
    return ledger_summary(str(CANDLES))


def alpha_bench() -> str:
    return bench_results()


DISPATCH = {
    "market_snapshot": market_snapshot,
    "family_verdicts": family_verdicts,
    "alpha_bench": alpha_bench,
}

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "market_snapshot",
            "description": "Recent BTCUSDT candles from the research store.",
            "parameters": {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string"},
                    "timeframe": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "family_verdicts",
            "description": "The research ledger: families, phases and verdicts.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "alpha_bench",
            "description": "The alpha bench results across research families.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


def run_once() -> None:
    if not scaledown_client.enabled():
        raise SystemExit("SCALEDOWN_API_KEY is not set")
    question = (
        "Find one concrete research question worth testing next on the BTC perpetual "
        "desk. Choose the single most useful tool to inspect first."
    )
    choice = scaledown_client.toolcall([{"role": "user", "content": question}], TOOLS)
    if not choice:
        raise SystemExit("ScaleDown toolcall returned no tool")
    function = choice.get("function") or {}
    name = str(function.get("name") or "")
    args = json.loads(str(function.get("arguments") or "{}"))
    if name not in DISPATCH:
        raise SystemExit(f"unknown tool: {name}")
    result = str(DISPATCH[name](**args))[:1000]
    note = scaledown_client.summarize(
        "Write a short research note for a paper trading desk. State one testable "
        "hypothesis, the evidence seen, and the next measurement. No advice, no "
        "profit promise.\n\n" + result
    )
    if not note:
        note = result[:1500]
    NOTES.parent.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    with NOTES.open("a") as handle:
        handle.write(f"\n## {stamp} — {name}\n\n{note}\n")
    print(f"{stamp} {name}: {len(note)} chars -> {NOTES}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="trading.scaledown_research")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=int, default=900)
    args = parser.parse_args()
    if args.once:
        run_once()
        return
    while True:
        try:
            run_once()
        except SystemExit as exc:
            print(f"cycle failed: {exc}")
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
