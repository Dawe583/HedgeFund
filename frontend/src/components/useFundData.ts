import { useCallback, useEffect, useState } from "react";
import { getFundOverview, type OverviewFund } from "../api/overview";
import { getAllocation, getNetWorthSeries, type DashboardAllocation, type NetWorthPoint } from "../api/dashboard";
import { getCashFlowSummary, type CashFlowSummary } from "../api/cashflow";
import { getInstitutions, type Institution } from "../api/institutions";
import { getBacktestRuns, getTradingPositions, getTradingRails, getTradingRegistry, getTradingRiskPolicy, getTradingStatus,
  type BacktestRun, type TradingPosition, type TradingRailsStatus, type TradingRegistryVersion, type TradingRiskPolicy, type TradingStatus, type TradingVenue } from "../api/trading";

interface FundPayloads {
  overview: OverviewFund; allocation: DashboardAllocation; history: NetWorthPoint[]; cashflow: CashFlowSummary;
  accounts: Institution[]; status: TradingStatus; positions: TradingPosition[]; rails: TradingRailsStatus;
  registry: TradingRegistryVersion[]; runs: BacktestRun[]; policy: TradingRiskPolicy;
}
export type FundData = { [K in keyof FundPayloads]?: FundPayloads[K] };
export type FundSource = keyof FundPayloads;

/** Each independent source settles on its own: a slow market conversion
 * must not hide an answered risk rail. No financial payload is persisted. */
export function useFundData(venue: TradingVenue) {
  const [data, setData] = useState<FundData>({});
  const [errors, setErrors] = useState<FundSource[]>([]);
  const [pending, setPending] = useState<FundSource[]>([]);
  const [updated, setUpdated] = useState<string | null>(null);
  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => setRevision(n => n + 1), []);

  useEffect(() => {
    let active = true;
    // Some venue endpoints answer [] when their database is absent. Only a
    // successful health read can distinguish that from a genuinely flat book.
    const venueStatus = getTradingStatus(venue).then(status => {
      if (!status.db_ok) throw new Error("Venue database is unavailable");
      return status;
    });
    const venueSource = <T,>(read: () => Promise<T>) => async () => {
      await venueStatus;
      return read();
    };
    const loaders: { [K in FundSource]: () => Promise<FundPayloads[K]> } = {
      overview: getFundOverview, allocation: getAllocation, history: getNetWorthSeries, cashflow: getCashFlowSummary,
      accounts: getInstitutions, status: () => venueStatus, positions: venueSource(() => getTradingPositions(venue)),
      rails: venueSource(() => getTradingRails(venue)), registry: venueSource(() => getTradingRegistry(venue)), runs: getBacktestRuns, policy: getTradingRiskPolicy,
    };
    setData({});
    setErrors([]);
    setUpdated(null);
    const sources = Object.keys(loaders) as FundSource[];
    setPending(sources);
    for (const key of sources) {
      let timer: ReturnType<typeof setTimeout>;
      const timeout = new Promise<never>((_, reject) => { timer = setTimeout(() => reject(new Error("Source timed out")), 20000); });
      void Promise.race([loaders[key](), timeout]).then(value => {
        if (active) setData(prev => ({ ...prev, [key]: value }));
      }).catch(() => {
        if (active) setErrors(prev => [...prev, key]);
      }).finally(() => {
        clearTimeout(timer);
        if (active) {
          setPending(prev => prev.filter(source => source !== key));
          setUpdated(new Date().toISOString());
        }
      });
    }
    return () => { active = false; };
  }, [venue, revision]);

  useEffect(() => {
    const reconnect = () => refresh();
    window.addEventListener("online", reconnect);
    const interval = setInterval(() => { if (document.visibilityState === "visible" && navigator.onLine) refresh(); }, 60000);
    return () => { window.removeEventListener("online", reconnect); clearInterval(interval); };
  }, [refresh]);

  return { data, errors, pending, updated, refresh };
}
