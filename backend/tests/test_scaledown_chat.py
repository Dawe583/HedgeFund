"""ScaleDown, inside the chat: compaction, an intent hint, and a card's fields.

Three optional capabilities, and every test here passes with no key. The rule
the whole file is built around is the one the client already keeps: a call
that has no key, or that fails, returns None, and the chat behaves exactly as
it did before ScaleDown existed. So each capability is tested twice — once
with the key absent (the original path, untouched) and once with a fake in
place — and the fallback is asserted by identity, not by length: the history a
failed summary leaves behind is the very list `_wire` produced.

The fakes replace `scaledown_client.summarize/classify/extract` themselves,
which is the boundary the app calls through, and the real client is never
reached: `SCALEDOWN_API_KEY` is deleted for every test here, whatever the
reader's environment holds.
"""

from __future__ import annotations

import pytest

import scaledown_client
from app import advisor, chat, crud, models, schemas, scaledown_chat, tools
from app.database import SessionLocal
from scaledown import gateway as gateway_mod
from scaledown.cache import Cache
from scaledown.metrics import Metrics

KEY = "test-key-not-real"


@pytest.fixture(autouse=True)
def _no_scaledown_key(monkeypatch):
    """No test in this file may reach the real API, whatever is exported.

    conftest deletes OPENROUTER_API_KEY for the same reason and does not know
    this one; a key left in the environment would turn every compaction test
    into a real call to a paid endpoint."""
    monkeypatch.delenv("SCALEDOWN_API_KEY", raising=False)


@pytest.fixture(autouse=True)
def _no_real_transport(tmp_path, monkeypatch):
    """The floor under the fakes: a call this file did not fake answers None
    from a scratch gateway instead of reaching a paid endpoint."""
    db = tmp_path / "gateway.db"
    monkeypatch.setattr(
        gateway_mod,
        "_DEFAULT",
        gateway_mod.Gateway(
            api_key=None, cache=Cache(db), metrics=Metrics(db), follows_env=True
        ),
    )
    monkeypatch.setattr(gateway_mod, "_post", _refuse("gateway._post"))


def _with_key(monkeypatch):
    monkeypatch.setenv("SCALEDOWN_API_KEY", KEY)


def _conversation(db, turns: int) -> models.ChatConversation:
    """A conversation of `turns` question/answer pairs, each answer plain
    words: the wire shape a real one has, without tools in the way."""
    conv = crud.create_chat_conversation(db)
    for n in range(turns):
        crud.append_chat_message(db, conv, "user", [{"kind": "text", "text": f"question {n}"}])
        crud.append_chat_message(
            db, conv, "assistant", [{"kind": "text", "text": f"answer {n}"}], status="done"
        )
    return conv


def _card(conv, db, *, outcome: str, question: str = "sposta 100 sul conto") -> str:
    """One stored turn that proposed a card, answered as `outcome`, and the id
    its call carries. The block is the shape `tools.answer` stores."""
    call_id = f"call_{len(conv.messages)}"
    crud.append_chat_message(db, conv, "user", [{"kind": "text", "text": question}])
    crud.append_chat_message(
        db,
        conv,
        "assistant",
        [
            {
                "kind": "card",
                "card_id": f"card_{call_id}",
                "call_id": call_id,
                "tool": "write_flow",
                "title": "Change an amount",
                "arguments": {"amount": 100},
                "outcome": outcome,
            }
        ],
        status="done",
    )
    return call_id


def _asked(conv) -> list[dict]:
    """The conversation's turns as the model would read them with nothing
    summarised: what `_messages` puts after the picture and its
    acknowledgement."""
    return chat._wire(conv.messages)


def _call_ids(messages: list[dict]) -> set[str]:
    ids = set()
    for m in messages:
        for call in m.get("tool_calls") or ():
            ids.add(call["id"])
        if m.get("role") == "tool":
            ids.add(m["tool_call_id"])
    return ids


# --- 1. History compaction ----------------------------------------------------


