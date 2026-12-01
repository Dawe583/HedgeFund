import { api } from "./client.ts";

/* The research ledger's in-app surface — sweep verdicts with power labels
   and venues. Separate module from trading.ts because the data plane is
   separate: these rows live in research.db (the program's diary), not the
   app database the desk writes. Hand-written types, same discipline as the
   generated ones: the backend payload is canonical, there is no mapping
   layer, and a null means what the backend says it means. */

/** One measured cell: verdict plus what the verdict stands on — sharpe with
    its bootstrap interval, trades against the minimum when the row recorded
    that threshold, the power resolution label (resolvable | untestable) and
    the tape venue since the schema landed. Rows predating a column carry it
    as null: written before the measurement was persisted is honestly unknown,
    never a zero and never a guessed default. */
export interface LedgerVerdictRow {
  id: number;
  ts: string;
  family: string;
  candidate: string;
  symbol: string;
  timeframe: string;
  params_json: string;
  phase: string;
  verdict: string;
  recorded_verdict?: string | null;
  trades_n: number;
  min_trades: number | null;
  sharpe: number | null;
  sharpe_ci_lo: number | null;
  sharpe_ci_hi: number | null;
  permutation_p: number | null;
  power_label: string | null;
  min_detectable_sharpe: number | null;
  venue: string | null;
  seed: number;
  elapsed_s: number | null;
  run_id?: number | null;
}

export interface LedgerVerdictsResponse {
  rows: LedgerVerdictRow[];
  note?: string;
}

/** The by-family/phase/verdict counts — the same shape the public evidence
    room renders, so the app and the page can never disagree. */
export interface LedgerSummaryRow {
  family: string;
  phase: string;
  verdict: string;
  n: number;
}

export interface LedgerSummaryResponse {
  rows: LedgerSummaryRow[];
  note?: string;
}

export interface LedgerBudgetRow {
  family: string;
  declared: number | null;
  spent: number;
}

export interface LedgerBudgetsResponse {
  rows: LedgerBudgetRow[];
  note?: string;
}

export type LedgerCurveStatus = "ok" | "no_curve" | "unmatched_run";

export interface LedgerEquityPoint {
  t: string;
  equity: number;
}

export interface LedgerCurveResponse {
  row_id: number;
  run_id: number | null;
  status: LedgerCurveStatus;
  equity_curve: LedgerEquityPoint[] | null;
  note?: string | null;
  bot?: string | null;
  symbol?: string | null;
  timeframe?: string | null;
  engine_version?: string | null;
}

export async function getLedgerVerdicts(family?: string, limit = 100): Promise<LedgerVerdictsResponse> {
  const q = new URLSearchParams();
  if (family) q.set("family", family);
  q.set("limit", String(limit));
  return (await api.get<LedgerVerdictsResponse>(`/api/ledger/verdicts?${q.toString()}`)).data;
}

export async function getLedgerSummary(): Promise<LedgerSummaryResponse> {
  return (await api.get<LedgerSummaryResponse>("/api/ledger/summary")).data;
}

export async function getLedgerBudgets(): Promise<LedgerBudgetsResponse> {
  return (await api.get<LedgerBudgetsResponse>("/api/ledger/budgets")).data;
}

export async function getLedgerRowCurve(rowId: number): Promise<LedgerCurveResponse> {
  return (await api.get<LedgerCurveResponse>(`/api/ledger/verdicts/${rowId}/curve`)).data;
}
