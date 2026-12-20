"""ScaleDown's own surface: what the gateway is configured to do, what it has
been asked, and what it cost.

Read-only. The calls leave from `scaledown.gateway`; these endpoints report the
gateway's records and never a prompt, a key or a file path. Every one of them
answers while ScaleDown is disabled — an unconfigured desk reports zeros, not
an error page — because the frontend asks whether the feature is on before it
asks anything else.

`/research` is the older contract, kept as it was: the research loop appends
one section per cycle to `docs/research/scaledown-notes.md`, and this router
parses that file. Read-only on purpose — the loop owns the file, and a second
writer would interleave sections on a LAN.

`/card-fields` is the one route that may reach a task model: it forwards to
`app.scaledown_chat`, which validates the answer whole and writes nothing. It
answers `{"fields": null}` whenever the key is absent or the answer is not a
valid card, so a caller never has to tell "off" from "refused".

`/ask` is the same rule for a question: `toolcall` chooses one tool out of
`scaledown.tools`' read-only registry, `execute` runs it, and `summarize`
writes a short answer from the tool's own text. Nothing is written, no order
exists, and the reply carries the answer, the tool's name, the bounded
evidence it stood on and how long the turn took — never the prompt, never the
key. With no key, or when `toolcall` returns no usable call, every field is
null: an unconfigured desk answers "nothing", not an error page.

The P3 routes are the same three habits one step further: `/portfolio-brief`
and `/risk-brief` summarize facts `scaledown.tools` already reads, `/scenario`
is arithmetic over the positions on record, and `/experiment` scores the eval
loop's own golden cases under one prompt variant. `/briefs` and `/scenarios`
read those rows back. None of them can reach an order, and each answers
honestly with no key: no summary, zeros, or `disabled`.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import sqlite3
import time

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field, field_validator

from scaledown import gateway
from scaledown.store import DATA_DIR
from scaledown import analyst
from scaledown import prompt_lab
from scaledown import scenario as scaledown_scenario
from scaledown import tools as scaledown_tools

router = APIRouter(prefix="/api/scaledown", tags=["scaledown"])

# `backend/app/routers/scaledown.py` -> the repository root, which is the
# `ROOT.parent` the research loop writes under.
NOTES = pathlib.Path(os.environ.get("SCALEDOWN_NOTES", pathlib.Path(__file__).resolve().parents[3] / "docs" / "research" / "scaledown-notes.md")).expanduser()

# The heading `scaledown_research.run_once` writes, exactly: the em dash is
# the one in that f-string. A hyphen is accepted too, because a note typed by
# hand is still a note.
_HEADING = re.compile(r"^##\s+(?P<stamp>.+?)\s+[—–-]\s+(?P<tool>\S+)\s*$")


def read_notes() -> dict:
    """The notes file as `{"notes": [...], "updated_at": ...}`.

    A missing file is an empty desk rather than an error: the loop has not run
    yet. A file this process cannot read or decode reads the same way — the
    dashboard should not go down over a diary entry, and the reason would name
    the file's path if it reached the wire.
    """
    try:
        text = NOTES.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {"notes": [], "updated_at": None}

    notes: list[dict] = []
    current: dict | None = None
    body: list[str] = []

    def flush() -> None:
        if current is not None:
            notes.append({**current, "text": "\n".join(body).strip()})
            body.clear()

    for line in text.splitlines():
        # Level 2 only: `###` inside a note belongs to the note, and any level
        # 2 heading ends the section before it, parseable or not, so a
        # hand-written heading cannot swallow the note underneath it.
        if line.startswith("## "):
            flush()
            heading = _HEADING.match(line)
            current = (
                {"stamp": heading["stamp"], "tool": heading["tool"]}
                if heading
                # A heading the loop did not write keeps its own words as the
                # stamp and no tool, rather than losing the note below it.
                else {"stamp": line[3:].strip(), "tool": ""}
            )
            continue
        if current is not None:
            body.append(line)
    flush()

    # The loop appends, so the last section is the newest one. A file mtime
    # would answer "when was this checked out", not "when was this written".
    return {"notes": notes, "updated_at": notes[-1]["stamp"] if notes else None}


@router.get("/research")
def research() -> dict:
    """The research loop's notes, oldest first. Read-only, no side effects."""
    return read_notes()


