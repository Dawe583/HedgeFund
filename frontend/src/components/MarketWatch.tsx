import { useEffect, useState } from "react";
import { getMarketWatch, type WatchQuote } from "../api/prices";
import { Area, AreaChart, ResponsiveContainer, Tooltip, YAxis } from "recharts";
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
  const [open, setOpen] = useState<string | null>(null);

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
            <li key={q.symbol} className="-mb-px -mr-px border-b border-r border-hair">
              <button
                type="button"
                aria-pressed={open === q.symbol}
                onClick={() => setOpen(open === q.symbol ? null : q.symbol)}
                className={"block w-full px-3 py-2.5 text-left transition " + (open === q.symbol ? "bg-olive-tint" : "hover:bg-tint")}
              >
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
              </button>
            </li>
          ))}
        </ul>
      )}
      {rows?.find((q) => q.symbol === open && (q.history?.length ?? 0) > 1) && (
        <WatchDetail q={rows.find((q) => q.symbol === open)!} />
      )}
    </section>
  );
}

/** One market opened up: its last 60 closes and the statistics read off them. */
function WatchDetail({ q }: { q: WatchQuote }) {
  const h = q.history ?? [];
  const hi = Math.max(...h);
  const lo = Math.min(...h);
  const last = h[h.length - 1];
  const drawdown = (last / hi - 1) * 100;
  const range = (lo > 0 ? hi / lo - 1 : 0) * 100;
  const data = h.map((c, i) => ({ i, c }));
  const stats: [string, string][] = [
    ["Last", fmtPrice(last)],
    ["Day", q.change_pct == null ? "—" : `${pctFmt.format(q.change_pct)}%`],
    ["1M", q.return_1m_pct == null ? "—" : `${pctFmt.format(q.return_1m_pct)}%`],
    ["σ 30d ann.", q.vol_30d_pct == null ? "—" : `${q.vol_30d_pct.toFixed(1)}%`],
    ["60-session high", fmtPrice(hi)],
    ["60-session low", fmtPrice(lo)],
    ["From high", `${pctFmt.format(drawdown)}%`],
    ["High/low range", `${range.toFixed(1)}%`],
  ];
  return (
    <div className="grid gap-4 border-t border-hair px-3 py-3 lg:grid-cols-[1fr_18rem]">
      <div>
        <p className="mb-1 text-xs text-ink-soft">
          <span className="font-display text-base text-ink">{q.label}</span> · {q.symbol} · last {h.length} closes
        </p>
        <div className="h-40">
          <ResponsiveContainer width="100%" height="100%">
            <AreaChart data={data} margin={{ top: 4, right: 0, bottom: 0, left: 0 }}>
              <defs>
                <linearGradient id="watchFill" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="var(--color-olive)" stopOpacity={0.25} />
                  <stop offset="100%" stopColor="var(--color-olive)" stopOpacity={0} />
                </linearGradient>
              </defs>
              <YAxis
                domain={["dataMin", "dataMax"]}
                orientation="right"
                width={56}
                tickLine={false}
                axisLine={false}
                tickFormatter={(v) => fmtPrice(Number(v))}
                tick={{ fontSize: 10, fill: "var(--color-ink-faint)" }}
              />
              <Tooltip
                cursor={{ stroke: "var(--color-rule)" }}
                contentStyle={{ background: "var(--color-surface)", border: "1px solid var(--color-rule)", fontSize: 12 }}
                labelFormatter={(i) => `${h.length - Number(i) - 1} sessions ago`}
                formatter={(v) => [fmtPrice(Number(v)), "Close"]}
              />
              <Area type="monotone" dataKey="c" stroke="var(--color-olive)" strokeWidth={1.5} fill="url(#watchFill)" isAnimationActive={false} />
            </AreaChart>
          </ResponsiveContainer>
        </div>
      </div>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-2 self-center text-sm">
        {stats.map(([k, v]) => (
          <div key={k}>
            <dt className="text-[0.6rem] uppercase tracking-[0.12em] text-olive">{k}</dt>
            <dd className="tabular-nums text-ink">{v}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}
