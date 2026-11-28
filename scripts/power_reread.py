"""Report recorded annualized-Sharpe power without refitting historical rows.

Legacy rows have no reconstructible power estimate: the ledger does not
retain the bar return path. The old power-reread.json is a historical
artifact, not an input or this command's default output.
"""

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path(__file__).resolve().parents[1] / "backend/data/research.db")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    with closing(sqlite3.connect(f"{args.db.resolve().as_uri()}?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute(
            "SELECT id, family, candidate, symbol, phase, verdict, sharpe,"
            " power_label, min_detectable_sharpe FROM search_ledger ORDER BY id",
        )
        cells = []
        for row in rows:
            cell = dict(row)
            if not (cell["power_label"] or "").startswith("annualized bootstrap-v1 "):
                cell["power_label"] = "legacy: bar-based estimate unavailable"
                cell["min_detectable_sharpe"] = None
            cells.append(cell)
    report = json.dumps({"cells": cells}, allow_nan=False, indent=2)
    if args.out is None:
        print(report)
    else:
        args.out.write_text(report + "\n")


if __name__ == "__main__":
    main()
