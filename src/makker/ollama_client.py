"""Local Ollama integration: reachability, installed models, and streaming pull.

Thin async wrapper over the ``ollama`` package. The default host is
``http://localhost:11434`` (see ``host``). If the server is
down, ``is_reachable`` is ``False`` and the checks return empty rather than
raising.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import platform
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

DEFAULT_HOST = "http://localhost:11434"

# The smallest context a local model is loaded with, even when part of the model
# then runs on the CPU: the agent's own prompt and tools take 9K to 15K tokens,
# so a slower model is better than one that cannot hold a task.
MIN_NUM_CTX = 32_768

# How long a server that is there takes to list its models, at most.
_ANSWER_TIMEOUT_S = 3.0
# A load can take minutes for a large model read from a cold disk.
_LOAD_TIMEOUT_S = 300.0
# Loads to spend narrowing the search after the first two (each takes seconds);
# six narrow a 256K-token range to within an eighth.
_MAX_PROBES = 6


def host() -> str:
    """The URL Ollama answers at: ``$OLLAMA_HOST``, else the user config's
    ``ollama_host``, else this machine's own."""
    from makker.user_config import load_user_config

    named = os.environ.get("OLLAMA_HOST") or load_user_config().ollama_host or DEFAULT_HOST
    try:
        return full_address(named)
    except ValueError:  # nothing answers there, which is said with the address
        return named


def full_address(address: str) -> str:
    """``address`` as a URL, as the ``ollama`` package reads one: a bare host or
    ``host:port`` is HTTP, on Ollama's port unless it names another. Raises
    ``ValueError`` for one that is no address."""
    url = address.strip()
    if url.startswith(":"):
        url = f"localhost{url}"
    try:
        if "://" not in url:
            server, slash, path = url.partition("/")
            port = "" if urlsplit(f"//{server}").port else ":11434"
            url = f"http://{server}{port}{slash}{path}"
        parts = urlsplit(url)
        named = parts.scheme in ("http", "https") and parts.hostname and parts.port != 0
    except ValueError:  # a port that is no number
        named = False
    if not named or " " in url:
        raise ValueError(f"{address.strip()} is not the address of a server.")
    return url.rstrip("/")


def is_here(address: str) -> bool:
    """Whether the server at ``address`` is on this machine."""
    return urlsplit(address).hostname in ("localhost", "127.0.0.1", "::1", "0.0.0.0")


def client_options() -> dict[str, Any]:
    """How to reach the server: one on this machine directly, whatever proxy the
    environment names."""
    return {"trust_env": False} if is_here(host()) else {}


def how_to_start() -> str:
    if is_here(host()):
        return "Start it with `ollama serve` (or install it from https://ollama.com)"
    return "Start it on that machine, or change its address in the settings"


def how_to_pull(name: str) -> str:
    return f"`ollama pull {name}`" + ("" if is_here(host()) else " on that machine")


def model_name(model_id: str) -> str:
    """The Ollama model tag from an ``ollama:<name>`` id (``<name>``)."""
    _, sep, rest = model_id.partition(":")
    return rest if sep else model_id


@dataclass(frozen=True)
class PullProgress:
    """One progress update from a streaming pull."""

    status: str
    fraction: float | None  # 0..1 when the layer reports total + completed


def _client():
    from ollama import AsyncClient

    return AsyncClient(host(), **client_options())


def _sync_client(timeout: float = 2.0):
    from ollama import Client

    return Client(host(), timeout=timeout, **client_options())


async def is_reachable() -> bool:
    """True if the Ollama server answers (and the package is importable). One on
    another machine that is off says nothing, so the wait is short."""
    try:
        async with asyncio.timeout(_ANSWER_TIMEOUT_S):
            await _client().list()
        return True
    except Exception:
        return False


