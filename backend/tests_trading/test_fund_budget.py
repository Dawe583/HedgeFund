import datetime as dt
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

from trading.desk.fund_budget import BOOKS, FundBudget, instrument_id
from trading.kernel import ExposureBook
from trading.risk_policy import DESK_RISK_BUDGET


@pytest.fixture
def books(tmp_path):
    paths = []
    for folder in BOOKS:
        path = tmp_path / folder / "hyperliquid-paper"
        path.mkdir(parents=True)
        paths.append(path)
        with closing(sqlite3.connect(path / "desk.db")) as db, db:
            db.execute("CREATE TABLE equity_points(id INTEGER PRIMARY KEY, bot, equity, ts)")
            db.execute("CREATE TABLE open_positions(id INTEGER PRIMARY KEY, symbol, qty, entry_price)")
            db.execute("INSERT INTO equity_points VALUES(1,'portfolio',100,?)", (dt.datetime.now(dt.UTC).isoformat(),))
    return paths


def admit(gate, amount, symbol="BTC"):
    return gate.verdict(ExposureBook(), instrument_id(symbol), amount, 100)


def test_concurrent_books_cannot_both_consume_the_remaining_budget(books):
    gates = [FundBudget(p, "same-bot", None) for p in books[:2]]
    barrier = Barrier(2)

    def request(gate):
        barrier.wait()
        return admit(gate, 400, "xyz:GOLD")

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(request, gates))
    assert results.count(None) == 1
    assert next(r for r in results if r)["reason"] == "fund_asset_class_budget"
    winner = results.index(None)
    assert admit(FundBudget(books[winner], "same-bot", None), 1)["reason"] == "fund_unresolved_entry"
    with closing(sqlite3.connect(books[winner] / "desk.db")) as db, db:
        db.execute("INSERT INTO open_positions VALUES(1,'xyz:GOLD',1,400)")
    gates[winner].committed()
    assert admit(gates[1 - winner], 200, "xyz:SILVER") is None
    assert admit(FundBudget(books[2], "other", None), 1, "xyz:GOLD")["reason"] == "fund_asset_class_budget"


def test_three_restarted_workers_preserve_single_unconfirmed_admission(books):
    def race():
        barrier = Barrier(3)

        def submit(path):
            gate = FundBudget(path, "worker", None)
            barrier.wait(timeout=10)
            return admit(gate, 400, "xyz:GOLD")

        with ThreadPoolExecutor(3) as workers:
            return list(workers.map(submit, books))

    first = race()
    assert first.count(None) == 1
    # No fill callback: simulate losing all process-local state after admission.
    restarted = race()
    assert restarted[first.index(None)]["reason"] == "fund_unresolved_entry"
    assert sum(result["reason"] == "fund_asset_class_budget" for result in restarted) == 2
    with closing(sqlite3.connect(books[0].parent / "paper_admissions.db")) as db:
        assert db.execute("SELECT count(*),sum(amount) FROM pending").fetchone() == (1, 400)


def test_cross_book_symbol_aliases_and_gross_are_not_netted(books):
    with closing(sqlite3.connect(books[0] / "desk.db")) as db, db:
        db.execute("INSERT INTO open_positions VALUES(1,'BTCUSDT',1,1400)")
    gate = FundBudget(books[1], "bot", None)
    assert admit(gate, 101)["reason"] == "fund_symbol_cap"
    assert admit(gate, 1001, "ETH")["reason"] == "fund_desk_gross_budget"
    assert admit(gate, 100) is None


def test_local_veto_precedes_reservation_and_missing_sidecar_blocks(books):
    class Refuse:
        def verdict(self, *args):
            return {"reason": "local_cap"}

    assert admit(FundBudget(books[0], "bot", Refuse()), 100)["reason"] == "local_cap"
    gate = FundBudget(books[0], "bot", None)
    assert admit(gate, 100) is None
    sidecar = books[0].parent / "paper_admissions.db"
    sidecar.rename(sidecar.with_suffix(".offline"))
    assert admit(gate, 1)["reason"] == "fund_evidence_unavailable"
    assert not sidecar.exists()


@pytest.mark.parametrize("offset", [-300, 300])
def test_unavailable_book_never_frees_budget(books, offset):
    gate = FundBudget(books[0], "bot", None)
    path = books[2] / "desk.db"
    with closing(sqlite3.connect(path)) as db, db:
        stamp = dt.datetime.now(dt.UTC) + dt.timedelta(seconds=offset)
        db.execute("UPDATE equity_points SET ts=?", (stamp.isoformat(),))
    assert admit(gate, 1)["reason"] == "fund_evidence_unavailable"
    path.rename(path.with_suffix(".offline"))
    assert admit(gate, 1)["reason"] == "fund_evidence_unavailable"
    assert not path.exists()


