"""The quality route, and the forecast evaluator that scores predictions.

Both read files the desk writes on its own schedule — the gateway's call log,
the eval loop's ops file, the app database and the research candle store — so
every test builds its own in `tmp_path` and none of them opens
`backend/data.db` or `backend/data/research.db`. The owner's real records are
not a test fixture.
"""

from __future__ import annotations

import ast
import datetime as dt
import json
import pathlib
import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

import scaledown_eval
from app.main import app
from app.routers import scaledown as scaledown_router
from scaledown.metrics import Metrics
from trading import scaledown_forecaster_eval as forecaster_eval

# The format `trading.storage._sqlite_datetime_literal` and SQLAlchemy's
# SQLite DateTime both write.
STAMP = "%Y-%m-%d %H:%M:%S.%f"
BASE = dt.datetime(2026, 12, 20, tzinfo=dt.UTC)


def _hours(hours: float) -> dt.datetime:
    return BASE + dt.timedelta(hours=hours)


# A tape read after every bar in these tests has closed.
NOON = _hours(12)

# Far enough back that every bar of a CLI tape has closed whatever today is:
# the CLI takes no `now`, and a test must not depend on the wall clock.
PAST = -20_000


def _series(first_hour: float, count: int, first_close: float = 100.0, step: float = 1.0):
    """`count` hourly bars from `first_hour`, each closing `step` above the last."""
    return [
        (_hours(first_hour + index), first_close + index * step)
        for index in range(count)
    ]


def _prediction(
    at: dt.datetime,
    direction: str,
    *,
    source: str = "heuristic",
    symbol: str = "BTCUSDT",
    timeframe: str = "1h",
    bot: str = "scalp",
    declared: int = 4,
) -> dict:
    return {
        "ts": at.strftime(STAMP),
        "bot": bot,
        "symbol": symbol,
        "timeframe": timeframe,
        "direction": direction,
        "horizon_bars": declared,
        "source": source,
    }


def _predictions_db(path: pathlib.Path, *rows: dict) -> pathlib.Path:
    """A scratch `agent_predictions` table holding the rows a test needs."""
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "CREATE TABLE agent_predictions (id INTEGER PRIMARY KEY,"
            " ts TEXT NOT NULL, bot TEXT NOT NULL, symbol TEXT NOT NULL,"
            " timeframe TEXT NOT NULL, direction TEXT NOT NULL,"
            " horizon_bars INTEGER NOT NULL, source TEXT NOT NULL)"
        )
        for row in rows:
            conn.execute(
                "INSERT INTO agent_predictions (ts, bot, symbol, timeframe,"
                " direction, horizon_bars, source) VALUES (:ts, :bot, :symbol,"
                " :timeframe, :direction, :horizon_bars, :source)",
                row,
            )
    return path


def _candles_db(path: pathlib.Path, *tapes) -> pathlib.Path:
    """A scratch candle store; each tape is `(symbol, timeframe, venue, bars)`."""
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "CREATE TABLE candles (id INTEGER PRIMARY KEY, symbol TEXT NOT NULL,"
            " timeframe TEXT NOT NULL, venue TEXT NOT NULL, instrument_type TEXT,"
            " open_time TEXT NOT NULL, open REAL, high REAL, low REAL,"
            " close REAL, volume REAL)"
        )
        for symbol, timeframe, venue, bars in tapes:
            for opened, close in bars:
                conn.execute(
                    "INSERT INTO candles (symbol, timeframe, venue, instrument_type,"
                    " open_time, open, high, low, close, volume)"
                    " VALUES (?, ?, ?, 'perp', ?, ?, ?, ?, ?, 1.0)",
                    (symbol, timeframe, venue, opened.strftime(STAMP), close, close, close, close),
                )
    return path


def _stores(tmp_path, *predictions, tapes=(), app_db=None, research_db=None):
    """Both files the evaluator reads, built for one test."""
    predictions_db = _predictions_db(app_db or tmp_path / "app.db", *predictions)
    candles_db = _candles_db(research_db or tmp_path / "research.db", *tapes)
    return predictions_db, candles_db


