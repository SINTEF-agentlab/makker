"""Filesystem backend for the agent's workspace.

``WorkspaceShellBackend`` is the real-path default: it reads and writes the real
filesystem from the workspace, refuses writes into read-only roots (installed
package source in the shared Julia depot), and blocks shell ``julia``.
``WorkspaceCompositeBackend`` is the top-level composite, handling Windows
drive-absolute glob patterns.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from typing import Any

from deepagents.backends import CompositeBackend, LocalShellBackend, local_shell
from deepagents.backends.protocol import (
    DeleteResult,
    EditResult,
    ExecuteResponse,
    GlobResult,
    ReadResult,
    WriteResult,
)
from deepagents.backends.utils import sanitize_tool_call_id

from makker.agent.real_paths import split_windows_glob
from makker.jobs.runner import in_shell, line_break_refusal
from makker.procgroup import kill_known
from makker.python.env import PythonEnvError, activated, ensure_python_env
from makker.trace.subagents import current_task

# What the shell runs from the project's own environment, in a session with a Python REPL.
PYTHON_INTERPRETERS = frozenset({"python", "python3", "pip", "pip3"})


# What stands before the program a command runs, with the options it takes.
_BEFORE_A_PROGRAM = frozenset(
    {"!", "{", "if", "then", "elif", "else", "while", "until", "do"}
    | {"time", "nohup", "env", "exec", "command", "nice", "sudo", "timeout", "stdbuf"}
)
# After `command`: it looks the program up (`command -v julia`) and runs nothing.
_LOOKUP = re.compile(r"-p?[vV]")
_ACTIVATE = re.compile(r"activate(\.\w+)?", re.IGNORECASE)
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
_OPTION = re.compile(r"-|\d+(\.\d+)?[smhd]?$")
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1(.*?\n).*?^\s*\2[ \t]*$", re.DOTALL | re.MULTILINE)
# A command substitution, which the shell also runs inside double quotes.
_SUBSTITUTION = r"\$\((?:[^()]|\([^()]*\))*\)|`[^`]*`"
_QUOTED = re.compile(rf"""'[^']*'|"(?:\\.|{_SUBSTITUTION}|\$(?!\()|[^"\\$`])*\"""", re.DOTALL)
_IN_QUOTES = re.compile(rf"\\.|({_SUBSTITUTION})", re.DOTALL)


def _commands(line: str) -> Iterator[list[str]]:
    """The commands of a shell line, each from the word that names its program on.
    Words in quotes and the text of a here-document name none, but for what double
    quotes hold in ``$(...)`` or backticks."""
    line = _HEREDOC.sub(r"\3", line)
    substituted: list[str] = []

    def without_substitutions(quoted: re.Match[str]) -> str:
        if quoted[0].startswith("'"):
            return quoted[0]
        substituted.extend(part for part in _IN_QUOTES.findall(quoted[0]) if part)
        return _IN_QUOTES.sub(lambda part: "" if part[1] else part[0], quoted[0])

    line = _QUOTED.sub(without_substitutions, line)
    words = shlex.shlex(line, posix=True, punctuation_chars=";|&()`\n")
    words.whitespace, words.whitespace_split = " \t\r", True
    words.escape, words.commenters = "", ""  # a Windows path keeps its backslashes
    try:
        listed = list(words)
    except ValueError:  # a quote that does not close
        listed = re.sub(r"([;|&()`\n]+)", r" \1 ", line).split(" ")
    command: list[str] = []
    before = ""
    for word in [*listed, ";"]:
        if not word:
            continue
        if not word.strip(";|&()`\n"):
            if command:
                yield command
            command, before = [], ""
        elif not command and before == "command" and _LOOKUP.match(word):
            command = [before, word]
        elif not command and word in _BEFORE_A_PROGRAM:
            before = word
        elif command or not (_ASSIGNMENT.match(word) or _OPTION.match(word)):
            command.append(word)
    for part in substituted:
        yield from _commands(part.removeprefix("$"))


def interpreter_invocation(command: str, names: frozenset[str] | tuple[str, ...]) -> str | None:
    """Name of the interpreter a shell command launches, or ``None``: one of
    ``names`` where a program is named, not as data (``grep julia src/``).

    The bench scorers audit recorded execute calls with it; the backend's guard
    refuses only the plain calls among them (:func:`plain_invocations`).
    """
    programs = (Path(words[0]).name for words in _commands(command))
    return next((name for name in programs if name in names), None)


