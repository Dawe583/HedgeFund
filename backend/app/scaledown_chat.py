"""ScaleDown, inside the chat: three optional capabilities, one rule.

The rule is the client's own (`scaledown_client`): every call returns None
when `SCALEDOWN_API_KEY` is absent or the API fails, and the caller keeps the
path it had. So nothing here may raise, nothing here may guess, and a None
means "behave exactly as before" — which is why the chat's fallback is tested
by identity and not by length.

Three things, and what each one is allowed to be:

  compact_history   An optimization. A long conversation is sent as one
                    summary of its older turns plus the recent ones verbatim.
                    It runs when the key is present AND the history is over
                    `COMPACT_AFTER` wire messages; a failure returns the list
                    it was given, unchanged. What it may never touch: the head
                    (the picture and its acknowledgement, where the provider's
                    cache marker sits), the newest turns, a call/result pair
                    split across the cut, and a card still waiting for the
                    reader.

  intent_hint       A hint, and only that. `classify` names the question one
                    of `INTENT_LABELS`; an unknown label, a malformed body or
                    a failure is no hint at all. Nothing in the chat branches
                    on it — it is carried on the prepared turn and logged — and
                    every policy the app enforces (what may be written, what a
                    card may decide, how many rounds a turn may ask) is
                    deterministic and stays so.

  card_fields       A proposal for the confirm card, never a write. `extract`
                    fills amount, ticker, side and date; the whole answer is
                    refused unless every field is valid and there are no
                    others. An enum property the extractor routes away from
                    itself (`side`) is asked of `classify`, whose long/short
                    become the card's buy/sell and whose flat is no side at
                    all. It reaches no trading plane and no order: the
                    module has no writer to reach one with, and the caller that
                    shows a card is the same one that shows every other.

The alternative to all three is the code that was here before, and that is
what a reader without a key keeps.
"""

from __future__ import annotations

import datetime
import json
import logging
import re
from decimal import Decimal, InvalidOperation
from typing import Any

import scaledown_client

logger = logging.getLogger(__name__)

# --- 1. History compaction ----------------------------------------------------

# Wire messages, not stored turns: an answer that called a tool is several of
# them. Below this the conversation is left alone, and `summarize` is not
# called at all.
COMPACT_AFTER = 40

# How many of the newest wire messages travel word for word. The question being
# answered is the last of them, and the turns just before it are the ones a
# follow-up ("e questo?") is actually about.
KEEP_RECENT = 10

# The picture and its acknowledgement, which are the head of every request and
# the bytes the provider's first cache marker covers (`_kept_prefixes` in
# `chat.py`). Never summarised, never moved, never edited.
HEAD = 2

# In the app's voice, in a user turn, the way `DECISION_NOTE` and the
# last-round notice are: the app is talking to the model, not the reader.
# Consecutive user turns are merged into one by every provider this app talks
# to, so this does not break the alternation.
SUMMARY_NOTE = (
    "THE APP'S NOTE, NOT THE READER'S. The earlier part of this conversation "
    "was summarised to fit, and the turns from here on are given word for word. "
    "Earlier, in short: {summary}"
)

SUMMARY_PROMPT = (
    "Summarize the earlier part of this conversation between a person and a "
    "financial assistant. Keep every figure, date, ticker, account name, "
    "decision and caveat that a later answer could depend on, say which "
    "proposals were confirmed and which were rejected, and add nothing the "
    "text does not say.\n\n"
)

# A tool result is mostly boilerplate (`chat.PAST_CALL`), and a card's state is
# a short JSON object. Long ones are clipped rather than dropped: the summary
# is written from this text alone.
RENDERED_TOOL_LIMIT = 600