def _evaluate(predictions_db, candles_db, *, horizon=2, now=NOON):
    return forecaster_eval.evaluate(
        app_db=predictions_db,
        research_db=candles_db,
        horizon_bars=horizon,
        now=now,
    )


def _row(result: dict, index: int) -> dict:
    return result["rows"][index]


# --- Nothing to score is an honest nothing ----------------------------------


def test_a_missing_pair_of_stores_is_nothing_measured_and_no_files(tmp_path):
    """Neither file is created by being asked about: `mode=ro` refuses, and the
    answer is empty rather than a rate invented from no rows."""
    app_db, research_db = tmp_path / "app.db", tmp_path / "research.db"

    result = forecaster_eval.evaluate(app_db=app_db, research_db=research_db, now=_hours(12))

    assert result == {
        "horizon_bars": 4,
        "matured_n": 0,
        "unmatured_n": 0,
        "no_candles_n": 0,
        "directional_n": 0,
        "flat_n": 0,
        "hit_rate": None,
        "mean_signed_return": None,
        "small_sample": True,
        "by_source": [],
        "rows": [],
    }
    assert not app_db.exists(), "the evaluator created the store it read"
    assert not research_db.exists(), "the evaluator created the store it read"


def test_a_store_without_its_tables_reads_as_no_rows(tmp_path):
    """A file the desk has not written yet is not an error page."""
    app_db = tmp_path / "app.db"
    research_db = tmp_path / "research.db"
    with closing(sqlite3.connect(app_db)) as conn, conn:
        conn.execute("CREATE TABLE unrelated (id INTEGER)")
    with closing(sqlite3.connect(research_db)) as conn, conn:
        conn.execute("CREATE TABLE unrelated (id INTEGER)")
    before = (app_db.read_bytes(), research_db.read_bytes())

    result = forecaster_eval.evaluate(app_db=app_db, research_db=research_db, now=_hours(12))

    assert result["rows"] == [] and result["hit_rate"] is None
    assert (app_db.read_bytes(), research_db.read_bytes()) == before


# --- A matured row is scored against realized closes ------------------------


def test_a_matured_call_is_scored_close_to_close_over_the_horizon(tmp_path):
    """The entry is the first closed bar that opened after the call, and the
    exit is `horizon_bars` bars later — never a bar that opened before it."""
    predictions_db, candles_db = _stores(
        tmp_path,
        _prediction(_hours(0.5), "up", source="heuristic"),
        tapes=[("BTCUSDT", "1h", "binance-usdm", _series(0, 9))],
    )

    result = _evaluate(predictions_db, candles_db, horizon=2)

    row = _row(result, 0)
    assert row["status"] == "matured"
    assert row["entry_at"] == _hours(1).isoformat()
    assert row["entry_close"] == 101.0
    assert row["exit_at"] == _hours(3).isoformat()
    assert row["exit_close"] == 103.0
    # 103/101 - 1, signed by the call: 0.019802 is +1.98 %.
    assert row["signed_return"] == 0.019802
    assert row["direction_correct"] == 1
    assert result["matured_n"] == 1
    assert result["directional_n"] == 1
    assert result["hit_rate"] == 1.0
    assert result["mean_signed_return"] == 0.019802


def test_a_short_that_paid_and_a_short_that_did_not(tmp_path):
    """A down call on a rising tape is a loss and its signed return is negative;
    the same call on a falling tape is a win."""
    predictions_db, candles_db = _stores(
        tmp_path,
        _prediction(_hours(0.5), "down", source="scaledown"),
        _prediction(_hours(0.5), "up", source="scaledown"),
        tapes=[("BTCUSDT", "1h", "binance-usdm", _series(0, 9))],
    )

    result = _evaluate(predictions_db, candles_db, horizon=2)

    assert [_row(result, index)["direction_correct"] for index in (0, 1)] == [0, 1]
    assert _row(result, 0)["signed_return"] == -0.019802
    assert result["hit_rate"] == 0.5
    assert result["mean_signed_return"] == 0.0


