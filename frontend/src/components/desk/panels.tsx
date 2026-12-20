/* Portions ported from OpenTerminal (https://github.com/ErTasselli/OpenTerminal), MIT — see THIRD_PARTY/README.md. */
import { useId, useMemo, useState } from "react";
import { Treemap, ResponsiveContainer } from "recharts";
import {
  getAllocation, getCrypto, getCryptoGlobal, getEarningsCalendar, getEarningsHistory, getEconCalendar,
  getHeatmap, getInsider, getMacro, getNews, getOptions, getQuotes, getRecap,
  getScreener, getSectors, getShortVolume,
  type CalendarEvent, type EconEvent, type InsiderTx, type NewsItem, type Quote, type ScreenerRow,
} from "../../api/market";
import { ago, compact, day, pct, pctFmt, priceFmt, tdCls, thCls, tone, useFetch } from "./common";
import { heatmapLabelLayout } from "./heatmapLabel";
import { Body, Panel } from "./Panel";

/* The desk's read-only screens. Each is a small table or list inside the
   shared Panel, driven by useFetch against the /api/market endpoints — the
   OpenTerminal screens rebuilt in the Aurelio sheet style. */

const INDEX_SYMBOLS = "^GSPC,^IXIC,^DJI,^RUT,^VIX,EURUSD=X,GC=F,CL=F,BTC-USD,^TNX";

function Stat({ k, v, cls = "" }: { k: string; v: string; cls?: string }) {
  return (
    <div className="px-2 py-1.5">
      <p className="text-[0.6rem] uppercase tracking-wide text-ink-faint">{k}</p>
      <p className={`text-sm tabular-nums ${cls}`}>{v}</p>
    </div>
  );
}

export function RecapPanel() {
  const { data, failed, err } = useFetch(getRecap, [], 120_000);
  return (
    <Panel title="Market recap" note={data ? `as of ${day(data.updatedAt)}` : undefined}>
      <Body data={data} failed={failed} err={err}>
        {data && (
          <div className="px-3 py-2">
            <p className="text-sm leading-relaxed">{data.summary}</p>
            <div className="mt-2 grid grid-cols-2 gap-px border border-hair bg-hair sm:grid-cols-4">
              {data.indexes.slice(0, 8).map((q) => (
                <div key={q.symbol} className="bg-surface px-2 py-1.5">
                  <p className="text-[0.6rem] uppercase tracking-wide text-ink-faint">{q.symbol}</p>
                  <p className="text-sm tabular-nums">
                    {priceFmt(q.price)} <span className={tone(q.changePercent)}>{pct(q.changePercent)}</span>
                  </p>
                </div>
              ))}
            </div>
            <div className="mt-2 grid gap-4 sm:grid-cols-2">
              <Movers title="Top gainers" rows={data.gainers} />
              <Movers title="Top losers" rows={data.losers} />
            </div>
          </div>
        )}
      </Body>
    </Panel>
  );
}

