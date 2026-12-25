"""Tiny display-policy helpers shared by approval and tool rendering.

Also the single home for the streamed tool-output display policy: every
surface accumulates a bounded tail of the raw stream and re-renders it through
the terminal emulator on a throttle, so a progress bar's carriage returns
collapse to one updating block and a chatty tool cannot burn the event loop.
The scheduling machinery differs per surface (a Textual timer in the TUI, an
asyncio task on the server); the policy numbers must not.
"""

from __future__ import annotations

import re
from typing import Any

# Largest raw-stream tail kept per tool call for live re-rendering.
TOOL_STREAM_TAIL_CAP = 256 * 1024
# Minimum seconds between re-renders of one tool's stream.
TOOL_STREAM_RENDER_INTERVAL = 0.1

_MAX_PREVIEW_LINES = 120
_MAX_PREVIEW_CHARS = 4000
TRUNCATED = "\n... [preview truncated]"


def truncate_preview(
    text: str,
    *,
    max_lines: int = _MAX_PREVIEW_LINES,
    max_chars: int = _MAX_PREVIEW_CHARS,
    marker: str = TRUNCATED,
) -> str:
    """Trim ``text`` to fit within ``max_lines``/``max_chars`` for inline previews."""

    lines = text.splitlines()
    truncated = False

    if len(lines) > max_lines:
        lines = lines[:max_lines]
        truncated = True

    rendered = "\n".join(lines)
    if len(rendered) > max_chars:
        rendered = rendered[:max_chars].rstrip()
        truncated = True

    if truncated:
        rendered += marker
    return rendered


def fenced_block(text: str, *, language: str = "") -> str:
    """Wrap ``text`` in a backtick fence long enough to survive embedded backticks."""

    runs = re.findall(r"`+", text)
    fence = "`" * max(3, max((len(run) for run in runs), default=0) + 1)
    head = f"{fence}{language}" if language else fence
    return f"{head}\n{text}\n{fence}"


def inline_code(text: str) -> str:
    """``text`` as a Markdown code span, shown as it is whatever it contains."""

    text = " ".join(text.splitlines()) or " "
    fence = "`" * (max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)
    # Markdown takes one space off each end, and a backtick there needs one between.
    pad = " " if text[0] in "` " or text[-1] in "` " else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def shorten(text: str, limit: int) -> str:
    """Trim ``text`` to ``limit`` characters, appending ``...`` if it was clipped."""

    if len(text) <= limit:
        return text
    return text[: limit - 3] + "..."


def shorten_single_line(text: str, limit: int) -> str:
    """Collapse whitespace and trim to ``limit`` characters."""

    return shorten(" ".join(text.split()), limit)


# The marks of a heading, a quote or a list, which a space follows (so not the
# minus of a number), and those of emphasis around words. As in the web UI's
# ``snippet`` (steps.ts).
_LINE_MARK = re.compile(r"^(?:(?:#{1,6}|>|[-*+])\s+)+")
_EMPHASIS = re.compile(r"(^|\W)(\*{1,3})(\S(?:[^*]*[^\s*])?)\2(?=\W|$)")


def task_title(description: str) -> str:
    """A subagent's name: the first line with words of the task it was given,
    without Markdown's marks; empty when there is none."""
    for line in description.splitlines():
        if line.strip().startswith("```"):
            continue
        plain = _EMPHASIS.sub(r"\1\3", _LINE_MARK.sub("", line.strip())).replace("`", "")
        if re.search(r"\w", plain):
            return shorten(plain, 80)
    return ""


# One ``read_file`` gutter row: a right-justified line marker, optionally with a
# ``.<n>`` suffix marking the continuation of an over-long line, then the
# separator. Two spaces is the separator the framework emits today; the tab is
# the older ``cat -n`` form, which stored transcripts still carry. The separator
# belongs to the framework and has changed before, so this pattern lives in one
# place and every surface that shows ``read_file`` output strips through it.
READ_FILE_GUTTER = re.compile(r"^ *\d+(?:\.\d+)?(?:\t|  )")


def strip_read_file_gutter(text: str) -> str:
    """Drop the line-number gutter from each ``read_file`` row that carries one."""

    return "\n".join(READ_FILE_GUTTER.sub("", line, count=1) for line in text.splitlines())


# Under this, a duration is not worth showing: a number that flashes up is noise.
WORTH_TIMING = 2.0


def format_seconds(seconds: float) -> str:
    """How long something took or has run: "12s", "1:05"."""
    whole = max(0, int(seconds))
    return f"{whole}s" if whole < 60 else f"{whole // 60}:{whole % 60:02d}"


def short_path(path: str) -> str:
    """A path as its last two segments: enough to tell files apart, short enough
    for a line."""
    parts = [part for part in path.replace("\\", "/").split("/") if part]
    # Marked as cut, so that a path outside the project does not read as one in it.
    return "…/" + "/".join(parts[-2:]) if len(parts) > 2 else path


# The arguments that say what a call acts on, in the order they are looked for.
_WHAT_KEYS = (
    "title",
    "caption",
    "description",
    "code",
    "command",
    "pattern",
    "query",
    "file_path",
    "path",
    "slot",
)


def step_what(args: dict[str, Any] | None) -> str:
    """What a tool call acts on, in one line: its description, else its code's
    first line, the command, the pattern, or the file (as its last two segments)."""
    if not args:
        return ""
    for key in _WHAT_KEYS:
        value = args.get(key)
        if not value:
            continue
        if key == "description":
            if title := task_title(str(value)):
                return title
            continue
        line = next((ln.strip() for ln in str(value).splitlines() if ln.strip()), "")
        return short_path(line) if key in ("file_path", "path") else line
    first = next(iter(args.values()), None)
    return "" if first is None or isinstance(first, dict | list) else str(first).split("\n")[0]
