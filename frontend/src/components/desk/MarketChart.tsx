import { useEffect, useMemo, useRef, useState } from "react";
import {
  CandlestickSeries,
  createChart,
  HistogramSeries,
  LineSeries,
  type IChartApi,
  type LineData,
  type UTCTimestamp,
} from "lightweight-charts";
import { getHistory, type Candle } from "../../api/market";
import { bollinger, ema, macd, rsi, sma, vwap } from "../../indicators";
import { cssToken, onThemePaint } from "../../viz/chartTheme";
import { Panel } from "./common";
import { LiveQuoteStrip } from "./OrderBook";
import { useHyperliquidStream } from "./hyperliquid";

/* The desk's price chart: one lightweight-charts canvas with the candle
   series, a volume histogram on an overlay scale, overlay indicators drawn as
   lines (SMA/EMA/VWAP/Bollinger), and optional RSI/MACD sub-charts stacked
   beneath — TradingView's layout, in the Aurelio palette. All series colors
   come from resolved CSS tokens so every theme paints its own chart. */

const RANGES = ["1D", "5D", "1M", "3M", "6M", "1Y", "5Y", "MAX"] as const;
type RangeKey = (typeof RANGES)[number];

const OVERLAYS = [
  { key: "sma", label: "SMA 20" },
  { key: "ema", label: "EMA 50" },
  { key: "vwap", label: "VWAP" },
  { key: "bb", label: "BB 20,2" },
] as const;
type OverlayKey = (typeof OVERLAYS)[number]["key"];

function chartColors() {
  const ink = cssToken("--color-ink", "#222");
  const faint = cssToken("--color-ink-faint", "#999");
  const hair = cssToken("--color-hair", "#e5e2da");
  const up = cssToken("--color-up", "#2f6b2f");
  const down = cssToken("--color-down", "#a33b3b");
  const olive = cssToken("--color-olive", "#6b7a3a");
  return {
    layout: { textColor: faint },
    grid: { vertLines: { color: hair }, horzLines: { color: hair } },
    timeScale: { borderColor: hair },
    rightPriceScale: { borderColor: hair },
    up, down, olive,
    ind1: cssToken("--color-accent-2", olive),
    ind2: ink,
    ind3: down,
  };
}

function toLine(points: { time: number; value: number }[]): LineData<UTCTimestamp>[] {
  return points.map((p) => ({ time: p.time as UTCTimestamp, value: p.value }));
}

function SubChart({ points, bands, height = 110, label }: {
  points?: { time: number; value: number }[];
  bands?: ReturnType<typeof macd>;
  height?: number;
  label: string;
}) {
  const host = useRef<HTMLDivElement>(null);
  const drawable = (points?.length ?? bands?.macd.length ?? 0) > 1;
  useEffect(() => {
    if (!drawable || !host.current) return;
    const c = chartColors();
    const chart: IChartApi = createChart(host.current, {
      width: host.current.clientWidth,
      height,
      layout: { background: { color: "transparent" }, ...c.layout, fontSize: 10, fontFamily: "Archivo, sans-serif" },
      grid: c.grid,
      rightPriceScale: c.rightPriceScale,
      timeScale: { ...c.timeScale, visible: false },
    });
    if (points) {
      const s = chart.addSeries(LineSeries, { color: c.olive, lineWidth: 1, priceLineVisible: false });
      s.setData(toLine(points));
      s.createPriceLine({ price: 70, color: c.down, lineStyle: 2, lineWidth: 1, axisLabelVisible: true, title: "" });
      s.createPriceLine({ price: 30, color: c.up, lineStyle: 2, lineWidth: 1, axisLabelVisible: true, title: "" });
    }
    if (bands) {
      const h = chart.addSeries(HistogramSeries, { priceLineVisible: false });
      h.setData(bands.histogram.map((p) => ({
        time: p.time as UTCTimestamp,
        value: p.value,
        color: p.value >= 0 ? c.up : c.down,
      })));
      const m = chart.addSeries(LineSeries, { color: c.ind1, lineWidth: 1, priceLineVisible: false });
      m.setData(toLine(bands.macd));
      const sig = chart.addSeries(LineSeries, { color: c.ind3, lineWidth: 1, lineStyle: 2, priceLineVisible: false });
      sig.setData(toLine(bands.signal));
    }
    chart.timeScale().fitContent();
    const ro = new ResizeObserver(() => {
      if (host.current) chart.applyOptions({ width: host.current.clientWidth });
    });
    ro.observe(host.current);
    const stopTheme = onThemePaint(() => chart.applyOptions(chartColors()));
    return () => {
      stopTheme();
      ro.disconnect();
      chart.remove();
    };
  }, [points, bands, drawable, height]);
  if (!drawable) return null;
  return (
    <div>
      <p className="px-3 pt-1 text-[0.65rem] uppercase tracking-wide text-ink-faint">{label}</p>
      <div ref={host} style={{ height }} />
    </div>
  );
}

