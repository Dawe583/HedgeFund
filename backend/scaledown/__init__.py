"""ScaleDown's task models behind one gateway.

`gateway` is the only door a request leaves by; `cache`, `metrics`, `budget`
and `ratelimit` are what it keeps around the call. Import the model functions
from here — `from scaledown import summarize` — and the cache, the call log
and the safety rails apply without the caller knowing they exist.
"""

from scaledown.gateway import (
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
    enabled,
    extract,
    from_env,
    summarize,
    toolcall,
)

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