def test_same_book_contenders_leave_exactly_one_reservation(books):
    """The sidecar lock, not thread scheduling, decides the winner."""
    gate = FundBudget(books[0], "same-bot", None)
    barrier = Barrier(2)

    def request():
        barrier.wait()
        return admit(gate, 400, "xyz:GOLD")

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: request(), range(2)))
    assert results.count(None) == 1
    assert next(r for r in results if r)["reason"] == "fund_unresolved_entry"
    with closing(sqlite3.connect(books[0].parent / "paper_admissions.db")) as db:
        assert db.execute("SELECT folder,bot,amount FROM pending").fetchall() == [("data", "same-bot", 400)]


def test_corrupt_sidecar_fails_closed_and_is_never_repaired(books):
    """A corrupt reservation store must not stop the desk, and must not be re-DDLed
    into an empty table that reads as zero reserved notional."""
    sidecar = books[0].parent / "paper_admissions.db"
    garbage = b"\x00 definitely not a database"
    sidecar.write_bytes(garbage)
    gate = FundBudget(books[0], "bot", None)  # open positions stay managed
    assert admit(gate, 1)["reason"] == "fund_evidence_unavailable"
    assert sidecar.read_bytes() == garbage


def test_truncated_sidecar_is_never_read_as_zero_pending(books):
    """A crash between file creation and the table commit leaves a 0-byte DB."""
    sidecar = books[0].parent / "paper_admissions.db"
    sidecar.touch()
    gate = FundBudget(books[0], "bot", None)
    assert admit(gate, 1)["reason"] == "fund_evidence_unavailable"
    with closing(sqlite3.connect(sidecar)) as db:
        assert db.execute("SELECT name FROM sqlite_master").fetchall() == []


def test_double_release_and_re_admission_never_double_count(books):
    sidecar = books[0].parent / "paper_admissions.db"
    gate = FundBudget(books[0], "bot", None)
    assert admit(gate, 400, "xyz:GOLD") is None
    assert admit(gate, 400, "xyz:GOLD")["reason"] == "fund_unresolved_entry"
    FundBudget(books[1], "bot", None).committed()  # a foreign book releases nothing
    with closing(sqlite3.connect(sidecar)) as db:
        assert db.execute("SELECT folder,amount FROM pending").fetchall() == [("data", 400)]
    gate.committed()
    gate.committed()
    gate.committed()
    with closing(sqlite3.connect(sidecar)) as db:
        assert db.execute("SELECT count(*),sum(amount) FROM pending").fetchone() == (0, None)
    # Released once, the identity may reserve once more — never twice.
    assert admit(gate, 400, "xyz:GOLD") is None
    assert admit(gate, 400, "xyz:GOLD")["reason"] == "fund_unresolved_entry"


@pytest.mark.parametrize(
    "bad", [float("nan"), float("inf"), float("-inf"), -1.0, 0.0, None, "400", True]
)
def test_invalid_notional_is_refused_before_any_reservation(books, bad):
    class MustNotSee:
        def verdict(self, *args):
            raise AssertionError("an invalid notional reached the local budget")

    gate = FundBudget(books[0], "bot", MustNotSee())
    assert admit(gate, bad)["reason"] == "fund_invalid_notional"
    with closing(sqlite3.connect(books[0].parent / "paper_admissions.db")) as db:
        assert db.execute("SELECT count(*) FROM pending").fetchone() == (0,)


def test_desk_budget_refuses_unmeasurable_notional_and_book():
    """NaN compares False against every cap, so an unguarded boundary admits it."""
    empty = ExposureBook()
    for bad in (float("nan"), float("inf"), float("-inf"), -500.0, 0.0):
        veto = DESK_RISK_BUDGET.verdict(empty, "BTC-USD-PERP.HYPERLIQUID", bad, 1_000.0)
        assert veto["reason"] == "notional_nonpositive"
    for measured in (float("nan"), float("inf"), -100.0):
        poisoned = ExposureBook()
        poisoned.add("BTC-USD-PERP.HYPERLIQUID", "o1", measured)
        veto = DESK_RISK_BUDGET.verdict(poisoned, "BTC-USD-PERP.HYPERLIQUID", 1.0, 1_000.0)
        assert veto["reason"] == "exposure_unmeasurable"
