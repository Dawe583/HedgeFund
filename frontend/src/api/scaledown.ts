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
const API_BASE = (import.meta.env?.VITE_API_BASE_URL as string | undefined) || "";

export async function extractCardFields(text: string): Promise<CardFields | null> {
  const response = await fetch(`${API_BASE}/api/scaledown/card-fields`, {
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

/* --------------------------------------------------- the desk's own record

   Four read routes and one question route, which the ScaleDown tab prints
   above the gateway's rails: what the desk did today, what it saw, what it
   learned when a trade closed, and how the model scores.

   These payloads are transcribed from the routes' contract rather than from a
   generated schema — the same reason as the rest of this file, and the same
   rule: a field that could not be measured is null, and null is printed as
   "—". An empty list is "nothing written yet", never a failure; a failed read
   is the backend's own words, never an empty page that reads as calm. */

/** One line of the daily digest, as the desk wrote it. */
export interface ScaleDownDigestItem {
  at: string;
  title: string;
  summary: string;
}

/** GET /api/scaledown/digest — the day's lines and the stamp of the newest.
    `updated_at` is null when the digest has not been written. */
export interface ScaleDownDigest {
  items: ScaleDownDigestItem[];
  updated_at: string | null;
}

/** One event the desk logged. `impact` is what the backend measured about it:
    a signed number where it measured one, its own word where it did not. Both
    are printed as they arrived — the chip's label IS the value, and the colour
    only agrees with it, so nothing here is told by colour alone. */
export interface ScaleDownEvent {
  at: string;
  kind: string;
  symbol: string;
  impact: number | string | null;
  title: string;
  summary: string;
}

/** GET /api/scaledown/events — the desk's recent events. */
export interface ScaleDownEvents {
  events: ScaleDownEvent[];
}

/** One closed paper trade and what it taught. `pnl` is null when the backend
    recorded no figure: a break-even trade and an unrecorded one are different
    facts, and only the first prints as $0.00. */
export interface ScaleDownPostmortem {
  at: string;
  bot: string;
  symbol: string;
  pnl: number | null;
  summary: string;
  lessons: string;
}

/** GET /api/scaledown/postmortems — the write-ups, newest first. */
export interface ScaleDownPostmortems {
  items: ScaleDownPostmortem[];
}

/** One eval run: the model, the score it earned, and the cases it was scored
    on. Both figures are null when the run recorded neither. */
export interface ScaleDownEvalRun {
  at: string;
  model: string;
  score: number | null;
  cases: number | null;
}

/** GET /api/scaledown/eval — every run, and the newest of them. `latest` is
    read as a run; when the route answers something else, `latestEvalRun` falls
    back to the newest run it can actually read rather than inventing one. */
export interface ScaleDownEval {
  runs: ScaleDownEvalRun[];
  latest: ScaleDownEvalRun | null;
}

/** POST /api/scaledown/ask — the answer and the lines it stands on. `answer`
    null is "the desk answered nothing" (which is what the route says while the
    gateway is off); an empty `evidence` is "nothing was cited". Neither is an
    error, and neither is printed as one. */
export interface ScaleDownAsk {
  answer: string | null;
  evidence: string[];
}

// GET /api/scaledown/digest — the day's digest, newest line first.
export async function getScaleDownDigest(): Promise<ScaleDownDigest> {
  return (await api.get<ScaleDownDigest>("/api/scaledown/digest")).data;
}

/* The ceiling each list route is asked within. It is the PAGE's bound, not a
   claim about the backend's: the tab asks for twenty events and ten
   post-mortems, and the clamp only keeps a caller from sending a limit the
   route would have to refuse. */
function boundedLimit(limit: number, ceiling: number): number {
  return Math.min(ceiling, Math.max(1, Math.round(limit)));
}

// GET /api/scaledown/events — the desk's recent events.
export async function getScaleDownEvents(limit = 20): Promise<ScaleDownEvents> {
  return (await api.get<ScaleDownEvents>(`/api/scaledown/events?limit=${boundedLimit(limit, 200)}`)).data;
}

// GET /api/scaledown/postmortems — the write-ups of closed paper trades.
export async function getScaleDownPostmortems(limit = 10): Promise<ScaleDownPostmortems> {
  return (
    await api.get<ScaleDownPostmortems>(`/api/scaledown/postmortems?limit=${boundedLimit(limit, 100)}`)
  ).data;
}

// GET /api/scaledown/eval — the eval runs, and the newest of them.
export async function getScaleDownEval(): Promise<ScaleDownEval> {
  return (await api.get<ScaleDownEval>("/api/scaledown/eval")).data;
}

/** The evidence lines, read off whatever the route sent: a string is a line as
    it stands, an object contributes the first text it names, and anything else
    contributes nothing — an evidence list that invented an entry would be
    worse than a short one. */
export function evidenceLines(raw: unknown): string[] {
  if (typeof raw === "string") {
    return raw
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);
  }
  if (!Array.isArray(raw)) return [];
  const lines: string[] = [];
  for (const item of raw) {
    if (typeof item === "string") {
      if (item.trim()) lines.push(item.trim());
      continue;
    }
    if (!item || typeof item !== "object") continue;
    const record = item as Record<string, unknown>;
    for (const key of ["text", "title", "summary", "source"]) {
      const value = record[key];
      if (typeof value === "string" && value.trim()) {
        lines.push(value.trim());
        break;
      }
    }
  }
  return lines;
}

/** POST /api/scaledown/ask — one question, and what the desk answered.
    Thrown rather than returned when the route refuses: the panel has to tell
    a refusal (with a reason and a Retry) from an answer that came back empty,
    and only one of those two is an error. */
export async function askScaleDown(question: string): Promise<ScaleDownAsk> {
  const response = await fetch(`${API_BASE}/api/scaledown/ask`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ question }),
  });
  if (!response.ok) {
    // The backend writes its refusals to be read by a person. A body that is
    // not one leaves the status as the only thing that can honestly be said.
    let detail = "";
    try {
      const body = (await response.json()) as { detail?: unknown };
      if (typeof body.detail === "string") detail = body.detail.trim();
    } catch {
      /* not JSON — the status is all there is */
    }
    throw new Error(detail || `The desk refused the question (HTTP ${response.status}).`);
  }
  const body = (await response.json()) as { answer?: unknown; evidence?: unknown };
  return {
    answer: typeof body.answer === "string" && body.answer.trim() ? body.answer : null,
    evidence: evidenceLines(body.evidence),
  };
}

