"""Cross-book marked risk over HTTP, and the equity-curve exporter.

Nothing here is a wealth figure. Gross and net are marked exposure across the
three paper books, pending is reserved notional reported beside it, and the
exporter's gaps are hours a book never printed in — null, never a carried
value. The endpoint and the exporter both open books read-only, so a query may
not leave a database behind.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from app.routers import overview

ROOT = Path(__file__).resolve().parents[2]
EXPORTER = ROOT / "scripts" / "export_equity_curves.py"


def _exporter():
    spec = importlib.util.spec_from_file_location("export_equity_curves", EXPORTER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _layout(root: Path) -> dict[str, Path]:
    """The three-book layout the router reads, rooted at a throwaway directory."""
    return {
        "main": root / "data" / "hyperliquid-paper" / "desk.db",
        "crypto": root / "data-crypto" / "hyperliquid-paper" / "desk.db",
        "tradflow": root / "data-tradflow" / "hyperliquid-paper" / "desk.db",
        "pending": root / "data" / "paper_admissions.db",
    }


def _desk(path: Path, rows=()) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("create table open_positions (id integer primary key, bot text, symbol text,"
                   " side text, qty real, entry_price real, opened_at text)")
        db.executemany("insert into open_positions (bot,symbol,side,qty,entry_price,opened_at)"
                       " values ('scalp',?,?,?,?,?)", rows)
    return path


def _sidecar(path: Path, rows=()) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("create table pending (folder text, bot text, instrument text not null,"
                   " amount real not null, primary key(folder,bot))")
        db.executemany("insert into pending values (?,?,?,?)", rows)
    return path


def _opened(hours: int = 2) -> str:
    return (dt.datetime.now(dt.UTC) - dt.timedelta(hours=hours)).isoformat()


def test_absent_books_are_unavailable_never_flat(client, tmp_path, monkeypatch):
    root = tmp_path / "desk-root"
    monkeypatch.setenv("TRADING_DATA_DIR", str(root / "data"))

    body = client.get("/api/overview/marked-risk").json()

    assert body["available"] is False
    assert (body["gross"], body["net"], body["pending_notional"]) == (None, None, None)
    assert body["observed_by_symbol"] == {}
    assert body["books"] == {"main": "unavailable", "crypto": "unavailable", "tradflow": "unavailable"}
    assert "book_set_incomplete" in body["issues"]
    assert body["currency"]
    assert not root.exists()  # read-only: no database, table or directory was created


def test_gross_is_marked_exposure_never_netted_and_pending_stays_beside_it(client, tmp_path, monkeypatch):
    root = tmp_path / "desk-root"
    layout = _layout(root)
    opened = _opened()
    _desk(layout["main"], [("BTCUSDT", "long", 2.0, 90.0, opened), ("ETH", "long", 1.0, 40.0, opened)])
    _desk(layout["crypto"], [("BTC", "short", 2.0, 110.0, opened)])
    _desk(layout["tradflow"])
    _sidecar(layout["pending"], [("data", "scalp", "BTC-USD-PERP.HYPERLIQUID", 15.0),
                                 ("data-crypto", "scalp", "BTC-USD-PERP.HYPERLIQUID", 10.0)])
    monkeypatch.setenv("TRADING_DATA_DIR", str(root / "data"))
    marks = {"BTC-USD": (100.0, None), "ETH-USD": (50.0, None)}
    monkeypatch.setattr(
        overview, "_paper_mark",
        lambda symbol, now: (marks[symbol][0], now - 60) if symbol in marks else None,
    )
    before = sorted(path.relative_to(root) for path in root.rglob("*"))

    body = client.get("/api/overview/marked-risk").json()

    # One coin held long in main and short in crypto: gross keeps both sides.
    assert (body["gross"], body["net"]) == (450.0, 50.0)
    assert body["observed_by_symbol"]["BTC-USD-PERP.HYPERLIQUID"] == {
        "gross": 400.0, "net": 0.0, "books": ["crypto", "main"],
    }
    # Reserved notional is reported beside the exposure, never added into it.
    assert body["pending_notional"] == 25.0
    assert [(row["book"], row["notional"]) for row in body["pending"]] == [
        ("crypto", 10.0), ("main", 15.0),
    ]
    assert (body["available"], body["issues"]) == (True, [])
    assert sorted(path.relative_to(root) for path in root.rglob("*")) == before


def test_a_position_without_a_mark_is_a_hole_not_a_zero(client, tmp_path, monkeypatch):
    root = tmp_path / "desk-root"
    layout = _layout(root)
    _desk(layout["main"], [("BTC", "long", 2.0, 90.0, _opened())])
    _desk(layout["crypto"])
    _desk(layout["tradflow"], [("SOL", "long", 3.0, 20.0, _opened())])
    _sidecar(layout["pending"])
    monkeypatch.setenv("TRADING_DATA_DIR", str(root / "data"))
    monkeypatch.setattr(
        overview, "_paper_mark",
        lambda symbol, now: (100.0, now - 60) if symbol == "BTC-USD" else None,
    )

    body = client.get("/api/overview/marked-risk").json()

    assert (body["gross"], body["net"]) == (None, None)
    assert body["available"] is False
    assert "tradflow:SOL-USD-PERP.HYPERLIQUID:mark_missing" in body["issues"]
    # What could be priced is still shown; what could not is named, not zeroed.
    assert body["observed_by_symbol"]["BTC-USD-PERP.HYPERLIQUID"]["gross"] == 200.0
    assert body["pending_notional"] == 0.0  # an empty sidecar is a measured zero


def _equity_db(path: Path, points) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("create table equity_points (id integer primary key, bot text, ts text, equity real)")
        db.executemany("insert into equity_points (bot,ts,equity) values ('portfolio',?,?)", points)
    return path


def test_the_exporter_aligns_on_an_hourly_grid_and_leaves_gaps_null(tmp_path):
    main = _equity_db(tmp_path / "main.db", [
        ("2026-12-13 00:10:00.000000", 100.0),  # naive, as the engine stores it
        ("2026-12-13 00:50:00.000000", 101.0),  # the hour's last print is its value
        ("2026-12-13 01:10:00.000000", None),   # unreadable equity is not an observation
        ("2026-12-13 02:05:00.000000", 103.0),
    ])
    crypto = _equity_db(tmp_path / "crypto.db", [
        ("2026-12-13T00:30:00+00:00", 50.0),
        ("2026-12-13T01:30:00+00:00", 51.0),
    ])
    out = tmp_path / "curves.json"

    code = _exporter().main(
        ["--book", f"main={main}", "--book", f"crypto={crypto}", "--out", str(out)]
    )

    assert code == 0
    report = json.loads(out.read_text())
    assert report["grid"] == [
        "2026-12-13T00:00:00+00:00", "2026-12-13T01:00:00+00:00", "2026-12-13T02:00:00+00:00",
    ]
    # A book that did not print in an hour is null there, never carried forward.
    assert report["series"]["main"] == [101.0, None, 103.0]
    assert report["series"]["crypto"] == [50.0, 51.0, None]
    assert report["gaps"]["main"] == [
        {"from": "2026-12-13T01:00:00+00:00", "to": "2026-12-13T01:00:00+00:00", "hours": 1},
    ]
    assert report["gaps"]["crypto"] == [
        {"from": "2026-12-13T02:00:00+00:00", "to": "2026-12-13T02:00:00+00:00", "hours": 1},
    ]
    assert report["alignment"]["interval_seconds"] == 3600
    assert report["alignment"]["hours"] == 3
    assert "never carried forward" in report["alignment"]["rule"]
    assert report["books"]["main"]["source"] == str(main.resolve())
    assert report["books"]["main"]["points_read"] == 4
    assert report["books"]["main"]["points_rejected"] == 1
    assert (report["books"]["main"]["hours_observed"], report["books"]["main"]["hours_missing"]) == (2, 1)


def test_the_exporter_refuses_a_book_it_cannot_read(tmp_path):
    absent = tmp_path / "absent.db"
    out = tmp_path / "curves.json"

    code = _exporter().main(["--book", f"main={absent}", "--out", str(out)])

    assert code == 2
    assert not out.exists()
    assert not absent.exists()  # read-only, so naming it cannot create it
