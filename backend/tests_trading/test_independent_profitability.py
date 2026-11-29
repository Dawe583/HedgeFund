from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

import httpx
import numpy as np
import pandas as pd
import pytest

from scripts.independent_profitability import align_funding, archive_file, carry_pnl, summarize_carry


def test_funding_jitter_lands_on_its_settlement_and_missing_events_fail():
    start = pd.Timestamp("2025-11-01", tz="UTC")
    end = start + pd.Timedelta(days=1)
    expected = pd.date_range(start, end, freq="8h", inclusive="left")
    tape = pd.DataFrame({
        "calc_time": expected.as_unit("ms").asi8 + [2, -3, 8],
        "funding_interval_hours": [8, 8, 8],
        "last_funding_rate": [0.01, 0.02, -0.01],
    })
    aligned = align_funding(tape, start, end)
    assert aligned.index.equals(expected)
    assert aligned["rate"].tolist() == [0.01, 0.02, -0.01]
    with pytest.raises(ValueError, match="funding coverage"):
        align_funding(tape.drop(index=1), start, end)


def test_carry_uses_fixed_quantity_marks_both_legs_and_round_trip_costs():
    t = pd.date_range("2025-11-01", periods=3, freq="4h", tz="UTC")
    spot = pd.Series([100.0, 150.0, 201.0], index=t)
    perp = pd.Series([101.0, 149.0, 200.0], index=t)
    funding = pd.Series([500.0, 1.5, 500.0], index=t)
    pnl = carry_pnl(spot, perp, funding, spot_bps=10, perp_bps=5)

    assert pnl["funding"].sum() == 1.5
    assert pnl["basis"].sum() == 2.0
    assert pnl["cost"].sum() == pytest.approx((100 + 201) * 0.001 + (101 + 200) * 0.0005)
    assert pnl["net"].sum() == pytest.approx(3.5 - pnl["cost"].sum())


def test_midnight_settlement_goes_in_new_quarter_but_exit_cost_stays_in_sample():
    t = pd.date_range("2025-11-01", "2026-02-02", freq="D", tz="UTC")
    price = pd.Series(100.0, index=t)
    funding = pd.Series(0.0, index=t)
    funding.iloc[-2] = 2.0
    report = summarize_carry(price, price, funding, np.zeros(len(t) - 1), 10, 10)

    assert report["quarterly_net"] == pytest.approx([-0.001, 0.009])


def test_midnight_basis_move_belongs_to_the_interval_that_just_ended():
    t = pd.date_range("2025-11-01", "2026-02-02", freq="D", tz="UTC")
    perp = pd.Series(100.0, index=t)
    spot = perp.copy()
    spot.iloc[-2] = 102.0
    report = summarize_carry(spot, perp, pd.Series(0.0, index=t), np.zeros(len(t) - 1), 10, 10)

    assert report["quarterly_net"] == pytest.approx([0.009, -0.011])


def test_bootstrap_keeps_round_trip_cost_fixed_when_gross_pnl_is_zero():
    t = pd.date_range("2025-11-01", periods=31, freq="D", tz="UTC")
    price = pd.Series(100.0, index=t)
    report = summarize_carry(price, price, pd.Series(0.0, index=t), np.zeros(len(t) - 1), 10, 10)

    assert report["excess_ci_14d"] == pytest.approx([-0.002, -0.002])
    assert report["excess_ci_28d"] == pytest.approx([-0.002, -0.002])


def test_invalid_archive_cache_is_refetched_on_next_run(tmp_path):
    folder, stem, date = "funding", "test", "2026-01"
    filename = f"{stem}-{date}.zip"
    path = tmp_path / folder / filename
    path.parent.mkdir()
    path.write_bytes(b"corrupt download")
    blob = BytesIO()
    with ZipFile(blob, "w") as zipped:
        zipped.writestr(f"{stem}-{date}.csv", "1,2\n")
    data = blob.getvalue()
    digest = sha256(data).hexdigest()
    checksum = f"{digest}  {filename}\n".encode()

    def serve(request):
        return httpx.Response(200, content=checksum if request.url.path.endswith(".CHECKSUM") else data)

    with httpx.Client(transport=httpx.MockTransport(serve)) as client:
        with pytest.raises(ValueError, match="archive checksum mismatch"):
            archive_file(client, tmp_path, folder, stem, date)
        frame, (_, verified) = archive_file(client, tmp_path, folder, stem, date)

    assert verified == digest
    assert frame.values.tolist() == [[1, 2]]
