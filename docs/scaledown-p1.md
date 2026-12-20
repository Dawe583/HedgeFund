# ScaleDown P1 — research automation

Branch: `scaledown-p1-research` — 0 commits ahead of `main` (merged).
Status: implemented, tested, merged into `main`. The digest, events,
postmortem and eval rows are exposed read-only through `/api/scaledown/*`
(see "Known limits").

Four paper-research CLIs on top of the P0 gateway. Every one goes through
`scaledown_client` (so the gateway's cache, call log, budget and rails see the
call), keeps its rows in one SQLite file, and does nothing at all when
`SCALEDOWN_API_KEY` is absent.

**Paper-only.** These modules read the desk's records and write research rows;
none of them imports the order path (`trading.paper`, `trading.kernel`,
`trading.rails`, `trading.risk_guard`, `trading.desk.node`,
`trading.desk.runner`, `trading.desk.live`, `app.routers.trading`, `ccxt`,
`nautilus_trader`). A test parses each module's imports and fails on any of
them.

## Modules

| module | what one run does | writes |
|---|---|---|
| `backend/trading/scaledown_digest.py` | reads recent candles, funding, both engines' health and the research/news notes, `summarize`s them | `digests` + `docs/research/scaledown-digest.md` |
| `backend/trading/scaledown_events.py` | one keyless news fetch, `extract`s `{symbol, kind, impact, title, summary}`, `classify`s each event's impact | `events` |
| `backend/trading/scaledown_postmortem.py` | reads the latest closed paper trades through a **read-only** connection, `summarize`s them into lessons | `postmortems` |
| `backend/scaledown_eval.py` | runs a four-case golden set through `summarize`/`extract`/`classify`, scores schema and exact | `evals` |

### Disabled behaviour

Without `SCALEDOWN_API_KEY` each `run_once()` returns `{"status": "disabled"}`
before reading anything, fetching anything or creating a file. Verified from
the shell:

```
$ env -u SCALEDOWN_API_KEY uv run python -m trading.scaledown_digest --once
{"status": "disabled"}
$ env -u SCALEDOWN_API_KEY uv run python -m trading.scaledown_events --once
{"status": "disabled"}
$ env -u SCALEDOWN_API_KEY uv run python -m trading.scaledown_postmortem --once
{"status": "disabled"}
$ env -u SCALEDOWN_API_KEY uv run python -m scaledown_eval --once
{ "status": "disabled" }
```

No `backend/data/scaledown_ops.db` and no notes file are created by those runs.

## CLI

Run from `backend/`:

```
uv run python -m trading.scaledown_digest --once
uv run python -m trading.scaledown_digest --interval 21600      # 6 h, the unit's cadence
uv run python -m trading.scaledown_events --once
uv run python -m trading.scaledown_events --interval 1800 --limit 8
uv run python -m trading.scaledown_postmortem --once
uv run python -m trading.scaledown_postmortem --interval 3600 --batch 20
uv run python -m scaledown_eval --once
```

`--once` runs one cycle and exits; otherwise the loop sleeps `--interval`
seconds (never less than 60) and survives one failed cycle by printing
`cycle failed: …` and continuing. `scaledown_eval` always runs once; `--once`
is accepted for symmetry.

## Database — `backend/data/scaledown_ops.db`

One file for all four tables (`scaledown.store.connect` sets WAL and a busy
timeout; the file is gitignored with the rest of `backend/data/`).

