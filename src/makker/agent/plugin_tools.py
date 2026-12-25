"""``add_plugin`` and ``remove_plugin``: the agent changes what its session works with.

The change is made through the session's host (``SessionHost.change_plugins``),
which rebuilds the agent when the turn ends. What a plugin tells the agent is
in the tool's reply, so it can be used in the same turn.
"""

from __future__ import annotations

from langchain_core.tools import BaseTool

from makker.agent.prompts import plugin_section
from makker.agent.skills import scan_skills
from makker.agent.tool_output import error_reply_tool
from makker.plugins import finding, listing, requirements
from makker.plugins import folder as plugin_folder
from makker.plugins.folder import PluginError
from makker.session import Session

# How many plugins the tool's description names; a longer list is cut.
_LISTED = 24


def make_plugin_tools(session: Session) -> list[BaseTool]:
    control = session.plugin_control
    workspace = control.workspace

    def host():
        if control.host is None:
            raise PluginError("this session cannot change its plugins")
        return control.host

    @error_reply_tool
    async def add_plugin(name: str, restart: bool = False) -> str:
        """Add a plugin to this session and project: a simulator or program with its guides and
        tools. Use it when the task needs one that is not here. The reply says what it
        brings and where its guides are.

        Args:
            name: A name from the list below, or the path of a plugin folder.
            restart: True to restart Julia when the reply says the plugin needs that. The
                session's state is lost.
        """
        try:
            listing.with_plugin(control.entries(), name, workspace)
        except PluginError as exc:
            return f"ERROR: {exc}. {_can_be_added(workspace, control.entries())}"
        try:
            before, julia = host().plugin_entries, _process(session)
            entries = await host().change_plugins(add=name, by="agent", restart=restart)
        except PluginError as exc:
            return f"ERROR: {exc}."
        entry = listing.entry_for(name, workspace)
        if entries == before:
            return f"{name} is already one of this session's plugins."
        had = {item.name for item in finding.load(before, workspace).folders}
        return "\n\n".join(
            _added(session, workspace, item, restarted=_process(session) != julia)
            for item in finding.load([entry], workspace).folders
            if item.name not in had
        ) or (
            f"{name} was already in this session, brought by another plugin. Now it is "
            "listed on its own too."
        )

    @error_reply_tool
    async def remove_plugin(name: str) -> str:
        """Remove a plugin from this session and project. Its guides and tools go from your
        next turn; what it installed stays.

        Args:
            name: The plugin's name.
        """
        try:
            await host().change_plugins(remove=name, by="agent")
        except PluginError as exc:
            listed = ", ".join(control.entries()) or "none"
            return f"ERROR: {exc}. This session's plugins: {listed}."
        if not _own_agent(session):
            return f"Removed {name}. Its guides are gone."
        return f"Removed {name}. Its guides and tools are gone from your next turn."

    told = add_plugin.description

    def refresh() -> None:
        # The tools are built again when the session's list changes; a plugin
        # folder the user adds meanwhile counts from their next message.
        add_plugin.description = told + "\n\n" + _can_be_added(workspace, control.entries())

    refresh()
    control.refresh = refresh
    return [add_plugin, remove_plugin]


def _can_be_added(workspace, entries: tuple[str, ...]) -> str:
    offers = [offer for offer in listing.offers(workspace, entries) if offer.name not in entries]
    if not offers:
        return "There is nothing more to add; a plugin folder can be added by its path."
    lines = [
        f"- {offer.name}: {offer.label}. {offer.description}".rstrip(". ") + "."
        for offer in offers[:_LISTED]
    ]
    if len(offers) > _LISTED:
        lines.append(f"- and {len(offers) - _LISTED} more")
    return "Can be added:\n" + "\n".join(lines)


def _own_agent(session: Session) -> bool:
    """Whether Makker's own agent calls these tools. Another agent's
    instructions and tools are not Makker's to change at its next turn."""
    return getattr(session.plugin_control.host, "agent", None) is not None


def _process(session: Session) -> int | None:
    """Which Julia process the session has: it changes when Julia starts again."""
    julia = session.julia
    return getattr(getattr(julia, "kernel", julia), "generation", None)


def _added_environment(session: Session, item, *, restarted: bool) -> str:
    """What the agent is told about a plugin with a Julia environment it just added."""
    from makker.julia import prepared

    name, package = item.label, item.julia_package
    if session.julia is None:
        return (
            f"Added {name} to the project. This session has no Julia, so its Julia "
            "packages are not used here."
        )
    env = getattr(session.plugin_control.host, "julia_env", None)
    own = prepared.apart(session.plugin_control.workspace).get(item.name)
    if own is not None:
        parts = [
            f"Added {name}. Its packages do not fit in this project's Julia environment, "
            f"so they are in one of their own at {own}. `reset_julia(environment="
            f'"{item.name}")` starts Julia on it, and `julia --project={own}` in a job '
            "runs a script there."
        ]
    elif env is None:
        parts = [
            f"Added {name}. This session's Julia environment is not one Makker made, so "
            f"it is left as it is: add {package} to it with `Pkg.add` in `run_julia`."
        ]
    else:
        parts = [
            f"Added {name}: its packages are in this project's Julia environment. "
            f"Load it with `using {package}` in `run_julia`."
        ]
        if restarted:
            parts.append("Julia was started again for it, so what the REPL held is gone.")
        if getattr(session.julia, "chosen", None) is not None:
            parts.append(
                'Julia is on another environment now: `reset_julia(environment="project")` '
                "takes it back."
            )
        left = prepared.base_left_out(env) if prepared.followed(env) == item.name else []
        if left:
            parts.append(f"Not in that environment, since {name} rules them out: {_and(left)}.")
    if item.hints:
        parts.append(item.hints)
    parts += _guides(item)
    if _own_agent(session):
        parts.append("From your next turn: its place in your instructions.")
    return "\n\n".join(parts)


def _guides(item) -> list[str]:
    """The paragraph on the guides of a plugin just added: none when it has none."""
    skills = scan_skills((str(path), item.label) for path in item.skill_dirs)
    if not skills:
        return []
    guides = "\n".join(f"- {s.name}: {s.description} ({s.path})" for s in skills)
    return [f"Its guides, to read before the first use of what they cover:\n{guides}"]


def _and(names: list[str]) -> str:
    return ", ".join(names[:-1]) + (" and " if names[1:] else "") + names[-1]


def _added(session: Session, workspace, item, *, restarted: bool = False) -> str:
    """What the agent is told about a plugin it just added, or one that came with it."""
    from makker.workspace import load_workspace_config

    if item.julia_env is not None:
        return _added_environment(session, item, restarted=restarted)
    needs = requirements.check(
        item,
        workspace,
        load_workspace_config(workspace).executables,
        julia=session.julia is not None,
    )
    parts = [f"Added {item.label}."]
    if about := plugin_section(plugin_folder.plugin(item, needs)):
        parts.append(about)
    parts += _guides(item)
    if not _own_agent(session):
        if item.servers:
            parts.append(
                f"Not started here: its MCP servers ({', '.join(item.servers)}), which only "
                f"Makker's own agent gets. Your own agent can add them from {item.path}."
            )
        return "\n\n".join(parts)
    later = ["its place in your instructions"]
    if item.servers:
        later.insert(0, f"the tools of its MCP server{'s' if len(item.servers) > 1 else ''}")
    if item.python_packages and session.python is None:
        later.insert(0, "the Python REPL it needs")
    parts.append(f"From your next turn: {' and '.join(later)}.")
    return "\n\n".join(parts)
