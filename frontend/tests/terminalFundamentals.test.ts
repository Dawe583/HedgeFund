import assert from "node:assert/strict";
import { test } from "node:test";
import {
  fundamentalDisplayRows,
  targetFromScreenerRow,
} from "../src/components/terminalFundamentalsState.ts";
import type { TerminalFundamentals } from "../src/api/terminal.ts";

const fact = {
  schema_version: "terminal-v1",
  fact_id: "fact:us-equity-nasdaq-aapl-market-cap",
  instrument_id: "instrument:us-equity-nasdaq-aapl",
  metric: "market_cap",
  value: 3500000000000,
  unit: "USD",
  period_type: "instant",
  period_start: null,
  period_end: null,
  fiscal_period: null,
  as_of_time: "2026-12-16T00:30:00Z",
  provenance: {
    source: "tradingview-scanner",
    provider: "tradingview",
    license: "unknown",
    access_tier: "public",
    query: { endpoint: "https://scanner.tradingview.com/america/scan", parameters: {} },
    revision: null,
    observation_time: "2026-12-16T00:30:00Z",
    publication_time: null,
    availability_time: null,
    ingestion_time: "2026-12-16T00:30:00Z",
    first_known_time: "2026-12-16T00:30:00Z",
    market_close_time: null,
    revision_time: null,
  },
} as const;

test("a screener row carries its exact identity into the fundamentals target", () => {
  assert.deepEqual(
    targetFromScreenerRow({
      symbol: "AAPL",
      exchange: "NASDAQ",
      terminalInstrumentId: "instrument:us-equity-nasdaq-aapl",
    }),
    {
      symbol: "AAPL",
      exchange: "NASDAQ",
      terminalInstrumentId: "instrument:us-equity-nasdaq-aapl",
    },
  );
});

test("fundamental rows keep requested missing metrics visible with lineage null", () => {
  const rows = fundamentalDisplayRows({
    schema_version: "terminal-v1",
    resolution: {
      schema_version: "terminal-v1",
      query: "NASDAQ:AAPL",
      status: "resolved",
      instrument: null,
      matched_provider_symbol: null,
      candidate_instrument_ids: [],
      confidence: 0.9,
      reason: null,
      provenance: fact.provenance,
    },
    facts: [fact],
    requested_metrics: ["market_cap", "beta_1_year"],
    missing_metrics: ["beta_1_year"],
    provenance: fact.provenance,
  } as unknown as TerminalFundamentals);

  assert.equal(rows.length, 2);
  assert.equal(rows[0].missing, false);
  assert.equal(rows[0].unit, "USD");
  assert.equal(rows[0].provider, "tradingview");
  assert.equal(rows[0].firstKnownTime, "2026-12-16T00:30:00Z");
  assert.deepEqual(rows[1], {
    metric: "beta_1_year",
    value: null,
    unit: null,
    period: null,
    asOfTime: null,
    firstKnownTime: null,
    provider: null,
    revision: null,
    missing: true,
  });
});