async def installed_models() -> list[str]:
    """Names (tags) of the models pulled locally; empty if the server is down."""
    names: list[str] = []
    with contextlib.suppress(Exception):
        resp = await _client().list()
        for model in getattr(resp, "models", None) or []:
            name = getattr(model, "model", None)
            if name is None and isinstance(model, dict):
                name = model.get("model")
            if name:
                names.append(name)
    return names


async def capabilities(name: str) -> list[str]:
    """Capability tags the daemon reports for a pulled model (e.g. ``tools``,
    ``vision``); empty on any error."""
    with contextlib.suppress(Exception):
        info = await _client().show(name)
        caps = getattr(info, "capabilities", None)
        if caps is None and isinstance(info, dict):
            caps = info.get("capabilities")
        if caps:
            return list(caps)
    return []


async def supports_tools(name: str) -> bool:
    """Whether the daemon exposes tool calling for ``name``."""
    return "tools" in await capabilities(name)


def thinks(name: str) -> bool:
    """Whether the daemon reports ``name`` as a thinking-capable model.

    Sync because it runs at model-build time; best-effort (False when the
    daemon can't answer).
    """
    with contextlib.suppress(Exception):
        info = _sync_client().show(name)
        caps = getattr(info, "capabilities", None)
        if caps is None and isinstance(info, dict):
            caps = info.get("capabilities")
        return "thinking" in (caps or [])
    return False


def thinking_levels(name: str) -> tuple[list[str], str | None]:
    """The thinking levels the daemon reports for ``name``, and its default.

    ``False`` (no thinking) reads as ``"none"``. A model that can only turn
    thinking on or off has no levels to offer. Sync because it runs at
    model-build time; best-effort (no levels when the daemon can't answer). The
    ``ollama`` package drops this field, so the API is asked directly.
    """
    with contextlib.suppress(Exception):
        import httpx

        response = httpx.post(
            f"{host()}/api/show", json={"model": name}, timeout=2.0, **client_options()
        )
        thinking = response.json().get("thinking") or {}
        values = thinking.get("values") or []
        named = [v for v in values if isinstance(v, str)]
        if not named:
            return [], None
        levels = (["none"] if False in values else []) + named
        default = thinking.get("default")
        default = "none" if default is False else default
        return levels, default if default in levels else None
    return [], None


def context_window(name: str) -> int | None:
    """The model's max context length (tokens) the daemon reports, or None.

    Lets callers size ``num_ctx`` to the model rather than guess. Sync because it
    runs at model-build time; best-effort (None when the daemon can't answer).
    """
    with contextlib.suppress(Exception):
        info = _sync_client().show(name)
        modelinfo = getattr(info, "modelinfo", None)
        if modelinfo is None and isinstance(info, dict):
            modelinfo = info.get("modelinfo") or info.get("model_info")
        lengths = [
            value
            for key, value in (modelinfo or {}).items()
            if isinstance(value, int) and key.endswith("context_length")
        ]
        if lengths:
            return max(lengths)
    return None


def num_ctx(name: str, *, measure: bool = True) -> int | None:
    """Context window (tokens) to load the local model ``name`` with.

    The ``num_ctx`` its Modelfile sets, when it sets one. Otherwise the largest
    context, up to the model's maximum, that Ollama keeps entirely on this
    machine's GPU: measured by loading the model, once per model version and
    machine, and remembered in the state home. ``None`` when the daemon cannot
    report the model, or, with ``measure=False``, when it has not been measured.

    This is the *loaded* window unless the user set one (``model_settings``), the
    single figure the rest of the app sizes against: the model is built with it,
    and the context budget (compaction, ``/context``) reads it, so compaction is
    never scheduled past a window the model was not loaded with.
    """
    maximum = context_window(name)
    if maximum is None:
        return None
    configured = _modelfile_num_ctx(name)
    if configured:
        return min(configured, maximum)
    found = calibration(name, maximum=maximum, measure=measure)
    if found is None or found.fits is None:
        # Not measured, or the daemon stopped answering mid-way: use the floor
        # for now and measure again next time.
        return min(maximum, MIN_NUM_CTX) if measure else None
    return found.fits