/** Items newest first, by `at`. A stamp that is not a date cannot be ordered,
    so it keeps the route's order at the end rather than jumping to the front,
    and equal stamps keep theirs. */
export function newestFirst<T extends { at: string }>(items: readonly T[]): T[] {
  return items
    // An unreadable stamp becomes the oldest thing there is, so it sorts to
    // the end instead of dragging its neighbours out of order; the index then
    // settles the ties the arithmetic cannot.
    .map((item, i) => {
      const at = new Date(item.at).getTime();
      return { item, i, at: Number.isNaN(at) ? -Infinity : at };
    })
    .sort((a, b) => b.at - a.at || a.i - b.i)
    .map((entry) => entry.item);
}

/** A score as the share it is scored on, or null when it is not one. The eval
    harness scores accuracy and F1 as fractions of the cases; a number outside
    0..1 is something else, and the panel prints it as it stands rather than
    turning it into a percentage it never was. */
export function scoreFraction(score: number | null | undefined): number | null {
  if (typeof score !== "number" || !Number.isFinite(score)) return null;
  return score < 0 || score > 1 ? null : score;
}

/** The run the eval block headlines: the route's `latest` when it really is a
    run, else the newest run in the list, else null. The check is by shape
    because the route's `latest` is read off the wire, where a stamp or an id
    would otherwise print as a run of blanks. */
export function latestEvalRun(evaluation: ScaleDownEval | null | undefined): ScaleDownEvalRun | null {
  const latest: unknown = evaluation?.latest ?? null;
  if (latest && typeof latest === "object" && typeof (latest as { at?: unknown }).at === "string") {
    return latest as ScaleDownEvalRun;
  }
  const runs = evaluation?.runs ?? [];
  return runs.length ? newestFirst(runs)[0] : null;
}

