import {
  Component,
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { Responsive, WidthProvider, type Layouts } from "react-grid-layout";
import "react-grid-layout/css/styles.css";
import "react-resizable/css/styles.css";
import { getQuotes, searchSymbols, type Quote, type SearchHit } from "../api/market";
import { compareScenes, geocodePlaces, getPlaces, getSceneMarketLink, getScenes, sceneImage, type GeoPlace, type PlaceMatch, type SceneMarketLink, type SceneRecord } from "../api/geospatial";
import { btnClass, inputClass } from "./ui";
import { Body, Panel } from "./desk/Panel";
import {
  pct,
  priceFmt,
  thCls,
  tdCls,
  tone,
  useFetch,
} from "./desk/common";
import MarketChart from "./desk/MarketChart";
import TerminalComparisonPanel from "./TerminalComparisonPanel";
import TerminalFundamentalsPanel from "./TerminalFundamentalsPanel";
import { targetFromScreenerRow, type FundamentalTarget } from "./terminalFundamentalsState";
import {
  CryptoPanel,
  EarningsCalendarPanel,
  EconCalendarPanel,
  HeatmapPanel,
  IndexTape,
  MacroPanel,
  NewsFeed,
  OptionsPanel,
  PaperAllocationPanel,
  QuotePanel,
  RecapPanel,
  ScreenerPanel,
  SectorsStrip,
  SymbolExtras,
} from "./desk/panels";

const ResponsiveGrid = WidthProvider(Responsive);
const LAYOUT_KEY = "aurelio-terminal-layout-v2";
const PREVIOUS_LAYOUT_KEY = "aurelio-terminal-layout-v1";
const WATCHLIST_KEY = "aurelio-terminal-watchlist-v1";
const DEFAULT_WATCHLIST = ["AAPL", "MSFT", "NVDA", "BTC-USD", "ETH-USD"];

function SatellitePanel() {
  const [from, setFrom] = useState("2026-11-01");
  const [to, setTo] = useState("2026-12-15");
  const [beforeDate, setBeforeDate] = useState("2026-11-01");
  const [afterDate, setAfterDate] = useState("2026-12-15");
  const [places, setPlaces] = useState<GeoPlace[]>([]);
  const [placeId, setPlaceId] = useState("place:rotterdam-port");
  const [searchText, setSearchText] = useState("");
  const [searchResults, setSearchResults] = useState<PlaceMatch[] | null>(null);
  const [searchMessage, setSearchMessage] = useState<string | null>(null);
  const [searchedPlace, setSearchedPlace] = useState<PlaceMatch | null>(null);
  const [scenes, setScenes] = useState<SceneRecord[]>([]);
  const [selected, setSelected] = useState<SceneRecord | null>(null);
  const [comparison, setComparison] = useState<{ before: SceneRecord | null; after: SceneRecord | null; warnings: string[] } | null>(null);
  const [marketSymbol, setMarketSymbol] = useState("xyz:SP500");
  const [marketLink, setMarketLink] = useState<SceneMarketLink | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [overlay, setOverlay] = useState("visual");
  const place = places.find((item) => item.place_id === placeId) ?? null;
  const bbox = (searchedPlace?.bbox ?? place?.bbox ?? [4.3, 51.8, 4.6, 52.0]) as [number, number, number, number];
  const placeLabel = searchedPlace?.name ?? place?.name ?? "Selected place";
  const targetKey = searchedPlace ? `search:${searchedPlace.display_name}` : placeId;
  const load = useCallback(() => getScenes(placeId, from, to, searchedPlace?.bbox, searchedPlace?.name).then((result) => { setScenes(result.scenes); setSelected([...result.scenes].sort((a, b) => (a.cloud_fraction ?? 1) - (b.cloud_fraction ?? 1))[0] ?? null); setError(result.unavailable_reason); }).catch(() => setError("Earth Search is unavailable.")), [placeId, searchedPlace, from, to]);
  useEffect(() => { getPlaces().then(setPlaces).catch(() => setError("The AOI registry is unavailable.")); }, []);
  useEffect(() => { setScenes([]); setSelected(null); setComparison(null); setMarketLink(null); setError(null); }, [targetKey]);
  useEffect(() => { void load(); }, [load]);
  const [allowNearest, setAllowNearest] = useState(false);
  const compare = () => compareScenes(placeId, beforeDate, afterDate, searchedPlace?.bbox, searchedPlace?.name, allowNearest).then((result) => { setComparison(result); setError(null); }).catch(() => setError("Comparison is unavailable."));
  const linkMarket = () => {
    if (!selected) return;
    getSceneMarketLink(selected.item_id, marketSymbol, placeId, from, to, searchedPlace?.bbox, searchedPlace?.name).then((result) => { setMarketLink(result); setError(null); }).catch(() => setError("Scene-market linkage is unavailable."));
  };
  const runSearch = () => {
    setSearchMessage(null);
    geocodePlaces(searchText).then((result) => {
      setSearchResults(result.results);
      setSearchMessage(result.unavailable_reason ?? (result.results.length ? null : "No public place matches this search."));
    }).catch(() => { setSearchResults([]); setSearchMessage("Place search is unavailable."); });
  };
  const pickSearchResult = (match: PlaceMatch) => {
    setSearchedPlace(match);
    setSearchResults(null);
    setSearchMessage(null);
  };
  const pickRegistryPlace = (nextId: string) => {
    setSearchedPlace(null);
    setPlaceId(nextId);
  };
  const knownMarketCloses = marketLink?.points.map((point) => point.close).filter((value): value is number => typeof value === "number") ?? [];
  const lowClose = knownMarketCloses.length ? Math.min(...knownMarketCloses) : 0;
  const closeRange = knownMarketCloses.length ? Math.max(...knownMarketCloses) - lowClose : 0;
  const sessionLabel = (bar: { time: string; close: number } | null) => bar ? `${bar.time.slice(0, 10)} · ${bar.close.toLocaleString(undefined, { maximumFractionDigits: 2 })}` : "unknown";
  const dateTimeLabel = (value: string | null | undefined) => value ? `${value.replace("T", " ").slice(0, 16)}Z` : "unknown";
  const completedBarLabel = (bar: { time: string; close: number } | null, status: string | null | undefined) => bar ? `${sessionLabel(bar)} close · completes ${dateTimeLabel(new Date(new Date(bar.time).getTime() + 86_400_000).toISOString())}` : `${status ?? "unknown"}`;
  const unfinishedSessions = marketLink?.points.filter((point) => point.status === "unfinished").map((point) => point.time.slice(0, 10)) ?? [];
  const unknownSessions = marketLink?.points.filter((point) => point.status === "unknown").map((point) => point.time.slice(0, 10)) ?? [];
  const unavailableSessions = marketLink?.points.filter((point) => point.status === "unavailable").map((point) => point.time.slice(0, 10)) ?? [];
  return <Panel title="Satellite evidence" note="Sentinel-2 · Earth Search v1 · Geocoding © OpenStreetMap contributors">
    <div className="flex flex-wrap gap-2 border-b border-hair px-3 py-2 text-xs">
      <label>Place <select aria-label="Satellite place" className={inputClass + " ml-1 py-1 text-xs"} value={searchedPlace ? "" : placeId} onChange={(e) => pickRegistryPlace(e.target.value)}>{searchedPlace && <option value="">{searchedPlace.name}</option>}{places.map((item) => <option key={item.place_id} value={item.place_id}>{item.name}</option>)}</select></label>
      <span className="flex items-center gap-1">
        <input aria-label="Search public places" className={inputClass + " py-1 text-xs"} placeholder="Search a public place…" value={searchText} onChange={(e) => setSearchText(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") runSearch(); }} />
        <button className={btnClass + " px-2 py-1 text-xs"} onClick={runSearch}>Search</button>
      </span>
      <label>From <input className={inputClass + " ml-1 py-1 text-xs"} type="date" value={from} onChange={(e) => setFrom(e.target.value)} /></label>
      <label>To <input className={inputClass + " ml-1 py-1 text-xs"} type="date" value={to} onChange={(e) => setTo(e.target.value)} /></label>
      <button className={btnClass + " px-2 py-1 text-xs"} onClick={load}>Load scenes</button>
      <span className="ml-2 font-medium">Compare</span>
      <input aria-label="Comparison start date" className={inputClass + " py-1 text-xs"} type="date" value={beforeDate} onChange={(e) => setBeforeDate(e.target.value)} />
      <input aria-label="Comparison end date" className={inputClass + " py-1 text-xs"} type="date" value={afterDate} onChange={(e) => setAfterDate(e.target.value)} />
      <button className={btnClass + " px-2 py-1 text-xs"} onClick={compare}>Compare</button>
      <label className="flex items-center gap-1 text-ink-soft" title="When no usable scene exists on an exact date, show the nearest observation instead of leaving the date empty"><input type="checkbox" checked={allowNearest} onChange={(e) => setAllowNearest(e.target.checked)} />Nearest if none exact</label>
      <span className="flex items-center gap-1 border-l border-hair pl-2">
        <label>Market <input aria-label="Scene market instrument" className={inputClass + " ml-1 w-24 py-1 text-xs"} value={marketSymbol} onChange={(e) => { setMarketSymbol(e.target.value); setMarketLink(null); }} /></label>
        <button className={btnClass + " px-2 py-1 text-xs"} disabled={!selected} onClick={linkMarket}>Link scene</button>
      </span>
    </div>
    <div className="grid gap-3 p-3 lg:grid-cols-[1fr_1.5fr]">
      <div className="space-y-2">
        <p className="text-xs text-ink-soft">{placeLabel} · public 10 m COG imagery</p>
        {searchResults && <div className="border border-hair">{searchResults.map((match) => <button key={match.display_name} className="block w-full border-b border-hair px-2 py-1 text-left text-xs hover:bg-tint" onClick={() => pickSearchResult(match)}><span className="font-medium">{match.name}</span><span className="ml-1 text-ink-faint">{match.display_name}</span></button>)}{!searchResults.length && <p className="p-2 text-xs text-ink-faint">No matches.</p>}</div>}
        {searchMessage && <p className="text-xs text-warn">{searchMessage}</p>}
        <label className="block text-xs">Overlay <select className={inputClass + " ml-1 py-1 text-xs"} value={overlay} onChange={(e) => setOverlay(e.target.value)}><option value="visual">True color</option><option value="scl">Scene classification</option></select></label>{error && <p className="text-xs text-warn">{error}</p>}<div className="max-h-28 overflow-auto border border-hair">{scenes.map((scene) => <button key={scene.item_id} className={`block w-full border-b border-hair px-2 py-2 text-left text-xs hover:bg-tint ${selected?.item_id === scene.item_id ? "bg-olive-tint" : ""}`} onClick={() => { setSelected(scene); setMarketLink(null); }}><span className="font-medium">{scene.observation_time.slice(0, 10)}</span><span className="ml-2 text-ink-faint">{scene.item_id} · {scene.cloud_fraction == null ? "cloud n/a" : `${Math.round(scene.cloud_fraction * 100)}% cloud`}</span></button>)}{!scenes.length && !error && <p className="p-3 text-xs text-ink-faint">Loading scenes…</p>}</div>
        {comparison?.warnings.map((warning) => <p key={warning} className="text-xs text-warn">{warning}</p>)}
      </div>
      <div>
        {selected ? <><img className="h-44 w-full border border-rule bg-ink object-cover" src={sceneImage(selected.item_id, overlay, bbox)} alt={`Sentinel-2 ${placeLabel} scene from ${selected.observation_time.slice(0, 10)}`} /><div className="mt-2 grid grid-cols-2 gap-x-3 text-[0.68rem] text-ink-soft"><span className="col-span-2">Selected scene <b className="text-ink">{selected.item_id}</b></span><span>Observed <b className="text-ink">{selected.observation_time.replace("T", " ").slice(0, 16)}Z</b></span><span>Resolution <b className="text-ink">{selected.native_resolution_m} m</b></span><span>Published <b className="text-ink">{selected.publication_time?.slice(0, 10) ?? "unknown"}</b></span><span>Access <b className="text-ink">{selected.access_tier}</b></span></div>{selected.unavailable_reasons.length > 0 && <div className="mt-1 text-[0.68rem] text-warn">{selected.unavailable_reasons.join(" ")}</div>}</> : <p className="p-3 text-xs text-ink-faint">Select a dated scene to view imagery.</p>}
        {marketLink && <section className="mt-3 border border-rule bg-tint p-2" data-testid="scene-market-link">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h3 className="text-xs font-medium">{marketLink.instrument.canonical_symbol} sourced market history for {marketLink.scene.item_id}</h3>
            <span className="text-[0.65rem] text-ink-faint">{marketLink.coverage_status} coverage · {marketLink.unknown_times.length} not completed/known</span>
          </div>
          <div className="mt-2 flex h-16 items-end gap-1 border-b border-hair pb-1" aria-label="Market closes around the selected scene observation date">
            {marketLink.points.map((point) => {
              const height = point.close == null ? 4 : 12 + (closeRange ? ((point.close - lowClose) / closeRange) * 44 : 22);
              const isObservationDay = point.time.slice(0, 10) === marketLink.scene.observation_time.slice(0, 10);
              return <div key={point.time} title={`${point.time.slice(0, 10)} · ${point.close == null ? point.status : point.close.toLocaleString()}${isObservationDay ? " · selected observation day" : ""}`} className={`w-full rounded-sm ${point.close == null ? "border border-dashed border-ink-faint" : "bg-olive"} ${isObservationDay ? "border-2 border-warn" : ""}`} style={{ height }} />;
            })}
          </div>
          <div className="mt-1 flex justify-between text-[0.6rem] text-ink-faint"><span>{marketLink.window_start.slice(0, 10)}</span><span className="font-medium text-warn">selected observation {marketLink.scene.observation_time.slice(0, 10)}</span><span>{marketLink.window_end.slice(0, 10)}</span></div>
          <div className="mt-2 grid gap-x-3 gap-y-1 text-[0.65rem] text-ink-soft sm:grid-cols-2">
            <span>Observed <b className="text-ink">{marketLink.scene.observation_time.replace("T", " ").slice(0, 16)}Z</b></span>
            <span>Catalog published <b className="text-ink">{marketLink.scene.publication_time?.replace("T", " ").slice(0, 16) ?? "unknown"}{marketLink.scene.publication_time ? "Z" : ""}</b></span>
            <span>Nearest daily closes at observation <b className="text-ink">{sessionLabel(marketLink.timing.prior_session_bar_observation)} / {sessionLabel(marketLink.timing.next_session_bar_observation)}</b></span>
            <span>Nearest daily closes at publication <b className="text-ink">{sessionLabel(marketLink.timing.prior_session_bar_publication)} / {sessionLabel(marketLink.timing.next_session_bar_publication)}</b></span>
            <span>First completed bar usable after observation <b className="text-ink">{completedBarLabel(marketLink.timing.first_usable_completed_bar_observation, marketLink.timing.observation_first_bar_status)}</b></span>
            <span>First completed bar usable after publication <b className="text-ink">{completedBarLabel(marketLink.timing.first_usable_completed_bar_publication, marketLink.timing.publication_first_bar_status)}</b></span>
            <span>Scene ingested here <b className="text-ink">{dateTimeLabel(marketLink.analysis.scene_ingestion_time)}</b></span>
            <span>Market history ingested <b className="text-ink">{dateTimeLabel(marketLink.analysis.market_ingestion_time)}</b></span>
            <span>Analysis readiness <b className="text-ink">{marketLink.analysis.readiness}</b></span>
            <span>First known here <b className="text-ink">{dateTimeLabel(marketLink.provenance.first_known_time)}</b></span>
            <span>Market source <b className="text-ink">{marketLink.instrument.provider_symbols[0]?.provider ?? marketLink.provenance.provider}</b></span>
            <span className="sm:col-span-2">Readiness basis <b className="text-ink">{marketLink.analysis.readiness_reason}</b></span>
          </div>
          <div className="mt-1 space-y-0.5 text-[0.65rem] text-ink-soft">
            {unfinishedSessions.length > 0 && <p>Unfinished daily sessions, not completed closes: <b>{unfinishedSessions.join(", ")}</b></p>}
            {unknownSessions.length > 0 && <p>Unknown market coverage: <b>{unknownSessions.join(", ")}</b></p>}
            {unavailableSessions.length > 0 && <p>Unavailable outside sourced history: <b>{unavailableSessions.join(", ")}</b></p>}
          </div>
          {marketLink.warnings.map((warning) => <p key={warning} className="mt-1 text-[0.65rem] text-ink-faint">{warning}</p>)}
        </section>}
        {comparison && (comparison.before || comparison.after) && <div className="mt-3 grid grid-cols-2 gap-2">{comparison.before && <figure><img className="h-20 w-full object-cover" src={sceneImage(comparison.before.item_id, "visual", bbox)} alt="Earlier dated scene" /><figcaption className="text-[0.65rem] text-ink-faint">{comparison.before.observation_time.slice(0, 10)}</figcaption></figure>}{comparison.after && <figure><img className="h-20 w-full object-cover" src={sceneImage(comparison.after.item_id, "visual", bbox)} alt="Later dated scene" /><figcaption className="text-[0.65rem] text-ink-faint">{comparison.after.observation_time.slice(0, 10)}</figcaption></figure>}</div>}
      </div>
    </div>
  </Panel>;
}

const DEFAULT_LAYOUT: Layouts = {
  lg: [
    { i: "satellite", x: 0, y: 0, w: 12, h: 11 },
    { i: "index", x: 0, y: 11, w: 12, h: 2 },
    { i: "quote", x: 0, y: 13, w: 3, h: 5 },
    { i: "chart", x: 3, y: 13, w: 6, h: 7 },
    { i: "watchlist", x: 9, y: 13, w: 3, h: 5 },
    { i: "news", x: 9, y: 18, w: 3, h: 6 },
    { i: "compare", x: 0, y: 20, w: 9, h: 16 },
    { i: "screener", x: 0, y: 36, w: 6, h: 7 },
    { i: "heatmap", x: 6, y: 36, w: 6, h: 7 },
    { i: "fundamentals", x: 0, y: 43, w: 12, h: 10 },
    { i: "crypto", x: 0, y: 53, w: 4, h: 5 },
    { i: "macro", x: 4, y: 53, w: 4, h: 5 },
    { i: "options", x: 8, y: 53, w: 4, h: 6 },
    { i: "allocation", x: 0, y: 58, w: 4, h: 5 },
    { i: "econ", x: 0, y: 63, w: 4, h: 5 },
    { i: "earnings", x: 4, y: 58, w: 4, h: 5 },
    { i: "insider", x: 8, y: 58, w: 4, h: 5 },
    { i: "recap", x: 4, y: 63, w: 4, h: 5 },
    { i: "sectors", x: 8, y: 63, w: 4, h: 3 },
  ],
};

function readLayout(): Layouts {
  try {
    const raw = localStorage.getItem(LAYOUT_KEY) ?? localStorage.getItem(PREVIOUS_LAYOUT_KEY);
    const parsed = raw ? (JSON.parse(raw) as Layouts) : null;
    if (parsed?.lg?.length) {
      // A saved layout predating a new panel must not hide it forever: keep
      // the user's positions and append only panels they have never placed.
      for (const bp of Object.keys(DEFAULT_LAYOUT) as (keyof Layouts)[]) {
        const defaults = DEFAULT_LAYOUT[bp] ?? [];
        const existing = parsed[bp] ?? [];
        const placed = new Set(existing.map((item) => item.i));
        parsed[bp] = [...existing, ...defaults.filter((item) => !placed.has(item.i))];
      }
      return parsed;
    }
  } catch {
    /* a broken saved layout is not a page failure */
  }
  return DEFAULT_LAYOUT;
}

function useNarrow() {
  const [narrow, setNarrow] = useState(() =>
    typeof window === "undefined" ? false : window.matchMedia("(max-width: 700px)").matches,
  );
  useEffect(() => {
    const media = window.matchMedia("(max-width: 700px)");
    const onChange = () => setNarrow(media.matches);
    media.addEventListener("change", onChange);
    return () => media.removeEventListener("change", onChange);
  }, []);
  return narrow;
}

class WidgetBoundary extends Component<
  { title: string; children: ReactNode },
  { failed: boolean }
> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  render() {
    if (this.state.failed) {
      return (
        <Panel title={this.props.title}>
          <div className="space-y-2 px-3 py-3 text-sm text-ink-soft">
            <p>This panel could not render.</p>
            <button className={btnClass} onClick={() => this.setState({ failed: false })}>
              Try again
            </button>
          </div>
        </Panel>
      );
    }
    return this.props.children;
  }
}

function LazyWidgetBoundary({ title, children }: { title: string; children: ReactNode }) {
  const hostRef = useRef<HTMLElement | null>(null);
  const [near, setNear] = useState(false);
  useEffect(() => {
    if (near) return;
    const node = hostRef.current;
    if (!node) return;
    if (typeof IntersectionObserver === "undefined") {
      setNear(true);
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          setNear(true);
          observer.disconnect();
        }
      },
      { rootMargin: "500px 0px" },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [near]);

  if (!near) {
    return (
      <section ref={hostRef} className="rounded-sm border border-rule bg-surface">
        <header className="flex items-baseline justify-between gap-3 border-b border-hair px-3 py-2">
          <h2 className="text-[0.65rem] font-medium uppercase tracking-[0.14em] text-olive">{title}</h2>
        </header>
      </section>
    );
  }
  return <WidgetBoundary title={title}>{children}</WidgetBoundary>;
}

function Watchlist({
  symbols,
  onSymbols,
  onPick,
}: {
  symbols: string[];
  onSymbols: (next: string[]) => void;
  onPick: (symbol: string) => void;
}) {
  const [draft, setDraft] = useState("");
  const { data, failed, err } = useFetch(
    () => (symbols.length ? getQuotes(symbols.join(",")) : Promise.resolve([] as Quote[])),
    [symbols.join(",")],
    15_000,
  );
  const add = () => {
    const symbol = draft.trim().toUpperCase();
    if (!symbol || symbols.includes(symbol)) return;
    onSymbols([...symbols, symbol]);
    setDraft("");
  };
  const remove = (symbol: string) => {
    if (symbols.length === 1) return;
    onSymbols(symbols.filter((item) => item !== symbol));
  };
  return (
    <Panel title="Watchlist" note={`${symbols.length} symbols`}>
      <div className="flex gap-2 border-b border-hair px-3 py-2">
        <input
          className={inputClass + " min-w-0 flex-1 py-1 text-xs"}
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") add();
          }}
          placeholder="Add symbol"
          aria-label="Add a symbol to the watchlist"
        />
        <button className={btnClass + " px-2 py-1 text-xs"} onClick={add}>
          Add
        </button>
      </div>
      <Body data={data} failed={failed} err={err}>
        <table className="w-full border-collapse">
          <thead>
            <tr className="border-b border-hair">
              <th className={thCls}>Symbol</th>
              <th className={thCls + " text-right"}>Last</th>
              <th className={thCls + " text-right"}>Change</th>
              <th className={thCls} />
            </tr>
          </thead>
          <tbody>
            {(data ?? []).map((row) => (
              <tr key={row.symbol} className="border-b border-hair last:border-0">
                <td className={tdCls}>
                  <button className="text-left font-medium hover:text-olive" onClick={() => onPick(row.symbol)}>
                    {row.symbol}
                  </button>
                </td>
                <td className={tdCls + " text-right"}>{priceFmt(row.price)}</td>
                <td className={tdCls + " text-right " + tone(row.changePercent)}>{pct(row.changePercent)}</td>
                <td className={tdCls + " text-right"}>
                  <button
                    className="text-ink-faint hover:text-down"
                    aria-label={`Remove ${row.symbol}`}
                    onClick={() => remove(row.symbol)}
                  >
                    ×
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Body>
    </Panel>
  );
}

function CommandPalette({
  open,
  onClose,
  onPick,
}: {
  open: boolean;
  onClose: () => void;
  onPick: (symbol: string) => void;
}) {
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<SearchHit[]>([]);
  const [busy, setBusy] = useState(false);
  const input = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!open) return;
    setQuery("");
    setHits([]);
    const timer = window.setTimeout(() => input.current?.focus(), 0);
    return () => window.clearTimeout(timer);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const term = query.trim();
    if (!term) {
      setHits([]);
      return;
    }
    setBusy(true);
    const id = window.setTimeout(() => {
      searchSymbols(term)
        .then((rows) => setHits(rows.slice(0, 12)))
        .catch(() => setHits([]))
        .finally(() => setBusy(false));
    }, 180);
    return () => window.clearTimeout(id);
  }, [open, query]);

  if (!open) return null;
  const pick = (symbol: string) => {
    onPick(symbol);
    onClose();
  };
  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center bg-ink/30 px-4 pt-[12vh]"
      role="dialog"
      aria-modal="true"
      aria-label="Search symbols"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div className="w-full max-w-xl rounded-sm border border-rule bg-surface shadow-lg">
        <div className="border-b border-hair p-3">
          <input
            ref={input}
            className={inputClass + " w-full"}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Escape") onClose();
              if (event.key === "Enter" && hits[0]) pick(hits[0].symbol);
            }}
            placeholder="Search a symbol or company…"
            aria-label="Search a symbol or company"
          />
        </div>
        <div className="max-h-80 overflow-auto p-2">
          {busy && <p className="px-2 py-3 text-sm text-ink-faint">Searching…</p>}
          {!busy && query.trim() && hits.length === 0 && (
            <p className="px-2 py-3 text-sm text-ink-faint">No matching symbol.</p>
          )}
          {hits.map((hit) => (
            <button
              key={`${hit.symbol}-${hit.exchange ?? ""}`}
              className="flex w-full items-baseline gap-3 rounded-sm px-2 py-2 text-left hover:bg-tint"
              onClick={() => pick(hit.symbol)}
            >
              <span className="font-medium">{hit.symbol}</span>
              <span className="truncate text-sm text-ink-soft">{hit.name ?? ""}</span>
              <span className="ml-auto text-[0.65rem] text-ink-faint">{hit.exchange ?? hit.type ?? ""}</span>
            </button>
          ))}
        </div>
        <div className="border-t border-hair px-3 py-2 text-[0.65rem] text-ink-faint">
          Enter picks the first result · Esc closes
        </div>
      </div>
    </div>
  );
}

