"""A session's Julia: the environment, the process and the warm-up behind its REPL.

``SessionHost.start`` makes one ``SessionJulia`` for a session with a Julia REPL.
The REPL (``julia/repl.py``) asks it at the first call, or when a plugin brings Julia
packages and Julia begins behind the open session. A subagent's own Julia
(``agent/subagent_repls.py``) starts here too.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Any

from makker import progress
from makker.julia import prepared
from makker.julia.env_setup import note_warm_load_failure, project_has_package
from makker.julia.progress import STARTING
from makker.julia.threads import HYPRE_THREADS_ENV_VAR, SUBAGENT_THREADS, resolve_hypre_threads
from makker.julia.warmup import (
    HYPRE_THREADS_SETUP,
    NO_WINDOWS,
    WEB_BACKEND_SETUP,
    WarmPackage,
    YieldsToWork,
    past_loading,
    start_warmup,
)
from makker.plugins.base import collect_warm_code
from makker.surfaces import renders_in_browser
from makker.workspace import warm_failure_is_current

if TYPE_CHECKING:
    from contextlib import AsyncExitStack
    from pathlib import Path

    from makker.agent.subagent_repls import SubagentRepls
    from makker.julia.repl import JuliaRepl
    from makker.plugins.base import Plugin
    from makker.session import Session
    from makker.session_host import SessionHost

# What a Julia call is told when it arrives before the packages are built.
COMPILING = (
    "The Julia packages of {} are being compiled for this machine, which takes some "
    "minutes the first time."
)
# What a Julia call that comes meanwhile is told besides.
CALL_WAITS = " This call runs when they are ready."


@dataclass
class SessionJulia:
    """How one session's Julia is made and started, each time its REPL asks."""

    workspace: Path
    state_dir: Path
    stack: AsyncExitStack  # what the session closes at its end
    # What a REPL's process is given; the display is put here for the jobs too.
    env: dict[str, str]
    threads: int
    # Those whose packages the environment is made with, as the list is now.
    plugins: Callable[[], list[Plugin]]
    project: Path | None  # an environment to use as it is, instead of the project's
    own_env: Path | None  # the one Makker makes for the project
    sysimage: bool
    virtual_display: bool
    warmup: bool
    surface: str
    # Set by the host once there is one: no call comes before that.
    host: SessionHost = None  # type: ignore[assignment]
    _display: asyncio.Lock = field(default_factory=asyncio.Lock)

    def repl(self) -> JuliaRepl:
        """The session's own."""

        async def start(env_dir: Path) -> YieldsToWork:
            return await self._kernel(
                self._repl, env_dir, self.state_dir, self.threads, self._set_up
            )

        self._repl = self._made(self.state_dir, start, self._building)
        return self._repl

    def subagent_repl(self, folder: Path, task: str, repls: SubagentRepls) -> JuliaRepl:
        """A subagent's: the packages the session's has, on fewer cores, with still
        pictures only."""
        threads = min(self.threads, SUBAGENT_THREADS)
        own_env = {HYPRE_THREADS_ENV_VAR: str(min(resolve_hypre_threads(), threads))}

        async def start(env_dir: Path) -> Any:
            if repls.waits(task):
                progress.step("Waiting for another subagent's Julia")
            await repls.julia_turn(task)
            progress.step(STARTING)
            return await self._kernel(repl, env_dir, folder, threads, set_up, **own_env)

        async def set_up(started: Any, env_dir: Path) -> Any:
            async def load(_restart: object = None) -> None:
                warm, others = _warm_packages(WarmPackage(""), env_dir, self.plugins())
                steps = [NO_WINDOWS]
                with repl.progress.follow(), contextlib.suppress(Exception):  # it works without
                    if warm.name or others:
                        await warm.load(started, others)
                        # As in the browser: plotters that ask for a backend one can
                        # interact with run, and none opens a window.
                        steps += [HYPRE_THREADS_SETUP, WEB_BACKEND_SETUP]
                    for step in steps:
                        await started.eval(step)

            await load()
            started.on_restart(load)
            return started

        def building() -> str | None:
            if repls.waits(task):
                return "Julia starts here when that of another subagent has ended."
            return self._building()

        repl = self._made(folder, start, building)
        return repl

    def _made(
        self,
        folder: Path,
        start: Callable[[Path], Awaitable[Any]],
        building: Callable[[], str | None],
    ) -> JuliaRepl:
        from makker.julia.repl import JuliaRepl

        return JuliaRepl(
            self.workspace,
            start=start,
            prepare=self._prepare,
            building=building,
            figures_dir=folder / "julia-figures",
        )

    def _prepare(self, folder: Path) -> prepared.Made:
        if self.project is not None:
            return prepared.Made(self.project)
        return prepared.project_env(folder, self.plugins())

    def _building(self) -> str | None:
        """What a call that comes before Julia is up waits for, when that is long:
        packages compiled for this machine."""
        if self.project is not None:
            return None
        wanted = self.plugins()
        if not prepared.due(self.workspace, wanted):
            return None
        due = [plugin.label for plugin in prepared.unprepared(self.workspace, wanted)]
        said = COMPILING.format(" and ".join(due) or "this project")
        if switched := prepared.julia_changed(self.workspace):
            said = f"{switched} {said}"
        return said + CALL_WAITS

    async def _kernel(
        self,
        repl: JuliaRepl,
        env_dir: Path,
        folder: Path,
        threads: int,
        set_up: Callable[[Any, Path], Awaitable[Any]],
        **own_env: str,
    ) -> Any:
        """Julia on ``env_dir`` for ``repl``, as ``set_up`` gives it."""
        from makker import sysimage
        from makker.credentials import withheld_env_vars
        from makker.julia.precompile import julia_defaults
        from makker.julia.session import FIGURES_JL
        from makker.kernel import JuliaKernel, KernelConfig

        # On a headless box GLMakie needs a virtual display just to load. One for
        # the session: a Julia that starts later is given the first one's.
        async with self._display:
            if self.virtual_display and "DISPLAY" not in self.env:
                await asyncio.to_thread(self._add_headless_display)
        image = await asyncio.to_thread(
            sysimage.decide, self.workspace, env_dir, enabled=self.sysimage
        )
        if image.blocks:
            notes = [repl.env_note, sysimage.not_used(image)]
            repl.env_note = " ".join(filter(None, notes))
        config = KernelConfig(
            julia_project=env_dir,
            sysimage=image.path,
            stderr_file=folder / "julia-startup.log",
            cwd=self.workspace,
            env={
                **julia_defaults(),
                **self.env,
                **own_env,
                "MAKKER_FIGURES": str(repl.figures_dir),
                **behind(env_dir, repl.made),
            },
            env_remove=withheld_env_vars(),
            threads=str(threads),
            load=(FIGURES_JL,),
        )
        started = await JuliaKernel(config).__aenter__()
        try:
            return await set_up(started, env_dir)
        except BaseException:
            # Not the REPL's yet, so closed here: no process is left behind.
            with contextlib.suppress(Exception):
                await started.__aexit__(None, None, None)
            raise

    def _add_headless_display(self) -> None:
        """Start an Xvfb for this session (headless boxes) and put its variables in
        ``env``. A no-op on a machine with a display. Best-effort: without it the
        session still runs, and plotting errors at first use."""
        from makker.display import managed_display, should_wrap_xvfb

        if not should_wrap_xvfb():
            return
        try:
            self.env.update(self.stack.enter_context(managed_display()))
        except Exception as exc:
            print(
                f"warning: could not start a virtual display for plotting ({exc}).",
                file=sys.stderr,
            )

    async def _set_up(self, started: Any, env_dir: Path) -> YieldsToWork:
        """Tell the host what a started Julia has, and begin its warm-up.

        The session's tools go through the wrapper, the warm-up gets the kernel
        itself. That is what tells the two apart: an eval arriving at the wrapper is
        real work, and drops whatever is left of the warm-up before taking the
        kernel, so a user who acts early never waits behind it.
        """
        from makker.agent.builder import resolve_package_sources

        host = self.host
        yielding = YieldsToWork(started)
        wanted = self.plugins()
        host.session.warm, others = _warm_packages(host.session.warm, env_dir, wanted)
        # Julia is not on ``env_dir`` until it is set up: the REPL's own folder is
        # still the one before, or none.
        host.julia_plugins = {p.name for p in reached(wanted, self._repl, self.own_env, env_dir)}
        # Where the packages' sources are, for the prompt.
        await host.julia_built(await asyncio.to_thread(resolve_package_sources, env_dir))
        if self.warmup:
            # What it loads goes first: a package's compiled code holds only in the
            # order it was compiled in.
            loading = self._begin_warmup(started, yielding, others)
            if host.warmup_task is not None:
                await past_loading(host.warmup_task, loading)
        return yielding

    def _begin_warmup(
        self, kernel: Any, yielding: YieldsToWork, others: Sequence[str]
    ) -> asyncio.Event:
        """Load the plugins' warm-up packages and prepare the surface's plot backend,
        also after a restart. The event is set once the loading is done: cancelled
        before that, a warm-up would interrupt a ``using`` and take the kernel down
        with it."""
        host = self.host

        def warm() -> asyncio.Event:
            loaded = asyncio.Event()
            host.warmup_task = start_warmup(
                kernel,
                host.session.warm,
                others,
                collect_warm_code(host.session_plugins),
                abandonable=loaded,
                # Only native capture needs an offscreen GL context.
                native_plotting=not renders_in_browser(self.surface),
                reports=self._repl.progress,
            )
            yielding.set_warmup(host.warmup_task, loaded)
            return loaded

        def rewarm(_restart: object) -> Awaitable[None] | None:
            # A restart replaces the process and all the warm-up did in it (the
            # packages, HYPRE's threads, the `using GLMakie` plot code relies on),
            # so the new one is warmed the same way. What is left of the last
            # warm-up was meant for the old process. The kernel holds other
            # calls until the new one is past loading.
            stale = host.warmup_task
            if stale is not None and not stale.done():
                stale.cancel()
            loaded = warm()
            return None if host.warmup_task is None else past_loading(host.warmup_task, loaded)

        loading = warm()
        # Removed first thing in ``aclose``, before the warm-up is cancelled: a
        # restart that cancel causes must not start another warm-up.
        host.stop_rewarming = kernel.on_restart(rewarm)
        return loading


