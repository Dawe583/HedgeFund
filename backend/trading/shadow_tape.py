"""Deterministic Hyperliquid trade replay. No assertion of venue completeness."""

from decimal import Decimal, InvalidOperation

HOUR = 3_600_000  # venue milliseconds
MARKETS = ("xyz:GOLD", "xyz:SILVER", "xyz:XYZ100")


def _amount(raw):
    value = Decimal(str(raw))
    if not value.is_finite() or not 0 < value < 10**12 or value.as_tuple().exponent < -12:
        raise ValueError("invalid venue amount")
    return value.normalize()


def index_prints(symbol, start, end, trades):
    """Validate and deduplicate prints into hourly identity maps.

    The returned ``(prints, issues)`` pairs are the replay's forensic state:
    IDs and conflicts stay visible instead of being collapsed into volume.
    """
    if symbol not in MARKETS or start % HOUR or end % HOUR or not start < end <= start + 96 * HOUR:
        raise ValueError("expected 1-96 whole HIP-3 hours")
    buckets = {hour: ({}, set()) for hour in range(start, end, HOUR)}
    sequence = {}
    for trade in trades:
        ts = trade["time"]
        if type(ts) is not int or trade["coin"] != symbol:
            raise ValueError("invalid partition identity")
        if not start <= ts < end:
            continue
        prints, issues = buckets[ts - ts % HOUR]
        # Only an explicitly sequenced source can prove continuity via a counter.
        if "sequence" in trade:
            seq = trade["sequence"]
            if type(seq) is not int or seq < 0:
                issues.add("invalid_sequence")
            else:
                sequence.setdefault(seq, set()).add((ts, trade.get("tid")))
        tid = trade.get("tid")
        if type(tid) is not int or tid < 0:
            issues.add("missing_id")
            continue
        key = (ts, tid)
        try:
            fact = (_amount(trade["px"]), _amount(trade["sz"]), trade.get("side"))
        except (KeyError, InvalidOperation, ValueError):
            issues.add("invalid_print")
            continue
        if fact[2] not in ("A", "B"):
            issues.add("unknown_side")
        if prints.setdefault(key, fact) != fact:
            issues.add("conflicting_id")
            prints[key] = None

    previous = None
    for seq, keys in sorted(sequence.items()):
        if len(keys) != 1 or (previous is not None and seq != previous + 1):
            for ts, _ in keys:
                buckets[ts - ts % HOUR][1].add("sequence_gap")
        previous = seq
    return buckets


def check_reference(buckets, symbol, start, end, reference):
    """Compare indexed prints with an independently supplied reference tape."""
    expected = {hour: {} for hour in buckets}
    for row in reference:
        ts = row["time"]
        if row["coin"] != symbol or not start <= ts < end:
            raise ValueError("reference outside partition")
        expected[ts - ts % HOUR][ts, row["tid"]] = (
            _amount(row["px"]), _amount(row["sz"]), row["side"]
        )
    for hour, (prints, issues) in buckets.items():
        if prints != expected[hour]:
            issues.add("reference_mismatch")


def aggregate_indexed(buckets):
    """Reduce validated print identities to the published hourly forensic bars."""
    bars = []
    for hour, (prints, issues) in buckets.items():
        if not prints and not issues:
            issues.add("missing_hour")
        sides = {"A": Decimal(0), "B": Decimal(0)}
        ids = []
        for (ts, tid), fact in sorted(prints.items()):
            if fact is None:
                continue
            ids.append(f"{ts-hour}:{tid}")
            if fact[2] in ("A", "B"):
                sides[fact[2]] += fact[1]
        bars.append({
            "open_ms": hour, "ids": ids, "issues": sorted(issues),
            "buy": format(sides["B"], "f"), "sell": format(sides["A"], "f"),
            "delta": None if issues else format(sides["B"] - sides["A"], "f"),
        })
    return bars


def replay(symbol, start, end, trades, *, reference=None):
    """Reduce a half-open UTC window. Trade IDs are identities, not sequence numbers."""
    buckets = index_prints(symbol, start, end, trades)
    if reference is not None:
        check_reference(buckets, symbol, start, end, reference)
    return aggregate_indexed(buckets)