def plain_invocations(command: str) -> list[str]:
    """The interpreters a shell command starts without naming an environment of
    this project: ``julia`` with no ``--project``, or ``python`` and ``pip`` by
    their bare names. ``julia --project=<folder>`` and a ``python`` by its path
    name theirs, and so does one after ``source <folder>/bin/activate``."""
    found, activated = [], False
    for program, *arguments in _commands(command):
        activated |= any(
            _ACTIVATE.fullmatch(PureWindowsPath(word).name) for word in (program, *arguments[:1])
        )
        # As either system writes a program: `julia`, `C:\Julia\bin\julia.exe`.
        path = PureWindowsPath(program)
        name = (path.stem if path.suffix.lower() == ".exe" else path.name).lower()
        if name == "julia" and not any(argument.startswith("--project") for argument in arguments):
            found.append(name)
        if name in PYTHON_INTERPRETERS and not (activated or re.search(r"[\\/]", program)):
            found.append(name)
    return found


def projects_python(command: str, workspace: Path, chosen: Path | None = None) -> str | None:
    """Have a plain ``python`` or ``pip`` in ``command`` be the project's: make its
    environment, as the first ``run_python`` does. Returns what to say of it when this
    made it, and raises ``PythonEnvError`` when the command would find another than
    ``run_python`` is on, which is ``chosen`` where the agent chose one."""
    named = [name for name in plain_invocations(command) if name in PYTHON_INTERPRETERS]
    if not named:
        return None
    if chosen is not None:
        raise PythonEnvError(
            f"`{named[0]}` in the shell is the project's Python, and `run_python` is on "
            f"another. Name that one by its path: `{chosen}`, and `{chosen} -m pip`."
        )
    python, made = ensure_python_env(workspace)
    for name in named:
        found = shutil.which(name, path=activated(dict(os.environ), workspace)["PATH"])
        if found is None or Path(found).parent != python.parent:
            raise PythonEnvError(
                f"`{name}` in the shell is not from this project's Python environment, which "
                "has `python`. `%pip install <name>` in `run_python` adds a package to it."
            )
    return made


_NO_JULIA_SHELL_MSG = (
    "Error: a plain `julia` in the shell is refused: it is a cold Julia on none of "
    "this project's environments. Julia code runs in the session via `run_julia`: "
    'shared state, streamed output, no cold start; `include("file.jl")` there '
    "runs a script."
)
# Said after it, in a session that keeps jobs.
_LONG_RUN = " A long run goes to `start_job`."

_READ_ONLY_MSG = (
    "Error: '{path}' is read-only installed package source in the shared Julia "
    "depot. Read and grep it freely (it's reference material), but don't edit "
    "it: the depot is shared across projects. Write your own code in the "
    "workspace, or to change the package itself, `Pkg.develop` it and edit "
    "that checkout."
)
_OWN_INSTALL_MSG = (
    "Error: '{path}' is in Makker's own install (its plugins and skills). Read it "
    "freely, but don't write there: your files go in the working directory, {cwd}."
)


class WorkspaceCompositeBackend(CompositeBackend):
    """Top-level composite that rewrites a Windows drive-absolute glob into a relative
    pattern plus a base path (see :func:`split_windows_glob`): ``pathlib``'s
    ``rglob`` rejects absolute patterns, so the absolute ``glob`` form the skills
    use silently matches nothing on Windows otherwise. A no-op off Windows.

    It also keeps each subagent's large tool results in a folder of its own. The
    file of one is named by its call's id, by deepagents and by ``offload`` alike,
    and two subagents can have a call with the same id.
    """

    def _own_result(self, path: str) -> str:
        results = f"{self.artifacts_root.rstrip('/')}/large_tool_results/"
        task = current_task() if path.startswith(results) else None
        if task is None:
            return path
        folder = re.sub(r"[^\w-]", "_", sanitize_tool_call_id(task))
        return f"{results}{folder}/{path.removeprefix(results)}"

    def write(self, file_path: str, content: str) -> WriteResult:
        return super().write(self._own_result(file_path), content)

    async def awrite(self, file_path: str, content: str) -> WriteResult:
        return await super().awrite(self._own_result(file_path), content)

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

