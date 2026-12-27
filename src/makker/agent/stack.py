"""Importing the agent stack, which takes seconds, beside whatever else runs."""

from __future__ import annotations

import contextlib
import importlib
import threading

_importing = threading.RLock()


def import_agent_stack(model: str | None = None) -> None:
    """Import what a session is built from and, given a model, its provider's client.

    For a server, which calls this off its event loop so that it keeps answering.
    Two threads importing LangChain at once deadlock on each other's module locks,
    so whatever may import any of it before a session is up comes through here.
    """
    with _importing:
        importlib.import_module("makker.session_host")
        importlib.import_module("makker.agent.builder")
        importlib.import_module("langgraph.checkpoint.sqlite.aio")
        if model is not None:
            from makker.models import provider_info

            if (provider := provider_info(model)) is not None:
                # One that is not installed is reported where the model is built.
                with contextlib.suppress(ImportError):
                    importlib.import_module(provider.package.replace("-", "_"))
