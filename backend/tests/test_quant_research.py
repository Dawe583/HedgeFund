"""P5-P6: point-in-time features and dataset, walk-forward backtest, paper shadow.

Synthetic bars only, a throwaway SQLite file, no network, and a fake desk book
for the shadow read. The desk file is checked byte-for-byte: the shadow is a
reader and a reader that writes is a bug.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import math
import sqlite3
from contextlib import closing

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routers.quant_research import router
from quant import backtest, dataset, features, paper_shadow, store

BASE_TS = 1_700_000_000
STEP = 86_400
SYMBOL = "BTC-USD"


# --- Synthetic data ---------------------------------------------------------


def _series(n: int = 320, start: int = BASE_TS, step: int = STEP,
            wave: float = 0.05, drift: float = 0.0002) -> list[dict]:
    """A deterministic path with trends long enough for momentum to trade."""
    rows = []
    for i in range(n):
        close = 100.0 * math.exp(drift * i + wave * math.sin(i / 6))
        rows.append({
            "venue": "test", "symbol": SYMBOL, "timeframe": "1d",
            "ts": start + i * step, "open": close * 0.999,
            "high": close * 1.01, "low": close * 0.99, "close": close,
            "volume": 100.0 + (i % 7) * 5, "trades": None,
            "source": "synthetic", "ingested_at": "2026-01-01T00:00:00+00:00",
        })
    return rows


def _bars_of(rows: list[dict]) -> list[dict]:
    return [{"ts": r["ts"], "open": r["open"], "high": r["high"], "low": r["low"],
             "close": r["close"], "volume": r["volume"]} for r in rows]


def _stored_bars(path, symbol: str = SYMBOL, timeframe: str = "1d") -> list[dict]:
    with closing(sqlite3.connect(path)) as con:
        rows = con.execute(
            "select ts,open,high,low,close,volume from bars where symbol=? and timeframe=? "
            "order by ts", (symbol, timeframe),
        ).fetchall()
    return [{"ts": r[0], "open": r[1], "high": r[2], "low": r[3], "close": r[4],
             "volume": r[5]} for r in rows]


def _funding_rows(bars: list[dict], venue: str = "hyperliquid") -> list[dict]:
    return [{
        "venue": venue, "symbol": SYMBOL, "ts": b["ts"],
        "rate": 0.0001 * math.sin(i / 5), "mark_price": b["close"] * 1.002,
        "oracle_price": b["close"], "open_interest": 1000.0 + i * 3,
        "day_volume": 5e6, "premium": 0.0002, "source": "synthetic",
    } for i, b in enumerate(bars)]


def _optional_tables(path) -> None:
    """The two optional tables the store schema does not own."""
    with closing(sqlite3.connect(path)) as con, con:
        con.executescript("""
        create table if not exists orderbook (
          venue text not null, symbol text not null, ts integer not null,
          bid_price real, ask_price real, bid_size real, ask_size real,
          primary key (venue, symbol, ts)
        );
        create table if not exists options (
          venue text not null, symbol text not null, ts integer not null,
          expiry text not null, strike real not null, implied_vol real,
          primary key (venue, symbol, ts, expiry, strike)
        );
        """)


def _orderbook_rows(bars: list[dict], venue: str = "hyperliquid") -> list[dict]:
    return [{"venue": venue, "symbol": SYMBOL, "ts": b["ts"],
             "bid_price": b["close"] * 0.999, "ask_price": b["close"] * 1.001,
             "bid_size": 10.0, "ask_size": 12.0} for b in bars]


def _option_rows(bars: list[dict], venue: str = "deribit") -> list[dict]:
    rows = []
    for b in bars:
        for strike in (b["close"] * 0.8, b["close"], b["close"] * 1.2):
            rows.append({"venue": venue, "symbol": SYMBOL, "ts": b["ts"],
                         "expiry": "2027-01-01", "strike": strike,
                         "implied_vol": 0.4 + 0.1 * abs(strike / b["close"] - 1)})
    return rows


def _insert_optional(path, rows: list[dict], table: str) -> None:
    keys = list(rows[0])
    with closing(sqlite3.connect(path)) as con, con:
        con.executemany(
            f"insert into {table}({','.join(keys)}) values({','.join(':' + k for k in keys)})",
            rows,
        )


@pytest.fixture
def quant_db(tmp_path) -> object:
    path = tmp_path / "quant.db"
    store.upsert_bars(_series(), path=path)
    return path


@pytest.fixture
def api(quant_db, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", quant_db)
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


# --- P5: features from optional tables --------------------------------------


def test_features_read_derivatives_orderbook_and_options(quant_db):
    bars = _stored_bars(quant_db)
    store.upsert_funding(_funding_rows(bars), path=quant_db)
    _optional_tables(quant_db)
    _insert_optional(quant_db, _orderbook_rows(bars), "orderbook")
    _insert_optional(quant_db, _option_rows(bars), "options")
    with closing(sqlite3.connect(quant_db)) as con:
        funding = [dict(zip(("ts", "rate", "mark_price", "oracle_price", "open_interest"), r))
                   for r in con.execute(
                       "select ts,rate,mark_price,oracle_price,open_interest from funding "
                       "where symbol=? order by ts", (SYMBOL,))]
        book = [dict(zip(("ts", "bid_price", "ask_price"), r))
                for r in con.execute("select ts,bid_price,ask_price from orderbook order by ts")]
        options = [dict(zip(("ts", "strike", "implied_vol"), r))
                   for r in con.execute("select ts,strike,implied_vol from options order by ts")]

    values = features.compute(bars, derivatives=funding, orderbook=book, options=options)

    for key in ("funding_z", "basis", "oi_change", "spread", "iv"):
        assert key in values, key
        assert math.isfinite(values[key]), key
    assert values["basis"] == pytest.approx(0.002, rel=1e-9)
    assert 0.0 < values["spread"] < 0.01
    assert values["iv"] == pytest.approx(0.4, rel=1e-9)  # the ATM strike
    assert values["funding_z"] != 0.0


def test_features_ignore_rows_after_the_last_close(quant_db):
    """The last bar's close is the cutoff: a future funding print cannot move it."""
    bars = _stored_bars(quant_db)
    funding = _funding_rows(bars)
    _optional_tables(quant_db)
    book = _orderbook_rows(bars)
    options = _option_rows(bars)
    base = features.compute(bars, derivatives=funding, orderbook=book, options=options)

    future_ts = bars[-1]["ts"] + STEP
    polluted = features.compute(
        bars,
        derivatives=funding + [{"ts": future_ts, "rate": 99.0, "mark_price": 1e9,
                                "oracle_price": 1.0, "open_interest": 1e12}],
        orderbook=book + [{"ts": future_ts, "bid_price": 1.0, "ask_price": 999.0}],
        options=options + [{"ts": future_ts, "strike": 0.0, "implied_vol": 9.0}],
    )
    assert polluted == base


