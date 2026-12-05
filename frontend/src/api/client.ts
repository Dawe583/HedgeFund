import axios, { AxiosError, type InternalAxiosRequestConfig } from "axios";

// Shared axios instance. The baseURL is RELATIVE on purpose: in development
// Vite proxies /api to the backend on :8000, and in production FastAPI serves
// the built frontend itself — same origin either way, so nothing here has to
// know which of the two it is running in, and CORS never enters the picture.
export const api = axios.create({
  baseURL: (import.meta.env?.VITE_API_BASE_URL as string | undefined) || "",
});

/* The trading control surface's shared bearer — the browser's half of
   TRADING_ENGINE_TOKEN. The app is single-user and self-hosted, so the token
   is the operator's own, typed once into a prompt and kept in localStorage;
   there is no user table behind it and no session to expire. The key name
   follows the theme key's convention ("aurelio-<thing>"). */

export const TRADING_WRITE_TOKEN_KEY = "aurelio-trading-write-token";

declare const __HEDGEFUND_TRADING_READ_ONLY__: boolean;

function isPrivateTradingWrite(config: InternalAxiosRequestConfig): boolean {
  return (typeof __HEDGEFUND_TRADING_READ_ONLY__ === "undefined" || !__HEDGEFUND_TRADING_READ_ONLY__) &&
    (config.method ?? "get").toLowerCase() !== "get" &&
    (config.url?.includes("/api/trading/") ?? false);
}

/** The token the browser holds, or null — a blocked storage counts as none. */
export function tradingWriteToken(): string | null {
  try {
    return window.localStorage.getItem(TRADING_WRITE_TOKEN_KEY);
  } catch {
    return null;
  }
}

/** Forget the token — the reset the 401 retry uses, exported so the operator
    can clear a mistyped token from the console without wiping the rest of
    localStorage. */
export function forgetTradingWriteToken(): void {
  try {
    window.localStorage.removeItem(TRADING_WRITE_TOKEN_KEY);
  } catch {
    /* storage blocked — nothing was ever written */
  }
}

/* Ask once, at the moment a write needs it, not at page load: the reads stay
   unauthenticated by design, and a prompt on page load would tax every visit
   for a key only the write clicks need. `prompt` is the honest minimum —
   a modal would be a component's worth of machinery around the same string. */
function ensureTradingWriteToken(): string | null {
  const held = tradingWriteToken();
  if (held) return held;
  const typed = window.prompt(
    "Trading write token (the deployment's TRADING_ENGINE_TOKEN) — stored in this browser:",
  );
  if (!typed || !typed.trim()) return null;
  try {
    window.localStorage.setItem(TRADING_WRITE_TOKEN_KEY, typed.trim());
  } catch {
    /* storage blocked — the write goes out with the token in memory only */
  }
  return typed.trim();
}

api.interceptors.request.use((config) => {
  // Only writes carry the token: a GET with a bearer header would leak the
  // deployment's secret into every read's access log for no reason at all.
  if (isPrivateTradingWrite(config)) {
    const token = ensureTradingWriteToken();
    if (token) config.headers.set("Authorization", `Bearer ${token}`);
  }
  return config;
});

// A 401 on a write means the token the browser holds is wrong or rotated —
// forget it and ask once more on the retry. One retry, never a loop: the
// retried flag rides on the request config, so a second refusal surfaces
// the backend's detail to the operator instead of prompting forever.
api.interceptors.response.use(undefined, async (error: AxiosError) => {
  const config = error.config as (InternalAxiosRequestConfig & { _authRetried?: boolean }) | undefined;
  if (
    error.response?.status === 401 &&
    config &&
    !config._authRetried &&
    isPrivateTradingWrite(config)
  ) {
    forgetTradingWriteToken();
    config._authRetried = true;
    return api.request(config);
  }
  return Promise.reject(error);
});
