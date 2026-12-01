"""Generate the Trading Research report from a synthetic or digest-pinned cached tape."""

import argparse
from datetime import UTC, date, datetime, time
import json
from pathlib import Path

from trading.portfolio_replay import build_report, fingerprint, fixture


def _ms(day: date) -> int:
    return int(datetime.combine(day, time(), UTC).timestamp() * 1000)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--fixture", action="store_true")
    mode.add_argument("--input", type=Path)
    parser.add_argument("--start", type=date.fromisoformat, help="inclusive UTC day")
    parser.add_argument("--end", type=date.fromisoformat, help="exclusive UTC day")
    parser.add_argument("--expected-sha256", help="digest of the input pinned before evaluation")
    args = parser.parse_args(argv)
    try:
        if args.fixture:
            if any((args.start, args.end, args.expected_sha256)):
                parser.error("fixture has a fixed window and tape")
            raw, start, end = fixture()
        else:
            if not all((args.start, args.end, args.expected_sha256)):
                parser.error("cached input requires --start, --end and --expected-sha256")
            raw = args.input.read_bytes()
            if fingerprint(raw) != args.expected_sha256:
                raise ValueError("cached input SHA-256 does not match the pinned digest")
            start, end = _ms(args.start), _ms(args.end)
        report = build_report(raw, start, end, synthetic=args.fixture)
    except (ValueError, TypeError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
