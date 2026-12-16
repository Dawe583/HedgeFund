import type { TerminalFundamentals } from "../api/terminal";

export interface FundamentalTarget {
  symbol: string;
  exchange: string | null;
  terminalInstrumentId?: string | null;
}

export interface FundamentalDisplayRow {
  metric: string;
  value: number | null;
  unit: string | null;
  period: string | null;
  asOfTime: string | null;
  firstKnownTime: string | null;
  provider: string | null;
  revision: string | null;
  missing: boolean;
}

export function targetFromScreenerRow(row: {
  symbol: string;
  exchange?: string | null;
  terminalInstrumentId?: string | null;
}): FundamentalTarget {
  return {
    symbol: row.symbol,
    exchange: row.exchange ?? null,
    terminalInstrumentId: row.terminalInstrumentId ?? null,
  };
}

export function fundamentalDisplayRows(data: TerminalFundamentals): FundamentalDisplayRow[] {
  const facts = new Map(data.facts.map((fact) => [fact.metric, fact]));
  return data.requested_metrics.map((metric) => {
    const fact = facts.get(metric);
    if (!fact) {
      return {
        metric,
        value: null,
        unit: null,
        period: null,
        asOfTime: null,
        firstKnownTime: null,
        provider: null,
        revision: null,
        missing: true,
      };
    }
    return {
      metric,
      value: fact.value,
      unit: fact.unit,
      period: fact.fiscal_period ?? fact.period_type,
      asOfTime: fact.as_of_time,
      firstKnownTime: fact.provenance.first_known_time,
      provider: fact.provenance.provider,
      revision: fact.provenance.revision,
      missing: false,
    };
  });
}
