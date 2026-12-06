import { useHyperliquidStream, type LiveCrypto } from "./hyperliquid";
import { compact, pct, priceFmt, tdCls, thCls, tone } from "./common";
import { Panel } from "./Panel";

function BookRows({ side, levels, color }: {
  side: "bid" | "ask";
  levels: [number, number][];
  color: string;
}) {
  const top = levels.slice(0, 12);
  let cumulative = 0;
  const rows = top.map(([px, sz]) => (cumulative += sz, { px, sz, cumulative }));
  const max = rows[rows.length - 1]?.cumulative || 1;
  const cells = (side === "ask" ? [...rows].reverse() : rows).map((r) => (
    <tr key={r.px} className="border-b border-hair/60 relative">
      <td
        className="absolute inset-y-0 right-0"
        style={{ width: `${Math.min(100, (r.cumulative / max) * 100)}%`, background: color, opacity: 0.12 }}
      />
      <td className={tdCls + " relative text-right " + (side === "bid" ? "text-up" : "text-down")}>{priceFmt(r.px)}</td>
      <td className={tdCls + " relative text-right"}>{compact(r.sz)}</td>
      <td className={tdCls + " relative text-right text-ink-faint"}>{compact(r.cumulative)}</td>
    </tr>
  ));
  return <>{cells}</>;
}

export function OrderBookPanel({ symbol }: { symbol: string }) {
  const live = useHyperliquidStream(symbol);
  const book = live?.book;
  const spread = book && book.bids[0] && book.asks[0] ? book.asks[0][0] - book.bids[0][0] : null;
  return (
    <Panel
      title={live ? `L2 order book · ${live.coin} (Hyperliquid)` : "L2 order book"}
      note={
        live
          ? <span className="flex items-center gap-2">
              <span className={live.connected ? "text-up" : "text-ink-faint"}>●</span>
              {live.connected ? "live" : "reconnecting…"}
              {spread != null && ` · spread ${priceFmt(spread)}`}
            </span>
          : undefined
      }
    >
      {!book ? (
        <p className="px-3 py-3 text-sm text-ink-faint">
          {live ? `Connecting to Hyperliquid for ${live.coin}…` : "Order book is only live for crypto perps."}
        </p>
      ) : (
        <div className="grid grid-cols-2 divide-x divide-hair">
          <table className="w-full">
            <thead>
              <tr className="border-b border-hair">
                <th className={thCls + " text-right"}>Ask</th>
                <th className={thCls + " text-right"}>Size</th>
                <th className={thCls + " text-right"}>Total</th>
              </tr>
            </thead>
            <tbody><BookRows side="ask" levels={book.asks} color="var(--color-down)" /></tbody>
          </table>
          <table className="w-full">
            <thead>
              <tr className="border-b border-hair">
                <th className={thCls + " text-right"}>Bid</th>
                <th className={thCls + " text-right"}>Size</th>
                <th className={thCls + " text-right"}>Total</th>
              </tr>
            </thead>
            <tbody><BookRows side="bid" levels={book.bids} color="var(--color-up)" /></tbody>
          </table>
        </div>
      )}
    </Panel>
  );
}

export function LiveQuoteStrip({ live }: { live: LiveCrypto | null }) {
  if (!live?.quote) return null;
  const q = live.quote;
  return (
    <div className="flex flex-wrap items-baseline gap-x-3 rounded-sm border border-rule bg-surface px-3 py-1.5">
      <span className={live.connected ? "text-up" : "text-ink-faint"}>●</span>
      <span className="text-[0.65rem] font-medium uppercase tracking-wide text-ink-soft">{q.coin} perp · Hyperliquid</span>
      <span className="text-sm tabular-nums font-semibold">{priceFmt(q.price)}</span>
      <span className={`text-sm tabular-nums ${tone(q.changePercent)}`}>{pct(q.changePercent)}</span>
      <span className="text-xs text-ink-faint">
        vol {compact(q.volume24h)} · OI {compact(q.openInterest)}
        {q.funding != null && ` · funding ${(q.funding * 100).toFixed(4)}%`}
      </span>
    </div>
  );
}
