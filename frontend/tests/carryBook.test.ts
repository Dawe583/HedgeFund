import assert from "node:assert/strict";
import { test } from "node:test";
import type { TradingCarryBook } from "../src/api/trading";
import { capitalBasis, carryBookBadge, cashTone, fmtCash, fmtRatioPct } from "../src/components/carryBook";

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

test("capital ratios render as signed percentages and the basis says what was measured", () => {
  assert.equal(fmtRatioPct("-0.00790440"), "−0.790%");
  assert.equal(fmtRatioPct("0.0123"), "+1.230%");
  assert.equal(fmtRatioPct("0"), "0.000%");
  assert.equal(fmtRatioPct("nope"), "—");
  const capital = {
    declared: true, risk_profile: "crypto_high_risk", perp_leverage: "2", maintenance_margin_rate: "0.004",
    cash_hurdle_apr: "0.04", committed: "301.604", gross_to_capital: "1.3402", valued_at: "2026-01-02T00:00:00.000000+00:00",
    valuation: "mark" as const, marked_net: "-2.384", return_on_capital: "-0.0079", hurdle: "0.03", excess_vs_hurdle: "-2.414",
    perp_margin: "101", perp_margin_equity: "91.22", maintenance_margin: "0.848", margin_headroom: "90.372", liquidation_price: "150.11",
  };
  assert.match(capitalBasis(capital), /2x perp under crypto_high_risk · marked at exit-side quotes/);
  assert.match(capitalBasis({ ...capital, valuation: "realized_only" }), /not marked yet/);
  assert.match(capitalBasis({ ...capital, declared: false }), /^Legacy book/);
  assert.match(capitalBasis({ ...capital, valuation: null }), /no capital committed yet/);
});
