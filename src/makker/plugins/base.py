"""Plugins: the layers an agent is composed from.

The agent for a session is built from layers: the base tools and skills, the
active simulator, the front end (surface), and whatever a host application adds.
Each layer is a ``Plugin`` that can contribute tools, skills, subagents, and
a fragment of the system prompt. ``build_agent`` collects the contributions of
every plugin that applies to the current surface.

A plugin reaches the agent three ways: passed in directly, discovered from
an installed package's entry points (``discover_plugins``), or built from a
host application's declarative tool specs (``http_tool_plugin``). The first
two carry in-process Python tools; the third lets an application in any language
expose its own routines over HTTP.

A simulator is a plugin too: one that names the Julia packages a session
loads and a folder with its ``julia_env/`` and ``skills/`` (see
``makker.simulators``). A project's first simulator leads its session.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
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
    simulator underneath is an implementation detail. Declaring branding on a
    plugin lets that application name itself and offer starter prompts for
    its own workflow instead of the simulator's.

    Every field is optional and each one falls back on its own: an empty
    ``display_name`` keeps the simulator's name, an empty ``tagline`` keeps the
    front end's standard blurb, and empty ``example_prompts`` keeps the
    simulator's. ``example_prompts`` are phrased the way a user would type them,
    short and runnable, and should follow the workflow the plugin's prompt
    describes.
    """

    display_name: str = ""
    tagline: str = ""
    example_prompts: tuple[str, ...] = ()


@dataclass(frozen=True)
class Plugin:
    """One layer's contributions to a session's agent.

    ``surfaces`` restricts the plugin to certain front ends (``"tui"``,
    ``"web"``, ``"cli"``); empty means it applies to every surface. ``skill_dirs``
    are ``(path, label)`` pairs in the form the skills middleware expects.
    ``dependencies`` are paths to local Julia package roots or their
    ``Project.toml`` files; the launcher reads the package metadata from that
    path and adds it to the active Julia env before launch.

    ``warm_packages`` are Julia package names to ``using`` at session start,
    alongside the simulator's own warm package. Declaring one only makes the
    session *load* it early; what makes the first call fast is the package
    baking its own hot paths with a ``PrecompileTools.@compile_workload``, the
    way ``Makker<Sim>`` does. Without a workload, ``Pkg.precompile`` caches
    the module's top level but none of the type-specialised inference behind its
    entry points, and the first real call pays that in full.

    ``warm_code`` are Julia snippets run in the background once the packages are
    loaded and the GL context is up. This is for what precompilation cannot reach:
    code a workload cannot run because it only exists at top level in ``Main`` (a
    script the tools ``include``), or specialisations that depend on values a bake
    has no way to produce. Each snippet is best-effort and must be cheap enough
    that a user who types quickly does not wait behind it -- the kernel evaluates
    serially, so a slow snippet delays their first call rather than helping it.
    """

    name: str
    tools: tuple[ToolFactory, ...] = ()
    skill_dirs: tuple[tuple[str, str], ...] = ()
    dependencies: tuple[Path, ...] = ()
    warm_packages: tuple[str, ...] = ()
    warm_code: tuple[str, ...] = ()
    subagents: tuple[SubagentFactory, ...] = ()
    prompt_fragment: str = ""
    ui_actions: tuple[str, ...] = ()
    surfaces: tuple[str, ...] = ()
    branding: Branding | None = None

    # What a simulator adds to the above. Its folder (``module_dir``) holds
    # ``julia_env/`` (the env template with its warm package) and ``skills/``.
    display_name: str = ""
    module_dir: Path | None = None
    package_imports: tuple[str, ...] = ()
    primary_package: str = ""
    # Short orientation for the system prompt.
    domain_hints: str = ""
    # Plausibility ranges for the session reviewer (the critic prompt).
    review_hints: str = ""
    # The env's warm package (``"MakkerJutulDarcy"``), loaded in the background at
    # session start; its baked solve and plot make the first call fast. Empty
    # means no warm-up.
    warm_package: str = ""
    # Starter tasks for a welcome screen, phrased as a user would. The first
    # should simulate and plot, so a new user sees the whole loop.
    example_prompts: tuple[str, ...] = ()

    @property
    def julia_env_template_path(self) -> Path:
        assert self.module_dir is not None, f"{self.name} is not a simulator"
        return self.module_dir / "julia_env"

    @property
    def skills_dir(self) -> Path:
        assert self.module_dir is not None, f"{self.name} is not a simulator"
        return self.module_dir / "skills"


