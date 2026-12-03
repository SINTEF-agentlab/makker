"""Filesystem backend for the agent's workspace.

``WorkspaceShellBackend`` is the real-path default: it reads and writes the real
filesystem from the workspace, refuses writes into read-only roots (installed
package source in the shared Julia depot), and blocks shell ``julia``.
``WorkspaceCompositeBackend`` is the top-level composite, handling Windows
drive-absolute glob patterns.
"""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path
from typing import Any

from deepagents.backends import CompositeBackend, LocalShellBackend
from deepagents.backends.protocol import (
    DeleteResult,
    EditResult,
    ExecuteResponse,
    GlobResult,
    WriteResult,
)

from makker.agent.real_paths import split_windows_glob

_BLOCKED_INTERPRETERS = frozenset({"julia"})
# What the shell refuses when it is told to keep Python in the session's REPL.
PYTHON_INTERPRETERS = frozenset({"python", "python3", "pip", "pip3"})


def interpreter_invocation(command: str, names: frozenset[str] | tuple[str, ...]) -> str | None:
    """Name of the interpreter a shell command launches, or ``None``.

    Looks at the executable position of each pipeline/sequence segment, so
    ``julia -e ...`` and ``echo x | julia`` match while an interpreter name
    appearing as data (``ls ~/.julia/...``, ``grep julia src/``) does not.
    Shared by the workspace backend's execute guard (which blocks only
    ``julia``, the session kernel exists precisely for it) and the bench
    scorers that audit recorded execute calls.
    """
    import re

    for segment in re.split(r"[;|&]+|\$\(", command):
        head = segment.strip().split()
        if head and Path(head[0]).name in names:
            return Path(head[0]).name
    return None


_NO_JULIA_SHELL_MSG = (
    "Error: spawning `julia` through the shell is disabled. Julia code runs in "
    "the persistent session via `run_julia`: shared state, streamed output, no "
    'cold start. Use `run_julia` for code and `include("file.jl")` for scripts.'
)

_NO_PYTHON_SHELL_MSG = (
    "Error: running `{name}` through the shell is disabled. Python code runs in "
    "the persistent session via `run_python`: shared state, streamed output, the "
    "project's own environment. Use `run_python` for code, "
    '`runpy.run_path("file.py")` there for scripts, and a `%pip install <name>` '
    "line there for packages."
)

_READ_ONLY_MSG = (
    "Error: '{path}' is read-only installed package source in the shared Julia "
    "depot. Read and grep it freely (it's reference material), but don't edit "
    "it: the depot is shared across projects. Write your own code in the "
    "workspace, or to change the package itself, `Pkg.develop` it "
    "(makker init --source-path ...) and edit that checkout."
)


class WorkspaceCompositeBackend(CompositeBackend):
    """Top-level composite that rewrites a Windows drive-absolute glob into a relative
    pattern plus a base path (see :func:`split_windows_glob`): ``pathlib``'s
    ``rglob`` rejects absolute patterns, so the absolute ``glob`` form the skills
    use silently matches nothing on Windows otherwise. A no-op off Windows.
    """

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:
        pattern, path = split_windows_glob(pattern, path)
        return super().glob(pattern, path=path)

    async def aglob(self, pattern: str, path: str | None = None) -> GlobResult:
        pattern, path = split_windows_glob(pattern, path)
        return await super().aglob(pattern, path=path)


# How the stock shell tool's reply starts when a command ran out of time.
_TIMED_OUT = "Error: Command timed out"
_JOB_HINT = (
    " A command that needs longer can run as a background job (`start_job`), "
    "which has no time limit."
)


