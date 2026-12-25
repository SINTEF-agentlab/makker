"""A picture or a film that reaches the user: kept in the session, shrunk for the model.

Every surface shows one from the ``ARTIFACT`` event that names its file, so
whatever made it (a plot tool, a tool result, a figure in a REPL, a file any
program wrote) saves it under the session's ``artifacts/`` and records the
event; the model gets a copy of a picture no larger than it needs.
"""

from __future__ import annotations

import base64
import filecmp
import io
import re
import shutil
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname

from makker.paths import resolve_agent_path, workspace_root
from makker.session import Session
from makker.trace import TraceLog
from makker.trace.schema import ARTIFACT, artifact_payload
from makker.trace.subagents import current_task
from makker.transcript.embed import resolve_artifact_file

# The longest side of a picture the model is sent. Larger costs tokens and
# shows it nothing more.
MODEL_MAX_EDGE = 1024

# What a file is shown as, by its suffix: a picture in the thread, a film
# played there, or a page beside it.
PICTURES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}
# The suffix a picture of each type is saved with: the first of its suffixes.
_SUFFIXES = {mime: suffix[1:] for suffix, mime in reversed(PICTURES.items())}
FILMS = {".mp4": "video/mp4", ".webm": "video/webm"}
PAGES = {".html": "text/html", ".htm": "text/html"}
# Where a session keeps the pages it shows. The server serves what is in this
# folder closed off: a page's scripts run, and reach nothing of Makker's.
PAGES_DIR = "pages"
# The largest file copied into a session to be shown.
MAX_SHOWN_BYTES = 200 * 1024 * 1024


def model_image(source: Path | bytes) -> str:
    """``source`` as a PNG no longer than ``MODEL_MAX_EDGE`` on a side, in base64."""
    from PIL import Image

    raw = source if isinstance(source, bytes) else None
    with Image.open(io.BytesIO(raw) if raw is not None else source) as im:
        if im.has_transparency_data:  # on white, as a page shows it
            im = im.convert("RGBA")
            im = Image.alpha_composite(Image.new("RGBA", im.size, "white"), im)
        im = im.convert("RGB")
        im.thumbnail((MODEL_MAX_EDGE, MODEL_MAX_EDGE))  # only shrinks; keeps the aspect
        buf = io.BytesIO()
        im.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def model_image_block(source: Path | bytes) -> dict[str, Any]:
    return {"type": "image", "mime_type": "image/png", "base64": model_image(source)}


def save_picture(
    session: Session,
    data: bytes,
    *,
    mime: str,
    caption: str,
    tool_call_id: str | None,
    stem: str = "picture",
    show: bool = True,
) -> str:
    """Save ``data``, a picture a call made, under the session's ``artifacts/``.

    Records the ``ARTIFACT`` event every surface reads, with kind ``step``: the
    user has it beside the call that made it, and the agent chooses what is
    shown large (a link in its reply, or ``show``). ``show=False`` only saves
    it. Returns the path, relative to the session's output folder.
    """
    # The type comes from another program: only letters and digits reach the path.
    suffix = _SUFFIXES.get(mime) or re.sub(r"[^a-z0-9]", "", mime.rpartition("/")[2])[:8] or "bin"
    rel = f"artifacts/{stem}-{uuid.uuid4().hex[:12]}.{suffix}"
    path = session.output_dir / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if not show:
        return rel
    session.trace.append(
        ARTIFACT,
        artifact_payload(
            path=rel,
            mime=mime,
            caption=caption,
            tool_call_id=tool_call_id,
            task=current_task(),
            format=suffix,
            kind="step",
            size_px=_size(data),
        ),
    )
    return rel


def saved_note(session: Session, rel: str, what: str = "picture") -> str:
    """The line the model reads about a picture a call made: where the user has it."""
    where = agent_path(session, session.output_dir / rel)
    if session.surface != "web":
        return f"[{what} shown to the user, saved at {where}]"
    return (
        f"[{what} saved at {where}: the user has it small beside this step, and "
        f"`![caption]({where})` in your reply shows it large]"
    )


def agent_path(session: Session, path: Path) -> str:
    """``path`` as the agent names files: under the workspace, or in full."""
    try:
        return path.relative_to(session.workspace or workspace_root()).as_posix()
    except ValueError:
        return path.as_posix()


def show_figures(session: Session, files: list[Path], *, tool_call_id: str | None) -> list[str]:
    """Take the figure files a REPL wrote into the session, beside their call.

    Each is moved under ``artifacts/`` with its title as the caption: the one
    its PNG carries, or the text file of its name beside it. Returns where they
    are now, relative to the session's output folder, in the order given.
    """
    shown = []
    for file in files:
        try:
            data = file.read_bytes()
            file.unlink()
        except OSError:
            continue
        rel = save_picture(
            session,
            data,
            mime="image/png",
            caption=_png_title(data) or _title_beside(file) or "Figure",
            tool_call_id=tool_call_id,
            stem="figure",
        )
        shown.append(rel)
    return shown


def _title_beside(file: Path) -> str:
    """The title a writer that cannot put it in the PNG left in ``<name>.txt``."""
    beside = file.with_suffix(".txt")
    try:
        title = beside.read_text(encoding="utf-8").strip()
        beside.unlink()
    except OSError:
        return ""
    return title


def _png_title(data: bytes) -> str:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            return str(im.info.get("Title") or "")
    except Exception:
        return ""