def compact_history(
    messages: list[dict],
    *,
    head: int = HEAD,
    keep_recent: int = KEEP_RECENT,
    compact_after: int = COMPACT_AFTER,
) -> list[dict]:
    """`messages` with its older turns replaced by one summary, or `messages`
    itself when there is nothing to do — no key, a short history, nothing that
    may be cut, or a summarizer that returned nothing.

    The list returned always starts with `messages[:head]` untouched and ends
    with `messages[cut:]` verbatim, so every caller's assumptions about the
    head (the cache marker on the picture) and the tail (the question being
    answered, with its screen note) still hold."""
    if head < 0 or len(messages) <= compact_after or len(messages) - head <= keep_recent:
        return messages
    if not scaledown_client.enabled():
        return messages
    cut = _cut(messages, head, keep_recent)
    if cut <= head:
        return messages
    summary = scaledown_client.summarize(
        SUMMARY_PROMPT + _rendered(messages[head:cut]), max_tokens=1000
    )
    if not summary:
        return messages
    note = {"role": "user", "content": SUMMARY_NOTE.format(summary=summary)}
    return [*messages[:head], note, *messages[cut:]]


def _cut(messages: list[dict], head: int, keep_recent: int) -> int:
    """Where the summary stops and the verbatim tail begins.

    Three rules, and each one is a shape the API refuses if it is broken. A
    call and its results are one unit, so the cut never lands between them. A
    card still waiting for the reader is ACTIVE — the model must know what it
    proposed and has not heard back about — so the cut moves back to the turn
    that drew it. Everything else older than the tail is summarised, a settled
    card included, and its outcome travels in the summary."""
    cut = min(max(head, len(messages) - keep_recent), len(messages) - 1)
    while cut > head and (
        messages[cut].get("role") == "tool" or messages[cut - 1].get("tool_calls")
    ):
        cut -= 1
    for start, end in _groups(messages):
        if start >= cut:
            break
        if _waiting(messages, start, end):
            cut = start
            break
    return cut


def _groups(messages: list[dict]) -> list[tuple[int, int]]:
    """The history as the units it may be cut between: one turn, or one turn
    with the results of the calls it ended on."""
    out: list[tuple[int, int]] = []
    i = 0
    while i < len(messages):
        start = i
        i += 1
        if messages[start].get("tool_calls"):
            while i < len(messages) and messages[i].get("role") == "tool":
                i += 1
        out.append((start, i))
    return out


def _waiting(messages: list[dict], start: int, end: int) -> bool:
    """Whether this unit holds a card the reader has not answered."""
    return any(_outcome(messages[i]) == "pending" for i in range(start, end))


def _outcome(message: dict) -> str | None:
    """The outcome a tool result carries when it is a card's, and None for
    every other result: a read tool answers with `ok` and no `outcome`."""
    if message.get("role") != "tool":
        return None
    try:
        body = json.loads(message.get("content") or "")
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    outcome = body.get("outcome")
    return outcome if isinstance(outcome, str) else None


def _rendered(messages: list[dict]) -> str:
    """The turns to be summarised, as text: what was said, what was called, and
    what came back. Nothing is dropped before the summarizer sees it — a card's
    outcome is in its result, and a figure the reader was given is in words."""
    lines: list[str] = []
    for message in messages:
        role = message.get("role")
        content = message.get("content") or ""
        calls = message.get("tool_calls") or ()
        if calls:
            asked = "; ".join(
                "{}({})".format(
                    (call.get("function") or {}).get("name"),
                    (call.get("function") or {}).get("arguments"),
                )
                for call in calls
            )
            lines.append(f"assistant: {content}\n[asked for tools: {asked}]")
        elif role == "tool":
            lines.append(f"tool result: {_clip(content)}")
        else:
            lines.append(f"{role}: {content}")
    return "\n\n".join(lines)


def _clip(text: str) -> str:
    if len(text) <= RENDERED_TOOL_LIMIT:
        return text
    return text[:RENDERED_TOOL_LIMIT] + " …"


# --- 2. The intent hint -------------------------------------------------------

# Three labels and not thirty: this chooses nothing by itself, and a hint whose
# answer a reader could not explain is worse than no hint. The rubrics are
# ScaleDown's own shape (`{"name", "rubric"}`), the one `classify` documents.
INTENT_LABELS = (
    {
        "name": "quick_answer",
        "rubric": (
            "A question answered from the picture already in the conversation, "
            "in a sentence or two: a figure, a date, what something is."
        ),
    },
    {
        "name": "full_analysis",
        "rubric": (
            "A question that needs reasoning across several records, a look-up "
            "or the analyzer: affordability, a comparison, whether something fits."
        ),
    },
    {
        "name": "card_action",
        "rubric": (
            "The person is answering or talking about a card the app has already "
            "proposed, rather than asking something new."
        ),
    },
)