function Movers({ title, rows }: { title: string; rows: ScreenerRow[] }) {
  return (
    <div>
      <p className="mb-1 text-[0.65rem] uppercase tracking-wide text-ink-faint">{title}</p>
      <table className="w-full">
        <tbody>
          {rows.slice(0, 5).map((r) => (
            <tr key={r.symbol} className="border-t border-hair">
              <td className={tdCls + " font-medium"}>{r.symbol}</td>
              <td className={tdCls + " text-right"}>{priceFmt(r.price)}</td>
              <td className={tdCls + " text-right " + tone(r.changePercent)}>{pct(r.changePercent)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function QuotePanel({ symbol }: { symbol: string }) {
  const { data, failed, err } = useFetch(() => getQuotes(symbol), [symbol], 60_000);
  const q: Quote | undefined = data?.[0];
  return (
    <Panel title={`Quote · ${symbol}`} note={q?.source ? `source ${q.source}` : undefined}>
      <Body data={data} failed={failed} err={err}>
        {q && (
          <>
            <div className="flex flex-wrap items-baseline gap-x-3 px-3 pt-2">
              <span className="text-xl tabular-nums font-semibold">{priceFmt(q.price)}</span>
              <span className={`text-sm tabular-nums ${tone(q.change)}`}>
                {q.change != null ? pctFmt.format(q.change) : "—"} ({pct(q.changePercent)})
              </span>
              <span className="text-xs text-ink-faint">{q.name ?? ""}{q.exchange ? ` · ${q.exchange}` : ""}{q.currency ? ` · ${q.currency}` : ""}</span>
            </div>
            <div className="mt-1 grid grid-cols-3 gap-px border-t border-hair bg-hair sm:grid-cols-6">
              <Stat k="Open" v={priceFmt(q.open)} />
              <Stat k="High" v={priceFmt(q.high)} />
              <Stat k="Low" v={priceFmt(q.low)} />
              <Stat k="Prev close" v={priceFmt(q.previousClose)} />
              <Stat k="Volume" v={compact(q.volume)} />
              <Stat k="Mkt cap" v={compact(q.marketCap)} />
              <Stat k="P/E" v={q.pe == null ? "—" : q.pe.toFixed(1)} />
              <Stat k="EPS" v={q.eps == null ? "—" : q.eps.toFixed(2)} />
              <Stat k="52w high" v={priceFmt(q.week52High)} />
              <Stat k="52w low" v={priceFmt(q.week52Low)} />
              <Stat k="Beta" v={q.beta == null ? "—" : q.beta.toFixed(2)} />
              <Stat k="Div yield" v={q.dividendYield == null ? "—" : pct(q.dividendYield)} />
            </div>
          </>
        )}
      </Body>
    </Panel>
  );
}

export function IndexTape() {
  const { data, failed } = useFetch(() => getQuotes(INDEX_SYMBOLS), [], 60_000);
  return (
    <div className="overflow-x-auto rounded-sm border border-rule bg-surface">
      <ul className="flex min-w-max divide-x divide-hair">
        {data?.map((q) => (
          <li key={q.symbol} className="flex items-baseline gap-2 px-3 py-1.5">
            <span className="text-[0.65rem] font-medium text-ink-soft">{q.symbol}</span>
            <span className="text-xs tabular-nums">{priceFmt(q.price)}</span>
            <span className={`text-xs tabular-nums ${tone(q.changePercent)}`}>{pct(q.changePercent)}</span>
          </li>
        )) ?? (
          <li className="px-3 py-1.5 text-xs text-ink-faint">{failed ? "Market tape unavailable." : "Loading tape…"}</li>
        )}
      </ul>
    </div>
  );
}

export function NewsFeed({ symbol }: { symbol?: string }) {
  const { data, failed, err } = useFetch(() => getNews(symbol), [symbol], 120_000);
  return (
    <Panel title={symbol ? `News · ${symbol}` : "Market news"}>
      <Body data={data} failed={failed} err={err}>
        <ul className="divide-y divide-hair">
          {(data ?? []).slice(0, 12).map((n: NewsItem, i) => (
            <li key={i}>
              <a href={n.link} target="_blank" rel="noreferrer" className="block px-3 py-1.5 hover:bg-surface-2">
                <span className="text-sm">{n.title}</span>
                <span className="ml-2 text-[0.65rem] text-ink-faint">{n.publisher ?? ""} {ago(n.publishedAt)}</span>
              </a>
            </li>
          ))}
        </ul>
      </Body>
    </Panel>
  );
}

export function ScreenerPanel({ onPick, onOpenFundamentals }: {
  onPick?: (s: string) => void;
  onOpenFundamentals?: (row: ScreenerRow) => void;
}) {
  const [sector, setSector] = useState("");
  const [changeMin, setChangeMin] = useState("");
  const [sort, setSort] = useState<{ key: string; dir: "asc" | "desc" }>({ key: "changePercent", dir: "desc" });
  const { data, failed, err } = useFetch(
    () => getScreener({
      sector: sector || undefined,
      changeMin: changeMin === "" ? undefined : Number(changeMin),
      sort: sort.key, dir: sort.dir, limit: 60,
    }),
    [sector, changeMin, sort],
    120_000,
  );
  const sectors = useMemo(() => {
    const s = new Set<string>();
    data?.forEach((r) => r.sector && s.add(r.sector));
    return [...s].sort();
  }, [data]);
  const header = (key: string, label: string) => (
    <th className={thCls}>
      <button onClick={() => setSort((s) => ({ key, dir: s.key === key && s.dir === "desc" ? "asc" : "desc" }))}>
        {label}{sort.key === key ? (sort.dir === "desc" ? " ↓" : " ↑") : ""}
      </button>
    </th>
  );
  return (
    <Panel
      title="Screener"
      note={
        <span className="flex items-center gap-2">
          <select value={sector} onChange={(e) => setSector(e.target.value)} className="bg-transparent text-[0.65rem] text-ink-soft">
            <option value="">all sectors</option>
            {sectors.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
          <input value={changeMin} onChange={(e) => setChangeMin(e.target.value)} placeholder="min Δ%"
            className="w-16 border-b border-hair bg-transparent text-[0.65rem] text-ink outline-none placeholder:text-ink-faint" />
        </span>
      }
    >
      <Body data={data} failed={failed} err={err}>
        <div className="max-h-[420px] overflow-auto">
          <table className="w-full">
            <thead className="sticky top-0 bg-surface">
              <tr className="border-b border-hair">
                {header("symbol", "Symbol")}{header("price", "Price")}{header("changePercent", "Δ%")}
                {header("marketCap", "Mkt cap")}{header("volume", "Vol")}<th className={thCls}>Sector</th>
              </tr>
            </thead>
            <tbody>
              {(data ?? []).map((r) => (
                <tr key={r.symbol} className="border-b border-hair/60 hover:bg-surface-2">
                  <td className={tdCls}>
                    <button className="font-medium underline decoration-hair underline-offset-2 hover:decoration-ink" onClick={() => { onPick?.(r.symbol); onOpenFundamentals?.(r); }}>
                      {r.symbol}
                    </button>
                  </td>
                  <td className={tdCls + " text-right"}>{priceFmt(r.price)}</td>
                  <td className={tdCls + " text-right " + tone(r.changePercent)}>{pct(r.changePercent)}</td>
                  <td className={tdCls + " text-right"}>{compact(r.marketCap)}</td>
                  <td className={tdCls + " text-right"}>{compact(r.volume)}</td>
                  <td className={tdCls + " text-ink-faint"}>{r.sector ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Body>
    </Panel>
  );
}

export function HeatmapPanel() {
  const { data, failed, err } = useFetch(getHeatmap, [], 300_000);
  const tree = useMemo(() => {
    const bySector = new Map<string, { sector: string; children: { name: string; size: number; change: number | null; sector: string }[] }>();
    for (const c of data ?? []) {
      if (!bySector.has(c.sector)) bySector.set(c.sector, { sector: c.sector, children: [] });
      bySector.get(c.sector)!.children.push({ name: c.symbol, size: c.marketCap, change: c.changePercent, sector: c.sector });
    }
    return [...bySector.values()];
  }, [data]);
  return (
    <Panel title="Heatmap" note="size = market cap, colour = Δ%">
      <Body data={data} failed={failed} err={err}>
        <div style={{ height: 320 }}>
          <ResponsiveContainer>
            <Treemap
              data={tree}
              dataKey="size"
              nameKey="name"
              content={<HeatCell />}
              isAnimationActive={false}
            />
          </ResponsiveContainer>
        </div>
      </Body>
    </Panel>
  );
}

function HeatCell(props: {
  x?: number; y?: number; width?: number; height?: number; name?: string; change?: number | null;
  sector?: string; children?: unknown[];
}) {
  const { x = 0, y = 0, width = 0, height = 0, name, change, sector, children } = props;
  const clipId = `heat-cell-${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;
  if (width < 4 || height < 4) return <g />;
  if (children?.length) return <g />;
  const v = change ?? 0;
  const a = Math.min(0.85, Math.abs(v) / 4);
  const fill = v >= 0 ? `rgba(47,107,47,${a})` : `rgba(163,59,59,${a})`;
  const label = heatmapLabelLayout(width, height, change);
  const accessible = [name, sector, label.accessibleValue].filter(Boolean).join(" · ");
  return (
    <g>
      <title>{accessible}</title>
      <rect x={x} y={y} width={width} height={height} fill={fill} stroke="var(--color-surface)" strokeWidth={1} />
      {label.mode !== "none" && (
        <>
          <clipPath id={clipId} clipPathUnits="userSpaceOnUse">
            <rect x={x} y={y} width={width} height={height} />
          </clipPath>
          <g clipPath={`url(#${clipId})`}>
            {label.mode === "full" && (
              <text x={x + 4} y={y + 13} fontSize={10} fill="var(--color-ink)" className="tabular-nums">
                {name}
              </text>
            )}
            <text x={x + 4} y={label.mode === "full" ? y + 25 : y + Math.min(14, height - 3)} fontSize={10} fill="var(--color-ink)" className="tabular-nums">
              {label.value}
            </text>
          </g>
        </>
      )}
    </g>
  );
}

export function CryptoPanel({ onPick }: { onPick?: (s: string) => void }) {
  const { data, failed, err } = useFetch(getCrypto, [], 120_000);
  const { data: global_ } = useFetch(getCryptoGlobal, [], 300_000);
  return (
    <Panel
      title="Crypto"
      note={global_ ? `mkt cap ${compact(global_.totalMarketCap)} · BTC dom ${global_.btcDominance?.toFixed(1) ?? "—"}%` : undefined}
    >
      <Body data={data} failed={failed} err={err}>
        <table className="w-full">
          <thead>
            <tr className="border-b border-hair">
              <th className={thCls}>#</th><th className={thCls}>Asset</th><th className={thCls + " text-right"}>Price</th>
              <th className={thCls + " text-right"}>24h</th><th className={thCls + " text-right"}>Mkt cap</th>
              <th className={thCls + " text-right"}>Volume</th>
            </tr>
          </thead>
          <tbody>
            {(data ?? []).map((c) => (
              <tr key={c.id} className="border-b border-hair/60 hover:bg-surface-2">
                <td className={tdCls + " text-ink-faint"}>{c.rank ?? "—"}</td>
                <td className={tdCls}>
                  <button className="font-medium underline decoration-hair underline-offset-2 hover:decoration-ink" onClick={() => onPick?.(`${c.symbol}-USD`)}>
                    {c.symbol}
                  </button>{" "}
                  <span className="text-ink-faint">{c.name}</span>
                </td>
                <td className={tdCls + " text-right"}>{priceFmt(c.price)}</td>
                <td className={tdCls + " text-right " + tone(c.changePercent24H)}>{pct(c.changePercent24H)}</td>
                <td className={tdCls + " text-right"}>{compact(c.marketCap)}</td>
                <td className={tdCls + " text-right"}>{compact(c.volume24h)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Body>
    </Panel>
  );
}

export function MacroPanel() {
  const [region, setRegion] = useState<"us" | "eu">("us");
  const { data, failed, err } = useFetch(() => getMacro(region), [region], 300_000);
  return (
    <Panel
      title={region === "us" ? "US macro" : "EU macro"}
      note={
        <span className="flex gap-2">
          {(["us", "eu"] as const).map((r) => (
            <button key={r} onClick={() => setRegion(r)}
              className={region === r ? "font-semibold text-ink underline underline-offset-2" : "text-ink-faint hover:text-ink"}>
              {r.toUpperCase()}
            </button>
          ))}
        </span>
      }
    >
      <Body data={data} failed={failed} err={err}>
        {data && (
          <>
            <div className="grid grid-cols-2 gap-px border-b border-hair bg-hair sm:grid-cols-4">
              {data.yields.map((y) => (
                <div key={y.label} className="bg-surface px-2 py-1.5">
                  <p className="text-[0.6rem] uppercase tracking-wide text-ink-faint">{y.label}</p>
                  <p className="text-sm tabular-nums">{y.value.toFixed(2)}{y.unit}</p>
                </div>
              ))}
            </div>
            <table className="w-full">
              <thead>
                <tr className="border-b border-hair">
                  <th className={thCls}>Index / ETF</th><th className={thCls + " text-right"}>Price</th>
                  <th className={thCls + " text-right"}>Δ%</th>
                </tr>
              </thead>
              <tbody>
                {data.indexes.map((q) => (
                  <tr key={q.symbol} className="border-b border-hair/60">
                    <td className={tdCls}>{q.symbol} <span className="text-ink-faint">{q.name ?? ""}</span></td>
                    <td className={tdCls + " text-right"}>{priceFmt(q.price)}</td>
                    <td className={tdCls + " text-right " + tone(q.changePercent)}>{pct(q.changePercent)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </>
        )}
      </Body>
    </Panel>
  );
}

export function EconCalendarPanel() {
  const { data, failed, err } = useFetch(getEconCalendar, [], 600_000);
  return (
    <Panel title="Econ calendar · week">
      <Body data={data} failed={failed} err={err}>
        <div className="max-h-[360px] overflow-auto">
          <table className="w-full">
            <thead className="sticky top-0 bg-surface">
              <tr className="border-b border-hair">
                <th className={thCls}>Date</th><th className={thCls}>Event</th><th className={thCls}>Ccy</th>
                <th className={thCls}>Imp</th><th className={thCls + " text-right"}>Fcst</th>
                <th className={thCls + " text-right"}>Prev</th><th className={thCls + " text-right"}>Act</th>
              </tr>
            </thead>
            <tbody>
              {(data ?? []).map((e: EconEvent, i) => (
                <tr key={i} className="border-b border-hair/60">
                  <td className={tdCls + " whitespace-nowrap text-ink-faint"}>{day(e.date)}</td>
                  <td className={tdCls}>{e.title}</td>
                  <td className={tdCls}>{e.country}</td>
                  <td className={tdCls + " " + (e.impact === "High" ? "text-down" : "text-ink-faint")}>{e.impact ?? "—"}</td>
                  <td className={tdCls + " text-right"}>{e.forecast ?? "—"}</td>
                  <td className={tdCls + " text-right"}>{e.previous ?? "—"}</td>
                  <td className={tdCls + " text-right"}>{e.actual ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Body>
    </Panel>
  );
}


export function PaperAllocationPanel() {
  const { data, failed, err } = useFetch(getAllocation, [], 60_000);
  return (
    <Panel title="Quant allocation · paper" note={data?.as_of ? `quotes ${ago(data.as_of.replace(" ", "T") + "Z")}` : undefined}>
      <Body data={data} failed={failed} err={err}>
        {data && data.targets.length === 0 && (
          <p className="px-3 py-3 text-sm text-ink-faint">No proposal yet — the market-data collector has not written enough causal history.</p>
        )}
        {data && data.targets.length > 0 && (
          <div>
            <table className="w-full">
              <thead>
                <tr className="border-b border-hair">
                  <th className={thCls}>Symbol</th><th className={thCls}>Side</th>
                  <th className={thCls + " text-right"}>Weight</th><th className={thCls + " text-right"}>20-bar</th>
                  <th className={thCls + " text-right"}>Funding</th><th className={thCls + " text-right"}>Score</th>
                </tr>
              </thead>
              <tbody>
                {data.targets.map((row) => (
                  <tr key={row.symbol} className="border-b border-hair/60">
                    <td className={tdCls + " font-medium"}>{row.symbol}</td>
                    <td className={tdCls + " " + (row.side === "long" ? "text-up" : "text-down")}>{row.side}</td>
                    <td className={tdCls + " text-right"}>{(row.weight * 100).toFixed(1)}%</td>
                    <td className={tdCls + " text-right " + tone(row.momentum20)}>{pct(row.momentum20 * 100)}</td>
                    <td className={tdCls + " text-right"}>{row.funding == null ? "—" : `${(row.funding * 100).toFixed(4)}%`}</td>
                    <td className={tdCls + " text-right " + tone(row.score)}>{row.score.toFixed(4)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="border-t border-hair px-3 py-2 text-[0.65rem] leading-relaxed text-ink-faint">
              {data.method}. Cash {(data.cash_weight * 100).toFixed(1)}%. Proposal only: {data.execution}.
            </p>
          </div>
        )}
      </Body>
    </Panel>
  );
}

export function EarningsCalendarPanel() {
  const { data, failed, err } = useFetch(() => getEarningsCalendar(14), [], 600_000);
  return (
    <Panel title="Earnings · next 14d">
      <Body data={data} failed={failed} err={err}>
        {data?.length === 0 && <p className="px-3 py-3 text-sm text-ink-faint">No earnings in the next 14 days across the tracked large caps.</p>}
        {(data?.length ?? 0) > 0 && <table className="w-full">
          <thead>
            <tr className="border-b border-hair">
              <th className={thCls}>Date</th><th className={thCls}>Symbol</th>
              <th className={thCls + " text-right"}>EPS est</th><th className={thCls + " text-right"}>Last EPS</th>
            </tr>
          </thead>
          <tbody>
            {(data ?? []).map((e: CalendarEvent) => (
              <tr key={e.symbol} className="border-b border-hair/60">
                <td className={tdCls + " whitespace-nowrap text-ink-faint"}>
                  {e.nextEarningsDate == null ? "—" : day(new Date(e.nextEarningsDate * 1000).toISOString())}
                </td>
                <td className={tdCls + " font-medium"}>{e.symbol}</td>
                <td className={tdCls + " text-right"}>{e.epsForecast == null ? "—" : e.epsForecast.toFixed(2)}</td>
                <td className={tdCls + " text-right"}>{e.epsActual == null ? "—" : e.epsActual.toFixed(2)}</td>
              </tr>
            ))}
          </tbody>
        </table>}
      </Body>
    </Panel>
  );
}

export function OptionsPanel({ symbol }: { symbol: string }) {
  const [expiration, setExpiration] = useState<string | undefined>(undefined);
  const { data, failed, err } = useFetch(() => getOptions(symbol, expiration), [symbol, expiration], 300_000);
  return (
    <Panel
      title={`Options · ${symbol}`}
      note={
        data?.expirationDates.length ? (
          <select aria-label="Option expiration" value={expiration ?? data.selectedDate ?? ""} onChange={(e) => setExpiration(e.target.value)}
            className="bg-transparent text-[0.65rem] text-ink-soft">
            {data.expirationDates.slice(0, 8).map((x) => (
              <option key={x} value={x}>{typeof x === "number" ? day(new Date(x * 1000).toISOString()) : x}</option>
            ))}
          </select>
        ) : undefined
      }
    >
      <Body data={data} failed={failed} err={err}>
        {data && (
          <div className="grid gap-4 sm:grid-cols-2">
            <OptionSide title="Calls" rows={data.calls} />
            <OptionSide title="Puts" rows={data.puts} />
          </div>
        )}
      </Body>
    </Panel>
  );
}

function OptionSide({ title, rows }: { title: string; rows: import("../../api/market").OptionQuote[] }) {
  return (
    <div className="px-3 py-2">
      <p className="mb-1 text-[0.65rem] uppercase tracking-wide text-ink-faint">{title}</p>
      <div className="max-h-[300px] overflow-auto">
        <table className="w-full">
          <thead className="sticky top-0 bg-surface">
            <tr className="border-b border-hair">
              <th className={thCls + " text-right"}>Strike</th><th className={thCls + " text-right"}>Bid</th>
              <th className={thCls + " text-right"}>Ask</th><th className={thCls + " text-right"}>Vol</th>
              <th className={thCls + " text-right"}>OI</th><th className={thCls + " text-right"}>IV</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((o) => (
              <tr key={o.strike} className={"border-b border-hair/60 " + (o.inTheMoney ? "bg-surface-2/60" : "")}>
                <td className={tdCls + " text-right font-medium"}>{o.strike}</td>
                <td className={tdCls + " text-right"}>{priceFmt(o.bid)}</td>
                <td className={tdCls + " text-right"}>{priceFmt(o.ask)}</td>
                <td className={tdCls + " text-right"}>{compact(o.volume)}</td>
                <td className={tdCls + " text-right"}>{compact(o.openInterest)}</td>
                <td className={tdCls + " text-right"}>{o.impliedVolatility == null ? "—" : `${(o.impliedVolatility * 100).toFixed(0)}%`}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export function SymbolExtras({ symbol }: { symbol: string }) {
  const { data: earnings, failed: eFail } = useFetch(() => getEarningsHistory(symbol), [symbol], 600_000);
  const { data: insider, failed: iFail } = useFetch(() => getInsider(symbol), [symbol], 600_000);
  const { data: shortVol, failed: sFail } = useFetch(() => getShortVolume(symbol), [symbol], 600_000);
  return (
    <div className="grid gap-4 lg:grid-cols-3">
      <Panel title={`Earnings history · ${symbol}`}>
        <Body data={earnings} failed={eFail}>
          <table className="w-full">
            <thead><tr className="border-b border-hair"><th className={thCls}>Date</th><th className={thCls + " text-right"}>EPS</th><th className={thCls + " text-right"}>Est</th><th className={thCls + " text-right"}>Surprise</th></tr></thead>
            <tbody>
              {(earnings ?? []).slice(0, 8).map((e, i) => (
                <tr key={i} className="border-b border-hair/60">
                  <td className={tdCls + " text-ink-faint"}>{day(e.date)}</td>
                  <td className={tdCls + " text-right"}>{e.epsActual == null ? "—" : e.epsActual.toFixed(2)}</td>
                  <td className={tdCls + " text-right"}>{e.epsEstimate == null ? "—" : e.epsEstimate.toFixed(2)}</td>
                  <td className={tdCls + " text-right " + tone(e.surprisePercent)}>{e.surprisePercent == null ? "—" : pct(e.surprisePercent)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Body>
      </Panel>
      <Panel title={`Insider · ${symbol}`}>
        <Body data={insider} failed={iFail}>
          <table className="w-full">
            <thead><tr className="border-b border-hair"><th className={thCls}>Date</th><th className={thCls}>Insider</th><th className={thCls}>Type</th><th className={thCls + " text-right"}>Shares</th><th className={thCls + " text-right"}>Value</th></tr></thead>
            <tbody>
              {(insider ?? []).slice(0, 8).map((t: InsiderTx, i) => (
                <tr key={i} className="border-b border-hair/60">
                  <td className={tdCls + " text-ink-faint"}>{day(t.date)}</td>
                  <td className={tdCls}>{t.insider}</td>
                  <td className={tdCls + " " + (t.type === "P" ? "text-up" : t.type === "S" ? "text-down" : "text-ink-faint")}>{t.type}</td>
                  <td className={tdCls + " text-right"}>{compact(t.shares)}</td>
                  <td className={tdCls + " text-right"}>{compact(t.value)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Body>
      </Panel>
      <Panel title={`Short volume · ${symbol}`}>
        <Body data={shortVol} failed={sFail}>
          <table className="w-full">
            <thead><tr className="border-b border-hair"><th className={thCls}>Date</th><th className={thCls + " text-right"}>Short</th><th className={thCls + " text-right"}>Total</th><th className={thCls + " text-right"}>Ratio</th></tr></thead>
            <tbody>
              {(shortVol ?? []).slice(0, 10).map((s) => (
                <tr key={s.date} className="border-b border-hair/60">
                  <td className={tdCls + " text-ink-faint"}>{day(s.date)}</td>
                  <td className={tdCls + " text-right"}>{compact(s.shortVolume)}</td>
                  <td className={tdCls + " text-right"}>{compact(s.totalVolume)}</td>
                  <td className={tdCls + " text-right"}>{(s.shortRatio * 100).toFixed(1)}%</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Body>
      </Panel>
    </div>
  );
}

export function SectorsStrip() {
  const { data } = useFetch(getSectors, [], 300_000);
  if (!data?.length) return null;
  return (
    <div className="overflow-x-auto rounded-sm border border-rule bg-surface">
      <ul className="flex min-w-max divide-x divide-hair">
        {data.map((s) => (
          <li key={s.sector} className="flex items-baseline gap-2 px-3 py-1.5">
            <span className="text-[0.65rem] font-medium text-ink-soft">{s.sector}</span>
            <span className={`text-xs tabular-nums ${tone(s.changePercent)}`}>{pct(s.changePercent)}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}
