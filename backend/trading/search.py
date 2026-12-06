"""The strategy search machinery — governed candidate evaluation.

Companion to docs/research/program-2026-11-26.md, which is binding: the
count of everything tried is first-class provenance, selection and
confirmation never share a bar, and a candidate that fails out-of-sample
is dead permanently. This module is the machinery those rules compile to.

What lives here:

1. The search ledger — one append-only sqlite table in the research db.
   Every candidate evaluated lands in it: family, parameters, phase,
   verdict, the four statistics, the data window. Failures are recorded
   with the same care as passes — the count is the evidence. Nothing is
   ever updated or deleted; a candidate re-run is a new row.

2. Phase A — in-sample screening. Candidates are evaluated on in-sample
   data with the full gate. Rails-off BTConfig: the kill-switch truncates
   losing strategies before 30 trades and the gate cannot tell a bad
   strategy from a censored sample — screening needs the uncensored
   evidence. Rails-on is phase B's job, because production truth includes
   the rails.

3. Phase B — out-of-sample confirmation, one shot, rails ON. Pass → the
   candidate is eligible for the normal validate+register path (which
   re-runs the whole thing through the CLI a human can read). Fail → dead.

The in/out split is fixed by the program document at 2025-11-01 and lives
here as a constant, not a flag: a split that moves with the results is not
a split.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from trading.symbols import canonical_symbol

log = logging.getLogger(__name__)

# The split fixed by docs/research/program-2026-11-26.md §2 before the first
# candidate ran. Never a CLI argument.
OOS_SPLIT = pd.Timestamp("2025-11-01", tz="UTC")

LEDGER_DDL = """
CREATE TABLE IF NOT EXISTS search_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    family TEXT NOT NULL,
    candidate TEXT NOT NULL,
    symbol TEXT NOT NULL,
    timeframe TEXT NOT NULL,
    params_json TEXT NOT NULL,
    phase TEXT NOT NULL,
    verdict TEXT NOT NULL,
    trades_n INTEGER,
    min_trades INTEGER,
    permutation_p REAL,
    sharpe_ci_lo REAL,
    sharpe_ci_hi REAL,
    wf_positive INTEGER,
    wf_total INTEGER,
    sharpe REAL,
    profit_factor REAL,
    max_dd_pct REAL,
    rails TEXT NOT NULL,
    data_start TEXT,
    data_end TEXT,
    data_rows INTEGER,
    seed INTEGER NOT NULL,
    reasons_json TEXT NOT NULL,
    elapsed_s REAL,
    legs_json TEXT,
    wf_windows_json TEXT,
    run_id INTEGER
)
"""


def open_ledger(db_path: str) -> sqlite3.Connection:
    """Append-only ledger over plain sqlite3 — it is a research artifact in
    the replaceable market-data store, deliberately outside the Alembic
    lineage of the application schema: verdicts are app data, the search's
    diary is not."""
    conn = sqlite3.connect(db_path)
    conn.execute(LEDGER_DDL)
    # additive migration for ledgers written before legs existed — sqlite
    # errors on duplicate-column ALTER, so the check is the catalog read
    cols = {r[1] for r in conn.execute("PRAGMA table_info(search_ledger)")}
    def _add_column(name: str, ddl: str) -> None:
        # parallel sweeps open the same ledger at once: another worker can
        # win the migration between the catalog read and the ALTER, so a
        # duplicate-column race is retried once rather than failing the cell
        if name in cols:
            return
        try:
            conn.execute(ddl)
        except sqlite3.OperationalError as exc:
            if "duplicate column" not in str(exc):
                raise

    if "legs_json" not in cols:
        _add_column("legs_json", "ALTER TABLE search_ledger ADD COLUMN legs_json TEXT")
    if "wf_windows_json" not in cols:
        # the walk-forward window series — edge decay is the program's
        # regime question (regime-architecture-2026-11-26) and a series
        # that is computed but never persisted cannot be mined afterwards
        _add_column("wf_windows_json", "ALTER TABLE search_ledger ADD COLUMN wf_windows_json TEXT")
    if "venue" not in cols:
        # which tape the cell measured (analysis F-3): rows written before
        # venue existed carry NULL — honestly unknown, never backfilled by
        # guess. New rows always name their tape.
        _add_column("venue", "ALTER TABLE search_ledger ADD COLUMN venue TEXT")
    if "power_label" not in cols:
        # the resolution label the verdict was entitled to claim (W1-2
        # repair): rows before it say nothing about power, which is honest —
        # nobody measured their blindness
        _add_column("power_label", "ALTER TABLE search_ledger ADD COLUMN power_label TEXT")
    if "min_detectable_sharpe" not in cols:
        _add_column("min_detectable_sharpe", "ALTER TABLE search_ledger ADD COLUMN min_detectable_sharpe REAL")
    if "min_trades" not in cols:
        # the trade-count gate threshold the verdict was measured under —
        # rows before this column carry NULL because the threshold is
        # provenance, never something to backfill by assuming a default
        _add_column("min_trades", "ALTER TABLE search_ledger ADD COLUMN min_trades INTEGER")
    if "sharpe_ci_hi" not in cols:
        # the upper bootstrap bound was measured but never persisted; rows
        # before this column cannot recover it and honestly carry NULL
        _add_column("sharpe_ci_hi", "ALTER TABLE search_ledger ADD COLUMN sharpe_ci_hi REAL")
    if "run_id" not in cols:
        # optional verified FK to backtest_runs.id — NULL when no BacktestRun
        # was persisted for this sweep cell (never guessed or backfilled)
        _add_column("run_id", "ALTER TABLE search_ledger ADD COLUMN run_id INTEGER")
    conn.commit()
    return conn


def ledger_append(conn: sqlite3.Connection, row: dict) -> int:
    cols = (
        "ts, family, candidate, symbol, timeframe, params_json, phase, verdict,"
        " trades_n, min_trades, permutation_p, sharpe_ci_lo, sharpe_ci_hi,"
        " wf_positive, wf_total, sharpe,"
        " profit_factor, max_dd_pct, rails, data_start, data_end, data_rows,"
        " seed, reasons_json, elapsed_s, legs_json, wf_windows_json, venue, power_label,"
        " min_detectable_sharpe, run_id"
    )
    placeholders = ", ".join("?" for _ in cols.split(","))
    cur = conn.execute(
        f"INSERT INTO search_ledger ({cols}) VALUES ({placeholders})",
        [row.get(c.strip()) for c in cols.split(",")],
    )
    conn.commit()
    return cur.lastrowid


def ledger_counts(conn: sqlite3.Connection, family: str | None = None) -> list[tuple]:
    """(family, phase, verdict, count) — the multiple-testing evidence."""
    q = "SELECT family, phase, verdict, COUNT(*) FROM search_ledger"
    args = []
    if family:
        q += " WHERE family = ?"
        args.append(family)
    q += " GROUP BY family, phase, verdict ORDER BY family, phase, verdict"
    return conn.execute(q, args).fetchall()


def rails_off_config():
    """BTConfig with layer-0 rails and exposure caps pushed out of reach —
    screening needs uncensored evidence. A kill-switch that truncates a
    losing strategy at 12 trades makes the gate confuse 'bad strategy' with
    'truncated sample'; in phase A we want the strategy's own truth. Fees,
    slippage and risk sizing stay production-real — cost honesty is not a
    rail, it is the measurement."""
    from trading.backtest.engine import BTConfig

    return BTConfig(
        leverage=1.0,
        max_symbol_exposure=1e9,
        max_gross_exposure=1e9,
        killswitch_dd_pct=99.9,
        daily_loss_pct=99.9,
        loss_streak_max=1_000_000,
    )

@dataclass
class Candidate:
    """One point in a family's parameter space — the unit the ledger counts."""

    family: str
    name: str
    bot_key: str
    params: dict
    make: object  # callable(params) -> strategy instance
    symbols: list[str] = field(default_factory=lambda: ["BTCUSDT"])
    timeframe: str = "4h"
    venue: str | None = None  # None = store preference (perp truth first); G/H families declare binance-usdm explicitly

    def instance(self):
        return self.make(self.params)


