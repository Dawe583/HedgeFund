"""Research ledger endpoints — the append-only evidence stream, in-app.

The ledger (data/research.db: search_ledger) is the program's diary:
every sweep row, verdicts included, plus the power label and the tape
venue since 2026-11-27. The evidence room renders it publicly; these
endpoints show both the recorded verdict and whether it was voided,
without changing the underlying ledger.

The db file is SQLite in WAL mode and opened read-only here — the sweep
can write while the API reads, and an absent file is an empty ledger,
not an error (a fresh checkout has no research yet).
"""

from __future__ import annotations

import json
import math
import sqlite3
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import create_engine, select
from sqlalchemy.engine.url import make_url
from sqlalchemy.pool import NullPool

router = APIRouter(prefix="/api/ledger", tags=["ledger"])

_BACKEND_DIR = Path(__file__).resolve().parents[2]
DEFAULT_LEDGER = _BACKEND_DIR / "data" / "research.db"


def _connect_readonly(db_path: Path | None = None) -> sqlite3.Connection | None:
    path = db_path or DEFAULT_LEDGER
    if not path.exists():
        return None
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _trading_db_url() -> str:
    from trading.config import get_settings

    return get_settings().database_url


def _fetch_backtest_run(run_id: int) -> dict[str, Any] | None:
    """Read one BacktestRun by primary key without creating or mutating any DB."""
    url = _trading_db_url()
    parsed = make_url(url)
    if parsed.drivername.startswith("sqlite"):
        if not parsed.database or parsed.database == ":memory:":
            return None
        db_path = Path(parsed.database)
        if not db_path.exists():
            return None
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_schema WHERE name = 'backtest_runs' AND type = 'table'"
            ).fetchone()
            if has_table is None:
                return None
            cols = {r[1] for r in conn.execute("PRAGMA table_info(backtest_runs)")}
            wanted = ("id", "bot", "symbol", "timeframe", "equity_curve_json", "engine_version")
            select_cols = ", ".join(c if c in cols else f"NULL AS {c}" for c in wanted)
            row = conn.execute(
                f"SELECT {select_cols} FROM backtest_runs WHERE id = ?",
                (run_id,),
            ).fetchone()
            return dict(row) if row is not None else None
        except sqlite3.OperationalError:
            return None
        finally:
            conn.close()

    from trading.models import BacktestRun

    engine = create_engine(url, poolclass=NullPool)
    try:
        with engine.connect() as conn:
            row = conn.execute(
                select(
                    BacktestRun.id,
                    BacktestRun.bot,
                    BacktestRun.symbol,
                    BacktestRun.timeframe,
                    BacktestRun.equity_curve_json,
                    BacktestRun.engine_version,
                ).where(BacktestRun.id == run_id)
            ).mappings().first()
            return dict(row) if row is not None else None
    except Exception:  # noqa: BLE001 - absent table/DB degrades to unmatched
        return None
    finally:
        engine.dispose()


def _parse_equity_curve(raw: str | None) -> list[dict[str, Any]] | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(parsed, list) or len(parsed) == 0:
        return None
    out: list[dict[str, Any]] = []
    for pt in parsed:
        if not isinstance(pt, dict):
            return None
        t = pt.get("t")
        eq = pt.get("equity")
        if not isinstance(t, str) or not t:
            return None
        if isinstance(eq, bool) or not isinstance(eq, (int, float)) or not math.isfinite(float(eq)):
            return None
        out.append({"t": t, "equity": float(eq)})
    return out


def _rows(conn: sqlite3.Connection, q: str, args: tuple = ()) -> list[dict]:
    return [dict(r) for r in conn.execute(q, args).fetchall()]


def _ledger_columns(conn: sqlite3.Connection) -> set[str]:
    return {r[1] for r in conn.execute("PRAGMA table_info(search_ledger)")}


def _effective_verdict(columns: set[str]) -> str:
    model = (
        "CASE WHEN json_valid(params_json) THEN json_extract(params_json, '$.settlement_model') END"
        if "params_json" in columns else "NULL"
    )
    return f"""CASE WHEN family = 'L-carry' AND verdict != 'error'
        AND COALESCE(({model}), '') IN ('', 'scheduled-8h-v1', 'scheduled-8h-open-fills-v2')
        THEN 'void' ELSE verdict END"""


@router.get("/verdicts")
def ledger_verdicts(
    family: str | None = Query(default=None),
    limit: int = Query(default=100, le=500),
) -> dict:
    """Newest-first sweep rows — one row per measured cell with verdict,
    sharpe, trades, power label and venue. The app's answer to 'what has
    the program tried lately'."""
    conn = _connect_readonly()
    if conn is None:
        return {"rows": [], "note": "no ledger yet — nothing has been measured"}
    try:
        # The ledger is deliberately outside Alembic and older files do not
        # carry every measured column. Ask SQLite for what this file actually
        # has and project absent additions as NULL: unknown stays unknown on
        # the wire instead of making the whole evidence stream look empty.
        available = _ledger_columns(conn)
        wanted = [
            "id", "ts", "family", "candidate", "symbol", "timeframe",
            "params_json", "phase", "trades_n", "min_trades",
            "sharpe", "sharpe_ci_lo", "sharpe_ci_hi", "permutation_p",
            "power_label", "min_detectable_sharpe", "venue", "seed", "elapsed_s",
            "run_id",
        ]
        cols = ", ".join(
            name if name in available else f"NULL AS {name}" for name in wanted
        )
        cols += f", verdict AS recorded_verdict, {_effective_verdict(available)} AS verdict"
        if family:
            rows = _rows(conn, f"SELECT {cols} FROM search_ledger WHERE family = ? ORDER BY id DESC LIMIT ?", (family, limit))
        else:
            rows = _rows(conn, f"SELECT {cols} FROM search_ledger ORDER BY id DESC LIMIT ?", (limit,))
        return {"rows": rows}
    except sqlite3.OperationalError as exc:
        # schema drift (old ledger without the new columns) is reported, not hidden
        return {"rows": [], "note": f"ledger schema mismatch: {exc}"}
    finally:
        conn.close()


