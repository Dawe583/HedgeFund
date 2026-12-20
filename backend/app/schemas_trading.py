"""Pydantic contracts for the trading API (app/routers/trading.py).

A separate module from schemas.py on purpose: schemas.py is the wealth
plane's contract monolith (~150 classes), and the trading plane has its own
lifecycle, its own database tables and its own consumers. Merging them would
couple two planes that the architecture keeps apart; the wire contract is
what they share, and that contract lives here, once — the frontend's
schema.d.ts is generated from these models, so there is exactly one source
of truth and no hand-written types anywhere downstream.

Wire notes: datetimes are ISO strings (pydantic serializes datetime to
isoformat, identical to what the pre-model payloads carried); nullable
branches are explicit null, never omitted keys; the verdict is lowercase
"validated" | "rejected" | "insufficient_data".
"""

from __future__ import annotations

import datetime as dt
from math import isclose, prod
from typing import Any, Literal

from pydantic import BaseModel, Field, FiniteFloat, model_validator
from trading.portfolio_replay import (
    HOLDOUT_END, HOLDOUT_START, HOLDOUT_WEEKS, STRESS_DRAWDOWN_LIMIT,
)

TradingVenue = Literal["default", "hyperliquid"]


class TradingPortfolioMetrics(BaseModel):
    net_return: FiniteFloat = Field(ge=-1)
    max_drawdown: FiniteFloat = Field(ge=0, le=1)
    peak_gross: FiniteFloat = Field(ge=0, le=1)
    avg_crypto_exposure: FiniteFloat = Field(ge=0, le=1)
    turnover: FiniteFloat = Field(ge=0)
    fees_slippage: FiniteFloat = Field(ge=0)
    funding: FiniteFloat


class TradingPortfolioCase(BaseModel):
    profile: Literal["balanced", "crypto_tilted", "cash"]
    rule: Literal["trend", "passive", "cash"]
    crypto_target: FiniteFloat = Field(ge=0, le=1)
    base: TradingPortfolioMetrics
    stress: TradingPortfolioMetrics


class _TradingPortfolioResults(BaseModel):
    window_start: dt.date
    window_end: dt.date
    input_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    bars: int = Field(gt=0)
    gross_ceiling: Literal[1.0]
    initial_cash: FiniteFloat = Field(gt=0)
    deployed_target: FiniteFloat = Field(gt=0, le=1)
    cases: list[TradingPortfolioCase] = Field(min_length=5, max_length=5)

    @model_validator(mode="after")
    def verify_comparisons(self):
        expected = [
            ("balanced", "trend", .225), ("balanced", "passive", .225),
            ("crypto_tilted", "trend", .45), ("crypto_tilted", "passive", .45), ("cash", "cash", 0),
        ]
        if [(r.profile, r.rule, r.crypto_target) for r in self.cases] != expected:
            raise ValueError("report is missing its fixed portfolio comparisons")
        if self.bars != (self.window_end - self.window_start).days * 6:
            raise ValueError("report window and 4-hour count disagree")
        return self


class TradingPortfolioReport(_TradingPortfolioResults):
    protocol: Literal["portfolio-replay-v1"]
    source: Literal["synthetic", "cached"]
    evidence: Literal["insufficient_data"]


class _TradingPortfolioHoldout(BaseModel):
    protocol: Literal["portfolio-replay-prospective-v1"]
    source: Literal["prospective"]
    window_start: dt.date
    window_end: dt.date
    weeks: Literal[HOLDOUT_WEEKS]
    stress_drawdown_limit: Literal[STRESS_DRAWDOWN_LIMIT]

    @model_validator(mode="after")
    def verify_window(self):
        if (self.window_start.isoformat(), self.window_end.isoformat()) != (HOLDOUT_START, HOLDOUT_END):
            raise ValueError("prospective window is fixed")
        return self


class TradingPortfolioHoldoutPending(_TradingPortfolioHoldout):
    model_config = {"extra": "forbid"}

    evidence: Literal["pending"]


class TradingPortfolioComparison(BaseModel):
    weekly_stress_trend: list[FiniteFloat] = Field(min_length=HOLDOUT_WEEKS, max_length=HOLDOUT_WEEKS)
    weekly_stress_passive: list[FiniteFloat] = Field(min_length=HOLDOUT_WEEKS, max_length=HOLDOUT_WEEKS)
    stress_excess_return: FiniteFloat
    stress_passive_tilt_effect: FiniteFloat
    stress_lower_bound_2w: FiniteFloat
    stress_lower_bound_4w: FiniteFloat
    meets_research_hurdle: bool