def test_without_a_key_the_history_is_the_history(monkeypatch):
    """The path the app had before ScaleDown: every turn, no summary, and no
    call attempted. A conversation that is long changes nothing."""
    with SessionLocal() as db:
        conv = _conversation(db, 30)
        monkeypatch.setattr(
            scaledown_client, "summarize", _refuse("summarize"), raising=True
        )
        built = chat._messages(db, conv)
        full = _asked(conv)

    assert len(built) == 2 + 60
    assert built[0]["content"].startswith("Here is my complete financial picture")
    assert built[2:] == full
    assert built[-1]["content"].startswith("answer 29")


def test_a_short_conversation_is_never_summarised(monkeypatch):
    """Long means long. One summarize call per turn on every conversation
    would be a cost paid for a history that already fits."""
    _with_key(monkeypatch)
    monkeypatch.setattr(scaledown_client, "summarize", _refuse("summarize"), raising=True)
    with SessionLocal() as db:
        conv = _conversation(db, 5)
        built = chat._messages(db, conv)

    assert len(built) == 2 + 10


def test_a_long_history_becomes_a_summary_and_the_recent_turns(monkeypatch):
    """Older turns are replaced by one summary, the picture and its
    acknowledgement are untouched, and the newest turns travel word for word —
    which is what the question being answered needs."""
    _with_key(monkeypatch)
    seen: list[str] = []

    def fake(text: str, *, max_tokens: int = 1000) -> str:
        seen.append(text)
        return "They asked thirty things about their money."

    monkeypatch.setattr(scaledown_client, "summarize", fake)
    with SessionLocal() as db:
        conv = _conversation(db, 30)
        built = chat._messages(db, conv)
        full = _asked(conv)

    assert seen, "a long history must reach the summarizer"
    assert "question 0" in seen[0] and "question 29" not in seen[0]
    assert len(built) < len(full)
    assert "They asked thirty things about their money." in built[2]["content"]
    # The newest turns travel word for word, and no turn is invented: what is
    # left of the history is the tail, unchanged.
    assert built[-1] == full[-1]
    assert built[-3:] == full[-3:]
    assert built[3:] == full[len(full) - (len(built) - 3):]


def test_a_failed_summary_leaves_the_history_exactly_as_it_was(monkeypatch):
    """None is the client's answer for a missing key and for a failure alike,
    and both must land on the same path: the history unchanged."""
    _with_key(monkeypatch)
    monkeypatch.setattr(scaledown_client, "summarize", lambda text, **kw: None)
    with SessionLocal() as db:
        conv = _conversation(db, 30)
        built = chat._messages(db, conv)
        full = _asked(conv)

    assert built[2:] == full, "the history is what it was, turn for turn"


def test_a_card_and_its_call_are_never_split_or_lost(monkeypatch):
    """A card still waiting for the reader is active: it stays, and its call
    goes with it. A tool turn whose call was summarised away is a conversation
    the API refuses, so the cut never lands inside a call/result pair."""
    _with_key(monkeypatch)
    monkeypatch.setattr(scaledown_client, "summarize", lambda text, **kw: "Earlier: many things.")
    with SessionLocal() as db:
        conv = _conversation(db, 10)
        pending = _card(conv, db, outcome="pending")
        for n in range(10, 25):
            crud.append_chat_message(
                db, conv, "user", [{"kind": "text", "text": f"question {n}"}]
            )
            crud.append_chat_message(
                db, conv, "assistant", [{"kind": "text", "text": f"answer {n}"}], status="done"
            )
        built = chat._messages(db, conv)

    assert pending in _call_ids(built), "the waiting card must survive, verbatim"
    unanswered: list[str] = []
    for message in built:
        unanswered.extend(call["id"] for call in message.get("tool_calls") or ())
        if message.get("role") == "tool":
            assert message["tool_call_id"] in unanswered, "a tool turn must answer a call before it"
            unanswered.remove(message["tool_call_id"])
    assert not unanswered, "every call the history keeps must carry its answer"


