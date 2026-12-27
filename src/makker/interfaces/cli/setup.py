"""``makker setup``: make this machine ready.

It fetches Julia when the machine has none, and prepares Julia's base packages
once, so a project's first Julia call only starts Julia. ``--with`` prepares a
plugin's Julia packages too. It is about the machine, not the folder it is run
in: a folder needs no step before a session.

The install line ends with it. From a terminal it asks which plugins to
have ready and for the key of the model's provider, before it builds, so the
minutes after need no one. ``--yes`` asks nothing.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from makker.julia import env_setup, fetch, prepared, requirements
from makker.julia.env_setup import EnvSetupError
from makker.julia.requirements import JuliaCheck, JuliaRequirementError, min_version_str
from makker.paths import set_state_home


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="makker setup",
        description=(
            "Make this machine ready: fetch Julia for Makker's own use when there is "
            "none, and prepare Julia's packages once, so a project's first Julia call "
            "starts in seconds. A folder needs no setup of its own."
        ),
    )
    parser.add_argument(
        "--with",
        dest="plugins",
        action="append",
        default=[],
        metavar="PLUGIN",
        help="Prepare this plugin's Julia environment too, so that adding it to a "
        "project takes seconds. Can be given more than once.",
    )
    parser.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help="Ask nothing: prepare the base and what --with names.",
    )
    parser.add_argument(
        "--no-julia",
        action="store_true",
        help="Leave Julia out: nothing is fetched or compiled. Sessions work in "
        "Python, and a later `makker setup` brings Julia.",
    )
    parser.add_argument(
        "--no-compile",
        action="store_true",
        help="Fetch Julia where there is none, and leave its packages to the first "
        "session that uses them.",
    )
    parser.add_argument(
        "--check", action="store_true", help="Say what is prepared; change nothing."
    )
    parser.add_argument(
        "--force", action="store_true", help="Prepare again, with the versions of today."
    )
    parser.add_argument(
        "--state-home",
        type=Path,
        default=None,
        help="Makker's data folder, where what is prepared is kept (default: the usual one).",
    )
    return parser


def _why_fetch(julia: JuliaCheck) -> str | None:
    """Why Makker needs a Julia of its own here, or None when it has one to use."""
    if not julia.found:
        return "There is no `julia` on PATH"
    if julia.version is not None and not julia.version_ok:
        need = min_version_str()
        return f"The `julia` on PATH is {julia.version_str}, older than the {need} Makker needs"
    if fetch.is_own(julia.path) and julia.version_str != fetch.JULIA_VERSION:
        if julia.version_str is None:
            return "Makker's own Julia does not start"
        return f"Makker's own Julia is {julia.version_str}"
    return None


def _with_julia(names: list[str]) -> list:
    """The plugins ``--with`` names, each with a Julia environment of its own;
    the prepared ones where it names none."""
    from makker.plugins import environments

    plugins = environments.by_name()
    unknown = sorted(set(names) - set(plugins))
    if unknown:
        known = ", ".join(plugins)
        named = ", ".join(unknown)
        raise KeyError(f"no plugin named {named} has a Julia environment (there is: {known})")
    found = names or [name for name in plugins if prepared.env_dir(name).is_dir()]
    return [plugins[name] for name in dict.fromkeys(found)]


def _ask_plugins() -> list[str]:
    """The plugins a person at a terminal wants ready ahead."""
    from makker.plugins import environments

    print("\nA plugin's Julia packages are compiled once per machine, a few minutes each:")
    for name, plugin in environments.by_name().items():
        state = "prepared" if prepared.ready(plugin) else "not prepared"
        print(f"  {name:<12} {plugin.label} ({state})")
    print("Not prepared here, they are compiled behind the first session that uses them.")
    try:
        answer = input("Which to prepare now? Names with spaces between, Enter for none: ")
    except (EOFError, KeyboardInterrupt):
        print()
        return []
    return answer.replace(",", " ").split()


def _missing_key() -> tuple[str, str, str] | None:
    """The key the user's model needs and does not have: its variable, the
    provider's label and name. None for a model that needs none, or has it."""
    from makker.credentials import load_user_credentials, missing_credential
    from makker.models import provider_info, resolve_model
    from makker.user_config import load_user_config

    load_user_credentials()
    model_id = resolve_model(None, workspace_model=None, user_model=load_user_config().model)
    variable = missing_credential(model_id)
    if variable is None:
        return None
    info = provider_info(model_id)
    return variable, info.label if info else model_id, model_id.partition(":")[0]


def _ask_key() -> None:
    """Offer to save the key of the model's provider, where it has none."""
    import getpass

    from makker.credentials import store_credential

    if (missing := _missing_key()) is None:
        return
    variable, label, _ = missing
    try:
        value = getpass.getpass(
            f"\n{label} needs a key ({variable}). Paste it to save it, Enter to skip: "
        ).strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return
    if value:
        print(f"Saved {variable} to {store_credential(variable, value)}.")


