"""Resolve and inline artifact files, contained to the run's directories.

A transcript, a study or a page with its steps inlines file *bytes* (base64 data
URIs) so it stays one shareable file. That makes containment load-bearing: a recorded or
agent-authored path must resolve to a file inside one of the run's artifact
dirs, and an absolute or ``..`` path that escapes every dir is rejected, so a
stray or crafted reference can never pull arbitrary files into a shared
document. One resolver, used by every renderer, mirroring the server's
``_resolve_artifact`` guard.
"""

from __future__ import annotations

import base64
import html
import mimetypes
import re
from collections.abc import Sequence
from pathlib import Path

# Largest artifact to base64-inline; above this, keep the path reference.
MAX_INLINE_BYTES = 10 * 1024 * 1024


def resolve_artifact_file(path: str, artifact_dirs: Sequence[Path]) -> Path | None:
    """The on-disk file for a recorded artifact path, contained to the run dirs."""
    if "\0" in path:  # names no file, and resolve() would raise
        return None
    raw = Path(path)
    for root in artifact_dirs:
        base = root.resolve()
        candidate = (base / raw).resolve()
        if candidate.is_file() and candidate.is_relative_to(base):
            return candidate
        # A path through an `artifacts/` folder: the document may sit inside it,
        # or the path is the workspace's (`makker-output/sessions/<id>/artifacts/…`).
        if "artifacts" in raw.parts[:-1]:
            tail = (base / raw.name).resolve()
            if tail.is_file() and tail.is_relative_to(base):
                return tail
    return None


def image_data_uri(path: str, artifact_dirs: Sequence[Path]) -> str | None:
    """A ``data:`` URI for a contained artifact, or ``None`` when it must not inline.

    ``None`` means the path escaped the run dirs, the file is missing or
    unreadable, it is not an image, or it is too large to inline; the caller
    decides the fallback (keep the path, or show a missing-plot note).
    """
    resolved = resolve_artifact_file(path, artifact_dirs)
    if resolved is None:
        return None
    # Images only: a reference such as `![fig](.env)` must not copy that file into a
    # shared document.
    mime = mimetypes.guess_type(resolved.name)[0] or ""
    if not mime.startswith("image/"):
        return None
    try:
        if resolved.stat().st_size > MAX_INLINE_BYTES:
            return None
        data = base64.standard_b64encode(resolved.read_bytes()).decode("ascii")
    except OSError:
        return None
    return f"data:{mime};base64,{data}"


def image_src(path: str, artifact_dirs: Sequence[Path]) -> str:
    """A self-contained ``<img>`` src for an artifact path: a base64 data URI when
    the file resolves under the run's artifact dirs, else the path unchanged.

    Embedding makes a document show its plots wherever it is opened; the plain
    path still works when the file sits beside the document.
    """
    if not path or path.startswith(("data:", "http:", "https:")):
        return path
    return image_data_uri(path, artifact_dirs) or path


_IMG_SRC = re.compile(r'(<img\b[^>]*?\bsrc=")([^"]*)(")')


def inline_images(rendered: str, artifact_dirs: Sequence[Path]) -> str:
    """``rendered`` with the pictures a reply links (by the path its tool gave)
    inlined, as the artifacts' own previews are."""
    return _IMG_SRC.sub(
        lambda m: m[1] + html.escape(image_src(html.unescape(m[2]), artifact_dirs)) + m[3],
        rendered,
    )