def test_a_decided_card_in_the_older_part_is_summarised_not_dropped(monkeypatch):
    """A card the reader settled long ago is older than the tail, and the
    summary is told what became of it — a later answer must not re-propose
    what was already confirmed."""
    _with_key(monkeypatch)
    seen: list[str] = []
    monkeypatch.setattr(
        scaledown_client, "summarize", lambda text, **kw: (seen.append(text), "Earlier: a card.")[1]
    )
    with SessionLocal() as db:
        conv = _conversation(db, 5)
        settled = _card(conv, db, outcome="confirmed")
        for n in range(5, 30):
            crud.append_chat_message(
                db, conv, "user", [{"kind": "text", "text": f"question {n}"}]
            )
            crud.append_chat_message(
                db, conv, "assistant", [{"kind": "text", "text": f"answer {n}"}], status="done"
            )
        built = chat._messages(db, conv)

    assert settled not in _call_ids(built), "the tail is what stays verbatim"
    assert "confirmed" in seen[0]


def test_compaction_leaves_the_cache_markers_inside_the_history(monkeypatch):
    """`_kept_prefixes` reads indices off whatever list it is given, and a
    marker past the end of a request is a refusal from the provider. The
    compacted list must still be a list those indices are valid in."""
    _with_key(monkeypatch)
    monkeypatch.setattr(scaledown_client, "summarize", lambda text, **kw: "Earlier: many things.")
    with SessionLocal() as db:
        conv = _conversation(db, 30)
        built = chat._messages(db, conv)

    kept = chat._kept_prefixes(built)
    assert kept
    assert all(0 <= i < len(built) for i in kept)
    assert len(kept) <= 4, "Anthropic refuses a request with more than four markers"


# --- 1b. The compaction itself, without a conversation -----------------------
#
# The tests above drive `compact_history` the way the app does, through
# `chat._messages`. These drive it directly, because the properties it promises
# are properties of the list it returns: the head verbatim, the tail verbatim,
# a cut that never lands inside a call and its results, and the very same list
# when there is nothing to do — asserted by identity, which is the only way to
# say "untouched" rather than "equal".


def _wire_turns(count: int) -> list[dict]:
    """`count` question/answer pairs in the wire shape `chat._wire` gives."""
    turns: list[dict] = []
    for n in range(count):
        turns.append({"role": "user", "content": f"question {n}"})
        turns.append({"role": "assistant", "content": f"answer {n}"})
    return turns


def _call(call_id: str) -> dict:
    """An assistant turn that ended on a tool call, as the wire carries it."""
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": call_id, "function": {"name": "read_analysis", "arguments": "{}"}}],
    }


def _result(call_id: str, body: str) -> dict:
    return {"role": "tool", "tool_call_id": call_id, "content": body}


def _compacted(monkeypatch, messages: list[dict], summary: str = "Earlier: many things.", **bounds):
    """`compact_history` over a fake summarizer, and what it was asked."""
    _with_key(monkeypatch)
    seen: list[str] = []

    def fake(text: str, *, max_tokens: int = 1000) -> str:
        seen.append(text)
        return summary

    monkeypatch.setattr(scaledown_client, "summarize", fake)
    return scaledown_chat.compact_history(messages, **bounds), seen


def test_compaction_keeps_the_head_and_the_newest_turns_word_for_word(monkeypatch):
    """The bounds are the promise: two messages of head, one note, and no more
    than `KEEP_RECENT` of the tail — with the head and the tail unchanged."""
    messages = _wire_turns(30)

    built, _ = _compacted(monkeypatch, messages)

    assert built[:2] == messages[:2], "the picture and its acknowledgement are never touched"
    assert built[2]["role"] == "user"
    assert built[2]["content"].startswith("THE APP'S NOTE, NOT THE READER'S.")
    assert "Earlier: many things." in built[2]["content"]
    assert built[3:] == messages[-scaledown_chat.KEEP_RECENT :]
    assert len(built) == 2 + 1 + scaledown_chat.KEEP_RECENT