@router.get("/status")
def status() -> dict:
    """Whether ScaleDown is configured, and the rails around it.

    `toolcall` and `forecast` are the two switches the dashboard's research
    panel names. They are the process's reading of its environment, not a
    measurement, and they stay here so there is one status route rather than a
    router's and an app's.
    """
    live = gateway.default()
    return {
        "enabled": live.enabled,
        "toolcall": os.environ.get("SCALEDOWN_TOOLCALL") == "1",
        "forecast": os.environ.get("SCALEDOWN_FORECAST") == "1",
        "models": list(gateway.MODELS),
        "cache": {
            "entries": live.cache.size(),
            "ttl_s": live.cache.ttl_s,
            "max_entries": live.cache.max_entries,
        },
        "rate_limit": live.limiter.stats(),
        "circuit": live.breaker.state(),
        "budget": live.budget.summary(),
    }


@router.get("/metrics")
def metrics() -> dict:
    """Calls, errors, cache hits, latency and spend, overall and per model."""
    live = gateway.default()
    return {**live.metrics.summary(), "budget": live.budget.summary()}


@router.get("/quality")
def quality() -> dict:
    """What each model cost and how fast it answered, beside how well it scored.

    `scaledown.metrics.quality_by_model` reads the call log and the eval rows
    `OPS_DB` names, both `mode=ro`: a table nobody wrote yet is `null`, not a
    zero, and neither file is created by being asked about.
    """
    from scaledown.metrics import quality_by_model

    return quality_by_model(OPS_DB)


@router.get("/tasks")
def tasks(limit: int = Query(50, ge=1, le=500)) -> dict:
    """The most recent calls, newest first. No prompts, no payloads, no keys."""
    return {"tasks": gateway.default().metrics.recent(limit=limit)}


class CardFieldsRequest(BaseModel):
    text: str


@router.post("/card-fields")
def card_fields(request: CardFieldsRequest) -> dict:
    """A validated proposal for a confirm card. Reads only; writes nothing."""
    from app import scaledown_chat

    return {"fields": scaledown_chat.card_fields(request.text)}


# The toolcall's instruction. It chooses ONE reading and nothing else: the
# tools are read-only, and a question the registry cannot answer is better
# answered by the tool that comes closest than by a second call.
ASK_SYSTEM = (
    "Choose exactly one tool that reads what this question is about. The "
    "tools are read-only: none of them places an order or changes a record. "
    "When no tool fits, choose the closest one rather than answering yourself."
)

# The summarizer's instruction, and the whole of what it is given: the tool's
# own text. A figure it cannot see is a figure it may not write.
ASK_PROMPT = (
    "Answer the question in at most three sentences, using only the evidence "
    "below. Name a figure only when the evidence gives it; when the evidence "
    "does not answer the question, say what is missing. No advice, no price "
    "prediction, no order.\n\nEVIDENCE:\n"
)


class AskRequest(BaseModel):
    """One question, and how much evidence may travel with its answer."""

    question: str = Field(min_length=1, max_length=2000)
    limit: int | None = Field(
        default=None,
        ge=scaledown_tools.MIN_EVIDENCE,
        le=scaledown_tools.MAX_EVIDENCE,
    )

    @field_validator("question")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        question = value.strip()
        if not question:
            raise ValueError("ask a question")
        return question


def _elapsed_ms(started: float) -> float:
    return round((time.monotonic() - started) * 1000.0, 1)


@router.post("/ask")
def ask(request: AskRequest) -> dict:
    """One question, one read-only tool, one short answer.

    `limit` is how many characters of the tool's answer may travel as
    evidence (default `scaledown.tools.EVIDENCE_LIMIT`). The evidence in the
    reply is the same text the summary was written from, so a reader can check
    every figure the answer states. A summary that fails falls back to the
    evidence itself: the tool's own words are a reading, not an invention.
    """
    started = time.monotonic()
    if not gateway.enabled():
        return {"answer": None, "tool": None, "evidence": None, "latency_ms": 0.0}

    choice = gateway.toolcall(
        [{"role": "user", "content": request.question}],
        scaledown_tools.definitions(),
        system=ASK_SYSTEM,
    )
    function = choice.get("function") if isinstance(choice, dict) else None
    function = function if isinstance(function, dict) else {}
    evidence = scaledown_tools.execute(
        function.get("name"),
        function.get("arguments"),
        limit=request.limit or scaledown_tools.EVIDENCE_LIMIT,
    )
    if evidence is None:
        return {
            "answer": None,
            "tool": None,
            "evidence": None,
            "latency_ms": _elapsed_ms(started),
        }

    answer = gateway.summarize(ASK_PROMPT + evidence)
    return {
        "answer": answer or evidence,
        "tool": function["name"],
        "evidence": evidence,
        "latency_ms": _elapsed_ms(started),
    }