def test_a_flat_call_is_counted_but_kept_out_of_the_directional_rate(tmp_path):
    """`flat` bets on no direction, so it can be neither right nor wrong; it is
    reported beside the rate instead of being scored as a miss."""
    predictions_db, candles_db = _stores(
        tmp_path,
        _prediction(_hours(0.5), "up", source="heuristic"),
        _prediction(_hours(0.5), "flat", source="heuristic"),
        _prediction(_hours(0.5), "neutral", source="heuristic"),
        tapes=[("BTCUSDT", "1h", "binance-usdm", _series(0, 9))],
    )

    result = _evaluate(predictions_db, candles_db, horizon=2)

    assert result["matured_n"] == 3
    assert result["directional_n"] == 1
    assert result["flat_n"] == 2
    assert result["hit_rate"] == 1.0
    assert result["mean_signed_return"] == 0.019802
    for index in (1, 2):
        assert _row(result, index)["direction_correct"] is None
        assert _row(result, index)["signed_return"] is None


# --- Not yet is not wrong ---------------------------------------------------


def test_a_call_without_its_exit_bar_is_unmatured_and_never_a_zero(tmp_path):
    """The exit bar has not closed, so the move is not realized: the row is
    counted as unmatured and no average pretends it returned nothing."""
    predictions_db, candles_db = _stores(
        tmp_path,
        _prediction(_hours(0.5), "up", source="scaledown"),
        _prediction(_hours(6.5), "up", source="scaledown"),
        tapes=[("BTCUSDT", "1h", "binance-usdm", _series(0, 9))],
    )

    result = _evaluate(predictions_db, candles_db, horizon=2)

    unmatured = _row(result, 1)
    assert unmatured["status"] == "unmatured"
    assert unmatured["reason"] == "awaiting_exit"
    assert unmatured["signed_return"] is None
    assert unmatured["direction_correct"] is None
    assert result["matured_n"] == 1
    assert result["unmatured_n"] == 1
    # The one matured row still sets the rate: the unmatured row adds nothing.
    assert result["hit_rate"] == 1.0
    assert result["mean_signed_return"] == 0.019802


def test_a_still_forming_bar_is_not_a_realized_close(tmp_path):
    """At 09:30 the 09:00 bar is open: scoring against it would price a move
    that is still happening. An hour later the same row is a measurement."""
    predictions_db, candles_db = _stores(
        tmp_path,
        _prediction(_hours(7.5), "up", source="heuristic"),
        tapes=[("BTCUSDT", "1h", "binance-usdm", _series(0, 10))],
    )

    forming = _evaluate(predictions_db, candles_db, horizon=1, now=_hours(9.5))
    closed = _evaluate(predictions_db, candles_db, horizon=1, now=_hours(10))

    assert forming["matured_n"] == 0
    assert _row(forming, 0)["reason"] == "awaiting_exit"
    assert closed["matured_n"] == 1
    assert _row(closed, 0)["exit_at"] == _hours(9).isoformat()


def test_a_symbol_with_no_tape_is_unmatured_and_named_as_such(tmp_path):
    """No candles is a different answer from a call the future has not
    reached, and the report says which."""
    predictions_db, candles_db = _stores(
        tmp_path,
        _prediction(_hours(0.5), "up", symbol="ETHUSDT"),
        _prediction(_hours(0.5), "up", symbol="BTCUSDT"),
        tapes=[("BTCUSDT", "1h", "binance-usdm", _series(0, 9))],
    )

    result = _evaluate(predictions_db, candles_db, horizon=2)

    assert _row(result, 0)["reason"] == "no_candles"
    assert _row(result, 1)["status"] == "matured"
    assert result["unmatured_n"] == 1
    assert result["no_candles_n"] == 1


