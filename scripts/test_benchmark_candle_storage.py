import sqlite3
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.benchmark_candle_storage import benchmark


class CandleBenchmarkTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.db = Path(scratch.name) / "frozen tape #1.db"
        with closing(sqlite3.connect(self.db)) as con, con:
            con.execute(
                "CREATE TABLE candles (venue TEXT, timeframe TEXT, symbol TEXT, instrument_type TEXT, "
                "open_time TEXT, open REAL, high REAL, low REAL, close REAL, volume REAL)"
            )
            con.executemany(
                "INSERT INTO candles VALUES (?, '1m', ?, ?, ?, 1, 2, 1, 2, 100)",
                [
                    ("binance", "BTCUSDT", "spot", "2024-01-31 23:59:00.000000"),
                    ("binance", "ETHUSDT", "", "2024-02-01 00:00:00.000000"),
                    ("binance", "BTCUSDT", "spot", "2024-02-01 00:00:00.000000"),
                    ("binance-usdm", "BTCUSDT", "perp", "2024-02-01 00:00:00.000000"),
                    ("binance", "BTCUSDT", "spot", "2024-02-02 00:00:00.000000"),
                ],
            )

    def run_benchmark(self, symbol="BTCUSDT", venue="binance"):
        return benchmark(self.db, venue, "1m", date(2024, 1, 31), date(2024, 2, 2), symbol, 2)

    def test_read_only_and_exact_across_month_boundary(self):
        original = self.db.read_bytes()
        report = self.run_benchmark()
        self.assertEqual(report["rows"], 3)
        self.assertEqual(report["parquet_files"], 2)
        self.assertTrue(report["sqlite_query_plan"]["broad_summary"])
        self.assertTrue(report["sqlite_query_plan"]["narrow_replay"])
        self.assertEqual(report["rows_sha256"], self.run_benchmark()["rows_sha256"])
        self.assertEqual(self.db.read_bytes(), original)

    def test_missing_scope_or_replay_fails(self):
        with self.assertRaisesRegex(ValueError, "no source candles"):
            self.run_benchmark(venue="unknown")
        with self.assertRaisesRegex(ValueError, "empty or different"):
            self.run_benchmark(symbol="UNKNOWN")

    def test_does_not_create_missing_database(self):
        self.db = self.db.with_name("missing.db")
        with self.assertRaises(sqlite3.OperationalError):
            self.run_benchmark()
        self.assertFalse(self.db.exists())