class TradingPortfolioHoldoutCompleted(_TradingPortfolioHoldout, _TradingPortfolioResults):
    evidence: Literal["completed"]
    comparison: TradingPortfolioComparison

    @model_validator(mode="after")
    def verify_comparison(self):
        pair = self.comparison
        trend, passive = self.cases[2].stress, self.cases[3].stress
        for weekly, result in ((pair.weekly_stress_trend, trend), (pair.weekly_stress_passive, passive)):
            if min(weekly) <= -1 or not isclose(prod(1 + r for r in weekly) - 1, result.net_return, abs_tol=1e-12):
                raise ValueError("weekly returns do not reconcile with the stress book")
        excess = trend.net_return - passive.net_return
        tilt = passive.net_return - self.cases[1].stress.net_return
        hurdle = min(excess, pair.stress_lower_bound_2w, pair.stress_lower_bound_4w) > 0 and (
            trend.max_drawdown < STRESS_DRAWDOWN_LIMIT
        )
        if (not isclose(excess, pair.stress_excess_return, abs_tol=1e-12)
                or not isclose(tilt, pair.stress_passive_tilt_effect, abs_tol=1e-12)
                or pair.meets_research_hurdle != hurdle):
            raise ValueError("prospective comparison does not reconcile with the stress results")
        return self


TradingPortfolioArtifact = TradingPortfolioReport | TradingPortfolioHoldoutPending | TradingPortfolioHoldoutCompleted


class TradingPortfolioReplay(BaseModel):
    state: Literal["absent", "invalid", "available"]
    report: TradingPortfolioArtifact | None = None


class TradingStatusBot(BaseModel):
    """One paper bot's last feed-health snapshot.

    None means the runner has not written that fact yet — never a fabricated
    healthy zero. The watchdog and dashboard must distinguish unknown from
    fresh, because a dead feed that looks active is the failure mode this
    surface exists to expose.
    """

    bot: str
    running: bool
    symbol: str | None = None
    timeframe: str | None = None
    feed_stale: bool | None = None
    bars_silent_s: float | None = None
    quote_alive_until: dt.datetime | None = None
    never_delivered: bool | None = None
    timeout_s: float | None = None
    missed_bars: int | None = None
    backfilled_bars: int | None = None
    last_evaluation: dict[str, Any] | None = None
    feed_written_at: dt.datetime | None = None


class TradingStatus(BaseModel):
    engine_state: Literal["offline", "running"]
    last_tick_at: dt.datetime | None
    db_ok: bool
    strategies_registered: int
    validations_total: int
    venue: TradingVenue = "default"
    book: Literal["main", "crypto", "tradflow"] | None = None
    available_venues: list[TradingVenue] = Field(default_factory=lambda: ["default"])
    bots: list[TradingStatusBot] = Field(default_factory=list)


class TradingRailExposure(BaseModel):
    instrument_notional: float
    gross_notional: float
    symbol_cap: float
    gross_cap: float


class TradingRailDivergence(BaseModel):
    """The divergence budget as the version declared it, plus the feed
    counters the live process measures against it. None on the wire means
    the snapshot predates slice 5 — never zeros, because zero is a claim."""

    budget_dev_ticks: float
    budget_entry_lag_bars: int
    budget_missed_bars: int
    missed_bars: int
    backfilled_bars: int


class TradingBotRails(BaseModel):
    """One bot's rail state as the desk's snapshot last wrote it — every
    number the rails themselves computed, plus the exposure book's slice.
    `asof` is the snapshot's write time: the UI says when this was true,
    because a rail state without a clock is a rumor."""

    bot: str
    asof: str | None
    equity: float
    peak_equity: float
    drawdown_pct: float
    killswitch_dd_pct: float
    kill_tripped: bool
    daily_loss: float
    daily_loss_limit: float
    daily_loss_consumed: float
    daily_breached: bool
    loss_streak: int
    max_losses: int
    cooldown_remaining_s: float
    vetoes_total: int
    exposure: TradingRailExposure | None
    divergence: "TradingRailDivergence | None" = None




