"""The positions blotter's mark enrichment: unrealized pnl is (mark - entry)
x qty x side against the freshest research-store close — the kernel's own
rails arithmetic. Missing candle evidence is null, never an invented price."""
import datetime as dt
import sqlite3
from contextlib import closing

from sqlalchemy.orm import Session

from app.routers import trading as trading_router
from quant import store
from trading.models import EquityPoint, OpenPosition, init_schema, make_engine


def test_paper_summary_uses_book_capital_funding_and_only_post_entry_venue_marks(tmp_path, monkeypatch):
    now = dt.datetime.now(dt.UTC).replace(microsecond=0)
    path = tmp_path / "desk.db"
    engine = make_engine(f"sqlite:///{path}")
    init_schema(engine)
    with Session(engine) as db:
        db.add_all([
            EquityPoint(bot="portfolio", ts=now - dt.timedelta(days=1), equity=7500),
            EquityPoint(bot="portfolio", ts=now, equity=7504),
            OpenPosition(bot="test", symbol="xyz:NVDA", side="short", qty=2, entry_price=100,
                         opened_at=now - dt.timedelta(seconds=60), stop_loss=105, take_profit=80),
        ])
        db.commit()
    engine.dispose()
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "quant.db")
    with closing(sqlite3.connect(store.DB_PATH)) as con, con:
        con.execute("create table funding(venue, source, symbol, ts, mark_price)")
        for age, px in [(61, 99), (-3600, 120), (30, 90)]:
            con.execute("insert into funding values ('hyperliquid','hyperliquid','xyz:NVDA',?,?)",
                        (int(now.timestamp()) - age, px))
            con.commit()
            with closing(trading_router._read_paper_book(path)) as sessions:
                book = next(sessions)
                summary = trading_router.desk_summary(book)
                position = trading_router.list_positions(book)[0]
            if age != 30:
                assert summary["unmarked_positions"] == 1
                assert summary["equity_marked"] is position["mark_price"] is None
    assert summary["initial_equity"] == 7500
    assert summary["realized_pnl"] == 4
    assert summary["equity_marked"] == 7524
    assert position["unrealized_pnl"] == 20


def _research_db(tmp_path, rows):
    path = tmp_path / "research.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TABLE candles (symbol TEXT, timeframe TEXT, open_time TEXT, close REAL)"
        )
        db.executemany("INSERT INTO candles VALUES (?, ?, ?, ?)", rows)
    return path


class _Pos:
    def __init__(self, symbol, side, qty, entry):
        self.symbol = symbol
        self.side = side
        self.qty = qty
        self.entry_price = entry


AS_OF = dt.datetime(2026, 12, 12, tzinfo=dt.UTC)


def test_mark_fields_long_profit(tmp_path, monkeypatch):
    path = _research_db(tmp_path, [("BTCUSDT", "1h", "2026-12-11 18:00:00", 110.0)])
    monkeypatch.setattr(trading_router, "_RESEARCH_DB", path)
    price, at, upnl = trading_router._mark_fields(_Pos("BTCUSDT", "long", 2.0, 100.0), AS_OF)
    assert price == 110.0
    assert upnl == 20.0  # (110 - 100) x 2 x +1
    assert at == dt.datetime(2026, 12, 11, 19, tzinfo=dt.UTC)


def test_close_time_wins_across_timeframes(tmp_path, monkeypatch):
    path = _research_db(tmp_path, [
        ("BTCUSDT", "1m", "2026-12-11 18:58:00", 110.0),  # close knowable at 18:59
        ("BTCUSDT", "1h", "2026-12-11 18:00:00", 100.0),  # close knowable at 19:00
    ])
    monkeypatch.setattr(trading_router, "_RESEARCH_DB", path)
    price, at, _ = trading_router._mark_fields(
        _Pos("BTCUSDT", "long", 1.0, 90.0),
        dt.datetime(2026, 12, 11, 19, tzinfo=dt.UTC),
    )
    assert price == 100.0
    assert at == dt.datetime(2026, 12, 11, 19, tzinfo=dt.UTC)