def test_the_summariser_sees_the_older_turns_and_nothing_else(monkeypatch):
    """Not the head (the picture is already large and is not summarised into
    itself) and not the tail (which travels verbatim, so summarising it would
    say everything twice)."""
    messages = _wire_turns(30)

    _, seen = _compacted(monkeypatch, messages)

    assert seen[0].startswith(scaledown_chat.SUMMARY_PROMPT)
    assert "question 1" in seen[0] and "answer 24" in seen[0]
    assert "question 25" not in seen[0], "the tail is not summarised"
    assert "question 0" not in seen[0], "the head is not summarised"


@pytest.mark.parametrize("count", [0, 1, 20])
def test_a_history_inside_the_bound_is_the_same_list_and_no_call(monkeypatch, count):
    """At or below `COMPACT_AFTER` there is nothing to save and no call to pay
    for. Identity, not equality: the caller keeps the list it built."""
    messages = _wire_turns(count)
    _with_key(monkeypatch)
    monkeypatch.setattr(scaledown_client, "summarize", _refuse("summarize", raised=AssertionError))

    assert scaledown_chat.compact_history(messages) is messages


def test_without_a_key_the_list_is_the_one_it_was_given(monkeypatch):
    """The path the app had before ScaleDown existed, asserted by identity."""
    messages = _wire_turns(30)
    monkeypatch.setattr(scaledown_client, "summarize", _refuse("summarize", raised=AssertionError))

    assert scaledown_chat.compact_history(messages) is messages


def test_a_summary_that_did_not_come_back_is_the_same_list(monkeypatch):
    """None is the client's answer for a failure and for a missing key alike,
    and both land here: the history unchanged, not a note with nothing in it."""
    messages = _wire_turns(30)
    _with_key(monkeypatch)
    monkeypatch.setattr(scaledown_client, "summarize", lambda text, **kw: None)

    assert scaledown_chat.compact_history(messages) is messages


def test_the_cut_never_lands_between_a_call_and_its_result(monkeypatch):
    """A tool result whose call was summarised away is a request the API
    refuses, so the cut moves back to the turn that made the call."""
    messages = _wire_turns(30)
    messages[49] = _call("call_49")
    messages[50] = _result("call_49", '{"ok": true}')
    naive = len(messages) - scaledown_chat.KEEP_RECENT
    assert messages[naive]["role"] == "tool", "a cut at the bound alone would split the pair"

    built, _ = _compacted(monkeypatch, messages)

    assert built[3:] == messages[49:], "the pair travels whole, at the head of the tail"
    assert built[3] == messages[49] and built[4] == messages[50]
    assert "call_49" in _call_ids(built)


def test_a_card_still_waiting_for_the_reader_moves_the_cut_back(monkeypatch):
    """A pending card is ACTIVE: the model must know what it proposed and has
    not heard back about, so it is never summarised away."""
    messages = _wire_turns(30)
    messages[20] = _call("card_20")
    messages[21] = _result("card_20", '{"outcome": "pending"}')

    built, seen = _compacted(monkeypatch, messages)

    assert built[3:] == messages[20:], "the cut moved back to the turn that drew the card"
    assert "card_20" in _call_ids(built)
    assert "card_20" not in seen[0], "a waiting card is not summarised"


def test_a_settled_card_is_summarised_with_its_outcome(monkeypatch):
    """A card the reader answered long ago is older than the tail, and the
    summary is told what became of it — a later answer must not re-propose it."""
    messages = _wire_turns(30)
    messages[20] = _call("card_20")
    messages[21] = _result("card_20", '{"outcome": "confirmed"}')

    built, seen = _compacted(monkeypatch, messages)

    assert built[3:] == messages[-scaledown_chat.KEEP_RECENT :]
    assert "card_20" not in _call_ids(built)
    assert "confirmed" in seen[0]


