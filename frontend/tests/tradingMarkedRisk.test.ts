/* The cross-book marked-risk strip, against the payload
   `GET /api/overview/marked-risk` actually sends (backend/trading/desk/
   marked_risk.py + the router's `currency`).

   One rule decides every assertion here: a figure the route did not measure is
   never drawn as a measured one. The route nulls `gross` and `net` whenever it
   found a hole — a book it could not read, a position without a mark, a
   reservation it could not parse — and the strip must print "—" there, never
   "$0", and must show its warning rather than a calm green band. The available
   case is pinned just as hard from the other side: a measured zero still prints
   as zero, because "measured flat" and "unmeasured" are different facts.

   The strip is read-only, so the last test pins the absence of every control
   that could place, size or close an order — the only button it may ever draw
   is the Retry a failed read leaves. */

import assert from "node:assert/strict";
import { test } from "node:test";
import { JSDOM } from "jsdom";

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
// Imported after the globals: `money` resolves the reader's locale once, at
// module load, and a locale resolved without a navigator is not en-US.
const { MarkedRiskView } = await import("../src/components/MarkedRiskStrip.tsx");
const { MarkedRiskStrip } = await import("../src/components/MarkedRiskStrip.tsx");
const { api } = await import("../src/api/client.ts");
type MarkedRisk = import("../src/components/MarkedRiskStrip.tsx").MarkedRisk;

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

/** The three books observed, one coin held long in `main` and short in
    `crypto`, one long-only in `main`, and two reservations in flight — the
    payload `test_gross_is_marked_exposure_never_netted_and_pending_stays_beside_it`
    pins on the backend. */
const measured: MarkedRisk = {
  asof: "2026-12-13T18:00:00+00:00",
  issues: [],
  observed_by_symbol: {
    "BTC-USD-PERP.HYPERLIQUID": { gross: 400, net: 0, books: ["crypto", "main"] },
    "ETH-USD-PERP.HYPERLIQUID": { gross: 50, net: 50, books: ["main"] },
  },
  gross: 450,
  net: 50,
  pending_notional: 25,
  books: { main: "observed", crypto: "observed", tradflow: "observed" },
  pending: [
    { book: "crypto", instrument: "BTC-USD-PERP.HYPERLIQUID", notional: 10 },
    { book: "main", instrument: "BTC-USD-PERP.HYPERLIQUID", notional: 15 },
  ],
  available: true,
  currency: "USD",
};

/** A book that could not be read and a position no mark could price: the
    route's totals are null and every hole is named in `issues`. */
const incomplete: MarkedRisk = {
  asof: "2026-12-13T18:00:00+00:00",
  issues: [
    "book_set_incomplete",
    "pending_unavailable",
    "tradflow:SOL-USD-PERP.HYPERLIQUID:mark_missing",
    "tradflow:book_unavailable",
  ],
  observed_by_symbol: { "BTC-USD-PERP.HYPERLIQUID": { gross: 200, net: 200, books: ["main"] } },
  gross: null,
  net: null,
  pending_notional: null,
  books: { main: "observed", crypto: "observed", tradflow: "unavailable" },
  pending: null,
  available: false,
  currency: "USD",
};

const idle = { loading: false, error: null, onRetry: () => {} };

/** The four figures in the order the strip draws them, so an assertion can
    name a cell rather than count dashes. */
function figures(host: HTMLElement): Record<string, { value: string; tone: string }> {
  const out: Record<string, { value: string; tone: string }> = {};
  for (const cell of host.querySelectorAll("dl > div")) {
    const term = cell.querySelector("dt")?.textContent ?? "";
    const dd = cell.querySelector("dd");
    out[term] = { value: dd?.textContent ?? "", tone: dd?.firstElementChild?.className ?? "" };
  }
  return out;
}

