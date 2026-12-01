import type { MLPredictionFreshnessItem } from "../api/trading";
import type { BadgeTone } from "./tradingStatus";

export function predictionFreshnessBadge(
  anchor: string | null,
  freshness: MLPredictionFreshnessItem | undefined,
): { label: string; tone: BadgeTone; title: string } {
  if (!freshness || freshness.bar_close_time !== anchor) {
    return { label: "Unknown", tone: "muted", title: "Freshness is unavailable for this prediction" };
  }
  if (freshness.status === "no_tape") {
    return { label: "No tape", tone: "muted", title: "No stored research candles for this series" };
  }
  const title = `Latest stored candle open (UTC): ${freshness.latest_candle_open_time} · Last committed scan (UTC): ${freshness.last_scan_ts}`;
  if (freshness.status === "current") return { label: "Current", tone: "up", title };
  const bars = freshness.bars_behind;
  const label = bars ? `${bars} ${bars === 1 ? "bar" : "bars"} behind` : "Stale anchor";
  return { label, tone: "down", title };
}
