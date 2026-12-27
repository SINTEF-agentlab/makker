"""Try a model call again when the provider refused it for its rate limit, and say so."""

from __future__ import annotations

import asyncio
import random
from typing import Any

from langchain.agents.middleware.types import AgentMiddleware

from makker.agent.turns import TurnNote
from makker.trace.subagents import subagent_listener

# A rate limit is per minute at most providers, and OpenRouter's client does not
# retry one at all: the seconds to wait before each new try, before the turn fails.
_WAITS = (10.0, 20.0, 40.0, 60.0)
# OpenAI's 429 for an account without credit, which waiting does not change.
_NO_CREDIT = "insufficient_quota"


def rate_limited(exc: BaseException) -> bool:
    """Whether a model call failed on the provider's rate limit (HTTP 429)."""
    codes = {
        getattr(error, name, None)
        for error in (exc, exc.__cause__)
        for name in ("status_code", "code")
    }
    return 429 in codes and _NO_CREDIT not in codes


class RateLimitRetryMiddleware(AgentMiddleware):
    """Wait and try again on a rate limit; any other error fails as before."""

    async def awrap_model_call(self, request: Any, handler: Any) -> Any:
        for wait in _WAITS:
            try:
                return await handler(request)
            except Exception as exc:
                if not rate_limited(exc):
                    raise
            wait *= random.uniform(0.75, 1.25)  # so that parallel sessions spread out
            note = f"The provider's rate limit is reached. Trying again in {wait:.0f} s."
            # A subagent's own stream goes nowhere: it says so on the agent's.
            tell = subagent_listener.get() or request.runtime.stream_writer
            tell(TurnNote(text=note))
            await asyncio.sleep(wait)
        return await handler(request)
