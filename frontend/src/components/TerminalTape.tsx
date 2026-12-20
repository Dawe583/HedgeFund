import type { TradingPosition, TradingRailsStatus, TradingSignalsToday, TradingStatus, TradingValidationQueue } from "../api/trading";
import { useEffect, useState } from "react";
import { fmtAge } from "./tradingAge";
import { feedSummary } from "./tradingStatus";
import { locale } from "./ui";

const usd = new Intl.NumberFormat(locale, { style: "currency", currency: "USD", maximumFractionDigits: 0 });

export type Cell = { label: string; value: string; tone?: "up" | "down" | "warn" | "muted" };

const TONE: Record<NonNullable<Cell["tone"]>, string> = {
  up: "text-up",
  down: "text-down",
  warn: "text-warn",
  muted: "text-ink-faint",
};

/** The desk at a glance: one dense, ruled row of the figures a trader reads first. */
export function TerminalTape({
  status,
  positions,
  rails,
  signals,
  queue,
}: {
  status: TradingStatus | null;
  positions: TradingPosition[] | null;
  rails: TradingRailsStatus | null;
  signals: TradingSignalsToday | null;
  queue: TradingValidationQueue | null;
}) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 15_000);
    return () => window.clearInterval(id);
  }, []);
  const running = status?.engine_state === "running";
  const feeds = feedSummary(status?.bots, now);
  const tickAge =
    status?.last_tick_at != null
      ? fmtAge(Math.max(0, (now - new Date(status.last_tick_at).getTime()) / 1000))
      : null;
  const gross = positions?.reduce((sum, p) => sum + Math.abs(p.qty * p.entry_price), 0) ?? null;
  const longs = positions?.filter((p) => p.side.toLowerCase().startsWith("l") || p.side.toLowerCase() === "buy").length ?? 0;
  const engineValue =
    status == null
      ? "—"
      : !running
        ? "Offline"
        : feeds.stale > 0
          ? `Running · ${feeds.stale}/${feeds.total} stale`
          : `Running${tickAge ? ` · ${tickAge}` : ""}`;
  const engineTone: Cell["tone"] =
    status == null ? "muted" : !running || feeds.stale > 0 ? "warn" : "up";
  const cells: Cell[] = [
    {
      label: "Engine",
      value: engineValue,
      tone: engineTone,
    },
    { label: "Venue", value: status?.venue === "hyperliquid" ? "Hyperliquid paper" : "Control paper" },
    {
      label: "Open positions",
      value: positions == null ? "—" : positions.length ? `${positions.length} · ${longs}L/${positions.length - longs}S` : "0",
      tone: positions?.length ? undefined : "muted",
    },
    { label: "Gross notional", value: gross == null ? "—" : usd.format(gross), tone: gross ? undefined : "muted" },
    { label: "Signals today", value: signals == null ? "—" : String(signals.signals.length), tone: signals?.signals.length ? undefined : "muted" },
    {
      label: "Validation",
      value: queue == null ? "—" : `${queue.awaiting.length} queued · ${queue.failures.length} failed`,
      tone: queue?.failures.length ? "down" : queue == null ? "muted" : undefined,
    },
    {
      label: "Kill-switch",
      value: rails == null ? "—" : !rails.manual_killswitch_available ? "Unavailable" : rails.manual_killswitch ? "Tripped" : "Armed",
      tone: rails == null || !rails.manual_killswitch_available ? "muted" : rails.manual_killswitch ? "down" : "up",
    },
    {
      label: "Strategies",
      value: status == null ? "—" : `${status.strategies_registered} reg · ${status.validations_total} val`,
      tone: status?.strategies_registered ? undefined : "muted",
    },
  ];
  return <Tape label="Desk summary" cells={cells} />;
}

/** One dense, ruled row of labelled figures: the terminal strip every page opens with. */
export function Tape({ label, cells }: { label: string; cells: Cell[] }) {
  return (
    <dl
      aria-label={label}
      className="grid grid-cols-2 overflow-hidden rounded-sm border border-rule bg-surface sm:grid-cols-4 xl:grid-cols-8"
    >
      {cells.map((c) => (
        <div key={c.label} className="-mb-px -mr-px border-b border-r border-hair px-3 py-2.5">
          <dt className="text-[0.6rem] font-medium uppercase tracking-[0.14em] text-olive">{c.label}</dt>
          <dd className={"mt-1 truncate text-sm tabular-nums " + (c.tone ? TONE[c.tone] : "text-ink")}>{c.value}</dd>
        </div>
      ))}
    </dl>
  );
}
