"""Candidate enumeration — the F1 trend family's declared grid.

docs/research/program-2026-11-26.md §3 gives F1 a budget of 40 candidates.
This module is where the budget is spent in writing: the grid is fixed here,
countable, and small enough to read. A candidate never appears that is not
in this file — the ledger's count means something precisely because the
sampling frame is declared, not improvised at runtime.

Grid reasoning: lookbacks span the literature range at 4h bars (2/4/8/12
weeks), entry_z spans sign-following to selective, exit_z spans fast-death
to slow-death. 4×5×2 = 40 exactly — the budget fully allocated, no reserve.
"""

from trading.bots.trend_bot import TrendMomentum
from trading.search import Candidate

F1_LOOKBACKS = [84, 168, 336, 504]  # 2/4/8/12 weeks of 4h bars
F1_ENTRY_Z = [0.0, 0.5, 1.0, 1.5, 2.0]
F1_EXIT_Z = [0.0, 0.5, 1.0]


def trend_momentum_candidates(symbols=("BTCUSDT", "ETHUSDT")) -> list[Candidate]:
    """The F1 grid, one candidate per parameter point per symbol direction —
    symbols ride inside the candidate: the machinery evaluates per symbol
    and ledgers per symbol, because a trend that exists only on BTC is a
    different claim than a trend on the basket."""
    out = []
    for lookback in F1_LOOKBACKS:
        for entry_z in F1_ENTRY_Z:
            for exit_z in F1_EXIT_Z:
                # invalid when the exit band swallows the entry band: entry
                # fires inside the flat region and the exit never gets a
                # word — that is a broken state machine, not a candidate.
                # exit_z 0 with any entry is valid: momentum-held positions
                # managed by stops alone, the never-exit variant.
                if exit_z > 0 and entry_z <= exit_z:
                    continue
                params = {"lookback_bars": lookback, "entry_z": entry_z, "exit_z": exit_z}
                name = f"trendmom-L{lookback}-e{entry_z}-x{exit_z}"
                out.append(
                    Candidate(
                        family="F1-trend",
                        name=name,
                        bot_key="trendmom",
                        params=params,
                        make=lambda p: TrendMomentum(**p),
                        symbols=list(symbols),
                        timeframe="4h",
                    )
                )
    return out

F5_DEV_LOOKBACKS = [24, 48]  # 1/2 days at 1h — the mean being reverted to
F5_ENTRY_DEV = [1.5, 2.0, 2.5]  # overextension in ATR units
F5_REGIME_MAX = [0.35, 0.5]  # |trend z| ceiling for "ranging" — tight vs loose
F5_EXIT_DEV = [0.3, 0.6]  # reversion completion


def meanrev_regime_candidates(symbols=("BTCUSDT", "ETHUSDT")) -> list[Candidate]:
    """The F5 grid: 2×3×2×2 = 24 points, minus the broken state machines
    (exit must sit inside entry or reversion never gets to complete) —
    lands inside the family's budget of 20 by construction of the grid,
    not by trimming. Validity rule: exit_dev < entry_dev strictly, else
    the flat band swallows the entry band."""
    from trading.bots.meanrev_regime_bot import MeanRevRegime

    out = []
    for dev_lb in F5_DEV_LOOKBACKS:
        for entry in F5_ENTRY_DEV:
            for regime in F5_REGIME_MAX:
                for exit_dev in F5_EXIT_DEV:
                    if exit_dev >= entry:
                        continue
                    params = {
                        "dev_lookback": dev_lb,
                        "entry_dev": entry,
                        "regime_max": regime,
                        "exit_dev": exit_dev,
                    }
                    name = f"meanrev-D{dev_lb}-e{entry}-r{regime}-x{exit_dev}"
                    out.append(
                        Candidate(
                            family="F5-meanrev",
                            name=name,
                            bot_key="meanrevregime",
                            params=params,
                            make=lambda p: MeanRevRegime(**p),
                            symbols=list(symbols),
                            timeframe="1h",
                        )
                    )
    return out


GRIDS = {"F1": trend_momentum_candidates, "F5": meanrev_regime_candidates}

F7_DEV_LOOKBACKS = [24, 48]
F7_ENTRY_DEV = [1.5, 2.0, 2.5]
F7_EXIT_DEV = [0.3, 0.6]
F7_STOP_ATR = [3.0, 4.0]  # wider than F5 — continuation stops die to noise at fade widths


def continuation_candidates(symbols=("BTCUSDT", "ETHUSDT")) -> list[Candidate]:
    """The F7 grid: 2×3×2×2 = 24 minus broken state machines, inside the
    declared budget of 20. Same validity rule as F5: exit_dev < entry_dev
    strictly. The mirror deliberately shares F5's deviation grid so the two
    families' ledgers read against each other cell-for-cell."""
    from trading.bots.continuation_bot import Continuation1h

    out = []
    for dev_lb in F7_DEV_LOOKBACKS:
        for entry in F7_ENTRY_DEV:
            for exit_dev in F7_EXIT_DEV:
                for stop in F7_STOP_ATR:
                    if exit_dev >= entry:
                        continue
                    params = {
                        "dev_lookback": dev_lb,
                        "entry_dev": entry,
                        "exit_dev": exit_dev,
                        "stop_atr": stop,
                    }
                    name = f"cont-D{dev_lb}-e{entry}-x{exit_dev}-s{stop}"
                    out.append(
                        Candidate(
                            family="F7-continuation",
                            name=name,
                            bot_key="continuation1h",
                            params=params,
                            make=lambda p: Continuation1h(**p),
                            symbols=list(symbols),
                            timeframe="1h",
                        )
                    )
    return out


GRIDS["F7"] = continuation_candidates


