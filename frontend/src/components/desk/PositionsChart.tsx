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
import { getRecentTrades, getTradingPositions, type TradingPosition, type TradingClosedTrade } from "../../api/trading";
import { cssToken, onThemePaint } from "../../viz/chartTheme";
import { priceFmt } from "./common";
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

export default function PositionsChart() {
  const host = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState<TradingPosition[] | null>(null);
  const [closed, setClosed] = useState<TradingClosedTrade[] | null>(null);
  const [symbol, setSymbol] = useState<string | null>(null);
  const [candles, setCandles] = useState<Candle[] | null>(null);
  const [failed, setFailed] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    Promise.all([getTradingPositions(), getRecentTrades()]).then(
      ([p, t]) => {
        if (!alive) return;
        setOpen(p);
        setClosed(t);
        setSymbol((cur) => cur ?? p[0]?.symbol ?? t[0]?.symbol ?? null);
      },
      () => alive && setFailed("Position data unavailable right now."),
    );
    return () => {
      alive = false;
    };
  }, []);

  const symbols = useMemo(() => {
    const s = new Set<string>();
    open?.forEach((p) => s.add(p.symbol));
    closed?.forEach((t) => s.add(t.symbol));
    return [...s];
  }, [open, closed]);

  useEffect(() => {
    if (!symbol) return;
    let alive = true;
    setCandles(null);
    setFailed(null);
    getHistory(symbol, "3M").then(
      (d) => alive && setCandles(d),
      () => alive && setFailed(`No price history for ${symbol} right now.`),
    );
    return () => {
      alive = false;
    };
  }, [symbol]);

  const leg = useMemo(() => {
    if (!symbol) return null;
    return {
      open: (open ?? []).filter((p) => p.symbol === symbol),
      closed: (closed ?? []).filter((t) => t.symbol === symbol),
    };
  }, [symbol, open, closed]);

  useEffect(() => {
    if (!host.current || !candles || candles.length < 2 || !leg) return;
    const c = {
      faint: cssToken("--color-ink-faint", "#999"),
      hair: cssToken("--color-hair", "#e5e2da"),
      up: cssToken("--color-up", "#2f6b2f"),
      down: cssToken("--color-down", "#a33b3b"),
      olive: cssToken("--color-olive", "#6b7a3a"),
      ink: cssToken("--color-ink", "#222"),
    };
    const chart: IChartApi = createChart(host.current, {
      width: host.current.clientWidth,
      height: 400,
      layout: {
        background: { color: "transparent" },
        textColor: c.faint,
        fontSize: 10,
        fontFamily: "Archivo, sans-serif",
      },
      grid: { vertLines: { color: c.hair }, horzLines: { color: c.hair } },
      rightPriceScale: { borderColor: c.hair },
      timeScale: { borderColor: c.hair },
      crosshair: { horzLine: { labelVisible: true } },
    });
    const series = chart.addSeries(CandlestickSeries, {
      upColor: c.up, downColor: c.down, wickUpColor: c.up, wickDownColor: c.down, borderVisible: false,
    });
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

    // Markers: open entries at signal/open time, closed entries + exits at
    // their times. Above/below follows the trade side so the direction reads
    // off the shape of the marker.
    const markers: SeriesMarker<UTCTimestamp>[] = [];
    for (const p of leg.open) {
      const t = ts(p.opened_at);
      if (t) markers.push({
        time: t,
        position: p.side === "short" ? "aboveBar" : "belowBar",
        color: c.olive,
        shape: p.side === "short" ? "arrowDown" : "arrowUp",
        text: `open ${p.side}`,
      });
    }
    for (const tr of leg.closed) {
      const te = ts(tr.entry_time);
      if (te) markers.push({
        time: te,
        position: tr.side === "short" ? "aboveBar" : "belowBar",
        color: c.ink,
        shape: "circle",
        text: `in ${tr.side}`,
      });
      const tx = ts(tr.exit_time);
      if (tx) markers.push({
        time: tx,
        position: tr.pnl >= 0 ? "aboveBar" : "belowBar",
        color: tr.pnl >= 0 ? c.up : c.down,
        shape: "square",
        text: `out ${tr.pnl >= 0 ? "+" : ""}${priceFmt(tr.pnl)}`,
      });
    }
    markers.sort((a, b) => (a.time as number) - (b.time as number));
    if (markers.length) createSeriesMarkers(series, markers);

    chart.timeScale().fitContent();
    const ro = new ResizeObserver(() => {
      if (host.current) chart.applyOptions({ width: host.current.clientWidth });
    });
    ro.observe(host.current);
    const stopTheme = onThemePaint(() => chart.applyOptions({}));
    return () => {
      stopTheme();
      ro.disconnect();
      chart.remove();
    };
  }, [candles, leg]);

  const openCount = leg?.open.length ?? 0;
  const closedCount = leg?.closed.length ?? 0;

  return (
    <Panel
      title="Positions · entry / SL / TP"
      note={
        symbols.length ? (
          <span className="flex flex-wrap items-center gap-2">
            {symbols.map((s) => (
              <button key={s} onClick={() => setSymbol(s)}
                className={symbol === s ? "font-semibold text-ink underline underline-offset-2" : "text-ink-faint hover:text-ink"}>
                {s}
              </button>
            ))}
            <span className="text-ink-faint">{openCount} open · {closedCount} closed</span>
          </span>
        ) : undefined
      }
    >
      {failed ? (
        <p className="px-3 py-3 text-sm text-ink-faint">{failed}</p>
      ) : !symbol ? (
        <p className="px-3 py-3 text-sm text-ink-faint">
          {open === null ? "Loading positions…" : "No positions or closed trades yet — the rails appear here as soon as the engine trades."}
        </p>
      ) : !candles ? (
        <p className="px-3 py-3 text-sm text-ink-faint">Loading {symbol}…</p>
      ) : (
        <div ref={host} style={{ height: 400 }} />
      )}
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
