import type { TradingPosition, TradingVenue } from "../api/trading.ts";
import type { OverviewFund } from "../api/overview.ts";
import { money } from "./money.ts";

export const stamp = (iso: string | null | undefined) => iso ? new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "Not recorded";

export function engineEquityTile(venue: TradingVenue, equity: OverviewFund["trading_equity"] | undefined, paper: OverviewFund["paper"] | undefined): { label: string; amount: string; note: string } {
  if (venue === "hyperliquid") {
    const main = paper?.main_equity;
    return main != null && paper
      ? { label: "Main book equity · Hyperliquid", amount: money(paper.currency).format(main), note: `Marked book equity · oldest input ${stamp(paper.as_of)}` }
      : { label: "Main book equity · Hyperliquid", amount: "—", note: "Main book valuation unavailable" };
  }
  if (equity?.available && equity.currency) {
    return { label: "Engine equity · ledger DB", amount: equity.value == null ? "—" : money(equity.currency).format(equity.value), note: `Shared-ledger engine reading · ${stamp(equity.as_of)}` };
  }
  return { label: "Engine equity · ledger DB", amount: "—", note: "No portfolio equity in the ledger DB" };
}

export type FundView = "overview" | "capital" | "risk" | "research" | "operations" | "reports";
export const FUND_VIEWS: { key: FundView; label: string; detail: string }[] = [
  { key: "overview", label: "Overview", detail: "Your fund, at a glance" },
  { key: "capital", label: "Capital & accounts", detail: "Where your capital lives" },
  { key: "risk", label: "Risk monitor", detail: "Exposure & protective rails" },
  { key: "research", label: "Strategy lab", detail: "Evidence before allocation" },
  { key: "operations", label: "Operations", detail: "The work behind the fund" },
  { key: "reports", label: "Reports & exports", detail: "A portable record" },
];

export type FundDestination = "dashboard" | "portfolio" | "trading" | "desk" | "intel" | "records" | "profile";

/** Entry notional is not marked-to-market exposure, nor margin. */
export function entryExposure(positions: TradingPosition[]) {
  let long = 0;
  let short = 0;
  for (const p of positions) {
    const notional = Math.abs(p.qty * p.entry_price);
    if (p.side.toLowerCase() === "long") long += notional;
    else if (p.side.toLowerCase() === "short") short += notional;
  }
  return { long, short, gross: long + short, net: long - short };
}

export function percent(value: number | null | undefined, digits = 1): string {
  return value == null || !Number.isFinite(value) ? "—" : `${(value * 100).toFixed(digits)}%`;
}

/** Neutralize spreadsheet formulae as well as quoting CSV delimiters. */
export function csvCell(value: unknown): string {
  const raw = value == null ? "" : String(value);
  const safe = /^[\s]*[=+@-]/.test(raw) && typeof value !== "number" ? `'${raw}` : raw;
  return `"${safe.replaceAll('"', '""')}"`;
}

export function toCsv(rows: Record<string, unknown>[]): string {
  if (!rows.length) return "";
  const keys = [...new Set(rows.flatMap(Object.keys))];
  return [keys.map(csvCell).join(","), ...rows.map(row => keys.map(key => csvCell(row[key])).join(","))].join("\r\n");
}

export interface JournalItem { id: string; text: string; done: boolean; createdAt: string }
export const JOURNAL_KEY = "aurelio-fund-journal-v1";
export function readJournal(raw: string | null): JournalItem[] {
  try {
    const data: unknown = JSON.parse(raw ?? "[]");
    if (!Array.isArray(data)) return [];
    return data.filter((row): row is JournalItem => row != null && typeof row === "object" &&
      typeof row.id === "string" && typeof row.text === "string" && typeof row.done === "boolean" && typeof row.createdAt === "string");
  } catch { return []; }
}

export function downloadFile(name: string, content: string, type: string) {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = name;
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
