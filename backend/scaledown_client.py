"""ScaleDown task-model client. Optional: without a key every call returns None
and the caller keeps its existing path.

The calls leave from `scaledown.gateway` now, and this module is the name its
callers already import: same functions, same wire formats, same "None means
behave exactly as before" rule. What the gateway adds — the answer cache, the
call log, the budget and the rails — applies to every one of them without the
caller knowing it exists.

`enabled()` is the one name not re-exported, and the reason is the difference
between the two: the gateway reads its key once, when the process builds it,
while this answered the environment at every call. A caller guarding a call
asks "is a key here", so the old reading is kept. The gap between the two is
one-way and safe: a key exported after the gateway was built reads as enabled
here and the call returns None, which is the fallback every caller already
has. `shortcut: one gateway per process, so a key exported after the first
call needs a restart; upgrade when a desk must pick one up live`.
"""

from __future__ import annotations

import os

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
    sets it for one test, and neither is a reason to have decided at build."""
    return bool((os.environ.get("SCALEDOWN_API_KEY") or "").strip())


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
