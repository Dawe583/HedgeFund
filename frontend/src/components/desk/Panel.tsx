import type { ReactNode } from "react";

export function Panel({ title, note, children, className = "" }: {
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
