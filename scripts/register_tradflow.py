"""Register the paper-only traditional-asset quant/order-flow experiment.

Usage: python scripts/register_tradflow.py <desk.db> [<desk.db> ...]

This is deliberately not validation: signed-flow history is forward-collected,
so Phase-A/B evidence cannot exist at deployment time. The lifecycle row is
state paper with paper_only parameters and promotion remains refused.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from trading.bots.trad_asset_orderflow import TradAssetOrderFlow
from trading.models import init_schema, make_engine, make_session_factory
from trading.registry import register_paper_experiment, roster

UNIVERSE = ["xyz:GOLD", "xyz:SILVER", "xyz:XYZ100"]


def register(path: Path) -> None:
    engine = make_engine(f"sqlite:///{path}")
    init_schema(engine)
    session = make_session_factory(engine)()
    try:
        if any(row["key"] == "tradflow" for row in roster(session)):
            print(f"{path}: tradflow already in roster")
            return
        version_id = register_paper_experiment(
            session,
            "tradflow",
            "TradAssetOrderFlow",
            TradAssetOrderFlow,
            timeframe="1h",
            universe=UNIVERSE,
            params={
                "mode": "absorption",
                "intensity_z_min": 1.5,
                "delta_z_min": 1.25,
                "coverage_min": 0.80,
                "macro_filter": True,
                "stop_atr": 2.2,
                "tp_rr": 1.8,
            },
        )
        session.commit()
        print(f"{path}: registered tradflow v{version_id} paper-only on {UNIVERSE}")
    finally:
        session.close()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("usage: register_tradflow.py <desk.db> [...]")
    for arg in sys.argv[1:]:
        register(Path(arg).expanduser().resolve())