@router.get("/summary")
def ledger_summary() -> dict:
    """Counts by family/phase/effective verdict; void rows are not survivors."""
    conn = _connect_readonly()
    if conn is None:
        return {"rows": [], "note": "no ledger yet"}
    try:
        verdict = _effective_verdict(_ledger_columns(conn))
        rows = _rows(
            conn,
            f"SELECT family, phase, {verdict} AS verdict, COUNT(*) AS n FROM search_ledger "
            f"GROUP BY family, phase, {verdict}",
        )
        return {"rows": rows}
    except sqlite3.OperationalError as exc:
        return {"rows": [], "note": f"ledger schema mismatch: {exc}"}
    finally:
        conn.close()


@router.get("/budgets")
def ledger_budgets() -> dict:
    """Declared research budgets against all non-error phase-A attempts."""
    from trading.candidates import FAMILY_BUDGETS
    from trading.search import ledger_phase_a_spend

    conn = _connect_readonly()
    try:
        has_ledger = conn is not None and conn.execute(
            "SELECT 1 FROM sqlite_schema WHERE name = 'search_ledger' AND type = 'table'"
        ).fetchone() is not None
        spent = ledger_phase_a_spend(conn) if has_ledger else {}
    except sqlite3.OperationalError as exc:
        return {"rows": [], "note": f"ledger schema mismatch: {exc}"}
    finally:
        if conn is not None:
            conn.close()
    rows = [
        {"family": family, "declared": FAMILY_BUDGETS.get(family), "spent": spent.get(family, 0)}
        for family in sorted(FAMILY_BUDGETS.keys() | spent.keys())
    ]
    return {"rows": rows} if has_ledger else {"rows": rows, "note": "no ledger yet"}


@router.get("/verdicts/{row_id}/curve")
def ledger_verdict_curve(row_id: int) -> dict[str, Any]:
    """Verified equity curve drill-down for one ledger row.

    Only returns a curve when the ledger row carries an explicit `run_id`
    matching a persisted `backtest_runs` row with matching symbol/timeframe
    and a valid `equity_curve_json`. Never infers or fabricates a curve from
    summary statistics.
    """
    conn = _connect_readonly()
    if conn is None:
        raise HTTPException(status_code=404, detail="no ledger yet")
    try:
        available = _ledger_columns(conn)
        if "id" not in available:
            raise HTTPException(status_code=404, detail="ledger schema mismatch: missing id column")
        select_cols = ", ".join(
            col if col in available else f"NULL AS {col}"
            for col in ("id", "symbol", "timeframe", "run_id")
        )
        row = conn.execute(
            f"SELECT {select_cols} FROM search_ledger WHERE id = ?",
            (row_id,),
        ).fetchone()
    except sqlite3.OperationalError as exc:
        raise HTTPException(status_code=404, detail=f"ledger schema mismatch: {exc}") from exc
    finally:
        conn.close()

    if row is None:
        raise HTTPException(status_code=404, detail=f"ledger row {row_id} not found")

    raw_run_id = row["run_id"]
    if raw_run_id is None:
        return {
            "row_id": row_id,
            "run_id": None,
            "status": "no_curve",
            "equity_curve": None,
            "note": "no curve recorded",
        }

    try:
        run_id = int(raw_run_id)
    except (TypeError, ValueError):
        return {
            "row_id": row_id,
            "run_id": None,
            "status": "unmatched_run",
            "equity_curve": None,
            "note": "no curve recorded — invalid run identifier",
        }

    run = _fetch_backtest_run(run_id)
    if run is None:
        return {
            "row_id": row_id,
            "run_id": run_id,
            "status": "unmatched_run",
            "equity_curve": None,
            "note": f"no curve recorded — backtest run #{run_id} not found",
        }

    ledger_symbol = (row["symbol"] or "").upper()
    run_symbol = (run.get("symbol") or "").upper()
    ledger_tf = str(row["timeframe"] or "")
    run_tf = str(run.get("timeframe") or "")
    if (ledger_symbol and run_symbol and ledger_symbol != run_symbol) or (
        ledger_tf and run_tf and ledger_tf != run_tf
    ):
        return {
            "row_id": row_id,
            "run_id": run_id,
            "status": "unmatched_run",
            "equity_curve": None,
            "note": f"no curve recorded — backtest run #{run_id} does not match {ledger_symbol} {ledger_tf}".strip(),
        }

    curve = _parse_equity_curve(run.get("equity_curve_json"))
    if curve is None:
        return {
            "row_id": row_id,
            "run_id": run_id,
            "status": "no_curve",
            "equity_curve": None,
            "note": f"no curve recorded — backtest run #{run_id} has no saved curve",
            "bot": run.get("bot"),
            "symbol": run.get("symbol"),
            "timeframe": run.get("timeframe"),
            "engine_version": run.get("engine_version"),
        }

    return {
        "row_id": row_id,
        "run_id": run_id,
        "status": "ok",
        "equity_curve": curve,
        "note": None,
        "bot": run.get("bot"),
        "symbol": run.get("symbol"),
        "timeframe": run.get("timeframe"),
        "engine_version": run.get("engine_version"),
    }
