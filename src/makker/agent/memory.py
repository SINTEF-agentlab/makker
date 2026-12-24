"""Workspace-scoped agent memory.

Memory is a per-workspace, index-based note system the agent maintains
itself across sessions. Only the index file (``MEMORY.md``) is loaded
into every system prompt; individual notes live as sibling markdown
files the agent reads on demand via ``read_file`` and edits via
``edit_file`` / ``write_file``.

Layout on disk (under ``workspace_state_dir() / "memory/"``)::

    memory/
    ├── MEMORY.md             # index, always loaded
    ├── user_workflow.md      # one fact per file (created on demand)
    ├── simulator_quirks.md
    └── …

Memory is workspace-scoped because ``workspace_state_dir()`` hashes the
workspace path. Different workspaces get independent memory; a future
global tier can be added by mounting a second backend route under
``/memory-global/`` and adding it to the MemoryMiddleware sources.
"""

from __future__ import annotations

import re
from pathlib import Path

from deepagents.middleware.memory import MemoryMiddleware

from makker.agent.tool_output import error_reply_tool

MEMORY_INDEX_FILENAME = "MEMORY.md"

_VALID_KINDS = ("user", "project", "simulator", "preference", "reference")

_INDEX_SEED = "# Memory index\n"

MAKKER_MEMORY_SYSTEM_PROMPT = """## Memory

This project's memory index is below: one line per note, each note a file in \
`{memory_dir}` that you can read when its line looks relevant.

Save with `remember`, in the same turn and without being asked, what a later session \
should know: who the user is and what they work on, how they want things done (a \
preference, or a correction with its reason), a quirk you confirmed, a path they \
pointed to. Not the state of the current task. When a note is no longer true, \
replace it with `remember`, or delete its file and its line in the index. Memory can \
be out of date: check it against what you see now, and trust the user and this session \
over it.

<agent_memory>
{agent_memory}
</agent_memory>"""


def ensure_memory_dir(memory_dir: Path) -> Path:
    """Create the memory dir and seed ``MEMORY.md`` on first use.

    Idempotent: existing files are left alone. Returns the resolved
    memory dir.
    """
    memory_dir.mkdir(parents=True, exist_ok=True)
    index = memory_dir / MEMORY_INDEX_FILENAME
    if not index.exists():
        index.write_text(_INDEX_SEED, encoding="utf-8")
    return memory_dir


def build_memory_middleware(backend, memory_dir: Path) -> MemoryMiddleware:
    """Stock ``MemoryMiddleware`` over the workspace memory index at its real path.

    The index and notes live at real paths under ``memory_dir`` (the agent reads
    and edits them with the file tools, and the user can open them directly), so
    the middleware source is the real ``MEMORY.md`` path and the guidelines name
    the real directory.
    """
    index_path = str(memory_dir / MEMORY_INDEX_FILENAME)
    system_prompt = MAKKER_MEMORY_SYSTEM_PROMPT.replace("{memory_dir}", str(memory_dir))
    return MemoryMiddleware(
        backend=backend,
        sources=[index_path],
        system_prompt=system_prompt,
        add_cache_control=True,
    )


def memory_note_path(memory_dir: Path, name: str) -> Path:
    """Resolve a user-typed note name to a file inside the memory dir.

    Only the basename is honoured (no traversal), and a missing ``.md``
    suffix is added, so ``user-workflow`` and ``user-workflow.md`` both work.
    """
    base = Path(name.strip()).name
    if not base.endswith(".md"):
        base += ".md"
    return memory_dir / base


def list_memory_notes(memory_dir: Path) -> list[Path]:
    """Note files beside the index, sorted by name."""
    if not memory_dir.is_dir():
        return []
    return sorted(
        path
        for path in memory_dir.glob("*.md")
        if path.is_file() and path.name != MEMORY_INDEX_FILENAME
    )


def render_memory_overview(memory_dir: Path) -> str:
    """Markdown body for the TUI ``/memory`` card: the index plus note files."""
    index_path = memory_dir / MEMORY_INDEX_FILENAME
    try:
        index = index_path.read_text(encoding="utf-8").strip()
    except OSError:
        index = "(no memory index yet)"

    lines = [index, "", "---", ""]
    notes = list_memory_notes(memory_dir)
    if notes:
        lines.append("Notes on disk:")
        lines.extend(f"- `{path.name}` ({path.stat().st_size} bytes)" for path in notes)
    else:
        lines.append("No notes yet. The agent adds them with its `remember` tool.")
    lines += [
        "",
        f"Stored in `{memory_dir}`.",
        "`/memory <note>` shows one note · `/memory edit [note]` opens it in your editor.",
    ]
    return "\n".join(lines)


