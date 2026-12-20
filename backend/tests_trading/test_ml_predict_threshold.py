"""The champion's causal oof_thr must reach the live ML gate.

train.py writes the walk-forward threshold into ModelVersion.notes as
``oof_thr=<f>`` (already capped at the timeframe's declared gate). predict.py
parses it back so the live gate matches the validated backtest instead of a
hardcoded constant — while a missing or unusable note leaves the caller's
declared threshold exactly as it was before.
"""

import pytest

from trading.ml.predict import champion_threshold


def test_valid_oof_thr_lowers_the_declared_gate():
    # The champion's own OOF threshold is the validated one; it wins over 0.50.
    assert champion_threshold("promoted oof_thr=0.4200", 0.50) == pytest.approx(0.42)


def test_last_oof_thr_token_wins():
    """An operator's free-text prefix must not override the gate's own metric."""
    notes = "manual run oof_thr=0.9000 promoted gate-BTCUSDT-4h oof_thr=0.3800"
    assert champion_threshold(notes, 0.50) == pytest.approx(0.38)


@pytest.mark.parametrize(
    "notes",
    [
        None,
        "",
        "promoted gate-BTCUSDT-4h bal_acc=0.5700 long_rate=0.3000",  # no oof_thr at all
        "oof_thr=abc",  # malformed
        "oof_thr=",  # empty value
        "oof_thr=nan",  # non-finite
        "oof_thr=inf",
        "oof_thr=-0.4200",  # negative: the token parser reads no number here
    ],
)
def test_unusable_note_keeps_the_declared_gate(notes):
    assert champion_threshold(notes, 0.55) == 0.55


@pytest.mark.parametrize("oof", ["0.0000", "1.0000", "1.5000", "42.0000"])
def test_out_of_range_oof_thr_falls_back(oof):
    """0.0 would fire every entry and 1.0 would veto every entry — neither is a gate."""
    assert champion_threshold(f"promoted oof_thr={oof}", 0.50) == 0.50


def test_ceiling_clamps_a_higher_oof_thr():
    """train.py's rule: the data may lower the declared gate, never raise it."""
    assert champion_threshold("promoted oof_thr=0.7000", 0.50) == 0.50


def test_no_declared_ceiling_bypasses_the_gate():
    """A None per-bot threshold means 'no ML gate' — a note must not resurrect it."""
    assert champion_threshold("promoted oof_thr=0.4200", None) is None


# ------------------------------------------------------------------ registry
@pytest.fixture
def session_factory(tmp_path):
    from trading.models import init_schema, make_engine, make_session_factory

    engine = make_engine(f"sqlite:///{tmp_path}/test.db")
    init_schema(engine)
    return make_session_factory(engine)


def test_champion_notes_round_trip_feeds_the_threshold(session_factory):
    from trading.ml.predict import champion_notes
    from trading.models import ModelVersion

    session = session_factory()
    try:
        session.add(
            ModelVersion(
                name="gate-BTCUSDT-4h",
                version=1,
                train_window_days=30,
                oos_accuracy=0.61,
                oos_precision_long=0.58,
                is_champion=False,
                notes="rejected oof_thr=0.9000 — below champion 0.5700",
                weights_blob=None,
            )
        )
        session.add(
            ModelVersion(
                name="gate-BTCUSDT-4h",
                version=2,
                train_window_days=30,
                oos_accuracy=0.62,
                oos_precision_long=0.59,
                is_champion=True,
                notes="promoted gate-BTCUSDT-4h bal_acc=0.5700 long_rate=0.3000 oof_thr=0.4100",
                weights_blob='{"w": []}',
            )
        )
        session.commit()
        notes = champion_notes(session)
    finally:
        session.close()

    # Only the champion's note is read, and it lowers the bot's declared 0.50.
    assert champion_threshold(notes, 0.50) == pytest.approx(0.41)