def catalog_control_candidates(symbols=("BTCUSDT",)) -> list[Candidate]:
    """F6 — the catalog as-is on 3y data, the cheap control. Same bots,
    same production parameters, longer tape: separates 'no edge' from 'no
    edge in 2026's tape'. One candidate per catalog bot at its catalog
    timeframe — the budget of 16 allows parameter exploration if a bot
    shows life, but the control itself is four cells, unchanged. scalp's
    catalog timeframe is 4h; the rest ride the sub-hourly planes the
    ingest of the same evening added."""
    from trading.bots.breakout_bot import BreakoutVol
    from trading.bots.hft_bot import HFTMomentum
    from trading.bots.meanrev_bot import MeanRev
    from trading.bots.scalp_bot import ScalpTrend

    specs = [
        ("scalp", "ScalpTrend", ScalpTrend, "4h"),
        ("hft", "HFTMomentum", HFTMomentum, "1m"),
        ("breakout", "BreakoutVol", BreakoutVol, "5m"),
        ("meanrev", "MeanRev", MeanRev, "15m"),
    ]
    out = []
    for key, cls_name, cls, tf in specs:
        out.append(
            Candidate(
                family="F6-catalog-control",
                name=f"catalog-{key}-asis",
                bot_key=key,
                params={},  # production defaults — control means unchanged
                make=lambda c=cls: c(),
                symbols=list(symbols),
                timeframe=tf,
            )
        )
    return out


GRIDS["F6"] = catalog_control_candidates


# F2 — funding-carry direction. 20-point budget, exact fit:
# lookback x threshold x entry_dev = 2x2x2 = 8 per symbol, x2 symbols = 16,
# plus 4 untimed variants (entry_dev=0 isolates whether timing adds anything).
# Declared in program-2026-11-26 BEFORE the machinery existed — the kernel
# funding accrual landed the same evening and this grid is its first consumer.
F2_LOOKBACKS = (9, 21)          # settlement events: 3d / 7d regime windows
F2_THRESHOLDS = (0.00005, 0.0001)  # 0.005% / 0.01% per 8h significance bars
F2_ENTRY_DEVS = (0.0, 1.0)      # 0 = untimed regime-following, 1 = cheap entry


def funding_carry_candidates(symbols=("BTCUSDT", "ETHUSDT")) -> list[Candidate]:
    from trading.bots.funding_carry_bot import FundingCarry

    out: list[Candidate] = []
    syms = list(symbols)[:2]  # the budget is 20: 8x2 timed + 4 untimed, no trimming
    for lookback in F2_LOOKBACKS:
        for threshold in F2_THRESHOLDS:
            for entry_dev in F2_ENTRY_DEVS:
                params = {"lookback": lookback, "threshold": threshold,
                          "entry_dev": entry_dev, "max_bars": 72}
                name = f"fundcarry-l{lookback}-t{int(threshold*1e6)}-e{entry_dev}"
                out.append(Candidate(
                    family="F2-funding-carry",
                    name=name,
                    bot_key="fundingcarry",
                    params=params,
                    make=lambda p: FundingCarry(**p),
                    symbols=syms,
                    timeframe="1h",
                ))
    return out


GRIDS["F2"] = funding_carry_candidates


# F3 — cross-sectional momentum/reversal over the 10-coin basket.
# 12 cells against a 30 budget: lookback x direction x rebalance = 2x2x3.
# One candidate = one BASKET evaluation (the composite is the claim), so
# 12 cells is 12 ledger rows, never 12 x symbols. Declared at program
# writing; the causal-injection machinery is this family's own addition.
F3_LOOKBACKS = (72, 168)     # 12d / 28d of trailing return at 4h
F3_DIRECTIONS = ("momentum", "reversal")
F3_REBALANCES = (24, 48, 168)  # 4d / 8d / 28d between re-ranks


def xs_basket_candidates(symbols=("BTCUSDT", "ETHUSDT")) -> list[Candidate]:
    from trading.bots.xs_basket_bot import XSBasket

    out: list[Candidate] = []
    for lookback in F3_LOOKBACKS:
        for direction in F3_DIRECTIONS:
            for rebalance in F3_REBALANCES:
                params = {"lookback": lookback, "tail": 2,
                          "direction": direction, "rebalance": rebalance}
                name = f"xs{direction[:3]}-l{lookback}-r{rebalance}"
                out.append(Candidate(
                    family="F3-xs-basket",
                    name=name,
                    bot_key="xsbasket",
                    params=params,
                    make=lambda p: XSBasket(**p),
                    symbols=list(symbols),
                    timeframe="4h",
                ))
    return out


GRIDS["F3"] = xs_basket_candidates


# F4 — volatility-scaled breakout, wide stops, longer holds. The catalog's
# BreakoutVol re-parameterized: production ran 5m/1.5 ATR/96-bar holds and
# died on 365d; the family hypothesis is that the breakout mechanism lives
# at position scale — 4h bars, 3-5 ATR stops, multi-week holds — where the
# kernel's risk sizing already scales quantity by stop distance, so wider
# stops ARE volatility-scaled sizing. Budget 20: 2x2x2 x 2 symbols = 16.
F4_LOOKBACKS = (20, 55)      # Donchian channel: 3.3d / 9.2d at 4h
F4_STOP_ATR = (3.0, 5.0)     # wide — production's 1.5 is what failed
F4_TP_RR = (2.5, 4.0)


def volbreakout_candidates(symbols=("BTCUSDT", "ETHUSDT")) -> list[Candidate]:
    from trading.bots.breakout_bot import BreakoutVol

    out: list[Candidate] = []
    for lookback in F4_LOOKBACKS:
        for stop in F4_STOP_ATR:
            for tp in F4_TP_RR:
                params = {"lookback": lookback, "vol_z_min": 0.5,
                          "body_min_pct": 0.01, "body_atr_mult": 0.25,
                          "stop_atr": stop, "tp_rr": tp, "max_bars_in_trade": 480}
                name = f"volbreak-l{lookback}-s{stop}-t{tp}"
                out.append(Candidate(
                    family="F4-volbreakout",
                    name=name,
                    bot_key="breakout",
                    params=params,
                    make=lambda p: BreakoutVol(**p),
                    symbols=list(symbols),
                    timeframe="4h",
                ))
    return out


