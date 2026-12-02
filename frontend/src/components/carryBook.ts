import type { TradingCarryBook } from "../api/trading";

type CarryCapital = NonNullable<TradingCarryBook["capital"]>;
import type { BadgeTone } from "./tradingStatus";

export function carryBookBadge(book: TradingCarryBook): { label: string; tone: BadgeTone; title: string } {
  switch (book.state) {
    case "absent":
      return { label: "No book", tone: "muted", title: `No carry paper book at ${book.path}` };
    case "invalid":
      return { label: "Unreadable", tone: "down", title: book.note ?? "Not an initialized carry paper book" };
    case "flat":
      return { label: "Flat", tone: "muted", title: "Book initialized, no pair opened yet" };
    case "open":
      return {
        label: "Pair open",
        tone: "up",
        title: book.next_settlement_due ? `Next scheduled funding (UTC): ${book.next_settlement_due}` : "Pair open",
      };
    case "closed":
      return { label: "Round trip closed", tone: "muted", title: "Both legs closed; realized cash is final" };
  }
}

/** Signed display of an exact decimal string, without float rounding of the
    digits it has; trailing zeros past `digits` are trimmed, never rounded up. */
export function fmtCash(value: string, digits = 4): string {
  const negative = value.trim().startsWith("-");
  const unsigned = value.trim().replace(/^[-+]/, "");
  const [whole, frac = ""] = unsigned.split(".");
  const cut = frac.slice(0, digits).replace(/0+$/, "");
  const truncated = frac.length > digits && /[1-9]/.test(frac.slice(digits));
  const body = cut ? `${whole}.${cut}` : whole;
  const zero = !/[1-9]/.test(body);
  const sign = zero && !truncated ? "" : negative ? "−" : "+";
  return `${sign}${body}${truncated ? "…" : ""}`;
}

export function cashTone(value: string): "text-up" | "text-down" | "text-ink-soft" {
  if (!/[1-9]/.test(value)) return "text-ink-soft";
  return value.trim().startsWith("-") ? "text-down" : "text-up";
}

/** A decimal ratio string as a signed percentage for display; the exact
    string belongs in the element's title. */
export function fmtRatioPct(value: string, digits = 3): string {
  const n = Number(value);
  if (!Number.isFinite(n)) return "—";
  const pct = (n * 100).toFixed(digits);
  if (!/[1-9]/.test(pct)) return `0.${"0".repeat(digits)}%`;
  return `${n > 0 ? "+" : "−"}${pct.replace(/^-/, "")}%`;
}

/** What the capital numbers are measured against, stated plainly. */
export function capitalBasis(capital: CarryCapital): string {
  const profile = capital.declared
    ? capital.risk_profile
      ? `${capital.perp_leverage}x perp under ${capital.risk_profile}`
      : `${capital.perp_leverage}x perp, no risk profile`
    : "Legacy book: read as 1x perp, no risk profile, no hurdle";
  switch (capital.valuation) {
    case null:
    case undefined:
      return `${profile} · no capital committed yet`;
    case "realized_only":
      return `${profile} · not marked yet — realized cash only`;
    case "mark":
      return `${profile} · marked at exit-side quotes (spot bid, perp ask) ${capital.valued_at}`;
    case "exit":
      return `${profile} · valued at the exit legs ${capital.valued_at}`;
  }
}