def _window(df: pd.DataFrame, start=None, end=None) -> pd.DataFrame:
    idx = df.index
    if idx.tz is None:
        idx = idx.tz_localize("UTC")
        df = df.copy()
        df.index = idx
    out = df
    if start is not None:
        out = out[out.index >= start]
    if end is not None:
        out = out[out.index < end]
    return out


def in_sample(df: pd.DataFrame) -> pd.DataFrame:
    return _window(df, end=OOS_SPLIT)


def out_of_sample(df: pd.DataFrame) -> pd.DataFrame:
    return _window(df, start=OOS_SPLIT)

def load_frame(research_db: str, symbol: str, timeframe: str, venue: str | None = None) -> pd.DataFrame:
    """The full feature frame for one symbol-timeframe — loaded once per
    caller, then sliced per phase. Windows lose warm-up history by slicing:
    the first lookback-worth of in-sample bars can never signal, which is
    the honest price of the split — recorded in every row's data_start.

    `venue` selects the tape explicitly; None resolves by the store's
    preference order (perp truth first) and the choice lands in attrs either
    way — pandas copy propagates attrs through build_features, so provenance
    reaches the ledger row without a second channel."""
    from trading.features import build_features
    from trading.models import make_engine, make_session_factory
    from trading.research import join_funding, load_candles_df
    from trading.quant_data import attach_quant_context
    from trading.storage import attach_orderflow

    engine = make_engine(research_db)
    sf = make_session_factory(engine)
    with sf() as session:
        raw = load_candles_df(session, canonical_symbol(symbol), timeframe, venue=venue)
        raw = attach_orderflow(raw, session, canonical_symbol(symbol), timeframe, venue=venue)
        raw = attach_quant_context(raw, session, canonical_symbol(symbol))
    engine.dispose()
    if raw.empty:
        raise SystemExit(f"no candles for {symbol} {timeframe} in {research_db} — run ingest first")
    # the funding join lives HERE, not only in validate_core: sweep cells
    # load through this frame, and a funding-carry family measured without
    # its settlement events is the F3 hole the venue work exists to close.
    raw = join_funding(raw, research_db, canonical_symbol(symbol), timeframe)
    out = build_features(raw)
    out.attrs.update(raw.attrs)
    return out