# The P1 automation loops own these tables; this router only reads them.
OPS_DB = DATA_DIR / "scaledown_ops.db"


def _ops(sql: str, params: tuple = ()) -> list[tuple]:
    if not OPS_DB.exists():
        return []
    try:
        # `as_uri` percent-encodes the path: a `#` or a `?` in a directory name
        # is a path SQLite opens, not a URI fragment it silently drops.
        con = sqlite3.connect(f"{pathlib.Path(OPS_DB).resolve().as_uri()}?mode=ro", uri=True)
        try:
            return con.execute(sql, params).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []


@router.get("/digest")
def digest(limit: int = Query(20, ge=1, le=200)) -> dict:
    rows = _ops(
        "select day, content, updated_at from digests order by day desc limit ?", (limit,)
    )
    items = [{"at": updated, "title": day, "summary": content} for day, content, updated in rows]
    return {"items": items, "updated_at": items[0]["at"] if items else None}


@router.get("/events")
def events(limit: int = Query(20, ge=1, le=200)) -> dict:
    rows = _ops(
        "select created_at, kind, symbol, impact, title, summary from events "
        "order by created_at desc, id desc limit ?", (limit,)
    )
    return {"events": [
        {"at": at, "kind": kind, "symbol": symbol, "impact": impact, "title": title, "summary": summary}
        for at, kind, symbol, impact, title, summary in rows
    ]}


@router.get("/postmortems")
def postmortems(limit: int = Query(10, ge=1, le=100)) -> dict:
    rows = _ops(
        "select created_at, trades_n, wins_n, losses_n, pnl, window_start, window_end, lessons "
        "from postmortems order by created_at desc limit ?", (limit,)
    )
    return {"items": [
        {"at": at, "bot": "paper desk", "symbol": f"{start or '?'}..{end or '?'}",
         "pnl": pnl, "summary": lessons, "lessons": lessons,
         "trades_n": trades_n, "wins_n": wins_n, "losses_n": losses_n}
        for at, trades_n, wins_n, losses_n, pnl, start, end, lessons in rows
    ]}


@router.get("/eval")
def eval_runs(limit: int = Query(20, ge=1, le=100)) -> dict:
    rows = _ops(
        "select day, model, avg(score), count(*), max(created_at) from evals "
        "group by day, model order by day desc, model limit ?", (limit,)
    )
    runs = [
        {"at": day, "model": model, "score": float(score), "cases": cases}
        for day, model, score, cases, _updated in rows
    ]
    return {"runs": runs, "latest": runs[0] if runs else None}


# --- P2: memory, alerts, filings and the research run ------------------------
#
# Four reads and one write, each behind the module that owns the work: the
# router validates the bound and shapes the reply, and never touches a file or
# a model itself. `/research-run` is the one POST here — it asks, runs the
# three-step research loop and keeps the run; it has no tool that could place
# an order, and `scaledown.tools.execute` refuses every name it does not know.


@router.get("/memory")
def memory_search(
    q: str = Query("", max_length=200), limit: int = Query(10, ge=1, le=50)
) -> dict:
    """The desk's own documents that mention `q`, with the sentence that did."""
    from scaledown import memory as scaledown_memory

    return {"query": q, "results": scaledown_memory.search(q, limit=limit)}


@router.get("/alerts")
def alerts(limit: int = Query(20, ge=1, le=200)) -> dict:
    """The P1 events, triaged into the desk's four severities, newest first."""
    from trading import scaledown_alerts

    return {"alerts": scaledown_alerts.recent(limit=limit)}


@router.get("/filings")
def filings(limit: int = Query(20, ge=1, le=200)) -> dict:
    """Earnings dates and insider filings the collection kept, newest first."""
    from trading import scaledown_filings

    return {"items": scaledown_filings.recent(limit=limit)}


@router.get("/research-runs")
def research_runs(limit: int = Query(20, ge=1, le=100)) -> dict:
    """The kept research runs, newest first, and the latest of them."""
    from trading import scaledown_multiagent

    return scaledown_multiagent.recent(limit=limit)


class ResearchRunRequest(BaseModel):
    """One question for the planner, and the bound it may not exceed."""

    question: str = Field(min_length=1, max_length=2000)

    @field_validator("question")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        question = value.strip()
        if not question:
            raise ValueError("ask a question")
        return question


