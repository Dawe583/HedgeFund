import { useEffect, useState, type ReactNode } from "react";
import { api } from "../api/client";
import { apiError } from "./apiError";
import { money } from "./money";
import { engineStamp } from "./reconciliation";
import { cardClass, statLabelClass } from "./ui";

/* Cross-book marked risk, read-only: what the three paper books hold at their
   last marks, with the reserved notional in flight reported beside it.

   None of this is wealth. Gross and net are marked exposure across the books —
   the desk's own reading, never summed into net worth, because the broker
   statement already carries the money and adding this would count it twice
   (design D13). The strip says so in its own line, so a figure read on its own
   cannot be mistaken for a balance.

   The route's honesty is the strip's. When a book is absent or a position has
   no mark, `gross` and `net` come back null and `issues` names every hole: a
   null total prints "—", never 0, because a missing observation is not a flat
   one. The warning is shown whenever the read is incomplete — a calm strip over
   an incomplete book set is the one failure this component exists to prevent.

   Read-only end to end: no order, no trade, no kill-switch, no form. The only
   button is the Retry a failed read leaves. */

/** The route's payload, transcribed from `cross_book_marked_risk` plus the
    router's `currency` (backend/trading/desk/marked_risk.py,
    backend/app/routers/overview.py). The generated schema types this response
    as an untyped object — the route returns a plain dict — so this is the one
    place the wire shape is written down. */
export type MarkedRiskBookState = "observed" | "unavailable";

/** One instrument's mark, as the desk priced it. `books` names every book
    holding it, which is how an overlap across books becomes visible. */
export type MarkedRiskSymbol = { gross: number; net: number; books: string[] };

/** One reservation the fund sidecar holds. `notional` null means the row could
    not be read as an amount, and the whole pending total is then unavailable. */
export type MarkedRiskPending = { book: string; instrument: string; notional: number | null };

export type MarkedRisk = {
  /** When the exposure was cut, UTC, ISO. */
  asof: string;
  /** Every hole the read found: `book_set_incomplete`, `pending_unavailable`,
      `marked_total_nonfinite`, and per-subject `…:book_unavailable`,
      `…:mark_missing`, `…:mark_or_position_invalid`, `…:position_unreadable`,
      `…:symbol_unrecognised`. */
  issues: string[];
  /** Marked exposure per canonical instrument — priced symbols only. */
  observed_by_symbol: Record<string, MarkedRiskSymbol>;
  /** Marked exposure with both sides kept. null whenever any issue was found:
      the route refuses a total over a book set it could not fully observe. */
  gross: number | null;
  /** Longs minus shorts at the same marks. null for the same reason. */
  net: number | null;
  /** Reserved notional, reported beside the exposure and never added to it. */
  pending_notional: number | null;
  /** Per book: read, or not read at all — never "empty". */
  books: Record<string, MarkedRiskBookState>;
  /** The reservations themselves; null when the sidecar could not be read. */
  pending: MarkedRiskPending[] | null;
  /** True only when gross and net are both measured. */
  available: boolean;
  /** The unit the books count in (`TRADING_PAPER_EQUITY_CURRENCY`). */
  currency: string;
};

/** The one press a failed read leaves, drawn as the ScaleDown panel draws it:
    a quiet rule-bordered button, never the accent one — re-reading a figure is
    not the page's main action. */
const retryClass =
  "rounded-sm border border-rule px-3 py-1 text-xs font-medium text-ink-soft transition hover:border-olive hover:text-olive";

/** The route's issue codes in the words a reader gets. A code this file does
    not know prints as itself rather than disappearing: an issue the backend
    reported is never dropped from view because a label is missing. */
const ISSUE_WORDS: Record<string, string> = {
  book_set_incomplete: "book set incomplete",
  pending_unavailable: "pending unavailable",
  marked_total_nonfinite: "total not finite",
  book_unavailable: "book unreadable",
  mark_missing: "mark missing",
  mark_or_position_invalid: "mark invalid",
  position_unreadable: "position unreadable",
  symbol_unrecognised: "symbol unrecognised",
};

/** An issue's trailing code: `main:BTC-USD-PERP.HYPERLIQUID:mark_missing` is a
    `mark_missing`, and `book_set_incomplete` is its own code. */
