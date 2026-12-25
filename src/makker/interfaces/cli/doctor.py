"""``makker doctor``: diagnose a workspace's setup.

One command a user can run (and paste the output of) when launch fails.
Each check prints PASS / WARN / FAIL with a one-line remediation, so the
common setup mistakes are obvious without reading a traceback.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from makker.display import (
    has_display,
    plotting_display_available,
    xvfb_opted_out,
)
from makker.interfaces.cli._helpers import (
    add_plugin_flags,
    add_workspace_flags,
    env_plugins,
    named_plugins,
)
from makker.julia.requirements import check_julia, min_version_str
from makker.models import key_env_var, provider_info, provider_of
from makker.paths import workspace_root
from makker.settings_files import SettingsFileError
from makker.workspace import (
    WorkspaceConfig,
    anew,
    load_workspace_config,
    resolve_julia_project,
    user_owns_root_project,
    warm_failure_is_current,
)

PASS = "PASS"
WARN = "WARN"
FAIL = "FAIL"

_MARK = {PASS: "[ok]  ", WARN: "[warn]", FAIL: "[FAIL]"}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="makker doctor",
        description="Check that this workspace is ready to run Makker.",
    )
    add_plugin_flags(
        parser,
        help="Check the project as if this plugin were on its list too; the list is "
        "left as it is. Repeat it for more.",
    )
    parser.add_argument(
        "--model",
        help="Model to check (provider:model; default: the one this workspace uses).",
    )
    add_workspace_flags(parser)
    return parser


class _Report:
    def __init__(self) -> None:
        self.worst = PASS

    def line(self, status: str, label: str, detail: str = "", fix: str = "") -> None:
        if status == FAIL or (status == WARN and self.worst != FAIL):
            self.worst = status
        msg = f"{_MARK[status]} {label}"
        if detail:
            msg += f": {detail}"
        print(msg)
        if fix and status != PASS:
            print(f"        -> {fix}")


def run(args: argparse.Namespace) -> int:
    from makker.plugins import listing

    ws = workspace_root()
    config = load_workspace_config(ws)
    listed = listing.project_list(ws, config)
    entries = (*listed, *(name for name in named_plugins(args) if name not in listed))
    wanted = env_plugins(ws, entries)

    report = _Report()
    print(f"makker doctor - workspace: {ws}\n")
    try:
        _check_model_and_key(report, args.model or _resolve_model_id(config))
    except SettingsFileError as exc:
        report.line(FAIL, "user config", str(exc), "fix the file")
    julia = _check_julia(report, ws, wanted)
    _check_plugins(report, ws, entries, config, julia=julia is not None)
    project = None
    if julia is not None:
        project = _check_julia_project(report, ws, wanted)
        _check_packages_resolved(report, project, wanted)
        _check_env_current(report, ws, project, wanted)
        _check_sysimage(report, ws, project, config)
        _check_plotting_display(report)
    _check_python(report, ws, config)
    _check_mcp_servers(report, ws)

    # Confirm Julia actually boots in this env; catches a broken/half-resolved
    # manifest before the agent starts the kernel.
    if julia is not None and project is not None:
        _check_julia_runs(report, project)
        _check_fast_startup(report, project, julia.version_str)
    return _verdict(report)


def _check_plugins(
    report: _Report, ws: Path, entries: tuple[str, ...], config: WorkspaceConfig, *, julia: bool
) -> None:
    """A row for each of the project's plugins: what it needs, and whether it
    is there. A missing program or package is a warning: the session starts
    without it and the agent is told what is missing.
    """
    from makker.julia import prepared
    from makker.plugins import folder as plugin_folder

    if not entries:
        report.line(PASS, "Plugins", "none (a general session)")
    loaded = plugin_folder.load(entries, ws)
    for problem in loaded.problems:
        report.line(WARN, "Plugins", problem, "`makker plugins` lists what can be added")
    own = prepared.apart(ws)
    for folder in loaded.folders:
        needs = plugin_folder.requirements(folder, ws, config.executables, julia=julia)
        missing = [need for need in needs if not need.ready and not need.optional]
        if not missing:
            where = f"its Julia packages in {own[folder.name]}" if folder.name in own else ""
            report.line(PASS, folder.label, where or ("ready" if needs else ""))
        for need in missing:
            report.line(WARN, folder.label, f"{need.what} is missing", need.detail)


def _check_python(report: _Report, ws: Path, config: WorkspaceConfig) -> None:
    """The project's Python REPL: whether its environment is there or can be made."""
    from makker.python.env import env_python, find_uv, python_env_dir

    if config.python is False:
        report.line(PASS, "Python REPL", "turned off in the workspace config")
    elif env_python(python_env_dir(ws)).exists():
        report.line(PASS, "Python REPL", str(python_env_dir(ws)))
    elif find_uv() is not None:
        report.line(PASS, "Python REPL", "its environment is made on first use")
    else:
        report.line(
            FAIL,
            "Python REPL",
            "`uv` is not on PATH, and it makes the project's Python environment",
            "Install uv from https://docs.astral.sh/uv/",
        )


