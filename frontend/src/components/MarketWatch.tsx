import { useEffect, useState } from "react";
import { getQuote, type PriceQuote } from "../api/prices";
import { locale } from "./ui";

/** The reference markets the desk reads against: crypto, metals, the dollar and US equity. */
const WATCH = [
  { symbol: "BTC-USD", name: "Bitcoin" },
  { symbol: "ETH-USD", name: "Ether" },
  { symbol: "GC=F", name: "Gold" },
  { symbol: "SI=F", name: "Silver" },
  { symbol: "DX-Y.NYB", name: "Dollar index" },
  { symbol: "^GSPC", name: "S&P 500" },
  { symbol: "^NDX", name: "Nasdaq 100" },
  { symbol: "EURUSD=X", name: "EUR/USD" },
] as const;

const REFRESH_MS = 60_000;

type Row = PriceQuote | "error" | undefined;

function fmtPrice(q: PriceQuote): string {
  const digits = q.price < 10 ? 4 : q.price < 1000 ? 2 : 0;
  return new Intl.NumberFormat(locale, { minimumFractionDigits: digits, maximumFractionDigits: digits }).format(q.price);
}

function fmtDay(iso: string): string {
  return new Date(iso + "T00:00:00").toLocaleDateString(locale, { day: "numeric", month: "short" });
}

/** Latest closes for the reference markets, refreshed every minute while the page is open. */
export function MarketWatch() {
  const [rows, setRows] = useState<Record<string, Row>>({});
  const [at, setAt] = useState<Date | null>(null);

  useEffect(() => {
    let alive = true;
    const load = () =>
      Promise.allSettled(WATCH.map((w) => getQuote(w.symbol))).then((res) => {
        if (!alive) return;
        setRows(Object.fromEntries(WATCH.map((w, i) => [w.symbol, res[i].status === "fulfilled" ? res[i].value : "error"])));
        setAt(new Date());
      });
    load();
    const id = window.setInterval(load, REFRESH_MS);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, []);

  return (
    <section aria-label="Market watch" className="rounded-sm border border-rule bg-surface">
      <header className="flex items-baseline justify-between border-b border-hair px-3 py-2">
        <h2 className="text-[0.65rem] font-medium uppercase tracking-[0.14em] text-olive">Market watch</h2>
        <span className="text-[0.65rem] tabular-nums text-ink-faint">
          {at ? `updated ${at.toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" })} · every 60 s` : "loading…"}
        </span>
      </header>
      <ul className="grid grid-cols-2 sm:grid-cols-4 xl:grid-cols-8">
        {WATCH.map((w) => {
          const q = rows[w.symbol];
          return (
            <li key={w.symbol} className="-mb-px -mr-px border-b border-r border-hair px-3 py-2.5">
              <div className="flex items-baseline justify-between gap-2">
                <span className="truncate text-xs text-ink-soft">{w.name}</span>
                <span className="text-[0.6rem] uppercase tracking-wider text-ink-faint">{q && q !== "error" ? q.currency ?? "" : ""}</span>
              </div>
              <div className="mt-0.5 font-display text-xl leading-tight tabular-nums text-ink">
                {q === undefined ? "…" : q === "error" ? <span className="text-ink-faint">—</span> : fmtPrice(q)}
              </div>
              <div className="truncate text-[0.6rem] tabular-nums text-ink-faint">
                {q && q !== "error" ? `${w.symbol} · ${fmtDay(q.as_of)}` : q === "error" ? `${w.symbol} · no quote` : w.symbol}
              </div>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
