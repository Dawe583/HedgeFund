import unittest
from dataclasses import replace
from decimal import Decimal

from scripts.compare_l2_fills import Event, compare


class FillComparisonTests(unittest.TestCase):
    def setUp(self):
        self.before = 1_700_000_000_000_000_000
        self.events = [
            Event(self.before, "snapshot", "bid", 99999, 3),
            Event(self.before, "snapshot", "ask", 100001, 10),
            Event(self.before + 1_000_000, "trade", "sell", 99999, 20),
            Event(self.before + 2_000_000, "depth", "bid", 99999, 5),
        ]

    def test_compares_taker_and_resting_orders_on_same_events(self):
        report = compare(self.events, lots=2)
        for venue in ("nautilus", "hftbacktest"):
            self.assertEqual(report["marketable"][venue]["filled_lots"], 2)
            self.assertEqual(report["marketable"][venue]["average_price_usdt"], 10000.1)
            self.assertEqual(report["resting"][venue]["filled_lots"], 2)
            self.assertEqual(report["resting"][venue]["average_price_usdt"], 9999.9)

    def test_rejects_same_time_as_snapshot_and_unrealistic_order_size(self):
        self.events[2] = Event(self.before, "trade", "sell", 99999, 20)
        with self.assertRaisesRegex(ValueError, "strictly before"):
            compare(self.events, lots=2)
        self.events[2] = Event(self.before + 1_000_000, "trade", "sell", 99999, 20)
        with self.assertRaisesRegex(ValueError, "displayed ask"):
            compare(self.events, lots=11)

    def test_reports_an_unfilled_resting_probe_without_a_fill_price(self):
        self.events[2] = Event(self.before + 1_000_000, "trade", "sell", 99999, 1)
        report = compare(self.events, lots=2)
        for venue in ("nautilus", "hftbacktest"):
            self.assertEqual(report["resting"][venue], {
                "filled_lots": 0, "average_price_usdt": None,
            })

    def test_counts_hft_partials_even_without_a_terminal_fill(self):
        self.events[2] = Event(self.before + 1_000_000, "trade", "sell", 99999, 4)
        resting = compare(self.events, lots=2)["resting"]["hftbacktest"]
        self.assertEqual(resting["filled_lots"], 1)
        self.assertEqual(resting["average_price_usdt"], 9999.9)

    def test_ignores_empty_snapshot_levels_instead_of_using_them_as_quotes(self):
        self.events.insert(1, Event(self.before, "snapshot", "bid", 100010, 0))
        self.assertEqual(compare(self.events, lots=2)["resting"]["limit_usdt"], 9999.9)

    def test_runs_both_simulators_on_declared_cent_ticks(self):
        events = [replace(row, ticks=row.ticks + 900_000) for row in self.events]
        report = compare(events, lots=2, tick=Decimal("0.01"))
        for venue in ("nautilus", "hftbacktest"):
            self.assertEqual(report["marketable"][venue]["average_price_usdt"], 10000.01)
            self.assertEqual(report["resting"][venue]["average_price_usdt"], 9999.99)
