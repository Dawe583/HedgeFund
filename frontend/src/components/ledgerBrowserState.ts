import type {
  LedgerBudgetRow,
  LedgerCurveResponse,
  LedgerEquityPoint,
  LedgerVerdictRow,
} from "../api/tradingLedger.ts";

export type VerdictTone = "gain" | "loss" | "muted";

export interface VerdictPresentation {
  text: string;
  cls: string;
  tone: VerdictTone;
  note: string | null;
}

/** Pure verdict badge mapper: only `validated` is green (`text-up`).
    `void` and `untestable` stay muted so superseded or blind cells never
    look like passes. */
export function verdictPill(
  verdict: string,
  recordedVerdict?: string | null,
): VerdictPresentation {
  if (verdict === "validated") {
    return { text: "validated", cls: "font-medium text-up", tone: "gain", note: null };
  }
  if (verdict === "rejected") {
    return { text: "rejected", cls: "text-down", tone: "loss", note: null };
  }
  if (verdict === "untestable") {
    return { text: "untestable", cls: "text-ink-soft", tone: "muted", note: null };
  }
  if (verdict === "void") {
    const note =
      recordedVerdict && recordedVerdict !== "void"
        ? `was ${recordedVerdict}`
        : null;
    return {
      text: "void",
      cls: "text-ink-soft line-through",
      tone: "muted",
      note,
    };
  }
  if (verdict === "error") {
    return { text: "error", cls: "text-ink-soft italic", tone: "muted", note: null };
  }
  return { text: verdict, cls: "text-ink-soft", tone: "muted", note: null };
}

export function powerPill(row: Pick<LedgerVerdictRow, "power_label">): string | null {
  if (!row.power_label) return null;
  if (row.power_label === "unresolvable") return "blind cell";
  if (!row.power_label.startsWith("resolvable")) return row.power_label;
  return row.power_label.replace("resolvable ", "±");
}

export interface BudgetPresentation {
  family: string;
  text: string;
  overBudget: boolean;
}

export function budgetPresentation(row: LedgerBudgetRow): BudgetPresentation {
  const cap = row.declared === null ? "—" : String(row.declared);
  return {
    family: row.family,
    text: `${row.spent}/${cap}`,
    overBudget: row.declared !== null && row.spent > row.declared,
  };
}

export type CurveCellState =
  | { kind: "unrecorded"; label: "no curve recorded" }
  | { kind: "linked"; runId: number; label: string };

export function curveCellState(
  row: Pick<LedgerVerdictRow, "run_id">,
  expanded: boolean,
): CurveCellState {
  if (row.run_id == null) {
    return { kind: "unrecorded", label: "no curve recorded" };
  }
  return {
    kind: "linked",
    runId: row.run_id,
    label: expanded ? `Hide #${row.run_id}` : `Run #${row.run_id}`,
  };
}

export interface CurveLoadEntry {
  loading?: boolean;
  error?: string | null;
  data?: LedgerCurveResponse | null;
}

export type CurvePanelState =
  | { kind: "loading"; message: string }
  | { kind: "error"; message: string }
  | { kind: "unmatched_run"; message: string }
  | { kind: "no_curve"; message: string }
  | { kind: "curve"; curve: LedgerEquityPoint[]; caption: string };

export function curvePanelState(entry: CurveLoadEntry | undefined): CurvePanelState {
  if (!entry || entry.loading) {
    return { kind: "loading", message: "Loading equity curve…" };
  }
  if (entry.error) {
    return { kind: "error", message: entry.error };
  }
  const data = entry.data;
  if (!data) {
    return { kind: "no_curve", message: "no curve recorded" };
  }
  if (data.status === "unmatched_run") {
    return {
      kind: "unmatched_run",
      message: data.note ?? "no curve recorded",
    };
  }
  if (data.status !== "ok" || !data.equity_curve || data.equity_curve.length === 0) {
    return {
      kind: "no_curve",
      message: data.note ?? "no curve recorded",
    };
  }
  const parts = [
    data.run_id != null ? `Backtest run #${data.run_id}` : null,
    data.symbol && data.timeframe ? `${data.symbol} ${data.timeframe}` : data.symbol ?? null,
    data.engine_version ?? null,
  ].filter(Boolean);
  return {
    kind: "curve",
    curve: data.equity_curve,
    caption: parts.join(" · "),
  };
}