class TradingRiskEvent(BaseModel):
    id: int
    created_at: dt.datetime | None
    bot: str
    symbol: str
    rail: str
    decision: str
    inputs: dict[str, Any]


class TradingRailsStatus(BaseModel):
    """The desk's rail state at a glance. `bots` empty is the honest answer
    for an engine that never ran — and for the M3 end state of a registry
    with zero validated strategies: rails exist, nothing trades beneath
    them, and the strip says so."""

    manual_killswitch: bool
    manual_killswitch_available: bool
    manual_killswitch_note: str
    halt_sentinel: bool
    halt_sentinel_path: str
    bots: list[TradingBotRails]
    recent_events: list[TradingRiskEvent]
    # today's refused entries (UTC day, server clock) — the slice-5 veto tape:
    # every entry the caps or the rails said no to, with the inputs the
    # refusal stood on. Empty is the honest answer — a day with no vetoes
    # is a day the rails were never tested, which is information too.
    vetoes_today: list[TradingRiskEvent]


class TradingStrategy(BaseModel):
    key: str
    name: str
    timeframe: str
    symbols: list[str]
    description: str
    registered: bool


class TradingRunMetrics(BaseModel):
    win_rate: float
    profit_factor: float
    sharpe: float
    max_dd_pct: float
    total_return_pct: float


class TradingValidationSummary(BaseModel):
    permutation_p: float | None
    sharpe_ci_lo: float | None
    sharpe_ci_hi: float | None
    wf_positive_folds: int
    wf_total_folds: int


class TradingRunItem(BaseModel):
    id: int
    bot: str
    symbol: str
    timeframe: str
    started_at: dt.datetime | None
    trades_count: int
    metrics: TradingRunMetrics
    verdict: str | None
    validation: TradingValidationSummary | None
    created_at: dt.datetime | None
    engine_version: str | None


class TradingProvenance(BaseModel):
    seed: int
    data_source: str
    data_rows: int
    data_start: str
    data_end: str


class TradingEquityPoint(BaseModel):
    t: str
    equity: float


class TradingTradeEvidence(BaseModel):
    entry_time: str
    exit_time: str
    side: str
    qty: float
    entry_price: float
    exit_price: float
    pnl: float


class TradingRunDetail(TradingRunItem):
    params: dict[str, Any]
    provenance: TradingProvenance | None
    reasons: list[str]
    prob_positive: float | None
    sharpe_actual: float | None
    min_trades_required: int | None
    equity_curve: list[TradingEquityPoint] | None
    trades: list[TradingTradeEvidence] | None
    equity_fan: "TradingEquityFan | None" = None


class TradingPosition(BaseModel):
    """One open position, exactly what the OpenPosition row carries.

    age_seconds is server-computed at read time so the UI never re-derives
    age from clock-synchronized arithmetic — one measurement, one clock.
    signal_time is nullable because rows from before the kernel migration
    never carried it (the model's own comment); null is the honest answer.
    There is no rearmed state on the wire: rearm is kernel memory, never
    persisted — a position a restart re-armed IS the same position.
    """

    id: int
    bot: str
    symbol: str
    side: str
    qty: float
    entry_price: float
    stop_loss: float
    take_profit: float
    opened_at: dt.datetime
    age_seconds: float
    confidence: float
    signal_time: dt.datetime | None
    gate_source: str
    # slice-5 per-fill divergence evidence: deviation in ticks from the
    # role-implied reference (the filling bar's close for the market entry),
    # and timing lag against the signal(k-1)→close(k) contract. Null means
    # unmeasured — the row predates slice 5, or the reference bar was
    # honestly unknowable
    entry_dev_ticks: float | None
    entry_ref_price: float | None
    entry_lag_bars: int | None
    # Booked hourly funding accrued on this open position (from funding_open/<bot>
    # KV state matching this row id). Null when no funding has been booked.
    funding_pnl: float | None = None
    # Hyperliquid books use timestamped venue marks; the default book uses
    # research closes. Missing evidence leaves all three fields null.
    mark_price: float | None = None
    marked_at: dt.datetime | None = None
    unrealized_pnl: float | None = None


