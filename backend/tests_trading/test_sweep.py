import json
from pathlib import Path

from trading.sweep import _summarize_eval_row, _sweep_success


def test_cell_summary_surfaces_untestable_reason():
    row = {
        "id": 7,
        "candidate": "carry",
        "symbol": "BTCUSDT",
        "verdict": "untestable",
        "reasons_json": json.dumps(["research store predates funding venue provenance"]),
    }
    summary = _summarize_eval_row(row)
    assert summary["reasons"] == ["research store predates funding venue provenance"]


def test_sweep_fails_when_every_cell_is_unmeasured():
    assert not _sweep_success([{"verdict": "untestable"}, {"verdict": "untestable"}])
    assert not _sweep_success([{"verdict": "rejected"}, {"verdict": "error"}])
    assert _sweep_success([{"verdict": "rejected"}, {"verdict": "untestable"}])
    assert _sweep_success([{"verdict": "validated"}])


def test_carry_archive_stages_binance_funding_with_venue():
    script = (Path(__file__).parents[2] / "backend" / "scripts" / "stage_l_carry_archive.py").read_text()
    settlements = script.split("settlements.append(pd.DataFrame({", 1)[1].split("}))", 1)[0]
    assert '"venue": "binance-usdm"' in settlements
