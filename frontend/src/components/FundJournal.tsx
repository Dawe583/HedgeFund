import { useState } from "react";
import { JOURNAL_KEY, downloadFile, readJournal, type JournalItem } from "./fundModel";
import FundIcon from "./FundIcon";

export default function FundJournal() {
  const [items, setItems] = useState<JournalItem[]>(() => {
    try { return readJournal(localStorage.getItem(JOURNAL_KEY)); } catch { return []; }
  });
  const [text, setText] = useState("");
  const [filter, setFilter] = useState<"open" | "all">("open");
  const [error, setError] = useState("");
  function save(next: JournalItem[]) {
    setItems(next);
    try { localStorage.setItem(JOURNAL_KEY, JSON.stringify(next)); setError(""); }
    catch { setError("Browser storage is unavailable. Export your notes before leaving this page."); }
  }
  const shown = items.filter(item => filter === "all" || !item.done);
  return <section className="fund-panel">
    <div className="fund-panel-heading"><div><p className="fund-kicker">Operator notebook</p><h2>Keep the details in order</h2></div><span className="fund-badge">This browser only</span></div>
    <p className="fund-caption">Personal reminders, not engine instructions. Kept on this device; not synced or included in server backups.</p>
    <form className="fund-note-form" onSubmit={event => {
      event.preventDefault();
      if (!text.trim()) return;
      save([{ id: crypto.randomUUID(), text: text.trim(), done: false, createdAt: new Date().toISOString() }, ...items]);
      setText("");
    }}>
      <label className="sr-only" htmlFor="fund-note">New operator reminder</label>
      <input id="fund-note" value={text} onChange={e => setText(e.target.value)} maxLength={1000} placeholder="Add a review, reconciliation or research reminder…" required />
      <button className="fund-primary" type="submit"><FundIcon name="plus" /> Add</button>
    </form>
    {error && <p role="alert" className="text-warn text-sm">{error}</p>}
    <div className="fund-inline-actions"><button aria-pressed={filter === "open"} onClick={() => setFilter("open")}>Open ({items.filter(i => !i.done).length})</button><button aria-pressed={filter === "all"} onClick={() => setFilter("all")}>All notes</button><button disabled={!items.length} onClick={() => downloadFile("aurelio-operator-notes.json", JSON.stringify(items, null, 2), "application/json")}>Export notes</button></div>
    <ul className="fund-notes">{shown.map(item => <li key={item.id}><label><input type="checkbox" checked={item.done} onChange={() => save(items.map(row => row.id === item.id ? { ...row, done: !row.done } : row))} /><span className={item.done ? "line-through text-ink-faint" : ""}>{item.text}</span></label><time dateTime={item.createdAt}>{new Date(item.createdAt).toLocaleDateString()}</time></li>)}</ul>
    {!shown.length && <div className="fund-empty">{items.length ? "All caught up. Your completed notes are under All notes." : "A clear desk. Add your first operator reminder above."}</div>}
  </section>;
}
