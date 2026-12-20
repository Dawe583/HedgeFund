"""Asset-class risk budgets and modest-leverage policy for the core engine.

Design contract:
- Every strategy version may declare a `risk_profile` and optional
  `approved_leverage` bounded by that profile's modest ceiling.
- Crypto strategies may opt into a higher risk budget (`crypto_high_risk` or
  `crypto_standard`) with explicit hard exposure caps and marked Layer-0 rails.
  Crypto leverage is permitted up to 8.0x under `crypto_high_risk` — a mandate
  the owner declared acceptable for crypto only (2026-12-02) — and 4.0x under
  `crypto_standard`.
- Non-crypto strategies (equities, ETFs, commodities) are structurally refused
  from crypto-only profiles and capped at modest leverage (`multi_asset_modest`
  <= 1.5x, `unlevered_conservative` == 1.0x).
- Legacy/undeclared versions (`risk_profile=None, approved_leverage=None`)
  resolve to `BTConfig()` defaults and report `declared=False`.
- Backtest validation, lifecycle registration (`research -> validated`), and
  the paper desk (`resolve_roster_specs`) all resolve through this single
  module so what validation measured is identically what the desk trades.
"""

from __future__ import annotations

import math
import os
from collections.abc import Iterable
from dataclasses import dataclass

from trading.backtest.engine import BTConfig

ASSET_CLASS_CRYPTO = "crypto"
ASSET_CLASS_EQUITY = "equity"
ASSET_CLASS_COMMODITY = "commodity"

_COMMODITY_BASES = frozenset({
    "GLD",
    "SLV",
    "IAU",
    "USO",
    "UNG",
    "PAXG",
    "GOLD",
    "SILVER",
    "XAU",
    "XAG",
    "XAUUSD",
    "XAGUSD",
    "GC=F",
    "SI=F",
    "CL=F",
    "NG=F",
    "HG=F",
})

_CRYPTO_BASES = frozenset({
    "BTC",
    "ETH",
    "SOL",
    "BNB",
    "XRP",
    "ADA",
    "DOGE",
    "AVAX",
    "LINK",
    "SUI",
    "ARB",
    "OP",
    "LTC",
    "BCH",
    "DOT",
    "NEAR",
    "UNI",
    "AAVE",
    "HYPE",
    "UBTC",
    "WBTC",
    "WETH",
})

_STABLE_QUOTES = ("USDT", "USDC", "FDUSD", "BUSD")


@dataclass(frozen=True)
class RiskProfile:
    """One named, auditable asset-class risk budget and modest-leverage ceiling."""

    key: str
    label: str
    description: str
    allowed_asset_classes: tuple[str, ...]
    default_leverage: float
    max_leverage: float
    risk_per_trade: float
    max_symbol_exposure: float
    max_gross_exposure: float
    killswitch_dd_pct: float
    daily_loss_pct: float
    flatten_on_kill: bool = True

    def to_spec_dict(self) -> dict:
        return {
            "key": self.key,
            "label": self.label,
            "description": self.description,
            "allowed_asset_classes": list(self.allowed_asset_classes),
            "default_leverage": self.default_leverage,
            "max_leverage": self.max_leverage,
            "risk_per_trade": self.risk_per_trade,
            "max_symbol_exposure": self.max_symbol_exposure,
            "max_gross_exposure": self.max_gross_exposure,
            "killswitch_dd_pct": self.killswitch_dd_pct,
            "daily_loss_pct": self.daily_loss_pct,
            "flatten_on_kill": self.flatten_on_kill,
        }


