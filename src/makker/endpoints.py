"""OpenAI-compatible endpoints the user adds, from ``providers.toml`` in the Makker home.

Each table is an endpoint: its base URL and, optionally, the models it serves with
their limits, under the names LiteLLM's model info uses::

    [idun]
    base_url = "https://llm.hpc.ntnu.no/v1"

    [idun.models."moonshotai/Kimi-K2.6"]
    max_input_tokens = 174762
    max_output_tokens = 87381
    supports_vision = true

Its key is ``<NAME>_API_KEY`` in the global ``.env``, like every provider key (and the
variable Inspect reads for ``openai-api/<name>/<model>``); a server that takes none
needs none. A model id names the endpoint: ``idun:moonshotai/Kimi-K2.6``. What the
file leaves out of a model's limits is asked of the server (LiteLLM's model info),
and what neither says is assumed: a 200K window, images taken.
"""

from __future__ import annotations

import contextlib
import os
import re
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

# A model's limits in the file and in LiteLLM's model info, and the model profile keys
# (LangChain's, which the rest of Makker reads) they stand for.
_PROFILE_KEYS = {
    "max_input_tokens": "max_input_tokens",
    "max_output_tokens": "max_output_tokens",
    "supports_vision": "image_inputs",
    "supports_function_calling": "tool_calling",
    "supports_reasoning": "reasoning_output",
}
# How long the server's model list and model info may take.
_LOOKUP_TIMEOUT_S = 5.0


@dataclass(frozen=True)
class Endpoint:
    name: str
    base_url: str
    label: str
    # Model id -> its limits as the file gives them, in profile keys.
    models: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def key_env_var(self) -> str:
        return re.sub(r"[^A-Z0-9]", "_", self.name.upper()) + "_API_KEY"

    @property
    def base_url_env_var(self) -> str:
        """Where Inspect looks for the base URL of ``openai-api/<name>/<model>``."""
        return self.key_env_var.removesuffix("_API_KEY") + "_BASE_URL"


def providers_path() -> Path:
    from makker.paths import state_home

    return state_home() / "providers.toml"


def endpoints() -> dict[str, Endpoint]:
    """The endpoints in ``providers.toml``, by name; ``{}`` when there is none.

    A table without a ``base_url``, or named like a built-in provider, is skipped.
    Read on each call: the file is small, and an edit counts from the next session.
    """
    from makker.models import PROVIDERS

    path = providers_path()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    found: dict[str, Endpoint] = {}
    for name, table in data.items():
        url = table.get("base_url") if isinstance(table, dict) else None
        if not isinstance(url, str) or not url.strip() or name in PROVIDERS:
            continue
        models = table.get("models")
        found[name] = Endpoint(
            name=name,
            base_url=url.strip().rstrip("/"),
            label=str(table.get("label") or name),
            models={
                model: _profile(limits)
                for model, limits in (models.items() if isinstance(models, dict) else ())
                if isinstance(limits, dict)
            },
        )
    return found


def _profile(limits: dict[str, Any]) -> dict[str, Any]:
    """Limits under the file's (LiteLLM's) names, as profile keys."""
    return {ours: limits[theirs] for theirs, ours in _PROFILE_KEYS.items() if theirs in limits}


def model_profile(endpoint: Endpoint, model: str) -> dict[str, Any]:
    """What is known of ``model`` on ``endpoint``: the file's limits over the server's."""
    served = {k: v for k, v in served_profiles(endpoint).get(model, {}).items() if k != "mode"}
    return {**served, **endpoint.models.get(model, {})}


def served_profiles(endpoint: Endpoint) -> dict[str, dict[str, Any]]:
    """The server's own account of its models (LiteLLM's ``/model/info``), by id;
    ``{}`` for a server that gives none."""
    return _model_info(endpoint.base_url, os.environ.get(endpoint.key_env_var, ""))


def served_models(endpoint: Endpoint) -> list[str]:
    """The chat models the server lists (``/models``), or ``[]`` when it cannot be
    reached. Ones its model info marks as something other than chat are left out."""
    key = os.environ.get(endpoint.key_env_var, "")
    info = _model_info(endpoint.base_url, key)
    return [
        model
        for model in _models(endpoint.base_url, key)
        if info.get(model, {}).get("mode", "chat") == "chat"
    ]


@lru_cache(maxsize=16)
def _models(base_url: str, key: str) -> list[str]:
    data = _get(f"{base_url}/models", key)
    rows = data.get("data") if isinstance(data, dict) else None
    return [row["id"] for row in rows or () if isinstance(row, dict) and row.get("id")]


@lru_cache(maxsize=16)
def _model_info(base_url: str, key: str) -> dict[str, dict[str, Any]]:
    data = _get(f"{base_url}/model/info", key)
    found: dict[str, dict[str, Any]] = {}
    for row in (data.get("data") if isinstance(data, dict) else None) or ():
        info = row.get("model_info") if isinstance(row, dict) else None
        if isinstance(info, dict) and row.get("model_name"):
            profile = {k: v for k, v in _profile(info).items() if v is not None}
            found[row["model_name"]] = {**profile, "mode": info.get("mode") or "chat"}
    return found


def _get(url: str, key: str) -> Any:
    import httpx

    headers = {"Authorization": f"Bearer {key}"} if key else {}
    with contextlib.suppress(Exception):
        response = httpx.get(url, headers=headers, timeout=_LOOKUP_TIMEOUT_S)
        if response.status_code == 200:
            return response.json()
    return None