def test_a_zero_close_is_not_scored_as_a_wrong_call(tmp_path):
    """A row with no price is a hole in the tape, not a miss: dividing by it
    would invent a return and blame the bot for it."""
    predictions_db, candles_db = _stores(
        tmp_path,
        _prediction(_hours(0.5), "up"),
        tapes=[("BTCUSDT", "1h", "binance-usdm", [(opened, 0.0) for opened, _ in _series(0, 9)])],
    )

    result = _evaluate(predictions_db, candles_db, horizon=2)

    assert _row(result, 0)["status"] == "unmatured"
    assert _row(result, 0)["reason"] == "bad_tape"
    assert result["matured_n"] == 0
    assert result["hit_rate"] is None


# --- One tape, and the desk's own choice of it ------------------------------


def test_the_score_comes_from_one_tape_not_two_mixed(tmp_path):
    """A perp forecast scored against a spot close would measure an instrument
    nobody trades; the perp tape wins, as `VENUE_PREFERENCE` says it does."""
    predictions_db, candles_db = _stores(
        tmp_path,
        _prediction(_hours(0.5), "up", source="heuristic"),
        tapes=[
            ("BTCUSDT", "1h", "binance", _series(0, 9, first_close=200.0)),
            ("BTCUSDT", "1h", "binance-usdm", _series(0, 9, first_close=100.0)),
        ],
    )

    result = _evaluate(predictions_db, candles_db, horizon=2)

    assert _row(result, 0)["entry_close"] == 101.0
    assert _row(result, 0)["exit_close"] == 103.0


# --- Enough rows to mean something ------------------------------------------


@pytest.mark.parametrize(("count", "small_sample"), [(29, True), (30, False)])
def test_small_sample_is_a_flag_at_thirty_matured_rows(tmp_path, count, small_sample):
    """Under thirty rows a rate describes a handful of calls, and the report
    says so instead of letting a reader assume a measurement."""
    predictions_db, candles_db = _stores(
        tmp_path,
        *(_prediction(_hours(index + 0.5), "up") for index in range(count)),
        tapes=[("BTCUSDT", "1h", "binance-usdm", _series(0, 40))],
    )

    result = _evaluate(predictions_db, candles_db, horizon=4, now=_hours(45))

    assert result["matured_n"] == count
    assert result["unmatured_n"] == 0
    assert result["small_sample"] is small_sample
    assert result["hit_rate"] == 1.0


# --- The comparison the wave exists for -------------------------------------


def test_the_sources_are_scored_apart_so_a_model_can_be_compared(tmp_path):
    """Does ScaleDown's classify beat the heuristic out of sample? On this
    tape it does, and the report shows both rates rather than one blended."""
    predictions_db, candles_db = _stores(
        tmp_path,
        _prediction(_hours(0.5), "down", source="heuristic"),
        _prediction(_hours(0.5), "down", source="heuristic"),
        _prediction(_hours(0.5), "up", source="scaledown"),
        _prediction(_hours(0.5), "up", source="scaledown"),
        _prediction(_hours(0.5), "flat", source="scaledown"),
        tapes=[("BTCUSDT", "1h", "binance-usdm", _series(0, 9))],
    )

    result = _evaluate(predictions_db, candles_db, horizon=2)

    by_source = {entry["source"]: entry for entry in result["by_source"]}
    assert sorted(by_source) == ["heuristic", "scaledown"]
    assert by_source["heuristic"]["hit_rate"] == 0.0
    assert by_source["heuristic"]["mean_signed_return"] == -0.019802
    assert by_source["scaledown"]["hit_rate"] == 1.0
    assert by_source["scaledown"]["mean_signed_return"] == 0.019802
    # A flat call is in the count, not in the rate.
    assert by_source["scaledown"]["matured_n"] == 3
    assert by_source["scaledown"]["flat_n"] == 1
    assert by_source["scaledown"]["directional_n"] == 2
    assert by_source["scaledown"]["small_sample"] is True
    assert result["matured_n"] == 5
    assert result["hit_rate"] == 0.5


