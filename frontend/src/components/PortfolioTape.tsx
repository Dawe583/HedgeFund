import type { Portfolio } from "../api/portfolio";
import { prettyLabel } from "./labels";
import { locale } from "./ui";
import { Tape, type Cell } from "./TerminalTape";

const pct = new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 1 });
const signedPct = new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 1, signDisplay: "exceptZero" });

/** The book at a glance: value, P/L, and how concentrated it is.
    Effective N is 1 / sum(w^2) over position weights: the number of equal
    positions that would carry the same concentration. */
export function PortfolioTape({ data }: { data: Portfolio }) {
  const money = new Intl.NumberFormat(locale, { style: "currency", currency: data.base_currency, maximumFractionDigits: 0 });
  const open = data.rows.filter((r) => r.closed_on == null);
  const value = (r: Portfolio["rows"][number]) => r.market_value ?? r.observed_value;
  const total = open.reduce((a, r) => a + Math.max(value(r), 0), 0);
  const weights = total > 0 ? open.map((r) => Math.max(value(r), 0) / total) : [];
  const hhi = weights.reduce((a, w) => a + w * w, 0);
  const top = open.reduce<Portfolio["rows"][number] | null>((best, r) => (best == null || value(r) > value(best) ? r : best), null);
  const byClass = new Map<string, number>();
  for (const r of open) byClass.set(r.asset_class ?? "other", (byClass.get(r.asset_class ?? "other") ?? 0) + Math.max(value(r), 0));
  const [topClass, topClassValue] = [...byClass.entries()].sort((a, b) => b[1] - a[1])[0] ?? ["", 0];
  const priced = open.filter((r) => r.delta != null);
  const pl = priced.reduce((a, r) => a + (r.delta ?? 0), 0);
  const plBase = priced.reduce((a, r) => a + r.book_value, 0);
  const cells: Cell[] = [
    { label: "Market value", value: money.format(data.total_market ?? data.total_book) },
    { label: "Book value", value: money.format(data.total_book) },
    {
      label: "Unrealized P/L",
      value: priced.length ? `${money.format(pl)}${plBase > 0 ? ` · ${signedPct.format(pl / plBase)}` : ""}` : "not priced",
      tone: !priced.length || pl === 0 ? "muted" : pl > 0 ? "up" : "down",
    },
    { label: "Dividends", value: money.format(data.total_dividends), tone: data.total_dividends ? undefined : "muted" },
    { label: "Positions", value: String(open.length) },
    {
      label: "Largest",
      value: top && total > 0 ? `${pct.format(Math.max(value(top), 0) / total)} · ${top.symbol ?? top.asset_name}` : "—",
      tone: top ? undefined : "muted",
    },
    {
      label: "Effective N",
      value: hhi > 0 ? `${(1 / hhi).toFixed(1)} of ${open.length}` : "—",
      tone: hhi > 0 ? (1 / hhi < 3 ? "warn" : undefined) : "muted",
    },
    {
      label: "Top class",
      value: total > 0 && topClass ? `${prettyLabel(topClass)} · ${pct.format(topClassValue / total)}` : "—",
      tone: total > 0 ? undefined : "muted",
    },
  ];
  return <Tape label="Portfolio summary" cells={cells} />;
}