def _verdict(report: _Report) -> int:
    print()
    if report.worst == FAIL:
        print("Setup has problems — fix the [FAIL] items above, then re-run `makker doctor`.")
        return 1
    if report.worst == WARN:
        print("Setup looks usable, but see the [warn] items above.")
        return 0
    print("All checks passed. You're ready to run `makker`.")
    return 0


def _check_mcp_servers(report: _Report, ws: Path) -> None:
    """Start each configured MCP server once; one that fails is a warning, not a failure.

    A session starts without a server that fails, so it never stops Makker.
    """
    from makker.mcp_servers import CONNECTED, OFF, load_servers

    try:
        entries = load_servers(ws)
    except SettingsFileError as exc:
        report.line(WARN, "MCP servers", str(exc), "fix the file, or `makker mcp remove <name>`")
        return
    if not any(entry.enabled for entry in entries):
        return
    import asyncio

    from makker.interfaces.cli.mcp import check_servers

    for status in asyncio.run(check_servers(entries, ws)):
        if status.state == OFF:
            continue
        label = f"MCP server {status.name}"
        if status.state == CONNECTED:
            report.line(PASS, label, status.line().split(": ", 1)[1])
        else:
            report.line(
                WARN,
                label,
                status.state + (f": {status.detail}" if status.detail else ""),
                f"`makker mcp get {status.name}` shows its entry; sessions start without it",
            )


def _check_julia(report: _Report, ws: Path, wanted: list):
    """Julia on this machine: the check, or ``None`` where sessions have none.
    Needed where a plugin brings Julia packages; a session without it works in
    Python."""
    from makker.julia import prepared
    from makker.julia.requirements import julia_on_machine

    needed = bool(wanted)
    status = FAIL if needed else PASS
    if not julia_on_machine():
        names = ", ".join(plugin.label for plugin in wanted)
        detail = "none: sessions here work in Python, and `makker setup` fetches Julia"
        if needed:
            detail = f"none, and {names} need it"
        report.line(status, "Julia", detail, "`makker setup` fetches Julia for Makker's own use.")
        return None
    julia = check_julia()
    if not julia.ok:
        detail = f"{julia.version_str or julia.error} (need {min_version_str()}+)"
        report.line(FAIL if needed else WARN, "Julia", detail, _FETCH_NEWER)
        return None
    used = f"{julia.version_str} ({_which_julia(julia.path)})"
    if switched := prepared.julia_changed(ws):
        report.line(WARN, "Julia", switched)
    unprepared = prepared.unprepared(ws, wanted)
    due = [plugin.label for plugin in unprepared]
    if not prepared.ready():
        due.insert(0, "the base packages")
    if due:
        command = "makker setup" + "".join(f" --with {plugin.name}" for plugin in unprepared)
        report.line(
            WARN,
            "Julia",
            f"{used}; not prepared on this machine: {', '.join(due)}",
            f"`{command}` prepares them; else the first Julia call does, in minutes.",
        )
    else:
        report.line(PASS, "Julia", f"{used}, its packages prepared")
    return julia


_FETCH_NEWER = "`makker setup` fetches a newer one for Makker's own use."


def _which_julia(path: str | None) -> str:
    """Where the Julia in use is, and whose: the one on PATH, or Makker's own."""
    from makker.julia.fetch import is_own

    return f"{path}, {'the one `makker setup` fetched' if is_own(path) else 'on PATH'}"


def _resolve_model_id(config) -> str:
    """The model this workspace will use (same precedence as the agent)."""
    # Lazy: builder pulls in deepagents, too heavy to import on every CLI call.
    from makker.models import resolve_model
    from makker.user_config import load_user_config

    return resolve_model(None, workspace_model=config.model, user_model=load_user_config().model)


def _check_model_and_key(report: _Report, model_id: str) -> None:
    """Report the resolved model and whether its provider's credential is ready."""
    info = provider_info(model_id)
    label = info.label if info else (provider_of(model_id) or "unknown provider")
    report.line(PASS, "Model", f"{model_id} ({label})")

    if info is not None and info.local:
        _check_ollama(report, model_id)
        return

    env_var = key_env_var(model_id)
    if env_var is None:
        report.line(
            WARN,
            "Provider API key",
            f"unknown provider for {model_id}",
            "Make sure the right langchain-<provider> package is installed and the key is set.",
        )
        return
    if os.environ.get(env_var):
        report.line(PASS, "Provider API key", f"{env_var} set")
        if info is not None and info.base_url:
            _check_endpoint(report, model_id, info.base_url, os.environ[env_var])
    else:
        report.line(
            FAIL,
            "Provider API key",
            f"{env_var} not set for {label}",
            f"Set it with `makker key {provider_of(model_id) or '<provider>'}`, add it to "
            "your shell or .env, or pick a model in the app to be prompted for it.",
        )