# --- The boundary -----------------------------------------------------------


@pytest.mark.parametrize("horizon", [0, -1, 101, "many"])
def test_an_impossible_horizon_is_refused(tmp_path, horizon):
    """A horizon of nothing would score a call against its own entry bar."""
    with pytest.raises(ValueError, match="horizon_bars"):
        forecaster_eval.evaluate(app_db=tmp_path / "app.db", horizon_bars=horizon)


# --- The same report from a shell -------------------------------------------


def test_the_cli_prints_the_report_and_writes_neither_store(tmp_path, capsys):
    """`--horizon` defaults to four bars, the report is the whole of stdout, and
    asking twice leaves both files byte for byte as they were."""
    predictions_db, candles_db = _stores(
        tmp_path,
        _prediction(_hours(PAST + 0.5), "up", source="heuristic"),
        tapes=[("BTCUSDT", "1h", "binance-usdm", _series(PAST, 9))],
    )
    before = (predictions_db.read_bytes(), candles_db.read_bytes())

    code = forecaster_eval.main(
        ["--app-db", str(predictions_db), "--research-db", str(candles_db)]
    )

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["horizon_bars"] == 4
    assert report["rows"][0]["status"] == "matured"
    assert report["hit_rate"] == 1.0
    assert (predictions_db.read_bytes(), candles_db.read_bytes()) == before


@pytest.mark.parametrize("horizon", ["0", "-1"])
def test_the_cli_refuses_an_out_of_range_horizon_and_creates_no_store(
    tmp_path, capsys, horizon
):
    """The shell is told why and exits non-zero; a refused report is not a
    reason for either file to exist."""
    app_db, research_db = tmp_path / "app.db", tmp_path / "research.db"

    code = forecaster_eval.main(
        ["--app-db", str(app_db), "--research-db", str(research_db), "--horizon", horizon]
    )

    assert code == 2
    assert "horizon" in capsys.readouterr().err
    assert not app_db.exists() and not research_db.exists()


def test_the_cli_refuses_a_horizon_that_is_not_a_number(tmp_path, capsys):
    """Not an int is argparse's own refusal, and a shell reads it as exit 2."""
    app_db, research_db = tmp_path / "app.db", tmp_path / "research.db"

    with pytest.raises(SystemExit) as refused:
        forecaster_eval.main(
            ["--app-db", str(app_db), "--research-db", str(research_db), "--horizon", "many"]
        )

    assert refused.value.code == 2
    assert "horizon" in capsys.readouterr().err
    assert not app_db.exists() and not research_db.exists()


def test_the_cli_answers_an_absent_pair_of_stores_with_an_empty_report(tmp_path, capsys):
    """Nothing recorded is nothing measured, not an error page and not a file."""
    app_db, research_db = tmp_path / "app.db", tmp_path / "research.db"

    code = forecaster_eval.main(
        ["--app-db", str(app_db), "--research-db", str(research_db)]
    )

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["rows"] == [] and report["hit_rate"] is None
    assert not app_db.exists() and not research_db.exists()


ORDER_PATH = frozenset(
    {
        "trading.paper",
        "trading.kernel",
        "trading.rails",
        "trading.risk_guard",
        "trading.desk.node",
        "trading.desk.runner",
        "trading.desk.live",
        "app.routers.trading",
        "ccxt",
        "nautilus_trader",
    }
)


def test_the_evaluator_imports_no_order_path():
    """It reads two files and returns a dict: no engine, no broker, no order."""
    imported: set[str] = set()
    for node in ast.walk(ast.parse(pathlib.Path(forecaster_eval.__file__).read_text())):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)

    assert imported & ORDER_PATH == set()


# --- GET /api/scaledown/quality ---------------------------------------------


@pytest.fixture()
def client():
    return TestClient(app)


