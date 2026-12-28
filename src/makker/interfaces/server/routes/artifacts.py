"""What a session holds: its artifacts, the transcript download, the memory and
context panels, and files uploaded into its workspace.
"""

from __future__ import annotations

import asyncio
import itertools
import re
import shutil
import unicodedata
from pathlib import Path
from typing import Annotated, Any, BinaryIO
from urllib.parse import unquote

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response

from makker.interfaces.server.deps import ManagerDep
from makker.interfaces.server.replay import _session_state_dir, _session_workspace
from makker.trace import TraceLog, schema

router = APIRouter()


# Inert page policy for the canvas iframe: no scripts (the body is markdown the
# agent may have read), only inline styles and images. Defense in depth alongside
# the markdown renderer's html=False escaping.
_DOC_CSP = (
    "default-src 'none'; img-src 'self' data: http: https:; style-src 'unsafe-inline'; "
    "font-src data:; base-uri 'none'; form-action 'none'"
)


def _doc_page(title: str, body_html: str) -> str:
    """Wrap rendered HTML in a minimal, self-contained page for the canvas iframe."""
    import html as _html

    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<meta http-equiv='Content-Security-Policy' content=\"{_DOC_CSP}\">"
        "<title>" + _html.escape(title) + "</title><style>"
        "body{margin:0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;"
        "color:#1f2328;background:#fff;line-height:1.6}"
        ".page{max-width:760px;margin:0 auto;padding:2rem 1.6rem}"
        "h1,h2,h3{line-height:1.3;letter-spacing:-0.01em}h1{font-size:1.5rem}"
        "code{font-family:ui-monospace,Consolas,monospace;background:#f0f1ee;padding:.1em .35em;"
        "border-radius:5px;font-size:.88em}"
        "pre{background:#f0f1ee;border:1px solid #e3e3df;border-radius:10px;padding:.8rem;"
        "overflow:auto}"
        "pre code{background:none;padding:0}a{color:#0e7490}"
        ".meta{color:#6b7280;font-size:.8rem;margin:0 0 1.2rem;overflow-wrap:anywhere}"
        ".meta code{background:none;padding:0}"
        "@media (prefers-color-scheme:dark){body{color:#e6e7ea;background:#25262b}"
        "code,pre{background:#2d2f36}pre{border-color:#34363d}a{color:#38bdf8}"
        ".meta{color:#9aa0a8}}"
        "</style></head><body><div class='page'>" + body_html + "</div></body></html>"
    )


def _workspace(session_id: str, host: Any) -> Path | None:
    """The folder the session works in: the live session's, else the one its
    record is kept for."""
    if host is not None and host.workspace is not None:
        return host.workspace
    return _session_workspace(session_id)


def _output_dir(session_id: str, host: Any) -> Path | None:
    """The session's output folder: the live session's when it is loaded, else
    the one on disk, so a plot or report stays fetchable after the session left
    the live registry or the server restarted."""
    from makker.session import existing_output_dir

    if host is not None:
        return host.session.output_dir
    workspace = _session_workspace(session_id)
    return existing_output_dir(session_id, workspace) if workspace else None


def _resolve_artifact(output_dir: Path, path: str):
    """The artifact file for ``path``, or ``None`` if it escapes the artifacts dir."""
    base = (output_dir / "artifacts").resolve()
    target = (base / path).resolve()
    if not target.is_file() or not target.is_relative_to(base):
        return None
    return target


# HEAD too: the canvas probes a plot's URL with it before mounting the frame.
@router.api_route("/sessions/{session_id}/artifacts/{path:path}", methods=["GET", "HEAD"])
def get_artifact(session_id: str, path: str, manager: ManagerDep) -> FileResponse:
    out_dir = _output_dir(session_id, manager.get(session_id))
    if out_dir is None:
        raise HTTPException(status_code=404, detail="no such session")
    target = _resolve_artifact(out_dir, path)
    if target is None:
        raise HTTPException(status_code=404, detail="no such artifact")
    from makker.agent.pictures import PAGES_DIR

    closed = target.parent.name == PAGES_DIR
    headers = {"Content-Security-Policy": _CLOSED_PAGE} if closed else None
    return FileResponse(target, headers=headers)