if os.name == "nt":

    class _Popen(subprocess.Popen):
        """The stock tool takes what a command prints to be in the character set of
        old Windows programs, and ``in_shell`` has it printed as UTF-8. That setting is
        the console's, so the command gets one of its own, not the user's terminal."""

        def __init__(self, command: str, **kwargs: Any) -> None:
            kwargs |= in_shell(command, kwargs.get("env"))
            window = subprocess.CREATE_NO_WINDOW
            super().__init__(encoding="utf-8", creationflags=window, **kwargs)

        def kill(self) -> None:
            """Of ``in_shell``'s two shells the second would go on with the command."""
            if self.poll() is None:
                kill_known(self.pid)
            super().kill()

    local_shell.subprocess = SimpleNamespace(**{**vars(subprocess), "Popen": _Popen})


# A picture inside a page, as the letters that encode it: tens of thousands of tokens
# that tell a model nothing.
_ENCODED = re.compile(r"(data:[\w.+/-]+;base64,)[A-Za-z0-9+/=]{400,}")


def _without_pictures(text: str) -> str:
    return _ENCODED.sub(lambda found: f"{found[1]}[{len(found[0]) // 1000} kB left out]", text)


class WorkspaceShellBackend(LocalShellBackend):
    """Workspace default backend: real paths, a guard against a plain shell ``julia``,
    and the project's own ``python`` and ``pip``.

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
    special-casing. ``install`` is Makker's own, refused the same way: a model
    that reads a bundled skill by its path can take that folder for its own.

    ``execute`` refuses a plain ``julia`` (:func:`plain_invocations`): Julia
    belongs in the session kernel, where state persists and output streams; a
    shell julia is a cold process that shares nothing with the session. A
    prompt rule alone does not reliably stop models from shelling out; the tool
    guaranteeing it does. A call that names its environment goes through, and
    so does any command in a job.

    A plain ``python`` or ``pip`` is the project's (:func:`projects_python`).
    """

    def __init__(
        self,
        *args,
        readonly_roots: tuple[Path, ...] = (),
        install: Path | None = None,
        own_python: Callable[[], Path | None] | None = None,
        refuse_julia: bool = True,
        jobs: bool = False,
        **kwargs,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._readonly_roots = tuple(
            (Path(root).resolve(), _READ_ONLY_MSG) for root in readonly_roots
        )
        if install is not None:
            self._readonly_roots += ((Path(install).resolve(), _OWN_INSTALL_MSG),)
        # For a session with a Python REPL: any other `python` than the project's lacks
        # what the session has installed, and its `pip` installs elsewhere.
        self._own_python = own_python
        # Off in a session without a Julia REPL, where the shell is the only way.
        self._refuse_julia = refuse_julia
        self._jobs = jobs

    # The stock `_execute` reads `_env` for each command. The project's Python
    # environment is made in mid-session, by the first call that needs it, so whether
    # it is there is looked up each time.
    @property
    def _env(self) -> dict[str, str]:
        return activated(self._given_env, self.cwd)

    @_env.setter
    def _env(self, env: dict[str, str]) -> None:
        self._given_env = env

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
        # ``~/.julia/Packages/...`` is the depot too. A depot Julia has not
        # made yet has nothing to compare by.
        for root, message in self._readonly_roots:
            there = root.exists()
            for candidate in (target, *target.parents):
                if candidate == root or (
                    there and candidate.exists() and os.path.samefile(candidate, root)
                ):
                    return message.format(path=file_path, cwd=self.cwd)
        return None

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        result = super().read(file_path, offset, limit)
        if result.file_data and result.file_data["encoding"] == "utf-8":
            result.file_data["content"] = _without_pictures(result.file_data["content"])
        return result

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
        # The stock tool runs the command with `shell=True`: `cmd.exe` on
        # Windows, which would run only its first line.
        if refusal := line_break_refusal(command):
            return ExecuteResponse(output=refusal, exit_code=2)
        if self._refuse_julia and "julia" in plain_invocations(command):
            hint = _LONG_RUN if self._jobs else ""
            return ExecuteResponse(output=_NO_JULIA_SHELL_MSG + hint, exit_code=2)
        try:
            own = self._own_python
            made = projects_python(command, self.cwd, own()) if own is not None else None
        except (PythonEnvError, OSError) as exc:
            return ExecuteResponse(output=f"Error: {exc}", exit_code=2)
        stopped = kwargs.get("cancellation_event")
        if made and stopped is not None and stopped.is_set():  # while it was made
            return ExecuteResponse(output=made, exit_code=130)
        response = super()._execute(command, **kwargs)
        output = _without_pictures(response.output)
        if self._jobs and output.startswith(_TIMED_OUT):
            output += _JOB_HINT
        if made:
            output = f"{output.rstrip()}\n\n[{made}]"
        return replace(response, output=output)