def _check_endpoint(report: _Report, model_id: str, base_url: str, key: str) -> None:
    """Report whether an OpenAI-compatible endpoint answers, takes the key, and
    serves the model."""
    from makker.endpoints import probe

    try:
        served = {m["id"] for m in probe(base_url, key)}
    except ValueError as exc:
        report.line(
            FAIL,
            "Endpoint",
            str(exc),
            "Check the address in providers.toml and the key, and that this computer "
            "can reach the server (some are only open from their own network or VPN).",
        )
        return
    name = model_id.partition(":")[2]
    if name in served:
        report.line(PASS, "Endpoint", f"{base_url} serves {name}")
    else:
        report.line(
            FAIL,
            "Endpoint",
            f"{base_url} does not list {name}",
            f"Pick one it lists: {', '.join(sorted(served)[:8]) or 'none'}.",
        )


def _check_ollama(report: _Report, model_id: str) -> None:
    import asyncio

    from makker import ollama_client
    from makker.models import is_ollama_cloud

    name = ollama_client.model_name(model_id)
    if not asyncio.run(ollama_client.is_reachable()):
        report.line(
            WARN,
            "Ollama server",
            f"not reachable at {ollama_client.host()}",
            f"{ollama_client.how_to_start()}.",
        )
        return
    if is_ollama_cloud(model_id):
        report.line(PASS, "Ollama model", f"{name} (hosted by Ollama; needs `ollama signin`)")
        return
    if not asyncio.run(ollama_client.is_installed(name)):
        report.line(
            WARN,
            "Ollama model",
            f"{name} not pulled",
            f"Pull it with {ollama_client.how_to_pull(name)} "
            "(or select it in the TUI to pull in-app).",
        )
        return
    # The agent is tool-driven, so a model the daemon reports as tool-less can't run.
    if asyncio.run(ollama_client.supports_tools(name)):
        report.line(PASS, "Ollama model", f"{name} pulled (tools supported)")
    else:
        report.line(
            FAIL,
            "Ollama model",
            f"{name} doesn't support tool calling, which Makker requires",
            f"Pick a tool-capable model, or update Ollama and re-pull if it should "
            f"support tools (`ollama show {name}` lists capabilities).",
        )


def _check_julia_project(report: _Report, ws: Path, wanted: list) -> Path | None:
    project = resolve_julia_project(ws)
    proj_toml = project / "Project.toml"
    using_root = user_owns_root_project(ws)
    where = "workspace root Project.toml" if using_root else "workspace-local .makker/julia-env"
    if not proj_toml.exists():
        # Made by the folder's first session, from what the machine has prepared.
        from makker.julia import prepared

        if prepared.ready() and all(prepared.ready(p) for p in prepared.with_julia(wanted)):
            report.line(PASS, "Julia project", "made at the first session, in seconds")
        else:
            report.line(
                WARN,
                "Julia project",
                "made at the first session, which compiles its packages first (minutes)",
                "`makker setup` compiles them ahead.",
            )
        return None
    detail = f"{project} ({where})"
    if using_root and wanted:
        report.line(
            WARN,
            "Julia project",
            detail,
            "A root Project.toml takes precedence over .makker/julia-env — "
            "make sure it lists the plugins' packages.",
        )
    else:
        report.line(PASS, "Julia project", detail)
    return project


def _check_packages_resolved(report: _Report, project: Path | None, wanted: list) -> None:
    """Verify each plugin's package that the environment lists is resolved in
    its manifest.

    `_check_julia_runs` only proves Julia boots; a workspace whose
    Project lists a package but whose Manifest never resolved it still
    passes that check, then fails at runtime on `using <Pkg>`. This closes
    that gap cheaply (a manifest read, no Julia subprocess). A package the
    environment does not list yet is the next session's to add.
    """
    if project is None:
        return
    from makker.julia.env_setup import manifest_has_package, project_has_package

    for plugin in wanted:
        package = plugin.julia.package
        if not package or not project_has_package(project, package):
            continue
        if manifest_has_package(project, package):
            report.line(PASS, f"{package} resolved in env")
            continue
        report.line(
            FAIL,
            f"{package} resolved in env",
            f"{package} is in Project.toml but not in Manifest.toml (env not instantiated)",
            "The next session installs it.",
        )


