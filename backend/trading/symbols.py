"""Canonical market symbols across venues.

HIP-3 symbols are case-sensitive in the dex prefix (`xyz:GOLD`, not
`XYZ:GOLD`); ordinary crypto tickers remain uppercase.
"""


def canonical_symbol(symbol: str) -> str:
    if ":" in symbol:
        dex, market = symbol.split(":", 1)
        return f"{dex.lower()}:{market.upper()}"
    return symbol.upper()