def running(julia: Any) -> bool:
    """Whether a session's Julia has a process: a REPL that has not had its
    first call has none, and nothing loaded."""
    return getattr(julia, "kernel", julia) is not None


def on_project(julia: Any) -> bool:
    """Whether a session's Julia is on the project's environment, not one the
    agent chose (``JuliaRepl.use``)."""
    return getattr(julia, "chosen", None) is None


def in_environment(plugins: Sequence[Plugin], env: Path | None) -> list[Plugin]:
    """Those of ``plugins`` whose packages the Julia environment ``env`` lists.
    Every one before that environment is made, and in a project with an
    environment that is not Makker's to make (``env`` is ``None``)."""
    if env is None or not (env / "Project.toml").is_file():
        return list(plugins)
    return [plugin for plugin in plugins if project_has_package(env, plugin.julia.package)]


def reached(
    plugins: Sequence[Plugin], julia: Any, project_env: Path | None, runs_on: Path | None
) -> list[Plugin]:
    """Those of ``plugins`` whose packages the session's Julia finds: in the
    project's environment, or in the one the agent started it on (``runs_on``),
    with the project's behind a folder Makker did not make."""
    if on_project(julia):
        return in_environment(plugins, project_env)
    found = in_environment(plugins, runs_on)
    if runs_on is not None and behind(runs_on, julia.made):
        found += [p for p in in_environment(plugins, project_env) if p not in found]
    return found


