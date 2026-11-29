import unittest

from build import voided_ids


class VoidedVerdictsTest(unittest.TestCase):
    def test_legacy_carry_cannot_count_alongside_new_results(self):
        rows = [
            {"id": 245, "family": "F7-example"},
            {"id": 683, "family": "L-carry", "verdict": "validated", "params_json": '{"regime_n": 21}'},
            {"id": 900, "family": "L-carry", "verdict": "rejected", "params_json": '{"settlement_model": "scheduled-8h-v1"}'},
            {"id": 901, "family": "other", "params_json": "{}"},
            {"id": 902, "family": "L-carry", "verdict": "error", "params_json": '{"regime_n": 21}'},
        ]
        self.assertEqual(voided_ids(rows), {245, 683})