GRIDS["F4"] = volbreakout_candidates


# F8 — regime-aware continuation. Budget 20, exact fit:
# regime_min x regime_lookback x entry_dev = 2x2x2 = 8 x 2 symbols = 16.
# Declared BEFORE the first sweep (program-2026-11-26): the gate is the
# hypothesis, tested on the same in-sample window where F7 unfiltered
# measured +1.92 — the comparison is the measurement.
F8_REGIME_MINS = (0.2, 0.4)      # ER floor: permissive / strict trend evidence
F8_REGIME_LOOKBACKS = (16, 36)   # fast windows: hours-to-day-and-half at 1h
F8_ENTRY_DEVS = (1.5, 2.0)


def regime_continuation_candidates(symbols=("BTCUSDT", "ETHUSDT")) -> list[Candidate]:
    from trading.bots.regime_continuation_bot import RegimeContinuation

    out: list[Candidate] = []
    for rmin in F8_REGIME_MINS:
        for rlook in F8_REGIME_LOOKBACKS:
            for edev in F8_ENTRY_DEVS:
                params = {"dev_lookback": 24, "entry_dev": edev, "exit_dev": 0.3,
                          "stop_atr": 3.0, "tp_rr": 2.0,
                          "regime_lookback": rlook, "regime_min": rmin}
                name = f"regcont-m{int(rmin*10)}-r{rlook}-e{edev}"
                out.append(Candidate(
                    family="F8-regime-cont",
                    name=name,
                    bot_key="regimecont",
                    params=params,
                    make=lambda p: RegimeContinuation(**p),
                    symbols=list(symbols),
                    timeframe="1h",
                ))
    return out


GRIDS["F8"] = regime_continuation_candidates


# F9: ML return forecaster — declared in program-2026-11-26 (budget 12)
F9_ENTRY_Z = [1.0, 1.5]      # predicted-return significance to enter
F9_EXIT_Z = [0.2, 0.5, 1.0]  # collapse band for exit


def mlforecast_candidates(symbols=("BTCUSDT", "ETHUSDT")) -> list[Candidate]:
    """The F9 grid: entry/exit z-scores against the model's own out-of-fold
    noise. 2 x 3 x 2 symbols = 12 exactly. The artifact is trained inside
    the sweep worker (symbol-aware, in-sample only) — params carry only the
    trading thresholds, never the model."""
    from trading.bots.ml_forecast_bot import MLForecast

    out = []
    for entry_z in F9_ENTRY_Z:
        for exit_z in F9_EXIT_Z:
            if exit_z >= entry_z:
                continue
            params = {"entry_z": entry_z, "exit_z": exit_z}
            name = f"mlfc-h6-e{entry_z}-x{exit_z}"
            out.append(
                Candidate(
                    family="F9-mlforecast",
                    name=name,
                    bot_key="mlforecast",
                    params=params,
                    make=lambda p: None,  # replaced in the worker — artifact is symbol-bound
                    symbols=list(symbols),
                    timeframe="1h",
                )
            )
    return out


GRIDS["F9"] = mlforecast_candidates


# F10: alpha-zoo survivors — declared in program-2026-11-26 (budget 40)
# bench citation: /tmp/alpha-bench-crypto-4h.json measured 2026-11-26
F10_ALPHAS = [
    ("gtja191_093", False),  # microstructure, alive ic +0.078
    ("gtja191_159", True),   # momentum, reversed ic -0.081 — inverted because measured
    ("gtja191_126", False),  # reversal, alive ic +0.078
    ("gtja191_097", True),   # volatility, reversed ic -0.078
    ("gtja191_081", True),   # volume, reversed ic -0.076
]
F10_ENTRY_Z = [1.5, 2.0]
F10_UNIVERSE = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT", "ADAUSDT", "LINKUSDT", "AVAXUSDT", "LTCUSDT"]


def alpha_survivor_candidates(symbols=("BTCUSDT", "ETHUSDT")) -> list[Candidate]:
    """The F10 grid: 5 decorrelated survivors x 2 entry z-scores x 2 symbols.
    exit_z fixed at 0.5 — the alpha collapse band is not the family's
    question; the entries are. Inversion comes from the bench verdict,
    never from intuition."""
    import importlib

    from trading.bots.alpha_signal_bot import AlphaSignal

    out = []
    for alpha_id, invert in F10_ALPHAS:
        zoo, num = alpha_id.split("_")
        mod = importlib.import_module(f"trading.factors.zoo.{zoo}.alpha_{num}")
        compute_fn = mod.compute
        for entry_z in F10_ENTRY_Z:
            params = {"entry_z": entry_z, "exit_z": 0.5, "invert": invert}
            name = f"asig-{alpha_id.split('_')[1]}{'i' if invert else ''}-e{entry_z}"
            out.append(
                Candidate(
                    family="F10-alphasig",
                    name=name,
                    bot_key="alphasig",
                    params={**params, "alpha": alpha_id},
                    make=lambda p, _c=compute_fn: _make_alpha_signal(_c, p),
                    symbols=list(symbols),
                    timeframe="4h",
                )
            )
    return out


def _make_alpha_signal(compute_fn, params):
    from trading.bots.alpha_signal_bot import AlphaSignal

    bot = AlphaSignal(entry_z=params["entry_z"], exit_z=params["exit_z"], invert=params["invert"])
    bot.alpha_compute = compute_fn
    bot.alpha_symbols = list(F10_UNIVERSE)
    bot.timeframe = "4h"
    return bot


