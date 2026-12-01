const ACRONYMS = new Set(["etf", "etc", "etn", "reit", "esg", "us", "eu", "uk"]);

/** A backend code as the page names it: "fund_etf" -> "Fund ETF", "real_estate" -> "Real Estate". */
export function prettyLabel(code: string): string {
  return code
    .split(/[_\s]+/)
    .filter(Boolean)
    .map((w) => (ACRONYMS.has(w.toLowerCase()) ? w.toUpperCase() : w[0].toUpperCase() + w.slice(1)))
    .join(" ");
}
