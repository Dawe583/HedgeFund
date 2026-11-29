import httpx
import numpy as np
import pytest

from scripts import hyperliquid_funding_spread as model


def tape():
    bars = model.WEEK // model.BAR
    prices = np.tile([100., 100., 100., 100., 1.], (2, bars, 1))
    rates = np.zeros((2, (2 * model.WEEK + model.BAR) // model.HOUR))
    return prices, rates


def test_off_grid_candle_is_a_pair_coverage_failure(monkeypatch):
    symbol = "xyz:NVDA"
    response = httpx.Response(200, json=[{"s": symbol, "i": "4h", "t": model.START + 1}],
                              request=httpx.Request("POST", model.INFO_URL))
    monkeypatch.setattr(httpx, "post", lambda *args, **kwargs: response)
    with pytest.raises(model.CoverageError, match="unexpected Hyperliquid candle identity or grid"):
        model.load(None, symbol)


def test_constant_prices_and_funding_reconcile_to_terminal_round_trip():
    prices, rates = tape()
    entry_hour = (model.WEEK + model.BAR) // model.HOUR
    rates[0, entry_hour:entry_hour + 3] = .001
    out = model.replay(prices, rates, np.array([.002, .003]), 0, 1)
    notional = model.CAPITAL / 2 / 1.003
    assert out["funding_usd"] == pytest.approx(2 * .001 * notional)
    assert out["fees_and_slippage_usd"] == pytest.approx(2 * (.002 + .003) * notional)
    assert out["basis_usd"] == 0
    assert model.CAPITAL * out["net_28_days"] == pytest.approx(
        out["funding_usd"] - out["fees_and_slippage_usd"])


def test_funding_rule_ignores_the_last_four_hours_and_cannot_short_spot():
    _, rates = tape()
    stop = model.WEEK // model.HOUR
    rates[0, stop:] = .99
    assert model.orientation(rates, 0, .005, False) == 0
    rates[1, :stop] = .001
    assert model.orientation(rates, 0, .005, False) == -1
    assert model.orientation(rates, 0, .005, True) == 0


@pytest.mark.parametrize("bar", [0, -1])
def test_fixed_hedge_rejects_untraded_entry_or_exit_bar(bar):
    prices, rates = tape()
    prices[1, bar, 4] = 0
    with pytest.raises(model.CoverageError, match="entry or exit bar"):
        model.replay(prices, rates, np.array([.002, .003]), 0, 1)


def test_wipe_ends_trading_and_reconciles_pnl():
    prices, rates = tape()
    prices = np.tile(prices, (1, 2, 1))
    rates = np.pad(rates, ((0, 0), (0, model.WEEK // model.HOUR)))
    prices[0, 2, 1] = 160.
    prices[1, 2, 2] = 75.
    out = model.replay(prices, rates, np.array([.003, .003]), 0, 2)
    assert out["wiped_legs"] == 1
    assert out["active_weeks"] == 1
    assert out["weekly_returns"][1] == 0
    assert out["adverse_drawdown"] > .5
    assert model.CAPITAL * out["net_28_days"] == pytest.approx(
        out["basis_usd"] - out["fees_and_slippage_usd"] + out["liquidation_adjustment_usd"])
