/* The ScaleDown panel's pure decisions, against the contract in
   backend/app/routers/scaledown.py.

   These tests pin the one thing the panel must never do: turn an answer the
   route did NOT send into a figure it appears to have measured. The backend
   reports a percentile over no calls as null, and a spend cap nobody
   configured as `capped: false` with `remaining_usd: null` — neither is a
   zero, and both print as "—" rather than as 0 ms or 0% of nothing. */

import assert from "node:assert/strict";
import { test } from "node:test";
import {
  budgetShare,
  cacheHitRate,
  latestNotes,
  type ScaleDownBudget,
  type ScaleDownNote,
} from "../src/api/scaledown.ts";

function budget(over: Partial<ScaleDownBudget> = {}): ScaleDownBudget {
  return {
    daily_cap_usd: 0,
    capped: false,
    usd_per_1k_tokens: 0,
    spent_usd: 0,
    remaining_usd: null,
    over_budget: false,
    calls_today: 0,
    tokens_today: 0,
    ...over,
  };
}

test("the cache hit rate is a share of the calls, and null when nothing was called", () => {
  assert.equal(cacheHitRate({ calls: 10, cache_hits: 4 }), 0.4);
  // The route's own zero-calls answer: no evidence, not a 0% hit rate.
  assert.equal(cacheHitRate({ calls: 0, cache_hits: 0 }), null);
  assert.equal(cacheHitRate({ calls: 10, cache_hits: null }), null);
  assert.equal(cacheHitRate(null), null);
  assert.equal(cacheHitRate(undefined), null);
});

test("a hit count the route did not bound cannot push the share past 100%", () => {
  assert.equal(cacheHitRate({ calls: 4, cache_hits: 9 }), 1);
});

test("a budget with no cap configured has no share, so no bar is drawn", () => {
  assert.equal(budgetShare(budget()), null);
  assert.equal(budgetShare(null), null);
  assert.equal(budgetShare(undefined), null);
});

test("a capped budget reports how much of the cap is spent", () => {
  const capped = budget({ capped: true, daily_cap_usd: 5, spent_usd: 1.25 });
  assert.equal(budgetShare(capped), 0.25);
});

test("over-spending clamps to a full bar rather than overflowing the track", () => {
  const over = budget({ capped: true, daily_cap_usd: 2, spent_usd: 3, over_budget: true });
  assert.equal(budgetShare(over), 1);
});

test("the newest notes read first, and only as many as the page holds", () => {
  const notes: ScaleDownNote[] = [
    { stamp: "09:00", tool: "search", text: "oldest" },
    { stamp: "10:00", tool: "search", text: "middle" },
    { stamp: "11:00", tool: "forecast", text: "newest" },
  ];
  assert.deepEqual(
    latestNotes(notes, 2).map((n) => n.text),
    ["newest", "middle"],
  );
  assert.deepEqual(latestNotes([], 3), []);
});
