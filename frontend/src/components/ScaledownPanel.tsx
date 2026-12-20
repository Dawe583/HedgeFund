import { useEffect, useId, useState, type ReactNode } from "react";
import {
  askScaleDown,
  budgetShare,
  cacheHitRate,
  evalHistory,
  experimentRuns,
  getScaleDownAlerts,
  getScaleDownBrief,
  getScaleDownBriefs,
  getScaleDownDigest,
  getScaleDownEval,
  getScaleDownEvents,
  getScaleDownExperiments,
  getScaleDownFilings,
  getScaleDownMetrics,
  getScaleDownPostmortems,
  getScaleDownQuality,
  getScaleDownResearch,
  getScaleDownResearchRuns,
  getScaleDownScenarios,
  getScaleDownStatus,
  getScaleDownTasks,
  historyBehind,
  latestEvalRun,
  latestNotes,
  latestResearchRun,
  newestFirst,
  researchRunsBehind,
  researchStepCount,
  runExperiment,
  runResearch,
  runScenario,
  scoreFraction,
  searchScaleDownMemory,
  shockPct,
  SHOCK_MAX,
  SHOCK_MIN,
  type ScaleDownAlerts,
  type ScaleDownAsk,
  type ScaleDownBrief,
  type ScaleDownBriefs,
  type ScaleDownBudget,
  type ScaleDownDigest,
  type ScaleDownEval,
  type ScaleDownEvents,
  type ScaleDownExperiments,
  type ScaleDownFilings,
  type ScaleDownMemory,
  type ScaleDownMetrics,
  type ScaleDownPostmortems,
  type ScaleDownQuality,
  type ScaleDownResearch,
  type ScaleDownResearchRuns,
  type ScaleDownScenario,
  type ScaleDownScenarios,
  type ScaleDownStatus,
  type ScaleDownTasks,
} from "../api/scaledown";
import { apiError } from "./apiError";
import { tone } from "./desk/common";
import { NOTE_LIMIT } from "./scaledownNotes";
import { btnClass, cardClass, inputClass, locale, statLabelClass } from "./ui";
import { linkOf } from "./webSources";

/* ScaleDown's paper research, on its own page: whether its task models are
   configured, what the calls cost in time and errors, what the cache saved,
   the tail of what it called, and the notes its loop has written. Beside the
   per-model call split sits the one read that joins cost to quality: what each
   model cost and how fast it answered, next to how well it scored. Above those
   rails sit the desk's own record — the day's digest, the events it logged,
   the post-mortems it wrote and the eval it scored — and one question box that
   asks it to explain itself. Under the digest sit the four things it watches:
   the alerts it raised, the runs of its research loop, the filings and
   earnings it read, and a search of the notes it keeps.

   The three forward-looking surfaces sit above all of them, because they are
   what a reader opens the tab for: the two briefs the desk writes about the
   book, one scenario priced under a shock they type in, and the experiments
   it has scored. Under each brief and under the scenario sit the rows the desk
   KEPT of them — the read-back, newest first, quiet until there is more than
   the one the block already prints. Read-only apart from four boxes: the calls
   leave from the backend's gateway, and the only controls here re-read the
   page, send a question to a route that writes nothing, search an index, or
   ask for one more experiment to be scored. None of them can place an order,
   and no card here draws a button that could.

   Laid out for the Pi's 480×320 kiosk as well as a desk monitor: figures in a
   wrapping band, everything else in stacked rows. There is no table anywhere
   in here, because a table is the one shape that cannot fold — a row needing
   eight columns at 480px either scrolls sideways or clips, and the reader
   cannot tell which.

   Nothing on this page is ever a zero the backend did not measure. A
   percentile over no calls, a spend cap nobody configured, a post-mortem's
   unrecorded PnL, a run's unrecorded step count, a scenario's unrecorded total
   and a brief that was never written are all null upstream, and all print as
   "—" or as one quiet sentence. */

/** The loop moves on its own schedule, but a kiosk left on all day must not
    show the morning's call count at midnight: one quiet re-read a minute
    (nothing spins, nothing is announced) keeps the page current without
    pretending a poll is news. */
const REFRESH_MS = 60_000;

/* How many calls the tail shows. Asked of the route rather than filtered from
   a larger page: the rest are on the backend, and a count of them that this
   page never received is not one it can honestly print. */
const TASK_LIMIT = 8;

/* The lists whose length is the route's to decide. Twenty events is more than
   a screenful, ten post-mortems is a week's writing, and ten of each of the
   watched lists is a glance; all of them scroll rather than clip, so the ask
   is the page's bound and not a guess at how much of the record matters. */
const EVENT_LIMIT = 20;
const POSTMORTEM_LIMIT = 10;
const ALERT_LIMIT = 20;
const FILING_LIMIT = 10;
const RESEARCH_RUN_LIMIT = 10;
/* Ten experiment runs is a variant sweep, not a log: the block answers "which
   variant scored best lately", and the eleventh row would not change it. */
const EXPERIMENT_LIMIT = 10;

/* The read-back under each brief and under the scenario: how many kept rows
   the page prints. The gateway writes a brief on every poll it answers, so the
   store holds far more than a page can read — this is the page's bound, and
   the rest stay on the backend rather than being filtered out of a page that
   never received them. */
const BRIEF_HISTORY_LIMIT = 8;
const SCENARIO_HISTORY_LIMIT = 8;

/* A search of the desk's notes returns ten at most: the tail of a keyword
   search is not what a reader on a 480px screen came for. */
const MEMORY_LIMIT = 10;

const whole = new Intl.NumberFormat(locale, { maximumFractionDigits: 0 });
const decimal = new Intl.NumberFormat(locale, { maximumFractionDigits: 2 });
const usd = new Intl.NumberFormat(locale, {
  style: "currency",
  currency: "USD",
  maximumFractionDigits: 4,
});
const share = new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 0 });
/* A signed figure and a signed amount: the sign is part of the fact, so it is
   printed rather than left to a colour — and zero wears none, because a
   break-even trade is neither a gain nor a miss. */
const signed = new Intl.NumberFormat(locale, { signDisplay: "exceptZero", maximumFractionDigits: 2 });
const signedUsd = new Intl.NumberFormat(locale, {
  style: "currency",
  currency: "USD",
  signDisplay: "exceptZero",
  maximumFractionDigits: 2,
});
const scorePercent = new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 1 });

/** A count, or "—" when nobody reported one. The dash is the point: a figure
    the route did not send is unknown, and a 0 would be a claim it never made. */
function count(value: number | null | undefined): string {
  return typeof value === "number" && Number.isFinite(value) ? whole.format(value) : "—";
}

/** A latency in milliseconds, or "—" when the route reported none. */
function millis(value: number | null | undefined): string {
  return typeof value === "number" && Number.isFinite(value) ? `${whole.format(value)} ms` : "—";
}

/** A count with its noun: "1 error", "2 errors". A row that says "1 errors"
    reads as a template that never met a single one. */
function plural(value: number | null | undefined, noun: string): string {
  const n = typeof value === "number" && Number.isFinite(value) ? value : null;
  return `${count(n)} ${noun}${n === 1 ? "" : "s"}`;
}

/** A span of seconds in the unit a reader would use for it. */
function duration(seconds: number | null | undefined): string {
  if (typeof seconds !== "number" || !Number.isFinite(seconds)) return "—";
  if (seconds >= 3600) return `${decimal.format(seconds / 3600)} h`;
  if (seconds >= 60) return `${whole.format(seconds / 60)} min`;
  return `${whole.format(seconds)} s`;
}

/** A stamp in the reader's clock, including day/month once older than today
    so stale digests and briefs cannot masquerade as fresh runs. */
