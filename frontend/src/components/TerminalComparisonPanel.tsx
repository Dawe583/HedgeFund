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
  uniqueMacroSeries,
  comparisonEvidenceNote,
  isUnavailableMacro,
  unavailableMacroNotice,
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
  const [macroDraft, setMacroDraft] = useState("");
  const symbolsKey = selection.symbols.join(",");
  const macrosKey = selection.macros.join(",");
  const { data, failed, err } = useFetch(
    () => getTerminalComparison(selection.symbols, selection.base ?? undefined, selection.macros),
    [symbolsKey, selection.base, macrosKey],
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
    const keys = [
      ...(data?.series ?? []).map((series) => series.instrument_id),
      ...(data?.macro_histories ?? []).map((history) => history.series.series_id),
    ];
    const values = rows.flatMap((row) =>
      keys.map((key) => row[key]).filter((value): value is number => typeof value === "number"),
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
  const macroSeries = useMemo(
    () => new Map((data?.macro_histories ?? []).map((history) => [history.series.series_id, history.series])),
    [data],
  );
  const labelFor = (key: unknown) => {
    const id = String(key);
    return instruments.get(id)?.canonical_symbol ?? macroSeries.get(id)?.provider_series_id ?? id;
  };
  const unknownCount = data?.series.reduce((count, series) => count + series.unknown_times.length, 0) ?? 0;
  const baseInstrumentId = data?.comparison_set.base_instrument_id ?? null;
  const unavailableMacros = data?.unavailable_macro_series ?? [];
  const macroNotice = unavailableMacroNotice(unavailableMacros);
  const macroCountNote = unavailableMacros.length ? ` · ${unavailableMacros.length} unavailable` : "";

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
      macros: selection.macros,
    });
  };
  const addMacro = () => {
    const next = uniqueMacroSeries([...selection.macros, macroDraft]);
    if (next.length !== selection.macros.length) setSelection({ ...selection, macros: next });
    setMacroDraft("");
  };
  const removeMacro = (series: string) => {
    setSelection({ ...selection, macros: selection.macros.filter((item) => item !== series) });
  };

  return (
    <Panel
      title="Compare"
      note={data ? `${data.series.length} instruments · ${data.macro_histories.length} macro${macroCountNote} · ${unknownCount} unknown point${unknownCount === 1 ? "" : "s"}` : "loading"}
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
          <input
            className={inputClass + " w-36 py-1 text-xs"}
            value={macroDraft}
            onChange={(event) => setMacroDraft(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") addMacro();
            }}
            placeholder="Add macro"
            aria-label="Add macro series"
          />
          <button className={btnClass + " px-2 py-1 text-xs"} onClick={addMacro} disabled={selection.macros.length >= 2}>
            Macro
          </button>
          <div className="flex flex-wrap gap-1.5">
            {selection.macros.map((series) => {
              const unavailable = isUnavailableMacro(series, unavailableMacros);
              return (
                <span
                  key={series}
                  className={`inline-flex items-center gap-1 rounded-sm border px-2 py-1 text-xs ${unavailable ? "border-warn bg-warn-tint text-warn" : "border-rule bg-surface text-ink-soft"}`}
                >
                  {series}
                  {unavailable && <span className="text-[0.65rem] font-medium">unavailable</span>}
                  <button
                    className="text-ink-faint hover:text-down"
                    aria-label={`Remove ${series} from macro comparison`}
                    onClick={() => removeMacro(series)}
                  >
                    ×
                  </button>
                </span>
              );
            })}
          </div>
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
              {macroNotice && (
                <div className="border-l-2 border-warn bg-warn-tint px-3 py-2 text-xs text-warn" data-testid="macro-unavailable-notice">
                  {macroNotice}
                </div>
              )}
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
                          labelFor(name),
                        ]}
                        labelFormatter={(label) => day(String(label))}
                      />
                      <Legend formatter={(value) => labelFor(value)} />
                      {data.series.map((series, index) => (
                        <Line
                          key={series.instrument_id}
                          type="monotone"
                          dataKey={series.instrument_id}
                          stroke={COLORS[index % COLORS.length]}
                          strokeWidth={series.instrument_id === baseInstrumentId ? 2.5 : 1.7}
                          dot={{ r: 2 }}
                          connectNulls={false}
                          isAnimationActive={false}
                        />
                      ))}
                      {data.macro_histories.map((history, index) => (
                        <Line
                          key={history.series.series_id}
                          type="monotone"
                          dataKey={history.series.series_id}
                          stroke={COLORS[(data.series.length + index) % COLORS.length]}
                          strokeWidth={1.5}
                          strokeDasharray="5 3"
                          dot={{ r: 2 }}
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

              {data.macro_histories.length > 0 && (
                <div className="overflow-x-auto border-t border-hair pt-2" data-testid="macro-history-table">
                  <table className="w-full border-collapse">
                    <thead>
                      <tr className="border-b border-hair">
                        <th className={thCls}>Macro series</th>
                        <th className={thCls}>Provider</th>
                        <th className={thCls}>Units</th>
                        <th className={thCls + " text-right"}>Points</th>
                        <th className={thCls}>Observation</th>
                        <th className={thCls}>Release</th>
                        <th className={thCls}>Ingested</th>
                      </tr>
                    </thead>
                    <tbody>
                      {data.macro_histories.map((history) => {
                        const first = history.observations[0];
                        const last = history.observations[history.observations.length - 1];
                        return (
                          <tr key={history.series.series_id} className="border-b border-hair last:border-0">
                            <td className={tdCls}>
                              <div className="font-medium">{history.series.provider_series_id}</div>
                              <div className="max-w-52 truncate text-[0.65rem] text-ink-faint" title={history.series.title}>{history.series.title}</div>
                            </td>
                            <td className={tdCls}>{history.series.provenance.provider}</td>
                            <td className={tdCls}>{history.series.units}</td>
                            <td className={tdCls + " text-right"}>{history.observations.length}</td>
                            <td className={tdCls}>{first && last ? `${day(first.observation_time)}–${day(last.observation_time)}` : "—"}</td>
                            <td className={tdCls}>{last?.provenance.publication_time ? day(last.provenance.publication_time) : "unknown"}</td>
                            <td className={tdCls}>{day(last?.provenance.ingestion_time)}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}

              <div className="grid gap-2 border-t border-hair pt-2 text-[0.68rem] text-ink-faint sm:grid-cols-2">
                <p>
                  Source {data.provenance.source} · provider {data.provenance.provider} · license {data.provenance.license}
                </p>
                <p className="sm:text-right">
                  ingested {day(data.provenance.ingestion_time)} · first known {day(data.provenance.first_known_time)}
                </p>
                <p className="sm:col-span-2">
                  {comparisonEvidenceNote(data)} Missing bars stay null on the union calendar; they are not interpolated or forward-filled. Macro lines are normalized to their first in-range observation and juxtaposed with price history only; this comparison does not claim causality. Alignment {data.comparison_set.alignment.timeframe}, {data.comparison_set.alignment.price_basis}, {data.comparison_set.alignment.normalization}.
                </p>
              </div>
            </>
          )}
        </Body>
      </div>
    </Panel>
  );
}
