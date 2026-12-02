import { useEffect, useRef, useState } from "react";
import { searchSymbols, type SearchHit } from "../api/market";
import MarketChart from "./desk/MarketChart";
import { OrderBookPanel } from "./desk/OrderBook";
import PositionsChart from "./desk/PositionsChart";
import {
  CryptoPanel, EarningsCalendarPanel, EconCalendarPanel, HeatmapPanel, IndexTape,
  MacroPanel, NewsFeed, OptionsPanel, QuotePanel, RecapPanel, ScreenerPanel,
  SectorsStrip, SymbolExtras,
} from "./desk/panels";

/* The desk: one tab that reads like a terminal. A symbol box at the top picks
   what the chart, quote, options and per-symbol sheets talk about; the rest
   of the market — screener, heatmap, crypto, macro, calendars, news — fills
   the page below it. Sub-sections stay flat (no nested tab stack) because a
   desk is scanned, not navigated. */

const SECTIONS = [
  { key: "overview", label: "Overview" },
  { key: "positions", label: "Positions" },
  { key: "screener", label: "Screener" },
  { key: "crypto", label: "Crypto" },
  { key: "macro", label: "Macro & calendars" },
] as const;
type Section = (typeof SECTIONS)[number]["key"];

function SymbolSearch({ value, onPick }: { value: string; onPick: (s: string) => void }) {
  const [q, setQ] = useState(value);
  const [hits, setHits] = useState<SearchHit[]>([]);
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => setQ(value), [value]);
  useEffect(() => {
    if (q.trim().length < 1 || q === value) {
      setHits([]);
      return;
    }
    const id = window.setTimeout(() => {
      searchSymbols(q).then(setHits, () => setHits([]));
    }, 200);
    return () => window.clearTimeout(id);
  }, [q, value]);
  useEffect(() => {
    const close = (e: MouseEvent) => {
      if (!box.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, []);
  return (
    <div ref={box} className="relative">
      <input
        value={q}
        onChange={(e) => {
          setQ(e.target.value);
          setOpen(true);
        }}
        onFocus={() => setOpen(true)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && q.trim()) {
            onPick(q.trim().toUpperCase());
            setOpen(false);
          }
        }}
        placeholder="Search symbol…"
        aria-label="Search symbol"
        className="w-44 border-b border-hair bg-transparent px-1 py-0.5 text-sm text-ink outline-none placeholder:text-ink-faint focus:border-olive"
      />
      {open && hits.length > 0 && (
        <ul className="absolute left-0 top-full z-20 mt-1 max-h-64 w-72 overflow-auto rounded-sm border border-rule bg-surface shadow-md">
          {hits.map((h) => (
            <li key={`${h.symbol}-${h.exchange ?? ""}`}>
              <button
                className="flex w-full items-baseline gap-2 px-2 py-1.5 text-left text-sm hover:bg-surface-2"
                onClick={() => {
                  onPick(h.symbol);
                  setQ(h.symbol);
                  setOpen(false);
                }}
              >
                <span className="font-medium">{h.symbol}</span>
                <span className="truncate text-ink-soft">{h.name ?? ""}</span>
                <span className="ml-auto text-[0.65rem] text-ink-faint">{h.exchange ?? h.type ?? ""}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export default function Desk() {
  const [symbol, setSymbol] = useState("AAPL");
  const [section, setSection] = useState<Section>("overview");
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <SymbolSearch value={symbol} onPick={setSymbol} />
        <nav className="flex gap-3" aria-label="Desk sections">
          {SECTIONS.map((s) => (
            <button
              key={s.key}
              onClick={() => setSection(s.key)}
              aria-current={section === s.key ? "page" : undefined}
              className={
                "border-b-2 px-1 py-0.5 text-sm transition " +
                (section === s.key
                  ? "border-olive font-semibold text-ink"
                  : "border-transparent text-ink-soft hover:text-ink")
              }
            >
              {s.label}
            </button>
          ))}
        </nav>
      </div>
      <IndexTape />

      {section === "overview" && (
        <>
          <RecapPanel />
          <div className="grid gap-4 xl:grid-cols-[2fr_1fr]">
            <div className="space-y-4">
              <MarketChart symbol={symbol} />
              <QuotePanel symbol={symbol} />
              <SymbolExtras symbol={symbol} />
            </div>
            <div className="space-y-4">
              <NewsFeed symbol={symbol} />
              <NewsFeed />
            </div>
          </div>
          <OptionsPanel symbol={symbol} />
        </>
      )}

      {section === "positions" && (
        <>
          <PositionsChart />
          <SectorsStrip />
          <div className="grid gap-4 xl:grid-cols-2">
            <MarketChart symbol={symbol} />
            <ScreenerPanel onPick={setSymbol} />
          </div>
        </>
      )}

      {section === "screener" && (
        <>
          <div className="grid gap-4 xl:grid-cols-2">
            <ScreenerPanel onPick={setSymbol} />
            <HeatmapPanel />
          </div>
          <MarketChart symbol={symbol} />
        </>
      )}

      {section === "crypto" && (
        <>
          <div className="grid gap-4 xl:grid-cols-2">
            <CryptoPanel onPick={setSymbol} />
            <MarketChart symbol={symbol} />
          </div>
          <OrderBookPanel symbol={symbol} />
        </>
      )}

      {section === "macro" && (
        <>
          <div className="grid gap-4 xl:grid-cols-2">
            <MacroPanel />
            <EconCalendarPanel />
          </div>
          <div className="grid gap-4 xl:grid-cols-2">
            <EarningsCalendarPanel />
            <NewsFeed />
          </div>
          <HeatmapPanel />
        </>
      )}
    </div>
  );
}
