"""The Session object: unit of work for one Makker invocation."""

from __future__ import annotations

import contextlib
import json
import re
import shutil
import tempfile
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from makker.context_budget import ContextBudget
from makker.julia.session import JuliaSession
from makker.julia.warmup import WarmPackage
from makker.message_queue import MessageQueue
from makker.paths import session_output_dir, workspace_state_dir
from makker.trace import TraceLog
from makker.trace.schema import (
    HOST_CONTEXT,
    SESSION_END,
    SESSION_RESUME,
    SESSION_START,
    SESSION_TITLE,
)

# What is refused while the agent is rebuilt around a change of its plugins or
# of the MCP servers.
CHANGING = "the session is changing its plugins or tools: try again when that is done"

TITLE_FILENAME = "title"
HOST_CONTEXT_FILENAME = "host_context.json"
APPROVAL_FILENAME = "approval-mode"
_SLUG_MAX_CHARS = 32
_TITLE_MAX_CHARS = 80


class HostBusy(RuntimeError):
    """The session cannot take this change now; the message says what to wait for."""


def default_session_id(now: datetime | None = None) -> str:
    """A sortable session id: minute-resolution timestamp + short random suffix.

    ``2026-06-12-2315-3f2a`` sorts chronologically in every directory listing;
    the suffix keeps two sessions started the same minute distinct.
    """
    stamp = (now or datetime.now()).strftime("%Y-%m-%d-%H%M")
    return f"{stamp}-{uuid.uuid4().hex[:4]}"