def test_features_correlate_with_peers(quant_db):
    bars = _stored_bars(quant_db)
    same = _bars_of(_series())
    inverted = [{"ts": b["ts"], "open": b["open"], "high": b["high"], "low": b["low"],
                 "close": 10_000.0 / b["close"], "volume": b["volume"]} for b in same]

    mirrored = features.compute(bars, peers={"SPY": same})
    opposed = features.compute(bars, peers={"SPY": inverted})

    assert mirrored["corr_spy"] > 0.99
    assert opposed["corr_spy"] < -0.9


# --- P5: point-in-time dataset ----------------------------------------------


def test_dataset_row_is_what_was_known_at_that_close(quant_db):
    bars = _stored_bars(quant_db)
    built = dataset.build(SYMBOL, "1d", limit=5, path=quant_db)
    assert built["count"] == 5 and built["truncated"] is True
    assert [r["ts"] for r in built["rows"]] == [b["ts"] for b in bars[-5:]]

    k = len(bars) - 5
    at_k = dataset.build(SYMBOL, "1d", as_of=bars[k]["ts"], limit=1, path=quant_db)
    assert at_k["rows"][-1] == built["rows"][0]
    assert at_k["rows"][-1]["features"]["close"] == pytest.approx(bars[k]["close"])
    assert at_k["rows"][-1]["ts"] == bars[k]["ts"]


def test_dataset_does_not_look_at_later_bars(quant_db):
    bars = _stored_bars(quant_db)
    cutoff = bars[-6]["ts"]
    before = dataset.build(SYMBOL, "1d", as_of=cutoff, limit=3, path=quant_db)

    future = dict(_series(n=1, start=cutoff + STEP)[0], close=1e6, high=1e6, low=1e6)
    store.upsert_bars([future], path=quant_db)

    after = dataset.build(SYMBOL, "1d", as_of=cutoff, limit=3, path=quant_db)
    assert after["rows"] == before["rows"]