def _check_env_current(report: _Report, ws: Path, project: Path | None, wanted: list) -> None:
    """Report a project's Julia environment that the next session brings up to date:
    it, or what it is a copy of, is behind this Makker. Only for the environment
    Makker makes (a user-owned root Project.toml is theirs)."""
    from makker.julia import prepared

    if project is None or user_owns_root_project(ws):
        return
    if prepared.current(ws, wanted):
        report.line(PASS, "Julia environment current")
    else:
        report.line(
            WARN,
            "Julia environment current",
            "the next session brings it up to date for this Makker",
            "Do it now with `makker upgrade --env-only`.",
        )


def _check_sysimage(report: _Report, ws: Path, project: Path | None, config) -> None:
    """Report the system image, but only for workspaces that have one in play.

    Silent otherwise: an image is opt-in and most workspaces never build one, so
    a line saying it is off would be noise in every report. When it is on, this
    is the only place that shows *why* an image is refused without having to
    trigger the refusal by launching.
    """

    from makker import sysimage as sysimage_mod

    enabled = sysimage_mod.resolve_enabled(workspace_enabled=config.sysimage)
    if not enabled and not sysimage_mod.sysimage_path(ws).exists():
        return
    if not enabled:
        report.line(
            PASS,
            "System image",
            "built, but this folder is not set to use it",
            "Turn it on with `[julia] sysimage = true` or the --sysimage flag.",
        )
        return

    decision = sysimage_mod.decide(ws, project or ws, enabled=True)
    if decision.blocks:
        # Some refusals a rebuild cannot fix, and those carry their own remedy.
        remedy = " ".join(line.strip() for line in decision.fix) if decision.fix else None
        report.line(
            FAIL,
            "System image",
            decision.summary,
            remedy or "Rebuild it with `makker sysimage build`.",
        )
        return
    detail = str(sysimage_mod.sysimage_path(ws))
    stamp = sysimage_mod.read_stamp(ws) or {}
    if stamp.get("built_at"):
        detail += f" (built {stamp['built_at']})"
    report.line(PASS, "System image", detail)
    for note in decision.notes:
        print(f"        note: {note}")


def _check_plotting_display(report: _Report) -> None:
    """Warn when GLMakie has no display here, so plotting will be unavailable.

    Plotting is optional: simulation, eval, and the file tools work without it.
    So this only ever WARNs; a real display (any desktop OS, or X/Wayland on
    Linux) passes; headless Linux passes when ``xvfb-run`` is on PATH (the kernel
    wraps the Julia process in it). It warns when headless Linux has neither, with the
    one command that fixes it.
    """

    if plotting_display_available():
        detail = (
            "display detected" if has_display() else "headless; xvfb-run found (renders to file)"
        )
        report.line(PASS, "Plotting display (GLMakie)", detail)
        return
    # Only reachable on headless Linux (desktop OSes always report a display).
    if xvfb_opted_out():
        report.line(
            WARN,
            "Plotting display (GLMakie)",
            "headless and MAKKER_NO_XVFB is set, so GLMakie plotting is disabled",
            "Unset MAKKER_NO_XVFB (and install xvfb) to enable plotting; "
            "simulation works without it.",
        )
        return
    report.line(
        WARN,
        "Plotting display (GLMakie)",
        "headless (no display) and xvfb-run not found, so GLMakie plotting is unavailable",
        "Install xvfb (e.g. `sudo apt-get install -y xvfb`) to enable plotting; "
        "simulation works without it.",
    )


def _check_fast_startup(report: _Report, project: Path, julia_version: str | None) -> None:
    """Warn when the env has it on record that a plugin's warm package does
    not build here. An optimisation only, so never a failure."""

    if warm_failure_is_current(project):
        report.line(
            WARN,
            "Fast start-up",
            f"could not be prepared on Julia {julia_version}; Makker works, but the "
            "first solve and plot of a session are slower",
            "Updating Julia may fix it; Makker tries again when Julia or the packages change.",
        )


def _check_julia_runs(report: _Report, project: Path) -> None:
    """Confirm Julia boots cleanly in this env (a trivial eval, no packages).

    The kernel's server is stdlib-only, so the real failure mode is a broken or
    half-resolved manifest. A trivial ``print(1 + 1)`` in the project surfaces it
    with the same actionable rebuild hint.
    """

    from makker.julia.env_setup import julia_probe

    ok, tail = julia_probe(project)
    if ok:
        report.line(PASS, "Julia runs in env")
        return
    report.line(
        FAIL,
        "Julia runs in env",
        "Julia exited with an error in this env",
        f"For a new environment, {anew(project)}.",
    )
    if tail:
        print("        Julia said:", file=sys.stderr)
        for line in tail.splitlines():
            print(f"          {line}", file=sys.stderr)