/** `runs` with the entry the headline stands for taken out: by reference when
    the route sent the same object, else the first run that matches it (`same`).

    Exactly ONE entry leaves. Two runs that share a stamp and a model — or a
    stamp and a question — are two runs, and the second stays in the history
    rather than vanishing along with the first. */
function withoutHeadline<T>(
  runs: readonly T[],
  latest: T | null,
  same: (run: T) => boolean,
): T[] {
  if (!latest) return [...runs];
  const exact = runs.indexOf(latest);
  const at = exact >= 0 ? exact : runs.findIndex(same);
  if (at < 0) return [...runs];
  return [...runs.slice(0, at), ...runs.slice(at + 1)];
}

/** Every run but the headlined one, newest first — so the block does not print
    the same run twice, once as the headline and once as history. */
export function evalHistory(evaluation: ScaleDownEval | null | undefined): ScaleDownEvalRun[] {
  const latest = latestEvalRun(evaluation);
  const runs = newestFirst(evaluation?.runs ?? []);
  if (!latest) return runs;
  return withoutHeadline(runs, latest, (run) => run.at === latest.at && run.model === latest.model);
}

/* ------------------------------------------------ what the desk is watching
|
|   Four more read routes, printed under the digest: what the desk flagged,
|   what the filers said, what the research loop has run, and a search of the
|   notes it keeps. Same rule as everything above — a field that could not be
|   measured prints "—", an empty list is "nothing written yet", and a failed
|   read is the backend's own words rather than an empty page that reads as
|   calm.
|
|   Three of the four are polled with the rest of the tab; the memory search
|   is not, because a search is the reader's question and not the desk's
|   state — re-running it under them every minute would answer a question
|   nobody asked again. */

/** One hit in the desk's own notes: the file it lives in, what that file is
    called, how well it scored, and the lines around the match. */
export interface ScaleDownMemoryHit {
  path: string;
  title: string;
  score: number;
  snippet: string;
}

/** GET /api/scaledown/memory — the query as the route echoed it, and what it
    found. `results` empty is "nothing matched", never a failure. */
export interface ScaleDownMemory {
  query: string;
  results: ScaleDownMemoryHit[];
}

/** One thing the desk flagged. `severity` is the backend's own word ("high",
    "info"); the panel prints it as text and only lets the colour agree. */
export interface ScaleDownAlert {
  at: string;
  severity: string;
  kind: string;
  symbol: string;
  title: string;
  summary: string;
}

/** GET /api/scaledown/alerts — the desk's recent alerts. */
export interface ScaleDownAlerts {
  alerts: ScaleDownAlert[];
}

/** One filing or earnings item. `url` is null when the backend stored no
    address, and the panel then prints the title as text: a link is something
    the reader presses, so it is only drawn for an address that is one. */
export interface ScaleDownFiling {
  at: string;
  symbol: string;
  kind: string;
  title: string;
  summary: string;
  url: string | null;
}

/** GET /api/scaledown/filings — the filings and earnings the desk has read. */
export interface ScaleDownFilings {
  items: ScaleDownFiling[];
}

/** One run of the research loop: what it was asked, where it got to, and how
    many steps it took. `steps` is null when the run recorded none — a run
    that took no step and one that did not say are different facts. */
export interface ScaleDownResearchRun {
  at: string;
  question: string;
  status: string;
  steps: number | unknown[] | null;
  summary: string;
}

/** Step count from either a recorded integer or the backend's list of step dicts. */
export function researchStepCount(steps: ScaleDownResearchRun["steps"] | undefined): number | null {
  if (typeof steps === "number" && Number.isFinite(steps)) return steps;
  if (Array.isArray(steps)) return steps.length;
  return null;
}

/** GET /api/scaledown/research-runs — the runs, and the newest of them. Read
    the same defensive way as the eval's `latest`: the route's answer is
    checked for shape before it is trusted as a run. */
export interface ScaleDownResearchRuns {
  runs: ScaleDownResearchRun[];
  latest: ScaleDownResearchRun | null;
}

// GET /api/scaledown/memory — a search of the desk's own notes. The query is
// encoded rather than pasted: a keyword can hold a `&` or a `#`, and an
// unencoded one would silently become a different search.
export async function searchScaleDownMemory(query: string, limit = 10): Promise<ScaleDownMemory> {
  const asked = encodeURIComponent(query.trim());
  return (
    await api.get<ScaleDownMemory>(`/api/scaledown/memory?q=${asked}&limit=${boundedLimit(limit, 50)}`)
  ).data;
}