class TradingClosedTrade(BaseModel):
    """One settled round-trip the desk wrote — the recent evidence strip."""

    id: int
    bot: str
    symbol: str
    side: str
    qty: float
    entry_price: float
    exit_price: float
    exit_reason: str | None = None
    stop_loss_at_exit: float | None = None
    take_profit_at_exit: float | None = None
    entry_time: dt.datetime
    exit_time: dt.datetime
    pnl: float
    fees: float
    confidence: float
    mode: str
    gate_source: str
    entry_dev_ticks: float | None
    exit_dev_ticks: float | None
    entry_lag_bars: int | None
    # the provenance drill-down anchor: the signal bar's own timestamp, null
    # on rows written before the recording seam. `signal_chain` is the joined
    # emission's outcome and sizing chain — empty dict when the chain is
    # honestly unwalkable (pre-seam rows, or a restarted desk whose memory
    # of the emission died with the process that recorded it).
    signal_time: dt.datetime | None = None
    signal_chain: dict[str, Any] = {}


class TradingDivergenceFillStats(BaseModel):
    """Per-fill drift evidence aggregated over the bot's closed trades —
    the mechanical divergence measurement, meaningful at n=1 because each
    fill is one kernel fact compared against its own bar."""

    measured_fills: int
    mean_abs_dev_ticks: float | None
    max_abs_dev_ticks: float | None
    max_entry_lag_bars: int | None
    breaches: int


class TradingDivergenceDistribution(BaseModel):
    """Paper-vs-backtest per-trade pnl positioning — present ONLY when both
    sides have ≥30 trades (the same statistical bar the validation gate
    sets). Descriptive, never inferential: no p-values over small
    autocorrelated samples."""

    bt_trades: int
    paper_trades: int
    bt_mean_pnl: float
    paper_mean_pnl: float
    bt_median_pnl: float
    paper_mean_within_bt_p5_p95: bool
    bt_p5: float
    bt_p95: float


class TradingBotDivergence(BaseModel):
    """One bot's divergence picture: the declared budget, the live feed
    counters, the aggregated per-fill evidence, and the distributional
    comparison when — and only when — the data volume makes it meaningful."""

    bot: str
    budget_dev_ticks: float | None
    budget_entry_lag_bars: int | None
    budget_missed_bars: int | None
    missed_bars: int | None
    backfilled_bars: int | None
    open_positions: list[TradingPosition]
    fills: TradingDivergenceFillStats
    distribution: TradingDivergenceDistribution | None
    distribution_note: str


class TradingDivergenceStatus(BaseModel):
    """/api/trading/divergence — the slice-5 surface. Bots come from two
    sources unioned: the rail snapshots (live processes) and the trade
    rows (evidence). Empty bots is the honest first-class answer."""

    bots: list[TradingBotDivergence]
    breach_events: list[TradingRiskEvent]


# --------------------------------------------------------------------------
# M4 control surfaces — the FIRST write endpoints of the trading router.
# The read endpoints above describe the engine; the models below describe
# the operator's hands on it. A control model that cannot audit itself is
# not a control.


class KillSwitchRequest(BaseModel):
    """POST /api/trading/kill-switch body. `enabled` is the direction of the
    throw: true halts entries desk-wide immediately (protective exits keep
    flowing — the switch refuses entries, never safety), false re-arms.
    `note` is optional going ON — speed beats paperwork in that direction —
    and MANDATORY coming OFF: re-arming a halted desk is the dangerous
    direction, and the audit row deserves the operator's own sentence for
    why, enforced server-side as a 422, never by browser chrome alone."""

    enabled: bool
    note: str = ""


class KillSwitchState(BaseModel):
    """The switch as persisted — the same truth GET /rails reads live."""

    tripped: bool
    note: str


class TradingApprovalResult(BaseModel):
    """What one POST …/approve produced: the approval row the human's assent
    became, the new state row when the registry's guards let it through,
    and the fingerprint the confirmation stood on."""

    approval_id: int
    state: str
    evidence: str
    fingerprint: str


class ApproveRequest(BaseModel):
    """POST /api/trading/registry/<id>/approve body. `fingerprint` is the
    exact digest GET /api/trading/registry served with the track record the
    human reviewed — the card's staleness check. If ANY input moved since
    (a trade settled, drift counters ticked, a validation landed) the digest
    no longer matches and the write is refused 409: re-basing is impossible,
    the human reviews the NEW track record. `note` is the operator's sentence
    on the approval row itself."""

    fingerprint: str
    note: str = ""