test("an available reading prints gross, signed net and pending in the payload's unit", async () => {
  const [host] = await render(
    React.createElement(MarkedRiskView, { ...idle, risk: measured }),
  );
  const text = host.textContent ?? "";

  assert.match(text, /\$450/, "gross marked exposure, both sides kept");
  assert.match(text, /\+\$50/, "net is signed, because its sign is the desk's direction");
  assert.match(text, /\$25/, "pending notional sits beside the exposure");
  assert.match(text, /never summed into net worth/i, "D13 is said on the strip, not implied");

  const cells = figures(host);
  assert.deepEqual(Object.keys(cells), ["Gross marked", "Signed net", "Pending notional", "Missing marks"]);
  for (const [label, cell] of Object.entries(cells)) {
    assert.doesNotMatch(cell.value, /—/, `${label} was measured, so it is not a dash`);
  }
  assert.equal(cells["Missing marks"].value, "none", "no hole is claimed as a green zero");
  assert.doesNotMatch(cells["Missing marks"].tone, /text-warn/);

  assert.equal(host.querySelector('[role="alert"]'), null, "a complete read is not a failure");
  assert.equal(host.querySelector('[role="status"]'), null, "and it is not still waiting");
  assert.equal(host.querySelectorAll("button").length, 0, "a reading offers nothing to press");
  assert.doesNotMatch(text, /incomplete/i, "a whole book set raises no warning");
});

test("an incomplete book set prints dashes where the totals would be — never zeros", async () => {
  const [host] = await render(
    React.createElement(MarkedRiskView, { ...idle, risk: incomplete }),
  );
  const text = host.textContent ?? "";
  const cells = figures(host);

  assert.equal(cells["Gross marked"].value, "—", "an unmeasured gross is not $0");
  assert.equal(cells["Signed net"].value, "—", "an unmeasured net is not $0");
  assert.equal(cells["Pending notional"].value, "—", "an unreadable reservation is not $0");
  assert.doesNotMatch(text, /\$0(?![\d.,])/, "no zero is printed anywhere in the strip");

  // The missing-mark count is a fact the route named, so it is shown — with the
  // "+" that says an unread book may hold more, and in the warning tone.
  assert.equal(cells["Missing marks"].value, "1+");
  assert.match(cells["Missing marks"].tone, /text-warn/);

  assert.match(text, /incomplete/i, "the warning is explicit, never a silent green band");
  assert.match(text, /2 of 3 books observed/);
  assert.match(text, /1 position without a mark/);
  assert.match(text, /never a zero/i, "the strip says why a dash is not a zero");

  const badges = [...host.querySelectorAll("ul[aria-label='Marked risk issues'] li")].map(
    (li) => li.textContent,
  );
  assert.deepEqual(
    badges,
    ["book set incomplete", "pending unavailable", "mark missing", "book unreadable"],
    "every issue the route reported is named, in the order it reported them",
  );
  assert.match(
    host.querySelector("ul[aria-label='Marked risk issues'] li")?.getAttribute("title") ?? "",
    /book_set_incomplete/,
    "the badge's title keeps the route's own code",
  );
  assert.equal(host.querySelectorAll("button").length, 0, "an incomplete reading still offers nothing to press");
});

test("a book set that was never read counts nothing, and says so rather than claiming none", async () => {
  const unread: MarkedRisk = {
    ...incomplete,
    issues: ["book_set_incomplete", "main:book_unavailable", "pending_unavailable"],
    observed_by_symbol: {},
    books: { main: "unavailable" },
  };
  const [host] = await render(React.createElement(MarkedRiskView, { ...idle, risk: unread }));
  const cells = figures(host);

  assert.equal(cells["Missing marks"].value, "—", "an unread book may hold unmarked positions");
  assert.doesNotMatch(cells["Missing marks"].value, /none/);
  assert.match(host.textContent ?? "", /0 of 1 books observed/);
});

test("a measured zero is printed as zero, which is not the same fact as missing", async () => {
  const flat: MarkedRisk = {
    ...measured,
    observed_by_symbol: {},
    gross: 0,
    net: 0,
    pending_notional: 0,
    pending: [],
  };
  const [host] = await render(React.createElement(MarkedRiskView, { ...idle, risk: flat }));
  const cells = figures(host);

  assert.equal(cells["Gross marked"].value, "$0", "a book set observed with nothing open is flat");
  assert.equal(cells["Signed net"].value, "+$0");
  assert.equal(cells["Pending notional"].value, "$0");
  assert.equal(cells["Missing marks"].value, "none");
});

test("a short net keeps its sign, so direction is never lost", async () => {
  const short: MarkedRisk = { ...measured, gross: 450, net: -50 };
  const [host] = await render(React.createElement(MarkedRiskView, { ...idle, risk: short }));
  assert.equal(figures(host)["Signed net"].value, "−$50");
});