def test_dataset_says_which_optional_sources_were_absent(quant_db):
    built = dataset.build(SYMBOL, "1d", limit=2, path=quant_db)
    assert built["sources"]["bars"] > 0
    assert built["sources"]["orderbook"] == "absent"
    assert built["sources"]["options"] == "absent"
    assert built["sources"]["funding"] == "empty"  # the table exists, no prints yet
    assert "spread" not in built["rows"][-1]["features"]


def test_dataset_reads_optional_tables_when_present(quant_db):
    bars = _stored_bars(quant_db)
    store.upsert_funding(_funding_rows(bars), path=quant_db)
    _optional_tables(quant_db)
    _insert_optional(quant_db, _orderbook_rows(bars), "orderbook")
    _insert_optional(quant_db, _option_rows(bars), "options")

    built = dataset.build(SYMBOL, "1d", limit=1, path=quant_db)
    assert built["sources"]["funding"] == "ok"
    assert built["sources"]["orderbook"] == "ok"
    assert built["sources"]["options"] == "ok"
    row = built["rows"][-1]["features"]
    assert {"funding_z", "basis", "oi_change", "spread", "iv"} <= set(row)


def test_dataset_finds_derivatives_under_the_venue_spelling(quant_db):
    """The venue prints funding for BTC while the bar is BTC-USD."""
    bars = _stored_bars(quant_db)
    store.upsert_funding([dict(r, symbol="BTC") for r in _funding_rows(bars)], path=quant_db)

    built = dataset.build(SYMBOL, "1d", limit=1, path=quant_db)

    assert built["sources"]["funding"] == "ok"
    assert "funding_z" in built["rows"][-1]["features"]


def test_dataset_before_the_first_bar_is_empty(quant_db):
    built = dataset.build(SYMBOL, "1d", as_of=BASE_TS - 10, limit=10, path=quant_db)
    assert built["rows"] == [] and built["count"] == 0


# --- P5: API ----------------------------------------------------------------


def test_dataset_api_is_bounded_and_typed(api):
    body = api.get(f"/api/quant/dataset?symbol={SYMBOL}&limit=4").json()
    assert body["symbol"] == SYMBOL and body["count"] == 4
    assert set(body["rows"][0]["features"]) >= {"close", "return_1", "rsi_14"}

    assert api.get(f"/api/quant/dataset?symbol={SYMBOL}&limit=5000").status_code == 422
    assert api.get(f"/api/quant/dataset?symbol={SYMBOL}&timeframe=7d").status_code == 422
    assert api.get("/api/quant/dataset").status_code == 422


def test_features_latest_api_returns_the_current_vector(api, quant_db):
    body = api.get(f"/api/quant/features/latest?symbol={SYMBOL}").json()
    assert body["ts"] == _stored_bars(quant_db)[-1]["ts"]
    assert body["version"] == dataset.VERSION
    assert {"close", "atr_14", "rsi_14"} <= set(body["features"])


# --- P6: walk-forward backtest ----------------------------------------------


def test_backtest_walks_forward_and_persists(quant_db):
    run = backtest.run(SYMBOL, "1d", train=100, test=40, path=quant_db)
    metrics = run["metrics"]
    assert run["id"] >= 1 and run["version"] == backtest.VERSION
    assert {"total_return", "sharpe", "max_drawdown", "trades", "turnover"} <= set(metrics)
    assert all(math.isfinite(metrics[k]) for k in
               ("total_return", "sharpe", "max_drawdown", "turnover"))
    assert metrics["trades"] > 0 and metrics["folds"] >= 1

    folds = run["folds"]
    assert len(folds) == metrics["folds"]
    for prev, cur in zip(folds, folds[1:]):
        assert cur["test"][0] == prev["test"][1]  # contiguous, no overlap
    assert all(f["train"][1] <= f["test"][0] for f in folds)

    stored = backtest.get(run["id"], path=quant_db)
    assert stored["metrics"] == metrics and stored["folds"] == folds
    assert [r["id"] for r in backtest.list_runs(path=quant_db)] == [run["id"]]


def test_backtest_costs_reduce_the_return(quant_db):
    free = backtest.run(SYMBOL, "1d", train=100, test=40, fee_bps=0.0,
                        slippage_bps=0.0, path=quant_db)
    costly = backtest.run(SYMBOL, "1d", train=100, test=40, fee_bps=20.0,
                          slippage_bps=10.0, path=quant_db)
    assert costly["metrics"]["trades"] == free["metrics"]["trades"]
    assert costly["metrics"]["total_return"] < free["metrics"]["total_return"]


