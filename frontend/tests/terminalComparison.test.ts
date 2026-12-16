import assert from "node:assert/strict";
import { test } from "node:test";
import {
  comparisonChartRows,
  comparisonSelectionFromSearch,
  comparisonUrl,
  normalizeComparisonSelection,
  uniqueComparisonSymbols,
} from "../src/components/terminalComparisonState.ts";

test("comparison symbols are normalized unique and capped at five", () => {
  assert.deepEqual(
    uniqueComparisonSymbols([" synth:index ", "SYNTH:INDEX", "synth:gold", "a", "b", "c", "d"]),
    ["SYNTH:INDEX", "SYNTH:GOLD", "A", "B", "C"],
  );
});

test("comparison deep links carry membership and base instrument", () => {
  const selection = comparisonSelectionFromSearch("?compare=synth:index,synth:gold&compare_base=synth:gold");
  assert.deepEqual(selection, { symbols: ["SYNTH:INDEX", "SYNTH:GOLD"], base: "SYNTH:GOLD" });

  const url = comparisonUrl(new URL("https://example.test/terminal?x=1#board"), selection!);
  assert.equal(url, "/terminal?x=1&tab=terminal&compare=SYNTH%3AINDEX%2CSYNTH%3AGOLD&compare_base=SYNTH%3AGOLD#board");
  assert.deepEqual(comparisonSelectionFromSearch(new URL(`https://example.test${url}`).search), selection);
});

test("a base outside membership is not persisted as authoritative state", () => {
  assert.deepEqual(
    normalizeComparisonSelection({ symbols: ["SYNTH:INDEX", "SYNTH:GOLD"], base: "SYNTH:INDUSTRIAL" }),
    { symbols: ["SYNTH:INDEX", "SYNTH:GOLD"], base: null },
  );
  assert.deepEqual(
    comparisonSelectionFromSearch("?compare=SYNTH:INDEX,SYNTH:GOLD&compare_base=SYNTH:INDUSTRIAL"),
    { symbols: ["SYNTH:INDEX", "SYNTH:GOLD"], base: null },
  );
  assert.equal(comparisonSelectionFromSearch("?compare=SYNTH:INDEX"), null);
  assert.equal(normalizeComparisonSelection({ symbols: ["SYNTH:INDEX"], base: "SYNTH:INDEX" }), null);
});

test("comparison chart rows preserve unknown points as null", () => {
  const rows = comparisonChartRows({
    series: [
      {
        instrument_id: "instrument:a",
        points: [
          { time: "2026-12-01T21:00:00Z", normalized_close: 1 },
          { time: "2026-12-02T21:00:00Z", normalized_close: 1.02 },
        ],
      },
      {
        instrument_id: "instrument:b",
        points: [
          { time: "2026-12-01T21:00:00Z", normalized_close: 1 },
          { time: "2026-12-02T21:00:00Z", normalized_close: null },
        ],
      },
    ],
  });
  assert.deepEqual(rows, [
    { time: "2026-12-01T21:00:00Z", "instrument:a": 1, "instrument:b": 1 },
    { time: "2026-12-02T21:00:00Z", "instrument:a": 1.02, "instrument:b": null },
  ]);
});