@router.post("/research-run")
def research_run(request: ResearchRunRequest) -> dict:
    """Plan one reading, run it, critique it — and keep the run.

    Answers the run it took, or a `disabled` run with no steps when the desk
    has no key: the planner and the critic are the two paid calls, so an
    unconfigured desk asks nothing and writes nothing.
    """
    from trading import scaledown_multiagent

    return scaledown_multiagent.run(request.question)


# --- P3: briefs, scenarios and the prompt lab --------------------------------
#
# Five reads, two posts. The briefs are written from the same read-only registry
# `/ask` answers from; the scenario is arithmetic over positions on record; the
# experiment scores the eval loop's own golden cases under one prompt. None of
# them can place an order, and `scenario` holds no writer of a position at all.
# `/briefs` and `/scenarios` read the rows those routes keep, newest first.


@router.get("/portfolio-brief")
def portfolio_brief() -> dict:
    """Net worth, its parts and the allocation, in a few sentences."""
    return analyst.portfolio_brief()


@router.get("/risk-brief")
def risk_brief() -> dict:
    """The declared rails, the killswitch and the last rail firings, briefly."""
    return analyst.risk_brief()


def _json(raw, default):
    """A stored JSON column as what it held; unreadable text reads as the default."""
    try:
        return json.loads(raw) if raw is not None else default
    except (TypeError, ValueError):
        return default


@router.get("/briefs")
def briefs(
    kind: str | None = Query(None, max_length=20),
    limit: int = Query(20, ge=1, le=50),
) -> dict:
    """The briefs the analyst kept, newest first, optionally of one kind."""
    rows = _ops(
        "select created_at, kind, summary, evidence, model from briefs"
        + (" where kind = ?" if kind else "")
        + " order by id desc limit ?",
        (kind, limit) if kind else (limit,),
    )
    return {"items": [
        {"at": at, "kind": brief_kind, "summary": summary, "evidence": evidence, "model": model}
        for at, brief_kind, summary, evidence, model in rows
    ]}


class ScenarioRequest(BaseModel):
    """One shock, and the positions it may be applied to."""

    shock_pct: float = Field(
        ge=scaledown_scenario.MIN_SHOCK,
        le=scaledown_scenario.MAX_SHOCK,
        allow_inf_nan=False,
    )
    symbols: list[str] | None = Field(
        default=None, max_length=scaledown_scenario.MAX_SYMBOLS
    )

    @field_validator("symbols")
    @classmethod
    def _tickers(cls, value: list[str] | None) -> list[str] | None:
        """Each entry as the desk writes a ticker, or the whole body refused."""
        if value is None:
            return None
        wanted: list[str] = []
        for raw in value:
            symbol = scaledown_tools._symbol(raw)
            if symbol is None:
                raise ValueError("symbols: give tickers, for example BTCUSDT")
            wanted.append(symbol)
        return wanted


@router.post("/scenario")
def scenario(request: ScenarioRequest) -> dict:
    """What a shock would be worth, per position and in total. Writes no order."""
    return scaledown_scenario.run(request.shock_pct, request.symbols)


@router.get("/scenarios")
def scenarios(limit: int = Query(20, ge=1, le=50)) -> dict:
    """The scenario runs the simulator kept, newest first."""
    rows = _ops(
        "select created_at, shock_pct, symbols, total_pnl, positions, assumptions"
        " from scenarios order by id desc limit ?", (limit,)
    )
    return {"items": [
        {
            "at": at,
            "shock_pct": shock_pct,
            "symbols": _json(symbols, None),
            "total_pnl": total_pnl,
            "positions": _json(positions, []),
            "assumptions": _json(assumptions, []),
        }
        for at, shock_pct, symbols, total_pnl, positions, assumptions in rows
    ]}


@router.get("/experiments")
def experiments(limit: int = Query(20, ge=1, le=100)) -> dict:
    """The kept prompt experiments, newest first, and the latest of them."""
    return prompt_lab.recent(limit=limit)


class ExperimentRequest(BaseModel):
    """One variant, and how many golden cases it may be scored on."""

    variant: str | None = Field(default=None, max_length=40)
    cases: int | None = Field(default=None, ge=1, le=prompt_lab.MAX_CASES)

    @field_validator("variant")
    @classmethod
    def _known(cls, value: str | None) -> str:
        variant = (value or prompt_lab.DEFAULT_VARIANT).strip()
        if variant not in prompt_lab.VARIANTS:
            raise ValueError(f"unknown variant: {variant}")
        return variant


@router.post("/experiment")
def experiment(request: ExperimentRequest) -> dict:
    """Score the golden cases once under one prompt variant, and keep the run."""
    return prompt_lab.run(request.variant, cases=request.cases)
