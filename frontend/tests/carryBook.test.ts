import assert from "node:assert/strict";
import { test } from "node:test";
import type { TradingCarryBook } from "../src/api/trading";
import { carryBookBadge, cashTone, fmtCash } from "../src/components/carryBook";

const base: TradingCarryBook = {
  state: "absent",
  path: "/data/carry-paper/book.db",
  settlements_booked: 0,
  events: [],
};

test("carry book badge names every state honestly", () => {
  assert.equal(carryBookBadge(base).label, "No book");
  assert.match(carryBookBadge(base).title, /carry-paper\/book\.db/);
  assert.equal(carryBookBadge({ ...base, state: "invalid", note: "not a paper carry database" }).tone, "down");
  assert.equal(carryBookBadge({ ...base, state: "flat" }).label, "Flat");
  const open = carryBookBadge({ ...base, state: "open", next_settlement_due: "2026-01-01T08:00:00.000000+00:00" });
  assert.equal(open.label, "Pair open");
  assert.match(open.title, /08:00:00/);
  assert.equal(carryBookBadge({ ...base, state: "closed" }).label, "Round trip closed");
});

test("cash strings keep their sign and digits without float rounding", () => {
  assert.equal(fmtCash("0.22"), "+0.22");
  assert.equal(fmtCash("-6.0000"), "−6");
  assert.equal(fmtCash("0"), "0");
  assert.equal(fmtCash("0.00001", 4), "+0…");
  assert.equal(fmtCash("12.345678", 4), "+12.3456…");
  assert.equal(fmtCash("123456789012345678.9"), "+123456789012345678.9");
  assert.equal(cashTone("-0.5"), "text-down");
  assert.equal(cashTone("0.000"), "text-ink-soft");
  assert.equal(cashTone("3"), "text-up");
});
