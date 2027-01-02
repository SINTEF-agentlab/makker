"""OpenAI-compatible endpoints the user adds, from ``providers.toml`` in the Makker home.

Each table is an endpoint: its base URL and, optionally, the models it serves with
their limits, under the names LiteLLM's model info uses::

    [gateway]
    base_url = "https://llm.example.org/v1"

    [gateway.models."vendor/model-a"]
    max_input_tokens = 174762
    max_output_tokens = 87381
    supports_vision = true

Its key is ``<NAME>_API_KEY`` in the global ``.env``, like every provider key (and the
variable Inspect reads for ``openai-api/<name>/<model>``); for a server that takes
none, any value. A model id names the endpoint: ``gateway:vendor/model-a``. What the
file leaves out of a model's limits is asked of the server (LiteLLM's model info),
and what neither says is assumed: a 200K window, images taken.
"""

from __future__ import annotations

import contextlib
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from makker import settings_files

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
# How long a server that did not answer is left alone.
_RETRY_S = 30.0
_answers: dict[tuple[str, str], tuple[Any, float]] = {}
# An endpoint's name: it becomes the model ids' prefix and its key's variable name.
_NAME = re.compile(r"[a-z][a-z0-9_-]*")


@dataclass(frozen=True)
class Endpoint:
    name: str
    base_url: str
    label: str
    # Model id -> its limits as the file gives them, in profile keys.
    models: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def key_env_var(self) -> str:
        return _key_env_var(self.name)

    @property
    def base_url_env_var(self) -> str:
        """Where Inspect looks for the base URL of ``openai-api/<name>/<model>``."""
        return self.key_env_var.removesuffix("_API_KEY") + "_BASE_URL"


def _key_env_var(name: str) -> str:
    return re.sub(r"[^A-Z0-9]", "_", name.upper()) + "_API_KEY"


def _built_in(name: str) -> bool:
    """Whether ``name`` is a built-in provider's, or would take that one's key
    (``google`` reads ``GOOGLE_API_KEY``) and send it to another host."""
    from makker.models import PROVIDERS

    return name in PROVIDERS or any(
        _key_env_var(name) == info.key_env_var for info in PROVIDERS.values()
    )


def providers_path() -> Path:
    from makker.paths import state_home

    return state_home() / "providers.toml"


def endpoints() -> dict[str, Endpoint]:
    """The endpoints in ``providers.toml``, by name; ``{}`` when there is none.

    A table without a ``base_url``, or named like a built-in provider or its key,
    is skipped.
    Read on each call: the file is small, and an edit counts from the next session.
    """
    try:
        data = settings_files.read(providers_path())
    except settings_files.SettingsFileError:
        return {}
    found: dict[str, Endpoint] = {}
    for name, table in data.items():
        url = table.get("base_url") if isinstance(table, dict) else None
        if not isinstance(url, str) or not url.strip() or _built_in(name):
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


def file_limits(profile: dict[str, Any]) -> dict[str, Any]:
    """Profile keys back under the file's (LiteLLM's) names."""
    return {theirs: profile[ours] for theirs, ours in _PROFILE_KEYS.items() if ours in profile}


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
    data = _get(f"{endpoint.base_url}/models", key)
    rows = data.get("data") if isinstance(data, dict) else None
    if not rows:
        return []
    return _chat_ids(rows, _model_info(endpoint.base_url, key))


def _chat_ids(rows: list[Any], info: dict[str, dict[str, Any]]) -> list[str]:
    """Keep bare ids. A mixed catalog can rule out tool chat even without /model/info."""
    names = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(name := row.get("id"), str) or not name:
            continue
        profile = info.get(name, {})
        if profile.get("mode", "chat") != "chat":
            continue
        if profile.get("tool_calling", row.get("supports_function_calling")) is False:
            continue
        # Batch jobs and Responses-only models cannot take a Chat Completions turn.
        if row.get("category_type") == "Batch" or row.get("supported_endpoint_types") == [
            "openai-response"
        ]:
            continue
        if _allows_text(row.get("input_modalities")) and _allows_text(row.get("output_modalities")):
            names.append(name)
    return names