class TradingTrackRecord(BaseModel):
    """The paper track record summary the approval card carries (design §6):
    duration, trades, realized pnl — plus the drift counters, the live
    evidence of whether paper execution drifts from the contract. Explicit
    nulls when nothing has settled yet, never zeros: zero trades is a fact,
    zero pnl over zero trades would be a fiction."""

    trades_count: int
    realized_pnl: float | None
    span_days: float | None
    first_exit_at: dt.datetime | None
    last_exit_at: dt.datetime | None
    drift_fills_measured: int
    drift_breaches: int


class TradingVersionRisk(BaseModel):
    """Declared asset-class risk budget and modest approved leverage for a version."""

    declared: bool
    risk_profile: str | None
    label: str
    approved_leverage: float
    max_leverage: float
    risk_per_trade: float
    max_symbol_exposure: float
    max_gross_exposure: float
    killswitch_dd_pct: float
    daily_loss_pct: float
    flatten_on_kill: bool


class TradingRiskProfileSpec(BaseModel):
    """One named asset-class risk budget profile exposed by the engine."""

    key: str
    label: str
    description: str
    allowed_asset_classes: list[str]
    default_leverage: float
    max_leverage: float
    risk_per_trade: float
    max_symbol_exposure: float
    max_gross_exposure: float
    killswitch_dd_pct: float
    daily_loss_pct: float
    flatten_on_kill: bool


class TradingRiskPolicyDefault(BaseModel):
    leverage: float
    risk_per_trade: float
    max_symbol_exposure: float
    max_gross_exposure: float
    killswitch_dd_pct: float
    daily_loss_pct: float
    flatten_on_kill: bool


class TradingAssetClassBudget(BaseModel):
    asset_class: str
    max_gross_exposure: float


class TradingDeskRiskBudget(BaseModel):
    """Desk-wide gross and asset-class ceilings, as multiples of desk equity."""

    max_gross_exposure: float
    asset_class_caps: list[TradingAssetClassBudget]
    applies_to: str


class TradingRiskPolicy(BaseModel):
    """GET /api/trading/risk-policy — declared asset-class risk budgets and modest leverage caps."""

    policy_version: str
    profiles: list[TradingRiskProfileSpec]
    desk_budget: TradingDeskRiskBudget
    default_unregistered: TradingRiskPolicyDefault


class TradingRegistryVersion(BaseModel):
    """One strategy version with its lifecycle state, the evidence chain
    behind it, the paper track record, and the staleness fingerprint the
    approval flow consumes. `fingerprint` digests the inputs the approval
    card displays; a card confirmed after they moved answers 409."""

    version_id: int
    strategy_key: str
    name: str
    version: int
    state: str
    params: dict[str, Any]
    timeframe: str
    universe: list[str]
    code_hash: str
    validation_id: int | None
    state_since: dt.datetime | None
    state_evidence: str
    track_record: TradingTrackRecord
    fingerprint: str
    risk: TradingVersionRisk
    # the approval card this version is eligible for — "candidate_live" on a
    # paper version, null everywhere else. Null is the UI's cue to render a
    # row, never a card.
    pending_transition: str | None


class TradingRegistry(BaseModel):
    """GET /api/trading/registry — every registered version. Empty is the
    first-class answer: with zero validated strategies the lifecycle owns
    nothing, and the registry that shows nothing is the gate working."""

    versions: list[TradingRegistryVersion]

# --------------------------------------------------------------------------
# M4 dashboard additions: signals, per-strategy panels, validation queue,
# model registry — the §8 TRADING OPS + RESEARCH surfaces.


class TradingSignalItem(BaseModel):
    """One recorded emission — side, confidence, the signal bar's own time,
    and the outcome it met (entered / veto:* / below_confidence / no_atr /
    in_position / exited / flat_noop). `details` carries the sizing chain
    for entered and vetoed emissions: risk amount, stop distance, raw and
    rounded quantity, notional, the caps. Empty dict elsewhere, never
    invented numbers."""

    id: int
    created_at: dt.datetime | None
    bot: str
    symbol: str
    timeframe: str
    bar_time: dt.datetime | None
    side: str
    confidence: float
    outcome: str
    details: dict[str, Any]


