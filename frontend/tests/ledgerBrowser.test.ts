/* Research ledger browser tests — every mapped verdict state, budget strip,
   and verified run_id equity curve drill-down. */

import assert from "node:assert/strict";
import { test } from "node:test";
import type { InternalAxiosRequestConfig } from "axios";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", {
  url: "http://localhost/",
  pretendToBeVisual: true,
});
for (const key of [
  "window",
  "document",
  "navigator",
  "HTMLElement",
  "HTMLCanvasElement",
  "CustomEvent",
  "MutationObserver",
  "getComputedStyle",
  "location",
  "requestAnimationFrame",
  "cancelAnimationFrame",
  "matchMedia",
  "fetch",
  "Element",
  "Node",
  "crypto",
]) {
  const v = (dom.window as unknown as Record<string, unknown>)[key];
  if (v === undefined) continue;
  Object.defineProperty(globalThis, key, {
    value: v,
    configurable: true,
    writable: true,
  });
}
class ResizeObserverStub {
  observe() {}
  unobserve() {}
  disconnect() {}
}
(globalThis as Record<string, unknown>).ResizeObserver = ResizeObserverStub;
(dom.window.HTMLCanvasElement.prototype as unknown as Record<string, unknown>).getContext = () => null;

const React = await import("react");
const { createRoot } = await import("react-dom/client");
const { act } = React;
const { api } = await import("../src/api/client.ts");
const {
  budgetPresentation,
  curveCellState,
  curvePanelState,
  verdictPill,
} = await import("../src/components/ledgerBrowserState.ts");
const { default: LedgerBrowser } = await import("../src/components/LedgerBrowser.tsx");

