import { Fragment, useEffect, useState, type ReactNode } from "react";
import {
  Area,
  AreaChart,
  CartesianGrid,
  ReferenceDot,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  getAllocation,
  getNetWorthSeries,
  getSummary,
  type DashboardAllocation,
  type DashboardSummary,
  type NetWorthPoint,
} from "../api/dashboard";
import { getCashFlowSummary, type CashFlowSummary } from "../api/cashflow";
import { EmptyState } from "./Emblem";
import { IN_FORCE, notCounted, undatedLine } from "./inForce";
import { OmissionsNotice } from "./OmissionsNotice";
import { UnconvertedNotice } from "./UnconvertedNotice";
import { Explainer, SAVINGS_RATE, StatCard, apiError, cardClass, locale, money, statLabelClass } from "./ui";
import type { Money } from "./money";
import { WorkspaceHeading, WorkspaceIndex } from "./Workspace";
import { MarketWatch } from "./MarketWatch";
import { ScaledownNotesPanel } from "./ScaledownNotesPanel";
import { prettyLabel } from "./labels";

/* Chart decisions (see the project's dataviz rules):
   - Net worth over time is ONE series: the headline metric. The components
     (financial / real / debts) live in the hover layer instead of becoming
     three more lines that bury the story — "emphasis", not "categorical".
     A single series needs no legend: the title names it.
   - Allocation is nominal (asset classes have no natural order), so every bar
     takes the SAME hue. Colouring bars by size would re-encode bar length.
   - Savings rate is a ratio against a target -> a meter, not a chart.
   - Grid and axes are solid hairlines, never dashed. */

/* The net worth card's title, which also names its chart: Recharts makes the
   chart's `svg` a stop of the Tab key (`role="application"`, `tabindex="0"`),
   and a stop needs a name. As `aria-label`, not Recharts' `title`: an SVG
   title is also a tooltip under the pointer (brief AY). */
const NET_WORTH_OVER_TIME = "Net worth over time";

const pctFmt = new Intl.NumberFormat(locale, {
  style: "percent",
  maximumFractionDigits: 1,
});
const compact = new Intl.NumberFormat(locale, { notation: "compact" });


/* The names the notice gives each figure the backend measured a code's share
   of (brief BA): the page's own words for them. */
const SUMMARY_FIGURES = {
  net_worth: "net worth",
  investments_total: "investments",
  cash_total: "cash",
  real_total: "real assets",
  liabilities_total: "debts",
};
const FLOW_FIGURES = {
  monthly_income: "monthly income",
  monthly_expenses: "monthly expenses",
  monthly_net: "monthly net",
};

/** The allocation chart's slices, as the chart names them. */
function allocationFigures(allocation: DashboardAllocation): Record<string, string> {
  const named: Record<string, string> = {};
  for (const s of allocation.by_asset_class) {
    named[`class:${s.asset_class}`] = `allocation's ${prettyLabel(s.asset_class)}`;
  }
  for (const s of allocation.by_real_category) {
    named[`category:${s.category}`] = `allocation's ${prettyLabel(s.category)}`;
  }
  return named;
}

function fmtTick(ms: number): string {
  return new Date(ms).toLocaleDateString(locale, { day: "numeric", month: "short" });
}

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

function fmtFull(iso: string): string {
  return new Date(iso + "T00:00:00").toLocaleDateString(locale, {
    day: "numeric",
    month: "long",
    year: "numeric",
  });
}

/** A chart and its table twin: every value stays reachable without hovering. */
function ChartCard({
  id,
  title,
  subtitle,
  table,
  children,
}: {
  id: string;
  title: string;
  subtitle?: string;
  table: ReactNode;
  children: ReactNode;
}) {
  const [view, setView] = useState<"chart" | "table">("chart");
  return (
    <section id={id} className={cardClass + " p-5"}>
      <header className="mb-5 flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <h2 className="font-display text-2xl leading-tight text-ink">{title}</h2>
          {subtitle && <p className="mt-0.5 text-xs text-ink-soft">{subtitle}</p>}
        </div>
        <div className="flex shrink-0 gap-3 text-[0.65rem] uppercase tracking-wider">
          {(["chart", "table"] as const).map((v) => (
            <button
              key={v}
              onClick={() => setView(v)}
              aria-pressed={view === v}
              className={
                "border-b transition " +
                (view === v
                  ? "border-olive font-semibold text-ink"
                  : "border-transparent text-ink-soft hover:text-ink")
              }
            >
              {v}
            </button>
          ))}
        </div>
      </header>
      {view === "chart" ? children : <div className="overflow-x-auto">{table}</div>}
    </section>
  );
}

