import assert from "node:assert/strict";
import { test } from "node:test";
import type { MLPredictionFreshnessItem } from "../src/api/trading";
import { predictionFreshnessBadge } from "../src/components/predictionFreshness";

const reading: MLPredictionFreshnessItem = {
  symbol: "BTCUSDT",
  timeframe: "1h",
  artifact_kind: "frozen",
  bar_close_time: "2026-10-01T10:00:00",
  last_scan_ts: "2026-10-01T11:04:00",
  latest_candle_open_time: "2026-10-01T10:00:00",
  bars_behind: 0,
  pending: 1,
  status: "current",
};

test("prediction freshness distinguishes current and stale anchors", () => {
  const anchor = reading.bar_close_time;
  const current = predictionFreshnessBadge(anchor, reading);
  assert.equal(current.label, "Current");
  assert.equal(current.tone, "up");
  assert.match(current.title, /Last committed scan/);
  for (const [bars, label] of [[0, "Stale anchor"], [1, "1 bar behind"], [3, "3 bars behind"]] as const) {
    const stale = predictionFreshnessBadge(anchor, { ...reading, status: "stale", bars_behind: bars });
    assert.equal(stale.label, label);
    assert.equal(stale.tone, "down");
  }
});

test("missing tape, absent data and mismatched snapshots are muted", () => {
  const noTape = predictionFreshnessBadge(reading.bar_close_time, {
    ...reading, status: "no_tape", latest_candle_open_time: null, bars_behind: null,
  });
  assert.equal(noTape.label, "No tape");
  assert.equal(noTape.tone, "muted");
  for (const unknown of [
    predictionFreshnessBadge(reading.bar_close_time, undefined),
    predictionFreshnessBadge("2026-10-01T11:00:00", reading),
  ]) {
    assert.equal(unknown.label, "Unknown");
    assert.equal(unknown.tone, "muted");
  }
});