```sql
digests(id INTEGER PRIMARY KEY, day TEXT NOT NULL UNIQUE, content TEXT NOT NULL,
        model TEXT NOT NULL, source_chars INTEGER NOT NULL,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL)

events(id INTEGER PRIMARY KEY, hash TEXT NOT NULL UNIQUE, symbol TEXT NOT NULL,
       kind TEXT NOT NULL, impact TEXT NOT NULL, title TEXT NOT NULL,
       summary TEXT NOT NULL, created_at TEXT NOT NULL)

postmortems(id INTEGER PRIMARY KEY, batch_hash TEXT NOT NULL UNIQUE,
            trades_n INTEGER NOT NULL, wins_n INTEGER NOT NULL,
            losses_n INTEGER NOT NULL, pnl REAL NOT NULL,
            window_start TEXT, window_end TEXT, lessons TEXT NOT NULL,
            model TEXT NOT NULL, created_at TEXT NOT NULL)

evals(id INTEGER PRIMARY KEY, day TEXT NOT NULL, model TEXT NOT NULL,
      case_id TEXT NOT NULL, schema_ok INTEGER NOT NULL,
      exact_ok INTEGER NOT NULL, score REAL NOT NULL, detail TEXT NOT NULL,
      created_at TEXT NOT NULL, UNIQUE(day, model, case_id))
```

Idempotency, one rule per table:

- `digests` — one row per UTC day; a run whose gathered text is unchanged
  writes no row and appends no note, a changed run replaces the day's row.
- `events` — the unique `hash` is SHA-256 over `symbol | kind | normalized
  title`; the same headline is one row however often it is seen.
- `postmortems` — the unique `batch_hash` is SHA-256 over the batch's
  `id:exit_time` pairs; an unchanged batch costs no paid call and no row.
- `evals` — one row per `(day, model, case)`, replaced on a rerun.

## Boundaries

- `kind` is validated against `regulation, flows, listing, hack, macro,
  earnings, other`; anything else is stored as `other`.
- `impact` is validated against `high, medium, low, noise`. When the
  classifier answers nothing, the extractor's own word is kept if it is one of
  those; otherwise the row says `unknown` — never `noise`, which would be a
  claim nobody made.
- `postmortem` opens the desk database with SQLite's `mode=ro`, so a write
  raises `attempt to write a readonly database`. It is SQLite-only and
  refuses a non-SQLite `TRADING_DATABASE_URL` rather than guessing.
- A missing research store is a digest section line (`unavailable: …`), not a
  crash: the digest's job is to report the desk, including what is down.
- `scaledown_eval` is a smoke set of four cases. It can say a model is broken;
  it cannot say a model is good.

## Tests

```
$ cd backend && uv run pytest -q tests/test_scaledown_p1_research.py
22 passed
```

The four existing ScaleDown suites plus this one: `116 passed`.

Every test points the ops file, the notes file and the desk file at its own
`tmp_path`, fakes the three task models, and fakes the news fetch, so the
suite makes no paid call. The disabled tests refuse the readers, the fetchers
and the models outright. Two mutation checks confirmed the tests bite: making
the events insert `INSERT OR REPLACE` and dropping the digest's unchanged-row
guard each failed the matching test (2 failed, 20 passed).

## Deploy

`deploy/hedgefund-scaledown-digest.service` and
`deploy/hedgefund-scaledown-events.service` follow the existing ScaleDown
units (same user, workdir, `EnvironmentFile`, restart policy).

```
sudo cp deploy/hedgefund-scaledown-digest.service \
        deploy/hedgefund-scaledown-events.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now hedgefund-scaledown-digest.service \
                            hedgefund-scaledown-events.service
```

`scaledown_postmortem` ships as `deploy/hedgefund-scaledown-postmortem.service`
(hourly cadence); `scaledown_eval` runs on demand.

## Known limits

- The events source is Google News RSS (`app.market._fetch_top_news`,
  keyless): headlines and publishers, no excerpts. An extractor sees less than
  the news watch's `websearch` path does.
- One `extract` call per run over at most 8 headlines and one `classify` per
  event, capped at 12 events.
- The digest's readers are `trading.scaledown_research`'s, so it reports the
  same stores that loop reads (`backend/data/research.db`, `backend/data.db`).
- The digest, events, postmortem and eval rows are exposed read-only through
  `GET /api/scaledown/digest`, `/api/scaledown/events`,
  `/api/scaledown/postmortems` and `/api/scaledown/eval`
  (`backend/app/routers/scaledown.py`). They read `scaledown_ops.db` through
  `mode=ro` and answer an empty list before the loops have written anything.
