"""Tests for centralized asset-class risk policy, modest leverage bounds,
registry/validation/desk parity, and Trading API exposure."""

from __future__ import annotations

import json
import math
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.main import app
from app.routers.trading import get_trading_db
from trading.backtest.engine import BTConfig
from trading.desk.runner import resolve_roster_specs
from trading.models import BacktestRun, BacktestValidation, init_schema
from trading.registry import (
    TransitionRefused,
    register_version,
    roster,
    transition,
)
from trading.risk_policy import (
    ASSET_CLASS_COMMODITY,
    ASSET_CLASS_CRYPTO,
    ASSET_CLASS_EQUITY,
    RISK_PROFILES,
    classify_asset_class,
    resolve_risk_config,
    risk_policy_summary,
    version_risk_summary,
)
from trading.research import STRATEGIES

ScalpTrendStrategy = STRATEGIES["scalp"]["cls"]


def _make_session():
    engine = create_engine("sqlite:///:memory:", future=True)
    init_schema(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)()


def _seed_validation(
    session,
    *,
    strategy_key: str,
    symbol: str,
    timeframe: str,
    params: dict,
    passed: bool = True,
    risk_profile: str | None = None,
    approved_leverage: float | None = None,
) -> BacktestValidation:
    run = BacktestRun(
        bot=f"{strategy_key}-test",
        strategy=strategy_key,
        symbol=symbol,
        timeframe=timeframe,
        params_json=json.dumps(params, sort_keys=True),
        trades_n=45,
        win_rate=0.55,
        profit_factor=1.6,
        sharpe=1.4,
        max_dd_pct=9.0,
        total_return_pct=22.0,
    )
    session.add(run)
    session.flush()
    payload: dict = {"passed": passed}
    if risk_profile is not None or approved_leverage is not None:
        payload["risk_policy"] = {
            "declared": risk_profile is not None,
            "risk_profile": risk_profile,
            "approved_leverage": approved_leverage,
        }
    val = BacktestValidation(
        bot=strategy_key,
        symbol=symbol,
        timeframe=timeframe,
        strategy=strategy_key,
        params_json=json.dumps(params, sort_keys=True),
        seed=42,
        data_source="binance",
        data_rows=2000,
        data_start="2025-01-01T00:00:00Z",
        data_end="2026-01-01T00:00:00Z",
        trades_n=45,
        verdict="validated" if passed else "rejected",
        reasons_json=json.dumps([] if passed else ["gate_failed"]),
        validation_json=json.dumps(payload),
        run_id=run.id,
    )
    session.add(val)
    session.flush()
    return val


def test_classify_asset_class_handles_crypto_equity_commodity_and_unknown():
    assert classify_asset_class("BTCUSDT") == ASSET_CLASS_CRYPTO
    assert classify_asset_class("ETH/USDT") == ASSET_CLASS_CRYPTO
    assert classify_asset_class("hyperliquid:SOL-PERP") == ASSET_CLASS_CRYPTO
    assert classify_asset_class("BTC-USD") == ASSET_CLASS_CRYPTO
    assert classify_asset_class("SPY") == ASSET_CLASS_EQUITY
    assert classify_asset_class("QQQ") == ASSET_CLASS_EQUITY
    assert classify_asset_class("GLD") == ASSET_CLASS_COMMODITY
    assert classify_asset_class("XAUUSD") == ASSET_CLASS_COMMODITY
    assert classify_asset_class("SI=F") == ASSET_CLASS_COMMODITY
    # Unknown symbols default conservatively to equity so they cannot silently
    # claim crypto-only risk budgets.
    assert classify_asset_class("UNKNOWNTICKER") == ASSET_CLASS_EQUITY


