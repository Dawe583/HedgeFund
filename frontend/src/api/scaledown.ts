import { api } from "./client";

/* ScaleDown's read-only surfaces, matching backend/app/routers/scaledown.py and
   the modules behind it (scaledown/gateway.py, metrics.py, budget.py).

   Hand-written rather than taken from the generated schema, like market.ts:
   these routes answer with plain dicts, so the OpenAPI document types them as
   generic objects and would say nothing here. The backend's modules are the
   canonical shapes and this file is their transcription; when the routes grow
   named models, `npm run gen:types` should take this file's place.

   Nothing in this module writes to the desk. The calls leave from the
   backend's gateway, and the browser only reads what it left — every route
   here answers even while ScaleDown is disabled, because "off" is a state of
   the desk and not a failure of the page. Paper-only, like everything else on
   this frontend.

   Two figures are null rather than zero on purpose, and the panel prints "—"
   for them: a percentile over no calls, and a spend cap nobody configured. A
   zero there would be a measurement the backend never made. */

/** The answer cache: how many answers it holds, and the rails it evicts on. */
export interface ScaleDownCache {
  entries: number;
  ttl_s: number;
  max_entries: number;
}

/** The rate limiter's own counters: the limits, and where the window stands. */
export interface ScaleDownRateLimit {
  requests_per_minute: number;
  max_concurrent: number;
  used_this_window: number;
  in_flight: number;
}

/** The breaker: `state` is the backend's word — "closed" while calls are
    allowed, "open" while it refuses them, "half_open" while it probes. Kept as
    a string so a state this panel has not met reads as what the backend
    called it rather than vanishing. */
export interface ScaleDownCircuit {
  state: string;
  failures: number;
  open_for_s: number;
}

/** What the loop has spent today, and the cap it spends against. `capped`
    false means no daily cap is configured, which is why `remaining_usd` is
    null — not a budget of nothing left. */
export interface ScaleDownBudget {
  daily_cap_usd: number;
  capped: boolean;
  usd_per_1k_tokens: number;
  spent_usd: number;
  remaining_usd: number | null;
  over_budget: boolean;
  calls_today: number;
  tokens_today: number;
}

/** GET /api/scaledown/status — whether the gateway is configured, the models
    it can call, and the rails around them. */
export interface ScaleDownStatus {
  enabled: boolean;
  /** The two switches the research loop reads, as the process reads them:
      `SCALEDOWN_TOOLCALL` and `SCALEDOWN_FORECAST`. Words, not measurements —
      the dashboard's research panel names them. */
  toolcall: boolean;
  forecast: boolean;
  models: string[];
  cache: ScaleDownCache;
  rate_limit: ScaleDownRateLimit;
  circuit: ScaleDownCircuit;
  budget: ScaleDownBudget;
}

/** Nearest-rank percentiles over the calls kept; null over no calls. */
export interface ScaleDownLatency {
  p50: number | null;
  p95: number | null;
  avg?: number | null;
}

/** One model's share of the calls. */
export interface ScaleDownModelRow {
  model: string;
  calls: number;
  errors: number;
  cache_hits: number;
  tokens: number;
  estimated_usd: number;
  latency_ms: { p50: number | null; p95: number | null };
}

/** GET /api/scaledown/metrics — the counters, the percentiles, the per-model
    split, and the same budget the status route reports. */
export interface ScaleDownMetrics {
  calls: number;
  ok: number;
  errors: number;
  cache_hits: number;
  tokens: number;
  estimated_usd: number;
  latency_ms: ScaleDownLatency;
  per_model: ScaleDownModelRow[];
  budget: ScaleDownBudget;
}

/** One call the loop made. `error` is a short code (`http_500`, `transport`,
    `circuit_open`), never a message — no prompt and no payload is kept. */
export interface ScaleDownTask {
  at: string;
  model: string;
  latency_ms: number;
  ok: boolean;
  cache_hit: boolean;
  tokens: number;
  tokens_estimated: boolean;
  estimated_usd: number;
  error: string | null;
}