test("a payload with no usable total prints dashes, never NaN", async () => {
  // Defensive on purpose: a key the route stopped sending, or a total that
  // arrived as NaN, is not a measurement — and "$NaN" would be a figure the
  // strip invented.
  const broken = {
    ...measured,
    gross: undefined,
    net: Number.NaN,
    pending_notional: undefined,
  } as unknown as MarkedRisk;
  const [host] = await render(React.createElement(MarkedRiskView, { ...idle, risk: broken }));
  const cells = figures(host);

  assert.equal(cells["Gross marked"].value, "—");
  assert.equal(cells["Signed net"].value, "—");
  assert.equal(cells["Pending notional"].value, "—");
  assert.doesNotMatch(host.textContent ?? "", /NaN/);
});

test("a read in flight is a status, and claims no figure yet", async () => {
  const [host] = await render(
    React.createElement(MarkedRiskView, { ...idle, loading: true, risk: null }),
  );
  const status = host.querySelector('[role="status"]');
  assert.ok(status, "the wait is announced");
  assert.match(status.textContent ?? "", /Reading marked risk/);
  assert.equal(host.querySelectorAll("dd").length, 0, "no figure is guessed while loading");
  assert.equal(host.querySelector('[role="alert"]'), null, "a wait is not a failure");
  assert.equal(host.querySelectorAll("button").length, 0, "nothing is offered before the read answers");
});

test("a failed read is announced and offers Retry, which re-reads", async () => {
  let retried = 0;
  const [host] = await render(
    React.createElement(MarkedRiskView, {
      ...idle,
      risk: null,
      error: "The backend did not answer. Is it running on :8000?",
      onRetry: () => (retried += 1),
    }),
  );

  const alert = host.querySelector('[role="alert"]');
  assert.ok(alert, "a failure is announced where it failed");
  assert.match(alert.textContent ?? "", /did not answer/);

  const buttons = [...host.querySelectorAll("button")];
  assert.equal(buttons.length, 1, "the one press a failed read leaves");
  assert.equal(buttons[0].textContent, "Retry");
  assert.equal(buttons[0].getAttribute("aria-label"), "Retry the marked risk read");

  await act(async () => {
    buttons[0].click();
  });
  assert.equal(retried, 1, "Retry re-reads rather than only saying it will");
});

test("no reading at all is a quiet sentence, not an empty band", async () => {
  const [host] = await render(
    React.createElement(MarkedRiskView, { ...idle, risk: null }),
  );
  const text = host.textContent ?? "";
  assert.match(text, /No marked-risk reading/);
  assert.equal(host.querySelectorAll("dd").length, 0, "nothing is drawn that was not measured");
  assert.equal(host.querySelector('[role="alert"]'), null);
  assert.equal(host.querySelectorAll("button").length, 0);
});

test("every state is read-only: no order, size or close control exists", async () => {
  const states = [
    React.createElement(MarkedRiskView, { ...idle, loading: true, risk: null }),
    React.createElement(MarkedRiskView, { ...idle, risk: measured }),
    React.createElement(MarkedRiskView, { ...idle, risk: incomplete }),
    React.createElement(MarkedRiskView, { ...idle, risk: null }),
  ];
  for (const state of states) {
    const [host, cleanup] = await render(state);
    assert.equal(host.querySelectorAll("form, input, select, textarea").length, 0);
    assert.equal(host.querySelectorAll("button").length, 0);
    cleanup();
  }
});

test("the strip reads the marked-risk route once and draws what it answered", async () => {
  // The wrapper is the only place the route's URL is written down, and a typo
  // there would leave the page drawing an error over a healthy backend.
  const asked: string[] = [];
  const original = api.get;
  api.get = (async (url: string) => {
    asked.push(url);
    return { data: measured };
  }) as typeof api.get;
  try {
    const [host] = await render(React.createElement(MarkedRiskStrip));
    assert.deepEqual(asked, ["/api/overview/marked-risk"]);
    assert.match(host.textContent ?? "", /\$450/);
    assert.equal(host.querySelectorAll("button").length, 0);
  } finally {
    api.get = original;
  }
});