type TipProps = {
  active?: boolean;
  label?: string | number;
  payload?: { payload: NetWorthPoint }[];
};

/** Hover detail for the net-worth series: the breakdown the chart deliberately
    does not draw as extra lines. */
function SeriesTooltip({ active, payload }: TipProps) {
  if (!active || !payload?.length) return null;
  const p = payload[0].payload;
  const rows: [string, number][] = [
    ["Net worth", p.net_worth],
    ["Financial", p.financial],
    ["Real assets", p.real],
    ["Debts", p.liabilities],
  ];
  return (
    <div className="rounded-sm border border-rule bg-surface px-3 py-2 text-xs">
      <div className="mb-1.5 font-medium text-ink">{fmtFull(p.date)}</div>
      <dl className="grid grid-cols-[auto_auto] gap-x-4 gap-y-0.5">
        {rows.map(([k, v], i) => (
          <Fragment key={k}>
            <dt className="text-ink-soft">{k}</dt>
            <dd
              className={
                "text-right tabular-nums " + (i === 0 ? "font-semibold text-ink" : "text-ink-soft")
              }
            >
              {money(p.base_currency).format(v)}
            </dd>
          </Fragment>
        ))}
      </dl>
    </div>
  );
}

/** Ranked bars in plain HTML: labels can never be clipped by a mark, and the
    bar keeps its 4px rounded data-end with a square baseline. */
function RankedBars({
  items,
  total,
  unit,
}: {
  items: { name: string; value: number }[];
  total: number;
  /** The allocation's base, as its payload declared it. */
  unit: Money;
}) {
  const max = Math.max(...items.map((i) => i.value), 1);
  return (
    <div className="flex flex-col gap-3">
      {items.map((it) => (
        <div
          key={it.name}
          className="grid grid-cols-[1fr_auto] items-center gap-x-3 gap-y-1.5 text-sm sm:grid-cols-[9rem_1fr_6.5rem_3.25rem] sm:gap-y-0"
        >
          <span className="min-w-0 break-words text-ink">
            {it.name}
          </span>
          <div className="col-span-2 row-start-2 h-3 bg-tint sm:col-span-1 sm:row-start-auto">
            <div
              className="h-3 rounded-r-[4px] bg-olive"
              style={{ width: `${Math.max((it.value / max) * 100, 1)}%` }}
            />
          </div>
          <span className="col-start-2 row-start-1 whitespace-nowrap text-right tabular-nums text-ink-soft sm:contents">
            <span>{unit.format(it.value)}</span>
            <span className="ml-1.5 text-ink-faint sm:ml-0 sm:text-right">
              {total ? pctFmt.format(it.value / total) : "n/a"}
            </span>
          </span>
        </div>
      ))}
    </div>
  );
}

/** Savings-rate meter: the track is a lighter step of the fill's own ramp, so
    the state reads across the whole bar. */
function Meter({ ratio }: { ratio: number | null }) {
  // Named as the Cash flow page names it, with its definition behind the "?";
  // it used to be captioned by the definition alone, under no name.
  const name = (
    <div className="flex items-center gap-2">
      <div className={statLabelClass}>Savings rate</div>
      <Explainer {...SAVINGS_RATE} />
    </div>
  );
  if (ratio == null)
    return (
      <div className="space-y-1.5">
        {name}
        <p className="text-sm text-ink-soft">Not enough data yet.</p>
      </div>
    );
  const clamped = Math.max(0, Math.min(ratio, 1));
  const tone = ratio < 0 ? "bg-down" : ratio < 0.1 ? "bg-warn" : "bg-olive";
  const label = ratio < 0 ? "spending more than you earn" : ratio < 0.1 ? "thin margin" : "healthy";
  return (
    <div className="space-y-1.5">
      {name}
      <div className="flex items-baseline justify-between gap-3">
        <span className="font-display text-3xl leading-none text-ink">
          {pctFmt.format(ratio)}
        </span>
        <span className="text-xs text-ink-soft">{label}</span>
      </div>
      <div className="h-2.5 bg-olive-tint">
        <div className={"h-2.5 rounded-r-[4px] " + tone} style={{ width: `${clamped * 100}%` }} />
      </div>
    </div>
  );
}

