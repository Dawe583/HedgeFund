import { useEffect, useState, type ReactNode } from "react";
import { locale } from "../ui";

/* The desk's shared chrome and fetch seam. Every panel is the same document —
   bordered sheet, olive eyebrow header, tabular figures — so the wrapper
   lives once here and the screens only fill it in. */

export function Panel({
  title,
  note,
  children,
  className = "",
}: {
  title: string;
  note?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <section className={`rounded-sm border border-rule bg-surface ${className}`}>
      <header className="flex items-baseline justify-between gap-3 border-b border-hair px-3 py-2">
        <h2 className="text-[0.65rem] font-medium uppercase tracking-[0.14em] text-olive">{title}</h2>
        {note != null && <span className="text-[0.65rem] tabular-nums text-ink-faint">{note}</span>}
      </header>
      {children}
    </section>
  );
}

/** The one fetch hook every panel shares: last result kept, failure flagged
    separately, so a refused provider reads as "unavailable", not "empty". */
export function useFetch<T>(load: () => Promise<T>, deps: unknown[], refreshMs?: number) {
  const [data, setData] = useState<T | null>(null);
  const [failed, setFailed] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    let alive = true;
    setData(null);
    setFailed(false);
    setErr(null);
    const run = () =>
      load().then(
        (d) => {
          if (!alive) return;
          setData(d);
          setFailed(false);
        },
        (e: unknown) => {
          if (!alive) return;
          setFailed(true);
          const detail = (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
          setErr(typeof detail === "string" ? detail : null);
        },
      );
    run();
    const id = refreshMs ? window.setInterval(run, refreshMs) : null;
    return () => {
      alive = false;
      if (id) window.clearInterval(id);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  return { data, failed, err };
}

export function Body({ data, failed, err, children }: {
  data: unknown;
  failed: boolean;
  err?: string | null;
  children: ReactNode;
}) {
  if (data === null) {
    return <p className="px-3 py-3 text-sm text-ink-faint">{failed ? (err ?? "Unavailable right now.") : "Loading…"}</p>;
  }
  return <>{children}</>;
}

export const priceFmt = (v: number | null | undefined): string => {
  if (v == null) return "—";
  const digits = v < 10 ? 4 : v < 1000 ? 2 : 0;
  return new Intl.NumberFormat(locale, { minimumFractionDigits: digits, maximumFractionDigits: digits }).format(v);
};

export const pctFmt = new Intl.NumberFormat(locale, { signDisplay: "exceptZero", minimumFractionDigits: 2, maximumFractionDigits: 2 });

export function pct(v: number | null | undefined): string {
  return v == null ? "—" : `${pctFmt.format(v)}%`;
}

export function compact(v: number | null | undefined): string {
  if (v == null) return "—";
  return new Intl.NumberFormat(locale, { notation: "compact", maximumFractionDigits: 2 }).format(v);
}

export function tone(v: number | null | undefined): string {
  return v == null || v === 0 ? "text-ink-faint" : v > 0 ? "text-up" : "text-down";
}

export function day(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso.slice(0, 10) : d.toLocaleDateString(locale, { day: "numeric", month: "short" });
}

export function ago(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso).getTime();
  if (Number.isNaN(d)) return iso;
  const m = Math.max(0, Math.round((Date.now() - d) / 60000));
  if (m < 60) return `${m}m ago`;
  if (m < 60 * 24) return `${Math.round(m / 60)}h ago`;
  return `${Math.round(m / 1440)}d ago`;
}

export const thCls = "px-2 py-1.5 text-left text-[0.65rem] font-medium uppercase tracking-wide text-ink-faint";
export const tdCls = "px-2 py-1.5 tabular-nums text-sm";
