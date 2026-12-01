import { Fragment, useEffect, useState } from "react";
import {
  getLedgerBudgets,
  getLedgerRowCurve,
  getLedgerSummary,
  getLedgerVerdicts,
  type LedgerBudgetRow,
  type LedgerSummaryRow,
  type LedgerVerdictRow,
} from "../api/tradingLedger";
import { EmptyState } from "./Emblem";
import { cardClass } from "./ui";
import { apiError } from "./apiError";
import { fmtCi, fmtP } from "./tradingStatus";
import { EquityChart } from "../viz/EquityChart";
import { fromApiCurve } from "../viz/equityData";
import {
  budgetPresentation,
  curveCellState,
  curvePanelState,
  powerPill,
  verdictPill,
  type CurveLoadEntry,
} from "./ledgerBrowserState";

/* LEDGER BROWSER — the research ledger in-app: every measured cell with its
   verdict, power label, tape venue, phase-A family budgets, and verified
   equity curve drill-down.

   Reading discipline (doctrine, in the UI because it is the point):
   `validated` is rare and green on purpose, `rejected` is the gate working,
   `void` is a superseded historical verdict rendered muted and struck-through,
   and `untestable` — since the power wiring — is the instrument admitting
   the cell was blind, rendered muted because blindness is neither success
   nor failure. Rows without a verified `run_id` say 'no curve recorded' and
   never link or infer a curve from summary stats. */

function SummaryStrip({ rows }: { rows: LedgerSummaryRow[] }) {
  const byFamily = new Map<string, Map<string, number>>();
  for (const r of rows) {
    if (!byFamily.has(r.family)) byFamily.set(r.family, new Map());
    const m = byFamily.get(r.family)!;
    m.set(r.verdict, (m.get(r.verdict) ?? 0) + r.n);
  }
  const families = [...byFamily.keys()].sort();
  if (families.length === 0) return null;
  return (
    <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink-soft">
      {families.map((fam) => {
        const m = byFamily.get(fam)!;
        const parts = [...m.entries()]
          .sort()
          .map(([v, n]) => `${n} ${v}`)
          .join(" · ");
        return (
          <span key={fam}>
            <span className="font-medium text-ink">{fam}</span> {parts}
          </span>
        );
      })}
    </div>
  );
}

function BudgetStrip({ rows }: { rows: LedgerBudgetRow[] }) {
  const active = rows.filter((r) => r.spent > 0 || r.declared !== null);
  if (active.length === 0) return null;
  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-ink-soft">
      <span className="font-medium text-ink">Phase-A budgets:</span>
      {active.map((row) => {
        const b = budgetPresentation(row);
        return (
          <span key={b.family} className="tabular-nums">
            <span className="text-ink">{b.family}</span>{" "}
            <span className={b.overBudget ? "font-medium text-down" : "text-ink-soft"}>
              {b.text}
            </span>
          </span>
        );
      })}
    </div>
  );
}

