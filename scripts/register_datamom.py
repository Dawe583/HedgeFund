"""Register the owner-approved paper-only DataMomentum experiment.

Usage: python scripts/register_datamom.py <desk.db> [<desk.db> ...]

Writes a version in state `paper` with `paper_only` in params. It is not a
validation and cannot be promoted; it exists so both paper books can verify a
data-driven allocation on live tape.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from trading.bots.data_momentum import DataMomentum
from trading.models import init_schema, make_engine, make_session_factory
from trading.registry import register_paper_experiment, roster

CRYPTO = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
MAIN = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "xyz:SP500", "xyz:NVDA", "xyz:GOLD"]


def register(path: Path) -> None:
    engine = make_engine(f"sqlite:///{path}")
    init_schema(engine)
    session = make_session_factory(engine)()
    try:
        if any(row["key"] == "datamom" for row in roster(session)):
            print(f"{path}: datamom already in roster")
            return
        universe = CRYPTO if "data-crypto" in str(path) else MAIN
        version_id = register_paper_experiment(
            session,
            "datamom",
            "DataMomentum",
            DataMomentum,
            timeframe="1h",
            universe=universe,
            params={"fast": 12, "slow": 48, "stop_atr": 2.5, "tp_rr": 2.0},
        )
        session.commit()
        print(f"{path}: registered datamom v{version_id} paper-only on {universe}")
    finally:
        session.close()


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("usage: register_datamom.py <desk.db> [...]")
    for arg in sys.argv[1:]:
        register(Path(arg).expanduser().resolve())