@pytest.fixture()
def quality_files(tmp_path, monkeypatch):
    """The two files the report reads, and the ops path the router names."""
    gateway_db = tmp_path / "gateway.db"
    ops_db = tmp_path / "scaledown_ops.db"
    monkeypatch.setenv("SCALEDOWN_GATEWAY_DB", str(gateway_db))
    monkeypatch.setattr(scaledown_router, "OPS_DB", ops_db)
    return gateway_db, ops_db


def test_quality_with_nothing_recorded_is_an_empty_report(client, quality_files):
    """An unconfigured desk answers `models: []`, not an error page, and the
    report creates neither file it would have read."""
    gateway_db, ops_db = quality_files

    response = client.get("/api/scaledown/quality")

    assert response.status_code == 200
    assert response.json() == {"models": []}
    assert not gateway_db.exists()
    assert not ops_db.exists()


def test_quality_puts_each_models_cost_beside_its_score(client, quality_files):
    """The contract the dashboard reads: one row per model, spend and latency
    from the call log, quality from the eval rows."""
    gateway_db, ops_db = quality_files
    metrics = Metrics(gateway_db)
    metrics.record(model="classify", latency_ms=10.0, ok=True, cache_hit=False, tokens=40, cost_usd=0.001)
    metrics.record(model="classify", latency_ms=30.0, ok=False, cache_hit=False, error="http_500")
    scaledown_eval.save(
        [
            {"model": "classify", "case_id": "a", "schema_ok": 1, "exact_ok": 1, "score": 1.0, "detail": ""},
            {"model": "classify", "case_id": "b", "schema_ok": 1, "exact_ok": 0, "score": 0.5, "detail": ""},
        ],
        ops_db,
    )

    body = client.get("/api/scaledown/quality").json()

    assert body["models"] == [
        {
            "model": "classify",
            "calls": 2,
            "errors": 1,
            "cache_hits": 0,
            "tokens": 40,
            "estimated_usd": 0.001,
            "latency_ms": {"p50": 10.0, "p95": 30.0},
            "quality": {"score": 0.75, "cases": 2, "schema_ok": 2, "exact_ok": 1},
            "experiments": None,
        }
    ]


def test_quality_says_null_when_the_call_log_never_saw_the_model(client, quality_files):
    """Scored but never called is a different answer from free and fast."""
    _gateway_db, ops_db = quality_files
    scaledown_eval.save(
        [{"model": "summarize", "case_id": "a", "schema_ok": 1, "exact_ok": 1, "score": 1.0, "detail": ""}],
        ops_db,
    )

    row = client.get("/api/scaledown/quality").json()["models"][0]

    assert row["model"] == "summarize"
    assert row["calls"] is None
    assert row["latency_ms"] == {"p50": None, "p95": None}
    assert row["quality"]["score"] == 1.0


def test_the_quality_report_carries_no_path_and_no_key(client, quality_files, monkeypatch):
    """A LAN dashboard reads this: the numbers travel, where they live does not."""
    gateway_db, ops_db = quality_files
    monkeypatch.setenv("SCALEDOWN_API_KEY", "sd-live-should-never-leave")
    Metrics(gateway_db).record(model="classify", latency_ms=1.0, ok=True, cache_hit=False)
    scaledown_eval.save(
        [{"model": "classify", "case_id": "a", "schema_ok": 1, "exact_ok": 1, "score": 1.0, "detail": ""}],
        ops_db,
    )

    body = client.get("/api/scaledown/quality").text

    assert "sd-live-should-never-leave" not in body
    assert str(ops_db.parent) not in body


def test_the_quality_route_is_served_once():
    """One route, not two with the same path."""
    paths = [
        route.path
        for route in app.routes
        if getattr(route, "path", "").startswith("/api/scaledown/")
    ]

    assert paths.count("/api/scaledown/quality") == 1
    assert paths.count("/api/scaledown/metrics") == 1