class TradingSignalsToday(BaseModel):
    """GET /api/trading/signals/today — today's emissions per bot with the
    outcome counts. Empty rows is the first-class answer twice over: an
    engine that never ran has no emissions, and an engine whose strategies
    stayed silent has none either — the two read apart on the engine lamp,
    which is exactly why the lamp exists."""

    date: str
    signals: list[TradingSignalItem]


class TradingStrategyPanel(BaseModel):
    """One bot's per-strategy panel data: the cumulative realized net pnl
    curve derived from the desk's own closed trades (never estimated —
    equity_points rows are portfolio-wide, so a per-bot equity would be an
    allocation fiction), plus the count the panel captions with."""

    bot: str
    curve: list[TradingEquityPoint]
    trades_count: int


class TradingValidationQueueItem(BaseModel):
    """One version waiting at a gate, or a validation verdict with its
    reasons. `kind` distinguishes the two sentences: "awaiting" is a version
    in research state; "failure" is a validation row whose verdict is not
    validated, carrying the gate's own sentences. Awaiting versions carry no
    verdict numbers because none exist — explicit nulls, never zeros."""

    kind: str  # awaiting | failure
    version_id: int | None
    strategy_key: str | None
    version: int | None
    timeframe: str | None
    validation_id: int | None
    bot: str | None
    verdict: str | None
    reasons: list[str]
    created_at: dt.datetime | None
    permutation_p: float | None
    trades_n: int | None
    min_trades_required: int | None


class TradingValidationQueue(BaseModel):
    """GET /api/trading/validation-queue — versions awaiting the gates and
    the gate's failures with their reasons. Both lists empty is the honest
    answer for a pipeline with nothing in flight and nothing failed."""

    awaiting: list[TradingValidationQueueItem]
    failures: list[TradingValidationQueueItem]


class TradingModelVersionItem(BaseModel):
    """One ML model registry row: champion/challenger role, the OOS metrics
    the promotion gate measured, and the PSI drift when — and only when —
    it is honestly knowable. PSI is computed per retrain cycle and today
    travels inside the supervisor insight's text, never a column: null here
    is the documented answer, and the registry panel says where it lives."""

    id: int
    name: str
    version: int
    trained_at: dt.datetime | None
    train_window_days: int
    oos_accuracy: float
    oos_precision_long: float
    is_champion: bool
    role: str  # champion | challenger | retired
    psi_drift: float | None
    notes: str


class TradingModelRegistry(BaseModel):
    """GET /api/trading/model-registry — every ML model version with its
    promotion role and OOS evidence. Empty is the first-class answer: no
    retrain cycle has ever written a row."""

    models: list[TradingModelVersionItem]
    psi_note: str


class TradingEquityFan(BaseModel):
    """The bootstrap/permutation equity fan: percentile bands and sample
    paths over the trade steps of the validation's Monte Carlo. X is a step
    index (trade count along the path), not a clock — the fan answers
    "where could this path have gone", not "when"."""

    steps: list[int]
    initial_capital: float
    actual: list[float]
    band_p5: list[float]
    band_p25: list[float]
    band_p50: list[float]
    band_p75: list[float]
    band_p95: list[float]
    samples: list[list[float]]


# --------------------------------------------------------------------------
# M5 — the mandate machinery, built but never armed (design §6 layers 2-4).
# The models below describe consent, cards and the audit tape — surfaces
# whose honest-empty state is the design's expected M5 end state.


class MandateCreateRequest(BaseModel):
    """POST /api/trading/mandates body. The full cap set is echoed by the
    human in the request — every cap is a REQUIRED field, never defaulted
    server-side (consent_days is the single exception the design itself
    defaults, to 30 days). The reason is the mandate's nature: it is the
    human's written consent, and a consent the machine filled in for you is
    no consent at all. A form that forgets a number is refused at the door
    with 422, not guessed at — the same discipline the kill-switch's re-arm
    note follows. There is deliberately no automation path to this endpoint:
    the AI rule extends to trading as 'the model may never touch a mandate'."""

    version_id: int
    max_order_notional: float
    max_exposure: float
    instruments: list[str]
    max_trades_per_day: int
    consent_days: int = 30
    funding_min: float
    funding_max: float
    note: str = ""


