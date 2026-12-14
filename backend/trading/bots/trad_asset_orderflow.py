"""Traditional-asset quant/order-flow engine for Hyperliquid XYZ markets.

Universe: xyz:GOLD, xyz:SILVER and xyz:XYZ100 (the XYZ US-100 index). The
hypothesis is not the failed crypto momentum family: aggressive signed flow is
either absorbed by passive liquidity or continues when price impact, cumulative
delta and microstructure agree. Macro/derivatives context is a causal overlay,
not a substitute for the measured order-flow trigger.

Signed flow is mandatory. Candles cannot invent buyer/seller initiation, so
rows without websocket/collector measurements emit nothing. The engine is
paper-only until the normal Phase-A/B path validates a candidate.
"""

from __future__ import annotations

import logging
import math

from trading.backtest.engine import Signal
from trading.bots.base import BaseStrategy, frame_row

log = logging.getLogger(__name__)


def finite(value) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return math.nan
    return number if math.isfinite(number) else math.nan


class TradAssetOrderFlow(BaseStrategy):
    name = "tradflow"
    timeframe = "1h"
    mandatory_input_columns = ("signed_volume",)

    def __init__(
        self,
        mode: str = "absorption",
        intensity_z_min: float = 1.5,
        delta_z_min: float = 1.25,
        cvd_min: float = 0.05,
        coverage_min: float = 0.80,
        macro_filter: bool = True,
        stop_atr: float = 2.2,
        tp_rr: float = 1.8,
        paper_only: bool = True,
    ):
        if mode not in ("absorption", "continuation"):
            raise ValueError("mode must be 'absorption' or 'continuation'")
        self.mode = mode
        self.intensity_z_min = float(intensity_z_min)
        self.delta_z_min = float(delta_z_min)
        self.cvd_min = float(cvd_min)
        self.coverage_min = float(coverage_min)
        self.macro_filter = bool(macro_filter)
        self.stop_atr = float(stop_atr)
        self.tp_rr = float(tp_rr)
        self.paper_only = bool(paper_only)
        self._last_evaluation = None

    @property
    def last_evaluation(self):
        return self._last_evaluation

    def _macro_alignment(self, row, side: str) -> float:
        """Directional alignment in roughly z units; positive supports `side`.

        Equity-index risk appetite deteriorates with rising real yields, wider
        credit spreads, VIX and a stronger dollar. Metals share the real-yield
        and dollar headwind, but credit/VIX stress can be a safe-haven tailwind,
        so those terms enter with the opposite sign. Fewer than two usable
        macro measurements means no opinion, never zero-valued fake data.
        """
        real = finite(row.get("macro_real_10y_z96"))
        dollar = finite(row.get("macro_dollar_z96"))
        hy = finite(row.get("macro_hy_oas_z96"))
        vix_values = [finite(row.get("vol_vix_z96")), finite(row.get("vol_vxn_z96"))]
        vix_values = [x for x in vix_values if math.isfinite(x)]
        vix = sum(vix_values) / len(vix_values) if vix_values else math.nan
        headwind_parts = [x for x in (real, dollar) if math.isfinite(x)]
        stress_parts = [x for x in (hy, vix) if math.isfinite(x)]
        if len(headwind_parts) + len(stress_parts) < 2:
            return 0.0
        headwind = sum(headwind_parts) / len(headwind_parts) if headwind_parts else 0.0
        stress = sum(stress_parts) / len(stress_parts) if stress_parts else 0.0
        if row.get("asset_class") == "precious_metal":
            # Weights sum to one in magnitude, as in the equity branch, so the
            # veto threshold below is equally strict for both asset classes.
            pressure = (headwind + headwind - stress) / 3.0
        else:
            pressure = (headwind + stress) / 2.0
        return -pressure if side == "long" else pressure

    def _context_adjustment(self, row, side: str) -> float:
        """Small causal adjustments from derivatives and microstructure."""
        adjustment = 0.0
        funding_z = finite(row.get("venue_funding_z96"))
        if math.isfinite(funding_z):
            crowded_long = funding_z > 0
            if (side == "long" and crowded_long) or (side == "short" and not crowded_long):
                adjustment -= min(0.06, abs(funding_z) * 0.015)
            else:
                adjustment += min(0.04, abs(funding_z) * 0.010)
        book = finite(row.get("book_imbalance_mean"))
        if math.isfinite(book):
            same = (side == "long" and book > 0) or (side == "short" and book < 0)
            adjustment += 0.035 if same and abs(book) >= 0.03 else (-0.035 if abs(book) >= 0.08 else 0.0)
        micro = finite(row.get("book_micro_skew_mean"))
        if math.isfinite(micro) and abs(micro) >= 0.5:
            same = (side == "long" and micro > 0) or (side == "short" and micro < 0)
            adjustment += 0.025 if same else -0.025
        cot_net = finite(row.get("cot_spec_net_oi"))
        if math.isfinite(cot_net) and abs(cot_net) >= 0.15:
            crowded_long = cot_net > 0
            if (side == "long" and crowded_long) or (side == "short" and not crowded_long):
                adjustment -= 0.025
            else:
                adjustment += 0.015
        attention = finite(row.get("news_attention_24h"))
        if math.isfinite(attention) and attention >= 20:
            # Elevated public attention makes an already measured flow burst
            # more economically meaningful; it never chooses direction alone.
            adjustment += min(0.02, attention / 2000.0)
        sentiment = finite(row.get("news_sentiment"))
        if math.isfinite(sentiment) and abs(sentiment) >= 0.25:
            same = (side == "long" and sentiment > 0) or (side == "short" and sentiment < 0)
            adjustment += 0.015 if same else -0.015
        return adjustment

    def signal(self, i: int, df) -> Signal | None:
        bar = None

        def skip(reason):
            self._last_evaluation = {"bar": bar, "reason": reason}

        try:
            if 0 <= i < len(df):
                bar = str(df.index[i])
            if i < 96 or i >= len(df):
                return skip("warmup" if 0 <= i < len(df) else "invalid_index")
            row = frame_row(df, i)
            required = (
                "trade_intensity_z", "flow_delta_z", "flow_cvd_ratio", "range_pos",
                "body_pct", "atr_pct", "signed_coverage",
            )
            values = {}
            for key in required:
                values[key] = finite(row.get(key))
                if not math.isfinite(values[key]):
                    return skip(f"unavailable:{key}")
            signed = finite(row.get("signed_volume"))
            coverage = values["signed_coverage"]
            if not math.isfinite(signed) or not self.coverage_min <= coverage <= 1.000001:
                return skip("signed_flow_or_coverage")
            intensity = values["trade_intensity_z"]
            delta_z = values["flow_delta_z"]
            cvd = values["flow_cvd_ratio"]
            position_in_range = values["range_pos"]
            body = values["body_pct"]
            if intensity < self.intensity_z_min or values["atr_pct"] <= 0:
                return skip("low_intensity" if intensity < self.intensity_z_min else "invalid_atr")
            spread_z = finite(row.get("book_spread_z"))
            if math.isfinite(spread_z) and spread_z > 2.0:
                return skip("wide_spread")

            close = finite(row.get("close"))
            vwap = finite(row.get("vwap_24"))
            adx = finite(row.get("adx14"))
            hurst = finite(row.get("hurst_96"))
            side = None
            conviction = 0.0
            if self.mode == "absorption":
                sell_absorbed = (
                    signed < 0 and delta_z <= -self.delta_z_min
                    and position_in_range >= 0.60
                    and body > -0.0005
                )
                buy_absorbed = (
                    signed > 0 and delta_z >= self.delta_z_min
                    and position_in_range <= 0.40
                    and body < 0.0005
                )
                if sell_absorbed:
                    side = "long"
                    conviction = abs(delta_z) + intensity + position_in_range
                elif buy_absorbed:
                    side = "short"
                    conviction = abs(delta_z) + intensity + (1.0 - position_in_range)
                # Mean-reversion/absorption is structurally cleaner in a
                # non-persistent series; missing Hurst is neutral, not a pass.
                if side and math.isfinite(hurst) and hurst > 0.62:
                    return skip("persistent_regime")
            else:
                long_confirmed = (
                    signed > 0 and delta_z >= self.delta_z_min
                    and cvd >= self.cvd_min
                    and position_in_range >= 0.65
                    and body > 0
                )
                short_confirmed = (
                    signed < 0 and delta_z <= -self.delta_z_min
                    and cvd <= -self.cvd_min
                    and position_in_range <= 0.35
                    and body < 0
                )
                if long_confirmed:
                    side = "long"
                    conviction = delta_z + intensity + cvd
                elif short_confirmed:
                    side = "short"
                    conviction = abs(delta_z) + intensity + abs(cvd)
                if side and math.isfinite(adx) and adx < 14:
                    return skip("weak_trend")
                if side and math.isfinite(hurst) and hurst < 0.42:
                    return skip("mean_reverting_regime")
                if math.isfinite(close) and math.isfinite(vwap) and (
                    (side == "long" and close < vwap) or (side == "short" and close > vwap)
                ):
                    return skip("vwap_disagrees")

            if side is None:
                return skip(f"no_{self.mode}")
            macro_alignment = self._macro_alignment(row, side)
            # A strongly adverse macro tape vetoes; a neutral/missing one does
            # not. This keeps macro as a risk overlay rather than the entry trigger.
            if self.macro_filter and macro_alignment < -1.25:
                return skip("macro_veto")
            confidence = 0.58 + 0.035 * conviction
            confidence += max(-0.06, min(0.06, 0.025 * macro_alignment))
            confidence += self._context_adjustment(row, side)
            signal = Signal(
                side=side,
                confidence=round(max(0.45, min(0.88, confidence)), 3),
                stop_atr=self.stop_atr,
                tp_rr=self.tp_rr,
            )
            self._last_evaluation = {"bar": bar, "reason": f"signal_{side}"}
            return signal
        except Exception:
            log.exception("TradFlow evaluation failed at %s", bar)
            return skip("evaluation_error")
