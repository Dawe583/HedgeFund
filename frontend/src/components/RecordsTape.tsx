import { useEffect, useState } from "react";
import { getSummary, type DashboardSummary } from "../api/dashboard";
import { locale } from "./ui";
import { Tape, type Cell } from "./TerminalTape";

const pct = new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 1 });

/** The balance sheet the records add up to. Leverage is liabilities over gross
    assets; cash share is cash over gross assets. */
export function RecordsTape() {
  const [s, setS] = useState<DashboardSummary | null>(null);
  useEffect(() => {
    let alive = true;
    getSummary().then((r) => alive && setS(r), () => {});
    return () => {
      alive = false;
    };
  }, []);
  const money = new Intl.NumberFormat(locale, {
    style: "currency",
    currency: s?.base_currency ?? "EUR",
    maximumFractionDigits: 0,
  });
  const gross = s ? s.financial_total + s.real_total : 0;
  const ratio = (x: number) => (gross > 0 ? pct.format(x / gross) : "—");
  const dash = (v: string | null | undefined): Cell["value"] => v || "—";
  const cells: Cell[] = [
    { label: "Net worth", value: dash(s && money.format(s.net_worth)), tone: s ? (s.net_worth < 0 ? "down" : undefined) : "muted" },
    { label: "Gross assets", value: dash(s && money.format(gross)), tone: s ? undefined : "muted" },
    { label: "Cash · share", value: dash(s && `${money.format(s.cash_total)} · ${ratio(s.cash_total)}`), tone: s ? undefined : "muted" },
    { label: "Investments", value: dash(s && money.format(s.investments_total)), tone: s ? undefined : "muted" },
    { label: "Real assets", value: dash(s && `${money.format(s.real_total)} · ${s.real_assets}`), tone: s ? undefined : "muted" },
    { label: "Debts", value: dash(s && `${money.format(s.liabilities_total)} · ${s.liabilities}`), tone: s ? (s.liabilities_total > 0 ? "warn" : undefined) : "muted" },
    {
      label: "Leverage",
      value: dash(s && ratio(s.liabilities_total)),
      tone: s ? undefined : "muted",
    },
    {
      label: "Last situation",
      value: dash(s && `${s.as_of ? new Date(s.as_of).toLocaleDateString(locale, { day: "numeric", month: "short", year: "numeric" }) : "none"} · ${s.institutions} ${s.institutions === 1 ? "account" : "accounts"}`),
      tone: s ? undefined : "muted",
    },
  ];
  return <Tape label="Balance sheet summary" cells={cells} />;
}