class TradingMandate(BaseModel):
    """One immutable mandate row as the surface renders it: the cap set,
    the consent window with its expiry, and the integrity digest. `active`
    is the server's own verdict at render time — an expired mandate is
    shown, not hidden, because consent that lapsed is evidence too."""

    id: int
    version_id: int
    created_at: dt.datetime | None
    created_by: str
    max_order_notional: float
    max_exposure: float
    instruments: list[str]
    max_trades_per_day: int
    consent_days: int
    funding_min: float
    funding_max: float
    note: str
    mandate_hash: str
    expires_at: dt.datetime | None
    active: bool
    integrity_ok: bool


class TradingMandates(BaseModel):
    """GET /api/trading/mandates — every mandate row ever written, newest
    first. Empty is the first-class answer and the honest M5 end state:
    no mandate exists, the live path is unbuilt by design."""

    mandates: list[TradingMandate]


class OrderCardCreateRequest(BaseModel):
    """POST /api/trading/order-cards body. `chain` is the full decision
    chain the card carries — signal, sizing stages, rails state — exactly
    as design §6 layer 3 demands. The fingerprint is computed server-side
    from strategy state + mandate version and returned on the card; the
    client never supplies it (a client-supplied fingerprint would be a
    self-forged staleness check)."""

    version_id: int
    symbol: str
    side: str
    notional: float
    chain: dict[str, Any] = {}


class TradingOrderCard(BaseModel):
    """One order card: the intent, the decision chain, the fingerprint over
    strategy state + mandate version (never the live price — a card does
    not expire because the market moves), and the lifecycle state. In M5
    `verdict` on confirmation is the guard chain's answer, and the release
    terminates there: no live adapter exists, so 'released' means the guard
    chain allowed it, not that any venue saw it."""

    id: int
    version_id: int
    mandate_id: int | None
    created_at: dt.datetime | None
    symbol: str
    side: str
    notional: float
    chain: dict[str, Any]
    fingerprint: str
    state: str  # open | confirmed | released | denied
    decided_at: dt.datetime | None
    decision_note: str


class TradingOrderCards(BaseModel):
    """GET /api/trading/order-cards — every card, newest first. Empty is
    first-class: in M5 cards exist only when exercised."""

    cards: list[TradingOrderCard]


class OrderCardConfirmRequest(BaseModel):
    """POST /api/trading/order-cards/<id>/confirm body. The fingerprint the
    card rendered with — recomputed server-side from current rows; a
    mismatch is 409, re-basing impossible. `note` is the human's sentence
    on the decision."""

    fingerprint: str
    note: str = ""


class AuditSignoffCreateRequest(BaseModel):
    """POST /api/trading/audit-signoffs body. `document_ref` is the audit
    document's path or content hash — the signoff is meaningless unless it
    names WHAT was audited — and `note` is the human's own sentence. No
    signoff exists today by design: writing one is the owner's act, after
    the audit document exists."""

    version_id: int
    document_ref: str
    note: str = ""


class AuditChainVerification(BaseModel):
    """POST/GET verification of the audit ledger: violations name the rows,
    empty means the chain is intact."""

    rows: int
    violations: list[str]
    intact: bool


class MLPrediction(BaseModel):
    """One forward-return prediction from the ML track record (F-7): the
    artifact's own numbers with their provenance. `noise` is non-nullable
    by design — a prediction without its noise scale is a lie by omission.
    `noise_basis` says which scale it is (oof_rmse for the frozen artifact,
    pred_series_std for the rolling series, which carries nothing else).
    The outcome half is explicit null until the horizon-close scorer fills
    it; correct_direction stays null forever on a realized return of
    exactly zero, because a tie is not a coin flip."""

    id: int
    ts: dt.datetime | None
    symbol: str
    timeframe: str
    artifact_kind: str
    artifact_file: str
    horizon_bars: int
    predicted_return: float
    noise: float
    noise_basis: str
    z_score: float
    oof_corr: float | None
    bar_close_time: dt.datetime | None
    trained_through: str
    outcome_return: float | None
    scored_at: dt.datetime | None
    correct_direction: bool | None
    caveat: str


class MLPredictionsLatest(BaseModel):
    """GET /api/trading/predictions/latest — the newest committed prediction
    per (symbol, timeframe, artifact_kind). Empty is first-class: no scanner run means
    no instrument reading, never a fabricated zero."""

    predictions: list[MLPrediction]