// GET /api/scaledown/alerts — what the desk has flagged, newest first.
export async function getScaleDownAlerts(limit = 20): Promise<ScaleDownAlerts> {
  return (await api.get<ScaleDownAlerts>(`/api/scaledown/alerts?limit=${boundedLimit(limit, 200)}`)).data;
}

// GET /api/scaledown/filings — the filings and earnings the desk has read.
export async function getScaleDownFilings(limit = 10): Promise<ScaleDownFilings> {
  return (await api.get<ScaleDownFilings>(`/api/scaledown/filings?limit=${boundedLimit(limit, 50)}`)).data;
}

// GET /api/scaledown/research-runs — the research loop's runs, and the newest.
export async function getScaleDownResearchRuns(limit = 10): Promise<ScaleDownResearchRuns> {
  return (
    await api.get<ScaleDownResearchRuns>(
      `/api/scaledown/research-runs?limit=${boundedLimit(limit, 50)}`,
    )
  ).data;
}

/** The run the research block headlines: the route's `latest` when it really
    is a run, else the newest run in the list, else null. Checked by shape for
    the same reason as the eval's — the route's `latest` is read off the wire,
    where a stamp or an id would otherwise print as a run of blanks. */
export function latestResearchRun(
  research: ScaleDownResearchRuns | null | undefined,
): ScaleDownResearchRun | null {
  const latest: unknown = research?.latest ?? null;
  if (latest && typeof latest === "object" && typeof (latest as { at?: unknown }).at === "string") {
    return latest as ScaleDownResearchRun;
  }
  const runs = research?.runs ?? [];
  return runs.length ? newestFirst(runs)[0] : null;
}

/** Every run but the headlined one, newest first — so the block does not print
    the same run twice, once as the headline and once as history. One entry
    leaves: two runs of one question in the same second are two runs, and the
    second stays in the history. */
export function researchRunsBehind(
  research: ScaleDownResearchRuns | null | undefined,
): ScaleDownResearchRun[] {
  const latest = latestResearchRun(research);
  const runs = newestFirst(research?.runs ?? []);
  if (!latest) return runs;
  return withoutHeadline(
    runs,
    latest,
    (run) => run.at === latest.at && run.question === latest.question,
  );
}

/* ---------------------------------------------- what the desk would do next
|
|   Three surfaces from P3, printed above the day's record: the two briefs the
|   desk writes about the book, one scenario priced against it under a shock,
|   and the experiments it has scored.
|
|   Two of the three are QUESTIONS, not orders. A scenario prices the book as
|   it stands under one assumed shock and writes nothing; a run asks the
|   backend to score one more variant, and the row it writes is a score.
|   Neither can place an order, and the panel draws no control that could.
|
|   Same rule as every block above: a figure the route did not send is null
|   and prints "—", an empty list is "nothing yet" rather than an empty page,
|   and a failed read is the backend's own words. */

/** One brief: what the desk made of the book, when, and the lines it stands
    on. `kind` is the route's own word for which brief this is. */
export interface ScaleDownBrief {
  at: string;
  kind: string;
  summary: string;
  evidence: string[];
}

/** The two briefs, named as the routes name them. */
export type ScaleDownBriefKind = "portfolio" | "risk";

/** One position under the shock. `notional` and `pnl` are null when the route
    priced neither — a position the shock left untouched and one the route
    could not price are different facts, and only the first is $0.00. */
export interface ScaleDownScenarioPosition {
  symbol: string;
  side: string;
  notional: number | null;
  pnl: number | null;
}

/** POST /api/scaledown/scenario — the book priced under one shock: the total,
    the positions it moved, and what the pricing assumed. `total_pnl` is null
    when the route recorded no figure. */
export interface ScaleDownScenario {
  at: string;
  shock_pct: number;
  total_pnl: number | null;
  positions: ScaleDownScenarioPosition[];
  assumptions: string[];
}

/** One experiment run: the variant it tried, the model behind it, and the
    score it earned over how many cases. Both figures are null when the run
    recorded neither. */