function issueCode(issue: string): string {
  const cut = issue.lastIndexOf(":");
  return cut === -1 ? issue : issue.slice(cut + 1);
}

/** The issues as the badges that name them: one badge per kind, the count when
    a kind repeats, and the full issue strings on the badge's title, so nothing
    the route reported is lost to the badge's own brevity. */
function issueBadges(issues: string[]): { code: string; label: string; detail: string }[] {
  const groups = new Map<string, string[]>();
  for (const issue of issues) {
    const code = issueCode(issue);
    groups.set(code, [...(groups.get(code) ?? []), issue]);
  }
  return [...groups].map(([code, found]) => {
    const words = ISSUE_WORDS[code] ?? code;
    return { code, label: found.length === 1 ? words : `${words} ×${found.length}`, detail: found.join("\n") };
  });
}

/** A figure the route measured, or null. Anything that is not a finite number
    — absent, null, NaN — is not a measurement, and prints as a dash rather
    than as a number the strip made up. */
function figure(value: number | null | undefined): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/** One figure in the band: its name, the value the route measured, and the
    sentence a hover tells about how the figure was made. */
function Cell({
  label,
  value,
  title,
  first,
  className,
}: {
  label: string;
  value: ReactNode;
  title?: string;
  first?: boolean;
  /** For a cell that starts a row on the narrow layout: its left rule would
      otherwise be a tick against the band's own edge. */
  className?: string;
}) {
  return (
    <div title={title} className={"px-4 py-3 " + (first ? "" : "border-l border-hair ") + (className ?? "")}>
      <dt className="text-xs font-medium text-ink-soft">{label}</dt>
      <dd className="mt-2 text-sm leading-relaxed tabular-nums">{value}</dd>
    </div>
  );
}

/** The strip's content with the read already made — the component the Trading
    page mounts and the render tests pin, so the fetch never enters a test.
    Every state is drawn: a wait announces itself, a failure names itself and
    offers the one press that re-reads, and a payload with no reading at all
    says so quietly instead of drawing an empty band. */