def simulator_layer(adapter: Plugin) -> Plugin:
    """A simulator beside the session's first, as a layer: its skills, its hints and
    its warm package."""
    hints = str(adapter.domain_hints or "").strip()
    packages = ", ".join(adapter.package_imports)
    fragment = (
        f"## {adapter.display_name}\n\n{adapter.display_name} ({packages}) is installed in "
        "the same Julia session."
    )
    return Plugin(
        name=f"simulator:{adapter.name}",
        skill_dirs=((str(adapter.skills_dir), adapter.display_name),),
        warm_packages=(adapter.warm_package,) if adapter.warm_package else (),
        prompt_fragment=f"{fragment}\n\n{hints}" if hints else fragment,
    )


def select_for_surface(plugins: Sequence[Plugin], surface: str) -> list[Plugin]:
    """The plugins that apply to ``surface``: unrestricted ones plus those that name it."""
    return [plugin for plugin in plugins if not plugin.surfaces or surface in plugin.surfaces]


def collect_tools(plugins: Sequence[Plugin], session: Session) -> list[BaseTool]:
    return [factory(session) for plugin in plugins for factory in plugin.tools]


def collect_skill_dirs(plugins: Sequence[Plugin]) -> list[tuple[str, str]]:
    return [pair for plugin in plugins for pair in plugin.skill_dirs]


def collect_dependency_paths(plugins: Sequence[Plugin]) -> list[Path]:
    return [Path(path) for plugin in plugins for path in plugin.dependencies]


def collect_warm_packages(plugins: Sequence[Plugin]) -> list[str]:
    """The plugin-provided Julia packages to load at session start, de-duplicated.

    Order is first-declared-first and duplicates keep their first position, so two
    plugins naming the same package load it once, where the earlier one put it.
    """
    seen: dict[str, None] = {}
    for plugin in plugins:
        for name in plugin.warm_packages:
            if name.strip():
                seen.setdefault(name.strip(), None)
    return list(seen)


def collect_warm_code(plugins: Sequence[Plugin]) -> list[str]:
    """The plugin-provided Julia snippets to run at session start, in order."""
    return [code for plugin in plugins for code in plugin.warm_code if code.strip()]


def collect_subagents(plugins: Sequence[Plugin], session: Session) -> list[dict[str, Any]]:
    return [factory(session) for plugin in plugins for factory in plugin.subagents]


def collect_prompt_fragments(plugins: Sequence[Plugin]) -> list[str]:
    return [plugin.prompt_fragment for plugin in plugins if plugin.prompt_fragment.strip()]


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


# Entry-point group an installed package publishes a Plugin under.
PLUGIN_ENTRY_POINT_GROUP = "makker.plugins"


def discover_plugins() -> list[Plugin]:
    """Plugins published by installed packages under the plugin entry point.

    Each entry point resolves to a ``Plugin`` or a zero-argument callable
    that returns one. A broken entry point is warned about and skipped rather
    than failing the whole session: one bad plugin must not cost the user
    every other tool. The warning matters as much as the skip, because a
    plugin that fails to load is otherwise indistinguishable from one that
    is not installed, and the usual cause is a setup step the user can fix
    (an unset environment variable, a missing data folder).
    """
    import importlib.metadata as importlib_metadata

    plugins: list[Plugin] = []
    try:
        entry_points = importlib_metadata.entry_points(group=PLUGIN_ENTRY_POINT_GROUP)
    except Exception as exc:
        print(f"warning: could not read installed plugins: {exc}", file=sys.stderr)
        return plugins
    for entry_point in entry_points:
        try:
            loaded = entry_point.load()
            plugin = loaded() if not isinstance(loaded, Plugin) and callable(loaded) else loaded
        except Exception as exc:
            print(
                f"warning: skipping plugin {entry_point.name!r}: {exc}",
                file=sys.stderr,
            )
            continue
        if not isinstance(plugin, Plugin):
            print(
                f"warning: skipping plugin {entry_point.name!r}: it resolved to "
                f"{type(plugin).__name__}, not a Plugin",
                file=sys.stderr,
            )
            continue
        plugins.append(plugin)
    return plugins


# ---------------------------------------------------------------------------
# Host context: what the application the agent is embedded in has selected.

# The plugin name reserved for host context, so a host that changes its
# selection mid-session can replace exactly this layer and leave the rest.
HOST_CONTEXT_PLUGIN = "host-context"


def host_context_plugin(context: dict[str, Any] | None) -> Plugin | None:
    """The host application's current selection, as a system-prompt layer.

    ``None`` when there is nothing to say, so callers can splice the result into
    a plugin list without a special case for the unembedded run.

    A prompt fragment rather than a message in the conversation, because the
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
    return Plugin(name=HOST_CONTEXT_PLUGIN, prompt_fragment=fragment)


def replace_host_context(plugins: Sequence[Plugin], context: dict[str, Any] | None) -> list[Plugin]:
    """``plugins`` with its host-context layer swapped for ``context``.

    The layer goes last; the others keep their order. Where it sits does not
    matter, because prompt fragments are independent sections.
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