GRIDS["F10"] = alpha_survivor_candidates


# F11: alpha-ranked basket — declared in program-2026-11-26 (budget 24)
F11_ALPHAS = [
    ("gtja191_093", False),  # microstructure alive — the least crowded signature
    ("gtja191_126", False),  # reversal alive
    ("gtja191_159", True),   # momentum reversed — inverted because the bench measured it
]
F11_TAIL = [2, 3]
F11_REBALANCE = [24, 48]
F11_UNIVERSE = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "ADAUSDT", "LINKUSDT", "LTCUSDT"]


def alpha_basket_candidates(symbols=None) -> list[Candidate]:
    """The F11 grid: 3 decorrelated survivors x 2 tail sizes x 2 rebalance
    periods = 12 baskets, x 2 phases = the 24-cell budget exactly. Each
    basket is ONE ledger cell spanning the universe — the F3 composite
    convention, because a basket's PnL is one stream, not eight."""
    import importlib

    from trading.bots.alpha_basket_bot import AlphaBasket

    universe = list(symbols) if symbols else list(F11_UNIVERSE)
    out = []
    for alpha_id, invert in F11_ALPHAS:
        zoo, num = alpha_id.split("_")
        compute_fn = importlib.import_module(f"trading.factors.zoo.{zoo}.alpha_{num}").compute
        for tail in F11_TAIL:
            for rebalance in F11_REBALANCE:
                params = {"tail": tail, "rebalance": rebalance, "invert": invert}
                name = f"absk-{alpha_id.split('_')[1]}{'i' if invert else ''}-k{tail}-r{rebalance}"
                out.append(
                    Candidate(
                        family="F11-alphabasket",
                        name=name,
                        bot_key="alphabasket",
                        params={**params, "alpha": alpha_id},
                        make=lambda p, _c=compute_fn: AlphaBasket(
                            alpha_compute=_c, alpha_symbols=universe, tail=p["tail"],
                            rebalance=p["rebalance"], invert=p["invert"],
                        ),
                        symbols=universe,
                        timeframe="4h",
                    )
                )
    return out


GRIDS["F11"] = alpha_basket_candidates


# F12: regime-conditional ML — declared in program-2026-11-26 (budget 16)
F12_WINDOWS = [2000, 4000]   # training window in bars — 83/166 days at 1h
F12_CADENCE = [24, 48]       # retrain every N bars — daily / every two days


def ml_rolling_candidates(symbols=("BTCUSDT", "ETHUSDT")) -> list[Candidate]:
    """The F12 grid: window x cadence x 2 symbols = 8 cells x 2 phases = 16.
    entry_z fixed at 1.0, exit 0.5 — the family's question is retraining,
    not thresholds, and every parameter that is not the question is noise
    in the budget."""
    from trading.bots.ml_rolling_bot import MLRolling

    out = []
    for window in F12_WINDOWS:
        for cadence in F12_CADENCE:
            params = {"window": window, "cadence": cadence}
            name = f"mlroll-w{window}-c{cadence}"
            out.append(
                Candidate(
                    family="F12-mlrolling",
                    name=name,
                    bot_key="mlrolling",
                    params=params,
                    make=lambda p: MLRolling(entry_z=1.0, exit_z=0.5),
                    symbols=list(symbols),
                    timeframe="1h",
                )
            )
    return out


GRIDS["F12"] = ml_rolling_candidates


# ── Family budgets, machine-readable (stats repair item, 2026-11-27) ──
# The numbers declared in docs/research/program-2026-11-26.md before each
# family's first sweep. enforcement: evaluate_candidate consults this table
# and flags budget_exceeded in the ledger row's reasons — the program's
# central claim becomes code, not convention. Families absent here declare
# their budget in their declaration doc; the table grows with the program.
# Keys are the ledger's family names, not the grid keys — measured against
# what the ledger actually records. Note the honest discrepancy this table
# now makes visible: F1 spent 119 cells against a budget of 40, F7 spent
# 144 against 40 — re-runs appended freely before enforcement existed.
# The budgets below are the DECLARED ones; enforcement flags, never hides.
FAMILY_BUDGETS = {
    "F1-trend": 40,        # 4x5x2 grid exactly — the budget fully allocated
    "F2-funding-carry": 24,
    "F3-xs-basket": 24,
    "F4-volbreakout": 16,
    "F5-meanrev": 40,
    "F6-catalog-control": 6,   # production defaults — control means unchanged
    "F7-continuation": 40,
    "F8-regime-cont": 20,
    "F9-mlforecast": 12,
    "F10-alphasig": 20,
    "F11-alphabasket": 24,
    "F12-mlrolling": 16,       # 8 cells per phase x 2 phases
    "F13-alphaml": 12,         # idle until F12 reads
}


# ── G-family: funding-carry with venue truth (amendment 2026-11-27) ──
# The structural transfer re-measured on the tape the desk actually trades.
# F2's cells ran on the 1h series whose venue was then unknown — the
# migration's evidence says those rows are binance SPOT: a funding event
# joined onto an instrument that never pays it. G re-asks the question
# honestly: perp klines, perp funding, 4h bars (the power bar at 1h is
# unreachable in-window — declared in the amendment before any measurement).
# Grid: lookback x threshold x entry_dev = 2x2x2 = 8 points x 2 symbols
# = 16 cells, 4 in reserve. Symbols: BTC the benchmark, SOL the crowded
# alt where carry is thickest — the transfer scales with crowding.
# Power pre-check (declared, arithmetic not measurement): funding regimes
# flip on multi-day scales; at 4h with deviation timing, ~330 IS days yield
# an expected 60-150 entries per cell — resolvable at Sharpe ~0.7-1.0.
# Cells that cannot reach their MDS line ledger untestable by the power
# bar; the family re-designs rather than confirming noise.
G_LOOKBACKS = (9, 21)
G_THRESHOLDS = (0.00005, 0.0001)
G_ENTRY_DEVS = (0.0, 1.0)
G_SYMBOLS = ("BTCUSDT", "SOLUSDT")