def copy_to_show(session: Session, source: Path) -> str:
    """Copy a picture, a film or a page into the session's ``artifacts/``, to be shown.

    A copy, so what was shown stays as it was when the file is written again;
    a picture or film that is the session's already is shown as it is. A page
    is always copied, into the folder that is served closed off.
    Returns the copy's path, relative to the session's output folder. Raises
    ``ValueError`` for a file that is none of them, or is too large to copy.
    Touches no trace, so a large copy can run off the event loop.
    """
    suffix = source.suffix.lower()
    if suffix not in PICTURES and suffix not in FILMS and suffix not in PAGES:
        raise ValueError(
            f"{source.name} is not a picture ({_names(PICTURES)}), "
            f"a film ({_names(FILMS)}) or a page ({_names(PAGES)})"
        )
    if source.stat().st_size > MAX_SHOWN_BYTES:
        mb = source.stat().st_size // (1024 * 1024)
        raise ValueError(
            f"{source.name} is {mb} MB; a file is shown up to {MAX_SHOWN_BYTES // (1024 * 1024)} MB"
        )
    output = session.output_dir.resolve()
    folder = f"artifacts/{PAGES_DIR}" if suffix in PAGES else "artifacts"
    if source.resolve().is_relative_to(output / folder):
        return source.resolve().relative_to(output).as_posix()
    stem = re.sub(r"[^A-Za-z0-9._-]", "_", source.stem)[:40] or "file"
    rel = f"{folder}/{stem}-{uuid.uuid4().hex[:8]}{suffix}"
    target = session.output_dir / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)
    return rel


def record_shown(
    session: Session,
    rel: str,
    *,
    caption: str,
    tool_call_id: str | None,
    source: Path,
    kind: str | None = None,
) -> None:
    """Show the copy ``copy_to_show`` made of ``source``: the event every surface reads.

    The event names the file it shows, so a reply that links the same file is
    known to show the same picture. ``kind`` defaults to how the file is shown.
    """
    suffix = Path(rel).suffix.lower()
    mime = PICTURES.get(suffix) or FILMS.get(suffix) or PAGES[suffix]
    session.trace.append(
        ARTIFACT,
        artifact_payload(
            path=rel,
            mime=mime,
            caption=caption,
            tool_call_id=tool_call_id,
            task=current_task(),
            format=suffix[1:],
            # A page is pinned beside the conversation; the rest shows in it.
            kind=kind or ("page" if suffix in PAGES else "snapshot"),
            size_px=_size(session.output_dir / rel) if suffix in PICTURES else None,
            linked_from=str(source),
        ),
    )


# A picture in Markdown: ``![caption](file)``. A file with a space in its name stands
# in ``<>``, one may have parentheses in pairs, and a title may follow.
_LINKED = re.compile(
    r"!\[([^\]]*)\]\(\s*(?:<([^<>\n]+)>|((?:[^()\s]|\([^()\s]*\))+))(?:\s[^)]*)?\)"
)


def linked_file(path: str, workspace: Path | None, own: Path | None = None) -> Path | None:
    """The file a reply names as ``path``, or ``None``.

    Named as the agent names files; a link may also be a ``file:`` address or
    spell a space as ``%20``. A file of the session's own may be named as its
    tools name it, ``artifacts/<name>``: it is looked for in ``own``, the
    session's output folder, when the project has no such file.
    """
    if re.match(r"(?i)(https?:)?//|data:", path):
        return None
    if path.startswith("file:"):
        path = url2pathname(urlsplit(path).path)
    for name in (path, unquote(path)):
        target = resolve_agent_path(name, workspace=workspace)
        if target is not None and target.is_file():
            return target
        if own is not None and name.startswith("artifacts/"):
            target = resolve_artifact_file(name, [own])
            if target is not None:
                return target
    return None


def linked_picture(path: str, workspace: Path | None, own: Path | None = None) -> Path | None:
    """The picture file a reply names as ``path``, or ``None``."""
    target = linked_file(path, workspace, own)
    return target if target is not None and target.suffix.lower() in PICTURES else None


def keep_linked_pictures(session: Session, text: str) -> None:
    """Copy the pictures ``text`` links into the session and record them.

    The reply shows the picture where it stands, from the file it names. The
    copy is the record: the transcript and the report have it, the TUI lists
    it, and the reply keeps its picture when the file is gone. A picture that
    is already the session's, or the same as the last copy of that file (one
    ``show`` made counts), is not copied again.
    """
    artifacts = (session.output_dir / "artifacts").resolve()
    for caption, bracketed, bare in _LINKED.findall(text):
        source = linked_picture(bracketed or bare, session.workspace)
        if source is None or source.resolve().is_relative_to(artifacts):
            continue
        last = linked_copy(session.trace, session.output_dir, source)
        try:
            if last is not None and filecmp.cmp(source, last, shallow=False):
                continue
            rel = copy_to_show(session, source)
        except (ValueError, OSError):
            continue
        record_shown(
            session,
            rel,
            caption=caption or source.name,
            tool_call_id=None,
            source=source,
            kind="linked",
        )


def linked_copy(trace: TraceLog, output_dir: Path, source: Path) -> Path | None:
    """The newest copy a session keeps of the linked picture ``source``."""
    for event in reversed(trace.events_of(ARTIFACT)):
        if event.payload.get("linked_from") == str(source):
            copy = output_dir / str(event.payload.get("path"))
            return copy if copy.is_file() else None
    return None


def _names(suffixes: dict[str, str]) -> str:
    return ", ".join(suffix[1:] for suffix in suffixes)


def _size(source: Path | bytes) -> list[int] | None:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(source) if isinstance(source, bytes) else source) as im:
            return [im.width, im.height]
    except Exception:
        return None
