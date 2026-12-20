import assert from "node:assert/strict";
import { test } from "node:test";
import { heatmapChangeLabel, heatmapLabelLayout } from "../src/components/desk/heatmapLabel.ts";

test("wide heatmap tiles keep the symbol and precise value on separate lines", () => {
  assert.deepEqual(heatmapLabelLayout(72, 36, -5.99), { mode: "full", value: "−5.99%", accessibleValue: "−5.99%" });
});

test("narrow heatmap tiles keep a precise value without requiring room for the symbol", () => {
  assert.deepEqual(heatmapLabelLayout(46, 18, 10.27), { mode: "value", value: "+10.27%", accessibleValue: "+10.27%" });
});

test("very narrow heatmap tiles fall back to a compact value rather than overlapping neighbours", () => {
  assert.deepEqual(heatmapLabelLayout(30, 15, 10.27), { mode: "value", value: "+10%", accessibleValue: "+10.27%" });
});

test("compact heatmap values never turn a nonzero move into signed zero", () => {
  assert.equal(heatmapChangeLabel(-0.4, true), "−0.4%");
  assert.equal(heatmapChangeLabel(0.04, true), "+0.04%");
  assert.equal(heatmapChangeLabel(0, true), "0%");
});

test("tiny heatmap tiles hide overflowing text while keeping the exact value for the tile title", () => {
  assert.deepEqual(heatmapLabelLayout(20, 12, -3.6), { mode: "none", value: "−3.6%", accessibleValue: "−3.60%" });
  assert.equal(heatmapChangeLabel(null), "—");
});
