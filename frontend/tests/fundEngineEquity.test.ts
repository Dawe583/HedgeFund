import assert from "node:assert/strict";
import { test } from "node:test";
import { engineEquityTile } from "../src/components/fundModel.ts";
import { money } from "../src/components/money.ts";
import type { OverviewFund, OverviewTradingEquity } from "../src/api/overview.ts";

type Paper = OverviewFund["paper"];

const usd = money("USD");

const frozenLedger: OverviewTradingEquity = {
  as_of: "2026-12-03T21:35:47",
  available: true,
  currency: "USD",
  source: "equity_points",
  value: 15000,
  value_base: 13863.22,
};

/** The same reading's live counterpart: the main book, marked. */
const markedMain: Paper = {
  as_of: "2026-12-13T16:42:11.739685+00:00",
  available: true,
  crypto_equity: 7500,
  currency: "USD",
  day_pnl: -18.47,
  day_realized_pnl: -305.59,
  day_unrealized_pnl: 287.11,
  main_equity: 9876.54,
  open_positions: 13,
  total_equity: 24876.54,
  tradflow_equity: 7500,
  unpriced_positions: 0,
};

test("the Hyperliquid tile shows the marked main book, not the frozen ledger equity", () => {
  const tile = engineEquityTile("hyperliquid", frozenLedger, markedMain);
  assert.equal(tile.amount, usd.format(9876.54));
  assert.notEqual(tile.amount, usd.format(15000), "the frozen ledger figure must not reach the Hyperliquid tile");
  assert.match(tile.label, /Hyperliquid/);
  assert.doesNotMatch(tile.label, /ledger/i, "this tile is the paper book, not the ledger");
  assert.match(tile.note, /oldest input/i);
});

test("a Hyperliquid book with no mark is unknown, never zero and never the ledger figure", () => {
  const unmarked: Paper = { ...markedMain, main_equity: null };
  for (const paper of [unmarked, undefined]) {
    const tile = engineEquityTile("hyperliquid", frozenLedger, paper);
    assert.equal(tile.amount, "—");
    assert.notEqual(tile.amount, usd.format(0));
    assert.notEqual(tile.amount, usd.format(15000));
    assert.match(tile.note, /unavailable/i);
  }
});

test("the default venue keeps the ledger reading, including its own empty state", () => {
  const ledger = engineEquityTile("default", frozenLedger, markedMain);
  assert.equal(ledger.label, "Engine equity · ledger DB");
  assert.equal(ledger.amount, usd.format(15000));
  assert.match(ledger.note, /Shared-ledger engine reading/);

  const empty = engineEquityTile("default", { ...frozenLedger, available: false, value: null, as_of: null }, markedMain);
  assert.equal(empty.amount, "—");
  assert.equal(empty.note, "No portfolio equity in the ledger DB");
});
