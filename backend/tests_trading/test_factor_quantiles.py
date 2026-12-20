import hashlib
import json

import numpy as np
import pandas as pd
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from trading.factor_quantiles import main, summarize_quantiles
from trading.models import Candle

pytest.importorskip("alphalens")


def _panels():
    days = pd.date_range("2025-10-20", periods=5, tz="UTC")
    assets = ["AUSDT", "BUSDT", "CUSDT", "DUSDT"]
    scores = pd.DataFrame([[4, 3, 2, 1], [1, 2, 3, 4], [4, 3, 2, 1]], index=days[:3], columns=assets)
    opens = pd.DataFrame(
        [[1, 1, 1, 1], [100, 100, 100, 100], [110, 130, 90, 70],
         [121, 169, 81, 49], [133.1, 219.7, 72.9, 34.3]],
        index=days, columns=assets,
    )
    return scores, opens


def test_bucket_returns_use_next_open_and_equal_weight_each_day():
    scores, opens = _panels()
    report = summarize_quantiles(scores, opens, holding_days=1, quantiles=2)
    assert report["signal_days"] == 3
    assert report["quantiles"][1]["mean_gross_return"] == pytest.approx(-0.2 / 3)
    assert report["quantiles"][2]["mean_gross_return"] == pytest.approx(0.2 / 3)
    assert report["mean_top_minus_bottom_gross_return"] == pytest.approx(0.4 / 3)
    assert report["quantiles"][2]["mean_daily_membership_turnover"] == 1.0
    opens.iloc[0] *= 123
    assert summarize_quantiles(scores, opens, holding_days=1, quantiles=2)["quantiles"] == report["quantiles"]


def test_two_day_hold_uses_two_open_to_open_intervals():
    scores, opens = _panels()
    opens.loc[opens.index[-1], "DUSDT"] = 45.5
    report = summarize_quantiles(scores.iloc[:2], opens, holding_days=2, quantiles=2)
    assert report["last_exit_day"] == "2025-10-24"
    assert report["mean_top_minus_bottom_gross_return"] == pytest.approx(0.04)


def test_bucket_averages_days_not_pooled_members():
    days = pd.date_range("2025-10-20", periods=4, tz="UTC")
    assets = [f"{asset}USDT" for asset in "ABCDEF"]
    scores = pd.DataFrame([[1, 2, 3, 3, 4, 5], [1, 2, 3, 4, 5, 6]], index=days[:2], columns=assets)
    opens = pd.DataFrame([[price] * 6 for price in (100, 100, 120, 120)], index=days, columns=assets)
    report = summarize_quantiles(scores, opens, holding_days=1, quantiles=2)
    assert report["quantiles"][2]["mean_gross_return"] == pytest.approx(0.10)


def test_a_zero_offset_zone_is_the_utc_grid_whatever_its_label():
    """Etc/UTC keys the same instants as "UTC"; the check is the offset, not the name."""
    scores, opens = _panels()
    scores.index = scores.index.tz_convert("Etc/UTC")
    opens.index = opens.index.tz_convert("Etc/UTC")
    report = summarize_quantiles(scores, opens, holding_days=1, quantiles=2)
    assert report["signal_days"] == 3
    assert report["last_exit_day"] == "2025-10-24"
    assert report["quantiles"][2]["mean_gross_return"] == pytest.approx(0.2 / 3)


def test_a_nonzero_offset_zone_is_not_a_utc_grid():
    scores, opens = _panels()
    scores.index = scores.index.tz_convert("Europe/Prague")
    opens.index = opens.index.tz_convert("Europe/Prague")
    with pytest.raises(ValueError, match="UTC"):
        summarize_quantiles(scores, opens, holding_days=1, quantiles=2)


def test_rejects_coverage_gaps_and_phase_b_exit():
    scores, opens = _panels()
    with pytest.raises(ValueError, match="complete"):
        summarize_quantiles(scores, opens.drop(opens.index[2]), holding_days=1, quantiles=2)
    with pytest.raises(ValueError, match="UTC"):
        summarize_quantiles(scores.tz_localize(None), opens, holding_days=1, quantiles=2)
    scores.index += pd.Timedelta(days=8)
    opens.index += pd.Timedelta(days=8)
    with pytest.raises(ValueError, match="phase-A"):
        summarize_quantiles(scores, opens, holding_days=1, quantiles=2)


@pytest.mark.parametrize(("values", "message"), [
    ([1, 1, 1, 1], "bucket"),
    ([3, 2, 2, 1], "bucket"),
    ([4, 3, np.nan, 1], "finite"),
])
def test_rejects_degenerate_or_missing_scores(values, message):
    scores, opens = _panels()
    scores = scores.astype(float)
    scores.iloc[1] = values
    with pytest.raises(ValueError, match=message):
        summarize_quantiles(scores, opens, holding_days=1, quantiles=2)


def test_cli_fingerprints_scores_and_reads_only_binance_spot(tmp_path, capsys):
    scores, opens = _panels()
    score_path = tmp_path / "scores.csv"
    scores.to_csv(score_path, date_format="%Y-%m-%d", index_label="signal_day")
    db = tmp_path / "research.db"
    engine = create_engine(f"sqlite:///{db}")
    Candle.__table__.create(engine)
    with Session(engine) as session:
        for day, row in opens.iterrows():
            for symbol, price in row.items():
                session.add(Candle(
                    symbol=symbol, timeframe="1d", venue="binance", instrument_type="spot",
                    open_time=day.to_pydatetime(), open=price, high=price, low=price, close=price, volume=1,
                ))
        session.commit()
    engine.dispose()
    snapshot = db.read_bytes()
    main(["--db", str(db), "--scores", str(score_path)])
    report = json.loads(capsys.readouterr().out)
    assert report["venue"] == "binance"
    assert report["scores_sha256"] == hashlib.sha256(score_path.read_bytes()).hexdigest()
    assert report["quantiles"]["2"]["mean_gross_return"] == pytest.approx(0.2 / 3)
    assert db.read_bytes() == snapshot


def test_cli_rejects_duplicate_symbol_before_reading_tape(tmp_path, capsys):
    path = tmp_path / "scores.csv"
    path.write_text("signal_day,BTCUSDT,BTCUSDT\n2025-10-20,1,2\n")
    with pytest.raises(SystemExit) as error:
        main(["--db", str(tmp_path / "missing.db"), "--scores", str(path)])
    assert error.value.code == 2
    assert "unique symbols" in capsys.readouterr().err
