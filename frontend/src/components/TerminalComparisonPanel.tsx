import { useEffect, useMemo, useState } from "react";
import {
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { getTerminalComparison } from "../api/terminal";
import { btnClass, inputClass } from "./ui";
import { Body, Panel } from "./desk/Panel";
import { compact, day, pct, tdCls, thCls, tone, useFetch } from "./desk/common";
import {
  TERMINAL_COMPARE_KEY,
  comparisonChartRows,
  comparisonSelectionFromSearch,
  comparisonUrl,
  defaultComparisonSelection,
  normalizeComparisonSelection,
  uniqueComparisonSymbols,
  type ComparisonSelection,
} from "./terminalComparisonState";

const COLORS = ["#656419", "#2f5d50", "#8b5e34", "#485a7d", "#7a3f47"];

function decimalPct(value: number | null | undefined): string {
  return value == null ? "—" : pct(value * 100);
}

function unsignedDecimalPct(value: number | null | undefined): string {
  return value == null ? "—" : `${(value * 100).toFixed(2)}%`;
}

function initialSelection(): ComparisonSelection {
  if (typeof window !== "undefined") {
    const linked = comparisonSelectionFromSearch(window.location.search);
    if (linked) return linked;
    try {
      const stored = normalizeComparisonSelection(JSON.parse(localStorage.getItem(TERMINAL_COMPARE_KEY) ?? "null"));
      if (stored) return stored;
    } catch {
      /* storage is optional state, never a page dependency */
    }
  }
  return defaultComparisonSelection();
}

export default function TerminalComparisonPanel() {
  const [selection, setSelection] = useState<ComparisonSelection>(initialSelection);
  const [draft, setDraft] = useState("");
  const symbolsKey = selection.symbols.join(",");
  const { data, failed, err } = useFetch(
    () => getTerminalComparison(selection.symbols, selection.base ?? undefined),
    [symbolsKey, selection.base],
  );

  useEffect(() => {
    try {
      localStorage.setItem(TERMINAL_COMPARE_KEY, JSON.stringify(selection));
    } catch {
      /* private mode still gets the live workflow, only persistence is absent */
    }
    const url = comparisonUrl(new URL(window.location.href), selection);
    window.history.replaceState(null, "", url);
  }, [selection]);

  const rows = useMemo(() => (data ? comparisonChartRows(data) : []), [data]);
  const chartDomain = useMemo<[number, number]>(() => {
    const values = rows.flatMap((row) =>
      (data?.series ?? [])
        .map((series) => row[series.instrument_id])
        .filter((value): value is number => typeof value === "number"),
    );
    if (!values.length) return [0, 1];
    const low = Math.min(...values);
    const high = Math.max(...values);
    const padding = Math.max((high - low) * 0.15, 0.005);
    return [low - padding, high + padding];
  }, [rows, data]);
  const instruments = useMemo(
    () => new Map((data?.instruments ?? []).map((instrument) => [instrument.instrument_id, instrument])),
    [data],
  );
  const unknownCount = data?.series.reduce((count, series) => count + series.unknown_times.length, 0) ?? 0;
  const baseInstrumentId = data?.comparison_set.base_instrument_id ?? null;

  const add = () => {
    const next = uniqueComparisonSymbols([...selection.symbols, draft]);
    if (next.length === selection.symbols.length) {
      setDraft("");
      return;
    }
    setSelection({ ...selection, symbols: next });
    setDraft("");
  };
  const remove = (symbol: string) => {
    if (selection.symbols.length <= 2) return;
    const symbols = selection.symbols.filter((item) => item !== symbol);
    setSelection({
      symbols,
      base: selection.base && symbols.includes(selection.base) ? selection.base : null,
    });
  };

  return (
    <Panel
      title="Compare"
      note={data ? `${data.series.length} instruments · ${unknownCount} unknown point${unknownCount === 1 ? "" : "s"}` : "loading"}
    >
      <div className="space-y-3 px-3 py-3">
        <div className="flex flex-wrap items-center gap-2">
          <input
            className={inputClass + " w-48 py-1 text-xs"}
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") add();
            }}
            placeholder="Add comparison symbol"
            aria-label="Add comparison symbol"
          />
          <button className={btnClass + " px-2 py-1 text-xs"} onClick={add} disabled={selection.symbols.length >= 5}>
            Add
          </button>
          <label className="flex items-center gap-1 text-xs text-ink-soft">
            Base
            <select
              className={inputClass + " py-1 text-xs"}
              value={selection.base ?? ""}
              onChange={(event) => setSelection({ ...selection, base: event.target.value || null })}
              aria-label="Comparison base instrument"
            >
              <option value="">none</option>
              {selection.symbols.map((symbol) => (
                <option key={symbol} value={symbol}>{symbol}</option>
              ))}
            </select>
          </label>
          <div className="flex flex-wrap gap-1.5">
            {selection.symbols.map((symbol) => (
              <span key={symbol} className="inline-flex items-center gap-1 rounded-sm border border-rule bg-tint px-2 py-1 text-xs">
                {symbol}
                <button
                  className="text-ink-faint hover:text-down disabled:opacity-30"
                  aria-label={`Remove ${symbol} from comparison`}
                  disabled={selection.symbols.length <= 2}
                  onClick={() => remove(symbol)}
                >
                  ×
                </button>
              </span>
            ))}
          </div>
        </div>

        <Body data={data} failed={failed} err={err}>
          {data && (
            <>
              <div className="grid gap-3 xl:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
                <div className="h-48 min-w-0" data-testid="comparison-chart">
                  <ResponsiveContainer width="100%" height="100%">
                    <LineChart data={rows} margin={{ top: 8, right: 16, bottom: 0, left: 0 }}>
                      <CartesianGrid stroke="#d8d4c8" strokeDasharray="2 4" vertical={false} />
                      <XAxis dataKey="time" tickFormatter={day} tick={{ fontSize: 11 }} minTickGap={24} />
                      <YAxis domain={chartDomain} tickFormatter={(value) => `${Number(value).toFixed(2)}×`} tick={{ fontSize: 11 }} width={48} />
                      <Tooltip
                        formatter={(value, name) => [
                          value == null ? "unknown" : `${Number(value).toFixed(3)}×`,
                          instruments.get(String(name))?.canonical_symbol ?? name,
                        ]}
                        labelFormatter={(label) => day(String(label))}
                      />
                      <Legend formatter={(value) => instruments.get(String(value))?.canonical_symbol ?? value} />
                      {data.series.map((series, index) => (
                        <Line
                          key={series.instrument_id}
                          type="monotone"
                          dataKey={series.instrument_id}
                          stroke={COLORS[index % COLORS.length]}
                          strokeWidth={series.instrument_id === baseInstrumentId ? 2.5 : 1.7}
                          dot={false}
                          connectNulls={false}
                          isAnimationActive={false}
                        />
                      ))}
                    </LineChart>
                  </ResponsiveContainer>
                </div>

                <div className="overflow-x-auto">
                  <table className="w-full border-collapse">
                  <thead>
                    <tr className="border-b border-hair">
                      <th className={thCls}>Instrument</th>
                      <th className={thCls}>Provider spelling</th>
                      <th className={thCls + " text-right"}>Identity</th>
                      <th className={thCls + " text-right"}>Return</th>
                      <th className={thCls + " text-right"}>Drawdown</th>
                      <th className={thCls + " text-right"}>Volatility</th>
                      <th className={thCls + " text-right"}>Liquidity</th>
                      <th className={thCls + " text-right"}>Unknown</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.series.map((series) => {
                      const instrument = instruments.get(series.instrument_id);
                      const resolution = data.resolutions.find((item) => item.instrument?.instrument_id === series.instrument_id);
                      return (
                        <tr key={series.instrument_id} className="border-b border-hair last:border-0">
                          <td className={tdCls}>
                            <div className="font-medium">{instrument?.canonical_symbol ?? series.instrument_id}</div>
                            <div className="max-w-44 truncate text-[0.65rem] text-ink-faint" title={instrument?.display_name ?? series.instrument_id}>
                              {instrument?.display_name ?? series.instrument_id}
                            </div>
                          </td>
                          <td className={tdCls}>
                            {instrument?.provider_symbols[0] ? `${instrument.provider_symbols[0].provider}:${instrument.provider_symbols[0].symbol}` : "—"}
                          </td>
                          <td className={tdCls + " text-right"}>{unsignedDecimalPct(resolution?.confidence)}</td>
                          <td className={tdCls + " text-right " + tone(series.metrics.total_return)}>{decimalPct(series.metrics.total_return)}</td>
                          <td className={tdCls + " text-right"}>{unsignedDecimalPct(series.metrics.max_drawdown)}</td>
                          <td className={tdCls + " text-right"}>{unsignedDecimalPct(series.metrics.annualized_volatility)}</td>
                          <td className={tdCls + " text-right"}>{compact(series.metrics.average_volume)}</td>
                          <td className={tdCls + " text-right"}>{series.unknown_times.length || "—"}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                  </table>
                </div>
              </div>

              <div className="grid gap-2 border-t border-hair pt-2 text-[0.68rem] text-ink-faint sm:grid-cols-2">
                <p>
                  Source {data.provenance.source} · provider {data.provenance.provider} · license {data.provenance.license}
                </p>
                <p className="sm:text-right">
                  ingested {day(data.provenance.ingestion_time)} · first known {day(data.provenance.first_known_time)}
                </p>
                <p className="sm:col-span-2">
                  Missing bars stay null on the union calendar; they are not interpolated or forward-filled. Alignment {data.comparison_set.alignment.timeframe}, {data.comparison_set.alignment.price_basis}, {data.comparison_set.alignment.normalization}.
                </p>
              </div>
            </>
          )}
        </Body>
      </div>
    </Panel>
  );
}