class MLPredictionFreshnessItem(BaseModel):
    """Tape-relative freshness of the newest anchor and committed scan."""

    symbol: str
    timeframe: str
    artifact_kind: str
    bar_close_time: dt.datetime
    last_scan_ts: dt.datetime
    latest_candle_open_time: dt.datetime | None
    bars_behind: int | None
    status: Literal["current", "stale", "no_tape"]
    pending: int


class MLPredictionFreshness(BaseModel):
    series: list[MLPredictionFreshnessItem]


class MLPredictionSeriesRecord(BaseModel):
    """One series' scored aggregate. Every statistic carries its sample:
    `hit_rate` is over DECIDED outcomes only (ties excluded), and
    `small_sample` true means the count is below the honesty bar — the
    rate is then decoration and the UI labels it exactly that."""

    symbol: str
    artifact_kind: str
    timeframe: str
    total: int
    pending: int
    scored: int
    decided: int
    ties: int
    hits: int
    hit_rate: float | None
    mean_predicted: float | None
    mean_realized: float | None
    small_sample: bool
    sample_note: str


class MLPredictionTrackRecord(BaseModel):
    """GET /api/trading/predictions/track-record — per-series aggregates
    plus the small-sample threshold the labelling stands on."""

    series: list[MLPredictionSeriesRecord]
    small_sample_threshold: int
    caveat: str


class TradingCarryLeg(BaseModel):
    """Both legs of one carry transition, at the quotes it was priced on."""

    at: str
    spot_price: str
    perp_price: str
    spot_quote_at: str
    perp_quote_at: str


class TradingCarryTotals(BaseModel):
    """Realized cash only, as exact decimal strings; no mark-to-market."""

    spot_pnl: str
    perp_pnl: str
    funding: str
    fees: str
    net: str


class TradingCarryEvent(BaseModel):
    id: int
    kind: Literal["open", "close", "funding"]
    at: str
    spot_price: str | None
    perp_price: str | None
    settlement_at: str | None
    source_at: str | None
    rate: str | None
    mark: str | None
    spot_pnl: str
    perp_pnl: str
    funding: str
    fees: str
    net: str


class TradingCarryCapital(BaseModel):
    """Committed capital and marked return for the carry pair, exact decimal strings.

    `declared` is false for books created before capital accounting existed
    (read as 1x, no risk profile, no hurdle). `valuation` is `mark` (newest
    exit-side quotes), `exit` (closed legs) or `realized_only` (open, never
    marked); valuation fields are null until the pair has opened.
    """

    declared: bool
    risk_profile: str | None
    perp_leverage: str
    maintenance_margin_rate: str
    cash_hurdle_apr: str
    committed: str | None
    gross_to_capital: str | None
    valued_at: str | None
    valuation: Literal["mark", "exit", "realized_only"] | None
    marked_net: str | None
    return_on_capital: str | None
    hurdle: str | None
    excess_vs_hurdle: str | None
    perp_margin: str | None
    perp_margin_equity: str | None
    maintenance_margin: str | None
    margin_headroom: str | None
    liquidation_price: str | None


class TradingCarryBook(BaseModel):
    """The offline long-spot / short-perp scratch book, read-only.

    `absent` means no book exists at `path`; `invalid` means the file is not
    an initialized carry book. Neither is backfilled with defaults.
    """

    state: Literal["absent", "invalid", "flat", "open", "closed"]
    path: str
    note: str | None = None
    symbol: str | None = None
    quantity: str | None = None
    spot_fee_bps: str | None = None
    perp_fee_bps: str | None = None
    max_quote_age_s: float | None = None
    entry: TradingCarryLeg | None = None
    exit: TradingCarryLeg | None = None
    capital: TradingCarryCapital | None = None
    settlements_booked: int = 0
    next_settlement_due: str | None = None
    totals: TradingCarryTotals | None = None
    events: list[TradingCarryEvent] = Field(default_factory=list)


class TradingDeskSummary(BaseModel):
    """Hyperliquid uses the book's portfolio points (including funding)
    and fresh venue marks. Incomplete valuations have null totals."""

    positions_open: int
    unmarked_positions: int
    initial_equity: float | None
    realized_pnl: float | None
    unrealized_total: float | None
    equity_marked: float | None
    pnl_total: float | None
    oldest_mark_at: dt.datetime | None
    newest_mark_at: dt.datetime | None
