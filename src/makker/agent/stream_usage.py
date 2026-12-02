"""Add up a streamed reply's token details instead of keeping the last chunk's.

langchain-core's stream bridge (``language_models._compat_bridge``) assembles the
reply each agent turn records. Its ``_accumulate_usage`` sums the chunks' token
counts but merges their detail dicts (``input_token_details``,
``output_token_details``) with ``dict.update``, so the last chunk's values win.
Gemini reports usage on more than one chunk, as deltas, and the later chunks
carry ``cache_read: 0`` and ``reasoning: 0``: its cache reads and thinking tokens
were recorded as 0, and the eval priced cached input as uncached. Summing the
details the way ``add_usage`` does (what ``AIMessageChunk.__add__`` uses) gives
the right totals; a provider that reports usage on one chunk is unaffected.
Remove this shim when the bridge sums the details itself (a canary test says when).
"""

from __future__ import annotations

from typing import Any

from langchain_core.language_models import _compat_bridge
from langchain_core.messages.ai import add_usage

# Marks the installed replacement so installation is idempotent.
_PATCH_FLAG = "_makker_summed_usage"


def enable_summed_stream_usage() -> None:
    """Make the stream bridge add up usage details across chunks. Idempotent."""
    original = _compat_bridge._accumulate_usage
    if getattr(original, _PATCH_FLAG, False):
        return

    def accumulate_usage(current: Any, delta: Any) -> Any:
        return add_usage(current, delta)

    accumulate_usage.__wrapped__ = original  # type: ignore[attr-defined]
    setattr(accumulate_usage, _PATCH_FLAG, True)
    # The bridge looks the name up at call time, so this reaches every stream.
    _compat_bridge._accumulate_usage = accumulate_usage