/** GET /api/scaledown/tasks — the most recent calls, NEWEST FIRST. */
export interface ScaleDownTasks {
  tasks: ScaleDownTask[];
}

export interface ScaleDownNote {
  stamp: string;
  tool: string;
  text: string;
}

/** GET /api/scaledown/research — the research loop's notes, OLDEST FIRST, and
    the newest note's stamp. A missing notes file is an empty desk, not an
    error: the loop has not run yet. */
export interface ScaleDownResearch {
  notes: ScaleDownNote[];
  updated_at: string | null;
}

// GET /api/scaledown/status — the switches, as the process reads them.
export async function getScaleDownStatus(): Promise<ScaleDownStatus> {
  return (await api.get<ScaleDownStatus>("/api/scaledown/status")).data;
}

// GET /api/scaledown/metrics — what the calls cost, and what the cache saved.
export async function getScaleDownMetrics(): Promise<ScaleDownMetrics> {
  return (await api.get<ScaleDownMetrics>("/api/scaledown/metrics")).data;
}

// GET /api/scaledown/tasks — the most recent calls, newest first. The route
// bounds `limit` to 1..500 and refuses anything else, so the panel asks for
// exactly what it shows rather than filtering a page it cannot see the rest of.
export async function getScaleDownTasks(limit = 50): Promise<ScaleDownTasks> {
  const bounded = Math.min(500, Math.max(1, Math.round(limit)));
  return (await api.get<ScaleDownTasks>(`/api/scaledown/tasks?limit=${bounded}`)).data;
}

// GET /api/scaledown/research — the research loop's notes, oldest first.
export async function getScaleDownResearch(): Promise<ScaleDownResearch> {
  return (await api.get<ScaleDownResearch>("/api/scaledown/research")).data;
}

export interface CardFields {
  amount?: string;
  ticker?: string;
  side?: string;
  date?: string;
}

/** POST /api/scaledown/card-fields — a validated proposal for a confirm card,
    never a write. The route answers `{"fields": null}` when the key is absent
    or the extractor's answer is not one valid card, so null is "no proposal",
    not "the request failed": nothing here can tell the two apart, and nothing
    here needs to. */
export async function extractCardFields(text: string): Promise<CardFields | null> {
  const response = await fetch("/api/scaledown/card-fields", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ text }),
  });
  if (!response.ok) return null;
  const body = (await response.json()) as { fields?: CardFields | null };
  return body.fields ?? null;
}

/** The share of the calls the cache answered, or null when nothing was called:
    0 hits out of 0 calls is not a 0% hit rate, it is no evidence. */
export function cacheHitRate(
  metrics: { calls?: number | null; cache_hits?: number | null } | null | undefined,
): number | null {
  const calls = metrics?.calls;
  const hits = metrics?.cache_hits;
  if (typeof calls !== "number" || !Number.isFinite(calls) || calls <= 0) return null;
  if (typeof hits !== "number" || !Number.isFinite(hits)) return null;
  return Math.min(1, Math.max(0, hits / calls));
}

/** How much of the daily cap is spent, or null when no cap is configured — the
    bar cannot be drawn against a limit that does not exist. Over-spend clamps
    to full rather than overflowing the track. */
export function budgetShare(budget: ScaleDownBudget | null | undefined): number | null {
  if (!budget || !budget.capped) return null;
  const cap = budget.daily_cap_usd;
  if (typeof cap !== "number" || !Number.isFinite(cap) || cap <= 0) return null;
  return Math.min(1, Math.max(0, budget.spent_usd / cap));
}

/** The newest `limit` notes the research loop has written. It appends, so the
    file's tail is the news; reversed so the newest reads first. */
export function latestNotes(notes: readonly ScaleDownNote[], limit: number): ScaleDownNote[] {
  return notes.slice(-Math.max(0, limit)).reverse();
}