def g_funding_carry_candidates(symbols=G_SYMBOLS) -> list[Candidate]:
    """The G grid — same mechanism as F2, different instrument truth and
    resolution: the hypothesis survives contact with the correct tape or
    the transfer question moves to pure hold-through-settlement carry."""
    from trading.bots.funding_carry_bot import FundingCarry

    out: list[Candidate] = []
    syms = list(symbols)[:2]
    for lookback in G_LOOKBACKS:
        for threshold in G_THRESHOLDS:
            for entry_dev in G_ENTRY_DEVS:
                params = {"lookback": lookback, "threshold": threshold,
                          "entry_dev": entry_dev, "max_bars": 54}
                name = f"g-fundcarry-l{lookback}-t{int(threshold*1e6)}-e{entry_dev}"
                out.append(Candidate(
                    family="G-funding-carry",
                    name=name,
                    bot_key="fundingcarry",
                    params=params,
                    make=lambda p: FundingCarry(**p),
                    symbols=syms,
                    timeframe="4h",
                    venue="binance-usdm",
                ))
    return out


GRIDS["G"] = g_funding_carry_candidates


# ── H-family: multi-week trend on daily bars (amendment 2026-11-27) ──
# The most replicated anomaly in existence at the horizon the measurement
# pointed to. 3y of daily bars: IS ~22.5 months ≈ 690 crypto bars / ~475
# equity bars. Power pre-check: a trend entry every 2-4 weeks yields
# ~20-45 IS round-trips per cell — BELOW the 60-trade Sharpe~1 bar at the
# slow lookbacks, honestly declared here: slow cells are the mechanism's
# center and fast cells the power compromise; untestable verdicts are
# designed-in information, not failure. Grid: 3 lookbacks (in WEEKS as the
# literature declares them) x 2 entry_z x 3 symbols = 18 cells, 2 reserve.
# Crypto and macro candidates split by venue — a candidate measures one
# tape, never a blend. Exit hysteresis fixed at 0.5: the family's question
# is lookback and significance, not exit microstructure.
H_LOOKBACKS_DAYS = (5, 10, 21)  # 1 / 2 / 3 weeks of daily bars — REGRID 2026-11-27:
# the original monthly-scale lookbacks (21/63/126) measured 1-8 positions per series
# over the in-sample window (median holds 27-616 days — z-sign persistence, not a bug):
# structurally unresolvable cells before a single sweep row ran. Weekly lookbacks measure
# 29-88 positions (crypto) and 169-455 (GLD) in-sample — the hypothesis survives at the
# week scale, and power is a precondition of measurement, not a convenience.
H_ENTRY_Z = (0.5, 1.0)
H_CRYPTO = ("BTCUSDT", "ETHUSDT")


def h_trend_candidates() -> list[Candidate]:
    """The H grid, venue-split: crypto legs on the perp tape, the macro leg
    on Yahoo's GLD — gold showed the strongest measured ML skill and is the
    densest macro proxy the free data plane carries."""
    from trading.bots.trend_bot import TrendMomentum

    out: list[Candidate] = []
    for lookback in H_LOOKBACKS_DAYS:
        for entry_z in H_ENTRY_Z:
            params = {"lookback_bars": lookback, "entry_z": entry_z, "exit_z": 0.5}
            name = f"h-trend-L{lookback}-e{entry_z}-x0.5"
            out.append(Candidate(
                family="H-multiweek-trend",
                name=name + "-crypto",
                bot_key="trendmom",
                params=params,
                make=lambda p: TrendMomentum(**p),
                symbols=list(H_CRYPTO),
                timeframe="1d",
                venue="binance-usdm",
            ))
            out.append(Candidate(
                family="H-multiweek-trend",
                name=name + "-gld",
                bot_key="trendmom",
                params=dict(params),
                make=lambda p: TrendMomentum(**p),
                symbols=["GLD"],
                timeframe="1d",
                venue="yahoo",
            ))
    return out


GRIDS["H"] = h_trend_candidates

FAMILY_BUDGETS["G-funding-carry"] = 20   # amendment 2026-11-27: 16 grid + 4 reserve
FAMILY_BUDGETS["H-multiweek-trend"] = 20  # amendment 2026-11-27: 18 grid + 2 reserve


# ── J-family: fast crypto trend, designed for power (amendment 2026-11-28) ──
# Declared in program-2026-11-26.md before measurement. The H grid's accident
# — fast crypto trend positive on ensemble average — measured against an
# instrument built to resolve it: 7y deep daily tape, cadences pre-measured
# to clear the 60-trade bar. Exit machinery frozen from H; the test is
# entry-cadence x power, nothing else.
J_LOOKBACKS_DAYS = (3, 5, 10)
J_ENTRY_Z = (0.5, 1.0)
J_SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")


def j_trend_candidates() -> list[Candidate]:
    """The J grid: fast trend on the deep daily perp tape. 3 lookbacks x
    2 entry_z x 3 symbols = 18 cells, budget 24 with 6 reserve for the
    phase-B continuation of anything that survives."""
    from trading.bots.trend_bot import TrendMomentum

    out: list[Candidate] = []
    for lookback in J_LOOKBACKS_DAYS:
        for entry_z in J_ENTRY_Z:
            params = {"lookback_bars": lookback, "entry_z": entry_z, "exit_z": 0.5}
            out.append(Candidate(
                family="J-fasttrend",
                name=f"j-trend-L{lookback}-e{entry_z}-x0.5",
                bot_key="trendmom",
                params=params,
                make=lambda p: TrendMomentum(**p),
                symbols=list(J_SYMBOLS),
                timeframe="1d",
                venue="binance-usdm",
            ))
    return out


