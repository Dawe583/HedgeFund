import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import build as portal


class VoidedVerdictsTest(unittest.TestCase):
    def test_legacy_carry_cannot_count_alongside_new_results(self):
        rows = [
            {"id": 245, "family": "F7-example"},
            {"id": 683, "family": "L-carry", "verdict": "validated", "params_json": '{"regime_n": 21}'},
            {"id": 900, "family": "L-carry", "verdict": "rejected", "params_json": '{"settlement_model": "scheduled-8h-v1"}'},
            {"id": 901, "family": "other", "params_json": "{}"},
            {"id": 902, "family": "L-carry", "verdict": "error", "params_json": '{"regime_n": 21}'},
            {"id": 903, "family": "L-carry", "verdict": "validated",
             "params_json": '{"settlement_model": "scheduled-8h-open-fills-v2"}'},
            {"id": 904, "family": "L-carry", "verdict": "validated",
             "params_json": '{"settlement_model": "scheduled-8h-open-fills-marked-v3"}'},
        ]
        self.assertEqual(portal.voided_ids(rows), {245, 683, 900, 903})

    def test_scoreboard_stays_pending_when_only_carry_errors_remain(self):
        row = {
            "id": 683, "family": "L-carry", "candidate": "l-carry-alwayson",
            "symbol": "BTCUSDT", "phase": "A", "verdict": "validated",
            "wf_total": None, "sharpe": None, "permutation_p": None, "trades_n": None,
        }
        rows = [row, {**row, "id": 900, "verdict": "error"}]
        with TemporaryDirectory() as tmp:
            out = Path(tmp)
            with patch.multiple(portal, DOCS=out / "empty", OUT=out), patch.object(portal, "ledger_rows", return_value=rows):
                portal.build()
            self.assertIn(
                '<td>L-carry</td><td>2</td><td>0</td><td><span class="warn">corrected run pending</span>',
                (out / "index.html").read_text(),
            )
