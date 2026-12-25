"""What a session can be started with: the model catalog, provider API keys,
and an installed application's branding for the welcome screen.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from makker.interfaces.server import protocol
from makker.interfaces.server.access import request_is_local
from makker.interfaces.server.deps import DefaultsDep, request_folder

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
    # The project the choice is for; the server's own folder when left out.
    workspace: str | None = None


class PinRequest(BaseModel):
    model: str
    pinned: bool


@router.get("/models")
def list_models(defaults: DefaultsDep, workspace: str | None = None) -> dict[str, Any]:
    from makker.models import discover_models, providers

    # Every model the provider data lists, newest first per provider. Read from
    # the bundled data with no model instantiation, so it is fast at page load.
    models = [info.to_wire() for infos in discover_models(ask=False).values() for info in infos]
    # The model a new session starts on. The UI seeds its model from this, so it
    # must match what new sessions use.
    return {
        "default": defaults.new_session_model(request_folder(workspace)),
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
    from makker.models import discover_available_models, discover_ollama_models

    cloud, local = await asyncio.gather(
        asyncio.to_thread(discover_available_models), discover_ollama_models()
    )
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
    # A model server of the user's can take seconds to answer, or not to.
    listed, local = await asyncio.gather(
        asyncio.to_thread(discover_models), discover_ollama_models()
    )
    models = [info for infos in listed.values() for info in infos] + local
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
    remember_model(req.model, workspace=request_folder(req.workspace) or workspace_root())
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


@router.delete("/credentials/{provider}")
def delete_credential(provider: str) -> dict[str, Any]:
    """Forget a provider's saved key. One the environment sets stays in use."""
    from makker.credentials import provider_by_name, remove_credential

    info = provider_by_name(provider)
    if info is None or info.key_env_var is None:
        raise HTTPException(status_code=404, detail=f"unknown provider {provider!r}")
    remove_credential(info.key_env_var)
    return {"provider": info.name, "env_var": info.key_env_var}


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
    return {"name": endpoint.name, "env_var": endpoint.key_env_var}


@router.delete("/providers/{name}")
def delete_provider(name: str, request: Request) -> dict[str, Any]:
    """Take an endpoint out of ``providers.toml``, and forget its key."""
    from makker.credentials import remove_credential
    from makker.endpoints import endpoints, remove_endpoint
    from makker.models import provider_key_vars

    _this_computer(request)
    endpoint = endpoints().get(name)
    if not remove_endpoint(name):
        raise HTTPException(status_code=404, detail=f"no provider {name!r}")
    # A built-in provider can read the same variable (an endpoint named "google").
    if endpoint is not None and endpoint.key_env_var not in provider_key_vars():
        remove_credential(endpoint.key_env_var)
    return {"name": name}


class OllamaAddress(BaseModel):
    address: str | None


async def _ollama() -> dict[str, Any]:
    import os

    from makker import ollama_client
    from makker.user_config import load_user_config

    running = await ollama_client.is_reachable()
    return {
        "address": ollama_client.host(),
        "default": ollama_client.DEFAULT_HOST,
        "saved": load_user_config().ollama_host,
        "set_by": "OLLAMA_HOST" if os.environ.get("OLLAMA_HOST") else None,
        "running": running,
        "models": len(await ollama_client.installed_models()) if running else 0,
    }


@router.get("/ollama")
async def get_ollama() -> dict[str, Any]:
    """Where Ollama is looked for, whether it answers, and how many models it has."""
    return await _ollama()


@router.post("/ollama")
async def change_ollama(req: OllamaAddress, request: Request) -> dict[str, Any]:
    """Save where Ollama answers, or go back to this machine's own (``null``). Like a
    provider's address, only from this computer: the client sends it a key too."""
    from makker.ollama_client import full_address
    from makker.user_config import update_user_config

    _this_computer(request)
    try:
        address = full_address(req.address) if req.address else None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    update_user_config(ollama_host=address)
    return await _ollama()


@router.get("/start")
def project_start(workspace: str | None = None) -> dict[str, Any]:
    """What the welcome screen says in a project (default: the server's own
    folder). An installed application's own name and prompts (``branding``)
    stand in front of it."""
    return {
        "welcome": _welcome(request_folder(workspace)),
        "branding": _installed_branding(),
    }


# How many starter prompts the welcome screen shows.
WELCOME_PROMPTS = 4

# Starter prompts of a folder with no plugins: each runs on the Python REPL as
# it starts.
GENERAL_EXAMPLES = (
    "Look at the files in this folder and tell me what is here.",
    "Fit a curve to noisy data and show the fit with its residuals.",
    "Solve the 1D heat equation numerically and plot how the temperature evolves.",
)


def _welcome(workspace: Path | None) -> dict[str, Any]:
    """What the welcome screen says in a project: the titles of the plugins its
    list names, and their starter prompts in turn. A plugin that another brings
    along is not named. In a folder with no plugins, the general prompts."""
    from itertools import zip_longest

    from makker.paths import workspace_root
    from makker.plugins import folder as plugin_folder
    from makker.plugins import listing

    ws = workspace or workspace_root()
    # The list a new session starts with: where the folder has none, the plugin
    # whose package its own Julia project uses.
    folders = plugin_folder.load(listing.project_list(ws), ws).folders
    brought = {name for folder in folders for name in folder.brings}
    named = [(f.label, f.example_prompts) for f in folders if f.name not in brought]
    *first, last = [title for title, _ in named] or [""]
    prompts = [each for _, each in named if each] or [f.example_prompts for f in folders]
    examples = [prompt for turn in zip_longest(*prompts) for prompt in turn if prompt]
    return {
        "display_name": f"{', '.join(first)} and {last}" if first else last,
        "examples": examples[:WELCOME_PROMPTS] or list(GENERAL_EXAMPLES),
    }