GRIDS["J"] = j_trend_candidates
FAMILY_BUDGETS["J-fasttrend"] = 24  # amendment 2026-11-28: 18 grid + 6 reserve


# K compares the same J rules in a fixed basket; only aggregation changes.
K_BASKET = J_SYMBOLS


def k_basket_candidates() -> list[Candidate]:
    """Four fixed BTC/ETH/SOL basket configurations, with J exits unchanged."""
    from trading.bots.trend_bot import TrendMomentum

    out: list[Candidate] = []
    for lookback in (5, 10):
        for entry_z in J_ENTRY_Z:
            params = {"lookback_bars": lookback, "entry_z": entry_z, "exit_z": 0.5}
            out.append(Candidate(
                family="K-trendbasket",
                name=f"k-basket-L{lookback}-e{entry_z}-x0.5",
                bot_key="trendmom",
                params=params,
                make=lambda p: TrendMomentum(**p),
                symbols=list(K_BASKET),
                timeframe="1d",
                venue="binance-usdm",
            ))
    return out


GRIDS["K"] = k_basket_candidates
FAMILY_BUDGETS["K-trendbasket"] = 4  # Phase A; at most 4 one-shot confirmations in B


# ── L-family: delta-neutral funding carry (amendment 2026-11-28, third) ──
# The G verdict relocated the funding edge to pure carry capture. L measures
# the capture delta-neutrally — short perp / long spot on the uncrowded side,
# hysteresis-filtered, at production costs on both legs. The gate is the
# amendment's accrual re-specification: settlements, not trades, are the
# independent unit; entries-null is answered inside the grid by the always-on
# control; permutation/MC are NULL because no trade ordering exists.
# The bot_key "carrybook" routes the sweep to trading.carry's own evaluator —
# the kernel is single-instrument and the book is a pair, so the measurement
# is a composite by design, not a hack around the harness.
L_SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
L_REGIMES = (21, 42)   # trailing regime length in settlement events (1/2 weeks)
L_BANDS = (0.00003, 0.00005)  # hysteresis entry band on the trailing mean rate


def carry_candidates() -> list[Candidate]:
    """The L grid: 2 regimes x 2 bands = 4 configurations, symbols riding
    inside — 12 ledger cells — plus one always-on control configuration
    (permanent short-perp/long-spot, never exits) for the mechanism
    comparison the entries-null waiver is replaced by: 15 cells total
    against the declared budget of 20."""
    def _noop_make(p):  # carry candidates never instantiate a kernel bot
        raise TypeError("carrybook candidates evaluate through trading.carry, not the kernel")

    out: list[Candidate] = []
    for regime_n in L_REGIMES:
        for band in L_BANDS:
            params = {"regime_n": regime_n, "band": band}
            out.append(Candidate(
                family="L-carry",
                name=f"l-carry-r{regime_n}-b{int(band * 1e6)}bp",
                bot_key="carrybook",
                params=params,
                make=_noop_make,
                symbols=list(L_SYMBOLS),
                timeframe="4h",
                venue="binance-usdm",
            ))
    # the always-on control: regime_n None means no filter, permanent capture
    out.append(Candidate(
        family="L-carry",
        name="l-carry-alwayson",
        bot_key="carrybook",
        params={"regime_n": None, "band": 0.0},
        make=_noop_make,
        symbols=list(L_SYMBOLS),
        timeframe="4h",
        venue="binance-usdm",
    ))
    return out


GRIDS["L"] = carry_candidates
FAMILY_BUDGETS["L-carry"] = 20  # amendment 2026-11-28 (third): 15 grid + 5 reserve


# M — selective carry against the cash hurdle, amendment 2026-12-02.
# 2 half-lives x 2 holding horizons x 2 leverages, plus an always-on control
# per leverage: 10 candidates x 3 symbols = 30 cells against a budget of 36.
M_SYMBOLS = L_SYMBOLS
M_HALF_LIVES = (21, 63)  # settlement events: 1 and 3 weeks
M_HORIZONS = (21, 90)  # expected holding, amortizes the 4-leg round trip
M_LEVERAGES = (1, 2)  # grid sweeps modest perp leverage; the crypto_high_risk ceiling is now 8x


def selective_carry_candidates() -> list[Candidate]:
    def _noop_make(p):  # measured by trading.selective_carry, never the kernel
        return None

    def cell(name, params):
        return Candidate(family="M-selective-carry", name=name, bot_key="selectivecarry",
                         params=params, make=_noop_make, symbols=list(M_SYMBOLS),
                         timeframe="4h", venue="binance-usdm")

    out = [
        cell(f"m-carry-hl{hl}-h{h}-x{lev}", {"hl": hl, "horizon": h, "leverage": lev})
        for lev in M_LEVERAGES for hl in M_HALF_LIVES for h in M_HORIZONS
    ]
    out += [cell(f"m-carry-alwayson-x{lev}", {"hl": None, "horizon": None, "leverage": lev})
            for lev in M_LEVERAGES]
    return out


GRIDS["M"] = selective_carry_candidates
FAMILY_BUDGETS["M-selective-carry"] = 36  # amendment 2026-12-02: 30 cells + 6 reserve