# A page some program wrote runs its scripts, as a document of no origin: it gets no
# cookie of this server's and reads nothing of the page around it. Its forms work, but
# are sent nowhere.
_CLOSED_PAGE = "sandbox allow-scripts allow-forms; form-action 'none'"


@router.get("/sessions/{session_id}/picture")
def get_picture(session_id: str, path: str, manager: ManagerDep) -> FileResponse:
    """A picture or a film a reply links to, named as the agent names files, or
    as the session's tools name a file of its own (``artifacts/<name>``).

    The file itself while it is there, else the copy the session kept of it.
    """
    from makker.agent.pictures import FILMS, PICTURES, linked_file

    host = manager.get(session_id)
    workspace = _workspace(session_id, host)
    found = linked_file(path, workspace, _output_dir(session_id, host))
    shown = found if found is not None and found.suffix.lower() in PICTURES | FILMS else None
    target = shown or _kept_copy(session_id, host, path, workspace)
    if target is None:
        raise HTTPException(status_code=404, detail="no such picture or film")
    # ``sandbox``: an SVG opened on its own is a page, and runs no script.
    # ``no-cache``: the agent may draw the same file again.
    headers = {"Content-Security-Policy": "sandbox", "Cache-Control": "no-cache"}
    return FileResponse(target, headers=headers)


# The largest file a link opens as text.
_MAX_TEXT_BYTES = 2 * 1024 * 1024


@router.get("/sessions/{session_id}/file")
def get_file(session_id: str, path: str, manager: ManagerDep) -> PlainTextResponse:
    """A file a reply links to, named as the agent names files, as text.

    Whoever may use this server can have the agent read any file (see
    ``access.py``), so this opens no door. It is sent as plain text whatever
    it holds, so a page the agent wrote is read here, not run.
    """
    from makker.agent.pictures import linked_file

    host = manager.get(session_id)
    workspace = _workspace(session_id, host)
    target = linked_file(path, workspace, _output_dir(session_id, host))
    if target is None:
        raise HTTPException(status_code=404, detail=f"There is no file {path}.")
    if target.stat().st_size > _MAX_TEXT_BYTES:
        mb = _MAX_TEXT_BYTES // (1024 * 1024)
        detail = f"{target.name} is larger than the {mb} MB a file is shown up to."
        raise HTTPException(status_code=413, detail=detail)
    try:
        text = target.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        detail = f"{target.name} is not a text file."
        raise HTTPException(status_code=415, detail=detail) from None
    headers = {
        "Content-Security-Policy": "sandbox",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-cache",
    }
    return PlainTextResponse(text, headers=headers)


def _file(session_id: str, path: str, host: Any) -> Path:
    """The file ``path`` names, or the copy the session kept of a picture that is gone."""
    from makker.agent.pictures import linked_file

    workspace = _workspace(session_id, host)
    target = linked_file(path, workspace, _output_dir(session_id, host))
    target = target or _kept_copy(session_id, host, path, workspace)
    if target is None:
        raise HTTPException(status_code=404, detail=f"There is no file {path}.")
    return target


@router.get("/sessions/{session_id}/download")
def download_file(session_id: str, path: str, manager: ManagerDep) -> FileResponse:
    """A file as it is, of any kind and size, for the user to keep."""
    target = _file(session_id, path, manager.get(session_id))
    return FileResponse(target, filename=target.name, headers={"Cache-Control": "no-cache"})


@router.get("/sessions/{session_id}/where")
def where_file(session_id: str, path: str, manager: ManagerDep) -> dict[str, str]:
    """A file's full path, for the desktop app to open it."""
    return {"path": str(_file(session_id, path, manager.get(session_id)))}


