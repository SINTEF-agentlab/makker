"""Friendly, user-facing names for the agent's tools.

One source of truth shared by every surface that shows a tool to a person (the
live TUI steps, the approval prompt, and the HTML transcript), so a tool reads
the same everywhere. The agent-facing tool *id* (``run_julia``, ``execute``,
...) is never shown raw to the user. The web UI keeps its own copy of the
activity phrases (``webapp/src/steps.ts``).
"""

from __future__ import annotations

from makker.mcp_servers import server_of, split_tool_name

_TOOL_LABELS: dict[str, str] = {
    "run_julia": "Julia",
    "run_python": "Python",
    "plot_julia": "Julia plot",
    "recapture_julia_plot": "Recapture plot",
    "close_julia_plots": "Close plots",
    # Their names before 0.7.0, for sessions recorded then.
    "recapture_plot": "Recapture plot",
    "close_plots": "Close plots",
    # Gone, for sessions that have them.
    "record_attempt": "Record attempt",
    "write_report": "Report",
    "show": "Show",
    "use_page": "Use page",
    "execute": "Shell",
    "read_file": "Read",
    "write_file": "Write",
    "edit_file": "Edit",
    "delete": "Delete",
    "glob": "Find files",
    "grep": "Search",
    "ls": "List",
    "write_todos": "Plan",
    "task": "Subagent",
    "history": "History",
    "ask_user": "Question",
    "reset_julia": "Reset Julia",
    "reset_python": "Reset Python",
    "remember": "Remember",
    "start_job": "Start job",
    "list_jobs": "Jobs",
    "wait_job": "Wait for job",
    "stop_job": "Stop job",
    "add_plugin": "Add plugin",
    "remove_plugin": "Remove plugin",
}


def tool_label(name: str) -> str:
    """The user-facing name for a tool id; unknown tools show their raw id.

    An MCP server's tool reads as its server and tool: ``viewer: render``.
    """
    if name in _TOOL_LABELS:
        return _TOOL_LABELS[name]
    if parts := split_tool_name(name):
        return f"{parts[0]}: {parts[1]}"
    return name


# What a tool did, for one call and for several, as a group's summary says it
# ("Read 4 files, ran Julia"). A tool not listed reads "Used <label>".
_TOOL_ACTIVITY: dict[str, tuple[str, str]] = {
    "read_file": ("Read a file", "Read {n} files"),
    "grep": ("Searched", "Searched {n} times"),
    "glob": ("Looked for files", "Looked for files {n} times"),
    "ls": ("Listed a folder", "Listed {n} folders"),
    "run_julia": ("Ran Julia", "Ran Julia {n} times"),
    "run_python": ("Ran Python", "Ran Python {n} times"),
    "plot_julia": ("Made a plot", "Made {n} plots"),
    "recapture_julia_plot": ("Captured a plot", "Captured {n} plots"),
    "close_julia_plots": ("Closed plots", "Closed plots {n} times"),
    "recapture_plot": ("Captured a plot", "Captured {n} plots"),
    "close_plots": ("Closed plots", "Closed plots {n} times"),
    "show": ("Showed a file", "Showed {n} files"),
    "use_page": ("Used a page", "Used a page {n} times"),
    "execute": ("Ran a command", "Ran {n} commands"),
    "write_file": ("Wrote a file", "Wrote {n} files"),
    "edit_file": ("Edited a file", "Made {n} edits"),
    "delete": ("Deleted a file", "Deleted {n} files"),
    "task": ("Ran a subagent", "Ran {n} subagents"),
    "history": ("Looked back", "Looked back {n} times"),
    "ask_user": ("Asked you", "Asked you {n} times"),
    "reset_julia": ("Restarted Julia", "Restarted Julia {n} times"),
    "reset_python": ("Restarted Python", "Restarted Python {n} times"),
    "remember": ("Saved a note", "Saved {n} notes"),
    "start_job": ("Started a job", "Started {n} jobs"),
    "list_jobs": ("Checked the jobs", "Checked the jobs {n} times"),
    "wait_job": ("Waited for a job", "Waited for jobs {n} times"),
    "stop_job": ("Stopped a job", "Stopped {n} jobs"),
    "add_plugin": ("Added a plugin", "Added {n} plugins"),
    "remove_plugin": ("Removed a plugin", "Removed {n} plugins"),
}


def tool_activity(name: str, count: int) -> str:
    """What ``count`` calls of a tool did, in a few words ("Read 4 files").

    An MCP server's tools count together, under the server: "Used viewer 3 times".
    """
    parts = split_tool_name(name)
    label = parts[0] if parts else tool_label(name)
    one, many = _TOOL_ACTIVITY.get(name, (f"Used {label}", f"Used {label} {{n}} times"))
    return one if count == 1 else many.format(n=count)


def activity_summary(names: list[str]) -> str:
    """A run of calls in one line, in the order each tool first ran:
    ``["read_file", "grep", "read_file"]`` reads "Read 2 files, searched"."""
    counts: dict[str, int] = {}
    for name in names:
        # One server's tools are one entry; any of its names stands for them all.
        server = server_of(name)
        key = next((n for n in counts if server and server_of(n) == server), name)
        counts[key] = counts.get(key, 0) + 1
    phrases = [tool_activity(name, n) for name, n in counts.items()]
    return ", ".join(p if i == 0 else p[0].lower() + p[1:] for i, p in enumerate(phrases))