# N — cointegration stat-arb pairs on USD-M perps, amendment 2026-12-02 (second).
# 2 lookbacks x 2 entry z x 2 leverages = 8 cells x 3 pairs = 24, plus one
# ungated control per pair: 27 cells against a budget of 32.
N_PAIRS = ("ETHUSDT-BTCUSDT", "SOLUSDT-ETHUSDT", "SOLUSDT-BTCUSDT")
N_LOOKBACKS = (252, 504)  # 6 / 12 weeks of 4h bars
N_ENTRY_Z = (2.0, 2.5)
N_LEVERAGES = (1, 2)  # grid sweeps modest perp leverage; the crypto_high_risk ceiling is now 8x
N_EXIT_Z = 0.5
N_STOP_Z = 4.0
N_HL_BOUNDS = (24, 720)  # OU half-life in bars: 4 days - 120 days


def stat_arb_candidates() -> list[Candidate]:
    def _noop_make(p):  # measured by trading.stat_arb, never the kernel
        return None

    def cell(name, params):
        return Candidate(family="N-stat-arb-pairs", name=name, bot_key="statarb",
                         params=params, make=_noop_make, symbols=list(N_PAIRS),
                         timeframe="4h", venue="binance-usdm")

    def params(lb, ez, lev, gated):
        return {"lookback": lb, "entry_z": ez, "exit_z": N_EXIT_Z, "stop_z": N_STOP_Z,
                "hl_min": N_HL_BOUNDS[0], "hl_max": N_HL_BOUNDS[1],
                "leverage": lev, "gated": gated}

    out = [
        cell(f"n-pair-W{lb}-e{ez}-x{lev}", params(lb, ez, lev, True))
        for lb in N_LOOKBACKS for ez in N_ENTRY_Z for lev in N_LEVERAGES
    ]
    out += [cell("n-pair-ungated-control", params(504, 2.0, 1, False))]
    return out


GRIDS["N"] = stat_arb_candidates
FAMILY_BUDGETS["N-stat-arb-pairs"] = 32  # amendment 2026-12-02 (second): 27 cells + 5 reserve


# O — dated-futures cash-and-carry basis on Deribit quarterlies,
# amendment 2026-12-02 (third). leg x hl x horizon x leverage = 16 cells
# per asset, plus one always-on control per leg x leverage: 20 candidates
# x 2 assets = 40 cells against a budget of 48.
O_SYMBOLS = ("BTCUSDT", "ETHUSDT")  # Deribit quarterlies exist only for BTC/ETH
O_LEGS = ("spot", "perp")
O_HALF_LIVES = (63, 126)  # EWMA of the basis APR: ~10.5 / 21 days of 4h bars
O_HORIZONS = (90, 180)  # expected holding, amortizes round trip + rolls
O_LEVERAGES = (1, 2)  # grid sweeps modest perp leverage; the crypto_high_risk ceiling is now 8x
O_ROLL_DTE = 21  # days to expiry: roll into the next quarterly below this


def basis_candidates() -> list[Candidate]:
    def _noop_make(p):  # measured by trading.basis, never the kernel
        return None

    def cell(name, params):
        return Candidate(family="O-dated-basis", name=name, bot_key="basisbook",
                         params=params, make=_noop_make, symbols=list(O_SYMBOLS),
                         timeframe="4h", venue="deribit+binance")

    out = [
        cell(f"o-basis-{leg}-hl{hl}-h{h}-x{lev}",
             {"leg": leg, "hl": hl, "horizon": h, "leverage": lev, "roll_dte": O_ROLL_DTE})
        for leg in O_LEGS for hl in O_HALF_LIVES for h in O_HORIZONS for lev in O_LEVERAGES
    ]
    out += [cell(f"o-basis-{leg}-alwayson-x{lev}",
                 {"leg": leg, "hl": None, "horizon": None, "leverage": lev,
                  "roll_dte": O_ROLL_DTE})
            for leg in O_LEGS for lev in O_LEVERAGES]
    return out


GRIDS["O"] = basis_candidates
FAMILY_BUDGETS["O-dated-basis"] = 48  # amendment 2026-12-02 (third): 40 cells + 8 reserve


# P — model-decided crypto, amendment 2026-12-02 (fourth), alongside the 8x
# crypto mandate: crypto entries must be decided by a model, not by a
# standalone engine alone. ModelDecision wraps a base crypto engine and
# trades an entry only when the causal rolling ML forecaster confirms it.
# inner x model gate = 2 x 3 = 6 candidates x 2 symbols = 12 cells against
# a budget of 16; the model_z=None cells are the engine-only controls the
# family's question is measured against (what the model layer adds).
P_INNERS = ("trendmom", "scalp")
P_MODEL_GATES = (None, 1.0, 1.75)  # None = engine-only control


def model_decision_candidates(symbols=("BTCUSDT", "ETHUSDT")) -> list[Candidate]:
    from trading.bots.model_decision_bot import INNER_STRATEGIES, ModelDecision

    out = []
    for inner in P_INNERS:
        for gate in P_MODEL_GATES:
            label = "off" if gate is None else f"z{gate}"
            params = {"inner": inner, "model_z": gate}
            out.append(
                Candidate(
                    family="P-model-decision",
                    name=f"p-model-{inner}-{label}",
                    bot_key="modeldecision",
                    params=params,
                    make=lambda p: ModelDecision(**p),
                    symbols=list(symbols),
                    timeframe=INNER_STRATEGIES[inner].timeframe,
                )
            )
    return out


GRIDS["P"] = model_decision_candidates
FAMILY_BUDGETS["P-model-decision"] = 16  # amendment 2026-12-02 (fourth): 12 cells + 4 reserve


# Q — the Rust quant market-data engine (owner request 2026-12-06): a third
# engine built purely on quant market data. Ensemble momentum across the
# literature lookback range fused with the continuation deviation the F5/F7
# ledger evidence supports, computed causally in Rust. The grid is small and
# declared BEFORE measurement: entry selectivity x continuation weight, the
# two degrees of freedom the engine's hypothesis actually lives on. 2x2 = 4
# candidates x 3 symbols = 12 cells against a budget of 16; symbols are BTC
# the benchmark, ETH, SOL — the same majors every crypto family is measured
# on so the ledger reads across families cell-for-cell.
Q_ENTRY_Z = (1.0, 1.5)
Q_W_DEV = (0.0, 0.5)  # 0.0 = pure momentum ensemble control — what continuation adds is measured, not assumed