@dataclass(frozen=True)
class Calibration:
    """What loading a local model takes on this machine, by context size.

    ``fits`` is the largest context measured to stay entirely on the GPU. ``loads``
    holds each context size the model was loaded with: the bytes it took in all
    and the part on the GPU, as Ollama reports them, or ``None`` when Ollama
    refused the load as too large for the machine. Nothing is estimated: a size
    not loaded has no figure.
    """

    fits: int | None
    loads: dict[int, tuple[int, int] | None]


# What this process has measured, or tried to. A measurement that could not be
# stored (the daemon gives no version or digest to store it under) and one that
# failed would otherwise be repeated for every agent build, each loading the model.
_tried: dict[str, Calibration | None] = {}


def calibration(
    name: str, *, maximum: int | None = None, sizes: tuple[int, ...] = (), measure: bool = True
) -> Calibration | None:
    """The model's measured loads, remembered per machine, Ollama version and model
    version, so an Ollama upgrade or a new version of the model is measured again.

    With ``measure``, finds ``fits`` if it is not known yet and loads each of
    ``sizes`` not loaded before (seconds per load). Without it, only what is
    remembered; ``None`` when nothing is, or the daemon cannot be asked.
    """
    maximum = maximum or context_window(name)
    if maximum is None:
        return None
    key = _key(name)
    here = key or f"{host()} {name}"
    stored = _measured().get(key) if key else None
    found = _parse(stored) if isinstance(stored, dict) else _tried.get(here)
    wanted = [n for n in sizes if found is None or n not in found.loads]
    if not measure or (found is not None and found.fits is not None and not wanted):
        return found
    if not sizes and here in _tried:
        # Tried in this process and the daemon did not answer. Every agent build
        # asks, so stay with what is known until the user asks for sizes again.
        return found
    loads = dict(found.loads) if found else {}
    fits = found.fits if found else None
    try:
        if fits is None:
            fits = _largest_on_gpu(name, maximum, loads)
        for size in wanted:
            _record(name, size, loads)
    except Exception:
        _tried[here] = found
        return found  # the daemon stopped answering: keep what is known
    result = _tried[here] = Calibration(fits, loads)
    if key:
        loaded = {str(n): list(v) if v else None for n, v in sorted(loads.items())}
        _remember(key, {"fits": fits, "loads": loaded})
    return result


def _parse(stored: dict) -> Calibration:
    saved = stored.get("loads") or {}
    loads = {int(n): (int(v[0]), int(v[1])) if v else None for n, v in saved.items()}
    fits = stored.get("fits")
    return Calibration(fits if isinstance(fits, int) else None, loads)


def _key(name: str) -> str | None:
    """What a measurement holds for: this machine, the Ollama server and its
    version, and the model's digest. ``None`` when the daemon can't say."""
    digest, running = _digest(name), version()
    return f"{platform.node()} {host()} {running} {digest}" if digest and running else None


def version() -> str | None:
    """The Ollama server's version, or None when it cannot be asked."""
    with contextlib.suppress(Exception):
        import httpx

        response = httpx.get(f"{host()}/api/version", timeout=2.0, **client_options())
        return response.json().get("version")
    return None


def _modelfile_num_ctx(name: str) -> int | None:
    """The ``num_ctx`` the model's Modelfile sets (e.g. a ``-64k`` variant), or None."""
    with contextlib.suppress(Exception):
        parameters = getattr(_sync_client().show(name), "parameters", None) or ""
        for line in parameters.splitlines():
            fields = line.split()
            if len(fields) == 2 and fields[0] == "num_ctx":
                return int(fields[1])
    return None


def _digest(name: str) -> str | None:
    """The installed model's digest, which changes when the model does."""
    with contextlib.suppress(Exception):
        for model in _sync_client().list().models:
            if _matches(model.model or "", name):
                return model.digest
    return None


