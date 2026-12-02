import assert from "node:assert/strict";
import { test } from "node:test";
import { JSDOM } from "jsdom";

const dom = new JSDOM("<!doctype html><html><body></body></html>", { url: "http://localhost/" });
for (const key of ["window", "document", "navigator"]) {
  Object.defineProperty(globalThis, key, { value: (dom.window as unknown as Record<string, unknown>)[key], configurable: true });
}
(globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;
const React = await import("react");
const { createRoot } = await import("react-dom/client");
const { api } = await import("../src/api/client.ts");
const { useFundData } = await import("../src/components/useFundData.ts");

test("an unavailable venue is unknown, a healthy empty book is zero, and retry recovers", async () => {
  let healthy = false;
  let answerHealth: (() => void) | undefined;
  api.defaults.adapter = async config => {
    if (config.url?.includes("/trading/status")) await new Promise<void>(resolve => { answerHealth = resolve; });
    const data = config.url?.includes("/trading/status") ? { db_ok: healthy }
      : config.url?.includes("/trading/registry") ? { versions: [] }
      : config.url?.includes("/trading/rails") ? { bots: [], manual_killswitch: false }
      : [];
    return { data, status: 200, statusText: "OK", headers: {}, config };
  };
  const host = document.createElement("div");
  const root = createRoot(host);
  function Probe() {
    const { data, errors, pending, refresh } = useFundData("hyperliquid");
    return React.createElement("button", { onClick: refresh }, JSON.stringify({ data, errors, pending }));
  }
  const read = () => JSON.parse(host.textContent ?? "{}");
  const flush = () => new Promise<void>(resolve => setImmediate(resolve));
  try {
    await React.act(async () => { root.render(React.createElement(Probe)); await flush(); });
    assert.equal(read().data.positions, undefined, "a pending status cannot publish an empty book");
    await React.act(async () => { answerHealth!(); await flush(); });
    assert.equal(read().data.positions, undefined);
    assert.equal(read().data.rails, undefined);
    assert.equal(read().data.registry, undefined);
    assert.deepEqual(read().errors.sort(), ["positions", "rails", "registry", "status"]);
    assert.deepEqual(read().data.accounts, [], "the independent ledger remains available");

    healthy = true;
    await React.act(async () => { host.querySelector("button")!.click(); await flush(); });
    await React.act(async () => { answerHealth!(); await flush(); });
    assert.deepEqual(read().data.positions, [], "a verified empty book is a real zero");
    assert.deepEqual(read().data.registry, []);
    assert.deepEqual(read().errors, []);
    assert.deepEqual(read().pending, []);
  } finally {
    await React.act(async () => root.unmount());
    dom.window.close();
  }
});
