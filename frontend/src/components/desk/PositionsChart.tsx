import { useEffect, useMemo, useRef, useState } from "react";
import {
  CandlestickSeries,
  createChart,
  createSeriesMarkers,
  HistogramSeries,
  type IChartApi,
  type SeriesMarker,
  type UTCTimestamp,
} from "lightweight-charts";
import { getHistory, type Candle } from "../../api/market";
import { getRecentTrades, getTradingPositions, type PaperChartBook, type TradingPosition, type TradingClosedTrade } from "../../api/trading";
import { monochromeCandles, noChartGrid, priceFmt } from "./common";
import { Panel } from "./Panel";

/* The positions chart David asked for: a TradingView-style candle chart of
   one traded symbol with every open position drawn as its exact entry, stop
   loss and take profit price lines, entries/exits as markers, and closed
   trades marked on the days they happened. What was bought or sold is read
   off the chart, not out of a table. */

const LINE_STYLE = 2; // dashed

function ts(iso: string | null | undefined): UTCTimestamp | null {
  if (!iso) return null;
  const t = Math.floor(new Date(iso).getTime() / 1000);
  return Number.isNaN(t) ? null : (t as UTCTimestamp);
}

const BOOKS = ["main", "crypto", "tradflow"] as const;
const RANGES = ["5D", "1M", "3M", "1Y", "MAX"] as const;

function instrumentKey(symbol: string) {
  return symbol.toUpperCase().replace(/-(USD|USDT)$|USDT$/, "");
}

