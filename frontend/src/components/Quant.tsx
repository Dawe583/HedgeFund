import { useEffect, useState } from "react";
import { getQuantCoverage, getQuantFeatures, getQuantStatus, type QuantCoverage, type QuantFeature, type QuantStatus } from "../api/quant";

const age = (ts: number | string | null | undefined) => {
  if (ts == null) return "—";
  const at = typeof ts === "number" ? new Date(ts * 1000) : new Date(ts);
  const minutes = Math.max(0, Math.round((Date.now() - at.getTime()) / 60000));
  if (minutes < 1) return "now";
  if (minutes < 60) return `${minutes}m ago`;
  if (minutes < 1440) return `${Math.round(minutes / 60)}h ago`;
  return `${Math.round(minutes / 1440)}d ago`;
};
const n = (value: number | null | undefined) => value == null ? "—" : value.toLocaleString();

function Figure({ label, value, note }: { label: string; value: string; note: string }) {
  return <div className="rounded border border-rule bg-surface p-4"><p className="text-[11px] uppercase tracking-widest text-ink-faint">{label}</p><strong className="mt-2 block font-display text-2xl tabular-nums">{value}</strong><p className="mt-1 text-xs text-ink-soft">{note}</p></div>;
}

export default function Quant() {
  const [status, setStatus] = useState<QuantStatus | null>(null);
  const [coverage, setCoverage] = useState<QuantCoverage | null>(null);
  const [features, setFeatures] = useState<QuantFeature[] | null>(null);
  const [errors, setErrors] = useState<string[]>([]);

  useEffect(() => {
    let active = true;
    const load = () => {
      void Promise.allSettled([getQuantStatus(), getQuantCoverage(), getQuantFeatures(80)]).then(results => {
        if (!active) return;
        const failed: string[] = [];
        if (results[0].status === "fulfilled") setStatus(results[0].value); else failed.push("status");
        if (results[1].status === "fulfilled") setCoverage(results[1].value); else failed.push("coverage");
        if (results[2].status === "fulfilled") setFeatures(results[2].value); else failed.push("features");
        setErrors(failed);
      });
    };
    load();
    const id = window.setInterval(load, 30000);
    return () => { active = false; clearInterval(id); };
  }, []);

  const counts = status?.counts ?? coverage?.counts ?? {};
  return <div className="space-y-6">
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      <Figure label="Bars" value={n(counts.bars)} note="Normalized OHLCV rows" />
      <Figure label="Features" value={n(counts.features)} note="Deterministic, point-in-time" />
      <Figure label="Funding rows" value={n(counts.funding)} note="Hyperliquid perp carry" />
      <Figure label="Macro rows" value={n(counts.macro)} note="FRED and ECB series" />
    </div>
    {errors.length > 0 && <div role="alert" className="rounded border border-down/40 bg-down/5 p-3 text-sm">Unavailable: {errors.join(", ")}. Missing is not zero.</div>}
    <section className="rounded border border-rule bg-surface p-4">
      <div className="flex flex-wrap items-baseline justify-between gap-2"><h2 className="font-display text-xl">Coverage</h2><span className="text-xs text-ink-soft">{status?.last_run ? `Last ingest ${status.last_run.status} · ${status.last_run.rows} rows · ${age(status.last_run.finished_at ?? status.last_run.started_at)}` : "No ingest recorded"}</span></div>
      <div className="mt-3 overflow-x-auto"><table className="w-full text-left text-sm"><thead><tr className="border-b border-rule text-[11px] uppercase tracking-widest text-ink-faint"><th className="py-2 pr-4">Symbol</th><th className="py-2 pr-4">TF</th><th className="py-2 pr-4">Bars</th><th className="py-2 pr-4">Sources</th><th className="py-2">Latest</th></tr></thead><tbody>{coverage?.bars.map(row => <tr key={`${row.symbol}-${row.timeframe}`} className="border-b border-rule/60"><td className="py-2 pr-4 font-medium">{row.symbol}</td><td className="py-2 pr-4">{row.timeframe}</td><td className="py-2 pr-4 tabular-nums">{n(row.bars)}</td><td className="py-2 pr-4 tabular-nums">{row.sources}</td><td className="py-2 text-ink-soft">{age(row.last_ts)}</td></tr>)}</tbody></table></div>
      {coverage && coverage.bars.length === 0 && <p className="mt-3 text-sm text-ink-soft">No bars yet. The quant ingest has not run or every provider was unavailable.</p>}
    </section>
    <section className="rounded border border-rule bg-surface p-4">
      <h2 className="font-display text-xl">Latest features</h2>
      <div className="mt-3 overflow-x-auto"><table className="w-full text-left text-sm"><thead><tr className="border-b border-rule text-[11px] uppercase tracking-widest text-ink-faint"><th className="py-2 pr-4">Symbol</th><th className="py-2 pr-4">TF</th><th className="py-2 pr-4">Feature</th><th className="py-2 pr-4">Value</th><th className="py-2">At</th></tr></thead><tbody>{features?.slice(0, 80).map((row, i) => <tr key={`${row.symbol}-${row.timeframe}-${row.feature}-${i}`} className="border-b border-rule/60"><td className="py-2 pr-4 font-medium">{row.symbol}</td><td className="py-2 pr-4">{row.timeframe}</td><td className="py-2 pr-4">{row.feature}</td><td className="py-2 pr-4 tabular-nums">{row.value == null ? "—" : row.value.toFixed(4)}</td><td className="py-2 text-ink-soft">{age(row.ts)}</td></tr>)}</tbody></table></div>
      {features && features.length === 0 && <p className="mt-3 text-sm text-ink-soft">No features yet. They appear after the first bars ingest.</p>}
    </section>
  </div>;
}