function clock(iso: string | null | undefined): string {
  if (!iso) return "—";
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return "—";
  const now = new Date();
  const sameDay =
    at.getFullYear() === now.getFullYear() &&
    at.getMonth() === now.getMonth() &&
    at.getDate() === now.getDate();
  return sameDay
    ? at.toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" })
    : at.toLocaleString(locale, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

/** The breaker's state as a reader reads it: the backend's word, with its
    underscore spelled as the hyphen it stands for. */
function breakerWord(state: string | null | undefined): string {
  return state ? state.replace(/_/g, "-") : "—";
}

/** A post-mortem's PnL as recorded, and "—" when it was not: a break-even
    trade prints $0.00 in the neutral tone, because that IS a measurement, and
    an unrecorded one prints a dash because there is none. */
function pnlWords(pnl: number | null | undefined): string {
  return typeof pnl === "number" && Number.isFinite(pnl) ? signedUsd.format(pnl) : "—";
}

/** A score as the share it is scored on, or the number as it stands when it is
    not one — the harness scores accuracy and F1 as fractions of the cases, so
    a figure outside 0..1 is something else and is printed unaltered rather
    than inflated into a percentage. */
function scoreWords(score: number | null | undefined): string {
  const fraction = scoreFraction(score);
  if (fraction != null) return scorePercent.format(fraction);
  return typeof score === "number" && Number.isFinite(score) ? decimal.format(score) : "—";
}

/** An event's impact, as its chip prints it: the value the backend measured
    (a signed number, or its own word) and the tone that agrees with it.

    The chip's text IS the impact, so the colour is never the only signal — a
    reader who cannot separate the two still reads "+0.8", "high" or "—". A
    word wears the neutral tone on purpose: colouring "high" green would claim
    a direction the backend never measured. */
function impactChip(impact: number | string | null | undefined): { label: string; tone: string } {
  if (typeof impact === "number" && Number.isFinite(impact)) {
    return { label: signed.format(impact), tone: tone(impact) };
  }
  if (typeof impact === "string" && impact.trim()) {
    return { label: impact.trim(), tone: "text-ink-soft" };
  }
  return { label: "—", tone: "text-ink-faint" };
}

/** A small bordered chip. Its border follows its text colour, so the two can
    never disagree about which tone the figure is wearing. */
function Chip({ label, tone: chipTone }: { label: string; tone: string }) {
  return (
    <span
      className={
        "rounded-full border border-current px-2 py-0.5 text-[0.6rem] font-medium tracking-wider " + chipTone
      }
    >
      {label}
    </span>
  );
}

/* A severity, in the page's own tones. `tone()` reads a SIGN — a positive
   figure is good news and a negative one is a fall — so a severity is handed
   the negative of its rank: the worse the word, the lower the figure. "medium"
   lands on warn, because a middle band is neither a fall nor a calm.

   The chip's TEXT is always the backend's own word, so the colour is never the
   only signal: a reader who cannot separate two colours still reads "high" or
   "info". And a word the panel has not met keeps the neutral ink — painting it
   would rank it, and the backend never said where it stands. */
const SEVERITY_RANK: Record<string, number> = {
  critical: 3,
  severe: 3,
  high: 3,
  error: 3,
  medium: 2,
  warn: 2,
  warning: 2,
  low: 1,
  info: 1,
  notice: 1,
};

function severityChip(severity: string | null | undefined): { label: string; tone: string } {
  const word = (severity ?? "").trim();
  const rank = SEVERITY_RANK[word.toLowerCase()];
  const chipTone =
    rank === undefined ? "text-ink-soft" : rank >= 3 ? tone(-1) : rank === 2 ? "text-warn" : tone(0);
  return { label: word || "—", tone: chipTone };
}

/** A research run's status as the page paints it: the backend's word, and a
    tone only where the word itself says the run did not finish. Anything else
    keeps the neutral ink — "running" is not a warning and "done" is not a
    gain, so neither is coloured as one. */
function statusTone(status: string | null | undefined): string {
  const word = (status ?? "").trim().toLowerCase();
  return word === "failed" || word === "error" || word === "aborted" ? tone(-1) : "text-ink-soft";
}

/** What one section's read came to: its answer, or the words it failed with.
    Kept apart per section rather than in one page-level error, so the digest
    answering cannot be blanked by the events route failing. */
export interface Feed<T> {
  data: T | null;
  error: string | null;
}

/** The error line a section prints instead of its content, or null when the
    read answered — `??` lets every section read as one expression. */
function feedError(error: string | null): ReactNode {
  return error ? (
    <p role="alert" className="text-sm text-down">
      {error}
    </p>
  ) : null;
}

/** A section's body: the error its read failed with, else its rows, else the
    sentence for a read that has not answered yet. Every one of the four feeds
    settles in exactly these three ways, so they are decided once here. */
function feedBody<T>(feed: Feed<T>, rows: (data: T) => ReactNode): ReactNode {
  return (
    feedError(feed.error) ??
    (feed.data ? rows(feed.data) : <p className="text-sm text-ink-soft">Nothing has been read yet.</p>)
  );
}

/** One figure in the band: its name in small capitals, its value under it. */
function Figure({
  label,
  value,
  note,
  tone,
}: {
  label: string;
  value: string;
  note?: string;
  tone?: string;
}) {
  return (
    <div className="min-w-0 border-t border-rule pt-2">
      <dt className={statLabelClass}>{label}</dt>
      <dd className={"tnum mt-1 text-xl leading-none " + (tone ?? "text-ink")}>{value}</dd>
      {note && <p className="mt-1 text-[0.7rem] leading-snug text-ink-faint">{note}</p>}
    </div>
  );
}

/** A named block of the page, in the ledger's card: a hairline, no shadow. */
function Block({ title, aside, children }: { title: string; aside?: ReactNode; children: ReactNode }) {
  return (
    <section className={cardClass + " min-w-0 p-4"}>
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <h2 className={statLabelClass}>{title}</h2>
        {aside}
      </div>
      {children}
    </section>
  );
}

/** A name and its value on one line, wrapping to two when the window is
    narrow: the shape every one of these facts takes. */
function Fact({ label, value, tone }: { label: string; value: string; tone?: string }) {
  return (
    <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5 border-b border-hair py-1.5 last:border-0">
      <dt className="text-xs text-ink-soft">{label}</dt>
      <dd className={"break-words text-xs font-medium " + (tone ?? "text-ink")}>{value}</dd>
    </div>
  );
}

/** What has been spent today, against whatever cap is configured. Split out
    because the budget is the one block whose shape changes with its own
    answer: no cap is a different sentence from a cap nothing has touched. */
function BudgetRows({ budget }: { budget: ScaleDownBudget }) {
  const spent = budgetShare(budget);
  return (
    <>
      <p className="tnum text-sm text-ink">
        {usd.format(budget.spent_usd)}
        {budget.capped ? (
          <>
            <span className="text-ink-soft"> of </span>
            {usd.format(budget.daily_cap_usd)}
          </>
        ) : (
          <span className="text-ink-soft"> today · no cap configured</span>
        )}
      </p>
      {spent != null && (
        <div className="mt-2">
          <div className="h-2 rounded-sm bg-olive-tint" aria-hidden="true">
            <div
              className={
                "h-2 rounded-sm " + (spent >= 1 ? "bg-down" : spent > 0.7 ? "bg-warn" : "bg-olive")
              }
              style={{ width: `${spent * 100}%` }}
            />
          </div>
          <p className="tnum mt-1 text-xs text-ink-soft">{share.format(spent)} of the daily cap used</p>
        </div>
      )}
      <p className="mt-2 break-words text-xs text-ink-faint">
        <span className="tnum">{plural(budget.calls_today, "call")}</span> ·{" "}
        <span className="tnum">{plural(budget.tokens_today, "token")}</span> today
        {budget.usd_per_1k_tokens > 0 ? (
          <> · {usd.format(budget.usd_per_1k_tokens)} per 1k tokens</>
        ) : budget.spent_usd > 0 ? null : (
          /* A caveat about the accounting, not about the number: with no rate
             set, `spent_usd` is 0 because nothing is being priced. */
          <> · no per-token rate configured, so spend is recorded as zero</>
        )}
      </p>
      {budget.over_budget && (
        <p className="mt-1 text-xs font-medium text-down">
          Today's cap is spent. The gateway refuses further calls until the day turns.
        </p>
      )}
    </>
  );
}

/** Each model's cost and speed beside its two scores, stacked like "By model":
    a row here needs six facts, and a table is the one shape that cannot fold —
    at 480px it either scrolls sideways or clips, and the reader cannot tell
    which.

    Every figure is printed as the report sent it. A model the call log never
    saw has no calls and no spend, and one nobody scored has no score; all
    three print "—", because a 0 there would be a measurement the report never
    made. A score of 0 that it DID measure prints 0%, and a spend of 0 prints
    $0.00 — the two answers are different, and only one of them is quiet. */
function QualityRows({ quality }: { quality: ScaleDownQuality }) {
  if (quality.models.length === 0) {
    return <p className="text-sm text-ink-soft">No model has been called or scored yet.</p>;
  }
  return (
    <ul aria-label="ScaleDown quality vs cost" className="divide-y divide-hair">
      {quality.models.map((row, i) => (
        <li key={`${row.model}-${i}`} className="py-1.5 first:pt-0 last:pb-0">
          <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5">
            <p className="break-words text-sm font-medium text-ink">{row.model || "—"}</p>
            <p className="tnum text-xs text-ink-soft">p50 {millis(row.latency_ms?.p50)}</p>
          </div>
          <p className="tnum text-xs text-ink-soft">
            {row.calls == null ? "—" : plural(row.calls, "call")}
            <span aria-hidden="true"> · </span>
            {row.estimated_usd == null ? "—" : usd.format(row.estimated_usd)}
          </p>
          <p className="tnum text-xs text-ink-soft">
            eval {scoreWords(row.quality?.score)}
            <span aria-hidden="true"> · </span>
            experiment {scoreWords(row.experiments?.score)}
          </p>
        </li>
      ))}
    </ul>
  );
}

/** The day's digest: what the desk wrote down, newest line first. */
function DigestRows({ digest }: { digest: ScaleDownDigest }) {
  const items = newestFirst(digest.items ?? []);
  if (items.length === 0) {
    return <p className="text-sm text-ink-soft">The digest has nothing to report yet.</p>;
  }
  return (
    /* A named, focusable scroll box: a digest line is a paragraph, the block
       stays short, and a keyboard can still reach every line of it. */
    <ul aria-label="ScaleDown daily digest" tabIndex={0} className="max-h-64 space-y-2 overflow-y-auto">
      {items.map((item, i) => (
        <li key={`${item.at}-${i}`} className="border-t border-hair pt-2 first:border-0 first:pt-0">
          <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
            <span className="tnum text-xs text-ink-faint">{clock(item.at)}</span>
            <span className="break-words text-sm font-medium text-ink">{item.title || "—"}</span>
          </div>
          {item.summary && (
            <p className="mt-0.5 max-w-[76ch] whitespace-pre-line break-words text-xs text-ink-soft">
              {item.summary}
            </p>
          )}
        </li>
      ))}
    </ul>
  );
}

/** The events the desk logged, each with its impact as a chip. */
function EventRows({ events }: { events: ScaleDownEvents }) {
  const rows = events.events ?? [];
  if (rows.length === 0) {
    return <p className="text-sm text-ink-soft">The desk has logged no events yet.</p>;
  }
  return (
    <ul aria-label="ScaleDown events" tabIndex={0} className="max-h-64 space-y-2 overflow-y-auto">
      {rows.map((event, i) => {
        const chip = impactChip(event.impact);
        return (
          <li key={`${event.at}-${i}`} className="border-t border-hair pt-2 first:border-0 first:pt-0">
            <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
              <span className="tnum text-xs text-ink-faint">{clock(event.at)}</span>
              {event.kind && (
                <span className="text-[0.6rem] uppercase tracking-[0.14em] text-ink-soft">{event.kind}</span>
              )}
              {event.symbol && <span className="break-all text-sm font-medium text-ink">{event.symbol}</span>}
              <Chip label={chip.label} tone={chip.tone} />
            </div>
            {event.title && <p className="mt-0.5 break-words text-sm text-ink">{event.title}</p>}
            {event.summary && (
              <p className="mt-0.5 whitespace-pre-line break-words text-xs text-ink-soft">{event.summary}</p>
            )}
          </li>
        );
      })}
    </ul>
  );
}

/** The write-ups of closed paper trades: who traded what, what it made, and
    what it taught. The PnL is the one figure a reader scans for, so it sits at
    the end of the row's first line, in tabular type, wearing its own sign. */
function PostmortemRows({ postmortems }: { postmortems: ScaleDownPostmortems }) {
  const rows = postmortems.items ?? [];
  if (rows.length === 0) {
    return <p className="text-sm text-ink-soft">No post-mortems written yet.</p>;
  }
  return (
    <ul aria-label="ScaleDown post-mortems" tabIndex={0} className="max-h-64 space-y-2 overflow-y-auto">
      {rows.map((row, i) => (
        <li key={`${row.at}-${i}`} className="border-t border-hair pt-2 first:border-0 first:pt-0">
          <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5">
            <div className="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-0.5">
              <span className="tnum text-xs text-ink-faint">{clock(row.at)}</span>
              {row.bot && <span className="break-words text-sm font-medium text-ink">{row.bot}</span>}
              {row.symbol && <span className="break-all text-xs text-ink-soft">{row.symbol}</span>}
            </div>
            <span className={"tnum text-sm font-medium " + tone(row.pnl)}>{pnlWords(row.pnl)}</span>
          </div>
          {row.summary && (
            <p className="mt-0.5 whitespace-pre-line break-words text-xs text-ink-soft">{row.summary}</p>
          )}
          {row.lessons && (
            <p className="mt-1 whitespace-pre-line break-words text-xs text-ink-soft">
              <span className="font-medium text-ink">Lessons </span>
              {row.lessons}
            </p>
          )}
        </li>
      ))}
    </ul>
  );
}

/** The eval: the newest run's score and case count as figures, then the runs
    behind it. The headlined run is left out of the history below, so the same
    run is never printed twice in one block. */
function EvalRows({ evaluation }: { evaluation: ScaleDownEval }) {
  const latest = latestEvalRun(evaluation);
  const history = evalHistory(evaluation);
  if (!latest) {
    return <p className="text-sm text-ink-soft">No eval run has been recorded.</p>;
  }
  const when = clock(latest.at);
  return (
    <>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-2">
        <Figure label="Score" value={scoreWords(latest.score)} />
        <Figure label="Cases" value={count(latest.cases)} />
      </dl>
      <p className="mt-2 break-words text-xs text-ink-faint">
        {latest.model ? latest.model : "No model named"}
        {when !== "—" && (
          <>
            <span aria-hidden="true"> · </span>
            {when}
          </>
        )}
      </p>
      {history.length > 0 && (
        <ul aria-label="Earlier eval runs" tabIndex={0} className="mt-2 max-h-48 space-y-1 overflow-y-auto">
          {history.map((run, i) => (
            <li
              key={`${run.at}-${i}`}
              className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5 border-t border-hair py-1 first:border-0 first:pt-0"
            >
              <span className="min-w-0 break-words text-xs text-ink-soft">
                <span className="tnum text-ink-faint">{clock(run.at)}</span>
                {run.model && (
                  <>
                    <span aria-hidden="true"> · </span>
                    {run.model}
                  </>
                )}
              </span>
              <span className="tnum text-xs text-ink-soft">
                {scoreWords(run.score)}
                {typeof run.cases === "number" && Number.isFinite(run.cases) && (
                  <>
                    <span aria-hidden="true"> · </span>
                    {plural(run.cases, "case")}
                  </>
                )}
              </span>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

/** What the desk flagged, each with its severity as a chip. The chip's label
    is the backend's word and the tone only agrees with it, so nothing here is
    told by colour alone. */
function AlertRows({ alerts }: { alerts: ScaleDownAlerts }) {
  const rows = alerts.alerts ?? [];
  if (rows.length === 0) {
    return <p className="text-sm text-ink-soft">The desk has raised no alerts.</p>;
  }
  return (
    <ul aria-label="ScaleDown alerts" tabIndex={0} className="max-h-64 space-y-2 overflow-y-auto">
      {rows.map((alert, i) => {
        const chip = severityChip(alert.severity);
        return (
          <li key={`${alert.at}-${i}`} className="border-t border-hair pt-2 first:border-0 first:pt-0">
            <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
              <span className="tnum text-xs text-ink-faint">{clock(alert.at)}</span>
              <Chip label={chip.label} tone={chip.tone} />
              {alert.kind && (
                <span className="text-[0.6rem] uppercase tracking-[0.14em] text-ink-soft">{alert.kind}</span>
              )}
              {alert.symbol && <span className="break-all text-sm font-medium text-ink">{alert.symbol}</span>}
            </div>
            {alert.title && <p className="mt-0.5 break-words text-sm text-ink">{alert.title}</p>}
            {alert.summary && (
              <p className="mt-0.5 whitespace-pre-line break-words text-xs text-ink-soft">{alert.summary}</p>
            )}
          </li>
        );
      })}
    </ul>
  );
}

/** The filings and earnings the desk has read. A title is a link only when the
    address behind it is a web one — `linkOf` refuses everything else, so a
    `javascript:` address prints as plain text — and the site it goes to is
    named beside it, because a press that leaves the page should say where to. */
function FilingRows({ filings }: { filings: ScaleDownFilings }) {
  const rows = filings.items ?? [];
  if (rows.length === 0) {
    return <p className="text-sm text-ink-soft">The desk has read no filings or earnings yet.</p>;
  }
  return (
    <ul aria-label="ScaleDown filings" tabIndex={0} className="max-h-64 space-y-2 overflow-y-auto">
      {rows.map((filing, i) => {
        const link = filing.url ? linkOf({ url: filing.url, title: filing.title ?? "" }) : null;
        return (
          <li key={`${filing.at}-${i}`} className="border-t border-hair pt-2 first:border-0 first:pt-0">
            <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
              <span className="tnum text-xs text-ink-faint">{clock(filing.at)}</span>
              {filing.kind && (
                <span className="text-[0.6rem] uppercase tracking-[0.14em] text-ink-soft">{filing.kind}</span>
              )}
              {filing.symbol && <span className="break-all text-sm font-medium text-ink">{filing.symbol}</span>}
            </div>
            {link ? (
              <p className="mt-0.5 break-words text-sm">
                <a
                  href={link.href}
                  target="_blank"
                  rel="noreferrer"
                  className="text-olive underline underline-offset-2 hover:text-olive-deep"
                >
                  {link.label}
                </a>{" "}
                <span className="text-xs text-ink-faint">{link.host}</span>
              </p>
            ) : (
              filing.title && <p className="mt-0.5 break-words text-sm text-ink">{filing.title}</p>
            )}
            {filing.summary && (
              <p className="mt-0.5 whitespace-pre-line break-words text-xs text-ink-soft">{filing.summary}</p>
            )}
          </li>
        );
      })}
    </ul>
  );
}

/** The research loop's runs: the newest as a headline with its status and how
    many steps it took, then the ones behind it. The headlined run is left out
    of the list below, so the same run is never printed twice in one block. */
function ResearchRunRows({ research }: { research: ScaleDownResearchRuns }) {
  const latest = latestResearchRun(research);
  const behind = researchRunsBehind(research);
  if (!latest) {
    return <p className="text-sm text-ink-soft">The research loop has run nothing yet.</p>;
  }
  return (
    <>
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <span className="tnum text-xs text-ink-faint">{clock(latest.at)}</span>
        <Chip label={latest.status || "—"} tone={statusTone(latest.status)} />
        <span className="tnum text-xs text-ink-soft">{plural(researchStepCount(latest.steps), "step")}</span>
      </div>
      <p className="mt-1 break-words text-sm text-ink">{latest.question || "—"}</p>
      {latest.summary && (
        <p className="mt-0.5 whitespace-pre-line break-words text-xs text-ink-soft">{latest.summary}</p>
      )}
      {behind.length > 0 && (
        <ul aria-label="Earlier research runs" tabIndex={0} className="mt-2 max-h-48 space-y-1 overflow-y-auto">
          {behind.map((run, i) => (
            <li
              key={`${run.at}-${i}`}
              className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5 border-t border-hair py-1 first:border-0 first:pt-0"
            >
              <span className="min-w-0 break-words text-xs text-ink-soft">
                <span className="tnum text-ink-faint">{clock(run.at)}</span>
                <span aria-hidden="true"> · </span>
                {run.question || "—"}
              </span>
              <span className="tnum text-xs text-ink-soft">
                <span className={statusTone(run.status)}>{run.status || "—"}</span>
                <span aria-hidden="true"> · </span>
                {plural(researchStepCount(run.steps), "step")}
              </span>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

/** One bounded plan->read->critique research run. Read-only tools only; no order path. */
function ScaledownResearchForm({ enabled, onRan }: { enabled: boolean | null; onRan: () => void }) {
  const id = useId();
  const [question, setQuestion] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const off = enabled === false;
  const blank = question.trim().length === 0;

  async function submit() {
    const asked = question.trim();
    if (!asked || off || busy) return;
    setBusy(true);
    setError(null);
    try {
      await runResearch(asked);
      setQuestion("");
      onRan();
    } catch (failure) {
      setError(apiError(failure, "The research run failed."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        void submit();
      }}
      className="space-y-2 border-b border-hair pb-3"
    >
      <label htmlFor={id} className="sr-only">
        Research question
      </label>
      <div className="flex items-center gap-x-2">
        <input
          id={id}
          type="text"
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
          disabled={off}
          autoComplete="off"
          placeholder="e.g. Does BTC funding support carry?"
          className={inputClass + " min-w-0 flex-1"}
        />
        <button type="submit" disabled={off || busy || blank} className={btnClass + " shrink-0"}>
          {busy ? "Running…" : "Run"}
        </button>
      </div>
      {off && (
        <p className="text-xs text-warn">
          Model access is off, so the research loop cannot start a new run.
        </p>
      )}
      {error && (
        <p role="alert" className="text-sm text-down">
          {error}
        </p>
      )}
    </form>
  );
}

/** One memory hit: what the file is called, where it lives, how well it scored
    and the lines around the match. The score prints as the share it is scored
    on when it is one, and as the number it is when it is not — the same rule
    the eval's score follows, so two figures of the same name read alike. */
function MemoryRows({ memory }: { memory: ScaleDownMemory }) {
  const rows = memory.results ?? [];
  if (rows.length === 0) {
    // One quiet sentence, not an empty list: a search that matched nothing has
    // nothing to count, and saying it twice is the only spam on this page.
    return (
      <p className="break-words text-sm text-ink-soft">
        Nothing in memory matched “{memory.query?.trim() || "that"}”.
      </p>
    );
  }
  return (
    <ul aria-label="ScaleDown memory results" tabIndex={0} className="max-h-64 space-y-2 overflow-y-auto">
      {rows.map((hit, i) => (
        <li key={`${hit.path}-${i}`} className="border-t border-hair pt-2 first:border-0 first:pt-0">
          <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5">
            <span className="min-w-0 break-words text-sm font-medium text-ink">{hit.title || hit.path || "—"}</span>
            <span className="tnum text-xs text-ink-soft">{scoreWords(hit.score)}</span>
          </div>
          {hit.path && <p className="mt-0.5 break-all text-xs text-ink-faint">{hit.path}</p>}
          {hit.snippet && (
            <p className="mt-0.5 whitespace-pre-line break-words text-xs text-ink-soft">{hit.snippet}</p>
          )}
        </li>
      ))}
    </ul>
  );
}

/** The memory search: one line to type in, one word to send it, and the hits
    under the same card. Nothing is read until the reader asks, and nothing is
    optimistic — the button is disabled while a search is in flight and while
    the box is empty. A failed search keeps the words in the box, so Retry
    resends that search rather than asking the reader to type it again. */
export function ScaledownMemoryView({
  query,
  feed,
  busy,
  onQuery,
  onSearch,
}: {
  query: string;
  /** The last search's answer or the words it failed with; null data with no
      error means no search has been sent yet. */
  feed: Feed<ScaleDownMemory>;
  busy: boolean;
  onQuery: (query: string) => void;
  onSearch: () => void;
}) {
  const id = useId();
  const blank = query.trim().length === 0;
  return (
    <form
      role="search"
      onSubmit={(event) => {
        event.preventDefault();
        if (!busy && !blank) onSearch();
      }}
      className="space-y-2"
    >
      {/* The card's heading names the section, so the field's label is only
          for a screen reader. */}
      <label htmlFor={id} className="sr-only">
        Search the desk's memory
      </label>
      <div className="flex items-center gap-x-2">
        <input
          id={id}
          type="search"
          value={query}
          onChange={(event) => onQuery(event.target.value)}
          autoComplete="off"
          placeholder="e.g. basis trade"
          className={inputClass + " min-w-0 flex-1"}
        />
        <button type="submit" disabled={busy || blank} className={btnClass + " shrink-0"}>
          {busy ? "Searching…" : "Search"}
        </button>
      </div>

      {feed.error ? (
        <div className="space-y-1">
          <p role="alert" className="text-sm text-down">
            {feed.error}
          </p>
          <button
            type="button"
            onClick={onSearch}
            disabled={busy || blank}
            className="rounded-sm border border-rule px-3 py-1 text-xs font-medium text-ink-soft transition hover:border-olive hover:text-olive disabled:opacity-50"
          >
            Retry
          </button>
        </div>
      ) : feed.data ? (
        <MemoryRows memory={feed.data} />
      ) : busy ? null : (
        <p className="text-sm text-ink-soft">Search the notes the desk keeps. Nothing is read until you ask.</p>
      )}
    </form>
  );
}

/** The memory search with its own state: the reader's words survive a failed
    search, and a new search clears the old hits rather than leaving the last
    answer standing under a different question.

    Exported so the render test can type into it and press Search, the way a
    reader does — the box's wiring to its route is the thing worth pinning, and
    only the whole box has it. */
export function ScaledownMemory() {
  const [query, setQuery] = useState("");
  const [feed, setFeed] = useState<Feed<ScaleDownMemory>>({ data: null, error: null });
  const [busy, setBusy] = useState(false);

  async function search() {
    const asked = query.trim();
    if (!asked || busy) return;
    setBusy(true);
    setFeed({ data: null, error: null });
    try {
      setFeed({ data: await searchScaleDownMemory(asked, MEMORY_LIMIT), error: null });
    } catch (failure) {
      setFeed({ data: null, error: apiError(failure, "The desk did not answer the search.") });
    } finally {
      setBusy(false);
    }
  }

  return (
    <ScaledownMemoryView
      query={query}
      feed={feed}
      busy={busy}
      onQuery={setQuery}
      onSearch={() => void search()}
    />
  );
}

/** The question box, the answer and the evidence it stands on.

    Its own small form rather than a section of prose: one line to type in, one
    word to send it, and the answer under the same card. Nothing here is
    optimistic — the button is disabled while a question is in flight, while
    the box is empty, and while the status route says model access is off (a
    press that cannot be answered is worse than one that is refused) — and a
    failed ask keeps the question in the box, so Retry resends that one rather
    than asking the reader to type it again. */
export function ScaledownAskView({
  enabled,
  question,
  answer,
  error,
  busy,
  onQuestion,
  onAsk,
}: {
  /** `status.enabled` when the status route answered, null when it did not:
      only a positive "off" disables the box, never a failed read. */
  enabled: boolean | null;
  question: string;
  answer: ScaleDownAsk | null;
  error: string | null;
  busy: boolean;
  onQuestion: (question: string) => void;
  onAsk: () => void;
}) {
  const id = useId();
  const blank = question.trim().length === 0;
  const off = enabled === false;
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        if (!off && !busy && !blank) onAsk();
      }}
      className="space-y-2"
    >
      {/* The card's own heading names the section, so the field's label is
          only for a screen reader: two visible small-caps lines saying "Ask"
          and "Ask the desk" would be the same sentence twice. */}
      <label htmlFor={id} className="sr-only">
        Your question
      </label>
      <div className="flex items-center gap-x-2">
        <input
          id={id}
          type="text"
          value={question}
          onChange={(event) => onQuestion(event.target.value)}
          disabled={off}
          autoComplete="off"
          placeholder="e.g. What did today cost?"
          className={inputClass + " min-w-0 flex-1"}
        />
        <button type="submit" disabled={off || busy || blank} className={btnClass + " shrink-0"}>
          {busy ? "Asking…" : "Ask"}
        </button>
      </div>

      {off && (
        <p className="text-xs text-warn">
          Model access is off, so the desk cannot answer. The question stays in the box for when it is back.
        </p>
      )}

      {error && (
        <div className="space-y-1">
          <p role="alert" className="text-sm text-down">
            {error}
          </p>
          <button
            type="button"
            onClick={onAsk}
            disabled={busy || blank}
            className="rounded-sm border border-rule px-3 py-1 text-xs font-medium text-ink-soft transition hover:border-olive hover:text-olive disabled:opacity-50"
          >
            Retry
          </button>
        </div>
      )}

      {answer && (
        <div className="space-y-1 border-t border-hair pt-2">
          <p className="whitespace-pre-line break-words text-sm text-ink">
            {answer.answer ?? "The desk returned no answer."}
          </p>
          {/* Only a real answer can be missing its evidence: an answer the
              route did not write has nothing to cite, and saying so twice
              would read as two failures. */}
          {answer.answer != null &&
            (answer.evidence.length > 0 ? (
              <ul aria-label="Answer evidence" className="list-disc space-y-0.5 pl-4 text-xs text-ink-soft">
                {answer.evidence.map((line, i) => (
                  <li key={i} className="break-words">
                    {line}
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-xs text-ink-faint">No evidence was cited.</p>
            ))}
        </div>
      )}
    </form>
  );
}

/** The ask box with its own state. A question is the reader's, so it survives
    a refusal; an answer replaces the one before it, so the block never shows
    two answers to two different questions at once. */
function ScaledownAsk({ enabled }: { enabled: boolean | null }) {
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<ScaleDownAsk | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function ask() {
    const asked = question.trim();
    if (!asked || busy) return;
    setBusy(true);
    setError(null);
    try {
      setAnswer(await askScaleDown(asked));
    } catch (failure) {
      // A refusal is not an answer: the old one goes, so nothing stands in
      // for the question that just failed.
      setAnswer(null);
      setError(
        failure instanceof Error && failure.message
          ? failure.message
          : "The desk did not answer the question.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <ScaledownAskView
      enabled={enabled}
      question={question}
      answer={answer}
      error={error}
      busy={busy}
      onQuestion={setQuestion}
      onAsk={() => void ask()}
    />
  );
}

/** One brief: what the desk made of the book, and the lines it stands on. A
    brief with neither a summary nor a citation has nothing to read, and says
    so once rather than drawing a card of blank paper. */
function BriefRows({ brief }: { brief: ScaleDownBrief }) {
  const summary = brief.summary.trim();
  if (!summary && brief.evidence.length === 0) {
    return <p className="text-sm text-ink-soft">The desk has not written this brief yet.</p>;
  }
  return (
    <>
      {summary ? (
        <p className="max-w-[76ch] whitespace-pre-line break-words text-sm text-ink">{summary}</p>
      ) : (
        <p className="text-sm text-ink-soft">The desk wrote no summary.</p>
      )}
      {brief.evidence.length > 0 ? (
        <ul aria-label="Brief evidence" className="mt-1 list-disc space-y-0.5 pl-4 text-xs text-ink-soft">
          {brief.evidence.map((line, i) => (
            <li key={i} className="break-words">
              {line}
            </li>
          ))}
        </ul>
      ) : (
        <p className="mt-1 text-xs text-ink-faint">No evidence was cited.</p>
      )}
    </>
  );
}

/** The briefs the desk has kept, under the one it headlines: a stamp, who
    wrote it, and the first lines of what it said. The row the block already
    prints whole is taken out, so the same reading is never printed twice.

    Quiet when the store holds nothing but that one brief — a first brief is
    not a history yet, and a heading over an empty list would be a promise the
    panel cannot keep. A failed read keeps the page's rule and says so in the
    backend's words, because silence would read as "nothing was kept". */
function BriefHistory({ feed, headline }: { feed: Feed<ScaleDownBriefs>; headline: ScaleDownBrief | null }) {
  if (feed.error) {
    return (
      <p role="alert" className="mt-2 text-xs text-down">
        {feed.error}
      </p>
    );
  }
  const rows = historyBehind(feed.data?.items ?? [], headline);
  if (rows.length === 0) return null;
  return (
    <div className="mt-2 border-t border-hair pt-2">
      <p className={statLabelClass}>Kept briefs</p>
      <ul aria-label="Kept briefs" className="mt-1 divide-y divide-hair">
        {rows.map((row, i) => (
          <li key={`${row.at}-${i}`} className="py-1 first:pt-0 last:pb-0">
            <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5">
              <span className="tnum text-xs text-ink-faint">{clock(row.at)}</span>
              <span className="tnum text-xs text-ink-soft">{row.model || "—"}</span>
            </div>
            <p className="mt-0.5 line-clamp-2 max-w-[76ch] break-words text-xs text-ink-soft">
              {row.summary.trim() || "—"}
            </p>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** A scenario's shock as the page prints it: the sign is part of the fact, so
    it is printed rather than left to the word "shock" beside it. */
function shockWords(shock: number | null | undefined): string {
  return typeof shock === "number" && Number.isFinite(shock) ? `${signed.format(shock)}%` : "—";
}

/** A KEPT scenario's shock, printed as the percentage it was asked for. The
    store keeps the fraction of notional (`scenario.MIN_SHOCK` is −0.5, i.e.
    −50%), so a kept row is scaled once here rather than printed as a fraction
    a reader would read as a percent. The route's own ±0.5 bound is the ±50%
    the box above accepts, which is why the two blocks agree. */
function storedShockWords(shock: number | null | undefined): string {
  return typeof shock === "number" && Number.isFinite(shock) ? shockWords(shock * 100) : "—";
}

/** A position's notional, and "—" when the route priced none. Unsigned on
    purpose: the notional is a size, and its direction is the `side` beside it. */
function notionalWords(notional: number | null | undefined): string {
  return typeof notional === "number" && Number.isFinite(notional) ? usd.format(notional) : "—";
}

/** The scenario runs the desk has kept, under the one this page just priced:
    when it was run, the shock it assumed, what it came to, and how many
    positions it priced. The run the card above is already showing is taken
    out, so one projection is never printed twice.

    Quiet when the store holds nothing else, and never a control: these are
    projections the desk wrote down, and no row here can place an order. */
function ScenarioHistory({
  feed,
  headline,
}: {
  feed: Feed<ScaleDownScenarios>;
  headline: ScaleDownScenario | null;
}) {
  if (feed.error) {
    return (
      <p role="alert" className="mt-2 text-xs text-down">
        {feed.error}
      </p>
    );
  }
  const rows = historyBehind(feed.data?.items ?? [], headline);
  if (rows.length === 0) return null;
  return (
    <div className="mt-2 border-t border-hair pt-2">
      <p className={statLabelClass}>Kept scenarios</p>
      <ul aria-label="Kept scenarios" className="mt-1 divide-y divide-hair">
        {rows.map((row, i) => (
          <li
            key={`${row.at}-${i}`}
            className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5 py-1 first:pt-0 last:pb-0"
          >
            <span className="tnum text-xs text-ink-faint">{clock(row.at)}</span>
            <span className="tnum text-xs text-ink-soft">{storedShockWords(row.shock_pct)}</span>
            <span className={"tnum text-xs font-medium " + tone(row.total_pnl)}>
              {pnlWords(row.total_pnl)}
            </span>
            <span className="tnum text-xs text-ink-faint">{plural(row.positions.length, "position")}</span>
            {row.symbols && row.symbols.length > 0 && (
              <span className="break-all text-xs text-ink-faint">{row.symbols.join(", ")}</span>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}

/** The scenario: one shock typed in, the book re-priced under it, and what the
    pricing assumed. Its own form rather than a section of prose, like the ask
    box — one line to type in, one word to price it, and the answer under the
    same card.

    Nothing here is optimistic: the button is disabled while a scenario is in
    flight, while the box is empty, and while the figure is outside the ±50%
    span the route accepts (a press that cannot be answered is worse than one
    that is disabled with a reason). A failed scenario keeps the shock in the
    box, so Retry re-prices that one rather than asking for it again.

    The total is the one figure a reader scans for, so it is the largest thing
    in the card and it wears its own sign and tone. No control here can place
    an order: the scenario is a projection over the paper book, and the card
    says so in as many words. */
export function ScaledownScenarioView({
  shock,
  scenario,
  history,
  error,
  busy,
  onShock,
  onRun,
}: {
  /** The box's text, kept as typed: "−" alone is a halfway state a reader is
      allowed to sit in, and parsing it into a number on every keystroke would
      fight them. */
  shock: string;
  scenario: ScaleDownScenario | null;
  /** The runs the simulator kept, read with the rest of the page. Read-only:
      the list under the card says what the desk has already priced, and no row
      of it can ask for anything. */
  history: Feed<ScaleDownScenarios>;
  error: string | null;
  busy: boolean;
  onShock: (shock: string) => void;
  onRun: () => void;
}) {
  const id = useId();
  const value = shockPct(shock);
  const typed = shock.trim().length > 0;
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        if (!busy && value != null) onRun();
      }}
      className="space-y-2"
    >
      <label htmlFor={id} className={statLabelClass}>
        Shock
      </label>
      <div className="flex items-center gap-x-2">
        <input
          id={id}
          type="number"
          inputMode="decimal"
          min={SHOCK_MIN}
          max={SHOCK_MAX}
          step="0.1"
          value={shock}
          onChange={(event) => onShock(event.target.value)}
          disabled={busy}
          placeholder="e.g. -10"
          className={inputClass + " tnum min-w-0 flex-1"}
        />
        <span aria-hidden="true" className="text-sm text-ink-soft">
          %
        </span>
        <button type="submit" disabled={busy || value == null} className={btnClass + " shrink-0"}>
          {busy ? "Pricing…" : "Price"}
        </button>
      </div>

      {/* The span is said once, under the box, whether or not it is broken:
          the reader needs it before they type, not after the route refuses. */}
      <p className="text-xs text-ink-faint">
        From {signed.format(SHOCK_MIN)}% to {SHOCK_MAX}%. The book is re-priced, not traded — no order is
        placed.
      </p>
      {typed && value == null && (
        <p className="text-xs text-warn">
          A shock is a percentage between {signed.format(SHOCK_MIN)} and {SHOCK_MAX}.
        </p>
      )}

      {error && (
        <div className="space-y-1">
          <p role="alert" className="text-sm text-down">
            {error}
          </p>
          <button
            type="button"
            onClick={onRun}
            disabled={busy || value == null}
            className="rounded-sm border border-rule px-3 py-1 text-xs font-medium text-ink-soft transition hover:border-olive hover:text-olive disabled:opacity-50"
          >
            Retry
          </button>
        </div>
      )}

      {scenario && (
        <div className="space-y-2 border-t border-hair pt-2">
          <dl className="grid grid-cols-2 gap-x-4 gap-y-2">
            <Figure
              label="Total P&L"
              value={pnlWords(scenario.total_pnl)}
              tone={tone(scenario.total_pnl)}
            />
            <Figure label="Shock" value={shockWords(scenario.shock_pct)} />
          </dl>

          {scenario.positions.length === 0 ? (
            <p className="text-sm text-ink-soft">No position was in the book to price.</p>
          ) : (
            /* A named, focusable scroll box: a book is longer than a card, and
               a keyboard can still reach every row of it. */
            <ul aria-label="Scenario positions" tabIndex={0} className="max-h-56 space-y-1 overflow-y-auto">
              {scenario.positions.map((position, i) => (
                <li
                  key={`${position.symbol}-${i}`}
                  className="border-t border-hair pt-1.5 first:border-0 first:pt-0"
                >
                  <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5">
                    <span className="min-w-0 break-all text-sm font-medium text-ink">
                      {position.symbol || "—"}
                    </span>
                    <span className={"tnum text-sm font-medium " + tone(position.pnl)}>
                      {pnlWords(position.pnl)}
                    </span>
                  </div>
                  <p className="tnum text-xs text-ink-soft">
                    {position.side || "—"}
                    <span aria-hidden="true"> · </span>
                    {notionalWords(position.notional)} notional
                  </p>
                </li>
              ))}
            </ul>
          )}

          {scenario.assumptions.length > 0 ? (
            <div>
              <p className={statLabelClass}>Assumes</p>
              <ul
                aria-label="Scenario assumptions"
                className="mt-1 list-disc space-y-0.5 pl-4 text-xs text-ink-soft"
              >
                {scenario.assumptions.map((line, i) => (
                  <li key={i} className="break-words">
                    {line}
                  </li>
                ))}
              </ul>
            </div>
          ) : (
            <p className="text-xs text-ink-faint">The route stated no assumptions.</p>
          )}
        </div>
      )}

      {/* The desk's own record of what it has priced, under the projection this
          page just asked for. Read-only and quiet when there is nothing else. */}
      <ScenarioHistory feed={history} headline={scenario} />
    </form>
  );
}

/** The scenario with its own state: the shock survives a refusal, and a new
    price replaces the one before it so the card never shows two projections of
    two different shocks at once. The kept runs come from the page's own read,
    so a price that just answered is printed once — in the card, not again in
    the history under it. */
export function ScaledownScenario({ history }: { history: Feed<ScaleDownScenarios> }) {
  const [shock, setShock] = useState("");
  const [scenario, setScenario] = useState<ScaleDownScenario | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function price() {
    const asked = shockPct(shock);
    if (asked == null || busy) return;
    setBusy(true);
    setError(null);
    try {
      setScenario(await runScenario(asked));
    } catch (failure) {
      // A refusal is not a projection: the old one goes, so nothing stands in
      // for the shock that just failed.
      setScenario(null);
      setError(apiError(failure, "The desk did not price the scenario."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <ScaledownScenarioView
      shock={shock}
      scenario={scenario}
      history={history}
      error={error}
      busy={busy}
      onShock={setShock}
      onRun={() => void price()}
    />
  );
}

/** One experiment run: the variant it tried, and the score it earned over how
    many cases. The variant leads, because the variant is the question. */
function ExperimentRows({ experiments }: { experiments: ScaleDownExperiments }) {
  const runs = experimentRuns(experiments);
  if (runs.length === 0) {
    return <p className="text-sm text-ink-soft">No experiment has been run yet.</p>;
  }
  return (
    <ul aria-label="ScaleDown experiments" tabIndex={0} className="max-h-64 space-y-1 overflow-y-auto">
      {runs.map((run, i) => (
        <li
          key={`${run.at}-${i}`}
          className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5 border-t border-hair py-1 first:border-0 first:pt-0"
        >
          <span className="min-w-0 break-words text-xs text-ink-soft">
            <span className="tnum text-ink-faint">{clock(run.at)}</span>
            <span aria-hidden="true"> · </span>
            <span className="break-words text-sm font-medium text-ink">{run.variant || "—"}</span>
            {run.model && (
              <>
                <span aria-hidden="true"> · </span>
                {run.model}
              </>
            )}
          </span>
          <span className="tnum text-xs text-ink-soft">
            {scoreWords(run.score)}
            <span aria-hidden="true"> · </span>
            {plural(run.cases, "case")}
          </span>
        </li>
      ))}
    </ul>
  );
}

/** The experiments: the runs already scored, and one press that scores another.
    The press names no variant — the desk runs its own next experiment — so the
    control cannot send whatever a text box happened to hold. Disabled while a
    run is in flight, because two presses are two runs and the reader pressed
    once. */
export function ScaledownExperimentsView({
  experiments,
  busy,
  error,
  onRun,
}: {
  experiments: Feed<ScaleDownExperiments>;
  busy: boolean;
  error: string | null;
  onRun: () => void;
}) {
  return (
    <div className="space-y-2">
      {feedBody(experiments, (data) => (
        <ExperimentRows experiments={data} />
      ))}

      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
        <p className="text-xs text-ink-faint">One press scores one more variant.</p>
        <button type="button" onClick={onRun} disabled={busy} className={btnClass + " shrink-0"}>
          {busy ? "Scoring…" : "Run experiment"}
        </button>
      </div>

      {error && (
        <div className="space-y-1">
          <p role="alert" className="text-sm text-down">
            {error}
          </p>
          <button
            type="button"
            onClick={onRun}
            disabled={busy}
            className="rounded-sm border border-rule px-3 py-1 text-xs font-medium text-ink-soft transition hover:border-olive hover:text-olive disabled:opacity-50"
          >
            Retry
          </button>
        </div>
      )}
    </div>
  );
}

/** The experiments with their own run state. `onRan` re-reads the page after a
    run, because the run is printed from the route's list and not from this
    component's optimism — the score is the backend's to state. */
export function ScaledownExperiments({
  experiments,
  onRan,
}: {
  experiments: Feed<ScaleDownExperiments>;
  onRan: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function score() {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await runExperiment();
      onRan();
    } catch (failure) {
      setError(apiError(failure, "The desk did not run the experiment."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <ScaledownExperimentsView
      experiments={experiments}
      busy={busy}
      error={error}
      onRun={() => void score()}
    />
  );
}

/** The page's content with the reads already made — exported so the render
    test can hand it each state directly instead of standing up a backend. */
export function ScaledownView({
  loading,
  at,
  status,
  statusError,
  metrics,
  metricsError,
  tasks,
  tasksError,
  research,
  researchError,
  digest,
  events,
  postmortems,
  evaluation,
  alerts,
  filings,
  researchRuns,
  portfolioBrief,
  riskBrief,
  portfolioBriefs,
  riskBriefs,
  scenarios,
  experiments,
  quality,
  busy,
  onReload,
}: {
  loading: boolean;
  /** When the reads last answered, so a stale page says how stale it is. */
  at: Date | null;
  status: ScaleDownStatus | null;
  statusError: string | null;
  metrics: ScaleDownMetrics | null;
  metricsError: string | null;
  tasks: ScaleDownTasks | null;
  tasksError: string | null;
  research: ScaleDownResearch | null;
  researchError: string | null;
  /* The desk's own record, one read each, settling independently of the
     gateway's rails above: a digest that answered is not blanked by an events
     route that did not. */
  digest: Feed<ScaleDownDigest>;
  events: Feed<ScaleDownEvents>;
  postmortems: Feed<ScaleDownPostmortems>;
  evaluation: Feed<ScaleDownEval>;
  /* What the desk is watching, polled with the rest of the page. The memory
     search is the one thing here that is not a feed: it is the reader's
     question, so it holds its own state and is asked only when they ask. */
  alerts: Feed<ScaleDownAlerts>;
  filings: Feed<ScaleDownFilings>;
  researchRuns: Feed<ScaleDownResearchRuns>;
  /* What the desk would do next: two briefs read separately (a portfolio brief
     that answered is not blanked by a risk brief that did not), and the
     experiments it has scored. The scenario is not here — it is the reader's
     question, and holds its own state. */
  portfolioBrief: Feed<ScaleDownBrief>;
  riskBrief: Feed<ScaleDownBrief>;
  /* What the desk KEPT of those two questions: one read per kind, so each
     brief's history is that kind's last page and not a mixed page cut in two —
     a store of risk briefs must not empty the portfolio list. */
  portfolioBriefs: Feed<ScaleDownBriefs>;
  riskBriefs: Feed<ScaleDownBriefs>;
  /* The scenario runs the simulator kept. The block's own card holds the one
     this reader just priced; this is everything else it has priced before. */
  scenarios: Feed<ScaleDownScenarios>;
  experiments: Feed<ScaleDownExperiments>;
  /* Cost beside quality: its own route, joined on the backend from the call log
     and the eval rows, so a failed metrics read leaves it answering. */
  quality: Feed<ScaleDownQuality>;
  busy: boolean;
  onReload: () => void;
}) {
  if (loading) {
    return (
      <p role="status" className="text-sm text-ink-soft">
        Loading ScaleDown…
      </p>
    );
  }

  const hitRate = cacheHitRate(metrics);
  // The budget rides on both reads; the metrics route's copy is the fresher of
  // the two, so it is preferred and the status route is the fallback.
  const budget = metrics?.budget ?? status?.budget ?? null;
  const models = status?.models ?? [];
  const perModel = metrics?.per_model ?? [];
  const recent = tasks?.tasks.slice(0, TASK_LIMIT) ?? [];
  // As many notes as the Dashboard's glance holds: one bound, not two.
  const notes = latestNotes(research?.notes ?? [], NOTE_LIMIT);
  const circuit = status?.circuit ?? null;

  return (
    <div className="space-y-4">
      {/* What state the loop is in, and the one control on the page: reading
          it again. A failed status read is named as a state here and explained
          ONCE, in the Status block below — the same sentence repeated in two
          places reads as two failures. */}
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <p className="text-sm text-ink-soft">
          {statusError ? (
            <span className="text-ink-faint">Status unavailable.</span>
          ) : status == null ? (
            "The backend reported no status."
          ) : (
            <>
              Models{" "}
              <span className={"font-medium " + (status.enabled ? "text-olive" : "text-warn")}>
                {status.enabled ? "enabled" : "disabled"}
              </span>
              <span aria-hidden="true"> · </span>
              circuit{" "}
              <span
                className={
                  "font-medium " + (breakerWord(circuit?.state) === "closed" ? "text-ink" : "text-warn")
                }
              >
                {breakerWord(circuit?.state)}
              </span>
            </>
          )}
        </p>
        <div className="flex items-center gap-x-3">
          <span className="tnum text-xs text-ink-faint">
            {at ? `read ${clock(at.toISOString())}` : "not read yet"}
          </span>
          <button
            type="button"
            onClick={onReload}
            disabled={busy}
            className="rounded-sm border border-rule px-3 py-1 text-xs font-medium text-ink-soft transition hover:border-olive hover:text-olive disabled:opacity-50"
          >
            {busy ? "Reading…" : "Reload"}
          </button>
        </div>
      </div>

      {/* The figures a reader comes for. The route answers these even with the
          gateway off, so a zero here is a measured zero; a null percentile is
          a "—", because no calls is not 0 ms.

          Three across from 400px up, so the Pi's 480 does not spend a whole row
          on the fifth figure; two at 320, where three would squeeze "1,580 ms"
          into its neighbour. */}
      {metricsError ? (
        <p role="alert" className="text-sm text-down">{metricsError}</p>
      ) : (
        <dl className="grid grid-cols-2 gap-x-4 gap-y-3 min-[400px]:grid-cols-3 sm:grid-cols-3 lg:grid-cols-5">
          <Figure label="Calls" value={count(metrics?.calls)} />
          <Figure
            label="Errors"
            value={count(metrics?.errors)}
            tone={metrics?.errors ? "text-down" : undefined}
          />
          <Figure
            label="Cache hits"
            value={hitRate == null ? "—" : share.format(hitRate)}
            note={hitRate == null ? undefined : `${count(metrics?.cache_hits)} of ${count(metrics?.calls)}`}
          />
          <Figure label="p50" value={millis(metrics?.latency_ms?.p50)} />
          <Figure label="p95" value={millis(metrics?.latency_ms?.p95)} />
        </dl>
      )}

      {/* `items-start`: a short block keeps its own height instead of being
          stretched to its neighbour's, so an empty "by model" does not draw a
          card of blank paper beside a full one. */}
      <div className="grid items-start gap-4 lg:grid-cols-2">
        {/* What the desk would do next, first: two briefs it wrote about the
            book, one scenario priced under a shock the reader types, and the
            experiments it has scored. Each brief is its own read, stacked rather
            than paired so a 480px kiosk does not have to fold two summaries into
            one column — and so a portfolio brief that answered still reads whole
            beside a risk brief that did not. */}
        <div className="grid gap-4 lg:col-span-2">
          <Block
            title="Portfolio brief"
            aside={
              portfolioBrief.data?.at ? (
                <span className="tnum text-xs text-ink-faint">{clock(portfolioBrief.data.at)}</span>
              ) : undefined
            }
          >
            {feedBody(portfolioBrief, (data) => (
              <BriefRows brief={data} />
            ))}
            <BriefHistory feed={portfolioBriefs} headline={portfolioBrief.data} />
          </Block>

          <Block
            title="Risk brief"
            aside={
              riskBrief.data?.at ? (
                <span className="tnum text-xs text-ink-faint">{clock(riskBrief.data.at)}</span>
              ) : undefined
            }
          >
            {feedBody(riskBrief, (data) => (
              <BriefRows brief={data} />
            ))}
            <BriefHistory feed={riskBriefs} headline={riskBrief.data} />
          </Block>
        </div>

        {/* The one box on this page that asks a question about the book rather
            than about the desk. It writes nothing: the reply is a projection the
            reader may read and drop. */}
        <Block title="Scenario">
          <ScaledownScenario history={scenarios} />
        </Block>

        {/* The one control here that asks the backend to write a row — a score,
            not an order. It re-reads the page when the run answers, so the new
            run is printed from the route's list rather than from optimism. */}
        <Block
          title="Experiments"
          aside={
            experiments.data?.runs?.length ? (
              <span className="tnum text-xs text-ink-faint">
                {plural(experiments.data.runs.length, "run")}
              </span>
            ) : undefined
          }
        >
          <ScaledownExperiments experiments={experiments} onRan={onReload} />
        </Block>

        {/* The desk's own record: what it did today, what it saw, what it
            learned, how it scores — and the boxes a reader can ask it something
            in. The gateway's rails follow, because a rail is read once and a
            digest is read daily. */}
        <div className="lg:col-span-2">
          <Block
            title="Daily digest"
            aside={
              digest.data?.updated_at ? (
                <span className="tnum text-xs text-ink-faint">
                  updated {clock(digest.data.updated_at)}
                </span>
              ) : undefined
            }
          >
            {feedBody(digest, (data) => (
              <DigestRows digest={data} />
            ))}
          </Block>
        </div>

        {/* What the desk is watching, under the day's digest: what it flagged,
            what the research loop has run, what the filers said, and a search
            of the notes it keeps. Each is its own read, so one route failing
            leaves the other three answering. */}
        <Block
          title="Alerts"
          aside={
            alerts.data?.alerts?.length ? (
              <span className="tnum text-xs text-ink-faint">{alerts.data.alerts.length}</span>
            ) : undefined
          }
        >
          {feedBody(alerts, (data) => (
            <AlertRows alerts={data} />
          ))}
        </Block>

        <Block
          title="Research runs"
          aside={
            researchRuns.data?.runs?.length ? (
              <span className="tnum text-xs text-ink-faint">
                {plural(researchRuns.data.runs.length, "run")}
              </span>
            ) : undefined
          }
        >
          <div className="space-y-3">
            <ScaledownResearchForm enabled={status?.enabled ?? null} onRan={onReload} />
            {feedBody(researchRuns, (data) => (
              <ResearchRunRows research={data} />
            ))}
          </div>
        </Block>

        <Block
          title="Filings & earnings"
          aside={
            filings.data?.items?.length ? (
              <span className="tnum text-xs text-ink-faint">{filings.data.items.length}</span>
            ) : undefined
          }
        >
          {feedBody(filings, (data) => (
            <FilingRows filings={data} />
          ))}
        </Block>

        {/* The one box here that reads only when asked. Its state is its own,
            so a minute's poll never re-runs a search under the reader. */}
        <Block title="Memory search">
          <ScaledownMemory />
        </Block>

        <Block
          title="Events"
          aside={
            events.data?.events?.length ? (
              <span className="tnum text-xs text-ink-faint">{events.data.events.length}</span>
            ) : undefined
          }
        >
          {feedBody(events, (data) => (
            <EventRows events={data} />
          ))}
        </Block>

        <Block
          title="Post-mortems"
          aside={
            postmortems.data?.items?.length ? (
              <span className="tnum text-xs text-ink-faint">{postmortems.data.items.length}</span>
            ) : undefined
          }
        >
          {feedBody(postmortems, (data) => (
            <PostmortemRows postmortems={data} />
          ))}
        </Block>

        <Block
          title="Eval"
          aside={
            evaluation.data?.runs?.length ? (
              <span className="tnum text-xs text-ink-faint">{plural(evaluation.data.runs.length, "run")}</span>
            ) : undefined
          }
        >
          {feedBody(evaluation, (data) => (
            <EvalRows evaluation={data} />
          ))}
        </Block>

        {/* The one control on this page that sends something: a question to a
            route that answers and writes nothing. Disabled only by a positive
            "models are off", never by a failed status read. */}
        <Block title="Ask the desk">
          <ScaledownAsk enabled={status ? status.enabled : null} />
        </Block>

        <Block title="Status">
          {statusError ? (
            <p role="alert" className="text-sm text-down">{statusError}</p>
          ) : status == null ? (
            <p className="text-sm text-ink-soft">The backend reported no status.</p>
          ) : (
            <dl>
              <Fact
                label="Model access"
                value={status.enabled ? "Enabled" : "Disabled"}
                tone={status.enabled ? "text-olive" : "text-warn"}
              />
              <Fact
                label="Answer cache"
                value={`${count(status.cache?.entries)} of ${count(status.cache?.max_entries)}`}
              />
              <Fact label="Cache lifetime" value={duration(status.cache?.ttl_s)} />
              <Fact
                label="Rate limit"
                value={`${count(status.rate_limit?.requests_per_minute)} / min`}
              />
              <Fact
                label="This minute"
                value={`${count(status.rate_limit?.used_this_window)} used · ${count(status.rate_limit?.in_flight)} in flight`}
              />
              <Fact label="Concurrent cap" value={count(status.rate_limit?.max_concurrent)} />
              <Fact
                label="Circuit"
                value={
                  circuit == null
                    ? "—"
                    : `${breakerWord(circuit.state)}${
                        circuit.state === "closed" ? "" : ` · ${plural(circuit.failures, "failure")}`
                      }`
                }
                tone={breakerWord(circuit?.state) === "closed" ? "text-ink" : "text-warn"}
              />
            </dl>
          )}
          {/* Only once the status answered: "No models configured" is a claim
              about the desk, and a failed read cannot make it. */}
          {status && (
            <p className="mt-2 break-words text-xs text-ink-faint">
              {models.length === 0
                ? "No models configured."
                : `${models.length} model${models.length === 1 ? "" : "s"}: ${models.join(", ")}`}
            </p>
          )}
        </Block>

        {/* Both of these are read off the metrics route, so a failed metrics
            read leaves them with nothing to say. They step aside rather than
            repeating the one error line the figures already carry — and rather
            than drawing a card of blank paper where a breakdown should be. */}
        {!metricsError && (
          <Block
            title="By model"
            aside={
              perModel.length ? (
                <span className="tnum text-xs text-ink-faint">{perModel.length}</span>
              ) : undefined
            }
          >
            {perModel.length === 0 ? (
              <p className="text-sm text-ink-soft">No calls yet, so there is nothing to break down.</p>
            ) : (
              <ul className="divide-y divide-hair">
                {perModel.map((row) => (
                  <li key={row.model} className="py-1.5 first:pt-0 last:pb-0">
                    <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5">
                      <p className="break-words text-sm font-medium text-ink">{row.model}</p>
                      <p className="tnum text-xs text-ink-soft">p50 {millis(row.latency_ms?.p50)}</p>
                    </div>
                    <p className="tnum text-xs text-ink-soft">
                      {plural(row.calls, "call")}
                      <span aria-hidden="true"> · </span>
                      <span className={row.errors ? "text-down" : undefined}>
                        {plural(row.errors, "error")}
                      </span>
                      {row.cache_hits > 0 && (
                        <>
                          <span aria-hidden="true"> · </span>
                          {count(row.cache_hits)} cached
                        </>
                      )}
                    </p>
                  </li>
                ))}
              </ul>
            )}
          </Block>
        )}

        {/* Cost beside quality, right under the split it qualifies: the same
            models, now with what each cost and how well it scored. It is NOT
            behind `metricsError` — this route joins the call log to the eval
            rows itself, so a metrics read that failed leaves it answering. */}
        <Block
          title="Quality vs cost"
          aside={
            quality.data?.models.length ? (
              <span className="tnum text-xs text-ink-faint">{quality.data.models.length}</span>
            ) : undefined
          }
        >
          {feedBody(quality, (data) => (
            <QualityRows quality={data} />
          ))}
        </Block>

        {budget && (
          <Block title="Budget">
            <BudgetRows budget={budget} />
          </Block>
        )}

        <Block
          title="Recent calls"
          aside={
            recent.length ? <span className="text-xs text-ink-faint">newest first</span> : undefined
          }
        >
          {tasksError ? (
            <p className="text-sm text-down">{tasksError}</p>
          ) : recent.length === 0 ? (
            <p className="text-sm text-ink-soft">No calls recorded yet.</p>
          ) : (
            <ul className="divide-y divide-hair">
              {recent.map((task, i) => (
                <li key={`${task.at}-${i}`} className="py-1.5 first:pt-0 last:pb-0">
                  <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
                    <span className="tnum text-xs text-ink-faint">{clock(task.at)}</span>
                    <span className={"break-all text-sm font-medium " + (task.ok ? "text-ink" : "text-down")}>
                      {task.model}
                    </span>
                    <span className="tnum text-xs text-ink-soft">{millis(task.latency_ms)}</span>
                    {task.cache_hit && (
                      <span className="rounded-full border border-olive px-2 py-0.5 text-[0.6rem] uppercase tracking-wider text-olive">
                        cached
                      </span>
                    )}
                    {!task.ok && task.error && (
                      <span className="break-all text-xs font-medium text-down">{task.error}</span>
                    )}
                    {!task.ok && !task.error && (
                      <span className="text-xs font-medium text-down">failed</span>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </Block>

        <div className="lg:col-span-2">
          <Block
            title="Research notes"
            aside={
              research && research.notes.length > notes.length ? (
                <span className="tnum text-xs text-ink-faint">
                  newest {notes.length} of {research.notes.length}
                </span>
              ) : undefined
            }
          >
            {researchError ? (
              <p className="text-sm text-down">{researchError}</p>
            ) : notes.length === 0 ? (
              <p className="text-sm text-ink-soft">The research loop has not written a note yet.</p>
            ) : (
              /* A named, focusable scroll box: a note is long, the block stays
                 short, and a keyboard can still reach every line of it. */
              <ul
                aria-label="ScaleDown research notes"
                tabIndex={0}
                className="max-h-72 space-y-2 overflow-y-auto"
              >
                {notes.map((note, i) => (
                  <li key={`${note.stamp}-${i}`} className="border-t border-hair pt-2 first:border-0 first:pt-0">
                    <p className="text-xs text-ink-soft">
                      <span className="tnum">{note.stamp}</span>
                      {note.tool && (
                        <>
                          <span aria-hidden="true"> · </span>
                          <span className="font-medium text-ink">{note.tool}</span>
                        </>
                      )}
                    </p>
                    <p className="mt-0.5 whitespace-pre-line break-words text-sm text-ink-soft">{note.text}</p>
                  </li>
                ))}
              </ul>
            )}
          </Block>
        </div>
      </div>
    </div>
  );
}

/** A settled read as a section's feed: its answer, or the words it failed
    with. Nothing is carried over from an earlier round — a section either has
    this minute's answer or says why it does not. */
function feed<T>(result: PromiseSettledResult<T>, fallback: string): Feed<T> {
  return result.status === "fulfilled"
    ? { data: result.value, error: null }
    : { data: null, error: apiError(result.reason, fallback) };
}

/* The reads of the desk's own record, of what it is watching, and of what it
   would do next, made with the three above and then once a minute.

   They settle INDEPENDENTLY on purpose: the digest route answering must not be
   blanked by the events route failing, and the panel's job is to say what each
   one answered. A read that fails keeps nothing — the section it belongs to
   says what failed instead of drawing the last answer it saw as if it were
   this minute's, which is the difference between a stale page and a wrong one.

   The reads are made in one round rather than one per section, so a kiosk left
   on all day asks the backend once a minute and not once a minute per block.

   The memory search and the scenario are deliberately NOT in this round: both
   are the reader's question, and re-running them every minute would answer a
   question nobody asked again. They hold their own state, below. */
export function ScaledownPanel() {
  const [status, setStatus] = useState<ScaleDownStatus | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [metrics, setMetrics] = useState<ScaleDownMetrics | null>(null);
  const [metricsError, setMetricsError] = useState<string | null>(null);
  const [tasks, setTasks] = useState<ScaleDownTasks | null>(null);
  const [tasksError, setTasksError] = useState<string | null>(null);
  const [research, setResearch] = useState<ScaleDownResearch | null>(null);
  const [researchError, setResearchError] = useState<string | null>(null);
  const [digest, setDigest] = useState<Feed<ScaleDownDigest>>({ data: null, error: null });
  const [events, setEvents] = useState<Feed<ScaleDownEvents>>({ data: null, error: null });
  const [postmortems, setPostmortems] = useState<Feed<ScaleDownPostmortems>>({ data: null, error: null });
  const [evaluation, setEvaluation] = useState<Feed<ScaleDownEval>>({ data: null, error: null });
  const [alerts, setAlerts] = useState<Feed<ScaleDownAlerts>>({ data: null, error: null });
  const [filings, setFilings] = useState<Feed<ScaleDownFilings>>({ data: null, error: null });
  const [researchRuns, setResearchRuns] = useState<Feed<ScaleDownResearchRuns>>({ data: null, error: null });
  const [portfolioBrief, setPortfolioBrief] = useState<Feed<ScaleDownBrief>>({ data: null, error: null });
  const [riskBrief, setRiskBrief] = useState<Feed<ScaleDownBrief>>({ data: null, error: null });
  const [portfolioBriefs, setPortfolioBriefs] = useState<Feed<ScaleDownBriefs>>({ data: null, error: null });
  const [riskBriefs, setRiskBriefs] = useState<Feed<ScaleDownBriefs>>({ data: null, error: null });
  const [scenarios, setScenarios] = useState<Feed<ScaleDownScenarios>>({ data: null, error: null });
  const [experiments, setExperiments] = useState<Feed<ScaleDownExperiments>>({ data: null, error: null });
  const [quality, setQuality] = useState<Feed<ScaleDownQuality>>({ data: null, error: null });
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [at, setAt] = useState<Date | null>(null);
  // Bumped by the Reload button, which restarts the effect and so the poll from
  // the press, rather than leaving the reader's answer up to a timer.
  const [reloads, setReloads] = useState(0);

  useEffect(() => {
    let alive = true;

    async function read(first: boolean) {
      const [s, m, t, r, d, e, p, v, a, f, u, pb, rb, pbs, rbs, sc, x, q] =
        await Promise.allSettled([
          getScaleDownStatus(),
          getScaleDownMetrics(),
          getScaleDownTasks(TASK_LIMIT),
          getScaleDownResearch(),
          getScaleDownDigest(),
          getScaleDownEvents(EVENT_LIMIT),
          getScaleDownPostmortems(POSTMORTEM_LIMIT),
          getScaleDownEval(),
          getScaleDownAlerts(ALERT_LIMIT),
          getScaleDownFilings(FILING_LIMIT),
          getScaleDownResearchRuns(RESEARCH_RUN_LIMIT),
          getScaleDownBrief("portfolio"),
          getScaleDownBrief("risk"),
          getScaleDownBriefs("portfolio", BRIEF_HISTORY_LIMIT),
          getScaleDownBriefs("risk", BRIEF_HISTORY_LIMIT),
          getScaleDownScenarios(SCENARIO_HISTORY_LIMIT),
          getScaleDownExperiments(EXPERIMENT_LIMIT),
          getScaleDownQuality(),
        ]);
      if (!alive) return;
      if (s.status === "fulfilled") {
        setStatus(s.value);
        setStatusError(null);
      } else {
        setStatusError(apiError(s.reason, "Could not load ScaleDown status."));
      }
      if (m.status === "fulfilled") {
        setMetrics(m.value);
        setMetricsError(null);
      } else {
        setMetricsError(apiError(m.reason, "Could not load ScaleDown metrics."));
      }
      if (t.status === "fulfilled") {
        setTasks(t.value);
        setTasksError(null);
      } else {
        setTasksError(apiError(t.reason, "Could not load ScaleDown calls."));
      }
      if (r.status === "fulfilled") {
        setResearch(r.value);
        setResearchError(null);
      } else {
        setResearchError(apiError(r.reason, "Could not load ScaleDown research notes."));
      }
      setDigest(feed(d, "Could not load the ScaleDown digest."));
      setEvents(feed(e, "Could not load ScaleDown events."));
      setPostmortems(feed(p, "Could not load ScaleDown post-mortems."));
      setEvaluation(feed(v, "Could not load the ScaleDown eval."));
      setAlerts(feed(a, "Could not load ScaleDown alerts."));
      setFilings(feed(f, "Could not load ScaleDown filings."));
      setResearchRuns(feed(u, "Could not load ScaleDown research runs."));
      setPortfolioBrief(feed(pb, "Could not load the portfolio brief."));
      setRiskBrief(feed(rb, "Could not load the risk brief."));
      setPortfolioBriefs(feed(pbs, "Could not load the kept portfolio briefs."));
      setRiskBriefs(feed(rbs, "Could not load the kept risk briefs."));
      setScenarios(feed(sc, "Could not load the kept scenarios."));
      setExperiments(feed(x, "Could not load the ScaleDown experiments."));
      setQuality(feed(q, "Could not load the ScaleDown quality report."));
      setAt(new Date());
      if (first) setLoading(false);
      setBusy(false);
    }

    void read(true);
    const id = window.setInterval(() => void read(false), REFRESH_MS);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, [reloads]);

  return (
    <ScaledownView
      loading={loading}
      at={at}
      status={status}
      statusError={statusError}
      metrics={metrics}
      metricsError={metricsError}
      tasks={tasks}
      tasksError={tasksError}
      research={research}
      researchError={researchError}
      digest={digest}
      events={events}
      postmortems={postmortems}
      evaluation={evaluation}
      alerts={alerts}
      filings={filings}
      researchRuns={researchRuns}
      portfolioBrief={portfolioBrief}
      riskBrief={riskBrief}
      portfolioBriefs={portfolioBriefs}
      riskBriefs={riskBriefs}
      scenarios={scenarios}
      experiments={experiments}
      quality={quality}
      busy={busy}
      onReload={() => {
        setBusy(true);
        setReloads((n) => n + 1);
      }}
    />
  );
}