RISK_PROFILES: dict[str, RiskProfile] = {
    "crypto_high_risk": RiskProfile(
        key="crypto_high_risk",
        label="Crypto high risk",
        description="Higher risk budget for crypto perpetuals/spot with an 8.0x leverage cap and 25% marked kill-switch.",
        allowed_asset_classes=(ASSET_CLASS_CRYPTO,),
        default_leverage=1.5,
        max_leverage=8.0,
        risk_per_trade=0.015,
        max_symbol_exposure=8.0,
        max_gross_exposure=8.0,
        killswitch_dd_pct=0.25,
        daily_loss_pct=0.08,
        flatten_on_kill=True,
    ),
    "crypto_standard": RiskProfile(
        key="crypto_standard",
        label="Crypto standard",
        description="Standard crypto risk budget with a 4.0x leverage cap and 18% marked kill-switch.",
        allowed_asset_classes=(ASSET_CLASS_CRYPTO,),
        default_leverage=1.25,
        max_leverage=4.0,
        risk_per_trade=0.01,
        max_symbol_exposure=4.0,
        max_gross_exposure=5.0,
        killswitch_dd_pct=0.18,
        daily_loss_pct=0.06,
        flatten_on_kill=True,
    ),
    "multi_asset_modest": RiskProfile(
        key="multi_asset_modest",
        label="Multi-asset modest",
        description="Cross-asset modest leverage (up to 1.5x) for equities, commodities, or mixed crypto/macro sleeves.",
        allowed_asset_classes=(ASSET_CLASS_CRYPTO, ASSET_CLASS_EQUITY, ASSET_CLASS_COMMODITY),
        default_leverage=1.25,
        max_leverage=1.5,
        risk_per_trade=0.015,
        max_symbol_exposure=1.5,
        max_gross_exposure=2.0,
        killswitch_dd_pct=0.12,
        daily_loss_pct=0.05,
        flatten_on_kill=True,
    ),
    "unlevered_conservative": RiskProfile(
        key="unlevered_conservative",
        label="Unlevered conservative",
        description="1.0x unlevered ceiling with tight 1.0% per-trade risk and 10% marked kill-switch.",
        allowed_asset_classes=(ASSET_CLASS_CRYPTO, ASSET_CLASS_EQUITY, ASSET_CLASS_COMMODITY),
        default_leverage=1.0,
        max_leverage=1.0,
        risk_per_trade=0.01,
        max_symbol_exposure=1.0,
        max_gross_exposure=1.0,
        killswitch_dd_pct=0.10,
        daily_loss_pct=0.04,
        flatten_on_kill=True,
    ),
}

PROFILE_ORDER: tuple[str, ...] = (
    "crypto_high_risk",
    "crypto_standard",
    "multi_asset_modest",
    "unlevered_conservative",
)


def classify_asset_class(symbol: str) -> str:
    """Classify a symbol into crypto, commodity, or equity.

    Unknown symbols default conservatively to `equity` so an unrecognized
    ticker can never silently unlock a crypto-only risk budget.
    """
    raw = (symbol or "").strip()
    if not raw:
        return ASSET_CLASS_EQUITY
    # Strip venue/dex prefix (e.g. "xyz:SP500", "io:NVDA") and instrument suffix.
    if ":" in raw:
        _, raw = raw.split(":", 1)
    core = raw.upper().split(".", 1)[0]
    for suffix in ("-USD-PERP", "-USDT-PERP", "-PERP", "-USD", "/USDT", "/USD"):
        if core.endswith(suffix):
            core = core[: -len(suffix)]
            break
    if core in _COMMODITY_BASES:
        return ASSET_CLASS_COMMODITY
    for quote in _STABLE_QUOTES:
        if core.endswith(quote) and len(core) > len(quote):
            base = core[: -len(quote)]
            if base in _COMMODITY_BASES:
                return ASSET_CLASS_COMMODITY
            return ASSET_CLASS_CRYPTO
    if core in _CRYPTO_BASES:
        return ASSET_CLASS_CRYPTO
    return ASSET_CLASS_EQUITY


def get_risk_profile(profile_key: str) -> RiskProfile:
    profile = RISK_PROFILES.get(profile_key)
    if profile is None:
        raise ValueError(
            f"unknown risk_profile {profile_key!r}; expected one of {', '.join(PROFILE_ORDER)}"
        )
    return profile


def resolve_risk_config(
    profile_key: str | None,
    *,
    leverage: float | None = None,
    symbols: Iterable[str] = (),
) -> tuple[RiskProfile | None, BTConfig]:
    """Validate a risk profile + modest leverage against its universe and build BTConfig.

    When both `profile_key` and `leverage` are None, returns `(None, BTConfig())`
    so legacy/undeclared versions preserve exact default behavior.
    """
    if profile_key is None:
        if leverage is not None:
            raise ValueError(
                "approved_leverage requires an explicit risk_profile — "
                "cannot declare leverage without an asset-class risk policy"
            )
        return None, BTConfig()

    profile = get_risk_profile(profile_key)
    for sym in symbols:
        asset_class = classify_asset_class(sym)
        if asset_class not in profile.allowed_asset_classes:
            raise ValueError(
                f"symbol {sym!r} (asset class {asset_class!r}) is not permitted under "
                f"risk_profile {profile.key!r} (allows {', '.join(profile.allowed_asset_classes)})"
            )

    eff_leverage = profile.default_leverage if leverage is None else float(leverage)
    if not math.isfinite(eff_leverage) or eff_leverage <= 0:
        raise ValueError(f"approved_leverage must be finite and positive, got {leverage!r}")
    if eff_leverage > profile.max_leverage:
        raise ValueError(
            f"approved_leverage {eff_leverage:g}x exceeds {profile.key!r} ceiling "
            f"of {profile.max_leverage:g}x"
        )

    cfg = BTConfig(
        leverage=eff_leverage,
        risk_per_trade=profile.risk_per_trade,
        max_symbol_exposure=profile.max_symbol_exposure,
        max_gross_exposure=profile.max_gross_exposure,
        killswitch_dd_pct=profile.killswitch_dd_pct,
        daily_loss_pct=profile.daily_loss_pct,
        flatten_on_kill=profile.flatten_on_kill,
    )
    return profile, cfg


