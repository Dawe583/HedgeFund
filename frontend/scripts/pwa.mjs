import { createHash } from "node:crypto";
import { readFileSync, readdirSync } from "node:fs";

/** Precache the shell and fund workspace, not the charting WASM bundles.
 * Other visited, content-hashed assets are cached on demand by the worker. */
export function aurelioPwa() {
  return {
    name: "aurelio-pwa",
    apply: "build",
    generateBundle(_options, bundle) {
      const files = new Set(["/", "/index.html", "/manifest.webmanifest", "/favicon.svg", "/icon-192.png", "/icon-512.png", "/apple-touch-icon.png"]);
      function visit(name) {
        if (files.has(`/${name}`)) return;
        files.add(`/${name}`);
        const chunk = bundle[name];
        if (chunk?.type === "chunk") {
          for (const dependency of chunk.imports) visit(dependency);
          for (const css of chunk.viteMetadata?.importedCss ?? []) files.add(`/${css}`);
        }
      }
      for (const [name, chunk] of Object.entries(bundle)) {
        if (chunk.type === "chunk" && (chunk.isEntry || chunk.name === "FundWorkspace")) visit(name);
        if (name.endsWith(".css")) files.add(`/${name}`);
      }
      for (const font of readdirSync(new URL("../public/fonts/", import.meta.url))) files.add(`/fonts/${font}`);
      const urls = [...files].sort();
      const version = createHash("sha256").update(JSON.stringify(urls)).digest("hex").slice(0, 12);
      const worker = readFileSync(new URL("./service-worker.js", import.meta.url), "utf8")
        .replace("__AURELIO_CACHE_VERSION__", version)
        .replace("__AURELIO_PRECACHE__", JSON.stringify(urls));
      this.emitFile({ type: "asset", fileName: "sw.js", source: worker });
    },
  };
}
