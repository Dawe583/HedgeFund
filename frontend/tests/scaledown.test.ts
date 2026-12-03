/* The ScaleDown surfaces on the frontend, in two halves that meet one rule:
   never turn an answer the route did NOT send into a figure it appears to have
   measured.

   The first half is the tab's pure decisions, against the contract in
   backend/app/routers/scaledown.py: the backend reports a percentile over no
   calls as null, and a spend cap nobody configured as `capped: false` with
   `remaining_usd: null` — neither is a zero, and both print as "—" rather than
   as 0 ms or 0% of nothing.

   The second half is the Dashboard's research panel: the two read-only reads
   (status flags, latest notes) and every state a read can be in. Same jsdom
   pattern as intel.test.ts — the behaviour under test IS the render. The panel
   writes nothing and has no buttons; the test pins that too, because
   "read-only" is the whole point of showing a research feed on a dashboard. */

import assert from "node:assert/strict";
import { test } from "node:test";
import { JSDOM } from "jsdom";
import {
  budgetShare,
  cacheHitRate,
  latestNotes,
  type ScaleDownBudget,
  type ScaleDownNote,
} from "../src/api/scaledown.ts";
import { NOTE_LIMIT, latestNotes as latestNotesForPanel } from "../src/components/scaledownNotes.ts";

/* ------------------------------------------------- the tab's pure decisions */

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

/* --------------------------------------- the Dashboard panel's render states */

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://localhost/",
  pretendToBeVisual: true,
});
for (const key of ["window", "document", "navigator", "HTMLElement", "CustomEvent", "getComputedStyle", "location", "requestAnimationFrame", "cancelAnimationFrame", "ResizeObserver"]) {
  const v = (dom.window as unknown as Record<string, unknown>)[key];
  if (v === undefined) continue;
  Object.defineProperty(globalThis, key, { value: v, configurable: true, writable: true });
}

const React = await import("react");
const { createRoot } = await import("react-dom/client");
const { act } = React;
const { ScaledownNotesViewForTest } = await import("../src/components/ScaledownNotesPanel.tsx");

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

const cleanups: (() => void)[] = [];
process.on("exit", () => {
  for (const c of cleanups) c();
});

async function render(node: React.ReactElement): Promise<[HTMLElement, () => void]> {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(node);
  });
  const cleanup = () => {
    act(() => root.unmount());
    host.remove();
  };
  cleanups.push(cleanup);
  return [host, cleanup];
}

const note = (i: number) => ({ stamp: `stamp-${i}`, tool: `tool-${i}`, text: `body-${i}` });
const research = (notes: ReturnType<typeof note>[]) => ({
  notes,
  // The backend's `updated_at` is the newest note's own stamp, not an ISO date.
  updated_at: notes.length ? notes[notes.length - 1].stamp : null,
});
const idle = {
  loading: false,
  status: null,
  statusError: null,
  research: null,
  researchError: null,
};

test("the panel keeps the newest notes, newest first", () => {
  const notes = [0, 1, 2, 3, 4].map(note);
  assert.equal(NOTE_LIMIT, 3, "a dashboard panel shows three, not the whole file");
  assert.deepEqual(
    latestNotesForPanel(notes).map((n: { stamp: string }) => n.stamp),
    ["stamp-4", "stamp-3", "stamp-2"],
    "the loop appends, so the tail is the news and it reads newest first",
  );
  assert.deepEqual(
    latestNotesForPanel([0, 1].map(note)).map((n: { stamp: string }) => n.stamp),
    ["stamp-1", "stamp-0"],
    "a short file still reads newest first",
  );
  assert.deepEqual(latestNotesForPanel([]), []);
});

test("a read in flight says so, and claims nothing yet", async () => {
  const [host] = await render(React.createElement(ScaledownNotesViewForTest, { ...idle, loading: true }));
  assert.match(host.textContent ?? "", /Loading/);
  assert.equal(host.querySelectorAll("dd").length, 0, "no flag is guessed while loading");
});

test("status flags are words, never a colour alone", async () => {
  const [host] = await render(
    React.createElement(ScaledownNotesViewForTest, {
      ...idle,
      status: { enabled: true, toolcall: false, forecast: true },
    }),
  );
  const word = (label: string) => {
    const dt = [...host.querySelectorAll("dt")].find((d) => d.textContent === label);
    assert.ok(dt, `the panel names the ${label} flag`);
    return dt.nextElementSibling?.textContent;
  };
  assert.equal(word("Model access"), "Enabled");
  assert.equal(word("Tool calls"), "Off");
  assert.equal(word("Forecast"), "On");
});

test("a disabled deployment says Disabled, and both switches say Off", async () => {
  const [host] = await render(
    React.createElement(ScaledownNotesViewForTest, {
      ...idle,
      status: { enabled: false, toolcall: false, forecast: false },
    }),
  );
  const text = host.textContent ?? "";
  assert.match(text, /Disabled/);
  assert.doesNotMatch(text, /Enabled/);
  assert.doesNotMatch(text, /\bOn\b/, "nothing is on when the deployment is disabled");
});

test("the latest notes are a list of stamp, tool and text, newest first", async () => {
  const [host] = await render(
    React.createElement(ScaledownNotesViewForTest, { ...idle, research: research([0, 1, 2, 3].map(note)) }),
  );
  const list = host.querySelector("ul");
  assert.ok(list, "notes are a list — a screen reader can count them");
  assert.equal(list.querySelectorAll("li").length, NOTE_LIMIT);
  const text = host.textContent ?? "";
  assert.match(text, /stamp-3/);
  assert.match(text, /tool-3/);
  assert.match(text, /body-3/);
  assert.ok(!text.includes("stamp-0"), "the oldest note is left in the file, not the panel");
  assert.ok(
    text.indexOf("stamp-3") < text.indexOf("stamp-2"),
    "the newest note reads first",
  );
  assert.ok(host.querySelectorAll("h3").length >= 2, "status and notes are headed");
});

test("no notes yet is a sentence, not an empty list", async () => {
  const [host] = await render(
    React.createElement(ScaledownNotesViewForTest, { ...idle, research: research([]) }),
  );
  assert.match(host.textContent ?? "", /No research notes yet/);
  assert.equal(host.querySelector("ul"), null);
});

test("a failed read is the backend's own words, and does not hide the other read", async () => {
  const [host] = await render(
    React.createElement(ScaledownNotesViewForTest, {
      ...idle,
      status: { enabled: true, toolcall: true, forecast: false },
      statusError: "Status is down.",
      researchError: "Research is down.",
    }),
  );
  const text = host.textContent ?? "";
  assert.match(text, /Status is down\./);
  assert.match(text, /Research is down\./);
});

test("read-only: the panel offers no button at all", async () => {
  const [host] = await render(
    React.createElement(ScaledownNotesViewForTest, {
      ...idle,
      status: { enabled: true, toolcall: true, forecast: true },
      research: research([note(0)]),
    }),
  );
  assert.equal(host.querySelectorAll("button").length, 0);
});
