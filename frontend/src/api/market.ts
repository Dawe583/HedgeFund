import { api } from "./client";

/* The market desk's wire types, matching backend/app/schemas_market.py. They
   are hand-written rather than generated because the desk routes are a
   separate provider layer — everything is optional-able, so consumers guard
   on null, never on a guessed number. */

export interface Quote {
  symbol: string;
  name: string | null;
  price: number | null;
  change: number | null;
  changePercent: number | null;
  open: number | null;
  high: number | null;
  low: number | null;
  previousClose: number | null;
  bid: number | null;
  ask: number | null;
  volume: number | null;
  avgVolume: number | null;
  marketCap: number | null;
  pe: number | null;
  eps: number | null;
  dividendYield: number | null;
  week52High: number | null;
  week52Low: number | null;
  beta: number | null;
  sharesOutstanding: number | null;
  currency: string | null;
  exchange: string | null;
  marketState: string | null;
  time: string | null;
  source: string | null;
}

export interface Candle {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export interface SearchHit {
  symbol: string;
  name: string | null;
  type: string | null;
  exchange: string | null;
  region: string | null;
}

export interface NewsItem {
  title: string;
  link: string;
  publisher: string | null;
  publishedAt: string | null;
  symbol: string | null;
}

export interface EconEvent {
  title: string;
  country: string;
  date: string;
  impact: string | null;
  forecast: string | null;
  previous: string | null;
  actual: string | null;
}

export interface OptionQuote {
  strike: number | null;
  lastPrice: number | null;
  bid: number | null;
  ask: number | null;
  volume: number | null;
  openInterest: number | null;
  impliedVolatility: number | null;
  inTheMoney: boolean | null;
}

export interface OptionsChain {
  expirationDates: (string | number)[];
  selectedDate: string | number | null;
  underlyingPrice: number | null;
  calls: OptionQuote[];
  puts: OptionQuote[];
}

export interface CryptoMarket {
  id: string;
  symbol: string;
  name: string;
  price: number;
  changePercent24H: number | null;
  marketCap: number | null;
  volume24h: number | null;
  rank: number | null;
  sparkline: number[];
}

export interface CryptoGlobal {
  totalMarketCap: number | null;
  totalVolume24h: number | null;
  btcDominance: number | null;
  ethDominance: number | null;
  marketCapChange24h: number | null;
}

export interface OrderBook {
  symbol: string;
  bids: [number, number][];
  asks: [number, number][];
  spread: number | null;
  spreadPercent: number | null;
}

export interface MacroEntry {
  label: string;
  value: number;
  date: string | null;
  unit: string;
}

export interface MacroBoard {
  yields: MacroEntry[];
  vix: number | null;
  indexes: Quote[];
}

export interface ScreenerRow {
  symbol: string;
  name: string | null;
  price: number | null;
  changePercent: number | null;
  marketCap: number | null;
  sector: string | null;
  volume: number | null;
  exchange: string | null;
  terminalInstrumentId?: string | null;
}

export interface HeatmapCell {
  symbol: string;
  name: string | null;
  changePercent: number | null;
  marketCap: number;
  sector: string;
}

export interface Recap {
  summary: string;
  updatedAt: string;
  indexes: Quote[];
  vix: number | null;
  gainers: ScreenerRow[];
  losers: ScreenerRow[];
  sectors: { sector: string; changePercent: number | null }[];
  news: NewsItem[];
}

export interface CalendarEvent {
  symbol: string;
  nextEarningsDate: number | null;
  lastEarningsDate: number | null;
  epsForecast: number | null;
  epsActual: number | null;
}

export interface EarningsHistoryRow {
  date: string;
  epsActual: number | null;
  epsEstimate: number | null;
  surprisePercent: number | null;
}

export interface ShortVolumeDay {
  date: string;
  shortVolume: number;
  shortExemptVolume: number;
  totalVolume: number;
  shortRatio: number;
}

export interface InsiderTx {
  insider: string;
  role: string | null;
  type: string;
  shares: number;
  price: number | null;
  value: number | null;
  date: string;
  ownership: string | null;
}

export interface ScreenerQuery {
  sector?: string;
  marketCapMin?: number;
  changeMin?: number;
  changeMax?: number;
  volumeMin?: number;
  sort?: string;
  dir?: "asc" | "desc";
  limit?: number;
}

export async function getQuotes(symbols: string): Promise<Quote[]> {
  return (await api.get("/api/market/quotes", { params: { symbols } })).data;
}

export async function getHistory(symbol: string, range: string, paperPerp = false): Promise<Candle[]> {
  if (symbol.includes("/")) {
    return (await api.get("/api/market/history", { params: { symbol, range } })).data;
  }
  return (await api.get(`/api/market/history/${encodeURIComponent(symbol)}`, {
    params: paperPerp ? { range, paper_perp: true } : { range },
  })).data;
}

export async function searchSymbols(q: string): Promise<SearchHit[]> {
  return (await api.get("/api/market/search", { params: { q } })).data;
}

export async function getNews(symbol?: string): Promise<NewsItem[]> {
  return (await api.get("/api/market/news", { params: symbol ? { symbol } : {} })).data;
}

export async function getEconCalendar(): Promise<EconEvent[]> {
  return (await api.get("/api/market/econ-calendar")).data;
}

export async function getOptions(symbol: string, expiration?: string): Promise<OptionsChain> {
  return (await api.get(`/api/market/options/${encodeURIComponent(symbol)}`, {
    params: expiration ? (/^\d+$/.test(expiration) ? { date: expiration } : { expiry: expiration }) : {},
  })).data;
}

export async function getCrypto(): Promise<CryptoMarket[]> {
  return (await api.get("/api/market/crypto")).data;
}

export async function getCryptoGlobal(): Promise<CryptoGlobal> {
  return (await api.get("/api/market/crypto/global")).data;
}

export async function getOrderBook(symbol: string): Promise<OrderBook> {
  return (await api.get(`/api/market/crypto/orderbook/${encodeURIComponent(symbol)}`)).data;
}

export async function getMacro(region: "us" | "eu"): Promise<MacroBoard> {
  return (await api.get("/api/market/macro", { params: { region } })).data;
}

export async function getScreener(query: ScreenerQuery = {}): Promise<ScreenerRow[]> {
  return (await api.get("/api/market/screener", { params: query })).data;
}

export async function getHeatmap(): Promise<HeatmapCell[]> {
  return (await api.get("/api/market/heatmap")).data;
}

export async function getSectors(): Promise<{ sector: string; changePercent: number | null }[]> {
  return (await api.get("/api/market/sectors")).data;
}

export async function getRecap(): Promise<Recap> {
  return (await api.get("/api/market/recap")).data;
}

export interface AllocationTarget {
  symbol: string;
  score: number;
  momentum20: number;
  momentum60: number;
  volatility: number;
  funding: number | null;
  price: number | null;
  side: "long" | "short";
  weight: number;
}

export interface PaperAllocation {
  as_of: string | null;
  paper_only: boolean;
  execution: string;
  targets: AllocationTarget[];
  cash_weight: number;
  method: string;
}

export async function getAllocation(): Promise<PaperAllocation> {
  return (await api.get("/api/market/allocation")).data;
}

export async function getEarningsCalendar(days = 14): Promise<CalendarEvent[]> {
  return (await api.get("/api/market/calendar", { params: { days } })).data;
}

export async function getEarningsHistory(symbol: string): Promise<EarningsHistoryRow[]> {
  return (await api.get(`/api/market/earnings-history/${encodeURIComponent(symbol)}`)).data;
}

export async function getShortVolume(symbol: string): Promise<ShortVolumeDay[]> {
  return (await api.get(`/api/market/short-volume/${encodeURIComponent(symbol)}`)).data;
}

export async function getInsider(symbol: string): Promise<InsiderTx[]> {
  return (await api.get(`/api/market/insider/${encodeURIComponent(symbol)}`)).data;
}

// ---------------------------------------------------------------------------
// Hyperliquid real-time stream (SSE)
// ---------------------------------------------------------------------------

export interface StreamQuote {
  coin: string;
  price: number | null;
  previousDay: number | null;
  changePercent: number | null;
  volume24h: number | null;
  openInterest: number | null;
  funding: number | null;
  time: string;
}

export interface StreamBook {
  coin: string;
  bids: [number, number][];
  asks: [number, number][];
  time: string;
}

export interface StreamCandle {
  coin: string;
  candle: Candle;
}

const KNOWN_COINS = new Set([
  "BTC", "ETH", "SOL", "BNB", "XRP", "ADA", "DOGE", "AVAX", "DOT", "LINK",
  "LTC", "MATIC", "HYPE", "ARB", "OP", "SUI", "NEAR", "ATOM", "FIL", "INJ",
  "TIA", "SEI", "APT", "WIF", "PEPE", "JUP", "ENA", "ONDO", "RENDER", "FET",
]);

/** "BTC-USD" / "BTCUSDT" / "BTC" -> "BTC", or null when the symbol is not
    plausibly a crypto perp (so equities never open a stream). */
export function cryptoCoin(symbol: string): string | null {
  let s = symbol.trim().toUpperCase();
  if (s.endsWith("-PERP")) s = s.slice(0, -5);
  else if (s.endsWith("-USD")) s = s.slice(0, -4);
  else if (s.endsWith("USDT")) s = s.slice(0, -4);
  if (!/^[A-Z0-9]{2,15}$/.test(s)) return null;
  if (symbol.toUpperCase().endsWith("-USD") || KNOWN_COINS.has(s)) return s;
  return null;
}

/** SSE endpoint streaming quote/book/candle events for one Hyperliquid perp. */
export function cryptoStreamUrl(coin: string): string {
  return `/api/market/crypto/stream/${encodeURIComponent(coin)}`;
}