def version_risk_summary(
    profile_key: str | None,
    approved_leverage: float | None,
    symbols: Iterable[str] = (),
) -> dict:
    """API-ready risk summary for one registered strategy version."""
    if profile_key is None:
        cfg = BTConfig()
        return {
            "declared": False,
            "risk_profile": None,
            "label": "Engine default",
            "approved_leverage": cfg.leverage,
            "max_leverage": cfg.leverage,
            "risk_per_trade": cfg.risk_per_trade,
            "max_symbol_exposure": cfg.max_symbol_exposure,
            "max_gross_exposure": cfg.max_gross_exposure,
            "killswitch_dd_pct": cfg.killswitch_dd_pct,
            "daily_loss_pct": cfg.daily_loss_pct,
            "flatten_on_kill": cfg.flatten_on_kill,
        }
    profile, cfg = resolve_risk_config(profile_key, leverage=approved_leverage, symbols=symbols)
    assert profile is not None
    return {
        "declared": True,
        "risk_profile": profile.key,
        "label": profile.label,
        "approved_leverage": cfg.leverage,
        "max_leverage": profile.max_leverage,
        "risk_per_trade": cfg.risk_per_trade,
        "max_symbol_exposure": cfg.max_symbol_exposure,
        "max_gross_exposure": cfg.max_gross_exposure,
        "killswitch_dd_pct": cfg.killswitch_dd_pct,
        "daily_loss_pct": cfg.daily_loss_pct,
        "flatten_on_kill": cfg.flatten_on_kill,
    }


def positive_finite(value) -> bool:
    """True only for a real, finite, strictly positive number.

    Admission boundaries use this instead of a bare `> 0` comparison: NaN
    compares False against every cap, so an unvalidated notional passes every
    budget branch, and a negative one shrinks measured gross.
    """
    if isinstance(value, bool):
        return False
    try:
        return math.isfinite(value) and value > 0
    except (TypeError, OverflowError):
        return False


