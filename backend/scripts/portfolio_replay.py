"""Generate descriptive or frozen prospective Trading Research reports."""

import argparse
from datetime import UTC, date, datetime, time
import json
from pathlib import Path

import httpx

from scripts.hyperliquid_leverage import fetch_tape
from trading.portfolio_replay import (
    ASSETS, HOLDOUT_END, WARMUP, build_holdout_report, build_report, fingerprint, fixture,
    holdout_bounds, holdout_closed, pending_report,
)


def _ms(day: date) -> int:
    return int(datetime.combine(day, time(), UTC).timestamp() * 1000)


def archive_public(path: Path) -> dict:
    start, end = holdout_bounds()
    payload = {}
    with httpx.Client(timeout=30) as client:
        for asset in ASSETS:
            tape = fetch_tape(client, asset, start - WARMUP, end)
            payload[asset] = [
                [int(ts), *bar.tolist(), *funding.tolist()]
                for ts, bar, funding in zip(tape.time, tape.ohlcv, tape.funding, strict=True)
            ]
    raw = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()
    with path.open("xb") as stream:
        stream.write(raw)
    return {"input_sha256": fingerprint(raw)}


def _pinned_input(path: Path, sha256: str) -> bytes:
    raw = path.read_bytes()
    if fingerprint(raw) != sha256:
        raise ValueError("cached input SHA-256 does not match the pinned digest")
    return raw


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fixture", action="store_true")
    mode.add_argument("--prospective", action="store_true")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--input", type=Path)
    source.add_argument("--archive-public", type=Path)
    parser.add_argument("--start", type=date.fromisoformat, help="inclusive UTC day")
    parser.add_argument("--end", type=date.fromisoformat, help="exclusive UTC day")
    parser.add_argument("--expected-sha256", help="digest of the input pinned before evaluation")
    args = parser.parse_args(argv)
    try:
        if args.fixture:
            if any((args.start, args.end, args.expected_sha256, args.input, args.archive_public)):
                parser.error("fixture has a fixed window and tape")
            raw, start, end = fixture()
            report = build_report(raw, start, end, synthetic=True)
        elif args.prospective:
            if args.start or args.end or bool(args.input) != bool(args.expected_sha256):
                parser.error("prospective dates are fixed; --input requires --expected-sha256")
            if (args.input or args.archive_public) and not holdout_closed():
                parser.error(f"Holdout is sealed until {HOLDOUT_END} 00:00 UTC; no data read")
            if args.input:
                report = build_holdout_report(_pinned_input(args.input, args.expected_sha256))
            elif args.archive_public:
                report = archive_public(args.archive_public)
            else:
                report = pending_report()
        else:
            if args.archive_public or not all((args.input, args.start, args.end, args.expected_sha256)):
                parser.error("cached input requires --start, --end and --expected-sha256")
            raw = _pinned_input(args.input, args.expected_sha256)
            report = build_report(raw, _ms(args.start), _ms(args.end), synthetic=False)
    except (httpx.HTTPError, KeyError, ValueError, TypeError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
