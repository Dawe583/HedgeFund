"""Operate the carry paper book on public market data; paper only, no keys.

The perp leg is Binance USD-M by default; `init --perp-venue hyperliquid` puts
it on Hyperliquid for hosts where USD-M returns HTTP 451.

    uv run python -m scripts.carry_paper_tick init --symbol BTCUSDT --quantity 0.01 \
        --risk-profile crypto_high_risk --perp-leverage 2 --cash-hurdle-apr 0.04
    uv run python -m scripts.carry_paper_tick tick --enter   # first tick opens the pair
    uv run python -m scripts.carry_paper_tick tick           # cron: settle due funding, mark
    uv run python -m scripts.carry_paper_tick close          # explicit exit of both legs

The book lives at `<data_dir>/carry-paper/book.db` unless `--path` is given.
"""

import argparse
from datetime import timedelta
from decimal import Decimal
import json
from pathlib import Path

from trading.desk import carry_runner
from trading.desk.carry_paper import CarryCapitalConfig, PaperCarryBook, carry_paper_db_path, read_snapshot


def main(argv: list[str] | None = None) -> dict:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--path", type=Path, default=None)
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init")
    init.add_argument("--symbol", default="BTCUSDT")
    init.add_argument("--quantity", type=Decimal, required=True)
    init.add_argument("--spot-fee-bps", type=Decimal, default=Decimal("10"))
    init.add_argument("--perp-fee-bps", type=Decimal, default=Decimal("5"))
    init.add_argument("--max-quote-age-s", type=float, default=5.0)
    init.add_argument("--risk-profile", default=None)
    init.add_argument("--perp-leverage", type=Decimal, default=Decimal(1))
    init.add_argument("--maintenance-margin-rate", type=Decimal, default=Decimal("0.004"))
    init.add_argument("--cash-hurdle-apr", type=Decimal, default=Decimal(0))
    init.add_argument("--perp-venue", choices=tuple(carry_runner.VENUES), default="binance-usdm")
    tick = sub.add_parser("tick")
    tick.add_argument("--enter", action="store_true", help="open the pair if the book is flat")
    close = sub.add_parser("close")
    for command in (tick, close):
        command.add_argument("--require-perp-venue", choices=tuple(carry_runner.VENUES), default=None,
                             help="fail closed unless the resumed book uses this perp venue")
    args = parser.parse_args(argv)

    path = args.path or carry_paper_db_path()
    if args.command == "init":
        path.parent.mkdir(parents=True, exist_ok=True)
        PaperCarryBook.create(
            path, symbol=args.symbol, quantity=args.quantity, spot_fee_bps=args.spot_fee_bps,
            perp_fee_bps=args.perp_fee_bps, max_quote_age=timedelta(seconds=args.max_quote_age_s),
            capital=CarryCapitalConfig(args.risk_profile, args.perp_leverage,
                                       args.maintenance_margin_rate, args.cash_hurdle_apr),
            perp_venue=args.perp_venue,
        )
        result = {"action": "created"}
    else:
        book = PaperCarryBook.resume(path)
        if args.require_perp_venue and book.perp_venue != args.require_perp_venue:
            raise ValueError(
                f"carry book uses {book.perp_venue}, not required perp venue {args.require_perp_venue}; "
                "refusing to mix evidence venues"
            )
        venue = carry_runner.VENUES[book.perp_venue]()
        result = (carry_runner.tick(book, venue, enter=args.enter) if args.command == "tick"
                  else carry_runner.close(book, venue))
    out = result | {"path": str(path), "capital": read_snapshot(path)["capital"]}
    print(json.dumps(out, indent=2))
    return out


if __name__ == "__main__":
    main()