def test_future_4h_close_is_not_used_and_completed_close_survives(tmp_path, monkeypatch):
    path = _research_db(tmp_path, [
        ("BTCUSDT", "4h", "2026-12-15 20:00:00", 100.0),  # close knowable at 00:00
        ("BTCUSDT", "4h", "2026-12-16 00:00:00", 200.0),  # close knowable at 04:00
    ])
    monkeypatch.setattr(trading_router, "_RESEARCH_DB", path)
    price, at, _ = trading_router._mark_fields(
        _Pos("BTCUSDT", "long", 1.0, 90.0),
        dt.datetime(2026, 12, 16, 1, tzinfo=dt.UTC),
    )
    assert price == 100.0
    assert at == dt.datetime(2026, 12, 16, 0, tzinfo=dt.UTC)
    boundary = trading_router._mark_fields(
        _Pos("BTCUSDT", "long", 1.0, 90.0),
        dt.datetime(2026, 12, 16, 0, tzinfo=dt.UTC),
    )
    assert boundary[:2] == (100.0, dt.datetime(2026, 12, 16, 0, tzinfo=dt.UTC))


def test_mark_fields_short_profit_when_price_falls(tmp_path, monkeypatch):
    path = _research_db(tmp_path, [("BTCUSDT", "1h", "2026-12-11 18:00:00", 90.0)])
    monkeypatch.setattr(trading_router, "_RESEARCH_DB", path)
    _, _, upnl = trading_router._mark_fields(_Pos("BTCUSDT", "short", 3.0, 100.0), AS_OF)
    assert upnl == 30.0  # (90 - 100) x 3 x -1


def test_mark_fields_freshest_close_wins(tmp_path, monkeypatch):
    path = _research_db(
        tmp_path,
        [
            ("BTCUSDT", "1h", "2026-12-10 00:00:00", 50.0),
            ("BTCUSDT", "1h", "2026-12-11 18:00:00", 110.0),
        ],
    )
    monkeypatch.setattr(trading_router, "_RESEARCH_DB", path)
    price, _, _ = trading_router._mark_fields(_Pos("BTCUSDT", "long", 1.0, 100.0), AS_OF)
    assert price == 110.0


def test_missing_evidence_is_none_never_invented(tmp_path, monkeypatch):
    path = _research_db(tmp_path, [("ETHUSDT", "1h", "2026-12-11 18:00:00", 5.0)])
    monkeypatch.setattr(trading_router, "_RESEARCH_DB", path)
    price, at, upnl = trading_router._mark_fields(_Pos("xyz:SP500", "long", 1.0, 100.0), AS_OF)
    assert (price, at, upnl) == (None, None, None)


def test_missing_store_is_none(tmp_path, monkeypatch):
    monkeypatch.setattr(trading_router, "_RESEARCH_DB", tmp_path / "absent.db")
    assert trading_router._latest_mark("BTCUSDT", AS_OF) is None


def test_trading_research_db_env_selects_the_store(tmp_path, monkeypatch):
    path = _research_db(tmp_path, [("BTCUSDT", "1h", "2026-12-11 18:00:00", 110.0)])
    monkeypatch.setenv("TRADING_RESEARCH_DB", str(path))
    monkeypatch.setattr(trading_router, "_RESEARCH_DB", tmp_path / "absent.db")
    assert trading_router._research_db_path() == path
    assert trading_router._latest_mark("BTCUSDT", AS_OF)[0] == 110.0


def test_research_schema_indexes_latest_marks_by_symbol(tmp_path):
    from sqlalchemy import inspect

    from trading.models import init_schema, make_engine

    engine = make_engine(f"sqlite:///{tmp_path / 'research.db'}")
    init_schema(engine)
    indexes = {row["name"] for row in inspect(engine).get_indexes("candles")}
    assert "ix_candles_symbol_open_time" in indexes


def test_existing_research_stores_gain_the_symbol_time_index(tmp_path):
    from sqlalchemy import inspect, text

    from trading.models import init_schema, make_engine

    engine = make_engine(f"sqlite:///{tmp_path / 'research.db'}")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE candles (id INTEGER PRIMARY KEY, symbol VARCHAR(32) NOT NULL, "
            "timeframe VARCHAR(8) NOT NULL, open_time DATETIME NOT NULL, open FLOAT NOT NULL, "
            "high FLOAT NOT NULL, low FLOAT NOT NULL, close FLOAT NOT NULL, volume FLOAT NOT NULL)"
        ))
    init_schema(engine)
    indexes = {row["name"] for row in inspect(engine).get_indexes("candles")}
    assert "ix_candles_symbol_open_time" in indexes
