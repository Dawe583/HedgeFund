"""Latest market snapshots collected for the paper engines and research loop.

This is a separate, replaceable data store: quotes and news are not ledger
records, so they live beside `data.db`, never inside it. The collector writes;
the API only reads.
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

DB_PATH = Path(os.environ.get("MARKET_DATA_DB", "data/market_data.db"))


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.execute("PRAGMA journal_mode=WAL")
    return con


def init_db() -> None:
    with _connect() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                kind TEXT NOT NULL,
                symbol TEXT,
                payload TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS snapshots_kind_ts ON snapshots(kind, ts);
            CREATE INDEX IF NOT EXISTS snapshots_symbol_ts ON snapshots(symbol, ts);
            CREATE TABLE IF NOT EXISTS collector_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                ok INTEGER NOT NULL,
                detail TEXT
            );
            """
        )


def record(kind: str, payload: Any, symbol: str | None = None) -> None:
    with _connect() as con:
        con.execute(
            "INSERT INTO snapshots (ts, kind, symbol, payload) VALUES (datetime('now'), ?, ?, ?)",
            (kind, symbol, json.dumps(payload, separators=(",", ":"))),
        )


def record_run(ok: bool, detail: str = "") -> None:
    with _connect() as con:
        con.execute(
            "INSERT INTO collector_runs (ts, ok, detail) VALUES (datetime('now'), ?, ?)",
            (1 if ok else 0, detail[:1000]),
        )


def latest(kind: str | None = None, symbol: str | None = None, limit: int = 50) -> list[dict]:
    if not DB_PATH.exists():
        return []
    where, args = [], []
    if kind:
        where.append("kind = ?")
        args.append(kind)
    if symbol:
        where.append("symbol = ?")
        args.append(symbol)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    order = "ts DESC, id DESC" if where else "id DESC"
    args.append(max(1, min(limit, 500)))
    try:
        with closing(sqlite3.connect(f"{DB_PATH.resolve().as_uri()}?mode=ro", uri=True, timeout=5)) as con:
            rows = con.execute(
                f"SELECT ts, kind, symbol, payload FROM snapshots{clause} ORDER BY {order} LIMIT ?",
                args,
            ).fetchall()
    except sqlite3.Error:
        return []
    out = []
    for ts, row_kind, row_symbol, payload in rows:
        try:
            body = json.loads(payload)
        except json.JSONDecodeError:
            body = payload
        out.append({"ts": ts, "kind": row_kind, "symbol": row_symbol, "payload": body})
    return out


def _latest_one(kind: str, symbol: str | None = None) -> Any:
    rows = latest(kind, symbol, 1)
    return rows[0]["payload"] if rows else None


def allocation() -> dict:
    """A transparent, paper-only target-weight proposal from the collector's
    own snapshots. It is analysis, not an order: the desk's validation gate
    still owns execution."""
    quote_rows = latest("quotes", limit=1)
    quotes = quote_rows[0]["payload"] if quote_rows and quote_rows[0]["payload"] else []
    funding = {row.get("symbol"): row for row in (_latest_one("funding") or [])}
    targets = []
    for quote in quotes:
        symbol = quote.get("symbol")
        if not symbol:
            continue
        hist = _latest_one("history", symbol) or []
        closes = [float(c["close"]) for c in hist if isinstance(c, dict) and c.get("close") is not None]
        if len(closes) < 21:
            continue
        ret20 = closes[-1] / closes[-21] - 1.0
        ret60 = closes[-1] / closes[-61] - 1.0 if len(closes) >= 61 else ret20
        vol = 0.0
        if len(closes) >= 21:
            rets = [closes[i] / closes[i - 1] - 1.0 for i in range(len(closes) - 20, len(closes))]
            mean = sum(rets) / len(rets)
            vol = (sum((r - mean) ** 2 for r in rets) / max(1, len(rets) - 1)) ** 0.5
        base = symbol.replace("-USD", "")
        f = funding.get(base) or {}
        funding_rate = f.get("funding") or 0.0
        score = 0.7 * ret20 + 0.3 * ret60 - 0.25 * float(funding_rate)
        if abs(score) < 0.005:
            continue
        targets.append({
            "symbol": symbol,
            "score": round(score, 6),
            "momentum20": round(ret20, 6),
            "momentum60": round(ret60, 6),
            "volatility": round(vol, 6),
            "funding": funding_rate,
            "price": quote.get("price"),
            "side": "long" if score > 0 else "short",
        })
    targets.sort(key=lambda row: abs(row["score"]), reverse=True)
    gross = sum(abs(row["score"]) for row in targets[:6]) or 1.0
    out = []
    for row in targets[:6]:
        weight = min(0.25, abs(row["score"]) / gross)
        out.append({**row, "weight": round(weight, 4)})
    invested = sum(row["weight"] for row in out)
    return {
        "as_of": quote_rows[0]["ts"] if quote_rows else None,
        "paper_only": True,
        "execution": "proposal_only — a validated strategy must place orders",
        "targets": out,
        "cash_weight": round(max(0.0, 1.0 - invested), 4),
        "method": "70% 20-bar momentum + 30% 60-bar momentum, funding penalty, 25% cap",
    }