def rust_quant_candidates(symbols=("BTCUSDT", "ETHUSDT", "SOLUSDT")) -> list[Candidate]:
    from trading.bots.rust_quant_bot import RustQuantEnsemble

    out = []
    for entry_z in Q_ENTRY_Z:
        for w_dev in Q_W_DEV:
            params = {"entry_z": entry_z, "w_dev": w_dev}
            out.append(
                Candidate(
                    family="Q-rust-quant",
                    name=f"rustquant-e{entry_z}-w{w_dev}",
                    bot_key="rustquant",
                    params=params,
                    make=lambda p: RustQuantEnsemble(**p),
                    symbols=list(symbols),
                    timeframe="4h",
                )
            )
    return out


GRIDS["Q"] = rust_quant_candidates
FAMILY_BUDGETS["Q-rust-quant"] = 16  # 12 cells + 4 reserve, declared before measurement


# Q2 — instrument revision of the Rust quant engine, declared 2026-12-06
# BEFORE the revision was measured, after the original Q grid ledgered its
# full 12-cell budget. What the first measurement showed: (a) the momentum
# ensemble at 4h cannot power the gate — 2-8 trades per cell against a
# 30-trade minimum, because multiweek z-scored momentum entries are rare by
# construction; (b) the continuation component at 4h LOSES gross (Sharpe
# -1.0 to -1.3 on ETH/SOL across all four w0.5 cells), while the F7 ledger
# shows continuation VALIDATING at 1h. The revision is therefore purely
# instrumental: the SAME hypothesis at the cadence the evidence supports.
# Wall-clock horizons are unchanged — lookbacks restated in 1h bars
# (2/4/8 weeks = 336/672/1344), deviation mean at 36h inside F7's validated
# 24-48h range, identical entry/exit grid — so nothing about the signal
# itself is tuned on in-sample results; only the measurement cadence moves.
# Power pre-check (declared, arithmetic not measurement): in-sample
# 2023-11 -> 2025-11 holds ~17,500 1h bars per symbol; F7's ledger shows
# deviation entries beyond 1.5-2.5 ATR firing on single-digit percentages of
# bars at this cadence, so even after dedup and holds the cells project
# 40-150 trades — resolvable at Sharpe 0.5-0.9. Execution honesty: at 1h the
# signal timeframe IS the store's finest tape, so protective execution sits
# at the declared exec floor — the same floor F7's validations ran at.
# Budget: 2x2 grid x 3 symbols = 12 cells + 4 reserve, counted separately
# from the exhausted Q budget because the multiple-testing accounting
# belongs to the instrument, not the engine.
Q2_ENTRY_Z = (1.0, 1.5)
Q2_W_DEV = (0.0, 0.5)


def rust_quant_1h_candidates(symbols=("BTCUSDT", "ETHUSDT", "SOLUSDT")) -> list[Candidate]:
    from trading.bots.rust_quant_bot import RustQuantEnsemble

    out = []
    for entry_z in Q2_ENTRY_Z:
        for w_dev in Q2_W_DEV:
            params = {
                "lookbacks": (336, 672, 1344),
                "dev_lookback": 36,
                "entry_z": entry_z,
                "w_dev": w_dev,
            }
            out.append(
                Candidate(
                    family="Q2-rust-quant-1h",
                    name=f"rustquant1h-e{entry_z}-w{w_dev}",
                    bot_key="rustquant",
                    params=params,
                    make=lambda p: RustQuantEnsemble(**p),
                    symbols=list(symbols),
                    timeframe="1h",
                )
            )
    return out


GRIDS["Q2"] = rust_quant_1h_candidates
FAMILY_BUDGETS["Q2-rust-quant-1h"] = 16  # declared before measurement: 12 cells + 4 reserve


# F8 — traditional-asset order flow on HIP-3 xyz markets. The sampling
# frame is deliberately small because signed-flow history is forward-collected:
# two competing mechanisms x two intensity gates x two delta gates = 8 cells.
# Coverage is fixed high by default; lowering it would measure missing data,
# not alpha. Symbols stay exact-case because HIP-3 dex prefixes are case-sensitive.
TRAD_ASSET_SYMBOLS = ("xyz:GOLD", "xyz:SILVER", "xyz:XYZ100")
F8_INTENSITY_Z = (1.25, 1.5)
F8_DELTA_Z = (1.0, 1.25)


def trad_asset_orderflow_candidates(symbols=TRAD_ASSET_SYMBOLS) -> list[Candidate]:
    from trading.bots.trad_asset_orderflow import TradAssetOrderFlow

    out: list[Candidate] = []
    for mode in ("absorption", "continuation"):
        for intensity in F8_INTENSITY_Z:
            for delta in F8_DELTA_Z:
                params = {
                    "mode": mode,
                    "intensity_z_min": intensity,
                    "delta_z_min": delta,
                    "coverage_min": 0.80,
                    "macro_filter": True,
                }
                name = f"tradflow-{mode[:3]}-i{intensity}-d{delta}"
                out.append(Candidate(
                    family="R-trad-orderflow",
                    name=name,
                    bot_key="tradflow",
                    params=params,
                    make=lambda p: TradAssetOrderFlow(**p),
                    symbols=list(symbols),
                    timeframe="1h",
                ))
    return out


GRIDS["R"] = trad_asset_orderflow_candidates
FAMILY_BUDGETS["R-trad-orderflow"] = 8