# The most entries of one folder the file tree is sent.
_MAX_ENTRIES = 500


@router.get("/sessions/{session_id}/files")
def list_files(session_id: str, manager: ManagerDep, dir: str = "") -> dict[str, Any]:
    """One folder of the session's project for the file tree, folders first.

    Only the project folder and what is under it, without the hidden entries.
    A folder there that is a link to one elsewhere is a folder of the project:
    the tree opens what it lists. ``changed`` marks what was written since the
    session started.
    """
    import os

    from makker.paths import workspace_root
    from makker.session import started_from_id

    host = manager.get(session_id)
    root = _workspace(session_id, host) or (workspace_root() if host is not None else None)
    if root is None:
        raise HTTPException(status_code=404, detail="no such session")
    root = root.resolve()
    # By its name under the project, with `..` taken out but no link followed.
    folder = Path(os.path.normpath(root / dir))
    if not folder.is_dir() or not folder.is_relative_to(root):
        raise HTTPException(status_code=404, detail=f"There is no folder {dir}.")
    started = started_from_id(session_id)
    since = started.timestamp() if started else float("inf")
    entries = []
    with os.scandir(folder) as found:
        for entry in found:
            if entry.name.startswith("."):
                continue
            try:
                entries.append(
                    {
                        "name": entry.name,
                        "dir": entry.is_dir(),
                        "changed": entry.stat().st_mtime >= since,
                    }
                )
            except OSError:  # a link to nothing, or gone since it was listed
                continue
    entries.sort(key=lambda e: (not e["dir"], e["name"].lower()))
    return {"entries": entries[:_MAX_ENTRIES], "more": max(0, len(entries) - _MAX_ENTRIES)}


def _kept_copy(session_id: str, host: Any, path: str, workspace: Path | None) -> Path | None:
    """The copy the session kept of a linked picture whose file is gone."""
    from makker.agent.pictures import linked_copy
    from makker.paths import resolve_agent_path

    named = resolve_agent_path(unquote(path), workspace=workspace)
    state_dir = host.session.state_dir if host else _session_state_dir(session_id)
    out_dir = _output_dir(session_id, host)
    if named is None or state_dir is None or out_dir is None:
        return None
    # A connection of its own: this route runs in a threadpool (see ``get_context``).
    with TraceLog.open_readonly(state_dir / "trace.sqlite") as log:
        return linked_copy(log, out_dir, named)


def _transcript(session_id: str, host: Any, *, markdown: bool) -> str:
    """The session's transcript as it stands now."""
    state_dir = host.session.state_dir if host else _session_state_dir(session_id)
    if state_dir is None:
        raise HTTPException(status_code=404, detail="no such session")
    from makker.transcript import render_html, render_markdown

    with TraceLog.open_readonly(state_dir / "trace.sqlite") as log:
        events = list(log.iter_events())
    if markdown:
        return render_markdown(events)
    # Inline images so the downloaded transcript shows its plots on its own,
    # off the server (the artifacts live in the session's output folder).
    out_dir = _output_dir(session_id, host)
    artifact_dirs = [out_dir / "artifacts", out_dir] if out_dir else []
    return render_html(events, artifact_dirs=artifact_dirs)


@router.get("/sessions/{session_id}/archive")
def download_session(session_id: str, manager: ManagerDep) -> Response:
    """The session as one zip: its transcript, written now, and what it made
    (its figures, reports and other output)."""
    from makker.interfaces.server.archive import download

    host = manager.get(session_id)
    written = {
        "transcript.html": _transcript(session_id, host, markdown=False),
        "transcript.md": _transcript(session_id, host, markdown=True),
    }
    out_dir = _output_dir(session_id, host)
    return download(out_dir.name if out_dir else session_id, out_dir, written=written)


