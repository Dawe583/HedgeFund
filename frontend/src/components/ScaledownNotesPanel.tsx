import { useEffect, useState } from "react";
import {
  getScaleDownResearch,
  getScaleDownStatus,
  type ScaleDownResearch,
  type ScaleDownStatus,
} from "../api/scaledown";
import { apiError } from "./apiError";
import { NOTE_LIMIT, latestNotes } from "./scaledownNotes";
import { statLabelClass } from "./ui";

/* ScaleDown's paper research, on the Dashboard: whether its task models are
   configured, and what its loop has written lately. Read-only end to end —
   the loop runs on the backend, and the one control here re-reads, never writes.

   The ScaleDown tab (`ScaledownPanel`) is the full read, figures included;
   this is the glance a dashboard carries, three notes and two switches, and it
   stays compact so a feed cannot push the wealth above it off a small screen.

   The two reads settle independently on purpose: the status route answers
   even when the notes route does not, and one failure must not blank the
   other's answer. A failure names itself and offers Retry — the one gesture a
   failed read leaves — and both reads are made again by it, because they are
   one read of the panel's state. */

/** The one press a failed read leaves, drawn as the ScaleDown tab draws it: a
    quiet rule-bordered button, never the accent one — retrying a read is not
    the page's main action. */
const retryClass =
  "rounded-sm border border-rule px-3 py-1 text-xs font-medium text-ink-soft transition hover:border-olive hover:text-olive";

function FlagRow({ label, word }: { label: string; word: string }) {
  return (
    <div className="flex items-baseline justify-between gap-3 border-b border-hair py-1 last:border-0">
      <dt className="text-xs text-ink-soft">{label}</dt>
      <dd className="text-xs font-medium text-ink">{word}</dd>
    </div>
  );
}

/** The panel's content, with the reads already made — exported for the render
    tests, which supply each state directly instead of standing up a backend.
    It reads three fields of the status route and names exactly those, so a
    caller (and a test) is not made to invent the cache, the rails and the
    budget this panel never prints. */
export function ScaledownNotesView({
  loading,
  status,
  statusError,
  research,
  researchError,
  onRetry,
}: {
  loading: boolean;
  status: Pick<ScaleDownStatus, "enabled" | "toolcall" | "forecast"> | null;
  statusError: string | null;
  research: ScaleDownResearch | null;
  researchError: string | null;
  /** Both reads, made again — what a failed read leaves the reader to do. */
  onRetry: () => void;
}) {
  if (loading)
    return (
      <p role="status" className="text-sm text-ink-soft">
        Loading ScaleDown status and notes…
      </p>
    );
  return (
    <div className="space-y-4">
      <div>
        <h3 className={statLabelClass}>Status</h3>
        {statusError ? (
          <div className="mt-1 space-y-1">
            <p role="alert" className="text-sm text-down">
              {statusError}
            </p>
            <button
              type="button"
              onClick={onRetry}
              aria-label="Retry the ScaleDown status read"
              className={retryClass}
            >
              Retry
            </button>
          </div>
        ) : status ? (
          <dl className="mt-1">
            <FlagRow label="Model access" word={status.enabled ? "Enabled" : "Disabled"} />
            <FlagRow label="Tool calls" word={status.toolcall ? "On" : "Off"} />
            <FlagRow label="Forecast" word={status.forecast ? "On" : "Off"} />
          </dl>
        ) : null}
      </div>

      <div>
        <h3 className={statLabelClass}>Latest notes</h3>
        {researchError ? (
          <div className="mt-1 space-y-1">
            <p role="alert" className="text-sm text-down">
              {researchError}
            </p>
            <button
              type="button"
              onClick={onRetry}
              aria-label="Retry the ScaleDown research notes read"
              className={retryClass}
            >
              Retry
            </button>
          </div>
        ) : !research || research.notes.length === 0 ? (
          <p className="mt-1 text-sm text-ink-soft">No research notes yet.</p>
        ) : (
          <>
            {/* A named, focusable scroll box: the notes are long tables, the
               panel stays short, and a keyboard can still reach every line. */}
            <ul
              aria-label="ScaleDown research notes"
              tabIndex={0}
              className="mt-2 max-h-72 space-y-3 overflow-y-auto"
            >
              {latestNotes(research.notes).map((n, i) => (
                <li key={`${n.stamp}-${i}`} className="border-t border-hair pt-3 first:border-0 first:pt-0">
                  <p className="text-xs text-ink-soft">
                    <span className="tabular-nums">{n.stamp}</span>
                    <span aria-hidden="true"> · </span>
                    <span className="font-medium text-ink">{n.tool}</span>
                  </p>
                  <p className="mt-1 whitespace-pre-line break-words text-sm text-ink-soft">{n.text}</p>
                </li>
              ))}
            </ul>
            {/* The panel is a glance, not the file: when the loop has written
               more than fits, the reader is told what they are not seeing
               rather than left to think three is all there is. */}
            {research.notes.length > NOTE_LIMIT && (
              <p className="mt-1 text-xs text-ink-faint">
                Showing the newest {NOTE_LIMIT} of {research.notes.length} notes; the rest stay in
                the notes file.
              </p>
            )}
          </>
        )}
      </div>
    </div>
  );
}

export const ScaledownNotesViewForTest = ScaledownNotesView;

/** The two reads, made once on mount and again on Retry. No poll and no timer:
    the notes change on the research loop's schedule, and a reload is the
    dashboard's own gesture — `shortcut: one load per mount and per Retry, add a
    poll if the panel must track the loop live`. */
export function ScaledownNotesPanel() {
  const [status, setStatus] = useState<ScaleDownStatus | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [research, setResearch] = useState<ScaleDownResearch | null>(null);
  const [researchError, setResearchError] = useState<string | null>(null);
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
      setStatusError(null);
      setResearchError(null);
      const [s, r] = await Promise.allSettled([getScaleDownStatus(), getScaleDownResearch()]);
      if (!alive) return;
      if (s.status === "fulfilled") setStatus(s.value);
      else setStatusError(apiError(s.reason, "Could not load ScaleDown status."));
      if (r.status === "fulfilled") setResearch(r.value);
      else setResearchError(apiError(r.reason, "Could not load ScaleDown research notes."));
      setLoading(false);
    })();
    return () => {
      alive = false;
    };
  }, [attempt]);

  return (
    <ScaledownNotesView
      loading={loading}
      status={status}
      statusError={statusError}
      research={research}
      researchError={researchError}
      onRetry={() => setAttempt((n) => n + 1)}
    />
  );
}
