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
  latestEvalRun,
  latestNotes,
  newestFirst,
  scoreFraction,
  type ScaleDownBudget,
  type ScaleDownEval,
  type ScaleDownEvalRun,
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
const { ScaledownAskView, ScaledownView } = await import("../src/components/ScaledownPanel.tsx");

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

test("an evidence line is text the route sent, and nothing is invented for the rest", () => {
  assert.deepEqual(
    evidenceLines(["BTC 4h close", "   ", { title: "note 3" }, { text: "note 4", title: "unused" }, 7, null]),
    ["BTC 4h close", "note 3", "note 4"],
  );
  assert.deepEqual(evidenceLines(undefined), []);
  assert.deepEqual(evidenceLines("not a list"), []);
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
