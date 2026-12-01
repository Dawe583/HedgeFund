import { useEffect, useState } from "react";
import { getPortfolioReplay, type TradingPortfolioReplay } from "../api/trading";
import type { Schemas } from "../api/types";
import { cardClass, statLabelClass } from "./ui";

const percent = (x: number) => `${(x * 100).toFixed(2)}%`;
const points = (x: number) => `${x > 0 ? "+" : ""}${(x * 100).toFixed(2)} pp`;
const cash = (x: number) => new Intl.NumberFormat("en-US", {
  style: "currency", currency: "USD",
}).format(x);
const labels = { balanced: "Balanced", crypto_tilted: "Crypto tilt", cash: "Cash" } as const;

function Metrics({ data }: { data: Schemas["TradingPortfolioMetrics"] }) {
  return (
    <dl className="space-y-0.5">
      <div className="text-ink"><dt className="sr-only">Net return</dt><dd>{percent(data.net_return)} net</dd></div>
      <div><dt className="sr-only">Max drawdown</dt><dd>{percent(data.max_drawdown)} drawdown</dd></div>
      <div><dt className="sr-only">Peak gross</dt><dd>{data.peak_gross.toFixed(2)}× gross</dd></div>
      <div><dt className="sr-only">Average crypto exposure</dt><dd>{percent(data.avg_crypto_exposure)} crypto</dd></div>
      <div><dt className="sr-only">Turnover</dt><dd>{data.turnover.toFixed(2)}× turnover</dd></div>
      <div><dt className="sr-only">Fees and slippage</dt><dd>{cash(data.fees_slippage)} costs</dd></div>
      <div><dt className="sr-only">Signed funding</dt><dd>{cash(data.funding)} funding</dd></div>
    </dl>
  );
}

export function PortfolioReplayCard({ data, failed = false }: {
  data: TradingPortfolioReplay | null; failed?: boolean;
}) {
  const report = data?.state === "available" ? data.report : null;
  return (
    <article className={cardClass + " mb-4 space-y-3 p-4 sm:p-5"} aria-labelledby="portfolio-replay-title">
      <div>
        <p className={statLabelClass}>Research · Read only</p>
        <h4 id="portfolio-replay-title" className="font-display text-2xl leading-tight text-ink">Low-leverage portfolio replay</h4>
      </div>
      {report?.evidence === "pending" ? (
        <>
          <p className="text-sm text-ink-soft">Prospective holdout pending — no results published.</p>
          <p className="text-xs text-ink-soft">
            {report.window_start} to {report.window_end} (exclusive, UTC) · {report.weeks} weeks.
            The frozen test compares crypto-tilted trend with same-weight passive under stress,
            with a marked drawdown limit below {percent(report.stress_drawdown_limit)}.
          </p>
        </>
      ) : report ? (
        <>
          {report.evidence === "completed" ? (
            <div className="space-y-1 text-sm text-ink-soft">
              <p>
                Prospective holdout completed — {report.comparison.meets_research_hurdle
                  ? "met the research hurdle; independent replication is still needed."
                  : "did not meet the research hurdle."}{" "}
                No strategy promotion.
              </p>
              <p>
                Stressed trend excess vs same-weight passive: {points(report.comparison.stress_excess_return)}.
                {" "}95% lower bounds (2- and 4-week blocks): {points(report.comparison.stress_lower_bound_2w)}
                {" "}and {points(report.comparison.stress_lower_bound_4w)}.
              </p>
              <p>
                Stressed passive crypto tilt vs balanced passive: {points(report.comparison.stress_passive_tilt_effect)}.
                {" "}Marked stress drawdown limit: below {percent(report.stress_drawdown_limit)}.
              </p>
            </div>
          ) : (
            <p className="text-sm text-ink-soft">
              {report.source === "synthetic" ? "Synthetic fixture — not market data." : "Cached market inputs — not verified as a fresh holdout."}{" "}
              Insufficient evidence for strategy promotion.
            </p>
          )}
          <p className="text-xs text-ink-soft">
            {report.window_start} to {report.window_end} (exclusive) · BTC and SP500 perpetuals · {report.gross_ceiling}× gross ceiling
          </p>
          <table className="w-full table-fixed text-left text-xs text-ink-soft tnum">
            <caption className="sr-only">Portfolio results by cost scenario</caption>
            <thead className="border-y border-hair text-ink">
              <tr><th scope="col" className="py-2 pr-1">Portfolio</th><th scope="col" className="pr-1">Base costs</th><th scope="col">Stress costs</th></tr>
            </thead>
            <tbody className="divide-y divide-hair">
              {report.cases.map((row) => (
                <tr key={`${row.profile}-${row.rule}`} className="align-top">
                  <th scope="row" className="py-2 pr-1 font-normal">
                    <span className="block font-medium text-ink">{labels[row.profile]}</span>
                    {row.rule === "cash" ? "No yield assumed" : (
                      <><span className="block">{row.rule === "trend" ? "Trend" : "Passive"}</span>{percent(row.crypto_target)} BTC target</>
                    )}
                  </th>
                  <td className="py-2 pr-1"><Metrics data={row.base} /></td>
                  <td className="py-2"><Metrics data={row.stress} /></td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="text-xs text-ink-soft">
            Drawdown uses modeled marks. Intrabar funding uses the 4h open as a proxy; fills are not venue-verified.
          </p>
        </>
      ) : (
        <p className="text-sm text-ink-soft">
          {failed || data?.state === "invalid" || data?.state === "available"
            ? "The replay report could not be read."
            : data?.state === "absent" ? "No portfolio replay report is configured." : "Loading portfolio replay…"}
        </p>
      )}
    </article>
  );
}

export default function PortfolioReplay() {
  const [data, setData] = useState<TradingPortfolioReplay | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let active = true;
    getPortfolioReplay().then((result) => {
      if (active) setData(result);
    }).catch(() => {
      if (active) setFailed(true);
    });
    return () => { active = false; };
  }, []);
  return <PortfolioReplayCard data={data} failed={failed} />;
}
