"""Champion model loader — bridges the ML registry into the live trade path."""

from __future__ import annotations

import logging
import math

from sqlalchemy import select

from trading.ml.train import LogitModel, _note_metric, deserialize

log = logging.getLogger(__name__)


def _champion_column(session, column):
    """Newest champion's single column value — rows without weights are skipped."""
    from trading.models import ModelVersion

    return (
        session.execute(
            select(column)
            .where(ModelVersion.is_champion.is_(True), ModelVersion.weights_blob.is_not(None))
            .order_by(ModelVersion.trained_at.desc())
            .limit(1)
        )
        .scalars()
        .first()
    )


def champion_timeframe(session) -> str | None:
    """Parse the champion's timeframe from ModelVersion.name (gate-<SYM>-<TF>)."""
    from trading.models import ModelVersion

    row = _champion_column(session, ModelVersion.name)
    if not row:
        return None
    try:
        return str(row).rsplit("-", 1)[-1] or None
    except Exception:
        return None


def champion_notes(session) -> str | None:
    """The champion's notes — where the gate wrote its own metrics (no schema change)."""
    from trading.models import ModelVersion

    row = _champion_column(session, ModelVersion.notes)
    return str(row) if row else None


def champion_threshold(notes: str | None, ceiling: float | None) -> float | None:
    """Effective ML gate threshold: the champion's causal oof_thr, capped by ``ceiling``.

    train.py writes the walk-forward threshold as ``oof_thr=<f>`` (parsed with the
    same helper, so the note format cannot drift) and already caps it at the
    timeframe's declared gate. ``ceiling`` is that declared gate for the bot at
    hand, so the data may lower the threshold but never raise it — and a missing
    or unusable note leaves the caller's own threshold untouched. ``None`` ceiling
    means the caller bypasses the gate entirely.
    """
    if ceiling is None:
        return None
    oof = _note_metric(notes, "oof_thr")
    if oof is None or not math.isfinite(oof) or not 0.0 < oof < 1.0:
        return ceiling
    return min(oof, ceiling)


def load_champion(session) -> LogitModel | None:
    """Return the deserialized champion model, or None when unavailable.

    Champion rows without a weights_blob (trained before persistence was
    added) are skipped — they cannot be reconstructed without retraining.
    """
    from trading.models import ModelVersion

    row = (
        session.execute(
            select(ModelVersion)
            .where(ModelVersion.is_champion.is_(True), ModelVersion.weights_blob.is_not(None))
            .order_by(ModelVersion.trained_at.desc())
            .limit(1)
        )
        .scalars()
        .first()
    )
    if row is None:
        return None
    try:
        return deserialize(row.weights_blob)
    except (ValueError, KeyError, TypeError):
        log.exception(
            "champion weights_blob corrupt (model %s v%d) — gate disabled", row.name, row.version
        )
        return None