def test_positive_funding_charges_a_long_book(tmp_path):
    """Funding is a transfer with a sign: a long-only walk must pay a positive rate."""
    path = tmp_path / "accel.db"
    rows = []
    for i in range(160):
        close = 100.0 * math.exp(0.002 * i ** 1.5)
        rows.append({"venue": "test", "symbol": SYMBOL, "timeframe": "1d",
                     "ts": BASE_TS + i * STEP, "open": close, "high": close,
                     "low": close, "close": close, "volume": 10.0, "trades": None,
                     "source": "synthetic", "ingested_at": "2026-01-01T00:00:00+00:00"})
    store.upsert_bars(rows, path=path)
    spec = dict(train=40, test=20, fee_bps=0.0, slippage_bps=0.0)
    free = backtest.run(SYMBOL, "1d", path=path, **spec)
    assert free["metrics"]["trades"] > 0

    store.upsert_funding([dict(r, rate=0.001) for r in _funding_rows(rows)], path=path)
    charged = backtest.run(SYMBOL, "1d", path=path, **spec)

    assert charged["metrics"]["funding_bars"] > 0
    assert charged["metrics"]["total_return"] < free["metrics"]["total_return"]


def test_backtest_does_not_read_bars_after_as_of(quant_db):
    bars = _stored_bars(quant_db)
    cutoff = bars[-6]["ts"]
    spec = dict(train=100, test=40, as_of=cutoff)
    before = backtest.run(SYMBOL, "1d", path=quant_db, **spec)
    store.upsert_bars([dict(_series(n=1, start=cutoff + STEP)[0], close=1e6,
                            high=1e6, low=1e6)], path=quant_db)
    after = backtest.run(SYMBOL, "1d", path=quant_db, **spec)
    assert after["metrics"] == before["metrics"]
    assert after["folds"] == before["folds"]


def test_backtest_refuses_a_history_shorter_than_its_windows(quant_db):
    with pytest.raises(ValueError):
        backtest.run(SYMBOL, "1d", train=1000, test=100, path=quant_db)


def test_backtest_api_runs_lists_and_rejects_bad_specs(api):
    created = api.post("/api/quant/backtests", json={
        "symbol": SYMBOL, "timeframe": "1d", "train": 100, "test": 40,
    })
    assert created.status_code == 200
    run = created.json()
    assert run["metrics"]["folds"] >= 1

    listed = api.get(f"/api/quant/backtests?symbol={SYMBOL}").json()
    assert [r["id"] for r in listed["runs"]] == [run["id"]]

    assert api.post("/api/quant/backtests", json={
        "symbol": SYMBOL, "train": 5, "test": 1,
    }).status_code == 422
    assert api.post("/api/quant/backtests", json={
        "symbol": SYMBOL, "train": 100, "test": 40, "fee_bps": -1,
    }).status_code == 422
    assert api.post("/api/quant/backtests", json={
        "symbol": SYMBOL, "train": 1000, "test": 100,
    }).status_code == 400


# --- P6: paper shadow -------------------------------------------------------