export default function MarketChart({ symbol, height = 380, children }: {
  symbol: string;
  height?: number;
  children?: React.ReactNode;
}) {
  const host = useRef<HTMLDivElement>(null);
  const [range, setRange] = useState<RangeKey>("6M");
  const [overlays, setOverlays] = useState<Set<OverlayKey>>(new Set(["sma", "ema"]));
  const [lower, setLower] = useState<"none" | "rsi" | "macd">("none");
  const [candles, setCandles] = useState<Candle[] | null>(null);
  const [failed, setFailed] = useState(false);
  const live = useHyperliquidStream(symbol);
  const liveCandle = useRef<{ update: (bar: { time: UTCTimestamp; open: number; high: number; low: number; close: number }) => void } | null>(null);
  const liveVol = useRef<{ update: (bar: { time: UTCTimestamp; value: number }) => void } | null>(null);

  // Merge the streamed 1m candle into the chart's last bar: same bar time,
  // widened high/low, latest close — so the tape moves without repainting.
  useEffect(() => {
    const c = live?.candle;
    if (!c || !candles?.length || !liveCandle.current) return;
    const last = candles[candles.length - 1];
    const barWidth = candles.length > 1 ? candles[1].time - candles[0].time : 86_400;
    const bar = c.time >= last.time + barWidth
      ? { time: c.time, open: c.open, high: c.high, low: c.low, close: c.close }
      : { time: last.time, open: last.open, high: Math.max(last.high, c.high), low: Math.min(last.low, c.low), close: c.close };
    try {
      liveCandle.current.update(bar as { time: UTCTimestamp; open: number; high: number; low: number; close: number });
      liveVol.current?.update({ time: bar.time as UTCTimestamp, value: c.volume });
    } catch {
      /* a bar older than the series is a no-op */
    }
  }, [live?.candle, candles]);

  useEffect(() => {
    let alive = true;
    setCandles(null);
    setFailed(false);
    getHistory(symbol, range).then(
      (d) => alive && setCandles(d),
      () => alive && setFailed(true),
    );
    return () => {
      alive = false;
    };
  }, [symbol, range]);

  const ind = useMemo(() => {
    if (!candles) return null;
    return {
      sma: overlays.has("sma") ? sma(candles, 20) : null,
      ema: overlays.has("ema") ? ema(candles, 50) : null,
      vwap: overlays.has("vwap") ? vwap(candles) : null,
      bb: overlays.has("bb") ? bollinger(candles) : null,
      rsi: lower === "rsi" ? rsi(candles) : null,
      macd: lower === "macd" ? macd(candles) : null,
    };
  }, [candles, overlays, lower]);

  useEffect(() => {
    if (!host.current || !candles || candles.length < 2) return;
    const c = chartColors();
    const chart: IChartApi = createChart(host.current, {
      width: host.current.clientWidth,
      height,
      layout: { background: { color: "transparent" }, ...c.layout, fontSize: 10, fontFamily: "Archivo, sans-serif" },
      grid: c.grid,
      rightPriceScale: c.rightPriceScale,
      timeScale: c.timeScale,
      crosshair: { horzLine: { labelVisible: true } },
    });
    const candleSeries = chart.addSeries(CandlestickSeries, {
      upColor: c.up,
      downColor: c.down,
      wickUpColor: c.up,
      wickDownColor: c.down,
      borderVisible: false,
    });
    candleSeries.setData(candles.map((k) => ({
      time: k.time as UTCTimestamp,
      open: k.open,
      high: k.high,
      low: k.low,
      close: k.close,
    })));
    const vol = chart.addSeries(HistogramSeries, {
      priceScaleId: "vol",
      priceLineVisible: false,
      lastValueVisible: false,
    });
    chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
    vol.setData(candles.map((k) => ({
      time: k.time as UTCTimestamp,
      value: k.volume,
      color: k.close >= k.open ? `${c.up}55` : `${c.down}55`,
    })));
    const overlays_: [LineData<UTCTimestamp>[] | null, string, 1 | 2][] = [];
    if (ind?.sma) overlays_.push([toLine(ind.sma), c.ind1, 2]);
    if (ind?.ema) overlays_.push([toLine(ind.ema), c.ind3, 2]);
    if (ind?.vwap) overlays_.push([toLine(ind.vwap), c.ind2, 1]);
    if (ind?.bb) {
      overlays_.push([toLine(ind.bb.upper), c.ind1, 1]);
      overlays_.push([toLine(ind.bb.middle), c.ind1, 1]);
      overlays_.push([toLine(ind.bb.lower), c.ind1, 1]);
    }
    for (const [data, color, w] of overlays_) {
      if (!data) continue;
      const s = chart.addSeries(LineSeries, { color, lineWidth: w, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
      s.setData(data);
    }
    liveCandle.current = candleSeries;
    liveVol.current = vol;
    chart.timeScale().fitContent();
    const ro = new ResizeObserver(() => {
      if (host.current) chart.applyOptions({ width: host.current.clientWidth });
    });
    ro.observe(host.current);
    const stopTheme = onThemePaint(() => chart.applyOptions(chartColors()));
    return () => {
      stopTheme();
      ro.disconnect();
      chart.remove();
      liveCandle.current = null;
      liveVol.current = null;
    };
  }, [candles, ind, height]);

  const toggle = (k: OverlayKey) =>
    setOverlays((prev) => {
      const next = new Set(prev);
      if (next.has(k)) next.delete(k);
      else next.add(k);
      return next;
    });

  return (
    <Panel
      title={`Chart · ${symbol}`}
      note={
        <span className="flex flex-wrap items-center gap-2">
          {OVERLAYS.map((o) => (
            <button key={o.key} onClick={() => toggle(o.key)}
              className={overlays.has(o.key) ? "font-semibold text-ink underline underline-offset-2" : "text-ink-faint hover:text-ink"}>
              {o.label}
            </button>
          ))}
          <span className="text-ink-faint">·</span>
          {(["none", "rsi", "macd"] as const).map((m) => (
            <button key={m} onClick={() => setLower(m)}
              className={lower === m ? "font-semibold text-ink underline underline-offset-2" : "text-ink-faint hover:text-ink"}>
              {m.toUpperCase()}
            </button>
          ))}
          <span className="text-ink-faint">·</span>
          {RANGES.map((r) => (
            <button key={r} onClick={() => setRange(r)}
              className={range === r ? "font-semibold text-ink underline underline-offset-2" : "text-ink-faint hover:text-ink"}>
              {r}
            </button>
          ))}
        </span>
      }
    >
      <LiveQuoteStrip live={live} />
      {failed && !candles ? (
        <p className="px-3 py-3 text-sm text-ink-faint">History unavailable for {symbol} right now.</p>
      ) : !candles ? (
        <p className="px-3 py-3 text-sm text-ink-faint">Loading {symbol}…</p>
      ) : (
        <div ref={host} style={{ height }} />
      )}
      <SubChart points={ind?.rsi ?? undefined} label="RSI 14" />
      <SubChart bands={ind?.macd ?? undefined} label="MACD 12,26,9" />
      {children}
    </Panel>
  );
}