(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;

test("verdictPill maps every verdict state and never gives void or untestable a green badge", () => {
  const validated = verdictPill("validated");
  assert.equal(validated.tone, "gain");
  assert.match(validated.cls, /text-up/);

  const rejected = verdictPill("rejected");
  assert.equal(rejected.tone, "loss");
  assert.match(rejected.cls, /text-down/);

  const untestable = verdictPill("untestable");
  assert.equal(untestable.tone, "muted");
  assert.doesNotMatch(untestable.cls, /text-up|text-gain/);

  const voided = verdictPill("void", "validated");
  assert.equal(voided.tone, "muted");
  assert.doesNotMatch(voided.cls, /text-up|text-gain/);
  assert.match(voided.cls, /line-through/);
  assert.equal(voided.note, "was validated");

  const voidPlain = verdictPill("void", "void");
  assert.equal(voidPlain.note, null);

  const err = verdictPill("error");
  assert.equal(err.tone, "muted");
  assert.match(err.cls, /italic/);

  const unknown = verdictPill("pending");
  assert.equal(unknown.tone, "muted");
  assert.equal(unknown.text, "pending");
});

test("budgetPresentation formats declared, undeclared, and over-budget families", () => {
  assert.deepEqual(budgetPresentation({ family: "F1-trend", declared: 40, spent: 3 }), {
    family: "F1-trend",
    text: "3/40",
    overBudget: false,
  });
  assert.deepEqual(budgetPresentation({ family: "L-carry", declared: 20, spent: 21 }), {
    family: "L-carry",
    text: "21/20",
    overBudget: true,
  });
  assert.deepEqual(budgetPresentation({ family: "custom", declared: null, spent: 2 }), {
    family: "custom",
    text: "2/—",
    overBudget: false,
  });
});

test("curveCellState and curvePanelState map unrecorded, matched, unmatched, curveless, loading, and error states", () => {
  assert.deepEqual(curveCellState({ run_id: null }, false), {
    kind: "unrecorded",
    label: "no curve recorded",
  });
  assert.deepEqual(curveCellState({ run_id: 9 }, false), {
    kind: "linked",
    runId: 9,
    label: "Run #9",
  });
  assert.deepEqual(curveCellState({ run_id: 9 }, true), {
    kind: "linked",
    runId: 9,
    label: "Hide #9",
  });

  assert.equal(curvePanelState({ loading: true }).kind, "loading");
  assert.deepEqual(curvePanelState({ loading: false, error: "Network error" }), {
    kind: "error",
    message: "Network error",
  });
  assert.deepEqual(
    curvePanelState({
      loading: false,
      data: {
        row_id: 2,
        run_id: 404,
        status: "unmatched_run",
        equity_curve: null,
        note: "no curve recorded — backtest run #404 not found",
      },
    }),
    {
      kind: "unmatched_run",
      message: "no curve recorded — backtest run #404 not found",
    },
  );
  assert.deepEqual(
    curvePanelState({
      loading: false,
      data: {
        row_id: 4,
        run_id: 8,
        status: "no_curve",
        equity_curve: null,
        note: "no curve recorded — backtest run #8 has no saved curve",
      },
    }),
    {
      kind: "no_curve",
      message: "no curve recorded — backtest run #8 has no saved curve",
    },
  );
  const ok = curvePanelState({
    loading: false,
    data: {
      row_id: 5,
      run_id: 9,
      status: "ok",
      equity_curve: [
        { t: "2026-01-01T00:00:00Z", equity: 1000 },
        { t: "2026-01-02T00:00:00Z", equity: 1042.5 },
      ],
      symbol: "BTCUSDT",
      timeframe: "4h",
      engine_version: "nautilus-1.231.0",
    },
  });
  assert.equal(ok.kind, "curve");
  if (ok.kind === "curve") {
    assert.equal(ok.curve.length, 2);
    assert.equal(ok.caption, "Backtest run #9 · BTCUSDT 4h · nautilus-1.231.0");
  }
});

test("LedgerBrowser renders budgets, non-green void/untestable badges, unlinked rows, and verified curve drill-down", async () => {
  const called: string[] = [];
  api.defaults.adapter = async (config: InternalAxiosRequestConfig) => {
    const url = config.url ?? "";
    called.push(url);
    let data: unknown = { rows: [] };
    if (url.startsWith("/api/ledger/verdicts?")) {
      data = {
        rows: [
          {
            id: 5,
            ts: "2026-11-30T10:00:00Z",
            family: "F1-trend",
            candidate: "donchian_20",
            symbol: "BTCUSDT",
            timeframe: "4h",
            params_json: "{}",
            phase: "B",
            verdict: "validated",
            recorded_verdict: "validated",
            trades_n: 42,
            min_trades: 30,
            sharpe: 1.45,
            sharpe_ci_lo: 0.4,
            sharpe_ci_hi: 2.3,
            permutation_p: 0.012,
            power_label: "resolvable 0.66 @ 42 trades",
            min_detectable_sharpe: 0.66,
            venue: "binance-usdm",
            seed: 42,
            elapsed_s: 1.2,
            run_id: 9,
          },
          {
            id: 2,
            ts: "2026-11-29T10:00:00Z",
            family: "L-carry",
            candidate: "carry_base",
            symbol: "BTCUSDT",
            timeframe: "8h",
            params_json: "{}",
            phase: "A",
            verdict: "void",
            recorded_verdict: "validated",
            trades_n: 18,
            min_trades: 30,
            sharpe: 1.1,
            sharpe_ci_lo: 0.2,
            sharpe_ci_hi: 1.9,
            permutation_p: 0.04,
            power_label: "unresolvable",
            min_detectable_sharpe: null,
            venue: "binance-usdm",
            seed: 1,
            elapsed_s: 0.8,
            run_id: 404,
          },
          {
            id: 1,
            ts: "2026-11-28T10:00:00Z",
            family: "F1-trend",
            candidate: "ema_cross",
            symbol: "ETHUSDT",
            timeframe: "4h",
            params_json: "{}",
            phase: "A",
            verdict: "untestable",
            recorded_verdict: "untestable",
            trades_n: 6,
            min_trades: 30,
            sharpe: null,
            sharpe_ci_lo: null,
            sharpe_ci_hi: null,
            permutation_p: null,
            power_label: null,
            min_detectable_sharpe: null,
            venue: null,
            seed: 1,
            elapsed_s: 0.5,
            run_id: null,
          },
        ],
      };
    } else if (url === "/api/ledger/summary") {
      data = {
        rows: [
          { family: "F1-trend", phase: "B", verdict: "validated", n: 1 },
          { family: "F1-trend", phase: "A", verdict: "untestable", n: 1 },
          { family: "L-carry", phase: "A", verdict: "void", n: 1 },
        ],
      };
    } else if (url === "/api/ledger/budgets") {
      data = {
        rows: [
          { family: "F1-trend", declared: 40, spent: 3 },
          { family: "L-carry", declared: 20, spent: 21 },
        ],
      };
    } else if (url === "/api/ledger/verdicts/5/curve") {
      data = {
        row_id: 5,
        run_id: 9,
        status: "ok",
        equity_curve: [
          { t: "2026-01-01T00:00:00Z", equity: 1000 },
          { t: "2026-01-02T00:00:00Z", equity: 1042.5 },
        ],
        note: null,
        bot: "trend",
        symbol: "BTCUSDT",
        timeframe: "4h",
        engine_version: "nautilus-1.231.0",
      };
    } else if (url === "/api/ledger/verdicts/2/curve") {
      data = {
        row_id: 2,
        run_id: 404,
        status: "unmatched_run",
        equity_curve: null,
        note: "no curve recorded — backtest run #404 not found",
      };
    }
    return { data, status: 200, statusText: "OK", headers: {}, config };
  };

  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(React.createElement(LedgerBrowser));
  });
  await act(async () => {
    await new Promise((r) => setTimeout(r, 10));
  });

  const text = host.textContent ?? "";
  assert.match(text, /Phase-A budgets:/);
  assert.match(text, /F1-trend 3\/40/);
  assert.match(text, /L-carry 21\/20/);
  assert.match(text, /void\(was validated\)/);
  assert.match(text, /no curve recorded/);

  // Only the validated row gets text-up; void and untestable must not.
  const gainEls = [...host.querySelectorAll(".text-up")].map((el) => el.textContent);
  assert.deepEqual(gainEls, ["validated"]);

  // Click Run #9 to expand verified curve drill-down
  const buttons = [...host.querySelectorAll("button")];
  const run9Btn = buttons.find((b) => b.textContent === "Run #9");
  assert.ok(run9Btn, "expected Run #9 button for row with run_id=9");
  await act(async () => {
    run9Btn.click();
  });
  await act(async () => {
    await new Promise((r) => setTimeout(r, 10));
  });
  assert.ok(called.includes("/api/ledger/verdicts/5/curve"));
  assert.match(host.textContent ?? "", /Backtest run #9 · BTCUSDT 4h · nautilus-1\.231\.0/);

  // Click Run #404 to expand unmatched run and verify honest fallback
  const run404Btn = [...host.querySelectorAll("button")].find((b) => b.textContent === "Run #404");
  assert.ok(run404Btn, "expected Run #404 button for row with run_id=404");
  await act(async () => {
    run404Btn.click();
  });
  await act(async () => {
    await new Promise((r) => setTimeout(r, 10));
  });
  assert.ok(called.includes("/api/ledger/verdicts/2/curve"));
  assert.match(host.textContent ?? "", /no curve recorded — backtest run #404 not found/);

  await act(async () => {
    root.unmount();
  });
  host.remove();
});