_TITLE_MAX_CHARS = 80
# What a title keeps besides letters and digits: no characters that start
# markdown structure, end the index entry's code span or open a tag.
_TITLE_PUNCTUATION = frozenset(" .,:;'\"()/+=%&?!_-")


def _clean_title(title: str) -> str:
    """The title as one plain, short line.

    It goes into ``MEMORY.md``, which every later session loads into its system
    prompt, so it may not add lines or structure to it.
    """
    kept = "".join(ch if ch.isalnum() or ch in _TITLE_PUNCTUATION else " " for ch in title)
    return " ".join(kept.split())[:_TITLE_MAX_CHARS].rstrip() or "Untitled"


def _slugify(title: str) -> str:
    # Letters of any alphabet stay, so that different titles are different files.
    # 60 of them, at up to four bytes each, fit in a file name.
    slug = (re.sub(r"[\W_]+", "-", title.lower()).strip("-") or "note")[:60]
    # The index is MEMORY.md. On a case-insensitive filesystem a note saved as
    # "memory.md" is that same file, and writing it would replace the index.
    return f"{slug}-note" if f"{slug}.md" == MEMORY_INDEX_FILENAME.lower() else slug


def _note_path(memory_dir: Path, title: str) -> Path:
    """The file of the note with this title, whatever its name, or of a new one."""
    for path in list_memory_notes(memory_dir):
        if f"\ndescription: {title}\n" in path.read_text(encoding="utf-8", errors="replace"):
            return path
    return memory_dir / f"{_slugify(title)}.md"


def _index_hook(content: str) -> str:
    """One-line hook for the index, derived from the note body."""
    first = next((line.strip() for line in content.splitlines() if line.strip()), "")
    first = re.sub(r"\s+", " ", first)
    return first[:100] + ("…" if len(first) > 100 else "")


def _append_index_entry(index_path: Path, *, title: str, filename: str, hook: str) -> None:
    """Add a one-line pointer to MEMORY.md, skipping duplicates by filename."""
    text = index_path.read_text(encoding="utf-8") if index_path.exists() else _INDEX_SEED
    marker = f"(file: `{filename}`)"
    entry = f"- `{title}` — {hook} {marker}"
    lines = [line for line in text.splitlines() if marker not in line]
    if not text.endswith("\n"):
        text += "\n"
    index_path.write_text("\n".join(lines).rstrip() + "\n" + entry + "\n", encoding="utf-8")


def make_remember_tool(memory_dir: Path):
    """Build the ``remember`` tool that persists one durable fact to memory.

    Writes directly to the per-workspace memory dir (bypassing the approval
    gate that fronts ``write_file``/``edit_file``) and keeps ``MEMORY.md`` in
    sync, so saving a fact is a single low-friction call. A note already
    there is replaced only when the call says so; otherwise the reply shows it.
    """

    @error_reply_tool
    async def remember(
        content: str, title: str, kind: str = "project", replace: bool = False
    ) -> str:
        """Save one fact to this project's memory, where later sessions find it.
        One fact for each call, and never a credential.

        Args:
            content: The fact, in a few sentences.
            title: A one-line title.
            kind: user, project, simulator, preference or reference.
            replace: True to replace the note already saved under this title.
        """
        ensure_memory_dir(memory_dir)
        normalized_kind = kind.strip().lower()
        if normalized_kind not in _VALID_KINDS:
            normalized_kind = "project"

        title = _clean_title(title)
        note_path = _note_path(memory_dir, title)
        body = content.strip()
        if note_path.exists() and not replace:
            saved = note_path.read_text(encoding="utf-8", errors="replace")
            return (
                f"ERROR: not saved, {note_path} is already a note. To change it, call again with "
                "replace=True and all it should say; for another fact, use another title. "
                f"It says:\n\n{saved}"
            )
        note_path.write_text(
            f"---\nname: {note_path.stem}\ndescription: {title}\ntype: {normalized_kind}\n---\n\n"
            f"{body}\n",
            encoding="utf-8",
        )
        _append_index_entry(
            memory_dir / MEMORY_INDEX_FILENAME,
            title=title,
            filename=note_path.name,
            hook=_index_hook(body),
        )
        return f"remembered `{title}` → {note_path} (kind={normalized_kind})"

    return remember
