import json
import sqlite3
from contextlib import closing

import pandas as pd
import pytest

from trading import carry, validation
from trading.candidates import carry_candidates
from trading.search import OOS_SPLIT, ledger_append, open_ledger


def _tapes(rates, *, first=OOS_SPLIT):
    times = pd.date_range(first, periods=2 * len(rates) - 1, freq="4h")
    funding = pd.DataFrame({
        "funding_time": times[::2] + pd.Timedelta(milliseconds=5),
        "rate": rates,
        "mark_price": 100.0,
    })
    candles = pd.DataFrame({"open": 100.0, "close": 100.0}, index=times)
    return funding, candles.copy(), candles


def test_venue_jitter_does_not_defer_entry_or_last_settlement():
    funding, perp, spot = _tapes([0.01, 0.002, -0.003])
    perp.loc[perp.index[1:], "close"] = 110.0
    result = carry.run_carry_book(funding, perp, spot.tz_convert("America/New_York"),
                                  regime_n=None, band=0.0)

    assert result.settlement_bars.tolist() == perp.index[::2].tolist()
    assert result.pos_bars.tolist() == [-1] * 5
    assert result.increments == pytest.approx([-2 * carry.LEG_COST, -0.1, 0.002, 0.0, -0.003])
    assert result.funding_capture.tolist() == [0.002, -0.003]


@pytest.mark.parametrize("mark", [100.0, 0.0, float("inf"), None, "legacy-schema"])
def test_evaluator_requires_valid_marks_and_counts_both_venue_opens(tmp_path, mark):
    funding, perp, _ = _tapes([0.0] * 3)
    db = tmp_path / "research.db"
    with closing(sqlite3.connect(db)) as tapes, tapes:
        tapes.execute("CREATE TABLE candles (symbol, timeframe, venue, open_time, open, close)")
        tapes.execute("CREATE TABLE funding_rates (symbol, venue, funding_time, rate, mark_price)")
        tapes.executemany(
            "INSERT INTO funding_rates VALUES (?, ?, ?, ?, ?)",
            [("BTCUSDT", "binance-usdm", str(t), r, mark if i == 1 else 100.0)
             for i, (t, r) in enumerate(zip(funding["funding_time"], funding["rate"]))],
        )
        tapes.executemany(
            "INSERT INTO funding_rates VALUES (?, ?, ?, ?, ?)",
            [("BTCUSDT", "hyperliquid", str(t), 999.0, 50.0)
             for t in funding["funding_time"]],
        )
        if mark == "legacy-schema":
            tapes.execute("ALTER TABLE funding_rates DROP COLUMN mark_price")
        for venue, close in [("binance-usdm", 115.0), ("binance", 105.0)]:
            tapes.executemany(
                "INSERT INTO candles VALUES (?, ?, ?, ?, ?, ?)",
                [("BTCUSDT", "4h", venue, str(t), 100.0 if i == 0 else close, close)
                 for i, t in enumerate(perp.index)],
            )
    ledger = open_ledger(":memory:")
    row = carry.evaluate_carry_candidate(ledger, carry_candidates()[-1], phase="B",
                                         research_db=str(db), seed=42, symbol="BTCUSDT")
    ledger.close()

    if mark == 100.0:
        diagnostics = next(reason for reason in json.loads(row["reasons_json"]) if reason.startswith("diagnostics: "))
        assert json.loads(diagnostics.removeprefix("diagnostics: "))["total_return_pct"] == pytest.approx(-10.17)
    else:
        assert row["verdict"] == "untestable"
        assert "finite, positive mark" in row["reasons_json"]


def test_regime_acts_on_previous_rates_and_exit_still_accrues_funding():
    funding, perp, spot = _tapes([0.002, 0.002, 0.002, -0.020, 0.030])
    perp.loc[perp.index[6:], ["open", "close"]] = [[110, 121], [121, 121], [133.1, 150]]
    spot.loc[spot.index[6:], ["open", "close"]] = [[90, 94.5], [94.5, 94.5], [94.5, 80]]
    result = carry.run_carry_book(funding, perp, spot, regime_n=3, band=0.001)

    assert result.pos_bars.tolist() == [0, 0, 0, 0, 0, 0, -1, -1, 0]
    # No exposure to the gap before entry; no exposure to the candle after exit.
    assert result.increments[6:] == pytest.approx([
        -0.05 - 2 * carry.LEG_COST, 0, -0.1 + 0.03 - 2 * carry.LEG_COST,
    ])
    assert result.funding_capture.tolist() == [0.03]
    assert result.transitions == 2


@pytest.mark.parametrize("issue", [
    "missing", "duplicate", "off-schedule", "unordered", "invalid-rate", "candle-gap", "invalid-open", "missing-open",
])
def test_uncertifiable_tape_never_invents_settlements_or_bars(issue):
    funding, perp, spot = _tapes([0.001] * 3)
    if issue == "missing":
        funding = funding.drop(index=1)
    elif issue == "duplicate":
        duplicate = funding.iloc[[1]].assign(funding_time=funding.loc[1, "funding_time"] + pd.Timedelta(milliseconds=1))
        funding = pd.concat([funding.iloc[:2], duplicate, funding.iloc[2:]])
    elif issue == "off-schedule":
        funding.loc[1, "funding_time"] += pd.Timedelta(hours=4)
    elif issue == "unordered":
        funding = funding.iloc[::-1]
    elif issue == "invalid-rate":
        funding.loc[1, "rate"] = float("nan")
    elif issue == "candle-gap":
        spot = spot.drop(index=spot.index[1])
    elif issue == "invalid-open":
        spot.loc[spot.index[0], "open"] = float("nan")
    elif issue == "missing-open":
        spot = spot.drop(columns="open")

    with pytest.raises(carry.CarryTapeError):
        carry.run_carry_book(funding, perp, spot, regime_n=None, band=0.0)