export default function LedgerBrowser() {
  const [rows, setRows] = useState<LedgerVerdictRow[] | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [summary, setSummary] = useState<LedgerSummaryRow[]>([]);
  const [budgets, setBudgets] = useState<LedgerBudgetRow[]>([]);
  const [family, setFamily] = useState<string | null>(null);
  const [expandedRowId, setExpandedRowId] = useState<number | null>(null);
  const [curves, setCurves] = useState<Record<number, CurveLoadEntry>>({});

  useEffect(() => {
    let alive = true;
    getLedgerVerdicts(family ?? undefined)
      .then((r) => {
        if (!alive) return;
        setRows(r.rows);
        setNote(r.note ?? null);
      })
      .catch((e) => alive && setError(apiError(e, "The research ledger could not be loaded.")));
    getLedgerSummary()
      .then((s) => alive && setSummary(s.rows))
      .catch(() => {
        /* the strip is supplementary; its failure renders as no strip */
      });
    getLedgerBudgets()
      .then((b) => alive && setBudgets(b.rows))
      .catch(() => {
        /* budgets are supplementary; failure renders as no strip */
      });
    return () => {
      alive = false;
    };
  }, [family]);

  function toggleCurve(row: LedgerVerdictRow) {
    if (row.run_id == null) return;
    if (expandedRowId === row.id) {
      setExpandedRowId(null);
      return;
    }
    setExpandedRowId(row.id);
    if (curves[row.id]?.data || curves[row.id]?.loading) return;
    setCurves((prev) => ({ ...prev, [row.id]: { loading: true } }));
    getLedgerRowCurve(row.id)
      .then((data) => {
        setCurves((prev) => ({ ...prev, [row.id]: { loading: false, data } }));
      })
      .catch((e) => {
        setCurves((prev) => ({
          ...prev,
          [row.id]: {
            loading: false,
            error: apiError(e, "Equity curve could not be loaded."),
          },
        }));
      });
  }

  if (error) {
    return <p className="text-sm text-down">{error}</p>;
  }
  if (rows === null) {
    return <p className="text-sm text-ink-soft">Reading the ledger…</p>;
  }
  if (rows.length === 0) {
    return (
      <div className="space-y-3">
        <BudgetStrip rows={budgets} />
        <EmptyState title="Nothing measured yet">
          {note ?? "The ledger is empty — the program's diary starts with the first sweep row."}
        </EmptyState>
      </div>
    );
  }

  const families = [...new Set(summary.map((s) => s.family))].sort();

  return (
    <div className="space-y-3">
      <SummaryStrip rows={summary} />
      <BudgetStrip rows={budgets} />
      {families.length > 1 && (
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <button
            className={family === null ? "font-medium text-ink underline" : "text-ink-soft hover:text-ink"}
            onClick={() => setFamily(null)}
          >
            all families
          </button>
          {families.map((fam) => (
            <button
              key={fam}
              className={family === fam ? "font-medium text-ink underline" : "text-ink-soft hover:text-ink"}
              onClick={() => setFamily(fam)}
            >
              {fam}
            </button>
          ))}
        </div>
      )}
      <div className={`${cardClass} overflow-x-auto`}>
        <table className="w-full text-xs">
          <thead>
            <tr className="border-b border-rule text-left text-ink-soft">
              <th className="px-3 py-1.5 font-medium">When</th>
              <th className="px-3 py-1.5 font-medium">Cell</th>
              <th className="px-3 py-1.5 font-medium">Phase</th>
              <th className="px-3 py-1.5 text-right font-medium">Trades</th>
              <th className="px-3 py-1.5 text-right font-medium">Sharpe</th>
              <th className="px-3 py-1.5 text-right font-medium">CI</th>
              <th className="px-3 py-1.5 text-right font-medium">p</th>
              <th className="px-3 py-1.5 font-medium">Venue</th>
              <th className="px-3 py-1.5 font-medium">Power</th>
              <th className="px-3 py-1.5 text-left font-medium">Verdict</th>
              <th className="px-3 py-1.5 text-right font-medium">Curve</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const pill = verdictPill(r.verdict, r.recorded_verdict);
              const power = powerPill(r);
              const isExpanded = expandedRowId === r.id;
              const cell = curveCellState(r, isExpanded);
              const panel = isExpanded ? curvePanelState(curves[r.id]) : null;
              return (
                <Fragment key={r.id}>
                  <tr className="border-b border-hair last:border-0">
                    <td className="px-3 py-1.5 whitespace-nowrap text-ink-soft">{r.ts.slice(0, 16)}</td>
                    <td className="px-3 py-1.5">
                      <span className="font-medium text-ink">{r.candidate}</span>{" "}
                      <span className="text-ink-soft">
                        {r.symbol} {r.timeframe}
                      </span>
                    </td>
                    <td className="px-3 py-1.5 text-ink-soft">{r.phase}</td>
                    <td
                      className="px-3 py-1.5 text-right tabular-nums"
                      title={r.min_trades === null ? "minimum not recorded for this row" : `minimum ${r.min_trades} trades`}
                    >
                      {r.trades_n}
                      <span className="text-ink-soft">/{r.min_trades ?? "—"}</span>
                    </td>
                    <td className="px-3 py-1.5 text-right tabular-nums">
                      {r.sharpe === null ? "—" : r.sharpe.toFixed(2)}
                    </td>
                    <td className="px-3 py-1.5 text-right tabular-nums text-ink-soft">{fmtCi(r.sharpe_ci_lo, r.sharpe_ci_hi)}</td>
                    <td className="px-3 py-1.5 text-right tabular-nums text-ink-soft">{fmtP(r.permutation_p)}</td>
                    <td className="px-3 py-1.5 text-ink-soft">{r.venue ?? "unknown"}</td>
                    <td className="px-3 py-1.5 text-ink-soft">{power ?? "—"}</td>
                    <td
                      className="px-3 py-1.5 whitespace-nowrap"
                      title={pill.note ?? undefined}
                    >
                      <span className={pill.cls}>{pill.text}</span>
                      {pill.note && (
                        <span className="ml-1 text-[11px] text-ink-soft">({pill.note})</span>
                      )}
                    </td>
                    <td className="px-3 py-1.5 text-right whitespace-nowrap">
                      {cell.kind === "linked" ? (
                        <button
                          type="button"
                          onClick={() => toggleCurve(r)}
                          className="text-ink underline decoration-rule underline-offset-2 hover:decoration-ink"
                        >
                          {cell.label}
                        </button>
                      ) : (
                        <span className="text-ink-soft">{cell.label}</span>
                      )}
                    </td>
                  </tr>
                  {panel && (
                    <tr className="border-b border-hair bg-ground/60 last:border-0">
                      <td colSpan={11} className="px-4 py-3">
                        {panel.kind === "loading" && (
                          <p className="text-xs text-ink-soft">{panel.message}</p>
                        )}
                        {panel.kind === "error" && (
                          <p className="text-xs text-down">{panel.message}</p>
                        )}
                        {(panel.kind === "no_curve" || panel.kind === "unmatched_run") && (
                          <p className="text-xs text-ink-soft">{panel.message}</p>
                        )}
                        {panel.kind === "curve" && (
                          <div className="space-y-1.5">
                            {panel.caption && (
                              <p className="text-[11px] text-ink-soft">{panel.caption}</p>
                            )}
                            <EquityChart
                              data={fromApiCurve(panel.curve)}
                              height={180}
                              emptyText="The recorded curve has fewer than two distinct points — not enough to draw."
                            />
                          </div>
                        )}
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
