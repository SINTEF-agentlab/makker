"""deepagents' skills loader, adjusted for the folders a user adds skills to.

The stock ``SkillsMiddleware`` lists its source folders when a thread starts, or
whenever the run input sets ``skills_metadata`` to ``None``, which the turn runner
does on every user message so a skill added mid-session counts from the next one.
This subclass takes the stock one's slot (by name) and changes three things:

- it loads only the folders that exist at the time (the user's skill folders
  usually don't, until a first skill is added), while the prompt still names them
  all, so the agent knows where a new skill goes;
- it drops the skills the user turned off (``disabled_skills`` in the user config);
- it leaves a skill marked ``disable-model-invocation: true`` out of the list the
  model is shown, while keeping it loaded so ``/name`` can still pin it.
"""

from __future__ import annotations

import functools
import logging
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from deepagents.middleware.skills import SkillsMiddleware
from langchain_core.runnables.config import ensure_config

from makker.agent.skills import disabled_skills, read_skill

if TYPE_CHECKING:
    from langchain.agents.middleware.types import ModelRequest
    from langchain_core.runnables import RunnableConfig

# The stock loader logs a warning for each skill it skips, on every message, to a
# terminal nobody reads mid-session (and over the TUI). `makker skills` and the
# web UI's Skills dialog say what is wrong with a skill instead.
logging.getLogger("deepagents.middleware.skills").setLevel(logging.ERROR)


# In place of the stock text, which names a "web-research" skill and source labels
# Makker does not have. The three slots are the stock middleware's.
SKILLS_PROMPT = """## Skills

Guides for particular kinds of work. When a task matches one, read its `SKILL.md` \
with `read_file` before you start, and follow it.

{skills_locations}{skills_load_warnings}

{skills_list}"""


class MakkerSkillsMiddleware(SkillsMiddleware):
    def __init__(self, *, backend: Any, sources: Sequence[str | tuple[str, str]]) -> None:
        super().__init__(backend=backend, sources=sources, system_prompt=SKILLS_PROMPT)
        self._backend_for_loading = backend
        self._all_sources = list(sources)

    @property
    def name(self) -> str:
        # The name create_deep_agent replaces its own skills middleware by.
        return "SkillsMiddleware"

    def _loader(self) -> SkillsMiddleware:
        """The stock loader over the folders that exist now."""
        present = [
            source
            for source in self._all_sources
            if Path(source if isinstance(source, str) else source[0]).is_dir()
        ]
        return SkillsMiddleware(backend=self._backend_for_loading, sources=present)

    # LangGraph passes ``config`` only to a parameter annotated ``RunnableConfig``.
    def before_agent(self, state: Any, runtime: Any, config: RunnableConfig) -> Any:
        return self._settle(self._loader().before_agent(state, runtime, config))

    async def abefore_agent(self, state: Any, runtime: Any, config: RunnableConfig) -> Any:
        return self._settle(await self._loader().abefore_agent(state, runtime, config))

    async def abefore_model(self, state: Any, runtime: Any) -> Any:
        """Pin what a message calls up; one that joined the turn has the skills
        listed again first (``agent/queued.py``), as a prompt does."""
        listed = {}
        if state.get("skills_metadata") is None:
            listed = await self.abefore_agent(state, runtime, ensure_config()) or {}
        pinned = await super().abefore_model({**state, **listed}, runtime)
        return {**listed, **(pinned or {})} or None

    def _settle(self, update: Any) -> Any:
        if not update:
            return update
        off = disabled_skills()
        return {
            **update,
            "skills_metadata": [s for s in update["skills_metadata"] if s["name"] not in off],
        }

    def modify_request(self, request: ModelRequest) -> ModelRequest:
        loaded = request.state.get("skills_metadata") or []
        shown = [s for s in loaded if _model_invocable(s["path"])]
        if len(shown) == len(loaded):
            return super().modify_request(request)
        listed = super().modify_request(
            request.override(state={**request.state, "skills_metadata": shown})
        )
        return listed.override(state=request.state)


@functools.lru_cache(maxsize=512)
def _cached_invocable(path: str, _mtime_ns: int) -> bool:
    return read_skill(Path(path)).model_invocable


def _model_invocable(path: str) -> bool:
    """Whether the model may be offered the skill at ``path`` (read again when it changes)."""
    try:
        return _cached_invocable(path, Path(path).stat().st_mtime_ns)
    except OSError:
        return True