def behind(env_dir: Path, made: Any) -> dict[str, str]:
    """What Julia on ``env_dir`` is started with so that it finds Makker's own
    packages (figures, plot helpers, the plot backends) where the folder does
    not have them: the project's environment, behind it on the load path.
    Nothing for an environment Makker made, which has them."""
    if made is None or env_dir in (made.path, *made.apart.values()) or prepared.is_copy(env_dir):
        return {}
    # An empty entry is Julia's own load path: the folder's packages come first.
    before = os.environ.get("JULIA_LOAD_PATH", "")
    return {"JULIA_LOAD_PATH": os.pathsep.join([before, str(made.path)])}


def _warm_packages(
    known: WarmPackage, env: Path, plugins: Sequence[Plugin]
) -> tuple[WarmPackage, list[str]]:
    """The first warm-up package of ``plugins`` that the Julia environment ``env``
    has, ``known`` where it is that one, and the others, to load after it."""
    warm = [
        plugin
        for plugin in plugins
        if plugin.julia is not None
        and plugin.julia.warm_package
        and project_has_package(env, plugin.julia.warm_package)
    ]
    if not warm:
        return WarmPackage(""), []
    first = warm[0]
    if known.name != first.julia.warm_package:
        known = WarmPackage(
            first.julia.warm_package,
            first.julia.package,
            available=not warm_failure_is_current(env),
            on_unavailable=partial(note_warm_load_failure, env),
        )
    return known, list(dict.fromkeys(p.julia.warm_package for p in warm[1:]))


async def load_warm_packages(
    session: Session, julia: Any, env: Path, plugins: Sequence[Plugin]
) -> None:
    """Load the warm-up packages of ``plugins`` into a running ``julia``, so
    what they compiled ahead is there for the first solve and the first plot."""
    session.warm, others = _warm_packages(session.warm, env, plugins)
    if not session.warm.name and not others:
        return
    with contextlib.suppress(Exception):  # an optimisation: the session works without
        await session.warm.load(julia, others)
        await julia.eval(HYPRE_THREADS_SETUP)
