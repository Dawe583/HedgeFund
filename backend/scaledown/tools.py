"""The read-only tools a ScaleDown question may be answered from.

Ten names, and every one of them is a READING of records the desk already
keeps: the app's own database through the app's own read paths (`crud`,
`analytics`), and the desk's stores through a connection opened `mode=ro` —
the same door `trading/basis.py` uses, and the reason a missing file is
"not available" rather than a file created by a read. None of them writes,
none of them places an order, and none of them reaches the live path: this
module holds no writer, no order endpoint and no engine token, and
`test_no_tool_can_write_or_reach_an_order` checks that on the source.

`toolcall` picks a tool by the schema `definitions()` hands it. `execute`
validates the name and the arguments at that boundary — an unknown tool, a
body that is not JSON, a property the schema does not have or a value of the
wrong type is refused and nothing runs. A well-formed call whose value breaks
a domain rule (a symbol that is not a symbol) runs and answers in one honest
sentence: the ask route's answer is built from these strings, so a refusal
the summarizer can read beats an exception it cannot.
"""

from __future__ import annotations

import json
import logging
import pathlib
import re
import sqlite3
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from app import analytics, crud
from app.database import SessionLocal
from trading import config as trading_config

logger = logging.getLogger(__name__)

# How many characters of a tool's answer travel as evidence. A figure, a date
# and a ticker fit many times over; a table does not, and the answer is
# written from this text alone.
EVIDENCE_LIMIT = 1200
MIN_EVIDENCE = 100
MAX_EVIDENCE = 4000

# A ticker as the desk writes one: letters, digits, and the dot and dash of a
# class share or a pair. The pattern is the boundary, not a suggestion — it is
# what keeps a symbol out of the query as SQL.
_SYMBOL = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,15}$")


@dataclass(frozen=True)
class Tool:
    """One reading: the schema `toolcall` chooses it by, and the handler."""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[dict[str, Any]], str]


# --- The stores -------------------------------------------------------------


def _trading_db_path() -> pathlib.Path | None:
    """The desk's own SQLite file, or None when the desk is not on SQLite.

    `get_settings` reads `TRADING_DATABASE_URL`, not the app's `DATABASE_URL`,
    so this is deliberately its own reading: the desk and the records may be
    two files, and a tool that read the wrong one would answer confidently
    about the wrong desk. `shortcut: SQLite only; the managed Postgres desk
    answers "not available" — upgrade when the desk moves there`.
    """
    url = trading_config.get_settings().database_url
    if not url.startswith("sqlite:///"):
        return None
    return pathlib.Path(url.removeprefix("sqlite:///"))


def _research_db_path() -> pathlib.Path | None:
    """The research store, which holds the funding events (`data/research.db`)."""
    data_dir = trading_config.get_settings().data_dir
    return pathlib.Path(data_dir) / "research.db"


def _rows(
    path: pathlib.Path | None, sql: str, params: Sequence[Any] = ()
) -> list[tuple] | None:
    """Rows from one of the desk's stores, or None when it cannot be read.

    Read-only by construction: `mode=ro` can neither create a missing file nor
    write a row, which is the guarantee the whole module stands on. A query
    the store does not have the table for is None, not an exception — the desk
    is written by other processes, and a tool is not the place to decide the
    schema is wrong.
    """
    if path is None or not path.is_file():
        return None
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
    except sqlite3.Error:
        return None
    try:
        return connection.execute(sql, tuple(params)).fetchall()
    except sqlite3.Error:
        logger.warning("scaledown tool query could not read %s", path.name, exc_info=True)
        return None
    finally:
        connection.close()


# --- The tools --------------------------------------------------------------


def _symbols(raw: Any) -> list[str] | None:
    """Up to ten tickers from one comma-separated argument, or None."""
    if not isinstance(raw, str):
        return None
    parts = [part.strip().upper() for part in raw.split(",") if part.strip()]
    if not parts or len(parts) > 10:
        return None
    return parts if all(_SYMBOL.match(part) for part in parts) else None