export interface ScaleDownExperimentRun {
  at: string;
  variant: string;
  model: string;
  score: number | null;
  cases: number | null;
}

/** GET /api/scaledown/experiments — the runs, and the newest of them. Read
    the same defensive way as the eval's `latest`: a stamp or an id where a run
    belongs is not a run. */
export interface ScaleDownExperiments {
  runs: ScaleDownExperimentRun[];
  latest: ScaleDownExperimentRun | null;
}

/** The span a shock may be asked for, in percent. The route refuses anything
    outside it, so the box refuses it first — a press that cannot be answered
    is worse than one that is disabled with a reason. */
export const SHOCK_MIN = -50;
export const SHOCK_MAX = 50;

/** The shock in the box as a number, or null when it is not one in range: an
    empty box, a word, a NaN and a figure outside ±50 are all "not a shock
    yet". Null disables the button; it is never sent as zero, because zero is
    a shock somebody might really ask for. */
export function shockPct(raw: string | number | null | undefined): number | null {
  if (raw === null || raw === undefined) return null;
  const text = typeof raw === "string" ? raw.trim() : raw;
  if (typeof text === "string" && text === "") return null;
  // `Number("")` is 0 and `Number(" ")` is 0, which is why the box is trimmed
  // and refused above rather than parsed here.
  const value = typeof text === "number" ? text : Number(text);
  if (!Number.isFinite(value)) return null;
  return value < SHOCK_MIN || value > SHOCK_MAX ? null : value;
}

/** A finite figure the route sent, or null — a string, a NaN and a missing
    key are all "not measured", and none of them prints as zero. */