export function MarkedRiskView({
  loading,
  risk,
  error,
  onRetry,
}: {
  loading: boolean;
  risk: MarkedRisk | null;
  error: string | null;
  /** The read, made again — what a failed read leaves the reader to do. */
  onRetry: () => void;
}) {
  const heading = <h4 className={statLabelClass}>Cross-book marked risk</h4>;

  if (loading)
    return (
      <div className="mb-3">
        {heading}
        <p role="status" className="mt-1 text-sm text-ink-soft">
          Reading marked risk across the three paper books…
        </p>
      </div>
    );

  if (error)
    return (
      <div className="mb-3">
        {heading}
        <div className="mt-1 space-y-1">
          <p role="alert" className="text-sm text-down">
            {error}
          </p>
          <button
            type="button"
            onClick={onRetry}
            aria-label="Retry the marked risk read"
            className={retryClass}
          >
            Retry
          </button>
        </div>
      </div>
    );

  if (!risk)
    return (
      <div className="mb-3">
        {heading}
        <p className="mt-1 text-sm text-ink-soft">
          No marked-risk reading — the desk returned no cross-book figures.
        </p>
      </div>
    );

  const inUnit = money(risk.currency || "USD");
  const gross = figure(risk.gross);
  const net = figure(risk.net);
  const pending = figure(risk.pending_notional);
  const issues = risk.issues ?? [];
  const bookStates = Object.values(risk.books ?? {});
  const unread = bookStates.filter((state) => state !== "observed").length;
  const observed = bookStates.length - unread;
  // Positions the route named as unpriced. When a book could not be read at all
  // the count is a lower bound, and the "+" says so rather than letting a
  // readable subset pass for the whole book.
  const holes = issues.filter((issue) => issueCode(issue) === "mark_missing").length;
  // Either signal alone means the read is not whole: the route nulls the totals
  // when it found a hole, and an issue is a hole by definition.
  const incomplete = risk.available !== true || issues.length > 0;
  const badges = issueBadges(issues);
  const coverage =
    bookStates.length === 0 ? "no book was reported" : `${observed} of ${bookStates.length} books observed`;
  const holeWords = holes === 1 ? "1 position without a mark" : `${holes} positions without a mark`;

  const missingMarks =
    holes > 0 ? (
      <span
        className="font-medium text-warn"
        title={
          `${holes} open position${holes === 1 ? "" : "s"} could not be priced` +
          (unread > 0 ? `; a book that could not be read may hold more` : "") +
          " — each hole is named below"
        }
      >
        {holes}
        {unread > 0 ? "+" : ""}
      </span>
    ) : unread > 0 ? (
      <span
        className="text-ink-faint"
        title="a book that could not be read may hold positions without a mark, so this count is unknown — never zero"
      >
        —
      </span>
    ) : (
      <span className="text-ink-soft">none</span>
    );

  return (
    <div className="mb-3">
      {heading}
      <p className="mt-1 max-w-[68ch] text-[0.7rem] text-ink-faint">
        Marked exposure across the three paper books, with reserved notional beside it. Shadow
        accounting only — never summed into net worth.
      </p>

      <dl
        aria-label="Marked exposure across the three paper books"
        className={cardClass + " mt-2 grid grid-cols-2 sm:grid-cols-4"}
      >
        <Cell
          first
          label="Gross marked"
          value={gross === null ? <span className="text-ink-faint">—</span> : inUnit.format(gross)}
          title="Long and short notional at the books' last marks, both sides kept — never netted against each other."
        />
        <Cell
          label="Signed net"
          value={
            net === null ? (
              <span className="text-ink-faint">—</span>
            ) : (
              <>
                {net >= 0 ? "+" : "−"}
                {inUnit.format(Math.abs(net))}
              </>
            )
          }
          title="Longs minus shorts at the same marks — the desk's direction, not a balance."
        />
        <Cell
          className="max-sm:border-l-0"
          label="Pending notional"
          value={pending === null ? <span className="text-ink-faint">—</span> : inUnit.format(pending)}
          title={
            pending === null
              ? "a reservation that could not be read makes the whole pending total unavailable — it is not zero"
              : "Notional the fund sidecar reserved for orders in flight, at the reservation — reported beside the exposure, never added to it."
          }
        />
        <Cell label="Missing marks" value={missingMarks} title="Open positions the books hold that no mark could price." />
      </dl>

      {incomplete && (
        <p className="mt-2 border-l-2 border-warn bg-warn-tint px-3 py-1.5 text-xs text-warn">
          Marked exposure is incomplete — {coverage}
          {holes > 0 ? `, ${holeWords}` : ""}. A hole is not a flat book: an unmeasurable figure
          shows a dash, never a zero.
        </p>
      )}

      {badges.length > 0 && (
        <ul aria-label="Marked risk issues" className="mt-2 flex flex-wrap gap-1.5">
          {badges.map((badge) => (
            <li key={badge.code} title={badge.detail}>
              <span className="inline-block rounded-sm bg-warn-tint px-2 py-1 text-[0.7rem] font-medium tracking-wide text-warn">
                {badge.label}
              </span>
            </li>
          ))}
        </ul>
      )}

      <p className="mt-1.5 tnum text-[0.65rem] text-ink-faint">
        as of {risk.asof ? engineStamp(risk.asof) : "—"} · shadow accounting only, never part of net
        worth (design D13)
      </p>
    </div>
  );
}

/** The read, made once on mount and again on Retry. No poll and no timer: the
    books move on the desk's schedule and a reload is the reader's own gesture —
    `shortcut: one read per mount and per Retry, add a poll if the strip must
    track the books live`. */
export function MarkedRiskStrip() {
  const [risk, setRisk] = useState<MarkedRisk | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  // Which read this is. Retry bumps it, so the effect below runs again rather
  // than the button reaching into the request itself.
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let alive = true;
    void (async () => {
      setLoading(true);
      // The old failure is cleared with the new read: a sentence left standing
      // under a request in flight would say the read failed again.
      setError(null);
      try {
        const { data } = await api.get<MarkedRisk>("/api/overview/marked-risk");
        if (alive) setRisk(data);
      } catch (e) {
        if (alive) setError(apiError(e, "Could not read the marked risk."));
      } finally {
        if (alive) setLoading(false);
      }
    })();
    return () => {
      alive = false;
    };
  }, [attempt]);

  return (
    <MarkedRiskView
      loading={loading}
      risk={risk}
      error={error}
      onRetry={() => setAttempt((n) => n + 1)}
    />
  );
}