export default function PositionsChart({ symbol, onPick }: { symbol: string; onPick: (s: string) => void }) {
  const host = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState<TradingPosition[] | null>(null);
  const [closed, setClosed] = useState<TradingClosedTrade[] | null>(null);
  const [book, setBook] = useState<PaperChartBook>("main");
  const [range, setRange] = useState<(typeof RANGES)[number]>("1M");
  const [candles, setCandles] = useState<Candle[] | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [ledgerFailed, setLedgerFailed] = useState(false);

  useEffect(() => {
    let alive = true;
    setOpen(null);
    setClosed(null);
    setLedgerFailed(false);
    const load = () => Promise.all([getTradingPositions(undefined, book), getRecentTrades(undefined, book)]).then(
      ([p, t]) => {
        if (!alive) return;
        setOpen(p);
        setClosed(t);
        setLedgerFailed(false);
      },
      () => alive && setLedgerFailed(true),
    );
    void load();
    const timer = window.setInterval(load, 60_000);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [book]);

  const symbols = useMemo(() => {
    const s = new Set<string>();
    open?.forEach((p) => s.add(p.symbol));
    closed?.forEach((t) => s.add(t.symbol));
    return [...s];
  }, [open, closed]);
  const paperSymbol = symbols.find((s) => instrumentKey(s) === instrumentKey(symbol));
  const ledgerReady = open !== null || ledgerFailed;

  useEffect(() => {
    if (!ledgerReady) return;
    let alive = true;
    setCandles(null);
    setFailed(null);
    const load = () => getHistory(paperSymbol ?? symbol, range, paperSymbol !== undefined).then(
      (d) => {
        if (!alive) return;
        setCandles(d);
        setFailed(null);
      },
      () => alive && setFailed(`No price history for ${symbol} right now.`),
    );
    void load();
    const timer = window.setInterval(load, 60_000);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [symbol, range, paperSymbol, ledgerReady]);

  const leg = useMemo(() => {
    if (!symbol) return null;
    return {
      open: (open ?? []).filter((p) => paperSymbol !== undefined && instrumentKey(p.symbol) === instrumentKey(symbol)),
      closed: (closed ?? []).filter((t) => paperSymbol !== undefined && instrumentKey(t.symbol) === instrumentKey(symbol)),
    };
  }, [symbol, open, closed, paperSymbol]);

  useEffect(() => {
    if (!host.current || !candles || candles.length < 2 || !leg) return;
    const c = {
      faint: "#555", hair: "#d0cdc4", up: "#286139", down: "#a12c2b", olive: "#656419", ink: "#222",
    };
    const chart: IChartApi = createChart(host.current, {
      width: host.current.clientWidth,
      height: 400,
      layout: {
        background: { color: "#f5f3ed" },
        textColor: c.faint,
        fontSize: 10,
        fontFamily: "Archivo, sans-serif",
        attributionLogo: true,
      },
      grid: noChartGrid,
      rightPriceScale: { borderColor: c.hair },
      timeScale: { borderColor: c.hair, timeVisible: range === "1M" || range === "5D" },
      crosshair: { horzLine: { labelVisible: true } },
    });
    const series = chart.addSeries(CandlestickSeries, monochromeCandles);
    series.setData(candles.map((k) => ({
      time: k.time as UTCTimestamp, open: k.open, high: k.high, low: k.low, close: k.close,
    })));
    const vol = chart.addSeries(HistogramSeries, { priceScaleId: "vol", priceLineVisible: false, lastValueVisible: false });
    chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.85, bottom: 0 } });
    vol.setData(candles.map((k) => ({
      time: k.time as UTCTimestamp, value: k.volume, color: k.close >= k.open ? `${c.up}55` : `${c.down}55`,
    })));

    // Price lines: exact entry, SL, TP for each open position — the three
    // rails of a live trade, labelled on the axis.
    for (const p of leg.open) {
      series.createPriceLine({
        price: p.entry_price, color: c.olive, lineWidth: 1, lineStyle: LINE_STYLE,
        axisLabelVisible: true, title: `entry ${p.side} ${p.qty}`,
      });
      series.createPriceLine({
        price: p.stop_loss, color: c.down, lineWidth: 1, lineStyle: LINE_STYLE,
        axisLabelVisible: true, title: "SL",
      });
      series.createPriceLine({
        price: p.take_profit, color: c.up, lineWidth: 1, lineStyle: LINE_STYLE,
        axisLabelVisible: true, title: "TP",
      });
    }

    const markers: SeriesMarker<UTCTimestamp>[] = [];
    const interval = Math.min(...candles.slice(1).map((k, i) => k.time - candles[i].time).filter((width) => width > 0));
    const mark = (iso: string | null | undefined, price: unknown, color: string, text: string, shape: "circle" | "square" = "circle") => {
      const t = ts(iso);
      if (t === null || typeof price !== "number" || !Number.isFinite(price)) return;
      const index = candles.findLastIndex((k) => k.time <= t);
      if (index < 0 || t - candles[index].time >= interval) return;
      markers.push({ time: candles[index].time as UTCTimestamp, position: "atPriceMiddle", price, color, shape, text });
    };
    for (const p of leg.open) {
      mark(p.opened_at, p.entry_price, c.olive, `Open ${p.side}`);
    }
    for (const tr of leg.closed) {
      mark(tr.entry_time, tr.entry_price, c.ink, `Entry ${tr.side}`);
      mark(tr.exit_time, tr.exit_price, tr.pnl >= 0 ? c.up : c.down, tr.exit_reason ? `Exit: ${tr.exit_reason.replaceAll("_", " ")}` : "Exit", "square");
      const details = tr.signal_chain?.details as Record<string, unknown> | undefined;
      mark(tr.entry_time, details?.stop_price, c.down, "SL at signal");
      mark(tr.entry_time, details?.tp_price, c.up, "TP at signal");
      if (tr.stop_loss_at_exit !== details?.stop_price) mark(tr.exit_time, tr.stop_loss_at_exit, c.down, "SL at exit");
      if (tr.take_profit_at_exit !== details?.tp_price) mark(tr.exit_time, tr.take_profit_at_exit, c.up, "TP at exit");
    }
    markers.sort((a, b) => (a.time as number) - (b.time as number));
    if (markers.length) createSeriesMarkers(series, markers);

    chart.timeScale().fitContent();
    const ro = new ResizeObserver(() => {
      if (host.current) chart.applyOptions({ width: host.current.clientWidth });
    });
    ro.observe(host.current);
    return () => {
      ro.disconnect();
      chart.remove();
    };
  }, [candles, leg, range]);

  const openCount = leg?.open.length ?? 0;
  const closedCount = leg?.closed.length ?? 0;

  return (
    <Panel
      title={`Trading history · ${symbol}`}
      note={
          <span className="flex flex-wrap items-center gap-2">
            <select aria-label="Paper book" value={book} onChange={(e) => setBook(e.target.value as PaperChartBook)}>
              {BOOKS.map((b) => <option key={b} value={b}>{b}</option>)}
            </select>
            <select aria-label="Chart range" value={range} onChange={(e) => setRange(e.target.value as typeof range)}>
              {RANGES.map((r) => <option key={r}>{r}</option>)}
            </select>
            <select aria-label="Traded instrument" value={symbols.includes(symbol) ? symbol : ""} onChange={(e) => e.target.value && onPick(e.target.value)}>
              <option value="">Traded symbols</option>
              {symbols.map((s) => <option key={s}>{s}</option>)}
            </select>
          </span>
      }
    >
      {failed ? (
        <p className="px-3 py-3 text-sm text-ink-faint">{failed}</p>
      ) : !candles ? (
        <p className="px-3 py-3 text-sm text-ink-faint">Loading {symbol}…</p>
      ) : candles.length < 2 ? (
        <p className="px-3 py-3 text-sm text-ink-faint">Not enough price history for {symbol}.</p>
      ) : (
        <div ref={host} role="img" aria-label={`${symbol} candles with paper trade markers`} style={{ height: 400 }} />
      )}
      <p role="status" className="px-3 py-2 text-xs text-ink-soft">
        {ledgerFailed ? "Paper ledger unavailable." : open === null ? "Loading paper ledger…" : `${openCount} open · ${closedCount} settled (up to 500 per book). Historical SL/TP appear only when recorded.`}
      </p>
      {leg && leg.open.length > 0 && (
        <ul className="grid gap-px border-t border-hair bg-hair sm:grid-cols-2 lg:grid-cols-3">
          {leg.open.map((p) => (
            <li key={p.id} className="bg-surface px-3 py-1.5 text-xs tabular-nums">
              <span className="font-medium">{p.symbol}</span>{" "}
              <span className={p.side === "short" ? "text-down" : "text-up"}>{p.side} {p.qty}</span>
              <span className="text-ink-faint">
                {" "}entry {priceFmt(p.entry_price)} · SL {priceFmt(p.stop_loss)} · TP {priceFmt(p.take_profit)}
              </span>
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}
