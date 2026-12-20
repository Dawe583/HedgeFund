import { getTerminalFundamentals } from "../api/terminal";
import { Body, Panel } from "./desk/Panel";
import { compact, tdCls, thCls, useFetch } from "./desk/common";
import { fundamentalDisplayRows, type FundamentalTarget } from "./terminalFundamentalsState";

function valueText(value: number | null, unit: string | null): string {
  if (value == null) return "missing";
  if (unit === "percent") return `${value.toFixed(2)}%`;
  if (unit && /^[A-Z]{3,10}$/.test(unit)) return compact(value);
  if (unit === "shares") return compact(value);
  return new Intl.NumberFormat(undefined, { maximumFractionDigits: 3 }).format(value);
}

function timeText(value: string | null): string {
  return value ? value.replace("T", " ").slice(0, 19) + "Z" : "missing";
}

function FundamentalsResult({ target }: { target: FundamentalTarget }) {
  const { data, failed, err } = useFetch(
    () => getTerminalFundamentals(target.symbol, target.exchange),
    [target.symbol, target.exchange],
    120_000,
  );
  return (
    <Body data={data} failed={failed} err={err}>
      {data && (
        <div className="space-y-2 px-3 py-3">
          {target.terminalInstrumentId && target.terminalInstrumentId !== data.resolution.instrument?.instrument_id && (
            <p className="text-xs text-warn">
              Screener identity {target.terminalInstrumentId} does not match the fundamentals identity {data.resolution.instrument?.instrument_id}.
            </p>
          )}
          <div className="max-h-[330px] overflow-auto">
            <table className="w-full border-collapse">
              <thead className="sticky top-0 bg-surface">
                <tr className="border-b border-hair">
                  <th className={thCls}>Metric</th>
                  <th className={thCls + " text-right"}>Value</th>
                  <th className={thCls}>Unit</th>
                  <th className={thCls}>Period</th>
                  <th className={thCls}>As of</th>
                  <th className={thCls}>First known</th>
                  <th className={thCls}>Provider</th>
                  <th className={thCls}>Revision</th>
                </tr>
              </thead>
              <tbody>
                {fundamentalDisplayRows(data).map((row) => (
                  <tr key={row.metric} className="border-b border-hair/60 last:border-0">
                    <td className={tdCls}>{row.metric.replaceAll("_", " ")}</td>
                    <td className={tdCls + " text-right " + (row.missing ? "text-ink-faint" : "font-medium")}>{valueText(row.value, row.unit)}</td>
                    <td className={tdCls + " text-ink-soft"}>{row.unit ?? "missing"}</td>
                    <td className={tdCls + " text-ink-soft"}>{row.period ?? "missing"}</td>
                    <td className={tdCls + " text-xs text-ink-soft"}>{timeText(row.asOfTime)}</td>
                    <td className={tdCls + " text-xs text-ink-soft"}>{timeText(row.firstKnownTime)}</td>
                    <td className={tdCls + " text-xs text-ink-soft"}>{row.provider ?? "missing"}</td>
                    <td className={tdCls + " text-xs text-ink-soft"}>{row.missing ? "missing" : (row.revision ?? "unstated")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="text-[0.65rem] text-ink-faint">
            {data.resolution.instrument?.instrument_id} · {data.resolution.instrument?.canonical_symbol} · {data.provenance.query.endpoint} · provider revision unstated when absent
          </p>
        </div>
      )}
    </Body>
  );
}

export default function TerminalFundamentalsPanel({ target }: { target: FundamentalTarget | null }) {
  return (
    <div id="terminal-fundamentals">
      <Panel
        title="Fundamentals"
        note={target ? `${target.exchange ?? "NASDAQ"}:${target.symbol}` : "select a screener row"}
      >
        {target ? (
          <FundamentalsResult target={target} />
        ) : (
          <p className="px-3 py-3 text-sm text-ink-faint">
            Select a company in the screener to open its exact fundamentals destination.
          </p>
        )}
      </Panel>
    </div>
  );
}