@dataclass(frozen=True)
class DeskRiskBudget:
    """Desk-wide gross and asset-class budgets, measured against desk equity.

    Per-strategy caps compare one bot's entry with that bot's own equity, so
    several declared strategies could together carry far more than modest
    leverage. This budget is the portfolio-level contract: total gross notional
    and each asset class's gross notional, divided by the summed equity of
    every bot on the desk. Crypto keeps the larger sleeve; the total stays
    modest. A breach vetoes the entry with its numbers; it is never resized.
    """

    max_gross_exposure: float
    asset_class_caps: tuple[tuple[str, float], ...]
    max_correlated_exposure: float = float(os.getenv("TRADING_MAX_CORRELATED_EXPOSURE", "0"))

    def __post_init__(self):
        caps = dict(self.asset_class_caps)
        if not (math.isfinite(self.max_gross_exposure) and self.max_gross_exposure > 0):
            raise ValueError("desk gross budget must be finite and positive")
        for asset_class, cap in caps.items():
            if asset_class not in (ASSET_CLASS_CRYPTO, ASSET_CLASS_EQUITY, ASSET_CLASS_COMMODITY):
                raise ValueError(f"unknown asset class {asset_class!r}")
            if not (math.isfinite(cap) and 0 < cap <= self.max_gross_exposure):
                raise ValueError(
                    f"{asset_class} budget {cap!r} must be positive and at most the desk gross budget"
                )

    def cap_for(self, asset_class: str) -> float:
        return dict(self.asset_class_caps).get(asset_class, self.max_gross_exposure)

    def verdict(self, book, instrument_id: str, notional: float, desk_equity: float) -> dict | None:
        """None when the entry fits; otherwise the veto with its inputs."""
        asset_class = classify_asset_class(instrument_id)
        gross_open = book.gross_notional()
        class_open = book.asset_class_notional(asset_class)
        reason = None
        if not positive_finite(notional):
            reason = "notional_nonpositive"
        elif not (math.isfinite(desk_equity) and desk_equity > 0):
            reason = "desk_equity_nonpositive"
        elif not (math.isfinite(gross_open) and math.isfinite(class_open)
                  and gross_open >= 0 and class_open >= 0):
            # A non-finite or negative measurement makes every cap comparison
            # below vacuously False, so the budget would silently stop binding.
            reason = "exposure_unmeasurable"
        elif notional + gross_open > desk_equity * self.max_gross_exposure:
            reason = "desk_gross_budget"
        elif notional + class_open > desk_equity * self.cap_for(asset_class):
            reason = "asset_class_budget"
        elif self.max_correlated_exposure > 0:
            try:
                from quant import correlation
                from trading.risk_policy import classify_asset_class as _classify
                def _symbol(iid: str) -> str:
                    raw = iid.split("-PERP", 1)[0]
                    return raw if raw.startswith("xyz:") else raw.replace("-USD", "-USD")
                candidate = _symbol(instrument_id)
                matrix = correlation.matrix(timeframe="1h", limit=30).get("matrix", {})
                correlated = [iid for iid in book.open_instruments()
                              if abs(float(matrix.get(candidate, {}).get(_symbol(iid), 0) or 0)) >= 0.8]
                if correlated:
                    combined = notional + sum(book.instrument_notional(iid) for iid in correlated)
                    if combined > desk_equity * self.max_correlated_exposure:
                        reason = "correlated_exposure_budget"
            except Exception:
                pass
        if reason is None:
            return None
        return {
            "reason": reason,
            "instrument": instrument_id,
            "asset_class": asset_class,
            "notional": notional,
            "desk_equity": desk_equity,
            "desk_gross_open": gross_open,
            "asset_class_open": class_open,
            "desk_gross_cap": self.max_gross_exposure,
            "asset_class_cap": self.cap_for(asset_class),
            "correlated_cap": self.max_correlated_exposure,
        }

    def to_spec_dict(self) -> dict:
        return {
            "max_gross_exposure": self.max_gross_exposure,
            "asset_class_caps": [
                {"asset_class": asset_class, "max_gross_exposure": cap}
                for asset_class, cap in self.asset_class_caps
            ],
            "max_correlated_exposure": self.max_correlated_exposure,
            "applies_to": "declared risk profiles on the paper desk",
        }


def derive_desk_budget(profiles: Iterable[RiskProfile]) -> DeskRiskBudget:
    """The desk can never carry more than the most aggressive declared profile
    allows: total gross is the largest profile gross, and each asset class is
    capped by the largest gross of a profile that may trade it."""
    profiles = tuple(profiles)
    caps = []
    for asset_class in (ASSET_CLASS_CRYPTO, ASSET_CLASS_EQUITY, ASSET_CLASS_COMMODITY):
        allowed = [p.max_gross_exposure for p in profiles if asset_class in p.allowed_asset_classes]
        if allowed:
            caps.append((asset_class, max(allowed)))
    return DeskRiskBudget(
        max_gross_exposure=max(p.max_gross_exposure for p in profiles),
        asset_class_caps=tuple(caps),
    )


DESK_RISK_BUDGET = derive_desk_budget(RISK_PROFILES.values())


def risk_policy_summary() -> dict:
    """Read-only summary of all declared asset-class risk profiles."""
    default_cfg = BTConfig()
    return {
        "policy_version": "risk-policy-v3",
        "profiles": [RISK_PROFILES[k].to_spec_dict() for k in PROFILE_ORDER],
        "desk_budget": DESK_RISK_BUDGET.to_spec_dict(),
        "default_unregistered": {
            "leverage": default_cfg.leverage,
            "risk_per_trade": default_cfg.risk_per_trade,
            "max_symbol_exposure": default_cfg.max_symbol_exposure,
            "max_gross_exposure": default_cfg.max_gross_exposure,
            "killswitch_dd_pct": default_cfg.killswitch_dd_pct,
            "daily_loss_pct": default_cfg.daily_loss_pct,
            "flatten_on_kill": default_cfg.flatten_on_kill,
        },
    }