export default function TerminalWorkspace() {
  const [symbol, setSymbol] = useState("AAPL");
  const [fundamentalTarget, setFundamentalTarget] = useState<FundamentalTarget | null>(null);
  const [layouts, setLayouts] = useState<Layouts>(readLayout);
  const [palette, setPalette] = useState(false);
  const [symbols, setSymbols] = useState<string[]>(() => {
    try {
      const raw = localStorage.getItem(WATCHLIST_KEY);
      const parsed = raw ? (JSON.parse(raw) as string[]) : null;
      return Array.isArray(parsed) && parsed.length ? parsed : DEFAULT_WATCHLIST;
    } catch {
      return DEFAULT_WATCHLIST;
    }
  });
  const narrow = useNarrow();

  useEffect(() => {
    localStorage.setItem(WATCHLIST_KEY, JSON.stringify(symbols));
  }, [symbols]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        setPalette(true);
      }
      if (event.key === "Escape") setPalette(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const saveLayout = useCallback((_current: unknown, all: Layouts) => {
    setLayouts(all);
    try {
      localStorage.setItem(LAYOUT_KEY, JSON.stringify(all));
    } catch {
      /* private mode: the board still works, it just will not remember */
    }
  }, []);

  const pickScreenerRow = useCallback((row: Parameters<typeof targetFromScreenerRow>[0]) => {
    setSymbol(row.symbol);
    setFundamentalTarget(targetFromScreenerRow(row));
    window.requestAnimationFrame(() => {
      document.getElementById("terminal-widget-fundamentals")?.scrollIntoView({ block: "nearest" });
    });
  }, []);

  const widgets: { id: string; title: string; node: ReactNode }[] = [
    { id: "satellite", title: "Satellite evidence", node: <SatellitePanel /> },
    { id: "index", title: "Index tape", node: <IndexTape /> },
    { id: "quote", title: "Quote", node: <QuotePanel symbol={symbol} /> },
    { id: "chart", title: "Chart", node: <MarketChart symbol={symbol} /> },
    { id: "compare", title: "Compare", node: <TerminalComparisonPanel /> },
    {
      id: "watchlist",
      title: "Watchlist",
      node: <Watchlist symbols={symbols} onSymbols={setSymbols} onPick={setSymbol} />,
    },
    { id: "news", title: "News", node: <NewsFeed symbol={symbol} /> },
    { id: "screener", title: "Screener", node: <ScreenerPanel onOpenFundamentals={pickScreenerRow} /> },
    { id: "fundamentals", title: "Fundamentals", node: <TerminalFundamentalsPanel target={fundamentalTarget} /> },
    { id: "heatmap", title: "Heatmap", node: <HeatmapPanel /> },
    { id: "crypto", title: "Crypto", node: <CryptoPanel onPick={setSymbol} /> },
    { id: "macro", title: "Macro", node: <MacroPanel /> },
    { id: "allocation", title: "Quant allocation", node: <PaperAllocationPanel /> },
    { id: "options", title: "Options", node: <OptionsPanel symbol={symbol} /> },
    { id: "econ", title: "Economic calendar", node: <EconCalendarPanel /> },
    { id: "earnings", title: "Earnings calendar", node: <EarningsCalendarPanel /> },
    { id: "insider", title: "Insider & short volume", node: <SymbolExtras symbol={symbol} /> },
    { id: "recap", title: "Recap", node: <RecapPanel /> },
    { id: "sectors", title: "Sectors", node: <SectorsStrip /> },
  ];

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <p className="text-[0.65rem] font-medium uppercase tracking-[0.14em] text-olive">Terminal</p>
          <h1 className="font-display text-3xl tracking-tight text-ink sm:text-4xl">Board</h1>
          <p className="mt-1 max-w-2xl text-sm text-ink-soft">
            The whole market, arranged the way you read it. Drag a panel by its grip; the layout stays
            in this browser.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button className={btnClass + " px-3 py-1.5 text-xs"} onClick={() => setPalette(true)}>
            Search <kbd className="ml-1 text-[0.65rem] opacity-70">⌘K</kbd>
          </button>
          <button
            className="rounded-sm border border-rule px-3 py-1.5 text-xs text-ink-soft hover:text-ink"
            onClick={() => {
              setLayouts(DEFAULT_LAYOUT);
              localStorage.removeItem(LAYOUT_KEY);
              localStorage.removeItem(PREVIOUS_LAYOUT_KEY);
            }}
          >
            Reset layout
          </button>
          <span className="text-xs text-ink-faint">
            Active: <strong className="font-medium text-ink">{symbol}</strong>
          </span>
        </div>
      </div>

      {narrow ? (
        <div className="space-y-4">
          {widgets.map((widget) => (
            <LazyWidgetBoundary key={widget.id} title={widget.title}>
              {widget.node}
            </LazyWidgetBoundary>
          ))}
        </div>
      ) : (
        <ResponsiveGrid
          className="terminal-grid -mx-2"
          layouts={layouts}
          breakpoints={{ lg: 1200, md: 900, sm: 600, xs: 0 }}
          cols={{ lg: 12, md: 12, sm: 12, xs: 12 }}
          rowHeight={30}
          margin={[8, 8]}
          draggableHandle=".terminal-drag"
          onLayoutChange={saveLayout}
          compactType="vertical"
        >
          {widgets.map((widget) => (
            <div key={widget.id} id={`terminal-widget-${widget.id}`} className="terminal-widget">
              <div className="terminal-drag flex items-center justify-between border-b border-hair bg-tint px-2 py-1 text-[0.6rem] uppercase tracking-[0.12em] text-ink-faint">
                <span className="truncate">{widget.title}</span>
                <span aria-hidden="true">⠿</span>
              </div>
              <LazyWidgetBoundary title={widget.title}>{widget.node}</LazyWidgetBoundary>
            </div>
          ))}
        </ResponsiveGrid>
      )}

      <CommandPalette open={palette} onClose={() => setPalette(false)} onPick={setSymbol} />
    </div>
  );
}