@router.get("/sessions/{session_id}/transcript")
def get_transcript(
    session_id: str, manager: ManagerDep, format: str = "html", view: bool = False
) -> Response:
    """The session transcript: to share (html or md), or, with ``view``, the page
    to read in the canvas. Sandboxed there, as any page Makker did not write
    itself: the conversation quotes what tools and the model wrote."""
    md = format in ("md", "markdown")
    body = _transcript(session_id, manager.get(session_id), markdown=md)
    if view and not md:
        return HTMLResponse(
            body,
            headers={
                "Content-Security-Policy": "sandbox allow-scripts",
                "Cache-Control": "no-cache",
            },
        )
    ext = "md" if md else "html"
    return PlainTextResponse(
        body,
        media_type="text/markdown" if md else "text/html",
        headers={"Content-Disposition": f"attachment; filename=transcript.{ext}"},
    )


@router.get("/sessions/{session_id}/memory")
def get_memory(session_id: str, manager: ManagerDep) -> Response:
    """The session's workspace memory, rendered as a page for the canvas."""
    host = manager.get(session_id)
    if host is None:
        raise HTTPException(status_code=404, detail="no such session")
    from makker.agent.memory import render_memory_overview
    from makker.transcript.markdown_html import render_markdown_html

    body = render_markdown_html(render_memory_overview(host.memory_dir))
    return HTMLResponse(_doc_page("Memory", body))


@router.get("/sessions/{session_id}/context")
def get_context(session_id: str, manager: ManagerDep) -> dict[str, Any]:
    """The context view (``context_panel.context_report``) as data, for the web panel.

    The TUI renders the same report, so both show the same figures.
    """
    host = manager.get(session_id)
    if host is None:
        raise HTTPException(status_code=404, detail="no such session")
    from makker.context_panel import context_report

    # A fresh connection on the trace file: this endpoint runs in a threadpool, and
    # the session's own SQLite connection is bound to the event loop's thread.
    with TraceLog.open_readonly(host.session.state_dir / "trace.sqlite") as log:
        return context_report(log)


_MAX_UPLOAD_BYTES = 100 * 1024 * 1024


def _save_upload(folder: Path, name: str, source: BinaryIO) -> Path:
    """Copy an upload into ``folder``, with a number in its name when that is taken."""
    folder.mkdir(parents=True, exist_ok=True)
    stem, suffix = Path(name).stem, Path(name).suffix
    for n in itertools.count(1):
        dest = folder / (name if n == 1 else f"{stem}-{n}{suffix}")
        try:
            target = dest.open("xb")
        except FileExistsError:
            continue
        try:
            with target:
                shutil.copyfileobj(source, target)
        except BaseException:
            dest.unlink(missing_ok=True)
            raise
        return dest


@router.post("/sessions/{session_id}/upload")
async def upload_file(
    session_id: str, file: Annotated[UploadFile, File()], manager: ManagerDep
) -> dict[str, str]:
    """Save an uploaded file into the session workspace so the agent can use it.

    Files land under ``uploads/`` in the workspace the agent runs in, so the
    user can refer to ``uploads/<name>`` and the file tools / REPL read it.
    """
    from makker.paths import workspace_root

    host = manager.get(session_id)
    if host is None:
        raise HTTPException(status_code=404, detail="no such session")
    ws = host.workspace or workspace_root()
    if (file.size or 0) > _MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="upload too large (max 100 MB)")
    # Basename only, of letters and digits in any language (no path separators escape).
    name = unicodedata.normalize("NFC", Path(file.filename or "upload").name)
    safe = re.sub(r"[^\w.-]", "_", name).lstrip(".") or "upload"
    saved = await asyncio.to_thread(_save_upload, ws / "uploads", safe, file.file)
    rel = f"uploads/{saved.name}"
    host.session.trace.append(schema.UPLOAD, {"path": rel})
    return {"path": rel}