def test_the_bounds_are_the_callers_not_the_module_constants(monkeypatch):
    """`chat._messages` passes the head it built; a caller with another shape
    passes another head. The bounds are honoured as given."""
    messages = _wire_turns(30)

    built, _ = _compacted(monkeypatch, messages, head=4, keep_recent=4, compact_after=20)

    assert built[:4] == messages[:4]
    assert built[5:] == messages[-4:]
    assert len(built) == 4 + 1 + 4


def test_a_long_tool_result_is_clipped_in_the_summary_not_dropped(monkeypatch):
    """The summary is written from this text alone, so a long result travels
    clipped with an ellipsis rather than vanishing from the record."""
    messages = _wire_turns(30)
    messages[5] = _result("call_5", "x" * (scaledown_chat.RENDERED_TOOL_LIMIT + 500))

    _, seen = _compacted(monkeypatch, messages)

    assert "x" * scaledown_chat.RENDERED_TOOL_LIMIT + " …" in seen[0]
    assert "x" * (scaledown_chat.RENDERED_TOOL_LIMIT + 1) not in seen[0]


# --- 2. The intent hint -------------------------------------------------------


def test_no_key_means_no_hint_and_no_call(monkeypatch):
    monkeypatch.setattr(scaledown_client, "classify", _refuse("classify"), raising=True)
    assert scaledown_chat.intent_hint("quanto ho sul conto?") is None


def test_the_hint_is_the_label_it_was_given(monkeypatch):
    """ScaleDown answers `top_label`, which is what the forecaster reads too."""
    _with_key(monkeypatch)
    asked: list[tuple] = []

    def fake(text, labels, *, multi_label=False):
        asked.append((text, labels))
        return {"top_label": "quick_answer"}

    monkeypatch.setattr(scaledown_client, "classify", fake)
    assert scaledown_chat.intent_hint("quanto ho sul conto?") == "quick_answer"
    text, labels = asked[0]
    assert text == "quanto ho sul conto?"
    assert {label["name"] for label in labels} == {"quick_answer", "full_analysis", "card_action"}
    assert all(label["rubric"].strip() for label in labels)


@pytest.mark.parametrize(
    "answer",
    [
        None,
        {},
        {"top_label": None},
        {"top_label": ""},
        {"top_label": "chit_chat"},
        {"top_label": ["quick_answer"]},
        {"top_label": {"name": "quick_answer"}},
        {"label": "something_else"},
    ],
)
def test_an_unknown_or_missing_label_is_no_hint(monkeypatch, answer):
    """A label the app does not know is the same as no label: the hint is an
    optimization and nothing may branch on a string it did not choose."""
    _with_key(monkeypatch)
    monkeypatch.setattr(scaledown_client, "classify", lambda *a, **kw: answer)
    assert scaledown_chat.intent_hint("ciao") is None


def test_a_turn_carries_the_hint_and_answers_the_same_either_way(monkeypatch):
    """The hint rides along on the prepared turn. It changes nothing about the
    answer: with no key, with an unknown label and with a known one, the same
    question produces the same events."""

    def _fake_stream(monkeypatch):
        def fake(system, messages, model=None, tools=None, cache_at=None, kept_to=None):
            yield ("text", "You have 1,000 on the account.")

        monkeypatch.setattr(advisor, "stream_llm", fake)

    def _asked_and_answered() -> tuple[str | None, list[str]]:
        with SessionLocal() as db:
            turn = chat.prepare(db, schemas.ChatRequest(content="quanto ho sul conto?"))
        # Outside the session that built it: the answer is stored in a session
        # of its own, and a read transaction still open here would hold the
        # write lock this suite runs SQLite under.
        return turn.intent, [event.kind for event in chat.stream(turn)]

    _fake_stream(monkeypatch)
    hintless, without_key = _asked_and_answered()

    _with_key(monkeypatch)
    monkeypatch.setattr(scaledown_client, "classify", lambda *a, **kw: {"top_label": "chit_chat"})
    unknown, with_unknown = _asked_and_answered()

    monkeypatch.setattr(
        scaledown_client, "classify", lambda *a, **kw: {"top_label": "full_analysis"}
    )
    hint, with_hint = _asked_and_answered()

    assert hintless is None and unknown is None
    assert hint == "full_analysis"
    assert without_key == with_unknown == with_hint == ["start", "delta", "done"]


