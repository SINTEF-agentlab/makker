"""What a session can be started with: the model catalog, provider API keys,
and the simulators (with any installed branding for the welcome screen).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from makker.interfaces.server import protocol
from makker.interfaces.server.access import request_is_local
from makker.interfaces.server.deps import DefaultsDep

router = APIRouter()


class CredentialRequest(BaseModel):
    # ``provider`` is a catalog name, label, or model id; the server resolves it
    # to the provider's key variable so the UI never sends a raw env-var name.
    provider: str
    value: str


def _installed_branding() -> dict[str, Any] | None:
    """What the installed plugins call the web UI, or ``None`` when unbranded.

    Read from the entry points rather than from a session, because the welcome
    screen is the first thing the page draws and no session exists yet. Only
    installed plugins can brand it; the per-session layers a host sends on
    create describe one launch, not the product.
    """
    from makker.plugins.base import (
        collect_branding,
        discover_plugins,
        select_for_surface,
    )

    branding = collect_branding(select_for_surface(discover_plugins(), "web"))
    if branding is None:
        return None
    return {
        "display_name": branding.display_name,
        "tagline": branding.tagline,
        "examples": list(branding.example_prompts),
    }


class ModelRequest(BaseModel):
    model: str


class PinRequest(BaseModel):
    model: str
    pinned: bool


@router.get("/models")
def list_models(defaults: DefaultsDep) -> dict[str, Any]:
    from makker.models import discover_models, providers

    # Every model the provider data lists, newest first per provider. Read from
    # the bundled data with no model instantiation, so it is fast at page load.
    models = [info.to_wire() for infos in discover_models().values() for info in infos]
    # The model a new session starts on. The UI seeds its model from this, so it
    # must match what new sessions use.
    return {
        "default": defaults.new_session_model(),
        "providers": sorted(providers()),
        "models": models,
        # The wire-contract version for third-party front ends (see
        # docs/server-interface.md); the bundled UI ships in lockstep.
        "protocol": protocol.PROTOCOL_VERSION,
    }


@router.get("/models/live")
async def list_live_models() -> dict[str, Any]:
    """The full catalog refreshed from provider APIs and the Ollama daemon, for
    the "More models" list. Slower than ``/models``, so the page asks lazily."""
    import asyncio

    from makker.models import discover_available_models, discover_ollama_models

    cloud = await asyncio.to_thread(discover_available_models)
    local = await discover_ollama_models()
    models = [info for infos in cloud.values() for info in infos] + local
    return {"models": [info.to_wire() for info in models]}


@router.get("/models/menu")
async def model_menu(current: str | None = None) -> dict[str, Any]:
    """The model menu's short list: pinned, recent, the newest per provider with
    a key, and installed local models."""
    from makker.credentials import load_user_credentials
    from makker.model_choices import load_pinned, short_list
    from makker.models import discover_models, discover_ollama_models
    from makker.recent_models import load_recent_models

    load_user_credentials()
    models = [info for infos in discover_models().values() for info in infos]
    models += await discover_ollama_models()
    sections = short_list(
        models, current=current, pinned=load_pinned(), recent=load_recent_models()
    )
    return {
        "sections": [
            {"title": title, "models": [m.to_wire() for m in rows]} for title, rows in sections
        ],
        "pinned": load_pinned(),
    }


@router.post("/models/current")
def choose_model(req: ModelRequest) -> dict[str, Any]:
    """Choose the model new sessions in this folder start on, as switching to it in
    a session does. For a choice made before any session is running."""
    from makker.model_choices import remember_model
    from makker.models import missing_provider_error
    from makker.paths import workspace_root

    if (problem := missing_provider_error(req.model)) is not None:
        raise HTTPException(status_code=400, detail=problem)
    remember_model(req.model, workspace=workspace_root())
    return {"model": req.model}


@router.post("/models/pinned")
def pin_model(req: PinRequest) -> dict[str, Any]:
    """Pin a model to the top of the menu, or unpin it."""
    from makker.model_choices import set_pinned

    return {"pinned": set_pinned(req.model, req.pinned)}


class SettingsRequest(BaseModel):
    model: str
    effort: str | None = None
    output: int | None = None
    context: int | None = None


class MeasureRequest(BaseModel):
    model: str


class ContextSettingsRequest(BaseModel):
    compact_percent: int


@router.get("/models/settings")
def get_model_settings(model: str) -> dict[str, Any]:
    """The settings ``model`` supports, each with its choices, default and current
    value (``model_settings.options``)."""
    from makker.model_settings import options

    return options(model)


@router.post("/models/settings")
def set_model_settings(req: SettingsRequest) -> dict[str, Any]:
    """Save a model's settings (an omitted one runs at its default) and return
    them as ``GET`` does. A running session picks them up when its model is
    rebuilt (the ``set_model`` command, sent again with the same model)."""
    from makker.model_settings import options, save_settings, settings_from

    save_settings(req.model, settings_from(req.model_dump()))
    return options(req.model)


@router.post("/models/measure")
def measure_model(req: MeasureRequest) -> dict[str, Any]:
    """Measure a local model's memory at each context size, by loading it in
    Ollama (seconds to a minute, once per model version), and return the
    settings as ``GET /models/settings`` does."""
    from makker.model_settings import options

    return options(req.model, measure=True)


@router.get("/models/window")
def model_window(model: str | None = None) -> dict[str, Any]:
    """A model's context window (for the % indicator), where it came from
    (``provider``, ``ollama`` or ``assumed``), and its compaction point.

    Separate from ``/models`` because a model missing from the provider data is
    looked up live, so the UI asks for just the active model, lazily.
    """
    from makker.context_budget import context_budget
    from makker.models import DEFAULT_MODEL

    budget = context_budget(model or DEFAULT_MODEL)
    return {
        "model": model or DEFAULT_MODEL,
        "window": budget.window,
        "window_source": budget.source,
        "compact_at": budget.compact_at,
    }


@router.post("/context/settings")
def set_context_settings(req: ContextSettingsRequest) -> dict[str, Any]:
    """Save where automatic compaction runs, in percent of the window, for every
    session. A running session picks it up when its agent is rebuilt (the
    ``set_model`` command, sent again with the same model)."""
    from makker.context_budget import compact_percent, save_compact_percent

    try:
        save_compact_percent(req.compact_percent)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"compact_percent": compact_percent()}


@router.get("/credentials")
def list_credentials() -> dict[str, Any]:
    """Which provider keys are configured, so the UI can prompt for a missing one.

    The masked previews are safe to show (a few characters, the rest hidden)
    and let the user confirm which key is saved; full secrets never cross the
    wire. ``shadowed`` flags a saved key that an environment value overrides.
    """
    from makker.credentials import key_status, user_env_path

    return {
        "path": str(user_env_path()),
        "providers": [
            {
                "provider": st.provider,
                "label": st.label,
                "env_var": st.env_var,
                "is_set": st.is_set,
                "masked": st.masked,
                "source": st.source,
                "shadowed": st.shadowed,
            }
            for st in key_status()
        ],
    }


@router.post("/credentials")
def set_credential(req: CredentialRequest) -> dict[str, Any]:
    """Save a provider's API key to the global ``.env`` and use it immediately."""
    from makker.credentials import store_credential_for_provider

    try:
        info, path = store_credential_for_provider(req.provider, req.value)
    except KeyError as exc:
        raise HTTPException(status_code=400, detail=f"unknown provider {req.provider!r}") from exc
    except ValueError as exc:  # empty key
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"provider": info.name, "env_var": info.key_env_var, "path": str(path)}


