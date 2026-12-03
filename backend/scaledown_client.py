"""ScaleDown task-model client. Optional: without a key every call returns None
and the caller keeps its existing path.

The calls leave from `scaledown.gateway` now, and this module is the name its
callers already import: same functions, same wire formats, same "None means
behave exactly as before" rule. What the gateway adds — the answer cache, the
call log, the budget and the rails — applies to every one of them without the
caller knowing it exists.

`enabled()` is the one name not re-exported, because it is not a task model:
it answers "is a key here right now". It asks the process's gateway, which
reads `SCALEDOWN_API_KEY` on every call (`Gateway.sync_key`), so the guard and
the call it guards cannot disagree — a key exported after the process started
is used by the next call without a restart, and a key removed turns the desk
off on the next one.
"""

from __future__ import annotations

from scaledown import (
    BASE_URL,
    MODELS,
    Gateway,
    aclassify,
    acompress,
    aextract,
    asummarize,
    atoolcall,
    classify,
    compress,
    default,
    extract,
    from_env,
    summarize,
    toolcall,
)


def enabled() -> bool:
    """Whether `SCALEDOWN_API_KEY` is set right now.

    Read per call, as it always was: `backend/.env` is loaded at import, a test
    sets it for one test, and neither is a reason to have decided at build.
    """
    return default().enabled


__all__ = [
    "BASE_URL",
    "MODELS",
    "Gateway",
    "aclassify",
    "acompress",
    "aextract",
    "asummarize",
    "atoolcall",
    "classify",
    "compress",
    "default",
    "enabled",
    "extract",
    "from_env",
    "summarize",
    "toolcall",
]