def test_answering_a_card_asks_no_intent(monkeypatch):
    """A turn that answers a card is a card action by construction, and the
    reader is waiting on a write that has already been decided: no hint is
    worth a network call in front of it."""
    _with_key(monkeypatch)
    monkeypatch.setattr(scaledown_client, "classify", _refuse("classify", raised=AssertionError))
    with SessionLocal() as db:
        conv = _conversation(db, 1)
        call_id = _card(conv, db, outcome="pending")
        turn = chat.resume(db, f"card_{call_id}", schemas.ChatCardDecision(decision="reject"))

    assert turn.intent is None


# --- 3. The fields of a confirm card -----------------------------------------

GOOD = {"amount": "1500.00", "ticker": "aapl", "side": "buy", "date": "2026-03-02"}


def _extract_returning(monkeypatch, value):
    _with_key(monkeypatch)
    seen: list[tuple] = []

    def fake(text, schema, *, system=None):
        seen.append((text, schema, system))
        return value

    monkeypatch.setattr(scaledown_client, "extract", fake)
    return seen


def test_the_fields_a_question_names_come_back_validated(monkeypatch):
    """A proposal for the confirm card, in the app's own spelling: the ticker
    uppercased, the side one of the two, the amount a decimal string."""
    seen = _extract_returning(monkeypatch, GOOD)
    got = scaledown_chat.card_fields("compra 1500 di aapl il 2 marzo")

    assert got == {
        "amount": "1500.00",
        "ticker": "AAPL",
        "side": "buy",
        "date": "2026-03-02",
    }
    text, schema, system = seen[0]
    assert text == "compra 1500 di aapl il 2 marzo"
    assert set(schema["properties"]) == {"amount", "ticker", "side", "date"}
    assert schema["properties"]["side"]["enum"] == ["buy", "sell"]
    assert system, "the extractor is told to take only what the text says"


def _entity(text: str, kind: str) -> dict:
    """One entity as `sd_extract` really returns it (scaledown-report.md):
    `type` is the schema's property name, `text` the value it read."""
    return {"text": text, "type": kind, "confidence": 0.98, "start": 0, "end": 1, "context": ""}


def _envelope(*entities: dict, structured=None) -> dict:
    """The extractor's real reply: an envelope around `entities`, not the flat
    object `CARD_SCHEMA` asks for. `input_tokens` and `ocr_text` ride along."""
    return {
        "entities": list(entities),
        "structured_result": structured,
        "input_tokens": 229,
        "ocr_text": None,
    }


def test_the_real_extract_envelope_is_read_into_the_card_fields(monkeypatch):
    """The wire answer is `{entities: [...], structured_result: ...}`, and the
    fields are in `entities`, grouped by `type`. Reading it as a flat object
    would refuse every real answer and the card would never fill."""
    _extract_returning(
        monkeypatch,
        _envelope(
            _entity("1500.00", "amount"),
            _entity("aapl", "ticker"),
            _entity("buy", "side"),
            _entity("2026-03-02", "date"),
        ),
    )

    assert scaledown_chat.card_fields("compra 1500 di aapl il 2 marzo") == {
        "amount": "1500.00",
        "ticker": "AAPL",
        "side": "buy",
        "date": "2026-03-02",
    }


def test_a_nested_structured_result_is_the_card_when_the_envelope_carries_one(monkeypatch):
    """`structured_result` is null for flat fields and filled for nested ones;
    when it is an object, it is the answer and `entities` is not consulted."""
    _extract_returning(
        monkeypatch,
        _envelope(
            _entity("ignored", "amount"),
            structured={"amount": "1500", "ticker": "AAPL", "side": "sell"},
        ),
    )

    assert scaledown_chat.card_fields("vendi 1500 di aapl") == {
        "amount": "1500",
        "ticker": "AAPL",
        "side": "sell",
    }