def _symbol(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    symbol = raw.strip().upper()
    return symbol if _SYMBOL.match(symbol) else None


def _market_quotes(args: dict[str, Any]) -> str:
    symbols = _symbols(args.get("symbols"))
    if symbols is None:
        return "symbols: give up to ten tickers separated by commas"
    with SessionLocal() as db:
        cached = crud.get_cached_prices(db, symbols)
    if not cached:
        return (
            f"no cached quote for {', '.join(symbols)}: the desk prices on "
            "demand, so this is unknown, not zero"
        )
    lines = [
        f"{symbol} {quote['price']} {quote['currency'] or 'currency unknown'} "
        f"as of {quote['as_of']}"
        for symbol, quote in cached.items()
    ]
    missing = [symbol for symbol in symbols if symbol not in cached]
    if missing:
        lines.append(f"no cached quote for {', '.join(missing)}")
    return "cached quotes:\n" + "\n".join(lines)


def _funding(args: dict[str, Any]) -> str:
    symbol = _symbol(args.get("symbol") or "BTCUSDT")
    if symbol is None:
        return "symbol: give one ticker, for example BTCUSDT"
    rows = _rows(
        _research_db_path(),
        "select funding_time, rate, mark_price from funding_rates "
        "where symbol = ? order by funding_time desc limit 8",
        (symbol,),
    )
    if rows is None:
        return "the funding store is not available"
    if not rows:
        return f"no funding rows for {symbol}"
    lines = [
        f"{stamp} rate {float(rate):+.6f} mark {float(mark):.2f}"
        for stamp, rate, mark in reversed(rows)
    ]
    return f"{symbol} funding, oldest of the last 8 first:\n" + "\n".join(lines)


def _portfolio_summary(args: dict[str, Any]) -> str:
    with SessionLocal() as db:
        summary = analytics.compute_summary(db)
    return (
        f"net worth {summary['net_worth']:.2f} {summary['base_currency']} as of "
        f"{summary['as_of'] or 'no dated record'}; investments "
        f"{summary['investments_total']:.2f} "
        f"({summary['investments_at_market']:.2f} at market), cash "
        f"{summary['cash_total']:.2f}, real {summary['real_total']:.2f}, "
        f"liabilities {summary['liabilities_total']:.2f}"
    )


def _engine_health(args: dict[str, Any]) -> str:
    path = _trading_db_path()
    bots = _rows(
        path,
        "select name, running, mode, last_heartbeat from bot_status "
        "where substr(name, 1, 2) <> '__' order by name",
    )
    positions = _rows(path, "select count(*) from open_positions")
    trades = _rows(path, "select count(*), coalesce(sum(pnl), 0) from trades")
    if bots is None or positions is None or trades is None:
        return "the desk store is not available"
    lines = [
        f"{name} {'running' if running else 'stopped'} {mode} "
        f"last heartbeat {heartbeat or 'never'}"
        for name, running, mode, heartbeat in bots
    ] or ["no bot rows"]
    lines.append(f"open positions {positions[0][0]}")
    lines.append(f"trades {trades[0][0]} realized pnl {float(trades[0][1]):.2f}")
    return "engine health:\n" + "\n".join(lines)


def _watchlist(args: dict[str, Any]) -> str:
    limit = max(1, min(int(args.get("limit", 10)), 20))
    with SessionLocal() as db:
        items = crud.get_watchlist_items(db)
    if not items:
        return "the watchlist is empty"
    lines = [
        f"{item.symbol or item.isin or item.name} | {item.name} | "
        f"{_clip(item.reason, 160)}"
        for item in items[:limit]
    ]
    return "watchlist, newest first:\n" + "\n".join(lines)


def _backtest_summary(args: dict[str, Any]) -> str:
    limit = max(1, min(int(args.get("limit", 5)), 20))
    rows = _rows(
        _trading_db_path(),
        "select strategy, symbol, timeframe, trades_n, win_rate, profit_factor, "
        "sharpe, max_dd_pct, total_return_pct from backtest_runs "
        "order by created_at desc, id desc limit ?",
        (limit,),
    )
    if rows is None:
        return "the desk store is not available"
    if not rows:
        return "no backtest runs"
    lines = [
        f"{strategy} {symbol} {timeframe} trades {trades} "
        f"win {float(win):.0%} pf {float(pf):.2f} sharpe {float(sharpe):.2f} "
        f"dd {float(dd):.1f}% return {float(ret):+.1f}%"
        for strategy, symbol, timeframe, trades, win, pf, sharpe, dd, ret in rows
    ]
    return "latest backtests:\n" + "\n".join(lines)


def _risk_status(args: dict[str, Any]) -> str:
    path = _trading_db_path()
    switch = _rows(path, "select running, note from bot_status where name = '__killswitch'")
    events = _rows(
        path,
        "select created_at, bot, symbol, rail, decision from risk_events "
        "order by id desc limit 5",
    )
    if switch is None or events is None:
        return "the desk store is not available"
    settings = trading_config.get_settings()
    lines = [
        f"declared rails: daily loss {settings.risk_max_daily_loss_pct:.0%}, "
        f"killswitch {settings.risk_killswitch_dd_pct:.0%}, risk per trade "
        f"{settings.risk_per_trade_risk_pct:.0%}"
    ]
    if switch:
        running, note = switch[0]
        lines.append(
            f"killswitch {'armed' if running else 'tripped or idle'}"
            f"{f' ({note})' if note else ''}"
        )
    else:
        lines.append("killswitch: no state row")
    if events:
        lines.extend(
            f"{stamp} {bot} {symbol or 'desk'} {rail} {decision}"
            for stamp, bot, symbol, rail, decision in events
        )
    else:
        lines.append("no rail firings on record")
    return "\n".join(lines)


def _allocation(args: dict[str, Any]) -> str:
    with SessionLocal() as db:
        allocation = analytics.compute_allocation(db)
    classes = ", ".join(
        f"{row['asset_class']} {row['value']:.2f}"
        for row in allocation["by_asset_class"]
    ) or "nothing classified"
    real = ", ".join(
        f"{row['category']} {row['value']:.2f}"
        for row in allocation["by_real_category"]
    ) or "nothing classified"
    return (
        f"financial {allocation['financial_total']:.2f} "
        f"{allocation['base_currency']} ({classes}); real "
        f"{allocation['real_total']:.2f} ({real})"
    )


def _news(args: dict[str, Any]) -> str:
    query = str(args.get("query") or "market news").strip()
    if not query or len(query) > 200:
        return "query: give one search phrase, under 200 characters"
    from app import websearch

    found = websearch.search(query)
    if found.failure:
        return f"the news search failed: {_clip(found.failure, 160)}"
    if not found.pages:
        return f"no news pages for {query}"
    lines = [
        f"{page.title} | {page.url} | {_clip(page.excerpt, 160)}"
        for page in found.pages[:5]
    ]
    return "news, newest first:\n" + "\n".join(lines)


def _econ_calendar(args: dict[str, Any]) -> str:
    limit = max(1, min(int(args.get("limit", 8)), 20))
    from app import market

    events = market._cached("econcal", 3600, market._fetch_weekly_econ_events)
    if not isinstance(events, list) or not events:
        return "no scheduled economic events this week"
    lines = [
        f"{event.get('date')} {event.get('country')} {event.get('title')} "
        f"impact {event.get('impact')} forecast {event.get('forecast') or 'n/a'} "
        f"actual {event.get('actual') or 'n/a'}"
        for event in events[:limit]
        if isinstance(event, dict)
    ]
    return "economic calendar:\n" + "\n".join(lines)


TOOLS: tuple[Tool, ...] = (
    Tool(
        "market_quotes",
        "The last cached price, currency and close date for up to ten tickers. "
        "Cached readings only: nothing is fetched.",
        {
            "type": "object",
            "properties": {
                "symbols": {
                    "type": "string",
                    "description": "Tickers separated by commas, at most ten.",
                    "maxLength": 200,
                }
            },
            "required": ["symbols"],
            "additionalProperties": False,
        },
        _market_quotes,
    ),
    Tool(
        "funding",
        "Recent perpetual funding rates and mark prices for one symbol.",
        {
            "type": "object",
            "properties": {
                "symbol": {
                    "type": "string",
                    "description": "One ticker, for example BTCUSDT.",
                    "maxLength": 16,
                }
            },
            "additionalProperties": False,
        },
        _funding,
    ),
    Tool(
        "portfolio_summary",
        "Net worth and its parts, in the app's base currency, as of the last dated record.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        _portfolio_summary,
    ),
    Tool(
        "engine_health",
        "The paper engines, their heartbeat, open positions and realized PnL.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        _engine_health,
    ),
    Tool(
        "watchlist",
        "The ideas parked on the watchlist and the reason each was put there.",
        {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": "How many lines, at most 20.",
                    "minimum": 1,
                    "maximum": 20,
                }
            },
            "additionalProperties": False,
        },
        _watchlist,
    ),
    Tool(
        "backtest_summary",
        "The latest backtest runs and their measured metrics.",
        {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": "How many runs, at most 20.",
                    "minimum": 1,
                    "maximum": 20,
                }
            },
            "additionalProperties": False,
        },
        _backtest_summary,
    ),
    Tool(
        "risk_status",
        "The declared risk rails, the killswitch state and the last rail firings.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        _risk_status,
    ),
    Tool(
        "allocation",
        "The financial allocation by asset class and the real assets by category.",
        {"type": "object", "properties": {}, "additionalProperties": False},
        _allocation,
    ),
    Tool(
        "news",
        "A web search for recent news. Slow; use it only when asked about news.",
        {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "One search phrase.",
                    "maxLength": 200,
                }
            },
            "additionalProperties": False,
        },
        _news,
    ),
    Tool(
        "econ_calendar",
        "This week's scheduled economic events, with impact and consensus.",
        {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": "How many events, at most 20.",
                    "minimum": 1,
                    "maximum": 20,
                }
            },
            "additionalProperties": False,
        },
        _econ_calendar,
    ),
)

