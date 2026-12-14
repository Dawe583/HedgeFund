"""Sweep runner — phase-A screening over a declared candidate grid.

    uv run python -m trading.sweep --family F1 --phase A --jobs 8

What this is: the evaluation half of program-2026-11-26.md. Candidates come
from trading/candidates.py — declared grids, never runtime improvisation.
Every evaluation lands in the search ledger inside the worker that ran it;
a sweep interrupted mid-way leaves honest partial evidence, and re-running
appends new rows rather than resuming — the ledger counts evaluations, not
intentions.

Parallelism is over (candidate, symbol) cells in a process pool: backtests
are CPU-bound and the kernel import is heavy, so each worker imports once
and evaluates its share serially. SQLite serializes the ledger writes; WAL
mode makes that cheap.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

import pandas as pd


def _summarize_eval_row(row: dict) -> dict:
    """Compact one ledger row for sweep output without hiding why it could not run."""
    summary = {k: row.get(k) for k in ("id", "candidate", "symbol", "verdict", "trades_n", "permutation_p", "sharpe", "elapsed_s")}
    reasons_json = row.get("reasons_json")
    if reasons_json:
        try:
            summary["reasons"] = json.loads(reasons_json)
        except (TypeError, json.JSONDecodeError):
            summary["reasons"] = [str(reasons_json)]
    return summary


def _sweep_success(results: list[dict]) -> bool:
    """A sweep succeeds only when it measured at least one cell without a harness error."""
    errors = sum(1 for r in results if r.get("verdict") == "error")
    measured = sum(1 for r in results if r.get("verdict") not in (None, "error", "untestable"))
    return errors == 0 and measured > 0


def evaluate_cell(payload: dict) -> dict:
    """Worker: one candidate on one symbol in one phase. Owns its ledger
    connection because sqlite connections do not cross processes. The
    candidate arrives as plain data — lambdas and closures do not pickle —
    and is reconstructed here from the registry."""
    from trading.backtest.engine import BTConfig
    from trading.bots.trend_bot import TrendMomentum
    from trading.bots.breakout_bot import BreakoutVol
    from trading.bots.continuation_bot import Continuation1h
    from trading.bots.hft_bot import HFTMomentum
    from trading.bots.meanrev_bot import MeanRev
    from trading.bots.scalp_bot import ScalpTrend
    from trading.bots.meanrev_regime_bot import MeanRevRegime
    from trading.bots.funding_carry_bot import FundingCarry
    from trading.bots.xs_basket_bot import XSBasket
    from trading.bots.regime_continuation_bot import RegimeContinuation
    from trading.bots.ml_forecast_bot import MLForecast
    from trading.bots.alpha_signal_bot import AlphaSignal
    from trading.bots.alpha_basket_bot import AlphaBasket
    from trading.bots.ml_rolling_bot import MLRolling
    from trading.bots.model_decision_bot import ModelDecision
    from trading.bots.rust_quant_bot import RustQuantEnsemble
    from trading.search import Candidate, evaluate_candidate, in_sample, load_frame, open_ledger, out_of_sample, rails_off_config

    makers = {
        "trendmom": lambda p: TrendMomentum(**p),
        "meanrevregime": lambda p: MeanRevRegime(**p),
    "fundingcarry": lambda p: FundingCarry(**p),
    "xsbasket": lambda p: XSBasket(**p),
    "regimecont": lambda p: RegimeContinuation(**p),
        "mlforecast": None,  # resolved below: the artifact is symbol-bound
        "continuation1h": lambda p: Continuation1h(**p),
        "scalp": lambda p: ScalpTrend(**p),
        "hft": lambda p: HFTMomentum(**p),
        "breakout": lambda p: BreakoutVol(**p),
        "meanrev": lambda p: MeanRev(**p),
        # P family: wraps an inner crypto engine with the causal F12 gate.
        "modeldecision": lambda p: ModelDecision(**p),
        "rustquant": lambda p: RustQuantEnsemble(**p),
        # never instantiated — carrybook candidates evaluate through
        # trading.carry's pair runner before any kernel path is touched;
        # the entry exists so maker resolution does not abort the cell.
        "carrybook": lambda p: None,
        "selectivecarry": lambda p: None,
        "statarb": lambda p: None,
        "basisbook": lambda p: None,
    }
    if payload["bot_key"] == "mlrolling":

        def make(p):
            bot = MLRolling(entry_z=1.0, exit_z=0.5)
            bot.roll_window = p["window"]
            bot.roll_cadence = p["cadence"]
            bot.roll_research_db = payload["research_db"]
            bot.timeframe = payload["timeframe"]
            return bot
    elif payload["bot_key"] == "alphabasket":
        import importlib as _il2

        alpha_id = payload["params"]["alpha"]
        zoo, num = alpha_id.split("_")
        compute_fn = _il2.import_module(f"trading.factors.zoo.{zoo}.alpha_{num}").compute

        def make(p, _c=compute_fn):
            return AlphaBasket(
                alpha_compute=_c,
                alpha_symbols=list(payload.get("basket") or [payload["symbol"]]),
                alpha_research_db=payload["research_db"],
                tail=p["tail"],
                rebalance=p["rebalance"],
                invert=p["invert"],
            )
    elif payload["bot_key"] == "alphasig":
        import importlib as _il

        alpha_id = payload["params"]["alpha"]
        zoo, num = alpha_id.split("_")
        compute_fn = _il.import_module(f"trading.factors.zoo.{zoo}.alpha_{num}").compute
        from trading.candidates import F10_UNIVERSE

        def make(p, _c=compute_fn):
            bot = AlphaSignal(entry_z=p["entry_z"], exit_z=p["exit_z"], invert=p["invert"])
            bot.alpha_compute = _c
            bot.alpha_symbols = list(F10_UNIVERSE)
            bot.alpha_research_db = payload["research_db"]
            bot.timeframe = payload["timeframe"]
            return bot
    elif payload["bot_key"] == "mlforecast":
        from trading.ml_forecast import artifact_for

        art = artifact_for(payload["symbol"], payload["timeframe"], payload["research_db"])

        def make(p, _art=art):
            return MLForecast(_art, **p)
    else:
        make = makers.get(payload["bot_key"])
        if make is None:
            raise SystemExit(f"no maker registered for bot_key {payload['bot_key']!r}")
    candidate = Candidate(
        family=payload["family"],
        name=payload["candidate"],
        bot_key=payload["bot_key"],
        params=payload["params"],
        make=make,
        symbols=list(payload.get("basket") or [payload["symbol"]]),
        timeframe=payload["timeframe"],
        venue=payload.get("venue"),
    )
    conn = open_ledger(payload["ledger_path"])
    try:
        cfg = rails_off_config() if payload["phase"] == "A" else BTConfig()
        try:
            if payload["bot_key"] == "carrybook":
                # L-family (amendment 2026-11-28, third): the delta-neutral
                # carry book measures through its own evaluator — the kernel
                # is single-instrument and the book is a two-venue pair.
                from trading.carry import evaluate_carry_candidate

                row = evaluate_carry_candidate(
                    conn,
                    candidate,
                    phase=payload["phase"],
                    research_db=payload["research_db"],
                    seed=payload["seed"],
                    symbol=payload["symbol"],
                )
                return _summarize_eval_row(row)
            if payload["bot_key"] == "selectivecarry":
                # M-family (amendment 2026-12-02): excess over cash on committed capital.
                from trading.selective_carry import evaluate_selective_candidate

                row = evaluate_selective_candidate(
                    conn,
                    candidate,
                    phase=payload["phase"],
                    research_db=payload["research_db"],
                    seed=payload["seed"],
                    symbol=payload["symbol"],
                )
                return _summarize_eval_row(row)
            if payload["bot_key"] == "statarb":
                # N-family (amendment 2026-12-02, second): cointegration
                # stat-arb on perp pairs, excess over cash on committed capital.
                from trading.stat_arb import evaluate_pairs_candidate

                row = evaluate_pairs_candidate(
                    conn,
                    candidate,
                    phase=payload["phase"],
                    research_db=payload["research_db"],
                    seed=payload["seed"],
                    symbol=payload["symbol"],
                )
                return _summarize_eval_row(row)
            if payload["bot_key"] == "basisbook":
                # O-family (amendment 2026-12-02, third): dated-futures
                # cash-and-carry basis, excess over cash on committed capital.
                from trading.basis import evaluate_basis_candidate

                row = evaluate_basis_candidate(
                    conn,
                    candidate,
                    phase=payload["phase"],
                    research_db=payload["research_db"],
                    seed=payload["seed"],
                    symbol=payload["symbol"],
                )
                return _summarize_eval_row(row)
            if payload.get("basket"):
                from trading.basket import evaluate_basket

                row = evaluate_basket(
                    conn,
                    candidate,
                    symbols=payload["basket"],
                    phase=payload["phase"],
                    research_db=payload["research_db"],
                    seed=payload["seed"],
                    cfg=cfg,
                )
                return _summarize_eval_row(row)
            df = load_frame(payload["research_db"], payload["symbol"], payload["timeframe"], venue=payload.get("venue"))
            # warm-up rule: the full frame goes in, the phase slice happens
            # inside evaluate_candidate AFTER injection — injected causal
            # columns reach back across the boundary, backtest does not
            window = df
            # causal-warm-up honesty (2026-11-27): injected columns (rolling
            # ML predictions, alpha values) legitimately reach back before the
            # window start — a model trained on in-sample history scoring the
            # first out-of-sample bar is causal use, identical in shape to the
            # kernel's own ATR warm-up. Injection therefore runs on the FULL
            # frame inside evaluate_candidate and the frame is sliced after;
            # the artifact cache keys on frame content, so phase B reuses the
            # phase A precompute instead of paying it twice.
            row = evaluate_candidate(
                conn,
                candidate,
                phase=payload["phase"],
                df=window,
                research_db=payload["research_db"],
                seed=payload["seed"],
                cfg=cfg,
                symbol=payload["symbol"],
            )
        except BaseException as exc:
            # SystemExit included — load_frame uses it for missing data, and
            # a missing-data evaluation is an evaluation that failed: the
            # count of everything tried is the ledger's whole point, and an
            # error that lands nowhere is exactly the invisible selection
            # the program forbids. KeyboardInterrupt passes through below.
            if isinstance(exc, KeyboardInterrupt):
                raise
            # a crashed evaluation is still an evaluation — the count of
            # everything tried is the ledger's whole point, and an error
            # that lands nowhere is exactly the invisible selection the
            # program forbids. The row carries no statistics because none
            # honestly exist.
            import json as _json
            import time as _time

            import pandas as _pd

            from trading.search import ledger_append

            err_row = {
                "ts": _pd.Timestamp.now(tz="UTC").isoformat(),
                "family": candidate.family,
                "candidate": candidate.name,
                "symbol": "+".join(sorted(payload["basket"])) if payload.get("basket") else payload["symbol"],
                "timeframe": candidate.timeframe,
                "params_json": _json.dumps(candidate.params, sort_keys=True),
                "phase": payload["phase"],
                "verdict": "error",
                "seed": payload["seed"],
                "rails": "off" if payload["phase"] == "A" else "on",
                "reasons_json": _json.dumps([f"error: {type(exc).__name__}: {exc}"][:1]),
            }
            row_id = ledger_append(conn, err_row)
            return {"id": row_id, "candidate": candidate.name, "symbol": err_row["symbol"],
                    "verdict": "error", "error": str(exc)}
        summary = _summarize_eval_row(row)
        if payload.get("spa"):
            core = row["core"]
            summary["_spa"] = {
                "equity": core["result"].equity,
                "execution": core["validation_payload"]["execution"],
                "venue": row["venue"],
                "config": asdict(cfg),
            }
        return summary
    finally:
        conn.close()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="trading.sweep")
    p.add_argument("--family", required=True, help="candidate family key (F1)")
    p.add_argument("--phase", required=True, choices=["A", "B"])
    p.add_argument("--candidates", default=None, help="comma-separated candidate names — default the whole grid")
    p.add_argument("--symbols", default=None, help="override the candidates' symbol lists, comma-separated")
    p.add_argument("--basket", default=None, help="comma-separated basket symbols — evaluates composites, not per-symbol cells")
    p.add_argument("--jobs", type=int, default=4)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--db", default="sqlite:////Users/dawe/Developer/HedgeFund/backend/data/research.db")
    p.add_argument("--venue", default=None, help="tape to measure, e.g. binance-usdm — default: the candidate's declared venue, else store preference (perp truth first)")
    p.add_argument("--snapshot-out", help="ledger snapshot path (default: next to the research database)")
    p.add_argument("--spa-out", type=Path, help="write a phase-A ARCH strategy comparison to a new JSON file")
    p.add_argument("--spa-benchmark", help="benchmark for --spa-out: cash (zero return) or a candidate name")
    p.add_argument("--spa-block-size", type=int, help="expected stationary bootstrap block length in signal bars")
    args = p.parse_args(argv)

    if any(arg is not None for arg in (args.spa_out, args.spa_benchmark, args.spa_block_size)):
        if not args.spa_out or not args.spa_benchmark or args.spa_block_size is None:
            p.error("--spa-out, --spa-benchmark and --spa-block-size are required together")
        if args.phase != "A" or args.candidates is not None or args.basket or not args.venue:
            p.error("SPA requires phase A, an explicit --venue, and a full non-basket candidate grid")
        if args.spa_block_size < 2 or args.seed < 0:
            p.error("SPA needs --spa-block-size of at least 2 and a nonnegative --seed")
        if args.spa_out.exists():
            p.error("--spa-out must be a new file")

    from trading.candidates import GRIDS

    grid_fn = GRIDS.get(args.family)
    if grid_fn is None:
        raise SystemExit(f"unknown family {args.family!r}; declared families: {sorted(GRIDS)}")

    candidates = grid_fn()
    if args.spa_out and any(c.bot_key in {"alphabasket", "basisbook", "carrybook", "selectivecarry", "statarb", "xsbasket"} for c in candidates):
        p.error("SPA currently supports only single-instrument kernel strategies")  # noqa: E501
    if args.candidates:
        wanted = set(args.candidates.split(","))
        candidates = [c for c in candidates if c.name in wanted]
        missing = wanted - {c.name for c in candidates}
        if missing:
            raise SystemExit(f"unknown candidates: {sorted(missing)}")
    if args.symbols:
        override = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
        if args.spa_out and any(not set(override).issubset(c.symbols) for c in candidates):
            p.error("SPA needs a symbol declared by every candidate in the grid")
        for c in candidates:
            c.symbols = override
    if not candidates:
        raise SystemExit("no candidates selected")

    # the ledger lives in the research db file — same file the candles are
    # read from, deliberate: the search's diary is a research artifact, and
    # one file means one backup carries both
    ledger_path = args.db.split("///")[-1] if "///" in args.db else args.db.removeprefix("sqlite:///")
    if args.spa_out:
        snapshot_path = Path(args.snapshot_out) if args.snapshot_out else Path(ledger_path).with_name("ledger_snapshot.json")
        if args.spa_out.resolve() == snapshot_path.resolve():
            p.error("--spa-out must be separate from the ledger snapshot path")

    basket_syms = None
    if args.basket:
        basket_syms = sorted(s.strip().upper() for s in args.basket.split(",") if s.strip())
        if len(basket_syms) < 2:
            raise SystemExit("a basket of one symbol is a per-symbol evaluation — drop --basket")

    if args.family == "K" and (
        args.symbols or basket_syms != sorted(candidates[0].symbols)
        or args.venue not in (None, candidates[0].venue)
    ):
        p.error("K requires --basket BTCUSDT,ETHUSDT,SOLUSDT on binance-usdm")

    cells = []
    for cand in candidates:
        if basket_syms:
            cells.append({
                "family": cand.family,
                "candidate": cand.name,
                "bot_key": cand.bot_key,
                "params": cand.params,
                "basket": basket_syms,
                "timeframe": cand.timeframe,
                "phase": args.phase,
                "seed": args.seed,
                "research_db": args.db,
                "ledger_path": ledger_path,
                "venue": args.venue or cand.venue,
            })
            continue
        for symbol in cand.symbols:
            cells.append({
                "family": cand.family,
                "candidate": cand.name,
                "bot_key": cand.bot_key,
                "params": cand.params,
                "symbol": symbol,
                "timeframe": cand.timeframe,
                "phase": args.phase,
                "seed": args.seed,
                "research_db": args.db,
                "ledger_path": ledger_path,
                "venue": args.venue or cand.venue,
            })

    if args.spa_out:
        if len(cells) != len(candidates) or len({(c["symbol"], c["timeframe"]) for c in cells}) != 1:
            p.error("SPA needs a single symbol and timeframe (use --symbols SYMBOL)")
        if any(c.venue not in (None, args.venue) for c in candidates):
            p.error("SPA needs a venue compatible with every declared candidate")
        names = {c.name for c in candidates}
        if len(names) != len(candidates) or "cash" in names:
            p.error("SPA requires unique candidate names other than the reserved 'cash'")
        if args.spa_benchmark != "cash" and args.spa_benchmark not in names:
            p.error("SPA benchmark must be cash or a declared candidate in this grid")
        if len(names - {args.spa_benchmark}) < 2:
            p.error("SPA needs at least two alternative candidates")
        for cell in cells:
            cell["spa"] = True

    print(json.dumps({"event": "sweep_start", "cells": len(cells), "candidates": len(candidates),
                      "phase": args.phase, "jobs": args.jobs}), flush=True)

    results = []

    def record_result(row: dict) -> None:
        results.append(row)
        print(json.dumps({"event": "cell", **{k: v for k, v in row.items() if k != "_spa"}}, default=str), flush=True)

    if args.jobs <= 1:
        for cell in cells:
            record_result(evaluate_cell(cell))
    else:
        from concurrent.futures import ProcessPoolExecutor, as_completed

        with ProcessPoolExecutor(max_workers=args.jobs) as pool:
            futures = {pool.submit(evaluate_cell, cell): cell for cell in cells}
            for fut in as_completed(futures):
                try:
                    row = fut.result()
                except Exception as exc:
                    cell = futures[fut]
                    row = {"candidate": cell["candidate"],
                           "symbol": cell.get("symbol") or "+".join(cell.get("basket") or []),
                           "verdict": "error", "error": str(exc)}
                record_result(row)

    validated = sum(1 for r in results if r.get("verdict") == "validated")
    errors = sum(1 for r in results if r.get("verdict") == "error")
    untestable = sum(1 for r in results if r.get("verdict") == "untestable")
    measured = sum(1 for r in results if r.get("verdict") not in (None, "error", "untestable"))
    print(json.dumps({"event": "sweep_done", "cells": len(results), "validated": validated,
                      "errors": errors, "untestable": untestable, "measured": measured,
                      "phase": args.phase}), flush=True)
    # public evidence snapshot (research portal, 2026-11-27): every sweep
    # refreshes the committed ledger export so the portal never goes stale.
    # Append-only evidence, published in full — that is the program's brand.
    try:
        from trading.search import export_ledger_snapshot

        export_ledger_snapshot(ledger_path, out_path=args.snapshot_out)
    except Exception:
        pass  # the sweep's own output is primary; the snapshot is a mirror
    if args.spa_out:
        from trading.spa_bench import strategy_comparison

        try:
            report = strategy_comparison(
                results, family=args.family, timeframe=cells[0]["timeframe"], venue=args.venue,
                benchmark=args.spa_benchmark, block_size=args.spa_block_size, seed=args.seed,
            )
            encoded = json.dumps(report, indent=2, allow_nan=False)
            with args.spa_out.open("x") as output:
                output.write(encoded + "\n")
        except (ValueError, OSError) as exc:
            print(json.dumps({"event": "spa_error", "error": str(exc)}), flush=True)
            return 1
        print(json.dumps({"event": "spa_report", "path": str(args.spa_out)}), flush=True)
    return 0 if _sweep_success(results) else 1


if __name__ == "__main__":
    sys.exit(main())
