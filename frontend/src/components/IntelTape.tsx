import { useEffect, useState } from "react";
import type { AlertsStream, IntelligenceBudget, IntelligenceFeed } from "../api/intelligence";
import { fmtAge } from "./tradingAge";
import { Tape, type Cell } from "./TerminalTape";

const DAY_MS = 86_400_000;

/** The signal picture at a glance: what is firing, how loud, and how fresh. */
export function IntelTape({
  alerts,
  feed,
  budget,
}: {
  alerts: AlertsStream | null;
  feed: IntelligenceFeed | null;
  budget: IntelligenceBudget | null;
}) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 15_000);
    return () => window.clearInterval(id);
  }, []);
  const items = alerts?.available ? alerts.items : [];
  const count = (sev: string) => items.filter((a) => a.severity === sev).length;
  const crit = count("critical");
  const warn = count("warning");
  const recent = feed?.available ? feed.items.filter((i) => now - new Date(i.ts).getTime() < DAY_MS).length : null;
  const newest = [...items.map((a) => a.ts), ...(feed?.items ?? []).map((i) => i.ts)]
    .map((t) => new Date(t).getTime())
    .filter((t) => !Number.isNaN(t))
    .sort((a, b) => b - a)[0];
  const used = budget?.available && budget.daily_budget ? (budget.used ?? 0) / budget.daily_budget : null;
  const na = alerts == null || !alerts.available;
  const cells: Cell[] = [
    { label: "Critical", value: na ? "—" : String(crit), tone: na ? "muted" : crit ? "down" : "up" },
    { label: "Warnings", value: na ? "—" : String(warn), tone: na ? "muted" : warn ? "warn" : "up" },
    { label: "Info", value: na ? "—" : String(count("info")), tone: na ? "muted" : undefined },
    { label: "Stream 24 h", value: recent == null ? "—" : String(recent), tone: recent ? undefined : "muted" },
    { label: "Sources", value: feed?.available ? String(feed.sources.length) : "—", tone: feed?.sources.length ? undefined : "muted" },
    { label: "Last signal", value: newest ? `${fmtAge(Math.max(0, (now - newest) / 1000))} ago` : "—", tone: newest ? undefined : "muted" },
    {
      label: "AI budget",
      value: used == null ? "—" : `${Math.round(used * 100)}% used`,
      tone: used == null ? "muted" : used > 0.9 ? "down" : used > 0.7 ? "warn" : undefined,
    },
    {
      label: "Remaining",
      value: budget?.available && budget.remaining != null ? String(budget.remaining) : "—",
      tone: budget?.available ? undefined : "muted",
    },
  ];
  return <Tape label="Signal summary" cells={cells} />;
}
