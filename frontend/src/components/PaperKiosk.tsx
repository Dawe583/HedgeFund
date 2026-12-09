import { useEffect, useState } from "react";
import { SNAPSHOT_EVENT } from "../api/client";
import { getFundOverview, type OverviewFund } from "../api/overview";
import { getTradingPositions, getTradingStatus, type PaperChartBook, type TradingPosition } from "../api/trading";
import "./paperKiosk.css";

const BOOKS = [
  ["main", "Main", "M"],
  ["crypto", "Crypto", "C"],
  ["tradflow", "TradFlow", "T"],
] as const;

type Book = {
  id: PaperChartBook;
  label: string;
  short: string;
  positions: TradingPosition[] | null;
  offline: boolean;
};

const price = new Intl.NumberFormat("en", { maximumSignificantDigits: 7, useGrouping: false });
const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: "UTC" });
const money = (currency: string) => new Intl.NumberFormat("en", { style: "currency", currency, maximumFractionDigits: 2 });
const day = new Intl.DateTimeFormat("en-GB", { day: "2-digit", month: "short", year: "numeric", timeZone: "UTC" });

export default function PaperKiosk() {
  const [books, setBooks] = useState<Book[] | null>(null);
  const [page, setPage] = useState(0);
  const [pageSize, setPageSize] = useState(10);
  const [snapshotAt, setSnapshotAt] = useState<string | null>(null);
  const [fund, setFund] = useState<OverviewFund | null>(null);

  useEffect(() => {
    let active = true;
    let loading = false;
    let snapshot: string | null = null;
    const seen = (e: Event) => {
      const stamp = (e as CustomEvent<string>).detail;
      if (!snapshot || Date.parse(stamp) < Date.parse(snapshot)) snapshot = stamp;
    };
    const fit = () => setPageSize(Math.max(1, Math.floor((window.innerHeight - 165) / 20)));
    const load = async () => {
      if (loading) return;
      loading = true;
      snapshot = null;
      const overview = await getFundOverview().catch(() => null);
      const next = await Promise.all(BOOKS.map(async ([id, label, short]): Promise<Book> => {
        try {
          const [status, positions] = await Promise.all([getTradingStatus(undefined, id), getTradingPositions(undefined, id)]);
          if (status.book !== id || !status.db_ok) throw new Error("Book unavailable");
          return { id, label, short, positions, offline: status.engine_state !== "running" };
        } catch {
          return { id, label, short, positions: null, offline: true };
        }
      }));
      if (active) {
        setBooks(next);
        setFund(overview);
        setSnapshotAt(snapshot);
      }
      loading = false;
    };
    fit();
    window.addEventListener("resize", fit);
    window.addEventListener(SNAPSHOT_EVENT, seen);
    void load();
    const timer = window.setInterval(load, 30_000);
    return () => {
      active = false;
      window.clearInterval(timer);
      window.removeEventListener("resize", fit);
      window.removeEventListener(SNAPSHOT_EVENT, seen);
    };
  }, []);

  const rows = (books ?? []).flatMap(book => (book.positions ?? []).map(position => ({ book, position })));
  const pages = Math.max(1, Math.ceil(rows.length / pageSize));
  const shown = Math.min(page, pages - 1);
  const unavailable = books?.filter(book => !book.positions).length ?? 0;
  const wealth = fund?.total_wealth;
  const paper = fund?.paper;
  const worth = wealth ? money(wealth.base_currency).format(wealth.net_worth) : "\u2014";
  const paperTotal = paper?.available && paper.total_equity !== null ? money(paper.currency).format(paper.total_equity) : "\u2014";

  return (
    <main className="paper-kiosk">
      <header className="paper-kiosk-wealth">
        <div>
          <p>Net worth, ledger{wealth?.as_of ? ` \u00b7 ${day.format(new Date(wealth.as_of))}` : ""}</p>
          <strong className="paper-kiosk-worth">{worth}</strong>
        </div>
        <div className="paper-kiosk-paper">
          <p>Paper books, simulated</p>
          <strong>{paperTotal}</strong>
          {paper?.unpriced_positions ? <span>{paper.unpriced_positions} unpriced</span> : null}
        </div>
      </header>
      <header className="paper-kiosk-heading">
        <div><h1>Open positions</h1></div>
        <div className="paper-kiosk-count">
          <strong>{books ? `${rows.length}${unavailable ? "+" : ""}` : "\u2014"}</strong>
          {snapshotAt ? <span>Snapshot {clock.format(new Date(snapshotAt))}Z</span> : null}
        </div>
      </header>
      <div className="paper-kiosk-books" aria-label="Paper books">
        {(books ?? BOOKS.map(([id, label, short]) => ({ id, label, short, positions: null, offline: false }))).map(book => (
          <span key={book.id}><b>{book.short}</b> {book.label} <strong>
            {!books ? "\u2026" : book.positions === null ? "Unavailable" : `${book.positions.length}${book.offline ? " / offline" : ""}`}
          </strong></span>
        ))}
      </div>
      {rows.length ? (
        <table aria-label="Open paper positions and protective levels" data-paged={pages > 1}>
          <thead><tr><th scope="col">Book / Asset</th><th scope="col">Side</th><th scope="col">Qty</th><th scope="col">Entry</th><th scope="col">SL</th><th scope="col">TP</th></tr></thead>
          <tbody>{rows.slice(shown * pageSize, (shown + 1) * pageSize).map(({ book, position: pos }) => (
            <tr key={`${book.id}/${pos.id}`}>
              <th scope="row" title={`${book.label}: ${pos.symbol} (${pos.bot})`}><b>{book.short}</b> {pos.symbol}</th>
              <td>{pos.side}</td>
              {[pos.qty, pos.entry_price, pos.stop_loss, pos.take_profit].map((value, index) => (
                <td key={index} title={String(value)}>{Number.isFinite(value) ? price.format(value) : "\u2014"}</td>
              ))}
            </tr>
          ))}</tbody>
        </table>
      ) : <p role="status">{!books ? "Reading three paper books\u2026" : unavailable ? "No positions from the available books." : "No open positions."}</p>}
      {pages > 1 && <nav className="paper-kiosk-pages" aria-label="Position pages">
        <button type="button" disabled={shown === 0} onClick={() => setPage(shown - 1)}>Prev</button>
        <span>{shown + 1} / {pages}</span>
        <button type="button" disabled={shown === pages - 1} onClick={() => setPage(shown + 1)}>Next</button>
      </nav>}
    </main>
  );
}