def ledger_phase_a_spend(conn: sqlite3.Connection, family: str | None = None) -> dict[str, int]:
    query = "SELECT family, COUNT(*) FROM search_ledger WHERE phase = 'A' AND verdict != 'error'"
    args = ()
    if family is not None:
        query += " AND family = ?"
        args = (family,)
    return dict(conn.execute(query + " GROUP BY family", args))


def evaluate_candidate(
    conn: sqlite3.Connection,
    candidate: Candidate,
    *,
    phase: str,
    df: pd.DataFrame,
    research_db: str,
    seed: int,
    cfg,
    symbol: str,
) -> dict:
    """One candidate, one phase, one symbol — validated through the same
    validate_core the CLI uses, then ledgered. The ledger write is not
    optional: an evaluation that does not land in the ledger is exactly the
    selection bias this machinery exists to prevent, so the write happens
    inside the same call, before the verdict is returned."""
    from trading.research import MIN_TRADES, validate_core

    if phase not in ("A", "B"):
        raise ValueError(f"phase must be A or B, got {phase!r}")

    started = time.monotonic()
    instance = candidate.instance()
    # cross-sectional injection hook (F10, 2026-11-26): same contract as the
    # basket path — the instance may reshape the frame causally before
    # validation. `df` here is the FULL frame (phase slicing happens inside
    # validate_core), so alpha warm-up reaches back through in-sample
    # history even in phase B — legitimate causal use, never lookahead:
    # alpha values at bar t depend only on bars <= t by the zoo's own
    # operator discipline.
    injector = getattr(instance, "inject_frame", None)
    if callable(injector):
        df = injector(df, symbol)
    # the worker passes the full frame so injected causal columns can warm
    # up across the boundary; the backtest itself never crosses it — slice
    # unconditionally, after injection if there was one
    df = in_sample(df) if phase == "A" else out_of_sample(df)
    core = validate_core(
        instance,
        candidate.bot_key,
        symbol,
        candidate.timeframe,
        research_db,
        seed=seed,
        cfg=cfg,
        df=df,
    )
    elapsed = round(time.monotonic() - started, 2)
    metrics = core["metrics"]
    verdict = core["verdict"]
    # budget enforcement (analysis F-6, now code): the family's declared
    # budget is counted against spent ledger rows — phase A cells only,
    # phase B confirmations are the protocol's own continuation, not new
    # spend. Overflow never blocks (the ledger is append-only and honest)
    # but it is always flagged, verbatim, in the row itself.
    from trading.candidates import FAMILY_BUDGETS

    budget_flag = None
    if phase == "A":
        budget = FAMILY_BUDGETS.get(candidate.family)
        if budget is not None:
            spent = ledger_phase_a_spend(conn, candidate.family).get(candidate.family, 0)
            if spent >= budget:
                budget_flag = (
                    f"budget_exceeded: family {candidate.family} budget {budget} phase-A cells, "
                    f"this is cell {spent + 1} — declared budgets are the program's multiple-testing accounting"
                )
    reasons = core["reasons"] + ([budget_flag] if budget_flag else [])
    row = {
        "ts": pd.Timestamp.now(tz="UTC").isoformat(),
        "family": candidate.family,
        "candidate": candidate.name,
        "symbol": canonical_symbol(symbol),
        "timeframe": candidate.timeframe,
        "params_json": json.dumps(candidate.params, sort_keys=True),
        "phase": phase,
        "verdict": verdict,
        "trades_n": core["n_trades"],
        # evaluate_candidate does not pass a threshold override, so this is
        # the exact default validate_core applied; persist it explicitly
        # because a future override must never rewrite this row's meaning.
        "min_trades": MIN_TRADES,
        "permutation_p": core["p_sharpe"],
        "sharpe_ci_lo": core["bs"].get("ci_lower"),
        "sharpe_ci_hi": core["bs"].get("ci_upper"),
        "wf_positive": core["wf_pos"],
        "wf_total": core["wf_total"],
        "sharpe": core["bs"].get("observed_sharpe"),
        "profit_factor": metrics.get("profit_factor"),
        "max_dd_pct": metrics.get("max_dd_pct"),
        "rails": "off" if phase == "A" else "on",
        # the frame the measurement actually consumed — validate_core owns
        # the certifiable-window clip, so the row must read ITS frame, not
        # the pre-clip slice. A row whose data window describes bars the
        # kernel never saw is provenance fiction.
        "data_start": str(core["df"].index[0]),
        "data_end": str(core["df"].index[-1]),
        "data_rows": len(core["df"]),
        "seed": seed,
        "reasons_json": json.dumps(reasons),
        "elapsed_s": elapsed,
        "wf_windows_json": json.dumps(
            core.get("validation_payload", {}).get("walk_forward", {}).get("windows", [])
        ),
        # which tape the cell measured — the payload carries the resolved
        # venue even when the candidate did not name one, so the ledger row
        # always says what was measured, never what was intended.
        "venue": core.get("validation_payload", {}).get("venue") or getattr(df, "attrs", {}).get("venue") or None,
    }
    apply_ledger_power(conn, row, core["bs"])
    row_id = ledger_append(conn, row)
    return {"id": row_id, **row, "core": core}