class WorkspaceShellBackend(LocalShellBackend):
    """Workspace default backend: real paths, with a guard against shell ``julia``.

    Constructed with ``virtual_mode=False`` so the file tools speak the real
    filesystem: a relative path resolves against the workspace (the backend's
    ``cwd``) and an absolute path as itself, the same way ``run_julia`` and
    ``execute`` resolve paths from that working directory. One path string
    therefore names one file in the file tools, the shell, and the REPL. Package
    source, skills, memory, and added folders are all read and written at their
    real paths through this one backend.

    ``readonly_roots`` are real directories writes are refused under: the
    shared Julia depot's installed package source. Reads and greps there are
    fine (that's how the agent studies a package); ``write``, ``edit`` and
    ``delete`` are blocked, so the agent can't corrupt the depot for other
    projects. A ``Pkg.develop`` checkout lives outside the depot and stays
    writable, so the registry-vs-dev distinction falls out of the path, with no
    special-casing.

    ``execute`` refuses to launch ``julia``: Julia belongs in the session
    kernel, where state persists and output streams; a shell julia is a cold
    process that shares nothing with the session. A prompt rule alone does not
    reliably stop models from shelling out; the tool guaranteeing it does.
    Other interpreters are deliberately not blocked: shell python and friends
    are part of general competence, and scientific results are kept honest by
    the bench's trace checks, not by a blanket ban.
    """

    def __init__(
        self,
        *args,
        readonly_roots: tuple[Path, ...] = (),
        refuse_python: bool = False,
        refuse_julia: bool = True,
        jobs: bool = False,
        **kwargs,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._readonly_roots = tuple(Path(root).resolve() for root in readonly_roots)
        # For a session with a Python REPL: the shell's `python` is not the
        # project's interpreter, so a script run there sees other packages.
        self._refuse_python = refuse_python
        # Off in a session without a Julia REPL, where the shell is the only way.
        self._refuse_julia = refuse_julia
        self._jobs = jobs

    def _readonly_reason(self, file_path: str) -> str | None:
        """Corrective message if ``file_path`` lands inside a read-only root, else ``None``."""
        if not self._readonly_roots:
            return None
        path = Path(file_path)
        target = path if path.is_absolute() else self.cwd / path
        try:
            target = target.resolve()
        except OSError:
            return None
        # Compared by identity, not spelling: on a case-insensitive disk
        # ``~/.julia/Packages/...`` is the depot too.
        for root in self._readonly_roots:
            for candidate in (target, *target.parents):
                if candidate == root or (candidate.exists() and os.path.samefile(candidate, root)):
                    return _READ_ONLY_MSG.format(path=file_path)
        return None

    def write(self, file_path: str, content: str) -> WriteResult:
        reason = self._readonly_reason(file_path)
        if reason is not None:
            return WriteResult(error=reason)
        return super().write(file_path, content)

    def edit(
        self,
        file_path: str,
        old_string: str,
        new_string: str,
        replace_all: bool = False,
    ) -> EditResult:
        reason = self._readonly_reason(file_path)
        if reason is not None:
            return EditResult(error=reason)
        return super().edit(file_path, old_string, new_string, replace_all=replace_all)

    def delete(self, file_path: str) -> DeleteResult:
        # Deleting a directory removes it recursively, so the depot guard matters
        # here more than for write/edit: one call could take out a package's
        # whole source tree.
        reason = self._readonly_reason(file_path)
        if reason is not None:
            return DeleteResult(error=reason)
        return super().delete(file_path)

    # The guard sits on the private ``_execute`` that both ``execute`` and the
    # async path call, not on ``execute`` itself: upstream only kills a cancelled
    # command's process group when ``execute`` is not overridden, and a stopped
    # turn must not leave its shell command running.
    def _execute(self, command: str, **kwargs: Any) -> ExecuteResponse:
        if (
            self._refuse_julia
            and interpreter_invocation(command, _BLOCKED_INTERPRETERS) is not None
        ):
            return ExecuteResponse(output=_NO_JULIA_SHELL_MSG, exit_code=2)
        if self._refuse_python:
            name = interpreter_invocation(command, PYTHON_INTERPRETERS)
            if name is not None:
                return ExecuteResponse(output=_NO_PYTHON_SHELL_MSG.format(name=name), exit_code=2)
        response = super()._execute(command, **kwargs)
        if self._jobs and response.output.startswith(_TIMED_OUT):
            response = replace(response, output=response.output + _JOB_HINT)
        return response
