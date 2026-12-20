import assert from "node:assert/strict";
import { test } from "node:test";
import {
  comparisonChartRows,
  comparisonEvidenceNote,
  comparisonSelectionFromSearch,
  comparisonUrl,
  defaultComparisonSelection,
  normalizeComparisonSelection,
  isUnavailableMacro,
  unavailableMacroNotice,
  uniqueComparisonSymbols,
} from "../src/components/terminalComparisonState.ts";

test("comparison symbols dedupe case-insensitively without rewriting provider spelling", () => {
  assert.deepEqual(
    uniqueComparisonSymbols([" synth:index ", "SYNTH:INDEX", "synth:gold", "a", "b", "c", "d"]),
    ["synth:index", "synth:gold", "a", "b", "c"],
  );
});

test("the default comparison uses the keyless real replay spellings", () => {
  assert.deepEqual(defaultComparisonSelection(), { symbols: ["xyz:SP500", "xyz:GOLD"], base: "xyz:SP500", macros: ["DGS10", "DGS2"] });
});

test("comparison deep links carry membership and case-sensitive base instrument", () => {
  const selection = comparisonSelectionFromSearch("?compare=xyz:SP500,xyz:GOLD&compare_base=xyz:GOLD");
  assert.deepEqual(selection, { symbols: ["xyz:SP500", "xyz:GOLD"], base: "xyz:GOLD", macros: [] });

  const url = comparisonUrl(new URL("https://example.test/terminal?x=1#board"), selection!);
  assert.equal(url, "/terminal?x=1&tab=terminal&compare=xyz%3ASP500%2Cxyz%3AGOLD&compare_base=xyz%3AGOLD#board");
  assert.deepEqual(comparisonSelectionFromSearch(new URL(`https://example.test${url}`).search), selection);
});

test("a base outside membership is not persisted as authoritative state", () => {
  assert.deepEqual(
    normalizeComparisonSelection({ symbols: ["SYNTH:INDEX", "SYNTH:GOLD"], base: "SYNTH:INDUSTRIAL" }),
    { symbols: ["SYNTH:INDEX", "SYNTH:GOLD"], base: null, macros: [] },
  );
  assert.deepEqual(
    comparisonSelectionFromSearch("?compare=SYNTH:INDEX,SYNTH:GOLD&compare_base=SYNTH:INDUSTRIAL"),
    { symbols: ["SYNTH:INDEX", "SYNTH:GOLD"], base: null, macros: [] },
  );
  assert.equal(comparisonSelectionFromSearch("?compare=SYNTH:INDEX"), null);
  assert.equal(normalizeComparisonSelection({ symbols: ["SYNTH:INDEX"], base: "SYNTH:INDEX" }), null);
});

test("macro selections deep-link and normalize to at most two series", () => {
  const selection = comparisonSelectionFromSearch("?compare=xyz:SP500,xyz:GOLD&macro=DGS10,dgs2,DGS10,SYNTHPOLICY");
  assert.deepEqual(selection, {
    symbols: ["xyz:SP500", "xyz:GOLD"],
    base: null,
    macros: ["DGS10", "dgs2"],
  });
  const url = comparisonUrl(new URL("https://example.test/terminal"), selection!);
  assert.match(url, /macro=DGS10%2Cdgs2/);
  assert.deepEqual(comparisonSelectionFromSearch(new URL(`https://example.test${url}`).search), selection);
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

test("macro chart rows normalize each series without filling missing observations", () => {
  const rows = comparisonChartRows({
    series: [
      {
        instrument_id: "instrument:a",
        points: [
          { time: "2026-12-01T00:00:00Z", normalized_close: 1 },
          { time: "2026-12-02T00:00:00Z", normalized_close: 1.02 },
          { time: "2026-12-03T00:00:00Z", normalized_close: 1.01 },
        ],
      },
    ],
    macro_histories: [
      {
        series: { series_id: "macro:fred:dgs10" },
        observations: [
          { observation_time: "2026-12-01T00:00:00Z", value: 10 },
          { observation_time: "2026-12-03T00:00:00Z", value: 5 },
        ],
      },
    ],
  });
  assert.deepEqual(rows, [
    { time: "2026-12-01T00:00:00Z", "instrument:a": 1, "macro:fred:dgs10": 1 },
    { time: "2026-12-02T00:00:00Z", "instrument:a": 1.02, "macro:fred:dgs10": null },
    { time: "2026-12-03T00:00:00Z", "instrument:a": 1.01, "macro:fred:dgs10": 0.5 },
  ]);
});

test("unavailable macro selections stay explicit without replacing market rows", () => {
  const unavailable = [
    { query: "DGS10", provider: "fred" },
    { query: "DGS2", provider: "fred" },
  ];
  assert.equal(isUnavailableMacro("DGS10", unavailable), true);
  assert.equal(isUnavailableMacro("SYNTHPOLICY", unavailable), false);
  assert.equal(
    unavailableMacroNotice(unavailable),
    "Macro history unavailable: DGS10 (fred), DGS2 (fred). Selections stay selected, market history remains shown, and no observations are substituted.",
  );
  assert.equal(unavailableMacroNotice([]), null);
});

test("comparison evidence notes distinguish real replay evidence from synthetic examples", () => {
  assert.equal(
    comparisonEvidenceNote({
      instruments: [{ provider_symbols: [{ provider: "hyperliquid" }] }],
      macro_histories: [{ series: { provenance: { provider: "fred" } } }],
    }),
    "Hyperliquid market history · FRED macro history; no synthetic series in this comparison.",
  );
  assert.equal(
    comparisonEvidenceNote({ instruments: [{ provider_symbols: [{ provider: "synthetic-market" }] }] }),
    "Includes synthetic fixture examples; illustrative only, not market evidence.",
  );
});