def _desk_book(tmp_path, monkeypatch, run: dict | None = None) -> object:
    base = tmp_path / "data"
    path = base / "hyperliquid-paper" / "desk.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("TRADING_DATA_DIR", str(base))
    start = run["first_ts"] if run else BASE_TS
    end = run["last_ts"] if run else BASE_TS + 2 * STEP
    stamps = [dt.datetime.fromtimestamp(ts, dt.UTC).strftime("%Y-%m-%d %H:%M:%S.%f")
              for ts in (start, (start + end) // 2, end)]
    with closing(sqlite3.connect(path)) as con, con:
        con.executescript("""
        create table equity_points (id integer primary key autoincrement,
          bot text not null, ts text not null, equity real not null);
        create table trades (id integer primary key autoincrement, bot text not null,
          symbol text not null, side text not null, qty real not null,
          entry_price real not null, exit_price real not null, entry_time text,
          exit_time text, pnl real not null, fees real not null default 0,
          mode text not null default 'paper');
        create table open_positions (id integer primary key autoincrement,
          bot text not null, symbol text not null, side text not null,
          qty real not null, entry_price real not null);
        """)
        con.executemany(
            "insert into equity_points(bot, ts, equity) values('portfolio', ?, ?)",
            [(stamps[0], 15_000.0), (stamps[1], 15_600.0), (stamps[2], 15_300.0)],
        )
        con.executemany(
            "insert into trades(bot,symbol,side,qty,entry_price,exit_price,entry_time,"
            "exit_time,pnl,fees,mode) values(?,?,?,?,?,?,?,?,?,?,?)",
            [("desk", SYMBOL, "long", 0.5, 100.0, 104.0, stamps[0], stamps[1], 2.0, 0.1, "paper"),
             ("desk", SYMBOL, "short", 0.4, 104.0, 106.0, stamps[1], stamps[2], -0.8, 0.1, "paper")],
        )
        con.execute(
            "insert into open_positions(bot,symbol,side,qty,entry_price) values('desk',?,?,?,?)",
            (SYMBOL, "long", 0.25, 105.0),
        )
    return path


def _digest(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_shadow_compares_the_paper_book_to_the_backtest(quant_db, tmp_path, monkeypatch):
    run = backtest.run(SYMBOL, "1d", train=100, test=40, path=quant_db)
    desk = _desk_book(tmp_path, monkeypatch, run)
    before = _digest(desk)

    body = paper_shadow.compare(path=quant_db)

    assert body["available"] is True and body["reason"] is None
    assert body["run"]["id"] == run["id"]
    assert body["paper"]["equity_start"] == 15_000.0
    assert body["paper"]["equity_end"] == 15_300.0
    assert body["paper"]["return"] == pytest.approx(0.02)
    assert body["paper"]["trades"] == 2
    assert body["paper"]["open_positions"] == 1
    assert body["paper"]["win_rate"] == pytest.approx(0.5)
    assert body["backtest"]["trades"] == run["metrics"]["trades"]
    assert body["divergence"]["trades"] == 2 - run["metrics"]["trades"]
    assert body["divergence"]["return"] == pytest.approx(
        body["paper"]["return"] - run["metrics"]["total_return"]
    )
    assert _digest(desk) == before  # read-only, byte for byte


def test_shadow_never_creates_or_touches_a_desk_book(quant_db, tmp_path, monkeypatch):
    desk = _desk_book(tmp_path, monkeypatch)
    before = _digest(desk)
    with closing(sqlite3.connect(desk)) as con:
        tables = sorted(r[0] for r in con.execute(
            "select name from sqlite_master where type='table'"))
        rows = con.execute("select count(*) from trades").fetchone()[0]

    paper_shadow.compare(path=quant_db)

    with closing(sqlite3.connect(desk)) as con:
        assert sorted(r[0] for r in con.execute(
            "select name from sqlite_master where type='table'")) == tables
        assert con.execute("select count(*) from trades").fetchone()[0] == rows
    assert _digest(desk) == before


def test_shadow_reports_an_absent_book_without_creating_it(quant_db, tmp_path, monkeypatch):
    base = tmp_path / "empty-data"
    monkeypatch.setenv("TRADING_DATA_DIR", str(base))
    body = paper_shadow.compare(path=quant_db)
    assert body["available"] is False and body["reason"] == "absent"
    assert not (base / "hyperliquid-paper" / "desk.db").exists()


def test_shadow_reports_when_there_is_no_backtest_to_compare(quant_db, tmp_path, monkeypatch):
    _desk_book(tmp_path, monkeypatch)
    body = paper_shadow.compare(path=quant_db)
    assert body["available"] is False and body["reason"] == "no_backtest"
    assert body["paper"]["trades"] == 2 and body["backtest"] is None


def test_shadow_reports_an_unreadable_book_without_writing_it(quant_db, tmp_path, monkeypatch):
    base = tmp_path / "data"
    path = base / "hyperliquid-paper" / "desk.db"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"not sqlite at all")
    monkeypatch.setenv("TRADING_DATA_DIR", str(base))

    body = paper_shadow.compare(path=quant_db)

    assert body["available"] is False and body["reason"] == "invalid"
    assert path.read_bytes() == b"not sqlite at all"


def test_shadow_reports_a_run_id_that_was_never_persisted(quant_db, tmp_path, monkeypatch):
    _desk_book(tmp_path, monkeypatch)
    body = paper_shadow.compare(run_id=999, path=quant_db)
    assert body["available"] is False and body["reason"] == "run_not_found"


def test_shadow_api(api, quant_db, tmp_path, monkeypatch):
    backtest.run(SYMBOL, "1d", train=100, test=40, path=quant_db)
    _desk_book(tmp_path, monkeypatch)
    body = api.get(f"/api/quant/shadow?symbol={SYMBOL}").json()
    assert body["available"] is True
    assert body["book"] == "main"
    assert set(body["divergence"]) == {"return", "max_drawdown", "trades", "turnover"}
    assert api.get("/api/quant/shadow?book=nowhere").status_code == 422