class ProbeRequest(BaseModel):
    base_url: str
    key: str = ""


class ProviderModel(BaseModel):
    id: str
    max_input_tokens: int | None = None
    max_output_tokens: int | None = None
    supports_vision: bool | None = None


class ProviderRequest(BaseModel):
    name: str
    base_url: str
    label: str | None = None
    # Empty keeps the saved key, which only a provider kept at its address may do.
    key: str = ""
    models: list[ProviderModel] = []


def _this_computer(request: Request) -> None:
    """Only this computer's own page may change providers: an endpoint is where a
    provider's saved key is sent, which nothing else in Makker may read."""
    if not request_is_local(request.headers):
        raise HTTPException(status_code=403, detail="providers are only changed from this computer")


@router.get("/providers")
def list_providers() -> dict[str, Any]:
    """The OpenAI-compatible endpoints in ``providers.toml``, with their models."""
    import os

    from makker.endpoints import endpoints, file_limits, providers_path

    return {
        "path": str(providers_path()),
        "providers": [
            {
                "name": e.name,
                "label": e.label,
                "base_url": e.base_url,
                "env_var": e.key_env_var,
                "key_set": bool(os.environ.get(e.key_env_var)),
                "models": [
                    {"id": model, **file_limits(profile)} for model, profile in e.models.items()
                ],
            }
            for e in endpoints().values()
        ],
    }


