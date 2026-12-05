"""Dynamic public-market universe for the quant plane.

Hyperliquid publishes every native and HIP-3 instrument with live mark, volume
and open interest. The desk starts from a fixed core and extends it with the
most liquid instruments; an unavailable venue leaves the core untouched.
"""

from __future__ import annotations

import os
from typing import Any

from app import market
from quant import providers

CORE = [s.strip() for s in os.getenv(
    "QUANT_CORE", "BTC-USD,ETH-USD,SOL-USD,xyz:GOLD,xyz:NVDA,xyz:SP500"
).split(",") if s.strip()]
TOP = max(6, int(os.getenv("QUANT_TOP", "40")))
MIN_VOLUME = float(os.getenv("QUANT_MIN_VOLUME", "1000000"))


def _num(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def discover() -> list[dict[str, Any]]:
    """Native and xyz instruments ranked by 24h notional volume."""
    rows: dict[str, dict[str, Any]] = {}
    for coin, ctx in market._hyperliquid_contexts().items():
        symbol = providers.desk_symbol(coin)
        rows[symbol] = {
            "symbol": symbol, "venue": "hyperliquid", "asset_class": "crypto",
            "volume": _num(ctx.get("dayNtlVlm")), "open_interest": _num(ctx.get("openInterest")),
            "mark": _num(ctx.get("markPx")),
        }
    for coin, ctx in providers._hip3_contexts().items():
        rows[coin] = {
            "symbol": coin, "venue": "hyperliquid", "asset_class": "perp",
            "volume": _num(ctx.get("dayNtlVlm")), "open_interest": _num(ctx.get("openInterest")),
            "mark": _num(ctx.get("markPx")),
        }
    ranked = sorted(rows.values(), key=lambda row: row["volume"], reverse=True)
    chosen = [row for row in ranked if row["volume"] >= MIN_VOLUME][:TOP]
    present = {row["symbol"] for row in chosen}
    for symbol in CORE:
        if symbol not in present:
            chosen.append(rows.get(symbol) or {
                "symbol": symbol, "venue": "hyperliquid", "asset_class": "crypto",
                "volume": 0.0, "open_interest": 0.0, "mark": 0.0,
            })
    return chosen
