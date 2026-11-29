import json

import httpx
import numpy as np
import pytest

from scripts import hyperliquid_leverage as replay


def tape(days, price=100.):
    return replay.Tape(np.arange(days * 6) * replay.BAR,
                       np.tile([price, price, price, price, 100.], (days * 6, 1)),
                       np.zeros((days * 6, 4)))


@pytest.mark.parametrize("rule", replay.RULES)
def test_future_bars_and_same_day_prices_do_not_affect_target(rule):
    original = tape(32)
    original.ohlcv[: 29 * 6, 3] = np.repeat(np.arange(100, 129), 6)
    late = 29 * 6
    expected = replay.targets(original, rule)
    original.ohlcv[late:, 3] = 1_000.
    actual = replay.targets(original, rule)
    np.testing.assert_array_equal(expected[: late + 6], actual[: late + 6])
    assert np.all(actual[0::6] == 0)
    assert actual[late + 1] == (-1 if rule == "reversion" else 1)


def test_reversal_cost_sizes_against_remaining_capital():
    target, cost = replay.resize(100, 120, -3, .005)
    assert target == pytest.approx(-3 * (100 - cost))
    assert cost == pytest.approx((120 - target) * .005)


@pytest.mark.parametrize("side", [1., -1.])
def test_funding_is_paid_by_carried_size_and_costs_include_terminal_exit(side):
    source = tape(1)
    source.funding[1, :2] = [.02, .01]
    source.funding[2, 0] = .03
    signal = np.zeros(6)
    signal[1] = side
    sleeve = replay.replay(source, signal, 0, 100., 2, .001)
    notional = 200 / 1.002
    assert sleeve.funding == pytest.approx(-side * notional * .04)
    assert sleeve.costs == pytest.approx(notional * .002)
    assert sleeve.marks[-1, -1] == pytest.approx(100 + sleeve.funding - sleeve.costs)
    assert not sleeve.wiped


@pytest.mark.parametrize(("side", "price_field", "price"), [(1., 2, 80.), (-1., 1, 120.)])
def test_adverse_intrabar_margin_wipe_is_absorbing(side, price_field, price):
    source = tape(2)
    source.ohlcv[2, price_field] = price
    signal = np.zeros(len(source.time))
    signal[1::6] = side
    sleeve = replay.replay(source, signal, 0, 1_000., 5, .001)
    assert sleeve.wiped
    assert sleeve.marks[2, -1] == 0
    assert not sleeve.marks[3:].any()
    assert not sleeve.worst[2:].any()


def test_history_retries_rate_limit_but_fails_closed_on_missing_funding(monkeypatch):
    body = [{"s": "xyz:GOLD", "i": "4h", "t": 0, "T": replay.BAR - 1,
             "o": "100", "h": "101", "l": "99", "c": "100", "v": "500"}]
    waits = []
    candle_attempts = 0
    monkeypatch.setattr(replay.time, "sleep", waits.append)

    def request(req):
        nonlocal candle_attempts
        data = json.loads(req.content)
        assert req.url.path == "/info"
        if data["type"] == "candleSnapshot":
            assert data["req"]["coin"] == "xyz:GOLD"
            candle_attempts += 1
            if candle_attempts == 1:
                return httpx.Response(429, headers={"Retry-After": "20"})
            return httpx.Response(200, json=body)
        return httpx.Response(200, json=[
            {"time": h * replay.HOUR + 10, "coin": "xyz:GOLD", "fundingRate": "0.001"}
            for h in range(3)
        ])

    with httpx.Client(transport=httpx.MockTransport(request)) as client:
        with pytest.raises(ValueError, match="missing funding at 1970-01-01T03:00"):
            replay.fetch_tape(client, "xyz:GOLD", 0, replay.BAR)
    assert waits == [20]


def test_ruin_frequency_includes_starting_peak():
    assert replay.ruin_frequency(np.zeros(10), 7) == 0
    assert replay.ruin_frequency(np.full(10, -.50), 7) == 1


def test_opening_funding_credit_does_not_create_a_false_drawdown():
    source = tape(31)
    source.funding[2, 0] = -.10
    signals = np.zeros(len(source.time))
    signals[1::6] = 1
    sleeve = replay.replay(source, signals, 0, replay.CAPITAL, 1, 0)
    summary = replay.summarize(source.time, [sleeve])
    assert summary["net"] == pytest.approx(.1)
    assert summary["adverse_drawdown"] == pytest.approx(0)


def test_holdout_refuses_unfrozen_inputs_before_fetching(monkeypatch):
    def unexpected(*args):
        pytest.fail("queried the holdout before verifying the development lock")

    monkeypatch.setattr(replay, "fetch_tape", unexpected)
    with pytest.raises(ValueError, match="registered development selection"):
        replay.run("holdout", {})


def test_registered_lock_rejects_substituted_winner(monkeypatch):
    sealed = {"window": ["a", "b"], "selected": "trend-1x", "source_sha256": {"BTC": "original"}}
    monkeypatch.setattr(replay, "REGISTERED_SELECTION_SHA256", replay.digest(sealed))
    lock = sealed | {"phase": "development", "code_sha256": "current"}
    replay.verify_lock(lock, "current")
    with pytest.raises(ValueError, match="registered development selection"):
        replay.verify_lock(lock | {"selected": "trend-5x"}, "current")


def test_revised_overlap_refuses_holdout():
    holdout = tape(2)
    lock = {"source_sha256": {"BTC": tape(1).digest()}}
    replay.verify_overlap({"BTC": holdout}, lock, replay.DAY)
    holdout.ohlcv[0, 0] += 1
    with pytest.raises(ValueError, match="warm-up does not match"):
        replay.verify_overlap({"BTC": holdout}, lock, replay.DAY)


def test_select_excludes_drawdown_and_wipes_and_prefers_less_leverage():
    rows = {f"{rule}-{lev}x": {"stress": {
        "geometric_month": .02, "adverse_drawdown": .05, "wiped_sleeves": 0,
    }} for rule in replay.RULES for lev in replay.LEVERAGE}
    rows["trend-3x"]["stress"].update(geometric_month=.2, adverse_drawdown=.26)
    rows["trend-5x"]["stress"].update(geometric_month=.3, wiped_sleeves=1)
    rows["breakout-1x"]["stress"].update(geometric_month=.03)
    rows["breakout-2x"]["stress"].update(geometric_month=.03)
    assert replay.select(rows) == "breakout-1x"
