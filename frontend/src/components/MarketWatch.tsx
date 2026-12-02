import { useEffect, useState } from "react";
import { getMarketWatch, type WatchQuote } from "../api/prices";
import { locale } from "./ui";

const REFRESH_MS = 60_000;

function fmtPrice(price: number): string {
  const digits = price < 10 ? 4 : price < 1000 ? 2 : 0;
  return new Intl.NumberFormat(locale, { minimumFractionDigits: digits, maximumFractionDigits: digits }).format(price);
}

const pctFmt = new Intl.NumberFormat(locale, { signDisplay: "exceptZero", minimumFractionDigits: 2, maximumFractionDigits: 2 });

function Spark({ values }: { values: number[] }) {
  if (values.length < 2) return null;
  const lo = Math.min(...values);
  const span = Math.max(...values) - lo || 1;
  const pts = values
    .map((v, i) => `${((i / (values.length - 1)) * 100).toFixed(2)},${(22 - ((v - lo) / span) * 20).toFixed(2)}`)
    .join(" ");
  return (
    <svg viewBox="0 0 100 24" preserveAspectRatio="none" aria-hidden="true" className="mt-1 h-6 w-full">
      <polyline points={pts} fill="none" stroke="currentColor" strokeWidth={1.25} vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

function tone(pct: number | null | undefined): string {
  return pct == null || pct === 0 ? "text-ink-faint" : pct > 0 ? "text-up" : "text-down";
}

function fmtDay(iso: string): string {
  return new Date(iso + "T00:00:00").toLocaleDateString(locale, { day: "numeric", month: "short" });
}

/** Latest closes for the reference markets, refreshed every minute while the page is open. */
export function MarketWatch() {
  const [rows, setRows] = useState<WatchQuote[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [at, setAt] = useState<Date | null>(null);

  useEffect(() => {
    let alive = true;
    const load = () =>
      getMarketWatch().then(
        (r) => {
          if (!alive) return;
          setRows(r);
          setFailed(false);
          setAt(new Date());
        },
        () => alive && setFailed(true),
      );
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
          {failed && rows ? "stale · " : ""}{at ? `updated ${at.toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" })}` : "loading…"}
          <span className="hidden sm:inline"> · 1M return · σ = 30d realized vol, annualized</span>
        </span>
      </header>
      {rows === null ? (
        <p className="px-3 py-3 text-sm text-ink-faint">{failed ? "Market prices are unavailable right now." : "Loading prices…"}</p>
      ) : (
        <ul className="grid grid-cols-2 sm:grid-cols-4 xl:grid-cols-8">
          {rows.map((q) => (
            <li key={q.symbol} className="-mb-px -mr-px border-b border-r border-hair px-3 py-2.5">
              <div className="flex items-baseline justify-between gap-2">
                <span className="truncate text-xs text-ink-soft">{q.label}</span>
                <span className={"text-xs tabular-nums " + tone(q.change_pct)}>
                  {q.change_pct == null ? "" : `${pctFmt.format(q.change_pct)}%`}
                </span>
              </div>
              <div className="mt-0.5 font-display text-xl leading-tight tabular-nums text-ink">
                {q.price == null ? <span className="text-ink-faint">—</span> : fmtPrice(q.price)}
              </div>
              <div className={tone(q.return_1m_pct)}>
                <Spark values={q.history ?? []} />
              </div>
              <div className="truncate text-[0.6rem] tabular-nums text-ink-faint">
                {q.price == null
                  ? `${q.symbol} · no quote`
                  : [
                      q.return_1m_pct != null && `1M ${pctFmt.format(q.return_1m_pct)}%`,
                      q.vol_30d_pct != null && `σ ${q.vol_30d_pct.toFixed(0)}%`,
                      q.as_of && fmtDay(q.as_of),
                    ]
                      .filter(Boolean)
                      .join(" · ")}
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