def test_resolve_risk_config_crypto_and_multi_asset_profiles():
    profile, cfg = resolve_risk_config("crypto_high_risk", symbols=["BTCUSDT", "ETHUSDT"])
    assert profile is not None
    assert profile.key == "crypto_high_risk"
    assert cfg.leverage == pytest.approx(1.5)
    assert cfg.risk_per_trade == pytest.approx(0.015)
    assert cfg.max_gross_exposure == pytest.approx(8.0)
    assert cfg.killswitch_dd_pct == pytest.approx(0.25)

    _, cfg_max = resolve_risk_config("crypto_high_risk", leverage=2.0, symbols=["BTCUSDT"])
    assert cfg_max.leverage == pytest.approx(2.0)

    _, cfg_multi = resolve_risk_config(
        "multi_asset_modest", leverage=1.25, symbols=["BTCUSDT", "SPY", "GLD"]
    )
    assert cfg_multi.leverage == pytest.approx(1.25)
    assert cfg_multi.risk_per_trade == pytest.approx(0.015)
    assert cfg_multi.max_gross_exposure == pytest.approx(2.0)


def test_resolve_risk_config_enforces_bounds_and_asset_class_guards():
    # Crypto-only profile refuses equity or commodity symbols.
    with pytest.raises(ValueError, match="not permitted"):
        resolve_risk_config("crypto_high_risk", symbols=["SPY"])
    with pytest.raises(ValueError, match="not permitted"):
        resolve_risk_config("crypto_standard", symbols=["BTCUSDT", "GLD"])

    # Leverage above profile ceiling or below 1.0 is refused.
    with pytest.raises(ValueError, match="exceeds"):
        resolve_risk_config("crypto_high_risk", leverage=8.5, symbols=["BTCUSDT"])
    with pytest.raises(ValueError, match="exceeds"):
        resolve_risk_config("unlevered_conservative", leverage=1.25, symbols=["SPY"])
    with pytest.raises(ValueError, match="finite and positive"):
        resolve_risk_config("crypto_standard", leverage=0.0, symbols=["BTCUSDT"])
    with pytest.raises(ValueError, match="finite"):
        resolve_risk_config("crypto_standard", leverage=math.nan, symbols=["BTCUSDT"])

    # Declaring leverage without an explicit risk profile is refused.
    with pytest.raises(ValueError, match="explicit risk_profile"):
        resolve_risk_config(None, leverage=1.5, symbols=["BTCUSDT"])

    # Legacy omitted profile keeps BTConfig() defaults unchanged.
    profile, cfg = resolve_risk_config(None, symbols=["BTCUSDT"])
    assert profile is None
    assert cfg == BTConfig()


def test_registry_enforces_validation_risk_parity_and_threads_bt_config_to_desk():
    session = _make_session()
    params: dict = {}

    # Registering crypto_high_risk on SPY is refused up front.
    with pytest.raises(TransitionRefused, match="not permitted"):
        register_version(
            session,
            "scalp",
            "Scalp Trend",
            ScalpTrendStrategy,
            timeframe="4h",
            universe=["SPY"],
            params=params,
            risk_profile="crypto_high_risk",
            approved_leverage=1.5,
        )

    v = register_version(
        session,
        "scalp",
        "Scalp Trend",
        ScalpTrendStrategy,
        timeframe="4h",
        universe=["BTCUSDT"],
        params=params,
        risk_profile="crypto_high_risk",
        approved_leverage=1.75,
    )
    assert v.risk_profile == "crypto_high_risk"
    assert v.approved_leverage == pytest.approx(1.75)

    # Validation run at 1.0x under crypto_standard cannot promote a 1.75x crypto_high_risk version.
    wrong_profile_val = _seed_validation(
        session,
        strategy_key="scalp",
        symbol="BTCUSDT",
        timeframe="4h",
        params=params,
        risk_profile="crypto_standard",
        approved_leverage=1.0,
    )
    with pytest.raises(TransitionRefused, match="risk_profile"):
        transition(session, v.id, "validated", validation_id=wrong_profile_val.id)

    # Same profile but lower validated leverage cannot silently bump to 1.75x.
    wrong_lev_val = _seed_validation(
        session,
        strategy_key="scalp",
        symbol="BTCUSDT",
        timeframe="4h",
        params=params,
        risk_profile="crypto_high_risk",
        approved_leverage=1.25,
    )
    with pytest.raises(TransitionRefused, match="leverage"):
        transition(session, v.id, "validated", validation_id=wrong_lev_val.id)

    # Matching validation passes promotion and carries exact BTConfig into desk specs.
    matching_val = _seed_validation(
        session,
        strategy_key="scalp",
        symbol="BTCUSDT",
        timeframe="4h",
        params=params,
        risk_profile="crypto_high_risk",
        approved_leverage=1.75,
    )
    transition(session, v.id, "validated", validation_id=matching_val.id)
    transition(session, v.id, "paper")
    session.commit()

    entries = roster(session)
    assert len(entries) == 1
    assert entries[0]["risk_profile"] == "crypto_high_risk"
    assert entries[0]["approved_leverage"] == pytest.approx(1.75)
    assert entries[0]["bt_config"].leverage == pytest.approx(1.75)
    assert entries[0]["bt_config"].risk_per_trade == pytest.approx(0.015)

    specs = resolve_roster_specs(sessionmaker(bind=session.get_bind(), expire_on_commit=False))
    assert len(specs) == 1
    assert specs[0].bt_config.leverage == pytest.approx(1.75)
    assert specs[0].bt_config.max_gross_exposure == pytest.approx(8.0)
    assert specs[0].bt_config.killswitch_dd_pct == pytest.approx(0.25)
    assert specs[0].risk_profile == "crypto_high_risk"