_POWER_PREFIX = "annualized bootstrap-v1 "


def apply_ledger_power(conn: sqlite3.Connection, row: dict, bootstrap: dict) -> None:
    """Annotate the new method without reinterpreting immutable older rows."""
    mds = bootstrap.get("min_detectable_sharpe")
    n_bars = bootstrap.get("return_observations", 0)
    row["min_detectable_sharpe"] = mds
    row["power_label"] = _POWER_PREFIX + (
        f"MDS {mds:.3f} @ {n_bars} returns" if mds is not None else "unavailable"
    )
    if row["phase"] != "B" or row["verdict"] == "untestable":
        return
    reference = conn.execute(
        "SELECT sharpe FROM search_ledger WHERE family = ? AND candidate = ? AND symbol = ?"
        " AND timeframe = ? AND venue IS ? AND params_json = ? AND phase = 'A'"
        " AND verdict = 'validated' AND power_label LIKE ? AND sharpe > 0 ORDER BY id DESC LIMIT 1",
        (*(row[k] for k in ("family", "candidate", "symbol", "timeframe", "venue", "params_json")),
         _POWER_PREFIX + "%"),
    ).fetchone()
    reason = None
    if reference is None:
        reason = "no compatible phase-A pass under the current model"
    elif mds is None:
        reason = "annualized Sharpe power estimate unavailable"
    elif row["verdict"] == "rejected" and mds > reference[0]:
        reason = f"annualized Sharpe MDS {mds:.3f} exceeds phase-A Sharpe {reference[0]:.3f}"
    if reason:
        row["verdict"] = "untestable"
        row["reasons_json"] = json.dumps([*json.loads(row["reasons_json"]), f"untestable: {reason}"])


def export_ledger_snapshot(db_path: str, out_path: str | None = None) -> str:
    """Write the full search ledger as JSON for the public research portal.

    The portal deploys from CI where research.db (460MB, gitignored market
    data) cannot exist; the ledger itself is half a megabyte of pure
    evidence. The snapshot is a research artifact committed to the repo —
    privacy-safe by construction: it contains strategy measurements, never
    positions, wealth records, or anything from data.db."""
    if out_path is None:
        out_path = str(Path(db_path).parent / "ledger_snapshot.json")
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        cols = [d[1] for d in conn.execute("PRAGMA table_info(search_ledger)").fetchall()]
        rows = conn.execute("select * from search_ledger order by id").fetchall()
    finally:
        conn.close()
    payload = {
        "exported_at": pd.Timestamp.now(tz="UTC").isoformat(),
        "rows": [dict(zip(cols, r)) for r in rows],
    }
    Path(out_path).write_text(json.dumps(payload))
    return out_path