@dataclass(frozen=True)
class _Load:
    """What Ollama allocated for one load of a model, in bytes."""

    num_ctx: int
    size: int
    vram: int  # the part on the GPU

    @property
    def fits(self) -> bool:
        return 0 < self.size <= self.vram


def _load(name: str, num_ctx: int) -> _Load | None:
    """Load ``name`` with a ``num_ctx`` context and read back what it took.

    ``None`` when Ollama refuses the load (too large for this machine's memory);
    a connection failure or timeout raises.
    """
    from ollama import ResponseError

    client = _sync_client(_LOAD_TIMEOUT_S)
    try:
        # An empty prompt only loads the model.
        client.generate(name, prompt="", options={"num_ctx": num_ctx})
    except ResponseError:
        return None
    for model in client.ps().models:
        if _matches(model.model or "", name):
            return _Load(model.context_length or num_ctx, model.size or 0, model.size_vram or 0)
    return None


def _record(name: str, num_ctx: int, loads: dict[int, tuple[int, int] | None]) -> _Load | None:
    """Load ``name`` with ``num_ctx`` and note what it took in ``loads``."""
    found = _load(name, num_ctx)
    loads[num_ctx] = (found.size, found.vram) if found else None
    return found


def _largest_on_gpu(name: str, maximum: int, loads: dict[int, tuple[int, int] | None]) -> int:
    """The largest context, up to ``maximum``, that Ollama keeps entirely on the GPU.

    Ollama places each load itself and reports where it went, so it decides,
    not an estimate (memory per token differs between models and between small
    and large contexts, and a load that spills reports sizes unlike one that
    fits). One load at the maximum settles it when the GPU has room. Otherwise
    the answer lies between a load that fits and one that spills, and halving
    the gap narrows it to within an eighth. Below ``MIN_NUM_CTX`` it does not
    look. Every load is noted in ``loads``.
    """
    top = _record(name, maximum, loads)
    if top is not None and top.fits:
        return top.num_ctx
    low = _record(name, MIN_NUM_CTX, loads) if maximum > MIN_NUM_CTX else None
    if low is None or not low.fits:
        # Too large for the GPU at any useful size: part of it runs on the CPU.
        return min(maximum, MIN_NUM_CTX)
    fits, spills = low.num_ctx, maximum
    for _ in range(_MAX_PROBES):
        if spills - fits <= fits // 8:
            break
        guess = (fits + spills) // 2 // 1024 * 1024
        probe = _record(name, guess, loads)
        if probe is not None and probe.fits:
            fits = probe.num_ctx
        else:
            spills = guess
    return fits


def _measured_path():
    from makker.paths import state_home

    return state_home() / "ollama-context.json"


def _measured() -> dict:
    """Measured loads, keyed by machine, Ollama host and version, and model digest."""
    with contextlib.suppress(OSError, ValueError):
        data = json.loads(_measured_path().read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    return {}


def _remember(key: str, value: dict) -> None:
    path = _measured_path()
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({**_measured(), key: value}, indent=1), encoding="utf-8")


def _matches(installed: str, name: str) -> bool:
    # Installed tags carry a version (e.g. "llama3.1:latest"); match a bare name
    # against the tag's base so "llama3.1" finds "llama3.1:latest".
    if installed == name:
        return True
    return ":" not in name and installed.split(":", 1)[0] == name


async def is_installed(name: str) -> bool:
    """True if ``name`` (a bare model name or full tag) is already pulled."""
    return any(_matches(installed, name) for installed in await installed_models())


async def pull(name: str) -> AsyncIterator[PullProgress]:
    """Stream a model pull, yielding ``PullProgress`` until it completes.

    Raises whatever the ``ollama`` client raises (e.g. a connection error).
    """
    stream = await _client().pull(name, stream=True)
    async for chunk in stream:
        status = getattr(chunk, "status", None) or ""
        total = getattr(chunk, "total", None)
        completed = getattr(chunk, "completed", None)
        fraction = completed / total if total and completed is not None else None
        yield PullProgress(status=status, fraction=fraction)
