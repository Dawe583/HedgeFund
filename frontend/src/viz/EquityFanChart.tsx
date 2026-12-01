import { useEffect, useRef } from "react";
import { createChart, LineSeries, type IChartApi, type UTCTimestamp } from "lightweight-charts";
import type { TradingEquityFan } from "../api/trading";
import { cssToken, onThemePaint } from "./chartTheme";

/* The validation equity fan — Vibe's percentile bands over the Monte Carlo
   permuted paths, with the run's actual path drawn over them.

   What it shows, exactly: every permutation of the SAME trades, plotted by
   trade step. The x axis is a step index, not a clock — the fan answers
   "where could this path have ended up", never "when". lightweight-charts
   speaks only timestamps, so steps are cast into the time slot and the time
   scale is hidden: the axis is never read as a date because it never draws
   one. The caption beside the chart names the axis in words.

   The bands: p5/p95 outer, p25/p75 inner, p50 the median path — plus a
   handful of individual sample paths in hairline ink, because a band alone
   reads as a boundary and the paths ARE the distribution. The actual path
   is the one line in the accent colour: it is the experiment, everything
   else is the null. */

function chartColors() {
  return {
    layout: { textColor: cssToken("--color-ink-soft", "#6f6a5f") },
    grid: { horzLines: { color: cssToken("--color-hair", "#e5e0d4") } },
    rightPriceScale: { borderColor: cssToken("--color-rule", "#cfc8b8") },
  };
}

function seriesColors() {
  const hairline = cssToken("--color-ink-faint", "#a39d8f");
  return {
    sample: hairline + "55",
    outerBand: hairline,
    innerBand: cssToken("--color-ink-soft", "#6f6a5f"),
    actual: cssToken("--color-olive", "#5a6247"),
  };
}

/** The fan is drawable when the bands and steps agree in length and there
    are at least two steps — one step is a point, not a path. */
function fanDrawable(fan: TradingEquityFan): boolean {
  const n = fan.steps.length;
  return (
    n >= 2 &&
    fan.band_p5.length === n &&
    fan.band_p95.length === n &&
    fan.band_p50.length === n &&
    fan.actual.length === n
  );
}

export function EquityFanChart({ fan, height = 220 }: { fan: TradingEquityFan; height?: number }) {
  const hostRef = useRef<HTMLDivElement>(null);
  const canDraw = fanDrawable(fan);

  useEffect(() => {
    if (!canDraw || !hostRef.current) return;
    const colors = chartColors();
    const chart: IChartApi = createChart(hostRef.current, {
      ...colors,
      width: hostRef.current.clientWidth,
      height,
      layout: {
        background: { color: "transparent" },
        ...colors.layout,
        fontSize: 10,
        fontFamily: "Archivo, sans-serif",
      },
      grid: {
        ...colors.grid,
        vertLines: { visible: false },
      },
      // the x axis is trade steps, not time — hidden, and the caption says
      // what it is. A date axis over step data would be the lie this chart
      // exists to not tell.
      timeScale: { visible: false },
    });

    const palette = seriesColors();
    const recolor: ((colors: typeof palette) => void)[] = [];

    const line = (tone: keyof typeof palette, width: 1 | 2, title: string) => {
      const series = chart.addSeries(LineSeries, {
        color: palette[tone],
        lineWidth: width,
        priceLineVisible: false,
        lastValueVisible: false,
        crosshairMarkerVisible: false,
        title,
      });
      recolor.push((colors) => series.applyOptions({ color: colors[tone] }));
      return series;
    };

    const points = (values: number[]) =>
      fan.steps.map((step, i) => ({ time: step as UTCTimestamp, value: values[i] }));

    // sample paths first, beneath everything — they are texture, not data ink
    for (const path of fan.samples.slice(0, 30)) {
      if (path.length !== fan.steps.length) continue;
      line("sample", 1, "").setData(points(path));
    }
    line("outerBand", 1, "p5/p95").setData(points(fan.band_p5));
    line("outerBand", 1, "p5/p95").setData(points(fan.band_p95));
    line("innerBand", 1, "p25/p75").setData(points(fan.band_p25));
    line("innerBand", 1, "p25/p75").setData(points(fan.band_p75));
    line("innerBand", 2, "p50").setData(points(fan.band_p50));
    line("actual", 2, "actual").setData(points(fan.actual));

    chart.timeScale().fitContent();

    const observer = new ResizeObserver(() => {
      if (hostRef.current) chart.applyOptions({ width: hostRef.current.clientWidth });
    });
    observer.observe(hostRef.current);
    const stopTheme = onThemePaint(() => {
      chart.applyOptions(chartColors());
      const colors = seriesColors();
      recolor.forEach((apply) => apply(colors));
    });
    return () => {
      stopTheme();
      observer.disconnect();
      chart.remove();
    };
  }, [fan, canDraw, height]);

  if (!canDraw) {
    return (
      <div className="flex items-center justify-center text-sm text-ink-soft" style={{ height }}>
        The fan cannot be drawn — the bands and the step axis disagree, which means the recorded
        fan is incomplete, not that there is nothing to say.
      </div>
    );
  }
  return <div ref={hostRef} style={{ height }} />;
}