INTENTS = frozenset(label["name"] for label in INTENT_LABELS)


def intent_hint(text: str) -> str | None:
    """One of `INTENTS` naming what the question looks like, or None.

    A hint and never a decision: the caller may use it to skip work it would
    otherwise do, and must answer exactly as it would without it when this
    returns None or a label it does not know."""
    question = (text or "").strip()
    if not question or not scaledown_client.enabled():
        return None
    return _label(scaledown_client.classify(question, INTENT_LABELS))


def _label(body: Any) -> str | None:
    """The label a classify answer names, if it names one of ours.

    `top_label` is what the forecaster reads and what the API returns; the
    other shapes are accepted because a task model is a network service and a
    key that moved is not a reason for the chat to break. Anything that is not
    a plain string in `INTENTS` is None."""
    label = _raw_label(body)
    return label if label in INTENTS else None


def _raw_label(body: Any) -> str | None:
    """The label a classify answer names, lower-cased, or None.

    The reading is shared by the intent hint (which knows three labels) and
    the card's side (which knows three others): one answer shape, two
    vocabularies, and a label outside the caller's vocabulary is its None."""
    if not isinstance(body, dict):
        return None
    raw = body.get("top_label")
    if raw is None:
        raw = body.get("label")
    if raw is None:
        listed = body.get("labels") or body.get("classifications")
        if isinstance(listed, list) and listed:
            first = listed[0]
            raw = first.get("label") if isinstance(first, dict) else first
    if not isinstance(raw, str):
        return None
    return raw.strip().lower() or None


# --- 3. The fields of a confirm card -----------------------------------------

# What the extractor is asked for, and the whole of what it may answer with:
# `additionalProperties` false, so a fifth field is a shape the caller can
# refuse rather than one it has to ignore.
CARD_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "amount": {"type": "string", "description": "The amount, digits and a decimal point only."},
        "ticker": {"type": "string", "description": "The instrument's symbol, as written."},
        "side": {"type": "string", "enum": ["buy", "sell"]},
        "date": {"type": "string", "description": "YYYY-MM-DD, only when the text says a day."},
    },
    "required": ["amount", "ticker", "side"],
    "additionalProperties": False,
}

CARD_EXTRACT_SYSTEM = (
    "Extract only what the person's own words say about one purchase or sale. "
    "Do not infer a ticker from a company name, do not invent a date, and do "
    "not compute an amount."
)

SIDES = frozenset({"buy", "sell"})

# What the classifier is asked when the extractor leaves `side` out, and the
# card's two sides in that vocabulary: long is a purchase, short is a sale,
# and flat is neither — a question, a description, or no side said at all.
# Flat is a label and not a third card side: a card states what the reader
# will do, and "nothing" is not a proposal.
SIDE_LABELS = (
    {
        "name": "long",
        "rubric": (
            "The person is buying: a purchase, an entry, or adding to a position."
        ),
    },
    {
        "name": "short",
        "rubric": (
            "The person is selling: a sale, an exit, or reducing or closing a position."
        ),
    },
    {
        "name": "flat",
        "rubric": (
            "Neither a purchase nor a sale: a question, a description, or no side stated."
        ),
    },
)

SIDES_BY_LABEL = {"long": "buy", "short": "sell"}

# A symbol as the app's catalogue writes them: letters, digits, and the dot and
# dash of a class share or a pair.
TICKER = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,14}$")

# The amount stays a string: this is a proposal for a card, and a float would
# round a figure the reader is about to confirm.
_AMOUNT = re.compile(r"^[0-9]+(\.[0-9]+)?$")


def card_fields(text: str) -> dict[str, str] | None:
    """What one question proposes for a confirm card, or None.

    The four fields the card shows, validated as a whole: an answer missing a
    field, carrying one the schema does not have, or holding a value the app
    would not accept is refused entire. It writes nothing — no record, no
    order, no card — and the reader still confirms what the card says."""
    question = (text or "").strip()
    if not question or not scaledown_client.enabled():
        return None
    found = scaledown_client.extract(question, CARD_SCHEMA, system=CARD_EXTRACT_SYSTEM)
    return _validated(_side_from_classifier(question, _fields(found)))