@pytest.mark.parametrize(
    "answer",
    [
        # Two amounts, two tickers, or the same field twice: one card cannot
        # say which the reader meant, so none of them is proposed.
        _envelope(_entity("1500", "amount"), _entity("2000", "amount"), _entity("AAPL", "ticker"), _entity("buy", "side")),
        _envelope(_entity("1500", "amount"), _entity("AAPL", "ticker"), _entity("MSFT", "ticker"), _entity("buy", "side")),
        # A field the card does not have, exactly as with the flat shape.
        _envelope(_entity("1500", "amount"), _entity("AAPL", "ticker"), _entity("buy", "side"), _entity("Alice", "Name")),
        # The envelope's own keys are not card fields.
        {"entities": [], "structured_result": None},
        {"entities": "amount=1500"},
        {"entities": [{"type": "amount"}, _entity("AAPL", "ticker"), _entity("buy", "side")]},
        {"entities": ["1500"]},
    ],
)
def test_an_envelope_that_does_not_make_one_valid_card_is_none(monkeypatch, answer):
    _extract_returning(monkeypatch, answer)
    assert scaledown_chat.card_fields("compra qualcosa") is None


@pytest.mark.parametrize(
    "answer",
    [
        None,
        [],
        "AAPL",
        {},
        {"amount": "1500", "ticker": "AAPL", "side": "hold"},
        {"amount": "1500", "ticker": "", "side": "buy"},
        {"amount": "-1500", "ticker": "AAPL", "side": "buy"},
        {"amount": "a lot", "ticker": "AAPL", "side": "buy"},
        {"amount": True, "ticker": "AAPL", "side": "buy"},
        {"amount": "1500", "ticker": "AAPL", "side": "buy", "date": "2 March 2026"},
        {"amount": "1500", "ticker": "AAPL", "side": "buy", "date": "2026-13-45"},
        {"amount": "1500", "ticker": "AAPL", "side": "buy", "date": 20260302},
        {"amount": "1500", "ticker": "AA PL", "side": "buy"},
        {"amount": "1500", "ticker": "AAPL", "side": "buy", "quantity": 3},
        {"ticker": "AAPL", "side": "buy"},
    ],
)
def test_an_invalid_extraction_is_none(monkeypatch, answer):
    """Every shape that is not exactly the four fields, valid, is refused
    whole. A half-read card would be a purchase the reader never asked for."""
    _extract_returning(monkeypatch, answer)
    assert scaledown_chat.card_fields("compra qualcosa") is None


def test_no_key_means_no_fields_and_no_call(monkeypatch):
    monkeypatch.setattr(scaledown_client, "extract", _refuse("extract"), raising=True)
    assert scaledown_chat.card_fields("compra 1500 di aapl") is None


def test_proposing_the_fields_writes_nothing(monkeypatch):
    """It is a proposal for a card, not a trade: nothing on record moves, no
    order exists, and the module holds no writer to reach one with."""
    _extract_returning(monkeypatch, GOOD)
    with SessionLocal() as db:
        conv = _conversation(db, 1)
        before = [(m.role, m.blocks) for m in conv.messages]
        registry = dict(tools.REGISTRY)
        assert scaledown_chat.card_fields("compra 1500 di aapl") is not None
        db.expire_all()
        after = [(m.role, m.blocks) for m in crud.get_chat_conversation(db, conv.id).messages]

    assert after == before
    assert tools.REGISTRY == registry
    assert not hasattr(scaledown_chat, "crud"), "the module that reads a question must not write"


# --- 4. The side the extractor leaves to the classifier ----------------------

# `sd_extract` routes an enum property to the classifier, so a real answer
# arrives without `side` (`_grouped`'s shortcut). These tests pin the repair:
# the classifier is asked for long/short/flat, the card takes buy/sell, and
# everything else still refuses the card whole.

_AMOUNT_AND_TICKER = _envelope(
    _entity("1500.00", "amount"), _entity("aapl", "ticker")
)