function Panel({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section id={id} className={cardClass + " p-5"}>
      <h2 className="mb-5 font-display text-2xl leading-tight text-ink">{title}</h2>
      {children}
    </section>
  );
}

export default function Dashboard() {
  const [summary, setSummary] = useState<DashboardSummary | null>(null);
  const [allocation, setAllocation] = useState<DashboardAllocation | null>(null);
  const [series, setSeries] = useState<NetWorthPoint[]>([]);
  const [cash, setCash] = useState<CashFlowSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    void load();
    const id = window.setInterval(() => void load(false), 15000);
    return () => window.clearInterval(id);
  }, []);

  async function load(showSpinner = true) {
    if (showSpinner) setLoading(true);
    if (showSpinner) setError(null);
    try {
      const [s, a, n, c] = await Promise.all([
        getSummary(),
        getAllocation(),
        getNetWorthSeries(),
        getCashFlowSummary(),
      ]);
      setSummary(s);
      setAllocation(a);
      setSeries(n);
      setCash(c);
      setError(null);
    } catch (err) {
      if (showSpinner) {
        setError(apiError(err, "Could not load the dashboard. Is the backend running on :8000?"));
      }
    } finally {
      if (showSpinner) setLoading(false);
    }
  }

  const heading = (
    <>
      <WorkspaceHeading eyebrow="Wealth overview" title="Dashboard" description="Net worth, allocation and cash flow from your recorded financial history." />
      <MarketWatch />
    </>
  );
  if (loading || error) {
    return <div className="space-y-8">{heading}<p className={error ? "text-down" : "text-ink-soft"}>{error || "Loading…"}</p></div>;
  }
  if (!summary || !allocation) return null;
  // Each figure in the unit of the payload it came in.
  const inSummary = money(summary.base_currency);
  const inAllocation = money(allocation.base_currency);

  const allocationItems = [
    ...allocation.by_asset_class.map((s) => ({
      name: prettyLabel(s.asset_class),
      value: s.value,
    })),
    ...allocation.by_real_category.map((s) => ({
      name: prettyLabel(s.category),
      value: s.value,
    })),
  ]
    .filter((i) => i.value > 0)
    .sort((a, b) => b.value - a.value);
  const allocationTotal = allocationItems.reduce((acc, i) => acc + i.value, 0);

  const first = series[0];
  const last = series[series.length - 1];
  // Plotted on a true time axis: recorded situations are irregularly spaced.
  const timed = series.map((p) => ({ ...p, t: new Date(p.date + "T00:00:00").getTime() }));
  const delta = series.length > 1 ? last.net_worth - first.net_worth : null;
  const hasData = summary.net_worth !== 0 || series.length > 0;
  const index: [string, string][] = [["wealth-net-worth", "Net worth"]];
  if (series.length > 1) index.push(["wealth-history", "History"]);
  if (allocationItems.length > 0) index.push(["wealth-allocation", "Allocation"]);
  if (cash) index.push(["wealth-cash-flow", "Cash flow"]);
  index.push(["wealth-scaledown", "ScaleDown"]);

  return (
    <div className="space-y-8">
      {heading}
      <WorkspaceIndex label="Dashboard sections" items={index} />
      {/* Hero figure + the components it is made of. */}
      <section id="wealth-net-worth" className={cardClass + " space-y-5 p-5 sm:p-6"}>
        <div>
          <h2 className="font-display text-2xl leading-tight text-ink">Net worth</h2>
          <div className="mt-1.5 flex flex-wrap items-baseline gap-x-5 gap-y-1">
            <span className="font-display text-5xl leading-none text-ink sm:text-6xl">
              {inSummary.format(summary.net_worth)}
            </span>
            {delta != null && delta !== 0 && (
              <span className={"text-sm " + (delta > 0 ? "text-up" : "text-down")}>
                {delta > 0 ? "+" : "−"}
                {money(last.base_currency).format(Math.abs(delta))} since {fmtFull(first.date)}
              </span>
            )}
          </div>
          <p className="mt-2 text-xs text-ink-faint">
            {summary.as_of ? `Latest data ${fmtFull(summary.as_of)} · ` : ""}
            {plural(summary.institutions, "institution", "institutions")} ·{" "}
            {plural(summary.real_assets, "real asset", "real assets")} ·{" "}
            {plural(summary.liabilities, "debt", "debts")}
          </p>
        </div>

        <div className="grid grid-cols-2 gap-x-6 gap-y-5 border-t border-hair pt-5 sm:grid-cols-4">
          <StatCard
            label="Investments"
            value={inSummary.format(summary.investments_total)}
            // Silence here would mean "all of this is a live figure", which is
            // only sometimes true: a position nothing can price is carried over
            // from its last photograph and should say so.
            note={
              summary.investments_at_book > 0
                ? `${inSummary.format(summary.investments_at_book)} of this is carried over from the last situation, not priced`
                : undefined
            }
          />
          <StatCard label="Cash" value={inSummary.format(summary.cash_total)} />
          <StatCard label="Real assets" value={inSummary.format(summary.real_total)} />
          <StatCard
            label="Debts"
            value={inSummary.format(summary.liabilities_total)}
            valueClass={summary.liabilities_total > 0 ? "text-down" : "text-ink"}
          />
        </div>
      </section>

      {/* Right under the figure it qualifies: net worth is smaller than it was
          and no line says why. The Dashboard is where that difference has to be
          visible, not one page deeper — so the reader is told which page. */}
      <OmissionsNotice
        items={summary.unresolved_omissions ?? []}
        arrivals={summary.declared_instead ?? []}
        where="in Portfolio"
        baseCurrency={summary.base_currency}
      />

      {/* And the other direction: value that entered the page's figures in a
          unit nobody could convert. Beside the omissions rather than tucked
          somewhere calmer, because both qualify the number above them; and it
          names every figure of the page that holds it by name, the charts and
          the cash flow below included (brief BA), since "above" was not where
          those were. */}
      <UnconvertedNotice
        baseCurrency={summary.base_currency}
        parts={[
          { items: summary.unconverted ?? [], labels: SUMMARY_FIGURES },
          { items: cash?.unconverted ?? [], labels: FLOW_FIGURES },
          { items: allocation.unconverted ?? [], labels: allocationFigures(allocation) },
        ]}
        history={series}
      />

      {!hasData && (
        <EmptyState title="Nothing to show yet">
          Start in Records → Wealth with an institution and a dated situation. The charts on
          this page are drawn from what you record there, and from nothing else.
        </EmptyState>
      )}

      {series.length > 1 && (
        <ChartCard
          id="wealth-history"
          title={NET_WORTH_OVER_TIME}
          subtitle="Hover for the financial / real / debt breakdown behind each point."
          table={
            <table className="w-full text-left text-sm">
              <thead>
                <tr className="border-b border-rule text-[0.65rem] uppercase tracking-[0.12em] text-olive">
                  <th className="py-2 pr-4 font-semibold">Date</th>
                  <th className="py-2 pr-4 text-right font-semibold">Net worth</th>
                  <th className="py-2 pr-4 text-right font-semibold">Financial</th>
                  <th className="py-2 pr-4 text-right font-semibold">Real</th>
                  <th className="py-2 text-right font-semibold">Debts</th>
                </tr>
              </thead>
              <tbody>
                {[...series].reverse().map((p) => (
                  <tr key={p.date} className="border-b border-hair last:border-0">
                    <td className="py-1.5 pr-4 text-ink-soft">{fmtFull(p.date)}</td>
                    <td className="py-1.5 pr-4 text-right font-medium">{money(p.base_currency).format(p.net_worth)}</td>
                    <td className="py-1.5 pr-4 text-right text-ink-soft">{money(p.base_currency).format(p.financial)}</td>
                    <td className="py-1.5 pr-4 text-right text-ink-soft">{money(p.base_currency).format(p.real)}</td>
                    <td className="py-1.5 text-right text-ink-soft">{money(p.base_currency).format(p.liabilities)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          }
        >
          <ResponsiveContainer width="100%" height={300}>
            <AreaChart
              aria-label={NET_WORTH_OVER_TIME}
              data={timed}
              margin={{ top: 8, right: 12, bottom: 4, left: 4 }}
            >
              <CartesianGrid stroke="var(--color-hair)" vertical={false} />
              <XAxis
                dataKey="t"
                type="number"
                scale="time"
                domain={["dataMin", "dataMax"]}
                tickFormatter={(t) => fmtTick(Number(t))}
                minTickGap={28}
                tickMargin={8}
                tickLine={false}
                stroke="var(--color-rule)"
                tick={{ fontSize: 11, fill: "var(--color-ink-soft)" }}
              />
              <YAxis
                tickFormatter={(v) => compact.format(Number(v))}
                width={52}
                tickLine={false}
                axisLine={false}
                tick={{ fontSize: 11, fill: "var(--color-ink-soft)" }}
              />
              <Tooltip
                content={(p) => <SeriesTooltip {...(p as unknown as TipProps)} />}
                cursor={{ stroke: "var(--color-rule)", strokeWidth: 1 }}
              />
              <Area
                type="monotone"
                dataKey="net_worth"
                stroke="var(--color-olive)"
                strokeWidth={2}
                strokeLinejoin="round"
                strokeLinecap="round"
                fill="var(--color-olive)"
                fillOpacity={0.1}
                dot={false}
                activeDot={{
                  r: 4,
                  fill: "var(--color-olive)",
                  stroke: "var(--color-surface)",
                  strokeWidth: 2,
                }}
              />
              {/* The endpoint is the value that matters: mark it. */}
              <ReferenceDot
                x={timed[timed.length - 1].t}
                y={last.net_worth}
                r={5}
                fill="var(--color-olive)"
                stroke="var(--color-surface)"
                strokeWidth={2}
              />
            </AreaChart>
          </ResponsiveContainer>
        </ChartCard>
      )}

      <div className="grid gap-6 lg:grid-cols-2">
        {allocationItems.length > 0 && (
          <ChartCard
            id="wealth-allocation"
            title="Allocation"
            subtitle={`${inAllocation.format(allocationTotal)} across ${allocationItems.length} classes`}
            table={
              <table className="w-full text-left text-sm">
                <thead>
                  <tr className="border-b border-rule text-[0.65rem] uppercase tracking-[0.12em] text-olive">
                    <th className="py-2 pr-4 font-semibold">Class</th>
                    <th className="py-2 pr-4 text-right font-semibold">Value</th>
                    <th className="py-2 text-right font-semibold">Share</th>
                  </tr>
                </thead>
                <tbody>
                  {allocationItems.map((i) => (
                    <tr key={i.name} className="border-b border-hair last:border-0">
                      <td className="py-1.5 pr-4">{i.name}</td>
                      <td className="py-1.5 pr-4 text-right">{inAllocation.format(i.value)}</td>
                      <td className="py-1.5 text-right text-ink-soft">
                        {allocationTotal ? pctFmt.format(i.value / allocationTotal) : "n/a"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            }
          >
            <RankedBars items={allocationItems} total={allocationTotal} unit={inAllocation} />
          </ChartCard>
        )}

        {cash && (
          <Panel id="wealth-cash-flow" title="Monthly cash flow">
            <div className="space-y-5">
              <div className="grid grid-cols-3 gap-x-5">
                <StatCard label="Income" value={money(cash.base_currency).format(cash.monthly_income)} valueClass="text-up" />
                <StatCard
                  label="Expenses"
                  value={money(cash.base_currency).format(cash.monthly_expenses)}
                  valueClass="text-down"
                />
                <StatCard
                  label="Net"
                  value={money(cash.base_currency).format(cash.monthly_net)}
                  valueClass={cash.monthly_net >= 0 ? "text-ink" : "text-down"}
                />
              </div>
              <Meter ratio={cash.savings_rate} />
              <p className="text-xs text-ink-soft">
                Income: active {money(cash.base_currency).format(cash.active_income)} · passive{" "}
                {money(cash.base_currency).format(cash.passive_income)}. Expenses: essential{" "}
                {money(cash.base_currency).format(cash.essential_expenses)} · discretionary{" "}
                {money(cash.base_currency).format(cash.discretionary_expenses)}. {IN_FORCE}
                {notCounted(cash) && ` Not counted: ${notCounted(cash)}, as Records → Cash flow shows.`}
                {undatedLine(cash.undated) && ` ${undatedLine(cash.undated)}`}
              </p>
            </div>
          </Panel>
        )}
      </div>

      {/* Read-only, and the last section on purpose: the desk's paper research
          qualifies no figure above it, and a compact feed must not push the
          wealth it sits under off a small screen. */}
      <Panel id="wealth-scaledown" title="ScaleDown research">
        <ScaledownNotesPanel />
      </Panel>
    </div>
  );
}