def test_trading_api_exposes_risk_policy_and_version_risk_summary():
    with tempfile.TemporaryDirectory() as td:
        db_url = f"sqlite:///{Path(td) / 'trading.db'}"
        engine = create_engine(db_url, connect_args={"check_same_thread": False}, future=True)
        init_schema(engine)
        SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

        with SessionLocal() as db:
            register_version(
                db,
                "scalp",
                "Scalp Trend",
                ScalpTrendStrategy,
                timeframe="4h",
                universe=["BTCUSDT"],
                params={},
                risk_profile="crypto_high_risk",
                approved_leverage=1.5,
            )
            register_version(
                db,
                "scalp",
                "Scalp Trend",
                ScalpTrendStrategy,
                timeframe="4h",
                universe=["SPY"],
                params={},
            )
            db.commit()

        def _override():
            s = SessionLocal()
            try:
                yield s
            finally:
                s.close()

        app.dependency_overrides[get_trading_db] = _override
        try:
            client = TestClient(app)

            policy_resp = client.get("/api/trading/risk-policy")
            assert policy_resp.status_code == 200
            policy = policy_resp.json()
            assert policy["policy_version"] == risk_policy_summary()["policy_version"]
            keys = [p["key"] for p in policy["profiles"]]
            assert keys == [
                "crypto_high_risk",
                "crypto_standard",
                "multi_asset_modest",
                "unlevered_conservative",
            ]
            assert policy["profiles"][0]["max_leverage"] == pytest.approx(8.0)
            assert policy["default_unregistered"]["leverage"] == pytest.approx(1.0)
            assert policy["desk_budget"]["max_gross_exposure"] == pytest.approx(8.0)
            assert {c["asset_class"]: c["max_gross_exposure"] for c in policy["desk_budget"]["asset_class_caps"]} == {
                "crypto": pytest.approx(8.0),
                "equity": pytest.approx(2.0),
                "commodity": pytest.approx(2.0),
            }

            reg_resp = client.get("/api/trading/registry")
            assert reg_resp.status_code == 200
            versions = reg_resp.json()["versions"]
            assert len(versions) == 2

            declared = versions[0]["risk"]
            assert declared["declared"] is True
            assert declared["risk_profile"] == "crypto_high_risk"
            assert declared["approved_leverage"] == pytest.approx(1.5)
            assert declared["max_leverage"] == pytest.approx(8.0)

            legacy = versions[1]["risk"]
            assert legacy["declared"] is False
            assert legacy["risk_profile"] is None
            assert legacy["approved_leverage"] == pytest.approx(1.0)
        finally:
            app.dependency_overrides.pop(get_trading_db, None)
            engine.dispose()


def test_version_risk_summary_matches_profile_metadata():
    summary = version_risk_summary("multi_asset_modest", 1.25, ["BTCUSDT", "SPY"])
    assert summary["declared"] is True
    assert summary["label"] == RISK_PROFILES["multi_asset_modest"].label
    assert summary["approved_leverage"] == pytest.approx(1.25)
    assert summary["max_leverage"] == pytest.approx(1.5)