def _side_from_classifier(question: str, found: Any) -> Any:
    """`found` with the enum property filled in, when the extractor left it out.

    `sd_extract` routes an enum property to the classifier and does not return
    it among the entities (`_grouped`'s shortcut), so a purchase read whole
    from the text arrives with no side and the card would be refused every
    time. The classifier is asked the same question with the three labels the
    card's enum stands for; an answer outside them leaves the field missing
    and `_validated` refuses the card exactly as before.

    Only a MISSING side is filled. A side the extractor did state is never
    second-guessed: `_validated` accepts it or refuses the whole card, which is
    the strictness the proposal depends on. A card already missing its amount
    or its ticker is refused without a call — a side cannot make it valid.
    """
    if not isinstance(found, dict) or "side" in found:
        return found
    if not found.get("amount") or not found.get("ticker"):
        return found
    label = _raw_label(scaledown_client.classify(question, SIDE_LABELS))
    side = SIDES_BY_LABEL.get(label or "")
    return {**found, "side": side} if side else found


# `sd_extract` answers with an envelope, not with the flat object the schema
# asks for: `{"entities": [{"text", "type", ...}], "structured_result": ...}`
# (scaledown-report.md, §sd_extract). The flat shape is still accepted, because
# a stand-in in a test and a task model that changes its mind are both answers
# this function may be handed. These four keys are the envelope's; none is a
# card field, and an answer carrying any of them is read as an envelope.
_ENVELOPE = frozenset({"entities", "structured_result", "input_tokens", "ocr_text"})


def _fields(found: Any) -> Any:
    """The card's fields out of whichever shape the extractor answered with.

    `structured_result` is null for a flat schema like `CARD_SCHEMA` and filled
    for a nested one; when it is an object it is the answer, and `entities` is
    not consulted. Otherwise the entities are grouped by `type`, which is the
    property name the schema gave them."""
    if not isinstance(found, dict) or not found:
        return None
    if not _ENVELOPE.intersection(found):
        return found
    structured = found.get("structured_result")
    if isinstance(structured, dict) and structured:
        return structured
    return _grouped(found.get("entities"))


def _grouped(entities: Any) -> dict[str, str] | None:
    """`entities` as one value per `type`, or None.

    Two values for one field — two amounts, two tickers — is a sentence that
    does not name one purchase, so it is refused rather than one of them
    chosen. `shortcut: an enum property (side) is routed to the classifier
    upstream and arrives here absent; `card_fields` asks the classifier for it
    (SIDE_LABELS) and fills it before validation, so the gap is closed at the
    caller, not here`.
    """
    if not isinstance(entities, list):
        return None
    fields: dict[str, str] = {}
    for entity in entities:
        if not isinstance(entity, dict):
            return None
        name = entity.get("type")
        value = entity.get("text")
        if not isinstance(name, str) or not isinstance(value, str):
            return None
        if name in fields:
            return None
        fields[name] = value
    return fields


def _validated(found: Any) -> dict[str, str] | None:
    if not isinstance(found, dict) or not found:
        return None
    if set(found) - set(CARD_SCHEMA["properties"]):
        return None
    amount = _amount(found.get("amount"))
    ticker = _ticker(found.get("ticker"))
    side = found.get("side")
    if amount is None or ticker is None or side not in SIDES:
        return None
    fields = {"amount": amount, "ticker": ticker, "side": side}
    if "date" in found:
        day = _day(found["date"])
        if day is None:
            return None
        fields["date"] = day
    return fields


def _amount(value: Any) -> str | None:
    """A positive amount, as a plain decimal string. `True` is refused on
    purpose: it is an int in Python, and no card ever asked for one."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    text = str(value).strip()
    if not _AMOUNT.match(text):
        return None
    try:
        if Decimal(text) <= 0:
            return None
    except InvalidOperation:
        return None
    return text


def _ticker(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    symbol = value.strip().upper()
    return symbol if TICKER.match(symbol) else None


def _day(value: Any) -> str | None:
    """A day the app can store: the ISO date it reads everywhere else. A date
    that does not exist — 2026-13-45 — is refused by the parse itself."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        return None
