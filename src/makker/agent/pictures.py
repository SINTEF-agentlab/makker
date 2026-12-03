"""A picture a tool hands back: kept for the user, shrunk for the model.

Every surface shows a picture from the ``ARTIFACT`` event that names its file,
so a tool that returns one saves it under the session's ``artifacts/`` and
records the event; the model gets a copy no larger than it needs. Shared by the
Julia plot tools and by MCP tools, whose results can carry pictures.
"""

from __future__ import annotations

import base64
import io
import re
import uuid
from pathlib import Path
from typing import Any

from makker.session import Session
from makker.trace.schema import ARTIFACT, artifact_payload

# The longest side of a picture the model is sent. Larger costs tokens and
# shows it nothing more.
MODEL_MAX_EDGE = 1024

_SUFFIXES = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
    "image/svg+xml": "svg",
}


def model_image(source: Path | bytes, max_edge: int = MODEL_MAX_EDGE) -> str:
    """``source`` as a PNG no longer than ``max_edge`` on a side, in base64."""
    from PIL import Image

    raw = source if isinstance(source, bytes) else None
    with Image.open(io.BytesIO(raw) if raw is not None else source) as im:
        im = im.convert("RGB")
        im.thumbnail((max_edge, max_edge))  # only shrinks; keeps the aspect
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
    """Save ``data`` under the session's ``artifacts/`` and show it inline.

    Records the ``ARTIFACT`` event every surface reads, with kind ``snapshot``
    (shown in the thread, not pinned to the canvas); ``show=False`` only saves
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
            format=suffix,
            kind="snapshot",
            size_px=_size(data),
        ),
    )
    return rel


def _size(data: bytes) -> list[int] | None:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            return [im.width, im.height]
    except Exception:
        return None