def _allows_text(modalities: Any) -> bool:
    if not isinstance(modalities, list):
        return True
    known = {m.strip().lower() for m in modalities if isinstance(m, str) and m.strip()}
    return not known or "text" in known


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
    """What a server answers, kept for the life of the process. One that did not
    answer is left alone for a while, then asked again."""
    answer, ask_again = _answers.get((url, key), (None, 0.0))
    if answer is None and time.monotonic() >= ask_again:
        with contextlib.suppress(Exception):
            response = _request(url, key)
            if response.status_code == 200:
                answer = response.json()
            elif response.status_code == 404:
                answer = {}  # a server without model info
        _answers[(url, key)] = (answer, time.monotonic() + _RETRY_S)
    return answer


def _request(url: str, key: str) -> Any:
    import httpx

    headers = {"Authorization": f"Bearer {key}"} if key else {}
    return httpx.get(url, headers=headers, timeout=_LOOKUP_TIMEOUT_S)


def probe(base_url: str, key: str) -> list[dict[str, Any]]:
    """The chat models a server at ``base_url`` lists for ``key``, each with what its
    model info says of it (LiteLLM's names). Raises ``ValueError`` saying why there
    are none to list: the server cannot be reached, or refuses the key."""
    base = base_url.strip().rstrip("/")
    try:
        response = _request(f"{base}/models", key)
    except Exception as exc:
        raise ValueError(f"Could not reach {base}.") from exc
    if response.status_code in (401, 403):
        raise ValueError(f"{base} did not accept the key.")
    if response.status_code != 200:
        raise ValueError(f"{base}/models answered {response.status_code}.")
    try:
        rows = response.json().get("data") or []
    except Exception as exc:
        raise ValueError(f"{base}/models did not answer with a model list.") from exc
    info = _model_info(base, key)
    listed = []
    for model in _chat_ids(rows, info):
        limits = {theirs: info.get(model, {}).get(ours) for theirs, ours in _PROFILE_KEYS.items()}
        listed.append({"id": model, **{k: v for k, v in limits.items() if v is not None}})
    return listed


def save_endpoint(
    name: str, base_url: str, models: dict[str, dict[str, Any]], label: str | None = None
) -> Endpoint:
    """Add the endpoint ``name`` to ``providers.toml``, or replace it.

    ``models`` maps each model id to its limits under the file's names
    (``max_input_tokens``, ``max_output_tokens``, ``supports_vision``). The file's
    other endpoints, and anything else in it, are kept. Raises ``ValueError`` for a
    name or address that cannot be used.
    """

    if not _NAME.fullmatch(name) or _built_in(name):
        raise ValueError(
            f"{name!r} cannot name a provider: use lowercase letters, digits, - and _, "
            "starting with a letter, and not a built-in provider's name."
        )
    base = base_url.strip().rstrip("/")
    if not re.match(r"https?://[^/\s]+", base):
        raise ValueError(f"{base_url!r} is not an http(s) address.")
    table: dict[str, Any] = {"base_url": base}
    if label and label.strip() and label.strip() != name:
        table["label"] = label.strip()
    limits = {
        model: {k: v for k, v in values.items() if k in _PROFILE_KEYS and v is not None}
        for model, values in models.items()
        if model.strip()
    }
    if limits:
        table["models"] = limits
    with settings_files.change(providers_path()) as data:
        data[name] = table
    _answers.clear()
    return endpoints()[name]


def remove_endpoint(name: str) -> bool:
    """Take ``name`` out of ``providers.toml``; whether it was there. Its saved key
    stays in the global ``.env`` (``credentials.remove_credential``)."""
    with settings_files.change(providers_path()) as data:
        return data.pop(name, None) is not None
