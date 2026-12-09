"""Plugins: what a session's agent is composed from.

A ``Plugin`` adds to a session: guides, hints for the agent, tools, subagents,
and the Julia packages it asks for. Every part is optional, and every plugin
is read the same way. ``build_agent`` collects what the plugins that apply to
the current surface bring.

A plugin reaches the agent four ways: as a folder the project lists
(``makker.plugins.folder``), passed in directly, discovered from an installed
package's entry points (``discover_plugins``), or built from a host
application's declarative tool specs (``http_tool_plugin``). The second and
third carry in-process Python tools; the last lets an application in any
language expose its own routines over HTTP.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from langchain_core.tools import BaseTool

    from makker.session import Session

# A tool factory takes the live session (some tools need it, some ignore it) and
# returns the tool to register.
ToolFactory = Callable[["Session"], "BaseTool"]
SubagentFactory = Callable[["Session"], dict[str, Any]]


@dataclass(frozen=True)
class Branding:
    """How a front end introduces the session on its welcome screen.

    An application built on Makker is what the user thinks they opened; the
    plugins underneath are an implementation detail. Declaring branding on a
    plugin lets that application name itself and offer starter prompts for
    its own workflow instead of the plugins'.

    Every field is optional and each one falls back on its own: an empty
    ``display_name`` keeps the plugins' titles, an empty ``tagline`` keeps the
    front end's standard blurb, and empty ``example_prompts`` keeps the
    plugins'. ``example_prompts`` are phrased the way a user would type them,
    short and runnable, and should follow the workflow the plugin's prompt
    describes.
    """

    display_name: str = ""
    tagline: str = ""
    example_prompts: tuple[str, ...] = ()


@dataclass(frozen=True)
class JuliaPackages:
    """The Julia packages a plugin asks for.

    ``env`` is a folder whose ``Project.toml`` lists them with their bounds (a
    plugin folder's ``julia_env/``, with its warm-up package beside it; a
    local package goes in its ``[sources]`` by path). ``imports`` is what a
    session can ``using``, and ``package`` the plugin's own, whose version and
    source a session names.

    ``warm_package`` is loaded in the background when Julia starts. Naming one
    only makes the session *load* it early; what makes the first call fast is
    the package baking its own hot paths with a
    ``PrecompileTools.@compile_workload``, the way ``Makker<Sim>`` does.
    Without a workload, ``Pkg.precompile`` caches the module's top level but
    none of the type-specialised inference behind its entry points, and the
    first real call pays that in full.
    """

    env: Path | None = None
    imports: tuple[str, ...] = ()
    package: str = ""
    warm_package: str = ""


@dataclass(frozen=True)
class Plugin:
    """What one plugin adds to a session. The same fields as a plugin folder's
    ``plugin.toml``, and what only Python can give (tools, subagents).

    ``title`` and ``description`` say what it is; ``hints`` is its word to the
    agent, which goes into the system prompt under the title. ``needs`` are
    lines on what it needs on this machine and whether that is there (a
    folder's are worked out when it is loaded). ``review_hints`` are
    plausibility ranges for the session reviewer, and ``example_prompts``
    starter tasks for a welcome screen, phrased as a user would.

    ``skill_dirs`` are ``(path, label)`` pairs in the form the skills
    middleware expects. ``julia`` is the Julia packages it asks for.
    ``surfaces`` restricts the plugin to certain front ends (``"tui"``,
    ``"web"``, ``"cli"``); empty means it applies to every surface.

    ``warm_code`` are Julia snippets run in the background once the packages are
    loaded and the GL context is up. This is for what precompilation cannot reach:
    code a workload cannot run because it only exists at top level in ``Main`` (a
    script the tools ``include``), or specialisations that depend on values a bake
    has no way to produce. Each snippet is best-effort and must be cheap enough
    that a user who types quickly does not wait behind it -- the kernel evaluates
    serially, so a slow snippet delays their first call rather than helping it.
    """

    name: str
    title: str = ""
    description: str = ""
    hints: str = ""
    review_hints: str = ""
    example_prompts: tuple[str, ...] = ()
    needs: tuple[str, ...] = ()
    skill_dirs: tuple[tuple[str, str], ...] = ()
    julia: JuliaPackages | None = None
    tools: tuple[ToolFactory, ...] = ()
    subagents: tuple[SubagentFactory, ...] = ()
    warm_code: tuple[str, ...] = ()
    surfaces: tuple[str, ...] = ()
    branding: Branding | None = None

    @property
    def label(self) -> str:
        """What it is called where a person reads it."""
        return self.title or self.name


def select_for_surface(plugins: Sequence[Plugin], surface: str) -> list[Plugin]:
    """The plugins that apply to ``surface``: unrestricted ones plus those that name it."""
    return [plugin for plugin in plugins if not plugin.surfaces or surface in plugin.surfaces]


def collect_tools(plugins: Sequence[Plugin], session: Session) -> list[BaseTool]:
    return [factory(session) for plugin in plugins for factory in plugin.tools]


def collect_skill_dirs(plugins: Sequence[Plugin]) -> list[tuple[str, str]]:
    return [pair for plugin in plugins for pair in plugin.skill_dirs]


def collect_warm_code(plugins: Sequence[Plugin]) -> list[str]:
    """The plugin-provided Julia snippets to run at session start, in order."""
    return [code for plugin in plugins for code in plugin.warm_code if code.strip()]


def collect_subagents(plugins: Sequence[Plugin], session: Session) -> list[dict[str, Any]]:
    return [factory(session) for plugin in plugins for factory in plugin.subagents]


def collect_branding(plugins: Sequence[Plugin]) -> Branding | None:
    """The welcome-screen identity for these layers, field by field.

    Later layers win per field, so an application layered on top of a plugin
    can rename the session without also having to restate its example prompts.
    ``None`` when no layer declares anything, which is the unbranded run every
    front end already handles.
    """
    declared = [plugin.branding for plugin in plugins if plugin.branding is not None]
    if not declared:
        return None
    merged = Branding()
    for branding in declared:
        merged = Branding(
            display_name=branding.display_name or merged.display_name,
            tagline=branding.tagline or merged.tagline,
            example_prompts=branding.example_prompts or merged.example_prompts,
        )
    return merged


# Entry-point group an installed package publishes its plugins under.
PLUGIN_ENTRY_POINT_GROUP = "makker.plugins"
# Groups an earlier Makker read and this one does not: what is published there
# is said, or it would look like a package that is not installed.
OLD_ENTRY_POINT_GROUPS = ("makker.simulators", "makker.extensions")


@cache
def _published() -> tuple[tuple[str, Any], ...]:
    """What installed packages publish under the plugin entry point, by entry
    name: a ``Plugin``, or the ``Path`` of a plugin folder the package ships.

    Each entry point resolves to one of those or to a zero-argument callable
    that returns one. A broken entry point is warned about and skipped rather
    than failing the whole session: one bad plugin must not cost the user
    every other tool. The warning matters as much as the skip, because a
    plugin that fails to load is otherwise indistinguishable from one that
    is not installed, and the usual cause is a setup step the user can fix
    (an unset environment variable, a missing data folder).
    """
    import importlib.metadata as importlib_metadata

    found: list[tuple[str, Any]] = []
    try:
        entry_points = importlib_metadata.entry_points(group=PLUGIN_ENTRY_POINT_GROUP)
        for group in OLD_ENTRY_POINT_GROUPS:
            for old in importlib_metadata.entry_points(group=group):
                print(
                    f"warning: skipping plugin {old.name!r}: it is published under {group}, "
                    f"which this Makker does not read; plugins go under {PLUGIN_ENTRY_POINT_GROUP}",
                    file=sys.stderr,
                )
    except Exception as exc:
        print(f"warning: could not read installed plugins: {exc}", file=sys.stderr)
        return ()
    for entry_point in entry_points:
        try:
            loaded = entry_point.load()
            ready = isinstance(loaded, (Plugin, os.PathLike))
            published = loaded if ready or not callable(loaded) else loaded()
        except Exception as exc:
            print(f"warning: skipping plugin {entry_point.name!r}: {exc}", file=sys.stderr)
            continue
        if not isinstance(published, (Plugin, os.PathLike)):
            print(
                f"warning: skipping plugin {entry_point.name!r}: it resolved to "
                f"{type(published).__name__}, not a Plugin or a plugin folder's path",
                file=sys.stderr,
            )
            continue
        found.append((entry_point.name, published))
    return tuple(found)


def discover_plugins() -> list[Plugin]:
    """Plugins published by installed packages under the plugin entry point."""
    return [published for _, published in _published() if isinstance(published, Plugin)]


def discover_folders() -> list[Path]:
    """Plugin folders that installed packages ship and publish under the plugin
    entry point: found by name like the ones Makker ships."""
    return [Path(published) for _, published in _published() if not isinstance(published, Plugin)]


# ---------------------------------------------------------------------------
# Host context: what the application the agent is embedded in has selected.

# The plugin name reserved for host context, so a host that changes its
# selection mid-session can replace exactly this layer and leave the rest.
HOST_CONTEXT_PLUGIN = "host-context"


def host_context_plugin(context: dict[str, Any] | None) -> Plugin | None:
    """The host application's current selection, as a system-prompt layer.

    ``None`` when there is nothing to say, so callers can splice the result into
    a plugin list without a special case for the unembedded run.

    A section of the prompt rather than a message in the conversation, because the
    selection is a fact about the present: rebuilding with a new one leaves no
    stale copy for the model to find later in its own history.
    """
    if not context:
        return None
    body = json.dumps(context, indent=2, sort_keys=True)
    fragment = (
        "## The host application's selection\n\n"
        "This session was opened from an application that has these objects "
        "selected. The values are that application's own identifiers: pass them "
        "verbatim to its tools instead of inventing identifiers or asking the "
        "user to repeat them. When the user refers to one of these objects "
        "without naming it, this is what they mean.\n\n"
        f"```json\n{body}\n```\n\n"
        "This is the selection as it stands now, and supersedes any identifier "
        "mentioned earlier in the conversation."
    )
    return Plugin(name=HOST_CONTEXT_PLUGIN, hints=fragment)


def replace_host_context(plugins: Sequence[Plugin], context: dict[str, Any] | None) -> list[Plugin]:
    """``plugins`` with its host-context layer swapped for ``context``.

    The layer goes last; the others keep their order. Where it sits does not
    matter, because the plugins' sections of the prompt are independent.
    """
    others = [plugin for plugin in plugins if plugin.name != HOST_CONTEXT_PLUGIN]
    fresh = host_context_plugin(context)
    return [*others, fresh] if fresh is not None else others


# ---------------------------------------------------------------------------
# Declarative HTTP tools: turn an application's tool specs into agent tools.


@dataclass(frozen=True)
class HttpToolSpec:
    """A host application's operation, exposed to the agent as an HTTP-backed tool."""

    name: str
    description: str
    endpoint: str
    # JSON-schema-like parameter map: ``{name: {"type": "...", "description": "...",
    # "required": bool, "default": ...}}``.
    parameters: dict[str, dict[str, Any]] = field(default_factory=dict)


_PY_TYPES: dict[str, type] = {
    "string": str,
    "number": float,
    "integer": int,
    "boolean": bool,
    "object": dict,
    "array": list,
}


def http_tool_plugin(
    name: str,
    specs: Sequence[HttpToolSpec],
    *,
    client: Any | None = None,
    surfaces: tuple[str, ...] = (),
) -> Plugin:
    """Build a plugin whose tools call a host application's HTTP endpoints.

    ``client`` is an optional ``httpx.AsyncClient`` (or anything with a matching
    async ``post``); when omitted, each call opens and closes its own client.
    This is how an application written in any language gives the agent its
    routines: it sends the specs, and the agent gets tools that POST to them.
    """
    tools = tuple(_http_tool_factory(spec, client) for spec in specs)
    return Plugin(name=name, tools=tools, surfaces=surfaces)


def _http_tool_factory(spec: HttpToolSpec, client: Any | None) -> ToolFactory:
    tool = _build_http_tool(spec, client)
    return lambda _session: tool


def _build_http_tool(spec: HttpToolSpec, client: Any | None) -> BaseTool:
    from langchain_core.tools import StructuredTool

    args_model = _args_model(spec.name, spec.parameters)

    async def _call(**kwargs: Any) -> str:
        import httpx

        owned = client is None
        # A host routine can run for minutes (a solve, a render); httpx's 5 s default
        # reported such a call as unreachable, and a retry could repeat its effect.
        # An unreachable host still fails fast on connect.
        http = client or httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=10.0))
        try:
            response = await http.post(spec.endpoint, json=kwargs)
            response.raise_for_status()
            return response.text
        except httpx.HTTPStatusError as exc:
            # Return the failure as the tool result so the model can recover (retry,
            # adjust, or explain) instead of aborting the whole turn.
            body = exc.response.text[:500]
            return f"The '{spec.name}' endpoint returned HTTP {exc.response.status_code}: {body}"
        except httpx.TimeoutException:
            return (
                f"The '{spec.name}' endpoint did not answer in time. It may still be "
                "running, so check its effect before calling it again."
            )
        except httpx.HTTPError as exc:
            return f"The '{spec.name}' endpoint could not be reached: {exc}"
        finally:
            if owned:
                await http.aclose()

    return StructuredTool.from_function(
        coroutine=_call,
        name=spec.name,
        description=spec.description,
        args_schema=args_model,
    )


def _args_model(tool_name: str, parameters: dict[str, dict[str, Any]]) -> type:
    from pydantic import Field, create_model

    fields: dict[str, Any] = {}
    for param_name, param in parameters.items():
        param = param or {}
        py_type = _PY_TYPES.get(str(param.get("type")), str)
        description = str(param.get("description") or "")
        if param.get("required", True):
            fields[param_name] = (py_type, Field(..., description=description))
        else:
            fields[param_name] = (
                py_type | None,
                Field(param.get("default"), description=description),
            )
    return create_model(f"{tool_name}_args", **fields)