def test_phase_uses_aligned_settlements_and_requires_a_matching_model(monkeypatch):
    funding, perp, spot = _tapes([0.001] * 3)
    monkeypatch.setattr(carry, "_load_tapes", lambda *_: (funding, perp, spot))
    monkeypatch.setattr(carry, "ACCRUAL_FLOOR", 3)
    monkeypatch.setattr(validation, "bootstrap_sharpe_ci", lambda *_a, **_k: {
        "observed_sharpe": 3.0, "ci_lower": 2.0, "min_detectable_sharpe": 1.0,
    })
    monkeypatch.setattr(validation, "walk_forward_analysis", lambda *_a, **_k: {
        "profitable_windows": 5, "n_windows": 5,
    })
    candidate = carry_candidates()[-1]
    conn = open_ledger(":memory:")
    legacy = {
        "ts": str(OOS_SPLIT), "family": candidate.family, "candidate": candidate.name,
        "symbol": "BTCUSDT", "timeframe": "4h", "phase": "A", "verdict": "validated",
        "params_json": json.dumps(candidate.params, sort_keys=True), "sharpe": 3.0,
        "venue": "binance-usdm+binance-spot", "power_label": "annualized bootstrap-v1 legacy",
        "seed": 42, "rails": "n/a", "reasons_json": "[]",
    }
    ledger_append(conn, legacy)
    for pre_mark_model in ("scheduled-8h-v1", "scheduled-8h-open-fills-v2"):
        ledger_append(conn, {**legacy, "params_json": json.dumps({
            **candidate.params, "settlement_model": pre_mark_model,
        }, sort_keys=True)})

    def run_phase():
        return carry.evaluate_carry_candidate(conn, candidate, phase="B", research_db="unused",
                                              seed=42, symbol="BTCUSDT")

    first = run_phase()
    assert first["verdict"] == "untestable"
    assert "no compatible phase-A pass" in first["reasons_json"]
    assert first["trades_n"] == 1
    diagnostics = next(reason for reason in json.loads(first["reasons_json"]) if reason.startswith("diagnostics: "))
    assert json.loads(diagnostics.removeprefix("diagnostics: "))["accrual_events"] == 3
    ledger_append(conn, {**legacy, "params_json": first["params_json"]})
    assert run_phase()["verdict"] == "validated"
    conn.close()


def test_invalid_tape_is_ledgered_as_untestable(monkeypatch):
    funding, perp, spot = _tapes([0.001] * 3)
    monkeypatch.setattr(carry, "_load_tapes", lambda *_: (funding.iloc[1:], perp, spot))
    conn = open_ledger(":memory:")
    row = carry.evaluate_carry_candidate(conn, carry_candidates()[-1], phase="B",
                                         research_db="unused", seed=42, symbol="BTCUSDT")

    recorded = conn.execute("SELECT verdict, sharpe FROM search_ledger WHERE id = ?", (row["id"],)).fetchone()
    assert recorded == ("untestable", None)
    assert "exactly once" in row["reasons_json"]
    conn.close()


def test_phase_a_only_requires_in_sample_coverage(monkeypatch):
    funding, perp, spot = _tapes([0.001] * 5, first=OOS_SPLIT - pd.Timedelta(hours=16))
    monkeypatch.setattr(carry, "CERTIFIABLE_FUNDING_START", spot.index[0])
    monkeypatch.setattr(carry, "_load_tapes", lambda *_: (funding.drop(index=2), perp, spot))
    conn = open_ledger(":memory:")
    candidate = carry_candidates()[-1]
    kwargs = {"research_db": "unused", "seed": 42, "symbol": "BTCUSDT"}

    phase_a = carry.evaluate_carry_candidate(conn, candidate, phase="A", **kwargs)
    phase_b = carry.evaluate_carry_candidate(conn, candidate, phase="B", **kwargs)

    assert phase_a["data_rows"] == 4
    assert pd.Timestamp(phase_a["data_end"]) < OOS_SPLIT
    assert phase_b["verdict"] == "untestable"
    assert "exactly once" in phase_b["reasons_json"]
    conn.close()


@pytest.mark.parametrize("missing_bar", [0, 3])
def test_phase_a_rejects_missing_boundary_candle(monkeypatch, missing_bar):
    funding, perp, spot = _tapes([0.001] * 5, first=OOS_SPLIT - pd.Timedelta(hours=16))
    monkeypatch.setattr(carry, "CERTIFIABLE_FUNDING_START", spot.index[0])
    monkeypatch.setattr(carry, "_load_tapes", lambda *_: (funding, perp, spot.drop(spot.index[missing_bar])))
    conn = open_ledger(":memory:")
    row = carry.evaluate_carry_candidate(conn, carry_candidates()[-1], phase="A",
                                         research_db="unused", seed=42, symbol="BTCUSDT")

    assert row["verdict"] == "untestable"
    assert "declared phase A window" in row["reasons_json"]
    conn.close()
