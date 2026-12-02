import { useEffect, useState } from "react";
import {
  cryptoCoin, cryptoStreamUrl,
  type StreamBook, type StreamCandle, type StreamQuote,
} from "../../api/market";

/* The live crypto rail: one SSE connection per selected perp streaming the
   mark price, the current 1m candle and the Hyperliquid L2 order book into
   the desk. EventSource reconnects by itself when the function's ~4.5 minute
   window closes, so consumers only render what arrives. */

export interface LiveCrypto {
  coin: string;
  quote: StreamQuote | null;
  book: StreamBook | null;
  candle: StreamCandle["candle"] | null;
  connected: boolean;
}

export function useHyperliquidStream(symbol: string): LiveCrypto | null {
  const coin = cryptoCoin(symbol);
  const [state, setState] = useState<LiveCrypto | null>(null);
  useEffect(() => {
    if (!coin) {
      setState(null);
      return;
    }
    const live: LiveCrypto = { coin, quote: null, book: null, candle: null, connected: false };
    setState({ ...live });
    const source = new EventSource(cryptoStreamUrl(coin));
    const update = () => setState({ ...live });
    source.addEventListener("quote", (e) => {
      live.quote = JSON.parse((e as MessageEvent).data);
      live.connected = true;
      update();
    });
    source.addEventListener("book", (e) => {
      live.book = JSON.parse((e as MessageEvent).data);
      update();
    });
    source.addEventListener("candle", (e) => {
      live.candle = (JSON.parse((e as MessageEvent).data) as StreamCandle).candle;
      update();
    });
    source.onerror = () => {
      live.connected = false;
      update();
    };
    return () => source.close();
  }, [coin]);
  return state;
}
