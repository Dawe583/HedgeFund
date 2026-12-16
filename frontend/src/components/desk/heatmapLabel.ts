export type HeatmapLabelLayout =
  | { mode: "full"; value: string; accessibleValue: string }
  | { mode: "value"; value: string; accessibleValue: string }
  | { mode: "none"; value: string; accessibleValue: string };

function trimTrailingZeros(value: string): string {
  return value.includes(".") ? value.replace(/0+$/, "").replace(/\.$/, "") : value;
}

function signedMagnitude(change: number, magnitude: string): string {
  const sign = change > 0 ? "+" : change < 0 ? "−" : "";
  return `${sign}${magnitude}%`;
}

export function heatmapExactChangeLabel(change: number | null | undefined): string {
  if (change == null) return "—";
  return signedMagnitude(change, Math.abs(change).toFixed(2));
}

export function heatmapChangeLabel(change: number | null | undefined, compact = false): string {
  if (change == null) return "—";
  const absolute = Math.abs(change);
  const magnitude = compact && absolute >= 1
    ? String(Math.round(absolute))
    : compact
      ? trimTrailingZeros(absolute.toPrecision(1))
      : trimTrailingZeros(absolute.toFixed(2));
  return signedMagnitude(change, magnitude);
}

function layout(mode: HeatmapLabelLayout["mode"], change: number | null | undefined, compact = false): HeatmapLabelLayout {
  return { mode, value: heatmapChangeLabel(change, compact), accessibleValue: heatmapExactChangeLabel(change) } as HeatmapLabelLayout;
}

export function heatmapLabelLayout(width: number, height: number, change: number | null | undefined): HeatmapLabelLayout {
  if (width >= 64 && height >= 34) return layout("full", change);
  if (width >= 44 && height >= 16) return layout("value", change);
  if (width >= 28 && height >= 14) return layout("value", change, true);
  return layout("none", change);
}