def _side_classifier(monkeypatch, answer, *, raised=None):
    """A stand-in for the classifier, and the record of what it was asked."""
    _with_key(monkeypatch)
    seen: list[tuple] = []

    def fake(text, labels, *, multi_label=False):
        if raised is not None:
            raise raised
        seen.append((text, labels))
        return answer

    monkeypatch.setattr(scaledown_client, "classify", fake)
    return seen


def test_a_purchase_the_extractor_left_side_out_of_is_classified(monkeypatch):
    """Without this, every real answer would arrive with no side and the card
    would be refused every time."""
    _extract_returning(monkeypatch, _AMOUNT_AND_TICKER)
    seen = _side_classifier(monkeypatch, {"top_label": "long"})

    assert scaledown_chat.card_fields("compra 1500 di aapl") == {
        "amount": "1500.00",
        "ticker": "AAPL",
        "side": "buy",
    }
    text, labels = seen[0]
    assert text == "compra 1500 di aapl"
    assert {label["name"] for label in labels} == {"long", "short", "flat"}
    assert all(label["rubric"].strip() for label in labels)


def test_a_sale_the_extractor_left_side_out_of_is_sell(monkeypatch):
    _extract_returning(monkeypatch, _AMOUNT_AND_TICKER)
    _side_classifier(monkeypatch, {"top_label": "short"})

    assert scaledown_chat.card_fields("vendi 1500 di aapl")["side"] == "sell"


@pytest.mark.parametrize(
    "answer",
    [
        None,
        {},
        {"top_label": None},
        {"top_label": ""},
        {"top_label": "flat"},
        {"top_label": "maybe"},
        {"top_label": ["long"]},
        {"label": "something_else"},
    ],
)
def test_a_side_the_classifier_does_not_name_is_refused(monkeypatch, answer):
    """Flat is a label and not a third side: a card states what the reader will
    do, and "nothing" is not a proposal."""
    _extract_returning(monkeypatch, _AMOUNT_AND_TICKER)
    _side_classifier(monkeypatch, answer)

    assert scaledown_chat.card_fields("parlami di aapl") is None


def test_a_side_the_extractor_did_name_is_not_second_guessed(monkeypatch):
    """Strictness is the point: the extractor's own side is validated, not
    replaced by whatever the classifier would have said."""
    _extract_returning(
        monkeypatch,
        _envelope(_entity("1500", "amount"), _entity("AAPL", "ticker"), _entity("buy", "side")),
    )
    _side_classifier(monkeypatch, {"top_label": "short"}, raised=AssertionError)

    assert scaledown_chat.card_fields("compra 1500 di aapl")["side"] == "buy"


def test_an_invalid_side_the_extractor_did_name_is_still_refused(monkeypatch):
    _extract_returning(monkeypatch, {"amount": "1500", "ticker": "AAPL", "side": "hold"})
    _side_classifier(monkeypatch, {"top_label": "long"}, raised=AssertionError)

    assert scaledown_chat.card_fields("compra 1500 di aapl") is None


def test_a_card_missing_its_identity_asks_the_classifier_nothing(monkeypatch):
    """No amount or no ticker is already a refusal, and a side cannot make it
    valid: a network call in front of a refusal is a cost with no answer."""
    _extract_returning(monkeypatch, _envelope(_entity("aapl", "ticker")))
    _side_classifier(monkeypatch, {"top_label": "long"}, raised=AssertionError)

    assert scaledown_chat.card_fields("compra aapl") is None


def test_no_key_means_no_side_and_no_classify(monkeypatch):
    monkeypatch.setattr(scaledown_client, "classify", _refuse("classify"), raising=True)
    monkeypatch.setattr(scaledown_client, "extract", _refuse("extract"), raising=True)
    assert scaledown_chat.card_fields("compra 1500 di aapl") is None


def _refuse(name: str, *, raised=AssertionError):
    """A stand-in that fails the test if the app calls it at all."""

    def refuse(*args, **kwargs):
        raise raised(f"scaledown_client.{name} was called with no key set")

    return refuse
