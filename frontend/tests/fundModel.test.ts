import assert from "node:assert/strict";
import { test } from "node:test";
import { csvCell, entryExposure, percent, readJournal, toCsv } from "../src/components/fundModel.ts";
import type { TradingPosition } from "../src/api/trading.ts";

test("entry exposure separates long, short, gross and net without treating it as equity", () => {
  const positions = [{ qty: 2, entry_price: 100, side: "long" }, { qty: -3, entry_price: 50, side: "short" }] as TradingPosition[];
  assert.deepEqual(entryExposure(positions), { long: 200, short: 150, gross: 350, net: 50 });
  assert.deepEqual(entryExposure([]), { long: 0, short: 0, gross: 0, net: 0 });
});

test("CSV exports quote delimiters and neutralize formula injection but preserve numbers", () => {
  assert.equal(csvCell('strategy,"A"'), '"strategy,""A"""');
  assert.equal(csvCell("=HYPERLINK(1)"), '"\'=HYPERLINK(1)"');
  assert.equal(csvCell(" \t@SUM(A1)"), '"\' \t@SUM(A1)"');
  assert.equal(csvCell(-42), '"-42"');
  assert.equal(csvCell(null), '""');
  assert.equal(toCsv([{ symbol: "BTC", pnl: -42 }, { symbol: "ETH", note: "a,b" }]), '"symbol","pnl","note"\r\n"BTC","-42",""\r\n"ETH","","a,b"');
});

test("unavailable percentages stay unknown rather than becoming zero", () => {
  assert.equal(percent(undefined), "—");
  assert.equal(percent(Number.NaN), "—");
  assert.equal(percent(0), "0.0%");
  assert.equal(percent(0.125), "12.5%");
});

test("operator notebook tolerates corrupt and outdated browser storage", () => {
  assert.deepEqual(readJournal("oops"), []);
  assert.deepEqual(readJournal('{"text":"wrong shape"}'), []);
  const valid = { id: "1", text: "Review reconciliation", done: false, createdAt: "2026-12-02T12:00:00Z" };
  assert.deepEqual(readJournal(JSON.stringify([valid, null, { text: "missing fields" } ])), [valid]);
});
