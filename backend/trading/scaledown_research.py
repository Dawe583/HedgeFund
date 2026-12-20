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
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import scaledown_client
from trading.researcher_agent import bench_results, ledger_summary

ROOT = Path(__file__).resolve().parent.parent
CANDLES = Path(os.environ.get("SCALEDOWN_RESEARCH_DB", ROOT / "data" / "research.db")).expanduser()
APP_DB = Path(os.environ.get("SCALEDOWN_APP_DB", ROOT / "data.db")).expanduser()
NOTES = Path(os.environ.get("SCALEDOWN_NOTES", ROOT.parent / "docs" / "research" / "scaledown-notes.md")).expanduser()


def _ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)


def market_snapshot(symbol: str = "BTCUSDT", timeframe: str = "4h") -> str:
    try:
        with closing(_ro(CANDLES)) as con:
            rows = con.execute(
                "select open_time, close, volume from candles where symbol=? and timeframe=? "
                "order by open_time desc limit 20",
                (symbol, timeframe),
            ).fetchall()
    except sqlite3.Error as exc:
        return f"candles unavailable: {exc}"
    if not rows:
        return f"no candles for {symbol} {timeframe}"
    lines = [f"{t} close={c} volume={v}" for t, c, v in reversed(rows)]
    return f"{symbol} {timeframe} last 20 bars:\n" + "\n".join(lines)


def family_verdicts() -> str:
    return ledger_summary(str(CANDLES))


def alpha_bench() -> str:
    return bench_results()


def funding_snapshot(symbol: str = "BTCUSDT") -> str:
    try:
        with closing(_ro(CANDLES)) as con:
            rows = con.execute(
                "select funding_time, rate, mark_price from funding_rates "
                "where symbol=? order by funding_time desc limit 12",
                (symbol,),
            ).fetchall()
    except sqlite3.Error as exc:
        return f"funding unavailable: {exc}"
    if not rows:
        return f"no funding rows for {symbol}"
    return f"{symbol} funding last 12:\n" + "\n".join(
        f"{t} rate={r} mark={m}" for t, r, m in reversed(rows)
    )


def watchlist_snapshot() -> str:
    try:
        with closing(_ro(APP_DB)) as con:
            rows = con.execute(
                "select symbol, name, reason from watchlist_items "
                "order by added_at desc limit 20"
            ).fetchall()
    except sqlite3.Error as exc:
        return f"watchlist unavailable: {exc}"
    if not rows:
        return "watchlist is empty"
    return "watchlist:\n" + "\n".join(f"{s} | {n} | {r}" for s, n, r in rows)


def backtest_summary() -> str:
    try:
        with closing(_ro(APP_DB)) as con:
            rows = con.execute(
                "select strategy, symbol, timeframe, trades_n, win_rate, profit_factor, "
                "sharpe, max_dd_pct, total_return_pct from backtest_runs "
                "order by created_at desc limit 10"
            ).fetchall()
    except sqlite3.Error as exc:
        return f"backtests unavailable: {exc}"
    if not rows:
        return "no backtest runs"
    return "latest backtests:\n" + "\n".join(
        f"{s} {sym} {tf} trades={n} win={w} pf={pf} sharpe={sh} dd={dd} ret={ret}"
        for s, sym, tf, n, w, pf, sh, dd, ret in rows
    )


def engine_health() -> str:
    try:
        with closing(_ro(APP_DB)) as con:
            bots = con.execute(
                "select name, running, mode, last_heartbeat, note from bot_status order by name"
            ).fetchall()
            positions = con.execute("select count(*) from open_positions").fetchone()[0]
            trades = con.execute(
                "select count(*), coalesce(sum(pnl), 0) from trades"
            ).fetchone()
    except sqlite3.Error as exc:
        return f"engine health unavailable: {exc}"
    lines = [f"{n} running={r} mode={m} heartbeat={h} note={note}" for n, r, m, h, note in bots]
    return (
        "engine health:\n"
        + ("\n".join(lines) if lines else "no bot_status rows")
        + f"\nopen_positions={positions} trades={trades[0]} realized_pnl={trades[1]}"
    )


def news_snapshot(query: str = "bitcoin ethereum crypto market news") -> str:
    from app import websearch

    found = websearch.search(query)
    if found.failure:
        return f"news search failed: {found.failure}"
    pages = getattr(found, "pages", [])
    if not pages:
        return f"no news pages for {query}"
    return "\n\n".join(
        f"{p.title} | {p.url}\n{p.excerpt}" for p in pages[:8]
    )


def researcher_proposal() -> str:
    from trading.researcher_agent import propose

    return propose(str(CANDLES))


DISPATCH = {
    "market_snapshot": market_snapshot,
    "family_verdicts": family_verdicts,
    "alpha_bench": alpha_bench,
    "funding_snapshot": funding_snapshot,
    "watchlist_snapshot": watchlist_snapshot,
    "backtest_summary": backtest_summary,
    "engine_health": engine_health,
    "news_snapshot": news_snapshot,
    "researcher_proposal": researcher_proposal,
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
    {
        "type": "function",
        "function": {
            "name": "funding_snapshot",
            "description": "Recent funding rates and mark prices for a symbol.",
            "parameters": {
                "type": "object",
                "properties": {"symbol": {"type": "string"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "watchlist_snapshot",
            "description": "The owner's watchlist names and reasons.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "backtest_summary",
            "description": "The latest backtest runs and their metrics.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "engine_health",
            "description": "Both paper engines, open positions and realized PnL.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "news_snapshot",
            "description": "Recent web news for a market query. Slow; use sparingly.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "researcher_proposal",
            "description": "The frontier researcher's next proposal. Slow and expensive.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]


def run_once() -> None:
    if not scaledown_client.enabled():
        raise SystemExit("SCALEDOWN_API_KEY is not set")
    try:
        bench = alpha_bench()
    except (OSError, ValueError):
        bench = ""
    tools = [
        tool for tool in TOOLS
        if tool["function"]["name"] != "alpha_bench" or bench.startswith("--- alpha bench ")
    ]
    question = (
        "Find one concrete research question worth testing next on the BTC perpetual "
        "desk. Choose the single most useful tool to inspect first."
    )
    choice = scaledown_client.toolcall([{"role": "user", "content": question}], tools)
    if not choice:
        raise SystemExit("ScaleDown toolcall returned no tool")
    function = choice.get("function") or {}
    name = str(function.get("name") or "")
    raw_args = function.get("arguments")
    if isinstance(raw_args, dict):
        args = raw_args
    elif not raw_args:
        args = {}
    else:
        try:
            args = json.loads(str(raw_args))
        except (TypeError, ValueError) as exc:
            raise SystemExit(f"invalid tool arguments for {name}: {exc}") from exc
    if not isinstance(args, dict):
        raise SystemExit(f"tool arguments for {name} must be an object")
    if name not in {tool["function"]["name"] for tool in tools}:
        raise SystemExit(f"unavailable research tool: {name}")
    try:
        result = (bench if name == "alpha_bench" else str(DISPATCH[name](**args)))[:1000]
    except TypeError as exc:
        raise SystemExit(f"invalid parameters for {name}: {exc}") from exc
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
        except (SystemExit, Exception) as exc:  # noqa: BLE001 — keep the daemon alive across one bad cycle
            print(f"cycle failed: {type(exc).__name__}: {exc}", flush=True)
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