@router.post("/providers/models")
def probe_provider(req: ProbeRequest, request: Request) -> dict[str, Any]:
    """The chat models a server lists for the key given, with what it says of them."""
    from makker.endpoints import probe

    _this_computer(request)
    try:
        return {"models": probe(req.base_url, req.key.strip())}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/providers")
def save_provider(req: ProviderRequest, request: Request) -> dict[str, Any]:
    """Add an OpenAI-compatible endpoint to ``providers.toml``, or replace one, and
    save its key."""
    from makker.credentials import store_credential
    from makker.endpoints import endpoints, save_endpoint
    from makker.models import discover_models

    _this_computer(request)
    name, key = req.name.strip(), req.key.strip()
    saved = endpoints().get(name)
    if not key and saved is not None and saved.base_url != req.base_url.strip().rstrip("/"):
        raise HTTPException(
            status_code=400, detail="Enter the key again: the provider's address changed."
        )
    models = {m.id.strip(): m.model_dump(exclude={"id"}) for m in req.models}
    try:
        endpoint = save_endpoint(name, req.base_url, models, label=req.label)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if key:
        store_credential(endpoint.key_env_var, key)
    discover_models.cache_clear()
    return {"name": endpoint.name, "env_var": endpoint.key_env_var}


@router.delete("/providers/{name}")
def delete_provider(name: str, request: Request) -> dict[str, Any]:
    """Take an endpoint out of ``providers.toml``."""
    from makker.endpoints import remove_endpoint
    from makker.models import discover_models

    _this_computer(request)
    if not remove_endpoint(name):
        raise HTTPException(status_code=404, detail=f"no provider {name!r}")
    discover_models.cache_clear()
    return {"name": name}


@router.get("/simulators")
def list_simulators(defaults: DefaultsDep) -> dict[str, Any]:
    from makker.simulators import registry

    names = registry.names()
    details = {}
    for name in names:
        adapter = registry.get(name)
        details[name] = {
            "display_name": adapter.display_name,
            "examples": list(adapter.example_prompts),
        }
    branding = _installed_branding()
    # A folder that works without a simulator: the page starts its sessions with
    # none, and its plugins name the welcome screen.
    from makker.workspace import load_workspace_config

    no_simulator = defaults.sim is None and load_workspace_config().works_without_simulator
    if no_simulator and branding is None:
        branding = _project_branding()
    return {
        "simulators": names,
        "default": defaults.sim,
        "no_simulator": no_simulator,
        "details": details,
        "branding": branding,
    }


def _project_branding() -> dict[str, Any]:
    """What a project without a simulator calls the web UI: its plugins' titles
    and starter prompts."""
    from makker.paths import workspace_root
    from makker.plugins.folder import project_plugins

    folders = project_plugins(workspace_root()).folders
    return {
        "display_name": ", ".join(folder.label for folder in folders) or "Python",
        "tagline": (
            "Ask a question or describe a task. The agent runs your tools, writes and "
            "runs code, and shows results here."
        ),
        "examples": [prompt for folder in folders for prompt in folder.example_prompts],
    }