def test_desk_budget_derives_from_the_most_aggressive_declared_profiles():
    from trading.risk_policy import DESK_RISK_BUDGET, derive_desk_budget

    assert DESK_RISK_BUDGET.max_gross_exposure == pytest.approx(
        max(p.max_gross_exposure for p in RISK_PROFILES.values())
    )
    assert DESK_RISK_BUDGET.cap_for("crypto") == pytest.approx(8.0)
    assert DESK_RISK_BUDGET.cap_for("equity") == pytest.approx(2.0)
    assert DESK_RISK_BUDGET.cap_for("commodity") == pytest.approx(2.0)
    crypto_only = derive_desk_budget([RISK_PROFILES["crypto_standard"]])
    assert dict(crypto_only.asset_class_caps) == {"crypto": pytest.approx(5.0)}


def test_desk_budget_rejects_impossible_configs():
    from trading.risk_policy import DeskRiskBudget

    with pytest.raises(ValueError):
        DeskRiskBudget(max_gross_exposure=0.0, asset_class_caps=())
    with pytest.raises(ValueError):
        DeskRiskBudget(max_gross_exposure=2.0, asset_class_caps=(("crypto", 2.5),))
    with pytest.raises(ValueError):
        DeskRiskBudget(max_gross_exposure=2.0, asset_class_caps=(("fx", 1.0),))


def test_desk_budget_verdict_measures_gross_and_asset_class_against_desk_equity():
    from trading.kernel import ExposureBook
    from trading.risk_policy import DeskRiskBudget

    budget = DeskRiskBudget(max_gross_exposure=3.0, asset_class_caps=(("crypto", 3.0), ("equity", 1.5)))
    book = ExposureBook()
    book.add("BTCUSDT-PERP.SIM", "o1", 1_000.0)
    book.add("SPY.SIM", "o2", 1_200.0)
    assert book.asset_class_notional("crypto") == pytest.approx(1_000.0)
    assert book.asset_class_notional("equity") == pytest.approx(1_200.0)

    # crypto fits its sleeve and the desk total
    assert budget.verdict(book, "ETHUSDT-PERP.SIM", 700.0, 1_000.0) is None
    # equity sleeve full even though the desk total has room
    veto = budget.verdict(book, "QQQ.SIM", 400.0, 1_000.0)
    assert veto["reason"] == "asset_class_budget"
    assert veto["asset_class"] == "equity"
    assert veto["asset_class_open"] == pytest.approx(1_200.0)
    assert veto["asset_class_cap"] == pytest.approx(1.5)
    # desk total binds before the crypto sleeve
    veto = budget.verdict(book, "ETHUSDT-PERP.SIM", 900.0, 1_000.0)
    assert veto["reason"] == "desk_gross_budget"
    assert veto["desk_gross_open"] == pytest.approx(2_200.0)
    # a desk that lost money gets proportionally less room
    assert budget.verdict(book, "ETHUSDT-PERP.SIM", 700.0, 900.0)["reason"] == "desk_gross_budget"
    assert budget.verdict(book, "ETHUSDT-PERP.SIM", 1.0, 0.0)["reason"] == "desk_equity_nonpositive"


def test_desk_budget_vetoes_correlated_crowding(monkeypatch):
    from trading.kernel import ExposureBook
    from trading.risk_policy import DeskRiskBudget

    budget = DeskRiskBudget(
        max_gross_exposure=10.0,
        asset_class_caps=(("crypto", 10.0),),
        max_correlated_exposure=0.5,
    )
    book = ExposureBook()
    book.add("BTC-USD-PERP.SIM", "o1", 1_000.0)

    class FakeCorrelation:
        @staticmethod
        def matrix(timeframe="1h", limit=30):
            return {"matrix": {"BTC-USD": {"ETH-USD": 0.95}, "ETH-USD": {"BTC-USD": 0.95}}}

    import quant.correlation as correlation
    monkeypatch.setattr(correlation, "matrix", FakeCorrelation.matrix)
    veto = budget.verdict(book, "ETH-USD-PERP.SIM", 600.0, 1_000.0)
    assert veto["reason"] == "correlated_exposure_budget"
    assert veto["correlated_cap"] == 0.5
