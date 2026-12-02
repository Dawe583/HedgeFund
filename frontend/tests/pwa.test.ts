import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import { test } from "node:test";

const template = readFileSync(new URL("../scripts/service-worker.js", import.meta.url), "utf8");
function worker() {
  interface FetchEvent { request: { url: string; method: string; mode: string }; respondWith(response: Promise<Response>): void }
  const handlers: Record<string, (event: FetchEvent) => void> = {};
  const writes: string[] = [];
  const cache = { match: async () => undefined, put: async (request: Request) => { writes.push(request.url); } };
  vm.runInNewContext(template.replace("__AURELIO_PRECACHE__", '["/index.html"]'), {
    self: { location: { origin: "https://fund.example" }, addEventListener: (name: string, fn: (event: FetchEvent) => void) => { handlers[name] = fn; } },
    URL, Response,
    caches: { open: async () => cache, match: async () => new Response("offline shell") },
    fetch: async () => { throw new Error("offline"); },
  });
  return { handlers, writes };
}

test("PWA never intercepts financial APIs, writes, or third-party requests", () => {
  const { handlers } = worker();
  for (const [url, method] of [["https://fund.example/api/trading/positions", "GET"], ["https://fund.example/api", "GET"], ["https://fund.example/api/trading/kill-switch", "POST"], ["https://external.example/assets/file.js", "GET"]]) {
    let intercepted = false;
    handlers.fetch({ request: { url, method, mode: "cors" }, respondWith: () => { intercepted = true; } });
    assert.equal(intercepted, false, `${method} ${url}`);
  }
});

test("offline navigation returns only the precached shell, without caching financial content", async () => {
  const { handlers, writes } = worker();
  let response: Promise<Response> | undefined;
  handlers.fetch({ request: { url: "https://fund.example/", method: "GET", mode: "navigate" }, respondWith: (result: Promise<Response>) => { response = result; } });
  assert.equal(await (await response)?.text(), "offline shell");
  assert.deepEqual(writes, []);
});