def _slugify_title(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    if len(slug) > _SLUG_MAX_CHARS:
        slug = slug[:_SLUG_MAX_CHARS].rsplit("-", 1)[0] or slug[:_SLUG_MAX_CHARS]
    return slug


def truncate_title(text: str, max_chars: int = _TITLE_MAX_CHARS) -> str:
    """Trim ``text`` to at most ``max_chars`` on a word boundary, with an ellipsis
    (counted within the limit) when it had to be cut."""
    if len(text) <= max_chars:
        return text
    # Leave room for the ellipsis so the result never exceeds max_chars, even when
    # the cut falls mid-word (no space to break on).
    head = text[: max_chars - 1]
    return (head.rsplit(" ", 1)[0] or head) + "…"


def derive_session_title(prompt: str) -> str:
    """A short human-readable title from the session's first prompt."""
    first_line = next((line.strip() for line in prompt.splitlines() if line.strip()), "")
    return truncate_title(re.sub(r"\s+", " ", first_line))


def read_session_title(state_dir: Path) -> str | None:
    """The stored title for a session state dir, if one was adopted."""
    path = state_dir / TITLE_FILENAME
    try:
        title = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return title or None


def read_host_context(state_dir: Path) -> dict[str, Any] | None:
    """The host application's last-known selection for a session state dir.

    Stored beside the trace so a session resumed from disk still knows which of
    the host app's objects it was working on, even when the front end that
    resumes it was opened without one (a plain browser tab rather than the app's
    frame). A missing, unreadable, or non-object file reads as "none known":
    host context is an enrichment, never a precondition for opening a session.
    """
    path = state_dir / HOST_CONTEXT_FILENAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def resumed_approval(mode: str | None, state_dir: Path) -> str | None:
    """The approval mode a session resumes in: ``mode``, a new one's, or the one
    chosen in it before where that asks more."""
    from makker.user_config import APPROVAL_MODES

    try:
        chosen = (state_dir / APPROVAL_FILENAME).read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return mode
    known = [m for m in (mode or "ask", chosen) if m in APPROVAL_MODES]
    return min(known, key=APPROVAL_MODES.index) if len(known) == 2 else mode


def recorded_model(state_dir: Path) -> str | None:
    """The model a session last ran, from its trace, so a resume continues on it.

    ``None`` when the trace is missing or recorded no model (a session from
    before models were recorded).
    """
    from makker.trace.schema import MODEL

    path = state_dir / "trace.sqlite"
    if not path.exists():
        return None
    try:
        trace = TraceLog(path)
        try:
            event = trace.last_event((MODEL,))
        finally:
            trace.close()
    except Exception:
        return None
    model = event.payload.get("model") if event else None
    return model if isinstance(model, str) and model else None


@dataclass(frozen=True)
class SessionInfo:
    """One resumable session on disk, as shown by listings and pickers."""

    session_id: str
    state_dir: Path
    title: str | None
    started: datetime


def started_from_id(session_id: str) -> datetime | None:
    try:
        return datetime.strptime(session_id[:15], "%Y-%m-%d-%H%M")
    except ValueError:
        return None


def last_write(state_dir: Path) -> float | None:
    """When a session's trace was last written to, or ``None`` when it has none.

    New events go to the write-ahead log first. An empty one says nothing: only
    reading the trace makes it.
    """
    try:
        written = (state_dir / "trace.sqlite").stat().st_mtime
    except OSError:
        return None
    with contextlib.suppress(OSError):
        wal = (state_dir / "trace.sqlite-wal").stat()
        if wal.st_size:
            written = max(written, wal.st_mtime)
    return written


def session_info(state_dir: Path) -> SessionInfo:
    started = started_from_id(state_dir.name)
    if started is None:
        started = datetime.fromtimestamp(state_dir.stat().st_mtime)
    return SessionInfo(
        session_id=state_dir.name,
        state_dir=state_dir,
        title=read_session_title(state_dir),
        started=started,
    )


def list_sessions(state_root: Path | None = None) -> list[SessionInfo]:
    """Every session under this workspace's state dir, newest first.

    The start time comes from the timestamped id when present (legacy UUID
    sessions fall back to the directory's mtime), so mixed listings still
    sort sensibly.
    """
    root = sessions_root(state_root)
    if not root.is_dir():
        return []
    infos = [session_info(entry) for entry in root.iterdir() if (entry / "trace.sqlite").exists()]
    infos.sort(key=lambda info: info.started, reverse=True)
    return infos


def resolve_session_id(text: str, *, state_root: Path | None = None) -> str | None:
    """Resolve an exact session id or a unique prefix to a stored session."""
    text = text.strip()
    if not text:
        return None
    ids = [info.session_id for info in list_sessions(state_root)]
    if text in ids:
        return text
    matches = [sid for sid in ids if sid.startswith(text)]
    return matches[0] if len(matches) == 1 else None


def sessions_root(state_root: Path | None = None) -> Path:
    """Where session subdirectories live.

    Defaults to ``$STATE_HOME/workspaces/<hash>/sessions/`` via
    ``workspace_state_dir()``. Tests can pass an explicit ``state_root``
    that holds ``sessions/`` directly.
    """
    base = state_root if state_root is not None else workspace_state_dir()
    return base / "sessions"


def session_dir(session_id: str, *, state_root: Path | None = None) -> Path:
    return sessions_root(state_root) / session_id


def open_session_dir(
    session_id: str | None = None, *, state_root: Path | None = None
) -> tuple[str, Path]:
    """The id and state folder of the given session, or of a new one.

    A new session claims a folder that did not exist yet (``mkdir`` fails on one
    that does, in any process), so two sessions started the same minute never
    share a folder, even when their random suffixes match.
    """
    if session_id is not None:
        dir_ = session_dir(session_id, state_root=state_root)
        dir_.mkdir(parents=True, exist_ok=True)
        return session_id, dir_
    sessions_root(state_root).mkdir(parents=True, exist_ok=True)
    while True:
        sid = default_session_id()
        dir_ = session_dir(sid, state_root=state_root)
        try:
            dir_.mkdir()
        except FileExistsError:
            continue
        return sid, dir_


def last_session_path(state_root: Path | None = None) -> Path:
    base = state_root if state_root is not None else workspace_state_dir()
    return base / "last-session"


def read_last_session(state_root: Path | None = None) -> str | None:
    p = last_session_path(state_root)
    if not p.exists():
        return None
    sid = p.read_text(encoding="utf-8").strip()
    return sid or None


def write_last_session(session_id: str, *, state_root: Path | None = None) -> None:
    p = last_session_path(state_root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(session_id, encoding="utf-8")


def clean_title(text: str) -> str:
    """A title someone typed, as a listing keeps one: one line, cut to its length."""
    return truncate_title(re.sub(r"\s+", " ", text).strip())


def retitle_stored_session(state_dir: Path, title: str) -> None:
    """Rename a session that is not open, by its state folder.

    Writes what ``Session.retitle`` writes for an open one: the title file that
    listings and a later resume read, and the trace event a transcript reads.
    """
    (state_dir / TITLE_FILENAME).write_text(title + "\n", encoding="utf-8")
    with TraceLog(state_dir / "trace.sqlite") as log:
        log.append(SESSION_TITLE, {"session_id": state_dir.name, "title": title})


def delete_session_record(state_dir: Path) -> None:
    """Remove a closed session's record: its conversation, its trace and what
    else it kept in its state folder.

    The output folder under the workspace (figures, reports, files the session
    wrote) is the user's and stays. Raises ``OSError`` when a file is still held
    open, which leaves the record in place.
    """
    shutil.rmtree(state_dir)
    # ``sessions/<id>`` sits beside the pointer to the session last used.
    pointer = state_dir.parent.parent / "last-session"
    with contextlib.suppress(OSError):
        if pointer.read_text(encoding="utf-8").strip() == state_dir.name:
            pointer.unlink()


def existing_output_dir(session_id: str, workspace: Path | None = None) -> Path | None:
    """The session's existing output dir, accounting for an adopted title slug.

    ``adopt_title`` renames ``sessions/<sid>/`` to ``sessions/<sid>-<slug>/``, so a
    resumed session finds its folder by prefix. Both names can end up on disk (a
    stray empty ``<sid>/`` next to the real ``<sid>-<slug>/``); prefer the one that
    actually holds the session's output — its ``artifacts/`` for a plotting session,
    else any non-empty dir (a chat-only session keeps ``report.html`` at the root,
    not under ``artifacts/``) — so a resumed plot or report still resolves rather
    than the empty stray dir winning just because it sorts first.
    """
    base = session_output_dir(session_id, workspace)
    candidates: list[Path] = []
    if base.is_dir():
        candidates.append(base)
    if base.parent.is_dir():
        candidates += [m for m in sorted(base.parent.glob(base.name + "-*")) if m.is_dir()]
    if not candidates:
        return None

    def _has_artifacts(d: Path) -> bool:
        art = d / "artifacts"
        return art.is_dir() and any(art.iterdir())

    def _has_output(d: Path) -> bool:
        # Real output: a file at the root (e.g. report.html) or a non-empty subdir.
        # A stray dir whose only entry is an empty ``artifacts/`` must not count.
        return any(e.is_file() or (e.is_dir() and any(e.iterdir())) for e in d.iterdir())

    return (
        next((c for c in candidates if _has_artifacts(c)), None)
        or next((c for c in candidates if _has_output(c)), None)
        or candidates[0]
    )


def _ensure_makker_gitignore(output_dir: Path) -> None:
    """Drop a ``.gitignore`` at the root of ``<workspace>/makker-output/``
    so generated sessions, transcripts, and reports stay out of the user's repo.

    ``output_dir`` is ``<workspace>/makker-output/sessions/<date>-<sid>/``;
    the gitignore goes two levels up at
    ``<workspace>/makker-output/.gitignore``.
    """
    root = output_dir.parent.parent
    gitignore = root / ".gitignore"
    if gitignore.exists():
        return
    gitignore.write_text("*\n", encoding="utf-8")


class _Repl:
    """One of a session's REPLs, as whoever asks has it: a subagent has its own
    of each one the session has (``Session.subagent_repls``)."""

    def __set_name__(self, _owner: type, name: str) -> None:
        self._language = name

    def __get__(self, session: Session | None, _owner: type | None = None) -> Any:
        if session is None:  # the dataclass asks for a default: there is none
            raise AttributeError(self._language)
        repl, others = session.__dict__.get(self._language), session.subagent_repls
        return repl if repl is None or others is None else others.mine(self._language, repl)

    def __set__(self, session: Session, repl: Any) -> None:
        session.__dict__[self._language] = repl


@dataclass
class Session:
    """A live Makker session. Construct via ``Session.create``.

    Direct construction is supported for tests that want to wire a Session
    around a pre-built trace, but production code should always go through
    ``create`` so the on-disk layout and the ``session_start`` lifecycle
    event are guaranteed.
    """

    # The Julia REPL, or ``None`` in a session without one.
    julia: JuliaSession | None = _Repl()
    # The Python REPL (``makker.python.repl.PythonRepl``) when the workspace
    # has one; it starts on its first call. Set after construction.
    python = _Repl()
    # The subagents' own (``makker.agent.subagent_repls.SubagentRepls``). Without
    # them a subagent works in the session's.
    subagent_repls: Any | None = field(default=None, kw_only=True)
    # The session's jobs (``makker.jobs.manager.Jobs``) when it keeps any.
    jobs: Any | None = field(default=None, kw_only=True)
    # How to stop each tool call that runs, by its id (``agent.call_controls``).
    stop_call: dict[str, Callable[[], None]] = field(default_factory=dict, kw_only=True)
    # What the user sent while a turn runs, until the agent gets it.
    queue: MessageQueue = field(default_factory=MessageQueue, kw_only=True)
    # What the agent changes the session's plugin list through
    # (``makker.plugins.listing.PluginControl``), when the list can change.
    plugin_control: Any | None = field(default=None, kw_only=True)
    state_dir: Path
    output_dir: Path
    trace: TraceLog
    # The folder the session works in. ``None`` means the process-wide one
    # (``paths.workspace_root()``), which is what a path helper falls back to.
    workspace: Path | None = field(default=None, kw_only=True)
    session_id: str
    ephemeral_memory: bool = False
    # Whether the agent gets the user's own skills (their folders under the home
    # folder, the state home and the workspace) besides the bundled ones. Evals
    # leave them out so a developer's skills don't change what is measured.
    user_skills: bool = True
    # Whether plot_julia may open a live Makie window for the user (interactive
    # session with a display). Headless and one-shot runs render offscreen to a file.
    open_windows: bool = False
    # Human-readable title derived from the first prompt (see ``adopt_title``).
    title: str | None = None
    # The titles of the session's plugins ("JutulDarcy, OPM Flow"): what the
    # session is called.
    label: str = ""
    # The host application's current selection, when the agent is embedded in one
    # (see ``adopt_host_context``): an opaque JSON object naming the app's own
    # objects. Plugin tools read it to default their arguments; the agent is
    # told about it through the ``host-context`` plugin's prompt fragment.
    host_context: dict[str, Any] | None = None
    # Where the host application's own HTTP API listens, for this launch only.
    # Never persisted: it describes the application as it is running now, so a
    # remembered address could point a later session somewhere that has moved.
    # A plugin's tools read it to reach the application (``None`` when the
    # session was not launched from one, which means those tools cannot work).
    host_api: str | None = None
    # The running agent's context budget (window, its source, compaction point),
    # set each time an agent is built for this session.
    context_budget: ContextBudget | None = None
    # The model record this session last wrote to its trace, so an agent built
    # again on the same model (when Julia comes up, say) writes none.
    model_recorded: dict[str, Any] | None = field(default=None, repr=False)
    # Whether this session continues an earlier conversation. The thread state
    # is restored from the checkpointer; the Julia REPL is not.
    resumed: bool = False
    # The front end driving this session ("tui" or "web"); tools that only receive
    # the session (e.g. a plugin's ToolFactory) read this to match the surface
    # ``build_agent`` was composed for.
    surface: str = "tui"
    # The bound port of this session's Bonito live-plot server (web surface only),
    # once ``plot_julia`` starts it; ``None`` before that. The server's ``/live/...``
    # reverse proxy reads this to know which local port to forward a live plot's
    # traffic to, so the browser never needs its own route to that ephemeral port.
    web_plot_port: int | None = None
    # The secret in that server's figure routes (``plot_julia_src.viz_route``),
    # which makes a live plot's URL the capability to view it.
    web_plot_secret: str | None = None
    # The live figures that server still serves (its routes), as the kernel last
    # reported them. A replay offers a live view only of these; a figure closed or
    # released since then shows its poster instead of a dead page.
    live_routes: set[str] = field(default_factory=set)
    # Public URL prefix the browser sees this server under (e.g. ``/restricted`` when
    # an SSO wrapper reverse-proxies the UI). Empty means the server is at ``/``.
    # Stored paths stay unprefixed; the wire layer and Bonito ``proxy_url`` apply it.
    base_path: str = ""
    # The browser canvas panel's current size in CSS pixels (web surface only),
    # kept fresh by the client over the stream socket. ``plot_julia`` uses its
    # aspect to extend a new figure's height toward the panel's shape when the
    # model gave no explicit size; ``None`` until a client reports one.
    web_canvas_hint: tuple[int, int] | None = None
    # Has the window that shows this session use a page beside the conversation
    # (``agent/pages.py``) and gives its answer. ``None`` where no window can.
    ask_window: Callable[[dict[str, Any]], Awaitable[dict[str, Any] | None]] | None = None
    _ephemeral_memory_dir: Path | None = field(default=None, repr=False)
    # Reports written this session (resolved paths). ``write_report`` may replace
    # them, and the transcript beside each is refreshed at turn end (see
    # ``refresh_report_transcripts``).
    reports: set[Path] = field(default_factory=set, repr=False)
    # The session's use of the first warm-up package of its plugins, shared by
    # the background warm-up and the plot tool so neither repeats a failed load.
    warm: WarmPackage = field(default_factory=lambda: WarmPackage(""), repr=False)

    @property
    def display_name(self) -> str:
        """What the session works with, by name: its plugins, else its one REPL."""
        one_repl = self.python is not None and self.julia is None
        return self.label or ("Python" if one_repl else "Makker")

    @classmethod
    def create(
        cls,
        *,
        julia: JuliaSession | None,
        plugins: Sequence[str] = (),
        session_id: str | None = None,
        state_root: Path | None = None,
        workspace: Path | None = None,
        ephemeral_memory: bool = False,
        open_windows: bool = False,
        surface: str = "tui",
    ) -> Session:
        """A new session in ``workspace`` (default: the process's folder): its
        output goes under that folder, and its record under the folder's state
        dir unless ``state_root`` names another."""
        if state_root is None:
            state_root = workspace_state_dir(workspace)
        sid, dir_ = open_session_dir(session_id, state_root=state_root)
        return cls._open(
            SESSION_START,
            dir_,
            session_output_dir(sid, workspace),
            plugins,
            julia=julia,
            session_id=sid,
            workspace=workspace,
            ephemeral_memory=ephemeral_memory,
            open_windows=open_windows,
            surface=surface,
        )

    @classmethod
    def resume(
        cls,
        *,
        julia: JuliaSession | None,
        plugins: Sequence[str] = (),
        session_id: str,
        state_root: Path | None = None,
        workspace: Path | None = None,
        ephemeral_memory: bool = False,
        open_windows: bool = False,
        surface: str = "tui",
    ) -> Session:
        """Reopen an earlier session: same id, trace, and output folder.

        The conversation itself comes back through the per-session
        checkpointer (the thread key is the session id); this restores the
        on-disk identity around it. The Julia kernel is the caller's fresh
        instance; REPL state does not survive across processes.
        """
        if state_root is None:
            state_root = workspace_state_dir(workspace)
        dir_ = session_dir(session_id, state_root=state_root)
        if not (dir_ / "trace.sqlite").exists():
            raise FileNotFoundError(f"no session trace at {dir_}")
        return cls._open(
            SESSION_RESUME,
            dir_,
            existing_output_dir(session_id, workspace) or session_output_dir(session_id, workspace),
            plugins,
            julia=julia,
            session_id=session_id,
            workspace=workspace,
            ephemeral_memory=ephemeral_memory,
            open_windows=open_windows,
            surface=surface,
            title=read_session_title(dir_),
            host_context=read_host_context(dir_),
            resumed=True,
        )

    @classmethod
    def _open(
        cls, event: str, state_dir: Path, output_dir: Path, plugins: Sequence[str], **fields: Any
    ) -> Session:
        """The session recorded in ``state_dir``, its trace opened with ``event``.
        Its output goes to ``output_dir``, or to ``state_dir`` where the
        workspace is not writable."""
        try:
            (output_dir / "artifacts").mkdir(parents=True, exist_ok=True)
            _ensure_makker_gitignore(output_dir)
        except OSError:
            output_dir = state_dir
        trace = TraceLog(state_dir / "trace.sqlite")
        trace.append(event, {"session_id": fields["session_id"], "plugins": list(plugins)})
        # The agent builder seeds the memory index when it mounts the dir.
        ephemeral_dir = (
            Path(tempfile.mkdtemp(prefix="makker-ephemeral-"))
            if fields.get("ephemeral_memory")
            else None
        )
        return cls(
            state_dir=state_dir,
            output_dir=output_dir,
            trace=trace,
            _ephemeral_memory_dir=ephemeral_dir,
            **fields,
        )

    def forget_live_plots(self) -> None:
        """Forget the live plot server and its figures: they went with the
        REPL's old state, and the next plot starts a new one."""
        self.web_plot_port = self.web_plot_secret = None
        self.live_routes = set()

    def drop_empty_output(self) -> None:
        """Remove this session's output folder when nothing was written to it, and
        ``makker-output/`` with it when that then holds nothing else. A session
        that made no file leaves none in the folder it ran in."""
        out = self.output_dir
        if out == self.state_dir:
            return
        with contextlib.suppress(OSError):
            if any(path.is_file() for path in out.rglob("*")):
                return
            shutil.rmtree(out)
            out.parent.rmdir()  # ``sessions/``, when this was its last one
            root = out.parent.parent
            if [path.name for path in root.iterdir()] == [".gitignore"]:
                shutil.rmtree(root)

    def memory_dir(self, *, workspace_memory: Path) -> Path:
        """Resolved memory directory for this session."""
        if self.ephemeral_memory and self._ephemeral_memory_dir is not None:
            return self._ephemeral_memory_dir
        return workspace_memory

    def adopt_title(self, prompt: str) -> None:
        """Derive the session title from its first prompt and adopt it.

        Stores the title beside the trace (for session listings), records it
        as a trace event, and renames the *output* directory to carry a slug
        so result folders read like the work they hold. The state directory
        and ``session_id`` never change: open SQLite handles, the ``/session/``
        mount, and the checkpointer thread key all point there. Best-effort
        and idempotent; a failed rename just keeps the plain name.
        """
        if self.title is not None:
            return
        title = derive_session_title(prompt)
        if not title:
            return
        self.title = title
        with contextlib.suppress(OSError):
            (self.state_dir / TITLE_FILENAME).write_text(title + "\n", encoding="utf-8")
        self.trace.append(SESSION_TITLE, {"session_id": self.session_id, "title": title})

        slug = _slugify_title(title)
        if not slug or self.output_dir == self.state_dir:
            return
        target = self.output_dir.with_name(f"{self.output_dir.name}-{slug}")
        try:
            self.output_dir.rename(target)
        except OSError:
            return
        self.output_dir = target

    def retitle(self, title: str) -> None:
        """Replace the session title after it was first adopted (e.g. an LLM one).

        Unlike ``adopt_title`` this overwrites an existing title: it updates the
        title file that session listings read and records a trace event. The
        output-directory slug is deliberately left as the first-prompt one, so
        nothing on disk has to be renamed (and no open handles are disturbed);
        only the displayed name changes. Best-effort and a no-op for empty input.
        """
        title = re.sub(r"\s+", " ", title).strip()
        if not title or title == self.title:
            return
        self.title = title
        with contextlib.suppress(OSError):
            (self.state_dir / TITLE_FILENAME).write_text(title + "\n", encoding="utf-8")
        self.trace.append(SESSION_TITLE, {"session_id": self.session_id, "title": title})

    def adopt_host_context(self, context: dict[str, Any] | None) -> bool:
        """Record the host application's selection; return whether it changed.

        Persists it beside the trace (so a from-disk resume knows it) and records
        a trace event, which is what makes a mid-session change auditable: the
        system prompt only ever states the *current* selection, so the trace is
        the only place the earlier one survives. Returns ``False`` for an
        unchanged value so callers can skip the agent rebuild that adopting a new
        one requires. Writing is best-effort; an unwritable state dir costs the
        durability of the value, not the session.
        """
        if context == self.host_context:
            return False
        self.host_context = context
        path = self.state_dir / HOST_CONTEXT_FILENAME
        with contextlib.suppress(OSError):
            if context is None:
                path.unlink(missing_ok=True)
            else:
                path.write_text(json.dumps(context, indent=2, sort_keys=True), encoding="utf-8")
        self.trace.append(HOST_CONTEXT, {"session_id": self.session_id, "context": context})
        return True

    def note_report(self, report_path: Path) -> None:
        """Remember a report so its sidecar transcript is refreshed at turn end.

        ``write_report`` runs mid-turn, before the model's closing message, so
        the transcript it writes beside the report is a snapshot. Recording the
        report here lets the turn loop rewrite it from the complete trace once
        the turn settles.
        """
        self.reports.add(Path(report_path).resolve())

    def refresh_report_transcripts(self) -> None:
        """Rewrite the transcript beside each report written this session.

        Called when a turn settles (no pending interrupts), so the linked
        transcript includes the model's closing message. Best-effort: a write
        failure must never disturb the turn loop. Runs in a thread, so it reads
        the trace through a connection of its own.
        """
        if not self.reports:
            return
        from makker.transcript.report import write_sidecar_transcript

        with TraceLog.open_readonly(self.trace.path) as trace:
            events = trace.iter_events()
        for directory in {report.parent for report in self.reports}:
            with contextlib.suppress(OSError):
                write_sidecar_transcript(directory, events)

    def finalize(self) -> None:
        self.trace.append(SESSION_END, {"session_id": self.session_id})
        self.trace.close()
        if self.ephemeral_memory and self._ephemeral_memory_dir is not None:
            shutil.rmtree(self._ephemeral_memory_dir, ignore_errors=True)
            self._ephemeral_memory_dir = None