function numberOrNull(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/** A run as the wire sent it, or null when it is not one. Checked by shape for
    the same reason as the eval's `latest`: a stamp alone would otherwise print
    as a run of blanks. */
export function experimentRun(raw: unknown): ScaleDownExperimentRun | null {
  if (!raw || typeof raw !== "object") return null;
  const run = raw as Record<string, unknown>;
  if (typeof run.at !== "string") return null;
  return {
    at: run.at,
    variant: typeof run.variant === "string" ? run.variant : "",
    model: typeof run.model === "string" ? run.model : "",
    score: numberOrNull(run.score),
    cases: numberOrNull(run.cases),
  };
}

/** The experiments the block lists, newest first. A payload that carries only
    a `latest` still shows that one run rather than an empty page. */
export function experimentRuns(
  experiments: ScaleDownExperiments | null | undefined,
): ScaleDownExperimentRun[] {
  const runs = experiments?.runs ?? [];
  if (runs.length) return newestFirst(runs);
  return experiments?.latest ? [experiments.latest] : [];
}

/** One position as the wire sent it. A row with no symbol is kept and printed
    as "—" rather than dropped: a position the list cannot name is still a
    position the shock moved, and hiding it would shrink the total's evidence. */
function scenarioPosition(raw: unknown): ScaleDownScenarioPosition | null {
  if (!raw || typeof raw !== "object") return null;
  const position = raw as Record<string, unknown>;
  return {
    symbol: typeof position.symbol === "string" ? position.symbol : "",
    side: typeof position.side === "string" ? position.side : "",
    notional: numberOrNull(position.notional),
    pnl: numberOrNull(position.pnl),
  };
}

// GET /api/scaledown/portfolio-brief and /risk-brief — what the desk made of
// the book, and the lines it stands on. Evidence is read through the same
// reader as an answer's: a line is a string, or an object that names one.
export async function getScaleDownBrief(kind: ScaleDownBriefKind): Promise<ScaleDownBrief> {
  const body = (await api.get<Partial<ScaleDownBrief>>(`/api/scaledown/${kind}-brief`)).data ?? {};
  return {
    at: typeof body.at === "string" ? body.at : "",
    kind: typeof body.kind === "string" && body.kind.trim() ? body.kind : kind,
    summary: typeof body.summary === "string" ? body.summary : "",
    evidence: evidenceLines(body.evidence),
  };
}

// POST /api/scaledown/scenario — the book priced under one shock. A POST
// because the route takes a body, not because it writes: nothing here reaches
// the order path, and the reply is a projection the reader may read and drop.
export async function runScenario(shock: number): Promise<ScaleDownScenario> {
  // The UI takes percentage points (-50..50); the backend validates a fraction (-0.5..0.5).
  const body =
    (await api.post<Partial<ScaleDownScenario>>("/api/scaledown/scenario", { shock_pct: shock / 100 }))
      .data ?? {};
  const positions = Array.isArray(body.positions) ? body.positions : [];
  const echoed = numberOrNull(body.shock_pct);
  return {
    at: typeof body.at === "string" ? body.at : "",
    shock_pct: echoed === null ? shock : echoed * 100,
    total_pnl: numberOrNull(body.total_pnl),
    positions: positions
      .map(scenarioPosition)
      .filter((position): position is ScaleDownScenarioPosition => position !== null),
    assumptions: evidenceLines(body.assumptions),
  };
}

// GET /api/scaledown/experiments — the runs, newest first, and the newest of
// them. The ceiling is the page's bound, like every list route above.
export async function getScaleDownExperiments(limit = 10): Promise<ScaleDownExperiments> {
  const body =
    (
      await api.get<{ runs?: unknown; latest?: unknown }>(
        `/api/scaledown/experiments?limit=${boundedLimit(limit, 100)}`,
      )
    ).data ?? {};
  const runs = Array.isArray(body.runs) ? body.runs : [];
  return {
    runs: runs
      .map(experimentRun)
      .filter((run): run is ScaleDownExperimentRun => run !== null),
    latest: experimentRun(body.latest),
  };
}

// POST /api/scaledown/research-run — plan, read, critique one question, and
// persist the run in scaledown_ops.db. Read-only tools only; no order path.
export async function runResearch(question: string): Promise<ScaleDownResearchRun> {
  return (
    await api.post<ScaleDownResearchRun>("/api/scaledown/research-run", { question: question.trim() })
  ).data;
}

// POST /api/scaledown/experiment — score one more variant. Bounded on purpose:
// no variant is named here, so one press runs the desk's own next experiment
// rather than whatever a text box happened to hold. The block re-reads the
// list afterwards, which is where the new run is printed from.
export async function runExperiment(): Promise<void> {
  await api.post("/api/scaledown/experiment", {});
}

/* ------------------------------------------- what the desk kept, read back
|
|   Two reads that turn the forward-looking surfaces above into a record: the
|   briefs the analyst kept (`/briefs`) and the scenario runs the simulator
|   kept (`/scenarios`), both newest first, both bounded by the page.
|
|   Each is the history of a question the panel can ask again, so the rule is
|   the one every block above keeps: a figure the row did not carry is null and
|   prints "—", a list it did not carry is empty and prints nothing, and a row
|   with no readable stamp is not a row — it would otherwise print as a line of
|   blanks in the middle of the record. */

/** One kept brief, as GET /api/scaledown/briefs sends it. `model` says which
    writer produced the summary: "summarize" when the model answered, and
    "evidence" when it answered nothing and the facts stand in for it. */
export interface ScaleDownBriefRow {
  at: string;
  kind: string;
  summary: string;
  evidence: string[];
  model: string;
}

/** GET /api/scaledown/briefs — the briefs the analyst kept, NEWEST FIRST. */
export interface ScaleDownBriefs {
  items: ScaleDownBriefRow[];
}

/** One kept scenario run, as GET /api/scaledown/scenarios sends it.

    `shock_pct` is stored as the FRACTION of notional the run was asked for,
    not as a percentage: the module's own bound is `MIN_SHOCK = -0.5`, so
    −0.25 is a quarter down. The panel scales it once when it prints it; it is
    never silently read as a percent here.

    `symbols` is the filter the run was asked with, or null for the whole
    book — null and an empty list are different asks, and neither is a count. */
export interface ScaleDownScenarioRun {
  at: string;
  shock_pct: number | null;
  symbols: string[] | null;
  total_pnl: number | null;
  positions: ScaleDownScenarioPosition[];
  assumptions: string[];
}

/** GET /api/scaledown/scenarios — the scenario runs the simulator kept,
    NEWEST FIRST. */
export interface ScaleDownScenarios {
  items: ScaleDownScenarioRun[];
}

/** One brief row as the wire sent it, or null when it is not one. The stamp is
    the field a row cannot be read without: `clock()` over a missing one would
    print "—" where the record's whole order comes from. */
function briefRow(raw: unknown): ScaleDownBriefRow | null {
  if (!raw || typeof raw !== "object") return null;
  const row = raw as Record<string, unknown>;
  if (typeof row.at !== "string" || !row.at.trim()) return null;
  return {
    at: row.at,
    kind: typeof row.kind === "string" ? row.kind : "",
    summary: typeof row.summary === "string" ? row.summary : "",
    // The route stores the facts as newline-joined text; a row that kept them
    // as a list reads the same way, and one that kept neither cites nothing.
    evidence: evidenceLines(row.evidence),
    model: typeof row.model === "string" ? row.model : "",
  };
}

/** One kept scenario as the wire sent it, or null when it is not one. A
    `positions` list it did not carry is empty rather than invented, and every
    figure it did not carry stays null. */
function scenarioRun(raw: unknown): ScaleDownScenarioRun | null {
  if (!raw || typeof raw !== "object") return null;
  const row = raw as Record<string, unknown>;
  if (typeof row.at !== "string" || !row.at.trim()) return null;
  const positions = Array.isArray(row.positions) ? row.positions : [];
  return {
    at: row.at,
    shock_pct: numberOrNull(row.shock_pct),
    symbols: Array.isArray(row.symbols)
      ? row.symbols.filter((symbol): symbol is string => typeof symbol === "string" && symbol.trim() !== "")
      : null,
    total_pnl: numberOrNull(row.total_pnl),
    positions: positions
      .map(scenarioPosition)
      .filter((position): position is ScaleDownScenarioPosition => position !== null),
    assumptions: evidenceLines(row.assumptions),
  };
}

// GET /api/scaledown/briefs — the kept briefs, optionally of one kind. The
// route bounds `limit` to 1..50 and caps `kind` at 20 characters, so the page
// asks within both rather than sending a query it would have to refuse.
export async function getScaleDownBriefs(
  kind?: ScaleDownBriefKind,
  limit = 20,
): Promise<ScaleDownBriefs> {
  const query = `/api/scaledown/briefs?limit=${boundedLimit(limit, 50)}`;
  const body =
    (await api.get<{ items?: unknown }>(kind ? `${query}&kind=${kind}` : query)).data ?? {};
  const items = Array.isArray(body.items) ? body.items : [];
  return {
    items: items.map(briefRow).filter((row): row is ScaleDownBriefRow => row !== null),
  };
}

// GET /api/scaledown/scenarios — the kept scenario runs, newest first. Same
// page bound as the briefs: 1..50 is the route's, and the page's is smaller.
export async function getScaleDownScenarios(limit = 20): Promise<ScaleDownScenarios> {
  const body =
    (
      await api.get<{ items?: unknown }>(
        `/api/scaledown/scenarios?limit=${boundedLimit(limit, 50)}`,
      )
    ).data ?? {};
  const items = Array.isArray(body.items) ? body.items : [];
  return {
    items: items.map(scenarioRun).filter((run): run is ScaleDownScenarioRun => run !== null),
  };
}

/** A kept row list with the one the block already headlines taken out, newest
    first — so a brief the panel prints whole is not printed again as history.

    Exactly ONE entry leaves, like every history above: two rows that share a
    stamp are two readings, and the second stays. A headline with no readable
    stamp removes nothing, because it cannot be matched and a guess would hide
    a row it never stood for. */
export function historyBehind<T extends { at: string }>(
  items: readonly T[] | null | undefined,
  headline: { at?: string | null } | null | undefined,
): T[] {
  const rows = newestFirst(items ?? []);
  const at = typeof headline?.at === "string" ? headline.at.trim() : "";
  if (!at) return rows;
  const match = rows.find((row) => row.at === at) ?? null;
  return withoutHeadline(rows, match, (row) => row.at === at);
}

/* -------------------------------------- what each model cost, and how it scored
|
|   One read that puts the call log beside the eval rows: what a model cost and
|   how fast it answered, beside how well it scored. `scaledown.metrics.
|   quality_by_model` reads both stores `mode=ro` and is emphatic about the
|   difference this file has to keep — a model the call log never saw has
|   `calls: null`, not 0, and one nobody scored has `quality: null`, not a
|   score of nothing. A measured `0` is a real answer and stays 0; only a
|   figure that was never sent is null, and the panel prints "—" for it.
|
|   `models` is the union of the three sources — called, scored, experimented
|   on — so a row may carry any one of them and nothing else. */

/** What a model scored over the eval cases it was run on. A measured `0` is a
    score; `quality: null` on the row is "never scored". */
export interface ScaleDownQualityScore {
  score: number | null;
  cases: number | null;
  schema_ok: number | null;
  exact_ok: number | null;
}

/** What a prompt variant came to when this model was asked to answer it. The
    lab names every model a run scored, so one run counts for each of them. */
export interface ScaleDownQualityExperiment {
  runs: number | null;
  score: number | null;
}

/** One model, as the quality report joins it: its calls and spend (from the
    gateway's log), its latency, its eval score, its experiment score. Every
    figure is nullable, and null means "not measured" — never zero. */
export interface ScaleDownQualityRow {
  model: string;
  calls: number | null;
  errors: number | null;
  cache_hits: number | null;
  tokens: number | null;
  estimated_usd: number | null;
  latency_ms: { p50: number | null; p95: number | null };
  quality: ScaleDownQualityScore | null;
  experiments: ScaleDownQualityExperiment | null;
}

/** GET /api/scaledown/quality — one row per model, sorted by name. An empty
    list is "nothing measured or scored yet", never a failure. */
export interface ScaleDownQuality {
  models: ScaleDownQualityRow[];
}

/** A score block as the wire sent it, or null when it sent none. The object is
    kept even when a figure inside it is missing: `cases` absent says nothing
    about `score`, and nulling the whole block would hide the score it did
    send. */
function qualityScore(raw: unknown): ScaleDownQualityScore | null {
  if (!raw || typeof raw !== "object") return null;
  const score = raw as Record<string, unknown>;
  return {
    score: numberOrNull(score.score),
    cases: numberOrNull(score.cases),
    schema_ok: numberOrNull(score.schema_ok),
    exact_ok: numberOrNull(score.exact_ok),
  };
}

/** An experiment block as the wire sent it, or null when the prompt lab never
    scored this model — which is not the same answer as a score of nothing. */
function qualityExperiment(raw: unknown): ScaleDownQualityExperiment | null {
  if (!raw || typeof raw !== "object") return null;
  const experiment = raw as Record<string, unknown>;
  return {
    runs: numberOrNull(experiment.runs),
    score: numberOrNull(experiment.score),
  };
}

/** One row as the wire sent it, or null when it is not a row. A row that
    cannot be named is kept and printed as "—": it still carries calls and a
    score, and dropping it would shrink the report's evidence. An array is not
    a row, though — it would print as a line of blanks. */
function qualityRow(raw: unknown): ScaleDownQualityRow | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const row = raw as Record<string, unknown>;
  const latency = (
    row.latency_ms && typeof row.latency_ms === "object" ? row.latency_ms : {}
  ) as Record<string, unknown>;
  return {
    model: typeof row.model === "string" ? row.model : "",
    calls: numberOrNull(row.calls),
    errors: numberOrNull(row.errors),
    cache_hits: numberOrNull(row.cache_hits),
    tokens: numberOrNull(row.tokens),
    estimated_usd: numberOrNull(row.estimated_usd),
    latency_ms: { p50: numberOrNull(latency.p50), p95: numberOrNull(latency.p95) },
    quality: qualityScore(row.quality),
    experiments: qualityExperiment(row.experiments),
  };
}

// GET /api/scaledown/quality — cost and latency beside the eval scores. The
// route takes no parameters and answers while ScaleDown is disabled, so there
// is nothing to bound and nothing to guard here.
export async function getScaleDownQuality(): Promise<ScaleDownQuality> {
  const body = (await api.get<{ models?: unknown }>("/api/scaledown/quality")).data ?? {};
  const models = Array.isArray(body.models) ? body.models : [];
  return {
    models: models.map(qualityRow).filter((row): row is ScaleDownQualityRow => row !== null),
  };
}
