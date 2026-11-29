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

import sqlite3
from pathlib import Path

from fastapi import APIRouter, Query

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
