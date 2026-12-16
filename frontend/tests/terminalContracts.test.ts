/* Browser-side runtime contract checks for the T0 terminal fixture pack.
   TypeScript types alone cannot prove wire drift, so the test reads the same
   JSON artifact the backend validates and pins its snake_case provenance and
   timestamp behavior. */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import type { Schemas } from "../src/api/types.ts";

type TerminalFixturePack = Schemas["TerminalFixturePack"];
type TerminalProvenance = Schemas["TerminalProvenance"];

const fixtureUrl = new URL("../../fixtures/terminal/t0-contracts.json", import.meta.url);
const pack = JSON.parse(readFileSync(fixtureUrl, "utf8")) as TerminalFixturePack;

const PROVENANCE_KEYS = [
  "source",
  "provider",
  "license",
  "access_tier",
  "query",
  "revision",
  "observation_time",
  "publication_time",
  "availability_time",
  "ingestion_time",
  "first_known_time",
  "market_close_time",
  "revision_time",
] as const satisfies readonly (keyof TerminalProvenance)[];

function objectProvenances(): TerminalProvenance[] {
  return [
    ...pack.instruments,
    ...pack.comparison_sets,
    ...pack.fundamental_facts,
    ...pack.macro_series,
    ...pack.macro_observations,
    ...pack.places,
    ...pack.geospatial_observations,
    ...pack.evidence_links,
  ].map((object) => object.provenance);
}

test("the synthetic fixture pack covers every T0 workflow family", () => {
  assert.equal(pack.fixture_pack, "terminal-t0-v1");
  assert.equal(pack.synthetic, true);
  assert.ok(pack.instruments.length >= 3);
  assert.ok(pack.comparison_sets.length >= 1);
  assert.ok(pack.fundamental_facts.length >= 1);
  assert.ok(pack.macro_series.length >= 1);
  assert.ok(pack.macro_observations.length >= 3);
  assert.ok(pack.places.length >= 1);
  assert.ok(pack.geospatial_observations.length >= 2);
  assert.ok(pack.evidence_links.length >= 1);
});

test("provenance uses the frozen snake_case key set with explicit nulls", () => {
  for (const provenance of objectProvenances()) {
    assert.deepEqual(Object.keys(provenance).sort(), [...PROVENANCE_KEYS].sort());
    assert.equal(typeof provenance.source, "string");
    assert.equal(typeof provenance.provider, "string");
    assert.equal(typeof provenance.license, "string");
    assert.ok(["public", "registered", "licensed", "internal", "unknown"].includes(provenance.access_tier));
  }
});

test("wire timestamps are ISO strings and first-known never precedes ingestion", () => {
  for (const provenance of objectProvenances()) {
    for (const key of [
      "observation_time",
      "publication_time",
      "availability_time",
      "ingestion_time",
      "first_known_time",
      "market_close_time",
      "revision_time",
    ] as const) {
      const value = provenance[key];
      if (value !== null) assert.match(value, /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/);
    }
    assert.ok(Date.parse(provenance.first_known_time) >= Date.parse(provenance.ingestion_time));
  }
});

test("the cross-instrument and geospatial references close inside the fixture", () => {
  const instruments = new Set(pack.instruments.map((instrument) => instrument.instrument_id));
  for (const comparison of pack.comparison_sets) {
    assert.ok(comparison.instrument_ids.length >= 2);
    assert.ok(comparison.instrument_ids.length <= 5);
    assert.ok(comparison.instrument_ids.every((id) => instruments.has(id)));
    assert.equal(comparison.alignment.missing_data, "unknown");
  }

  const places = new Set(pack.places.map((place) => place.place_id));
  for (const observation of pack.geospatial_observations) {
    assert.ok(places.has(observation.place_id));
    assert.equal(observation.provenance.observation_time, observation.observation_time);
    assert.ok(observation.native_resolution_m > 0);
  }
});