REGISTRY: dict[str, Tool] = {tool.name: tool for tool in TOOLS}


def definitions() -> list[dict[str, Any]]:
    """The registry in the wire shape `gateway.toolcall` takes."""
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            },
        }
        for tool in TOOLS
    ]


# --- The boundary -----------------------------------------------------------


def _arguments(raw: Any) -> dict[str, Any] | None:
    """The call's arguments as an object, or None. `toolcall` hands them over
    as a JSON string; a stand-in in a test may hand over the object."""
    if raw is None or raw == "":
        return {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    return raw if isinstance(raw, dict) else None


def _conforms(arguments: dict[str, Any], parameters: dict[str, Any]) -> bool:
    """Whether the call's body is the shape the schema declares.

    `additionalProperties: false`, the required names present, and each value
    the declared type inside its declared bound — the three a caller can get
    wrong, and the three that keep a handler from reading an argument it did
    not expect.
    """
    properties = parameters.get("properties") or {}
    if set(parameters.get("required") or ()) - set(arguments):
        return False
    if set(arguments) - set(properties):
        return False
    for name, value in arguments.items():
        spec = properties[name]
        kind = spec.get("type")
        if kind == "string":
            if not isinstance(value, str) or len(value) > spec.get("maxLength", 10_000):
                return False
        elif kind == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                return False
            if value < spec.get("minimum", value) or value > spec.get("maximum", value):
                return False
        else:
            return False
    return True


def _clip(text: str, limit: int) -> str:
    """`text` in at most `limit` characters, with an ellipsis when cut."""
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def execute(name: Any, arguments: Any = None, *, limit: int = EVIDENCE_LIMIT) -> str | None:
    """Run one tool and return its answer, or None when nothing ran.

    None is the refusal: an unknown name, a body that is not an object, a
    property the schema does not have. A handler that fails while reading says
    so in one line — the route answers from this string, and a traceback is
    neither an answer nor evidence.
    """
    tool = REGISTRY.get(name) if isinstance(name, str) else None
    if tool is None:
        return None
    args = _arguments(arguments)
    if args is None or not _conforms(args, tool.parameters):
        return None
    try:
        text = str(tool.handler(args))
    except Exception:
        logger.warning("scaledown tool %s could not read the records", tool.name, exc_info=True)
        return f"{tool.name}: the records could not be read"
    return _clip(text, max(1, int(limit)))


__all__ = [
    "EVIDENCE_LIMIT",
    "MAX_EVIDENCE",
    "MIN_EVIDENCE",
    "REGISTRY",
    "TOOLS",
    "Tool",
    "definitions",
    "execute",
]