def _next() -> str:
    """What is left for the user to do."""
    from makker.display import plotting_display_available, xvfb_opted_out

    said = []
    if not plotting_display_available():
        # Said here, or the user learns it from a figure that fails mid-session.
        hint = (
            "unset MAKKER_NO_XVFB and install xvfb"
            if xvfb_opted_out()
            else "install xvfb (e.g. `sudo apt-get install -y xvfb`)"
        )
        said.append(
            "Note: no display and no xvfb here, so GLMakie cannot draw. For its "
            f"figures, {hint}. Everything else works without."
        )
    key = f"`makker key {missing[2]}` for a model, then " if (missing := _missing_key()) else ""
    said.append(f"Next: {key}`makker` in any folder.")
    return "\n".join(said)


def _prepare_plugins(args: argparse.Namespace, plugins: list) -> int:
    """Say which plugins are prepared, and prepare those that are not. With
    ``--check``, 1 when one of them is not."""
    missing = False
    for plugin in plugins:
        name, env = plugin.label, prepared.env_dir(plugin.name)
        ready = prepared.ready(plugin)
        if args.check or (ready and not args.force):
            state = (
                "prepared"
                if ready
                else f"not prepared; `makker setup --with {plugin.name}` prepares them"
            )
            print(f"{name}'s packages: {state} ({env})")
            missing |= not ready
            continue
        print(
            f"Preparing {name}'s packages, with the base's where they resolve together.\n"
            "This compiles its packages, which takes a few minutes the first time.",
            flush=True,
        )
        prepared.prepare(plugin, force=args.force)
        package = plugin.julia.package if plugin.julia is not None else ""
        if failed := env_setup.uncompiled(env, [package] if package else []):
            # A precompile goes on past a package that failed: say so, or the
            # first session meets it with no word of why.
            print(
                f"\nwarning: {', '.join(failed)} could not be compiled here ({env}). "
                "A session tries again when it first loads it.\n"
                "         A compile that stops with no error of its own has usually "
                "run out of memory.",
                file=sys.stderr,
            )
            missing = True
            continue
        left = prepared.base_left_out(env)
        without = f", without {', '.join(left)}, which {name} rules out" if left else ""
        print(f"\n{name}'s packages are prepared ({env}){without}.")
    return int(missing)


def run(args: argparse.Namespace) -> int:
    set_state_home(args.state_home)
    asks = sys.stdin.isatty() and not (args.yes or args.check)
    if (args.no_julia or args.no_compile) and (args.plugins or args.force or args.check):
        left_out = "--no-julia" if args.no_julia else "--no-compile"
        print(f"error: {left_out} goes with no other step.", file=sys.stderr)
        return 2
    if args.no_julia:
        print(
            "Julia is left out: nothing is fetched or compiled, and a session works "
            "in Python. `makker setup` brings Julia later."
        )
        if asks:
            _ask_key()
        print(_next())
        return 0
    why = _why_fetch(requirements.check_julia())
    if why and args.check:
        print(f"{why}. `makker setup` fetches Julia {fetch.JULIA_VERSION} for Makker's own use.")
        return 1
    try:
        # Asked before anything is built, so the minutes after need no one.
        named = args.plugins or (_ask_plugins() if asks and not args.no_compile else [])
        plugins = _with_julia(named)
    except KeyError as exc:
        print(f"error: {exc.args[0]}", file=sys.stderr)
        return 2
    if asks:
        _ask_key()
    try:
        if why:
            # Flushed, so the lines come in order with Julia's own where the
            # output is a file or a pipe.
            print(
                f"{why}. Fetching Julia {fetch.JULIA_VERSION} for Makker's own use "
                f"({fetch.own_dir()}).",
                flush=True,
            )
            fetch.fetch_julia(lambda line: print(line, flush=True))
            requirements.check_julia.cache_clear()
        julia = requirements.require_julia()
    except (fetch.JuliaFetchError, JuliaRequirementError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    own = ", Makker's own" if fetch.is_own(julia.path) else ""
    print(f"Julia {julia.version_str} ({julia.path}{own})")
    if args.no_compile:
        print("Its packages are compiled when a session first uses them.")
        print(_next())
        return 0
    ready = prepared.ready()
    try:
        if args.check or (ready and not args.force):
            state = "prepared" if ready else "not prepared; `makker setup` prepares them"
            print(f"Julia's base packages: {state} ({prepared.env_dir()})")
            if not ready:
                return 1
        else:
            print(
                "Preparing Julia's base packages: "
                f"{', '.join(prepared.base_packages())}.\n"
                "This compiles the figure packages, which takes a few minutes the first time.",
                flush=True,
            )
            prepared.prepare_base(force=args.force)
            print(f"\nJulia's base packages are prepared ({prepared.env_dir()}).")
        if (failed := _prepare_plugins(args, plugins)) or args.check:
            return failed
    except (EnvSetupError, JuliaRequirementError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(_next())
    return 0
