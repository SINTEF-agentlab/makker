"""A download made on the way out: a folder, and texts written for it, as one zip.

It is sent a piece at a time. A project can hold gigabytes of results, which
must fit neither in memory nor in a second copy on disk.
"""

from __future__ import annotations

import os
import zipfile
from collections.abc import Collection, Iterator, Mapping
from pathlib import Path

from fastapi.responses import StreamingResponse


class _Chunks:
    """What the zip writer writes to: the bytes wait here until they are sent."""

    def __init__(self) -> None:
        self.waiting: list[bytes] = []

    def write(self, data: bytes) -> int:
        self.waiting.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        pass

    def take(self) -> Iterator[bytes]:
        waiting, self.waiting = self.waiting, []
        yield from waiting


def _zipped(
    top: str, folder: Path | None, skip: Collection[Path], written: Mapping[str, str]
) -> Iterator[bytes]:
    out = _Chunks()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in written.items():
            archive.writestr(f"{top}/{name}", text)
            yield from out.take()
        # ``os.walk`` does not follow a link to a folder.
        for root, dirs, files in os.walk(folder) if folder else ():
            here = Path(root).relative_to(folder)
            dirs[:] = sorted(d for d in dirs if here / d not in skip)
            for name in sorted(files):
                path = Path(root) / name
                if not path.is_file() or path.is_symlink() or here / name in skip:
                    continue
                if (here / name).as_posix() in written:
                    continue
                try:
                    # A file dated before 1980, which zip cannot say, goes in as of 1980.
                    arcname = (Path(top) / here / name).as_posix()
                    info = zipfile.ZipInfo.from_file(path, arcname, strict_timestamps=False)
                    info.compress_type = zipfile.ZIP_DEFLATED
                    big = info.file_size >= 1 << 31
                    # No further than the size it had: its place in the zip was made
                    # for that, and a file that grew past 2 GiB would not fit it.
                    left = info.file_size
                    with path.open("rb") as source, archive.open(info, "w", force_zip64=big) as to:
                        while left and (piece := source.read(min(left, 1 << 20))):
                            to.write(piece)
                            left -= len(piece)
                            yield from out.take()
                except (OSError, ValueError):
                    # Gone or unreadable since the walk, or a name zip cannot carry:
                    # left out before anything of it is written, and the rest comes.
                    continue
    yield from out.take()


def download(
    name: str,
    folder: Path | None,
    *,
    skip: Collection[Path] = (),
    written: Mapping[str, str] | None = None,
) -> StreamingResponse:
    """``name``.zip: one folder ``name`` with the texts in ``written`` (by file
    name) and ``folder``'s files, without the paths in ``skip``."""
    # A header carries Latin-1 only, so the name is cut down to plain characters.
    plain = "".join(c if c.isascii() and (c.isalnum() or c in "-_.") else "-" for c in name)
    top = plain.strip(".") or "makker"
    return StreamingResponse(
        _zipped(top, folder, skip, written or {}),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{top}.zip"'},
    )
