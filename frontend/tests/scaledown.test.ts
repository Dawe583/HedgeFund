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
  askScaleDown,
  budgetShare,
  cacheHitRate,
  evalHistory,
  evidenceLines,
  experimentRuns,
  getScaleDownBrief,
  getScaleDownBriefs,
  getScaleDownExperiments,
  getScaleDownQuality,
  getScaleDownScenarios,
  historyBehind,
  latestEvalRun,
  latestNotes,
  latestResearchRun,
  newestFirst,
  researchRunsBehind,
  researchStepCount,
  runScenario,
  scoreFraction,
  searchScaleDownMemory,
  shockPct,
  SHOCK_MAX,
  SHOCK_MIN,
  type ScaleDownBudget,
  type ScaleDownEval,
  type ScaleDownEvalRun,
  type ScaleDownNote,
  type ScaleDownQuality,
  type ScaleDownResearchRun,
  type ScaleDownResearchRuns,
  type ScaleDownScenario,
} from "../src/api/scaledown.ts";
import { api } from "../src/api/client.ts";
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
const { ScaledownAskView, ScaledownExperiments, ScaledownExperimentsView, ScaledownMemory, ScaledownMemoryView, ScaledownScenario, ScaledownScenarioView, ScaledownView } = await import(
  "../src/components/ScaledownPanel.tsx"
);
const { FeedHealthStrip } = await import("../src/components/Trading.tsx");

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
  // A component that ticks on an interval left mounted keeps the event loop —
  // and the test process — alive forever, so a caller that mounts one releases
  // it as soon as its assertions are done; cleanup-at-exit stays as backstop.
  let released = false;
  const cleanup = () => {
    if (released) return;
    released = true;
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
  onRetry: () => {},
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

test("a read in flight is a status a screen reader is told about, not a quiet line", async () => {
  const [host] = await render(React.createElement(ScaledownNotesViewForTest, { ...idle, loading: true }));
  const status = host.querySelector('[role="status"]');
  assert.ok(status, "the wait is announced");
  assert.match(status.textContent ?? "", /Loading ScaleDown status and notes/);
  assert.equal(host.querySelector('[role="alert"]'), null, "a wait is not a failure");
  assert.equal(host.querySelectorAll("button").length, 0, "nothing is offered before the read answers");
});

test("a failed status or notes read is announced, and each offers Retry", async () => {
  let retried = 0;
  const [host] = await render(
    React.createElement(ScaledownNotesViewForTest, {
      ...idle,
      statusError: "Status is down.",
      researchError: "Research is down.",
      onRetry: () => (retried += 1),
    }),
  );

  const alerts = [...host.querySelectorAll('[role="alert"]')];
  assert.equal(alerts.length, 2, "each failed read is announced where it failed");
  assert.deepEqual(
    alerts.map((alert) => alert.textContent),
    ["Status is down.", "Research is down."],
  );

  const retries = [...host.querySelectorAll("button")].filter((b) => b.textContent === "Retry");
  assert.equal(retries.length, 2, "each failed read can be asked again");
  assert.match(
    retries[0].getAttribute("aria-label") ?? "",
    /^Retry the ScaleDown status read$/,
    "two Retry buttons on one panel still say which read each one makes",
  );
  assert.match(retries[1].getAttribute("aria-label") ?? "", /research notes read$/);

  await act(async () => {
    retries[0].click();
  });
  assert.equal(retried, 1, "Retry re-reads rather than only saying it will");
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
  assert.match(
    text,
    /Showing the newest 3 of 4 notes/,
    "a glance that hides the rest of the file says so, in the one bound both panels share",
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

/* ----------------------------------- P1: the desk's record and its question

   The four sections the tab gained — digest, events, post-mortems, eval — and
   the one box that asks it something. Same rule as the halves above, applied
   to four more payloads: an order the route did not guarantee is the panel's
   to make explicit, a figure that was never recorded prints "—", and a colour
   is never the only thing carrying a fact. */

const run = (at: string, score: number | null, cases: number | null = 10): ScaleDownEvalRun => ({
  at,
  model: `model-${at.slice(11, 13)}`,
  score,
  cases,
});

test("a digest reads newest first, and a stamp that is not a date goes last", () => {
  const items = [
    { at: "2026-01-01T08:00:00Z", title: "morning" },
    { at: "2026-01-01T10:00:00Z", title: "midday" },
    { at: "not a date", title: "undated" },
    { at: "2026-01-01T09:00:00Z", title: "later morning" },
  ];
  assert.deepEqual(
    newestFirst(items).map((item) => item.title),
    ["midday", "later morning", "morning", "undated"],
    "an unorderable stamp keeps its place at the end rather than jumping to the front",
  );
  assert.deepEqual(newestFirst([]), []);
});

test("a score is a share of the cases, and a figure outside 0..1 is not one", () => {
  assert.equal(scoreFraction(0.475), 0.475);
  assert.equal(scoreFraction(0), 0);
  assert.equal(scoreFraction(1), 1);
  assert.equal(scoreFraction(4.75), null, "4.75 is not 475% of the cases");
  assert.equal(scoreFraction(-0.1), null);
  assert.equal(scoreFraction(null), null);
  assert.equal(scoreFraction(undefined), null);
  assert.equal(scoreFraction(Number.NaN), null);
});

test("the eval headlines the route's latest run, and does not print it twice", () => {
  const newest = run("2026-01-02T10:00:00Z", 0.5);
  const older = run("2026-01-01T10:00:00Z", 0.4);
  const evaluation: ScaleDownEval = { runs: [older, newest], latest: newest };
  assert.equal(latestEvalRun(evaluation), newest);
  assert.deepEqual(evalHistory(evaluation), [older], "the headlined run is left out of the history");

  // A `latest` that is not a run at all — a stamp, an id — falls back to the
  // newest run the payload actually carries.
  const odd = { runs: [older, newest], latest: "2026-01-02" } as unknown as ScaleDownEval;
  assert.equal(latestEvalRun(odd), newest);
  assert.equal(latestEvalRun({ runs: [], latest: null }), null);
  assert.deepEqual(evalHistory({ runs: [], latest: null }), []);
});

test("two eval runs at one stamp and model are two runs, and only the headline leaves", () => {
  const at = "2026-01-02T10:00:00Z";
  const twin = (score: number): ScaleDownEvalRun => ({ at, model: "sd_classify", score, cases: 120 });
  const first = twin(0.25);
  const second = twin(0.5);

  // The route's `latest` is its own object, not the list's entry: it stands for
  // ONE of the two, so one row leaves the history and the other still prints.
  const copied = evalHistory({ runs: [first, second], latest: { ...second } });
  assert.equal(copied.length, 1, "a second run at the same stamp and model is not a duplicate");
  assert.equal(copied[0], second, "the first run matching the headline is the one it stands for");

  // And when the route sends the list's own object, the twin beside it stays:
  // the old rule dropped every run whose stamp and model matched the headline.
  assert.deepEqual(
    evalHistory({ runs: [first, second], latest: second }),
    [first],
    "the headlined object is dropped, not every run that matches it",
  );

  // Three runs at one stamp: the headline takes one row, two stay.
  const third = twin(0.75);
  assert.equal(evalHistory({ runs: [first, second, third], latest: third }).length, 2);

  // A `latest` that is not in the list at all costs the list nothing.
  const stranger = { at: "2026-01-03T10:00:00Z", model: "sd_other", score: 0.9, cases: 10 };
  assert.equal(evalHistory({ runs: [first, second], latest: stranger }).length, 2);
});

test("an evidence line is text the route sent, and nothing is invented for the rest", () => {
  assert.deepEqual(
    evidenceLines(["BTC 4h close", "   ", { title: "note 3" }, { text: "note 4", title: "unused" }, 7, null]),
    ["BTC 4h close", "note 3", "note 4"],
  );
  assert.deepEqual(evidenceLines("line 1\n\n  line 2  "), ["line 1", "line 2"]);
  assert.deepEqual(evidenceLines("   \n  "), []);
  assert.deepEqual(evidenceLines(undefined), []);
  assert.deepEqual(evidenceLines(42), []);
});

test("research step count reads both recorded integers and backend step lists", () => {
  assert.equal(researchStepCount(3), 3);
  assert.equal(researchStepCount([{ step: "plan" }, { step: "read" }, { step: "critique" }]), 3);
  assert.equal(researchStepCount([]), 0);
  assert.equal(researchStepCount(null), null);
  assert.equal(researchStepCount(undefined), null);
});

/** Stand a fake `fetch` up for the length of one call, and put the real one
    back however the call ends. */
async function withFetch<T>(
  reply: (url: string, init?: RequestInit) => Promise<unknown>,
  run: () => Promise<T>,
): Promise<T> {
  const original = globalThis.fetch;
  globalThis.fetch = ((url: string, init?: RequestInit) => reply(String(url), init)) as typeof fetch;
  try {
    return await run();
  } finally {
    globalThis.fetch = original;
  }
}

test("a question comes back as the desk's answer and the lines it stands on", async () => {
  const seen: { url: string; body: string }[] = [];
  const reply = await withFetch(
    async (url, init) => {
      seen.push({ url, body: String(init?.body ?? "") });
      return {
        ok: true,
        status: 200,
        json: async () => ({ answer: "Two paper trades.", evidence: ["BTC 4h", { title: "note 3" }, null] }),
      };
    },
    () => askScaleDown("What did the desk do today?"),
  );
  assert.equal(seen[0].url, "/api/scaledown/ask");
  assert.equal(seen[0].body, JSON.stringify({ question: "What did the desk do today?" }));
  assert.equal(reply.answer, "Two paper trades.");
  assert.deepEqual(reply.evidence, ["BTC 4h", "note 3"]);
});

test("an answer the route did not write is null, not an empty sentence", async () => {
  const reply = await withFetch(
    async () => ({ ok: true, status: 200, json: async () => ({ answer: "  ", evidence: [] }) }),
    () => askScaleDown("anything"),
  );
  assert.equal(reply.answer, null, "whitespace is not an answer");
  assert.deepEqual(reply.evidence, []);
});

test("a refused question is the backend's own words, or the status when it wrote none", async () => {
  await assert.rejects(
    withFetch(
      async () => ({ ok: false, status: 429, json: async () => ({ detail: "Today's cap is spent." }) }),
      () => askScaleDown("q"),
    ),
    /Today's cap is spent\./,
  );
  await assert.rejects(
    withFetch(
      async () => ({
        ok: false,
        status: 503,
        json: async () => {
          throw new Error("not JSON");
        },
      }),
      () => askScaleDown("q"),
    ),
    /HTTP 503/,
    "a body that is not a refusal leaves the status as the one thing that can be said",
  );
});

/* ------------------------------------------ the four sections' render states */

const noFeed = { data: null, error: null };

/** The page with every read made and nothing to say, so each test hands it
    exactly the one section it is about. */
function viewProps(over: Record<string, unknown> = {}) {
  return {
    loading: false,
    at: new Date("2026-01-01T10:00:00Z"),
    status: null,
    statusError: null,
    metrics: null,
    metricsError: null,
    tasks: null,
    tasksError: null,
    research: null,
    researchError: null,
    digest: noFeed,
    events: noFeed,
    postmortems: noFeed,
    evaluation: noFeed,
    alerts: noFeed,
    filings: noFeed,
    researchRuns: noFeed,
    portfolioBrief: noFeed,
    riskBrief: noFeed,
    portfolioBriefs: noFeed,
    riskBriefs: noFeed,
    scenarios: noFeed,
    experiments: noFeed,
    quality: noFeed,
    busy: false,
    onReload: () => {},
    ...over,
  };
}

test("a read in flight says so before any section claims anything", async () => {
  const [host] = await render(React.createElement(ScaledownView, viewProps({ loading: true })));
  assert.match(host.textContent ?? "", /Loading ScaleDown/);
  assert.equal(host.querySelectorAll("h2").length, 0, "no section is drawn before the first read answers");
});

test("the digest prints newest first, and an empty one is a sentence", async () => {
  const [host] = await render(
    React.createElement(
      ScaledownView,
      viewProps({
        digest: {
          data: {
            updated_at: "2026-01-01T10:00:00Z",
            items: [
              { at: "2026-01-01T08:00:00Z", title: "Morning line", summary: "two trades" },
              { at: "2026-01-01T10:00:00Z", title: "Newest line", summary: "one close" },
            ],
          },
          error: null,
        },
      }),
    ),
  );
  const text = host.textContent ?? "";
  assert.ok(text.includes("Newest line") && text.includes("Morning line"));
  assert.ok(text.indexOf("Newest line") < text.indexOf("Morning line"), "the newest line reads first");
  const list = host.querySelector('ul[aria-label="ScaleDown daily digest"]');
  assert.equal(list?.querySelectorAll("li").length, 2, "a list a screen reader can count");

  const [empty] = await render(
    React.createElement(
      ScaledownView,
      viewProps({ digest: { data: { items: [], updated_at: null }, error: null } }),
    ),
  );
  assert.match(empty.textContent ?? "", /nothing to report yet/);
  assert.equal(empty.querySelector('ul[aria-label="ScaleDown daily digest"]'), null);
});

test("a failed digest is the backend's words, and claims nothing about the digest", async () => {
  const [host] = await render(
    React.createElement(ScaledownView, viewProps({ digest: { data: null, error: "The digest is down." } })),
  );
  const text = host.textContent ?? "";
  assert.match(text, /The digest is down\./);
  assert.doesNotMatch(text, /nothing to report yet/, "a read that failed cannot say the digest is empty");
});

test("an event's impact is a chip whose text carries the figure, never the colour alone", async () => {
  const [host] = await render(
    React.createElement(
      ScaledownView,
      viewProps({
        events: {
          data: {
            events: [
              {
                at: "2026-01-01T09:00:00Z",
                kind: "fill",
                symbol: "BTC",
                impact: -0.8,
                title: "Stop filled",
                summary: "",
              },
              {
                at: "2026-01-01T09:30:00Z",
                kind: "halt",
                symbol: "ETH",
                impact: "high",
                title: "Venue halted",
                summary: "",
              },
            ],
          },
          error: null,
        },
      }),
    ),
  );
  const chips = [...host.querySelectorAll('ul[aria-label="ScaleDown events"] li span')];
  const negative = chips.find((chip) => /0[.,]8/.test(chip.textContent ?? ""));
  assert.ok(negative, "the impact figure is printed, not only coloured");
  assert.match(negative.className, /text-down/, "a fall wears the falling tone");

  const word = chips.find((chip) => chip.textContent === "high");
  assert.ok(word, "a word impact keeps the backend's own word");
  assert.match(word.className, /text-ink-soft/, "a word wears the neutral tone — no direction was measured");
});

test("a post-mortem's PnL is a signed figure, zero is neutral, and an unrecorded one is a dash", async () => {
  const [host] = await render(
    React.createElement(
      ScaledownView,
      viewProps({
        postmortems: {
          data: {
            items: [
              { at: "2026-01-01T09:00:00Z", bot: "HFT", symbol: "BTC", pnl: 12.5, summary: "closed up", lessons: "size up" },
              { at: "2026-01-01T08:00:00Z", bot: "SCALP", symbol: "ETH", pnl: 0, summary: "flat", lessons: "" },
              { at: "2026-01-01T07:00:00Z", bot: "SCALP", symbol: "SOL", pnl: null, summary: "unrecorded", lessons: "" },
            ],
          },
          error: null,
        },
      }),
    ),
  );
  const rows = [...host.querySelectorAll('ul[aria-label="ScaleDown post-mortems"] li')];
  assert.equal(rows.length, 3);
  const pnlOf = (row: Element) =>
    [...row.querySelectorAll("span")].find((span) => span.className.includes("tnum text-sm font-medium"));

  const gain = pnlOf(rows[0]);
  assert.match(gain?.textContent ?? "", /12[.,]50/, "the figure keeps its cents");
  assert.match(gain?.className ?? "", /text-up/);
  assert.match(rows[0].textContent ?? "", /size up/, "the lesson is printed with the trade");

  const flat = pnlOf(rows[1]);
  assert.match(flat?.textContent ?? "", /0[.,]00/, "a break-even trade is a measured zero");
  assert.match(flat?.className ?? "", /text-ink-faint/, "and it is neither a gain nor a miss");

  const unrecorded = pnlOf(rows[2]);
  assert.equal(unrecorded?.textContent, "—", "an unrecorded PnL is a dash, not $0.00");
  assert.match(unrecorded?.className ?? "", /text-ink-faint/);
});

test("the eval prints the latest score and its case count, then the runs behind it", async () => {
  const newest = { at: "2026-01-02T10:00:00Z", model: "sd_classify", score: 0.475, cases: 120 };
  const older = { at: "2026-01-01T10:00:00Z", model: "sd_classify", score: 0.3, cases: 120 };
  const [host] = await render(
    React.createElement(
      ScaledownView,
      viewProps({ evaluation: { data: { runs: [older, newest], latest: newest }, error: null } }),
    ),
  );
  const text = host.textContent ?? "";
  assert.match(text, /47[.,]5/, "the score is printed as the share of the cases it is");
  assert.match(text, /120/, "the case count is printed");
  const history = host.querySelector('ul[aria-label="Earlier eval runs"]');
  assert.equal(history?.querySelectorAll("li").length, 1, "the headlined run is not printed twice");
  assert.match(history?.textContent ?? "", /30/, "the earlier run is still there");

  const [empty] = await render(
    React.createElement(
      ScaledownView,
      viewProps({ evaluation: { data: { runs: [], latest: null }, error: null } }),
    ),
  );
  assert.match(empty.textContent ?? "", /No eval run has been recorded\./);
});

/* --------------------------------------------------------- the ask box */

const ask = (over: Record<string, unknown> = {}) => ({
  enabled: true,
  question: "What did the desk do today?",
  answer: null,
  error: null,
  busy: false,
  onQuestion: () => {},
  onAsk: () => {},
  ...over,
});

test("the ask box is off while model access is off, and says why", async () => {
  const [host] = await render(React.createElement(ScaledownAskView, ask({ enabled: false })));
  const input = host.querySelector<HTMLInputElement>("input");
  assert.equal(input?.disabled, true, "a question cannot be typed into a desk that cannot answer");
  assert.equal(host.querySelector<HTMLButtonElement>('button[type="submit"]')?.disabled, true);
  assert.match(host.textContent ?? "", /Model access is off/);
});

test("an empty question cannot be sent, and a question in flight cannot be sent twice", async () => {
  const [blank] = await render(React.createElement(ScaledownAskView, ask({ question: "   " })));
  assert.equal(blank.querySelector<HTMLButtonElement>('button[type="submit"]')?.disabled, true);

  const [busy] = await render(React.createElement(ScaledownAskView, ask({ busy: true })));
  assert.equal(busy.querySelector<HTMLButtonElement>('button[type="submit"]')?.disabled, true);
  assert.match(busy.textContent ?? "", /Asking…/);
});

test("a failed ask keeps the question and offers Retry", async () => {
  let asked = 0;
  const [host] = await render(
    React.createElement(
      ScaledownAskView,
      ask({ error: "The backend did not answer.", onAsk: () => (asked += 1) }),
    ),
  );
  const alert = host.querySelector('[role="alert"]');
  assert.ok(alert, "a refusal is announced, not whispered");
  assert.match(alert.textContent ?? "", /did not answer/);
  assert.equal(host.querySelector("input")?.value, "What did the desk do today?", "the question is kept");

  const retry = [...host.querySelectorAll("button")].find((button) => button.textContent === "Retry");
  assert.ok(retry, "Retry resends the question that failed");
  await act(async () => {
    retry.click();
  });
  assert.equal(asked, 1);
});

test("an answer is the desk's words with the evidence under it", async () => {
  const [host] = await render(
    React.createElement(
      ScaledownAskView,
      ask({ answer: { answer: "Two paper trades.", evidence: ["BTC 4h close", "note 3"] } }),
    ),
  );
  assert.match(host.textContent ?? "", /Two paper trades\./);
  const evidence = host.querySelector('ul[aria-label="Answer evidence"]');
  assert.equal(evidence?.querySelectorAll("li").length, 2);
  assert.match(evidence?.textContent ?? "", /BTC 4h close/);
});

test("an answer with no evidence says so once, and no answer is not an error", async () => {
  const [cited] = await render(
    React.createElement(ScaledownAskView, ask({ answer: { answer: "Two paper trades.", evidence: [] } })),
  );
  assert.match(cited.textContent ?? "", /No evidence was cited\./);

  const [silent] = await render(
    React.createElement(ScaledownAskView, ask({ answer: { answer: null, evidence: [] } })),
  );
  const text = silent.textContent ?? "";
  assert.match(text, /The desk returned no answer\./);
  assert.doesNotMatch(text, /No evidence was cited\./, "an answer that was never written has nothing to cite");
  assert.equal(silent.querySelector('[role="alert"]'), null, "an empty answer is not a failure");
});

/* ------------------------------------------- P2: what the desk is watching

   Four more read surfaces — alerts, research runs, filings, and a search of
   the notes it keeps — under the same rule as every half above: a section
   either has this minute's answer or says why it does not, an empty list is a
   sentence and not an empty list, and no fact is carried by a colour alone. */

/** Stand a fake `api.get` up for the length of one call, and put the real one
    back however the call ends. These routes are read through axios, so the
    URL the panel builds is what can be watched from here. */
async function withGet<T>(
  urls: string[],
  reply: (url: string) => unknown,
  run: () => Promise<T>,
): Promise<T> {
  const stub = api as unknown as { get: (url: string) => Promise<{ data: unknown }> };
  const original = stub.get;
  stub.get = async (url: string) => {
    urls.push(url);
    return { data: reply(url) };
  };
  try {
    return await run();
  } finally {
    stub.get = original;
  }
}

test("a memory search encodes the keyword and asks for the page's own bound", async () => {
  const urls: string[] = [];
  const found = await withGet(
    urls,
    () => ({
      query: "basis & trade",
      results: [{ path: "notes/basis.md", title: "Basis", score: 0.5, snippet: "a line" }],
    }),
    () => searchScaleDownMemory("  basis & trade  ", 10),
  );
  assert.deepEqual(urls, ["/api/scaledown/memory?q=basis%20%26%20trade&limit=10"]);
  assert.equal(found.query, "basis & trade");
  assert.equal(found.results[0].path, "notes/basis.md");
});

test("the research block headlines the route's latest run and leaves it out of the history", () => {
  const newest: ScaleDownResearchRun = {
    at: "2026-01-02T10:00:00Z",
    question: "newest question",
    status: "done",
    steps: 4,
    summary: "",
  };
  const older: ScaleDownResearchRun = {
    at: "2026-01-01T10:00:00Z",
    question: "older question",
    status: "done",
    steps: 2,
    summary: "",
  };
  const payload: ScaleDownResearchRuns = { runs: [older, newest], latest: newest };
  assert.equal(latestResearchRun(payload), newest);
  assert.deepEqual(researchRunsBehind(payload), [older], "the headlined run is not printed twice");

  // A `latest` that is not a run — a stamp, an id — falls back to the newest
  // run the payload actually carries rather than printing a run of blanks.
  const odd = { runs: [older, newest], latest: "2026-01-02" } as unknown as ScaleDownResearchRuns;
  assert.equal(latestResearchRun(odd), newest);
  assert.equal(latestResearchRun({ runs: [], latest: null }), null);
  assert.deepEqual(researchRunsBehind({ runs: [], latest: null }), []);
});

test("two research runs at one stamp and question are two runs, and only the headline leaves", () => {
  const at = "2026-01-02T10:00:00Z";
  const twin = (steps: number): ScaleDownResearchRun => ({
    at,
    question: "Does the basis hold?",
    status: "done",
    steps,
    summary: "",
  });
  const first = twin(2);
  const second = twin(4);

  // The route's `latest` is a copy of the second run, not the list's own
  // object: it stands for one of the two, so one row leaves and one stays.
  const copied = researchRunsBehind({ runs: [first, second], latest: { ...second } });
  assert.equal(copied.length, 1, "a second run of the same question is not a duplicate");
  assert.equal(copied[0], second, "the first run matching the headline is the one it stands for");

  // The route sending the list's own object leaves its twin in the history:
  // the old rule dropped every run whose stamp and question matched.
  assert.deepEqual(
    researchRunsBehind({ runs: [first, second], latest: second }),
    [first],
    "the headlined object is dropped, not every run that matches it",
  );

  // Two runs of the same question are told apart by their step counts, and
  // both of them are still there to be read.
  assert.equal(researchRunsBehind({ runs: [first, second], latest: first })[0].steps, 4);
});

test("an alert's severity is a chip whose text is the backend's word, never the colour alone", async () => {
  const [host] = await render(
    React.createElement(
      ScaledownView,
      viewProps({
        alerts: {
          data: {
            alerts: [
              {
                at: "2026-01-01T09:00:00Z",
                severity: "high",
                kind: "risk",
                symbol: "BTC",
                title: "Position over the cap",
                summary: "",
              },
              {
                at: "2026-01-01T09:10:00Z",
                severity: "info",
                kind: "news",
                symbol: "ETH",
                title: "Venue notice",
                summary: "",
              },
              {
                at: "2026-01-01T09:20:00Z",
                severity: "spike",
                kind: "odd",
                symbol: "SOL",
                title: "Word the page has not met",
                summary: "",
              },
            ],
          },
          error: null,
        },
      }),
    ),
  );
  const chips = [...host.querySelectorAll('ul[aria-label="ScaleDown alerts"] li span')];
  const chip = (word: string) => chips.find((span) => span.textContent === word);

  const high = chip("high");
  assert.ok(high, "the severity word is printed");
  assert.match(high.className, /text-down/, "and it wears the tone the fall wears");

  const info = chip("info");
  assert.match(info?.className ?? "", /text-ink-faint/, "a notice is quiet, not a fall");

  const odd = chip("spike");
  assert.match(
    odd?.className ?? "",
    /text-ink-soft/,
    "a severity the page has not met keeps the neutral ink — painting it would rank it",
  );
  assert.match(host.textContent ?? "", /Position over the cap/, "the alert's own words are printed");
});

test("no alerts yet is a sentence, not an empty list", async () => {
  const [host] = await render(
    React.createElement(ScaledownView, viewProps({ alerts: { data: { alerts: [] }, error: null } })),
  );
  assert.match(host.textContent ?? "", /raised no alerts/);
  assert.equal(host.querySelector('ul[aria-label="ScaleDown alerts"]'), null);
});

test("a failed alerts read is the backend's words, and cannot claim there are none", async () => {
  const [host] = await render(
    React.createElement(ScaledownView, viewProps({ alerts: { data: null, error: "Alerts are down." } })),
  );
  const text = host.textContent ?? "";
  assert.match(text, /Alerts are down\./);
  assert.doesNotMatch(text, /raised no alerts/);
});

test("a filing is a link only when its address is a web one, and says where it goes", async () => {
  const [host] = await render(
    React.createElement(
      ScaledownView,
      viewProps({
        filings: {
          data: {
            items: [
              {
                at: "2026-01-01T09:00:00Z",
                symbol: "AAPL",
                kind: "8-K",
                title: "Acme Q3",
                summary: "",
                url: "https://www.sec.example/acme-8k.htm",
              },
              {
                at: "2026-01-01T08:00:00Z",
                symbol: "MSFT",
                kind: "10-Q",
                title: "No address stored",
                summary: "",
                url: null,
              },
              {
                at: "2026-01-01T07:00:00Z",
                symbol: "TSLA",
                kind: "10-K",
                title: "Not a web address",
                summary: "",
                url: "javascript:alert(1)",
              },
            ],
          },
          error: null,
        },
      }),
    ),
  );
  const links = [...host.querySelectorAll('ul[aria-label="ScaleDown filings"] a')];
  assert.equal(links.length, 1, "only the filing with a web address becomes a link");
  assert.equal(links[0].getAttribute("href"), "https://www.sec.example/acme-8k.htm");
  assert.equal(links[0].getAttribute("rel"), "noreferrer", "a press that leaves the page opens a stranger's tab");
  assert.match(host.textContent ?? "", /sec\.example/, "the site it goes to is named beside it");

  const text = host.textContent ?? "";
  assert.match(text, /No address stored/, "a filing without an address is still printed");
  assert.match(text, /Not a web address/);
  assert.equal(
    [...host.querySelectorAll('ul[aria-label="ScaleDown filings"] a')].some((a) =>
      (a.getAttribute("href") ?? "").startsWith("javascript:"),
    ),
    false,
    "a javascript: address is text, never a link",
  );
});

test("no filings yet is a sentence, not an empty list", async () => {
  const [host] = await render(
    React.createElement(ScaledownView, viewProps({ filings: { data: { items: [] }, error: null } })),
  );
  assert.match(host.textContent ?? "", /no filings or earnings yet/i);
  assert.equal(host.querySelector('ul[aria-label="ScaleDown filings"]'), null);
});

test("a research run prints its status and how many steps it took", async () => {
  const newest = {
    at: "2026-01-02T10:00:00Z",
    question: "Does the basis hold?",
    status: "done",
    steps: 4,
    summary: "four notes",
  };
  const older = {
    at: "2026-01-01T10:00:00Z",
    question: "What did the filings say?",
    status: "failed",
    steps: null,
    summary: "",
  };
  const [host] = await render(
    React.createElement(
      ScaledownView,
      viewProps({ researchRuns: { data: { runs: [older, newest], latest: newest }, error: null } }),
    ),
  );
  const text = host.textContent ?? "";
  assert.match(text, /Does the basis hold\?/, "the question the run was asked");
  assert.match(text, /done/, "the status is a word");
  assert.match(text, /4 steps/, "the step count is printed");
  assert.match(text, /four notes/);

  const history = host.querySelector('ul[aria-label="Earlier research runs"]');
  assert.equal(history?.querySelectorAll("li").length, 1, "the headlined run is not printed twice");
  assert.match(history?.textContent ?? "", /What did the filings say\?/);
  assert.match(history?.textContent ?? "", /— steps/, "a run that recorded no step count prints a dash");
  assert.match(history?.textContent ?? "", /failed/);
});

test("no research runs yet is a sentence, not an empty block", async () => {
  const [host] = await render(
    React.createElement(
      ScaledownView,
      viewProps({ researchRuns: { data: { runs: [], latest: null }, error: null } }),
    ),
  );
  assert.match(host.textContent ?? "", /run nothing yet/);
  assert.equal(host.querySelector('ul[aria-label="Earlier research runs"]'), null);
});

test("the four watched sections settle independently: one failing leaves the others answering", async () => {
  const [host] = await render(
    React.createElement(
      ScaledownView,
      viewProps({
        alerts: { data: null, error: "Alerts are down." },
        filings: {
          data: {
            items: [
              { at: "2026-01-01T09:00:00Z", symbol: "AAPL", kind: "8-K", title: "Acme Q3", summary: "", url: null },
            ],
          },
          error: null,
        },
        researchRuns: {
          data: {
            runs: [
              { at: "2026-01-02T10:00:00Z", question: "Does the basis hold?", status: "done", steps: 4, summary: "" },
            ],
            latest: null,
          },
          error: null,
        },
      }),
    ),
  );
  const text = host.textContent ?? "";
  assert.match(text, /Alerts are down\./);
  assert.match(text, /Acme Q3/, "a failed alerts read does not blank the filings");
  assert.match(text, /Does the basis hold\?/, "nor the research runs");
});

test("the tab carries all four sections, and the memory search is a form of its own", async () => {
  const [host] = await render(React.createElement(ScaledownView, viewProps()));
  const headings = [...host.querySelectorAll("h2")].map((h) => h.textContent);
  for (const title of ["Alerts", "Research runs", "Filings & earnings", "Memory search"]) {
    assert.ok(headings.includes(title), `the tab has a ${title} section`);
  }
  assert.ok(host.querySelector('form[role="search"]'), "the memory search is a search form");
});

/* ------------------------------------------------------ the memory search */

const memoryFeed = (over: Record<string, unknown> = {}) => ({
  query: "",
  feed: { data: null, error: null },
  busy: false,
  onQuery: () => {},
  onSearch: () => {},
  ...over,
});

test("the memory box reads nothing until it is asked, and cannot send an empty search", async () => {
  const [host] = await render(React.createElement(ScaledownMemoryView, memoryFeed()));
  assert.match(host.textContent ?? "", /Nothing is read until you ask\./);
  assert.equal(host.querySelector('ul[aria-label="ScaleDown memory results"]'), null);

  const submit = host.querySelector<HTMLButtonElement>('button[type="submit"]');
  assert.equal(submit?.disabled, true, "an empty box has nothing to search for");
  assert.equal(submit?.textContent, "Search");

  const [blank] = await render(React.createElement(ScaledownMemoryView, memoryFeed({ query: "   " })));
  assert.equal(blank.querySelector<HTMLButtonElement>('button[type="submit"]')?.disabled, true);
});

test("a search in flight says so, and cannot be sent twice", async () => {
  const [host] = await render(React.createElement(ScaledownMemoryView, memoryFeed({ busy: true })));
  const submit = host.querySelector<HTMLButtonElement>('button[type="submit"]');
  assert.equal(submit?.disabled, true);
  assert.equal(submit?.textContent, "Searching…");
});

test("memory hits print their title, path, score and the lines around the match", async () => {
  const [host] = await render(
    React.createElement(
      ScaledownMemoryView,
      memoryFeed({
        feed: {
          data: {
            query: "basis trade",
            results: [
              { path: "notes/basis.md", title: "Basis note", score: 0.5, snippet: "the spread widened" },
              { path: "notes/carry.md", title: "Carry note", score: 0.25, snippet: "" },
            ],
          },
          error: null,
        },
      }),
    ),
  );
  const list = host.querySelector('ul[aria-label="ScaleDown memory results"]');
  assert.equal(list?.querySelectorAll("li").length, 2, "a list a screen reader can count");
  const text = host.textContent ?? "";
  assert.match(text, /Basis note/);
  assert.match(text, /notes\/basis\.md/);
  assert.match(text, /50/, "the score prints as the share it is scored on");
  assert.match(text, /the spread widened/);
  assert.doesNotMatch(text, /Nothing in memory matched/);
});

test("a search that matched nothing is one sentence, not an empty list", async () => {
  const [host] = await render(
    React.createElement(
      ScaledownMemoryView,
      memoryFeed({ feed: { data: { query: "basis trade", results: [] }, error: null } }),
    ),
  );
  const text = host.textContent ?? "";
  assert.match(text, /Nothing in memory matched “basis trade”\./);
  assert.equal(host.querySelector('ul[aria-label="ScaleDown memory results"]'), null);
  assert.equal(text.match(/basis trade/g)?.length, 1, "the query is named once, not in every line");
  assert.doesNotMatch(text, /Nothing is read until you ask/, "a search that ran is not a search that has not");
});

test("a failed search is the backend's words, and Retry resends it", async () => {
  let searched = 0;
  const [host] = await render(
    React.createElement(
      ScaledownMemoryView,
      memoryFeed({ feed: { data: null, error: "The index is down." }, query: "basis trade", onSearch: () => (searched += 1) }),
    ),
  );
  const alert = host.querySelector('[role="alert"]');
  assert.ok(alert, "a failed search is announced, not whispered");
  assert.match(alert.textContent ?? "", /The index is down\./);
  assert.equal(host.querySelector("input")?.value, "basis trade", "the words stay in the box");

  const retry = [...host.querySelectorAll("button")].find((button) => button.textContent === "Retry");
  assert.ok(retry, "Retry resends the search that failed");
  await act(async () => {
    retry.click();
  });
  assert.equal(searched, 1);
});

/** Type into a controlled input the way a browser does: set the value through
    the native setter, then fire the event React listens for. Assigning
    `input.value` directly is swallowed by React's own value tracker, and the
    change never reaches the component. The event is jsdom's own, not Node's:
    an Event from the other realm is refused by `dispatchEvent`. */
async function type(input: HTMLInputElement, value: string): Promise<void> {
  const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value")?.set;
  await act(async () => {
    setter?.call(input, value);
    input.dispatchEvent(new window.Event("input", { bubbles: true }));
  });
}

test("typing a keyword and pressing Search asks the route and prints what it found", async () => {
  const urls: string[] = [];
  const [host] = await render(React.createElement(ScaledownMemory));
  const input = host.querySelector<HTMLInputElement>('input[type="search"]');
  assert.ok(input);

  await withGet(
    urls,
    () => ({
      query: "basis trade",
      results: [{ path: "notes/basis.md", title: "Basis note", score: 0.5, snippet: "the spread widened" }],
    }),
    async () => {
      await type(input, "  basis trade ");
      await act(async () => {
        host.querySelector("form")?.requestSubmit();
      });
    },
  );

  assert.deepEqual(urls, ["/api/scaledown/memory?q=basis%20trade&limit=10"], "the query is trimmed and encoded");
  const text = host.textContent ?? "";
  assert.match(text, /Basis note/, "what the route found is printed");
  assert.doesNotMatch(text, /Nothing is read until you ask/, "the box is no longer waiting for a search");
  assert.equal(host.querySelector('[role="alert"]'), null);
});

/* --------------------------------------------- P3: what the desk would do

   Three surfaces — the two briefs, one scenario priced under a shock, and the
   experiments the desk has scored — under the same rule as every half above: a
   figure the route did not send prints "—", a list it did not fill is one
   sentence rather than an empty table, and a failed read is the backend's own
   words.

   Two of the three are QUESTIONS. The scenario writes nothing and the run
   writes a score, so the last word of this half is the one that matters most:
   no card here draws a control that can place an order. */

/** Stand a fake `api.post` up for the length of one call, and put the real one
    back however the call ends. */
async function withPost<T>(
  posts: { url: string; body: unknown }[],
  reply: (url: string, body: unknown) => unknown,
  run: () => Promise<T>,
): Promise<T> {
  const stub = api as unknown as {
    post: (url: string, body?: unknown) => Promise<{ data: unknown }>;
  };
  const original = stub.post;
  stub.post = async (url: string, body?: unknown) => {
    posts.push({ url, body });
    return { data: reply(url, body) };
  };
  try {
    return await run();
  } finally {
    stub.post = original;
  }
}

/** The scenario card with nothing asked and nothing priced, so each test hands
    it exactly the one state it is about. */
const scenarioView = (over: Record<string, unknown> = {}) => ({
  shock: "",
  scenario: null,
  history: noFeed,
  error: null,
  busy: false,
  onShock: () => {},
  onRun: () => {},
  ...over,
});

/** One priced scenario: two positions the route priced, one it did not. */
const priced = (): ScaleDownScenario => ({
  at: "2026-01-01T10:00:00Z",
  shock_pct: -10,
  total_pnl: -1250.5,
  positions: [
    { symbol: "BTC", side: "long", notional: 20000, pnl: -2000 },
    { symbol: "ETH", side: "short", notional: 5000, pnl: 749.5 },
    { symbol: "SOL", side: "long", notional: null, pnl: null },
  ],
  assumptions: ["beta to BTC is 1", "funding held flat"],
});

test("a shock is a percentage in the span the route accepts, and nothing else", () => {
  assert.equal(SHOCK_MIN, -50);
  assert.equal(SHOCK_MAX, 50);
  assert.equal(shockPct("-50"), -50);
  assert.equal(shockPct(50), 50);
  assert.equal(shockPct(0), 0, "zero is a shock somebody might really ask for");
  assert.equal(shockPct("  -12.5 "), -12.5, "the box is trimmed before it is parsed");
  for (const no of ["", "   ", "abc", "1e9", -50.1, 50.1, Number.NaN, Number.POSITIVE_INFINITY, null, undefined]) {
    assert.equal(shockPct(no as never), null, `${String(no)} is not a shock in range`);
  }
});

test("a scenario is asked for with the shock, and answers with the book under it", async () => {
  const posts: { url: string; body: unknown }[] = [];
  const scenario = await withPost(
    posts,
    () => ({
      at: "2026-01-01T10:00:00Z",
      shock_pct: -0.1,
      total_pnl: -1250.5,
      positions: [
        { symbol: "BTC", side: "long", notional: 20000, pnl: -2000 },
        { symbol: "ETH", side: "short", notional: 5000, pnl: 749.5 },
        { symbol: "SOL", side: "long", notional: null, pnl: null },
      ],
      assumptions: ["beta to BTC is 1", { title: "funding held flat" }, null],
    }),
    () => runScenario(-10),
  );

  assert.deepEqual(posts, [{ url: "/api/scaledown/scenario", body: { shock_pct: -0.1 } }]);
  assert.equal(scenario.total_pnl, -1250.5);
  assert.equal(scenario.shock_pct, -10);
  assert.deepEqual(scenario.assumptions, ["beta to BTC is 1", "funding held flat"]);
  assert.equal(scenario.positions.length, 3);
  assert.equal(
    scenario.positions[2].notional,
    null,
    "a position the route did not price stays null, not zero",
  );
  assert.equal(scenario.positions[2].pnl, null);
});

test("a shock cannot be priced while blank, out of range, or already in flight", async () => {
  const [blank] = await render(React.createElement(ScaledownScenarioView, { ...scenarioView(), shock: "" }));
  assert.equal(blank.querySelector<HTMLButtonElement>('button[type="submit"]')?.disabled, true);
  assert.doesNotMatch(blank.textContent ?? "", /A shock is a percentage/, "an empty box is not a mistake");

  const [far] = await render(
    React.createElement(ScaledownScenarioView, { ...scenarioView(), shock: "80" }),
  );
  assert.equal(far.querySelector<HTMLButtonElement>('button[type="submit"]')?.disabled, true);
  assert.match(far.textContent ?? "", /A shock is a percentage/, "the box says what is wrong before the route does");

  const [busy] = await render(
    React.createElement(ScaledownScenarioView, { ...scenarioView(), shock: "-10", busy: true }),
  );
  const submit = busy.querySelector<HTMLButtonElement>('button[type="submit"]');
  assert.equal(submit?.disabled, true, "two presses are two projections and the reader pressed once");
  assert.equal(submit?.textContent, "Pricing…");
  assert.equal(busy.querySelector<HTMLInputElement>("input")?.disabled, true);
});

test("a priced scenario prints the total signed, the positions it moved, and what it assumed", async () => {
  const [host] = await render(
    React.createElement(ScaledownScenarioView, { ...scenarioView(), shock: "-10", scenario: priced() }),
  );
  const text = host.textContent ?? "";

  // The total is the figure a reader scans for: signed, and wearing the tone
  // that agrees with its sign.
  const total = [...host.querySelectorAll("dd")].find((dd) => /1[.,]250/.test(dd.textContent ?? ""));
  assert.ok(total, "the total P&L is printed");
  assert.match(total.textContent ?? "", /^-/, "the sign is part of the figure, not left to a colour");
  assert.match(total.className, /text-down/, "a fall wears the falling tone");

  const rows = [...host.querySelectorAll('ul[aria-label="Scenario positions"] li')];
  assert.equal(rows.length, 3, "a list a screen reader can count");
  assert.match(rows[0].textContent ?? "", /BTC/);
  assert.match(rows[0].textContent ?? "", /long/);
  assert.match(rows[0].textContent ?? "", /20[.,]000/, "the notional is printed beside the position");
  assert.match(rows[2].textContent ?? "", /—/, "a position the route did not price prints a dash");

  const assumptions = host.querySelector('ul[aria-label="Scenario assumptions"]');
  assert.equal(assumptions?.querySelectorAll("li").length, 2);
  assert.match(assumptions?.textContent ?? "", /beta to BTC is 1/);
  assert.match(text, /no order is placed/i, "the card says in as many words that it trades nothing");

  // The whole point of this half: nothing on this card can reach the order
  // path. Only the one press that prices it, and no table anywhere — a row
  // needing eight columns at 480px either scrolls sideways or clips.
  const buttons = [...host.querySelectorAll("button")].map((button) => button.textContent);
  assert.deepEqual(buttons, ["Price"]);
  assert.equal(host.querySelectorAll("table").length, 0);
});

test("an empty book and no stated assumptions are sentences, not empty lists", async () => {
  const [host] = await render(
    React.createElement(ScaledownScenarioView, {
      ...scenarioView(),
      shock: "5",
      scenario: { ...priced(), total_pnl: null, positions: [], assumptions: [] },
    }),
  );
  const text = host.textContent ?? "";
  assert.match(text, /No position was in the book to price\./);
  assert.match(text, /The route stated no assumptions\./);
  assert.equal(host.querySelector('ul[aria-label="Scenario positions"]'), null);
  assert.equal(host.querySelector('ul[aria-label="Scenario assumptions"]'), null);
  const total = [...host.querySelectorAll("dd")].find((dd) => dd.textContent === "—");
  assert.ok(total, "an unrecorded total is a dash, not $0.00");
});

test("a failed scenario keeps the shock and offers Retry", async () => {
  let priced = 0;
  const [host] = await render(
    React.createElement(ScaledownScenarioView, {
      ...scenarioView({ onRun: () => (priced += 1) }),
      shock: "-10",
      error: "The desk did not price the scenario.",
    }),
  );
  const alert = host.querySelector('[role="alert"]');
  assert.ok(alert, "a refusal is announced, not whispered");
  assert.match(alert.textContent ?? "", /did not price the scenario/);
  assert.equal(host.querySelector<HTMLInputElement>("input")?.value, "-10", "the shock stays in the box");

  const retry = [...host.querySelectorAll("button")].find((button) => button.textContent === "Retry");
  assert.ok(retry, "Retry re-prices the shock that failed");
  await act(async () => {
    retry.click();
  });
  assert.equal(priced, 1);
});

test("typing a shock and pressing Price asks the route and prints the projection", async () => {
  const posts: { url: string; body: unknown }[] = [];
  const [host] = await render(React.createElement(ScaledownScenario, { history: noFeed }));
  const input = host.querySelector<HTMLInputElement>('input[type="number"]');
  assert.ok(input);

  await withPost(
    posts,
    () => ({ at: "2026-01-01T10:00:00Z", shock_pct: -0.075, total_pnl: -410, positions: [], assumptions: [] }),
    async () => {
      await type(input, "-7.5");
      await act(async () => {
        host.querySelector("form")?.requestSubmit();
      });
    },
  );

  assert.deepEqual(posts, [{ url: "/api/scaledown/scenario", body: { shock_pct: -0.075 } }]);
  const text = host.textContent ?? "";
  assert.match(text, /410/, "the total the route priced is printed");
  assert.match(text, /No position was in the book to price\./);
  assert.equal(host.querySelector('[role="alert"]'), null);
});

/* ------------------------------------------------------------ the briefs */

test("each brief is read from its own route, and its evidence is read as lines", async () => {
  const urls: string[] = [];
  const portfolio = await withGet(
    urls,
    () => ({
      at: "2026-01-01T10:00:00Z",
      kind: "portfolio",
      summary: "Long two, flat one.",
      evidence: ["BTC 4h close", { title: "position 3" }, null],
    }),
    () => getScaleDownBrief("portfolio"),
  );
  const risk = await withGet(urls, () => ({ at: "", kind: "risk", summary: "", evidence: [] }), () =>
    getScaleDownBrief("risk"),
  );

  assert.deepEqual(urls, ["/api/scaledown/portfolio-brief", "/api/scaledown/risk-brief"]);
  assert.equal(portfolio.summary, "Long two, flat one.");
  assert.deepEqual(portfolio.evidence, ["BTC 4h close", "position 3"]);
  assert.equal(risk.summary, "", "a brief the route did not write stays empty, not undefined");
  assert.equal(risk.kind, "risk");
});

test("the two briefs are stacked cards that settle independently", async () => {
  const [host] = await render(
    React.createElement(
      ScaledownView,
      viewProps({
        portfolioBrief: {
          data: { at: "2026-01-01T10:00:00Z", kind: "portfolio", summary: "Long two, flat one.", evidence: ["BTC 4h close"] },
          error: null,
        },
        riskBrief: { data: null, error: "The risk brief is down." },
      }),
    ),
  );
  const headings = [...host.querySelectorAll("h2")].map((h) => h.textContent);
  assert.ok(headings.includes("Portfolio brief") && headings.includes("Risk brief"));

  const text = host.textContent ?? "";
  assert.match(text, /Long two, flat one\./, "a failed risk brief does not blank the portfolio brief");
  assert.match(text, /BTC 4h close/, "the evidence is printed with the brief");
  assert.match(text, /The risk brief is down\./);
  assert.doesNotMatch(text, /has not written this brief yet/, "a failed read cannot claim a brief is unwritten");

  const evidence = host.querySelector('ul[aria-label="Brief evidence"]');
  assert.equal(evidence?.querySelectorAll("li").length, 1);
});

test("a brief nobody has written is one sentence, not a card of blank paper", async () => {
  const [host] = await render(
    React.createElement(
      ScaledownView,
      viewProps({
        portfolioBrief: {
          data: { at: "", kind: "portfolio", summary: "   ", evidence: [] },
          error: null,
        },
      }),
    ),
  );
  assert.match(host.textContent ?? "", /has not written this brief yet/);
  assert.equal(host.querySelector('ul[aria-label="Brief evidence"]'), null);
});

/* ------------------------------------------------------- the experiments */

test("the experiments are asked for the page's own bound, and read defensively", async () => {
  const urls: string[] = [];
  const experiments = await withGet(
    urls,
    () => ({
      runs: [
        { at: "2026-01-02T10:00:00Z", variant: "sd-flash", model: "sd_classify", score: 0.62, cases: 40 },
        { at: "2026-01-01T10:00:00Z", variant: "sd-base", model: "sd_classify", score: 0.5, cases: 40 },
        "not a run",
      ],
      latest: { at: "2026-01-02T10:00:00Z", variant: "sd-flash", model: "sd_classify", score: 0.62, cases: 40 },
    }),
    () => getScaleDownExperiments(10),
  );
  assert.deepEqual(urls, ["/api/scaledown/experiments?limit=10"]);
  assert.equal(experiments.runs.length, 2, "an entry that is not a run is not printed as one");

  const capped: string[] = [];
  await withGet(capped, () => ({ runs: [], latest: null }), () => getScaleDownExperiments(9_999));
  assert.deepEqual(capped, ["/api/scaledown/experiments?limit=100"], "the ceiling is the page's bound");

  const newest = experimentRuns(experiments)[0];
  assert.equal(newest.variant, "sd-flash", "the runs read newest first");
  assert.deepEqual(
    experimentRuns({ runs: [], latest: { at: "2026-01-02T10:00:00Z", variant: "only", model: "", score: null, cases: null } }).map(
      (run) => run.variant,
    ),
    ["only"],
    "a payload carrying only a latest still shows that run",
  );
  assert.deepEqual(experimentRuns(null), []);
});

test("an experiment prints its variant, score and case count, and an empty sweep is a sentence", async () => {
  const [host] = await render(
    React.createElement(ScaledownExperimentsView, {
      experiments: {
        data: {
          runs: [
            { at: "2026-01-02T10:00:00Z", variant: "sd-flash", model: "sd_classify", score: 0.62, cases: 40 },
            { at: "2026-01-01T10:00:00Z", variant: "sd-base", model: "sd_classify", score: null, cases: null },
          ],
          latest: null,
        },
        error: null,
      },
      busy: false,
      error: null,
      onRun: () => {},
    }),
  );
  const list = host.querySelector('ul[aria-label="ScaleDown experiments"]');
  assert.equal(list?.querySelectorAll("li").length, 2);
  const text = list?.textContent ?? "";
  assert.match(text, /sd-flash/, "the variant is the question, so it leads");
  assert.match(text, /62/, "the score prints as the share it is scored on");
  assert.match(text, /40 cases/);
  assert.match(text, /—/, "a run that recorded neither figure prints a dash, not 0");

  const [empty] = await render(
    React.createElement(ScaledownExperimentsView, {
      experiments: { data: { runs: [], latest: null }, error: null },
      busy: false,
      error: null,
      onRun: () => {},
    }),
  );
  assert.match(empty.textContent ?? "", /No experiment has been run yet\./);
  assert.equal(empty.querySelector('ul[aria-label="ScaleDown experiments"]'), null);
});

test("an experiment in flight cannot be run twice, and a failed read is the backend's words", async () => {
  const [busy] = await render(
    React.createElement(ScaledownExperimentsView, {
      experiments: { data: { runs: [], latest: null }, error: null },
      busy: true,
      error: null,
      onRun: () => {},
    }),
  );
  const run = [...busy.querySelectorAll("button")].find((button) => /Scoring…|Run experiment/.test(button.textContent ?? ""));
  assert.equal(run?.disabled, true, "two presses are two runs and the reader pressed once");
  assert.equal(run?.textContent, "Scoring…");

  const [failed] = await render(
    React.createElement(ScaledownExperimentsView, {
      experiments: { data: null, error: "The experiments route is down." },
      busy: false,
      error: null,
      onRun: () => {},
    }),
  );
  assert.match(failed.textContent ?? "", /The experiments route is down\./);
  assert.doesNotMatch(failed.textContent ?? "", /No experiment has been run yet\./);
});

test("pressing Run experiment asks the route for one bounded run and re-reads the page", async () => {
  const posts: { url: string; body: unknown }[] = [];
  let reRead = 0;
  const [host] = await render(
    React.createElement(ScaledownExperiments, {
      experiments: { data: { runs: [], latest: null }, error: null },
      onRan: () => (reRead += 1),
    }),
  );
  const run = [...host.querySelectorAll("button")].find((button) => button.textContent === "Run experiment");
  assert.ok(run);

  await withPost(posts, () => ({}), async () => {
    await act(async () => {
      run.click();
    });
  });

  assert.deepEqual(posts, [{ url: "/api/scaledown/experiment", body: {} }], "the press names no variant");
  assert.equal(reRead, 1, "the new run is printed from the route's list, not from optimism");
});

test("the tab carries the three new sections, and none of them can place an order", async () => {
  const [host] = await render(React.createElement(ScaledownView, viewProps()));
  const headings = [...host.querySelectorAll("h2")].map((h) => h.textContent);
  for (const title of ["Portfolio brief", "Risk brief", "Scenario", "Experiments"]) {
    assert.ok(headings.includes(title), `the tab has a ${title} section`);
  }

  const trading = [...host.querySelectorAll("button")].filter((button) =>
    /buy|sell|order|execute|trade/i.test(button.textContent ?? ""),
  );
  assert.deepEqual(trading, [], "no control on this page can reach the order path");
  assert.equal(host.querySelectorAll("table").length, 0, "no table: at 480px a wide row cannot fold");
});

/* ---------------------------------------- what the desk kept, read back (P3)
|
|   The two P3 reads behind the forward-looking blocks: the briefs the analyst
|   kept and the scenario runs the simulator kept. Same rule as every block
|   above — a figure the row did not carry stays null and prints "—", a row
|   without a stamp is not a row, and neither history draws a control. */

test("the kept briefs are asked for one kind within the route's bound, and read defensively", async () => {
  const urls: string[] = [];
  const briefs = await withGet(
    urls,
    () => ({
      items: [
        {
          at: "2026-01-02T10:00:00Z",
          kind: "portfolio",
          summary: "Long two, flat one.",
          // The store keeps the facts as newline-joined text, not as a list.
          evidence: "BTC 4h close\nETH 1h close",
          model: "summarize",
        },
        {
          at: "2026-01-01T10:00:00Z",
          kind: "portfolio",
          summary: "facts only",
          evidence: ["a line", { title: "b line" }, null],
          model: "evidence",
        },
        // A stamp is what a row cannot be read without: `clock()` over a
        // missing one would print "—" where the record's whole order comes
        // from, so the row is dropped rather than printed as blanks.
        { at: "", kind: "portfolio", summary: "no stamp", evidence: [], model: "" },
        { kind: "portfolio", summary: "no at at all" },
        "not a row",
      ],
    }),
    () => getScaleDownBriefs("portfolio", 8),
  );

  assert.deepEqual(urls, ["/api/scaledown/briefs?limit=8&kind=portfolio"]);
  assert.equal(briefs.items.length, 2, "a row without a readable stamp is not a row");
  assert.deepEqual(briefs.items[0].evidence, ["BTC 4h close", "ETH 1h close"]);
  assert.deepEqual(briefs.items[1].evidence, ["a line", "b line"], "an object contributes the text it names");
  assert.equal(briefs.items[1].model, "evidence", "who wrote the brief is printed as the backend wrote it");
  assert.equal(briefs.items[1].summary, "facts only");

  const both: string[] = [];
  await withGet(both, () => ({ items: [] }), () => getScaleDownBriefs());
  assert.deepEqual(both, ["/api/scaledown/briefs?limit=20"], "no kind asks for both kinds");

  const capped: string[] = [];
  await withGet(capped, () => ({ items: [] }), () => getScaleDownBriefs("risk", 9_999));
  assert.deepEqual(capped, ["/api/scaledown/briefs?limit=50&kind=risk"], "the ceiling is the route's");

  const bare: string[] = [];
  const none = await withGet(bare, () => ({ items: null }), () => getScaleDownBriefs("risk", 8));
  assert.deepEqual(none, { items: [] }, "a payload with no list is an empty history, not a failure");
});

test("the kept scenarios keep their nulls: a figure nobody recorded is not a zero", async () => {
  const urls: string[] = [];
  const scenarios = await withGet(
    urls,
    () => ({
      items: [
        {
          at: "2026-01-02T10:00:00Z",
          shock_pct: -0.25,
          symbols: ["BTCUSDT", 7, ""],
          total_pnl: -1250.5,
          positions: [
            { symbol: "BTC", side: "long", notional: 20000, pnl: -2000 },
            { symbol: "SOL", side: "long", notional: null, pnl: null },
            "not a position",
          ],
          assumptions: ["a line", { title: "another" }],
        },
        {
          at: "2026-01-01T10:00:00Z",
          shock_pct: null,
          symbols: null,
          total_pnl: null,
          positions: "not a list",
          assumptions: null,
        },
        null,
        "not a run",
        { shock_pct: 0.1 },
      ],
    }),
    () => getScaleDownScenarios(8),
  );

  assert.deepEqual(urls, ["/api/scaledown/scenarios?limit=8"]);
  assert.equal(scenarios.items.length, 2, "an entry that is not a run is not printed as one");

  const kept = scenarios.items[0];
  assert.equal(kept.shock_pct, -0.25, "the store keeps the fraction; the panel scales it once when printing");
  assert.deepEqual(kept.symbols, ["BTCUSDT"], "a filter is the tickers it named, never a number");
  assert.equal(kept.total_pnl, -1250.5);
  assert.equal(kept.positions.length, 2);
  assert.equal(kept.positions[1].notional, null, "a position the route did not price stays null, not zero");
  assert.equal(kept.positions[1].pnl, null);
  assert.deepEqual(kept.assumptions, ["a line", "another"]);

  const bare = scenarios.items[1];
  assert.equal(bare.total_pnl, null, "a total nobody recorded is null, never 0");
  assert.equal(bare.shock_pct, null);
  assert.equal(bare.symbols, null, "no filter is null, not an empty list");
  assert.deepEqual(bare.positions, [], "a list the row did not carry is empty rather than invented");
  assert.deepEqual(bare.assumptions, []);

  const capped: string[] = [];
  await withGet(capped, () => ({ items: [] }), () => getScaleDownScenarios(9_999));
  assert.deepEqual(capped, ["/api/scaledown/scenarios?limit=50"], "the ceiling is the route's");
});

test("the history leaves out the one row the block already headlines", () => {
  const rows = [
    { at: "2026-01-03T10:00:00Z", summary: "newest" },
    { at: "2026-01-02T10:00:00Z", summary: "middle" },
    { at: "2026-01-01T10:00:00Z", summary: "oldest" },
  ];
  assert.deepEqual(
    historyBehind(rows, { at: "2026-01-02T10:00:00Z" }).map((row) => row.summary),
    ["newest", "oldest"],
    "exactly one row leaves, and it is the headlined one",
  );
  assert.deepEqual(
    historyBehind(rows, null).map((row) => row.summary),
    ["newest", "middle", "oldest"],
    "no headline removes nothing",
  );
  assert.deepEqual(
    historyBehind(rows, { at: null }).map((row) => row.summary),
    ["newest", "middle", "oldest"],
    "a headline with no readable stamp cannot be matched, so nothing is hidden",
  );
  assert.deepEqual(historyBehind(null, { at: "2026-01-02T10:00:00Z" }), []);
});

test("a kept brief prints under its block, and a store holding only that brief is quiet", async () => {
  const headlined = {
    at: "2026-01-02T10:00:00Z",
    kind: "portfolio",
    summary: "Long two, flat one.",
    evidence: [],
  };
  const kept = {
    data: {
      items: [
        { at: "2026-01-02T10:00:00Z", kind: "portfolio", summary: "Long two, flat one.", evidence: [], model: "summarize" },
        { at: "2026-01-01T10:00:00Z", kind: "portfolio", summary: "Facts only.", evidence: [], model: "evidence" },
      ],
    },
    error: null,
  };

  const [host] = await render(
    React.createElement(
      ScaledownView,
      viewProps({ portfolioBrief: { data: headlined, error: null }, portfolioBriefs: kept }),
    ),
  );
  const list = host.querySelector('ul[aria-label="Kept briefs"]');
  assert.equal(list?.querySelectorAll("li").length, 1, "the brief the block prints whole is not printed again");
  assert.match(list?.textContent ?? "", /Facts only\./);
  assert.doesNotMatch(list?.textContent ?? "", /Long two/, "the headlined brief is not repeated as history");
  assert.match(list?.textContent ?? "", /evidence/, "who wrote the kept brief is printed");
  assert.equal(list?.querySelectorAll("button, input, select, form").length, 0, "history is read-only");

  const [quiet] = await render(
    React.createElement(
      ScaledownView,
      viewProps({
        portfolioBrief: { data: headlined, error: null },
        portfolioBriefs: { data: { items: [kept.data.items[0]] }, error: null },
      }),
    ),
  );
  assert.equal(
    quiet.querySelector('ul[aria-label="Kept briefs"]'),
    null,
    "one brief is not a history yet, so nothing is drawn under it",
  );
});

test("a kept scenario prints its shock, total and position count, and never a control", async () => {
  const [host] = await render(
    React.createElement(ScaledownScenarioView, {
      ...scenarioView(),
      history: {
        data: {
          items: [
            {
              at: "2026-01-02T10:00:00Z",
              shock_pct: -0.25,
              symbols: ["BTCUSDT"],
              total_pnl: -1250.5,
              positions: [{ symbol: "BTC", side: "long", notional: 20000, pnl: -2000 }],
              assumptions: [],
            },
            {
              at: "2026-01-01T10:00:00Z",
              shock_pct: 0.1,
              symbols: null,
              total_pnl: null,
              positions: [],
              assumptions: [],
            },
          ],
        },
        error: null,
      },
    }),
  );

  const list = host.querySelector('ul[aria-label="Kept scenarios"]');
  assert.equal(list?.querySelectorAll("li").length, 2);
  const text = list?.textContent ?? "";
  assert.match(text, /25%/, "the stored fraction prints as the percentage it was asked for");
  assert.match(text, /1[.,]250/, "the total the run came to is printed");
  assert.match(text, /1 position/, "the count is the positions the run priced");
  assert.match(text, /—/, "a total nobody recorded is a dash, not 0");
  assert.match(text, /BTCUSDT/, "the filter the run was asked with is printed");
  assert.equal(list?.querySelectorAll("button, input, select, form").length, 0, "no row can place an order");

  const [none] = await render(
    React.createElement(ScaledownScenarioView, { ...scenarioView(), history: { data: { items: [] }, error: null } }),
  );
  assert.equal(none.querySelector('ul[aria-label="Kept scenarios"]'), null, "an empty store draws nothing");
});

test("a failed history read is the backend's words, and cannot read as an empty store", async () => {
  const [host] = await render(
    React.createElement(
      ScaledownView,
      viewProps({ portfolioBriefs: { data: null, error: "The briefs route is down." } }),
    ),
  );
  const alerts = [...host.querySelectorAll('[role="alert"]')].map((alert) => alert.textContent);
  assert.ok(alerts.includes("The briefs route is down."), "the failure is announced where the history would be");
  assert.equal(host.querySelector('ul[aria-label="Kept briefs"]'), null);
});

/* ------------------------------------------- the desk's per-bot feed health
|
|   The Trading page's strip, mounted here because the runner's own snapshot is
|   the one place a dead feed would otherwise look active: every field is
|   printed as the runner wrote it, and a field it has not written is a dash. */

test("a bot's feed reads as the runner wrote it, and an unwritten field is a dash", async () => {
  const alive = new Date(Date.now() + 60_000).toISOString();
  const expired = new Date(Date.now() - 60_000).toISOString();
  const [host, release] = await render(
    React.createElement(FeedHealthStrip, {
      bots: [
        {
          bot: "orderflow",
          running: true,
          symbol: "BTCUSDT",
          timeframe: "4h",
          feed_stale: false,
          never_delivered: false,
          quote_alive_until: alive,
          missed_bars: 0,
          last_evaluation: { bar: "2026-01-02T10:00:00Z", reason: "signal_long" },
        },
        {
          bot: "scalp",
          running: true,
          symbol: "ETHUSDT",
          timeframe: "1h",
          feed_stale: true,
          never_delivered: false,
          quote_alive_until: expired,
          missed_bars: 3,
          last_evaluation: null,
        },
        { bot: "cold-boot", running: false },
      ],
    }),
  );

  try {
    const list = host.querySelector('ul[aria-label="Per-bot feed health"]');
    const rows = [...(list?.querySelectorAll("li") ?? [])].map((row) => row.textContent ?? "");
    assert.equal(rows.length, 3);

    assert.match(rows[0], /fresh/, "a measured fresh feed says fresh");
    assert.match(rows[0], /until/, "a live quote prints the deadline the runner wrote");
    assert.match(rows[0], /signal_long/, "the last evaluation's reason is printed");
    assert.doesNotMatch(rows[0], /missed/, "a feed that missed no bar says nothing about missing one");

    assert.match(rows[1], /stale/);
    assert.match(rows[1], /expired/, "a quote whose deadline has passed says so");
    assert.match(rows[1], /3 bars/);
    assert.match(rows[1], /—/, "a strategy that recorded no evaluation prints a dash");

    assert.match(rows[2], /—/, "a bot the runner has not snapshotted prints dashes, never a healthy zero");
    assert.doesNotMatch(rows[2], /fresh|stale/, "an unwritten feed is not claimed either way");
    assert.equal(list?.querySelectorAll("button, input, select").length, 0, "the strip is read-only");
  } finally {
    // The strip reads a ticking clock: it is unmounted the moment the
    // assertions are done, or its interval would keep the process alive.
    release();
  }
});

test("the feed strip draws nothing when the desk has written no bot state", async () => {
  const [host, release] = await render(React.createElement(FeedHealthStrip, { bots: [] }));
  try {
    assert.equal(host.querySelector('ul[aria-label="Per-bot feed health"]'), null);
    assert.equal(host.textContent, "", "an empty roster is not claimed as an empty desk");
  } finally {
    release();
  }
});

/* ------------------------------------------ cost beside quality, per model
|
|   The one read that joins the call log to the eval rows. Its whole contract is
|   the difference between "not measured" and "measured zero": a model the log
|   never saw has no calls and no spend, one nobody scored has no score, and all
|   of them are null upstream — while a score of 0 and a spend of $0.00 are
|   figures the report really took, and print as such. */

/** One row as GET /api/scaledown/quality sends it, with the field under test
    replaced: `scaledown.metrics.quality_by_model` writes every one of them. */
function modelRow(over: Record<string, unknown> = {}) {
  return {
    model: "classify",
    calls: 3,
    errors: 1,
    cache_hits: 1,
    tokens: 50,
    estimated_usd: 0.001,
    latency_ms: { p50: 30, p95: 50 },
    quality: { score: 0.75, cases: 2, schema_ok: 2, exact_ok: 1 },
    experiments: null,
    ...over,
  };
}

test("a model the call log never saw has no cost, and a measured zero stays zero", async () => {
  const urls: string[] = [];
  const quality = await withGet(
    urls,
    () => ({
      models: [
        modelRow(),
        modelRow({
          model: "summarize",
          calls: null,
          errors: null,
          cache_hits: null,
          tokens: null,
          estimated_usd: null,
          latency_ms: { p50: null, p95: null },
          quality: { score: 0, cases: 1, schema_ok: 0, exact_ok: 0 },
          experiments: { runs: 1, score: 0.75 },
        }),
      ],
    }),
    () => getScaleDownQuality(),
  );

  assert.deepEqual(urls, ["/api/scaledown/quality"], "the route takes no parameters to build");
  const [measured, scored] = quality.models;
  assert.equal(measured.calls, 3);
  assert.equal(measured.estimated_usd, 0.001);
  assert.deepEqual(measured.latency_ms, { p50: 30, p95: 50 });
  assert.deepEqual(measured.quality, { score: 0.75, cases: 2, schema_ok: 2, exact_ok: 1 });
  assert.equal(measured.experiments, null, "nobody experimented on it — that is not a score of 0");

  assert.equal(scored.calls, null, "scored but never called is not 0 calls");
  assert.equal(scored.estimated_usd, null, "and it is not free");
  assert.equal(scored.latency_ms.p50, null, "no calls is not 0 ms");
  assert.equal(scored.quality?.score, 0, "a measured 0 IS a score");
  assert.equal(scored.experiments?.score, 0.75);
});

test("a figure the quality route did not send is null, never zero", async () => {
  const quality = await withGet(
    [],
    () => ({
      models: [
        modelRow({
          calls: "3",
          estimated_usd: null,
          latency_ms: { p50: Number.NaN },
          quality: {},
          experiments: undefined,
        }),
      ],
    }),
    () => getScaleDownQuality(),
  );

  const row = quality.models[0];
  assert.equal(row.calls, null, "a string is not a call count");
  assert.equal(row.estimated_usd, null);
  assert.equal(row.latency_ms.p50, null);
  assert.equal(row.quality?.score, null, "a score block with no score in it is not a score of 0");
  assert.equal(row.experiments, null);
});

test("an empty quality report is an empty list, and a row that is not one is dropped", async () => {
  assert.deepEqual(
    await withGet([], () => ({ models: [] }), () => getScaleDownQuality()),
    { models: [] },
  );
  assert.deepEqual(
    await withGet([], () => ({}), () => getScaleDownQuality()),
    { models: [] },
    "no report yet is nothing measured, not a failure",
  );
  assert.deepEqual(
    await withGet([], () => ({ models: [null, 7, "x", []] }), () => getScaleDownQuality()),
    { models: [] },
    "a row that is not an object is not a model",
  );
});

test("the quality block prints each model's cost, p50 and both scores", async () => {
  const quality: ScaleDownQuality = {
    models: [
      {
        model: "classify",
        calls: 3,
        errors: 1,
        cache_hits: 1,
        tokens: 50,
        estimated_usd: 0.001,
        latency_ms: { p50: 30, p95: 50 },
        quality: { score: 0.75, cases: 2, schema_ok: 2, exact_ok: 1 },
        experiments: null,
      },
      {
        model: "summarize",
        calls: null,
        errors: null,
        cache_hits: null,
        tokens: null,
        estimated_usd: null,
        latency_ms: { p50: null, p95: null },
        quality: null,
        experiments: { runs: 1, score: 0.75 },
      },
      {
        model: "extract",
        calls: 1,
        errors: 0,
        cache_hits: 0,
        tokens: 5,
        estimated_usd: 0,
        latency_ms: { p50: 2, p95: 2 },
        quality: { score: 0, cases: 1, schema_ok: 0, exact_ok: 0 },
        experiments: { runs: 2, score: 0 },
      },
    ],
  };
  const [host] = await render(
    React.createElement(
      ScaledownView,
      // The failed metrics read is exactly the case this block must survive:
      // its route joins the two stores itself rather than riding on /metrics.
      viewProps({ quality: { data: quality, error: null }, metricsError: "Metrics are down." }),
    ),
  );

  const list = host.querySelector('ul[aria-label="ScaleDown quality vs cost"]');
  assert.ok(list, "the block answers while the metrics read does not");
  const rows = [...list.querySelectorAll("li")].map((row) => row.textContent ?? "");
  assert.equal(rows.length, 3);

  assert.match(rows[0], /classify/);
  assert.match(rows[0], /3 calls/);
  assert.match(rows[0], /0[.,]001/, "the spend is printed as the report measured it");
  assert.match(rows[0], /30 ms/);
  assert.match(rows[0], /75\s?%/, "the eval score is the share of the cases it is");
  assert.match(rows[0], /experiment —/, "a model nobody experimented on says so with a dash");

  assert.match(rows[1], /summarize/);
  assert.doesNotMatch(rows[1], /0 calls/, "never called is a dash, not 0 calls");
  assert.match(rows[1], /eval —/, "never scored is a dash, not a score of nothing");
  assert.match(rows[1], /experiment 75\s?%/);

  assert.match(rows[2], /0\s?%/, "a measured score of zero prints as 0%, not a dash");
  assert.match(rows[2], /0[.,]00/, "and a measured spend of zero prints as money");
  assert.equal(
    list.querySelectorAll("table, button, input, select").length,
    0,
    "a compact stacked list, read-only and with no wide table",
  );
});

test("no model measured yet is a quiet sentence, not an empty list", async () => {
  const [host] = await render(
    React.createElement(
      ScaledownView,
      viewProps({ quality: { data: { models: [] }, error: null } }),
    ),
  );
  assert.match(host.textContent ?? "", /No model has been called or scored yet\./);
  assert.equal(host.querySelector('ul[aria-label="ScaleDown quality vs cost"]'), null);
  assert.equal(host.querySelector('[role="alert"]'), null, "nothing measured is not a failure");
});

test("a failed quality read is announced, and cannot read as no models", async () => {
  const [host] = await render(
    React.createElement(
      ScaledownView,
      viewProps({ quality: { data: null, error: "The quality report is down." } }),
    ),
  );
  const alerts = [...host.querySelectorAll('[role="alert"]')].map((alert) => alert.textContent);
  assert.ok(alerts.includes("The quality report is down."), "the failure is announced in the block");
  assert.doesNotMatch(
    host.textContent ?? "",
    /No model has been called or scored yet/,
    "a read that failed cannot claim nothing was measured",
  );
  assert.equal(host.querySelector('ul[aria-label="ScaleDown quality vs cost"]'), null);
});

