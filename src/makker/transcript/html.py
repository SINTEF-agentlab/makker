"""Render a trace log as a self-contained HTML transcript."""

from __future__ import annotations

import base64
import hashlib
import html
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from makker.agent.approval import approvals_of, questions_put
from makker.agent.ask import answered_in
from makker.preview import WORTH_TIMING, format_seconds, step_what
from makker.tool_labels import activity_summary, tool_label
from makker.trace import Event, schema
from makker.trace.subagents import by_task
from makker.transcript.embed import image_src, inline_images
from makker.transcript.events import ArtifactPayload, model_line, offload_line, questions_over
from makker.transcript.highlight import (
    PLAIN_OUTPUT_TOOLS,
    SIMULATOR_TOOLS,
    TOOL_CODE_LANGUAGES,
    highlight_code,
    highlight_code_blocks_in_html,
    infer_tool_code_language,
    is_julia_source,
    pygments_css,
)
from makker.transcript.markdown_html import (
    looks_like_markdown,
    render_markdown_html,
    strip_line_number_prefixes,
    strip_yaml_frontmatter,
)
from makker.transcript.math import MATH_HINT

_STYLES = """
:root {
  color-scheme: light dark;
  --bg: #f8f9fb;
  --surface: #ffffff;
  --border: #d8dee9;
  --text: #1f2937;
  --muted: #6b7280;
  --user: #2563eb;
  --assistant: #059669;
  --reasoning: #7c3aed;
  --tool: #d97706;
  --approval: #dc2626;
  --artifact: #0891b2;
  --session: #475569;
  --code-bg: #f6f8fa;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #0f1419;
    --surface: #1a2332;
    --border: #334155;
    --text: #e2e8f0;
    --muted: #94a3b8;
    --code-bg: #0d1117;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0;
  font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
  background: var(--bg);
  color: var(--text);
  line-height: 1.5;
}
.wrap { max-width: 960px; margin: 0 auto; padding: 1.5rem 1rem 3rem; }
header {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 0.9rem 1.25rem;
  margin-bottom: 0.75rem;
}
header h1 { margin: 0 0 0.3rem; font-size: 1.3rem; }
.title-sub { margin: 0 0 0.35rem; font-size: 1rem; font-weight: 500; }
.meta { color: var(--muted); font-size: 0.85rem; margin: 0.15rem 0; }
.count { color: var(--muted); font-variant-numeric: tabular-nums; }
.badges { display: flex; flex-wrap: wrap; gap: 0.4rem; margin-top: 0.75rem; }
.badge {
  font-size: 0.75rem;
  padding: 0.15rem 0.55rem;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--bg);
}
.controls {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 0.5rem 1rem;
  margin-bottom: 0.75rem;
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem 1.25rem;
  align-items: center;
}
.controls fieldset {
  border: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem 1rem;
  align-items: center;
}
.controls legend { font-size: 0.85rem; color: var(--muted); margin-right: 0.25rem; }
.controls label { font-size: 0.85rem; cursor: pointer; }
.controls button {
  font-size: 0.85rem;
  padding: 0.35rem 0.75rem;
  border-radius: 6px;
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--text);
  cursor: pointer;
}
.timeline { display: flex; flex-direction: column; gap: 0.75rem; }
.event {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 0.85rem 1rem;
}
.event h3 {
  margin: 0.15rem 0 0.5rem;
  font-size: 1rem;
  font-weight: 600;
}
.event h4 {
  margin: 0.75rem 0 0.35rem;
  font-size: 0.85rem;
  font-weight: 600;
  color: var(--muted);
  text-transform: uppercase;
  letter-spacing: 0.04em;
}
.event-header {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  align-items: baseline;
  margin-bottom: 0.5rem;
  font-size: 0.85rem;
}
.event-kind { font-weight: 600; }
.event-kind.user { color: var(--user); }
.event-kind.assistant { color: var(--assistant); }
.event-kind.reasoning { color: var(--reasoning); }
.event-kind.tool { color: var(--tool); }
.event-kind.approval { color: var(--approval); }
.event-kind.artifact { color: var(--artifact); }
.event-kind.session { color: var(--session); }
.event-kind.unknown { color: var(--muted); }
.event time { color: var(--muted); font-variant-numeric: tabular-nums; }
.md-content { line-height: 1.6; word-break: break-word; }
.md-content > :first-child { margin-top: 0; }
.md-content > :last-child { margin-bottom: 0; }
.md-content h1, .md-content h2, .md-content h3, .md-content h4 {
  margin: 1rem 0 0.4rem;
  line-height: 1.25;
}
.md-content h1 { font-size: 1.35rem; }
.md-content h2 { font-size: 1.15rem; margin-top: 1.1rem; }
.md-content h3 { font-size: 1.02rem; margin-top: 0.95rem; }
.md-content p { margin: 0.55rem 0; }
.md-content ul, .md-content ol { margin: 0.55rem 0 0.75rem; padding-left: 1.5rem; }
.md-content li { margin: 0.25rem 0; }
.md-content li > p { margin: 0.15rem 0; }
.md-content blockquote {
  margin: 0.5rem 0;
  padding: 0.25rem 0.75rem;
  border-left: 3px solid var(--border);
  color: var(--muted);
}
.md-content table {
  width: 100%;
  border-collapse: collapse;
  margin: 0.5rem 0;
  font-size: 0.9rem;
}
.md-content th, .md-content td {
  border: 1px solid var(--border);
  padding: 0.35rem 0.5rem;
  text-align: left;
}
.md-content th { background: var(--bg); }
.md-content img { max-width: 100%; height: auto; }
.math-display { margin: 0.6rem 0; overflow-x: auto; overflow-y: hidden; }
.math-error { color: var(--muted); }
.md-content a { color: var(--user); }
.prose-plain { white-space: pre-wrap; word-break: break-word; }
.tool-output {
  margin: 0;
}
.inline-value {
  display: inline-block;
  padding: 0.1rem 0.35rem;
  border-radius: 4px;
  background: var(--bg);
  border: 1px solid var(--border);
  font-family: ui-monospace, "Cascadia Code", "Source Code Pro", monospace;
  font-size: 0.85rem;
}
.todo-list { list-style: none; margin: 0; padding: 0; }
.todo-item {
  display: flex;
  gap: 0.5rem;
  align-items: baseline;
  padding: 0.25rem 0;
  border-bottom: 1px solid var(--border);
}
.todo-item:last-child { border-bottom: none; }
.todo-status {
  flex: 0 0 auto;
  font-size: 0.7rem;
  font-weight: 600;
  text-transform: uppercase;
  letter-spacing: 0.03em;
  padding: 0.1rem 0.4rem;
  border-radius: 999px;
  border: 1px solid var(--border);
  color: var(--muted);
}
.todo-status.completed { color: var(--assistant); }
.todo-status.in_progress { color: var(--tool); }
.todo-text { flex: 1; }
.share-note {
  margin-top: 1rem;
  padding: 0.75rem 1rem;
  border-radius: 8px;
  border: 1px dashed var(--border);
  color: var(--muted);
  font-size: 0.85rem;
}
pre, code {
  font-family: ui-monospace, "Cascadia Code", "Source Code Pro", monospace;
  font-size: 0.85rem;
}
pre {
  margin: 0;
  padding: 0.65rem 0.75rem;
  background: var(--bg);
  border: 1px solid var(--border);
  border-radius: 6px;
  overflow-x: auto;
  white-space: pre-wrap;
  word-break: break-word;
}
.md-content pre {
  margin: 0.5rem 0;
}
.md-content pre code, .md-content code {
  font-family: ui-monospace, "Cascadia Code", "Source Code Pro", monospace;
  font-size: 0.85rem;
}
.md-content :not(pre) > code {
  padding: 0.1rem 0.3rem;
  border-radius: 4px;
  background: var(--bg);
  border: 1px solid var(--border);
}
dl { margin: 0; }
dt { font-weight: 600; font-size: 0.85rem; margin-top: 0.35rem; }
dd { margin: 0.15rem 0 0 0; }
details { margin-top: 0.35rem; }
details > summary { cursor: pointer; color: var(--muted); font-size: 0.9rem; }
/* Tool calls are secondary to the conversation: a compact, collapsed row with a
   one-line peek at the input; expand for the full code and result. */
.tool-event { padding: 0.3rem 0.75rem; }
.tool-event > details { margin-top: 0; }
.tool-summary {
  display: flex;
  gap: 0.6rem;
  align-items: baseline;
  list-style: none;
  font-size: 0.85rem;
}
.tool-summary::-webkit-details-marker { display: none; }
.tool-summary::before { content: "\\25B8"; color: var(--muted); flex: 0 0 auto; }
details[open] > .tool-summary::before { content: "\\25BE"; }
.tool-peek {
  flex: 1;
  min-width: 0;
  color: var(--muted);
  font-family: ui-monospace, "Cascadia Code", "Source Code Pro", monospace;
  font-size: 0.8rem;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.tool-summary time { flex: 0 0 auto; }
.tool-body { margin-top: 0.5rem; }
.event-kind.thought { color: var(--reasoning); }
.event-kind.thought + .tool-peek { font-family: inherit; font-size: 0.85rem; font-style: italic; }
.step-failed { color: var(--approval); flex: 0 0 auto; }
.step-took { color: var(--muted); flex: 0 0 auto; font-variant-numeric: tabular-nums; }
/* The agent's work between two things it says: one line, its steps inside. */
.steps-what {
  flex: 1;
  min-width: 0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.steps-body { margin-top: 0.4rem; display: flex; flex-direction: column; }
.steps-body > .event {
  border: none;
  border-top: 1px solid var(--border);
  border-radius: 0;
  background: none;
  padding: 0.3rem 0 0.3rem 0.75rem;
}
.event.approval { border-left: 3px solid var(--approval); }
.approval-actions { margin: 0; padding-left: 1.2rem; }
.approval-actions li { margin: 0.1rem 0; }
.approval-desc { color: var(--muted); font-size: 0.9rem; margin-top: 0.15rem; }
.approval-outcome {
  margin-top: 0.6rem;
  padding-top: 0.6rem;
  border-top: 1px solid var(--border);
}
.approval-outcome p { margin: 0; }
.asked { color: var(--muted); }
figure { margin: 0.5rem 0 0; }
figure img {
  max-width: 100%;
  height: auto;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--bg);
}
figcaption { font-size: 0.85rem; color: var(--muted); margin-top: 0.35rem; }
.artifact-meta { margin: 0.25rem 0 0.5rem; }
.artifact-meta .badge { margin-right: 0.35rem; }
.inline-artifact { margin-top: 0.75rem; padding-top: 0.5rem; border-top: 1px dashed var(--border); }
.inline-artifact figure img { max-height: 320px; object-fit: contain; }
.artifact-source { margin-top: 0.5rem; }
.session-marker {
  text-align: center;
  color: var(--muted);
  font-size: 0.9rem;
  padding: 0.5rem;
}
"""

_SCRIPT = """
(function () {
  const events = document.querySelectorAll(".event[data-filter]");
  const checkboxes = document.querySelectorAll(".kind-filter");
  function applyFilters() {
    const hidden = new Set(
      [...checkboxes].filter((cb) => !cb.checked).map((cb) => cb.dataset.filter)
    );
    events.forEach((el) => {
      const kinds = el.dataset.filter.split(" ");
      el.style.display = kinds.every((kind) => hidden.has(kind)) ? "none" : "";
    });
  }
  checkboxes.forEach((cb) => cb.addEventListener("change", applyFilters));
  document.getElementById("collapse-all")?.addEventListener("click", () => {
    document.querySelectorAll("details").forEach((d) => { d.open = false; });
  });
  document.getElementById("expand-all")?.addEventListener("click", () => {
    document.querySelectorAll("details").forEach((d) => { d.open = true; });
  });
})();
"""


def _script_hash() -> str:
    """CSP source hash for the one trusted inline script (its exact bytes)."""
    digest = hashlib.sha256(_SCRIPT.encode("utf-8")).digest()
    return "sha256-" + base64.b64encode(digest).decode("ascii")


# The transcript is opened from disk and renders untrusted content (LLM messages,
# tool output, files the agent read). This CSP allows only the page's own inline
# script (matched by hash, so an injected ``<script>`` is refused) and inline
# styles; images may be inlined ``data:`` or local files (artifacts shipped beside
# the transcript) but never remote, and there is no network egress, so a tracking
# pixel or fetch smuggled into the transcript cannot fire.
_CSP = (
    "default-src 'none'; "
    f"script-src '{_script_hash()}'; "
    "img-src 'self' data: file:; "
    "style-src 'unsafe-inline'; font-src data:; base-uri 'none'; form-action 'none'"
)

_FILTER_GROUPS: dict[str, str] = {
    schema.MESSAGE_USER: "user",
    schema.MESSAGE_ASSISTANT: "assistant",
    schema.MESSAGE_REASONING: "reasoning",
    schema.TOOL_CALL: "tools",
    schema.TOOL_RESULT: "tools",
    schema.HITL_REQUEST: "approval",
    schema.HITL_RESPONSE: "approval",
    schema.ARTIFACT: "artifact",
}

_FILTER_LABELS: dict[str, str] = {
    "user": "User",
    "assistant": "Assistant",
    "reasoning": "Reasoning",
    "tools": "Tools",
    "approval": "Approval",
    schema.ARTIFACT: "Artifact",
}

# Lifecycle markers: rendered as dividers/header metadata, not filterable cards.
_SESSION_MARKER_KINDS = frozenset(
    {
        schema.SESSION_START,
        schema.SESSION_END,
        schema.SESSION_RESUME,
        schema.REPL_RESTART,
        schema.SESSION_TITLE,
        schema.CONTEXT_COMPACTION,
        schema.CONTEXT_OFFLOAD,
        schema.MODEL,
        schema.PLUGINS,
        schema.TURN_NO_REPLY,
    }
)

# Internal telemetry the trace keeps for cost/efficiency analysis and eval grading,
# but which is not part of the conversation: dropped entirely from the human
# transcript (no card, no filter chip).
_INTERNAL_KINDS = frozenset(
    {
        schema.MODEL_USAGE,
        schema.EVAL_TARGET,
        schema.UI_EVENT,
        schema.REPL_SETUP,
        schema.NEXT_STEPS,
    }
)

_KIND_LABELS: dict[str, str] = {
    **{kind: "Session" for kind in _SESSION_MARKER_KINDS},
    **{kind: _FILTER_LABELS[group] for kind, group in _FILTER_GROUPS.items()},
}


def _esc(text: Any) -> str:
    return html.escape(str(text), quote=False)


def _esc_attr(text: Any) -> str:
    return html.escape(str(text), quote=True)


def _nl2br(text: str) -> str:
    return _esc(text).replace("\n", "<br>\n")


def _render_markdown(text: str) -> str:
    rendered = highlight_code_blocks_in_html(render_markdown_html(text.strip()))
    return f'<div class="md-content">{rendered}</div>'


def _render_prose(text: str) -> str:
    stripped = text.strip()
    if not stripped:
        return ""
    if looks_like_markdown(stripped) or MATH_HINT.search(stripped):
        return _render_markdown(stripped)
    return f'<div class="prose-plain">{_nl2br(stripped)}</div>'


def _render_tool_content(content: str, *, tool_name: str | None = None) -> str:
    stripped = content.strip()
    if not stripped:
        return ""

    body = stripped

    if tool_name == "read_file":
        body = strip_line_number_prefixes(body)
        body = strip_yaml_frontmatter(body)
        if looks_like_markdown(body):
            return _render_markdown(body)
        language = infer_tool_code_language(body, tool_name)
        return highlight_code(body, language)

    if tool_name in PLAIN_OUTPUT_TOOLS:
        return highlight_code(body, "text")

    if tool_name in SIMULATOR_TOOLS:
        return highlight_code(body, "julia")
    if tool_name == "run_python":
        return highlight_code(body, "text")  # output and tracebacks, not source

    if looks_like_markdown(body) and not is_julia_source(body):
        return _render_markdown(body)

    language = infer_tool_code_language(body, tool_name)
    return highlight_code(body, language)


def _fmt_todos(value: Any) -> str:
    if not isinstance(value, list):
        return f"<pre>{_esc(repr(value))}</pre>"
    items: list[str] = []
    for item in value:
        if not isinstance(item, dict):
            items.append(f"<li><pre>{_esc(repr(item))}</pre></li>")
            continue
        status = str(item.get("status") or "pending").replace(" ", "_")
        content = str(item.get("content") or "")
        items.append(
            f'<li class="todo-item">'
            f'<span class="todo-status {_esc_attr(status)}">{_esc(status.replace("_", " "))}</span>'
            f'<span class="todo-text">{_esc(content)}</span>'
            f"</li>"
        )
    return f'<ul class="todo-list">{"".join(items)}</ul>'


def _fmt_arg_value(key: str, value: Any, *, code_language: str = "julia") -> str:
    if key == "todos":
        return _fmt_todos(value)
    if key == "code" and isinstance(value, str):
        return highlight_code(value, code_language)
    if key == "description" and isinstance(value, str):
        return _render_prose(value)
    if isinstance(value, str):
        if "\n" in value or len(value) > 120:
            language = infer_tool_code_language(value)
            return highlight_code(value, language)
        return f'<span class="inline-value">{_esc(value)}</span>'
    if isinstance(value, (dict, list)):
        try:
            pretty = json.dumps(value, indent=2, default=str)
        except TypeError:
            pretty = repr(value)
        return highlight_code(pretty, "json")
    return f'<span class="inline-value">{_esc(repr(value))}</span>'


def _artifact_meta_html(artifact: ArtifactPayload) -> str:
    badges: list[str] = []
    if artifact.slot:
        badges.append(f'<span class="badge">slot: {_esc(artifact.slot)}</span>')
    if artifact.format:
        badges.append(f'<span class="badge">format: {_esc(artifact.format)}</span>')
    if artifact.size_px is not None:
        badges.append(
            f'<span class="badge">{_esc(artifact.size_px[0])}x{_esc(artifact.size_px[1])}</span>'
        )
    if not badges:
        return ""
    return f'<p class="artifact-meta">{"".join(badges)}</p>'


def _artifact_source_html(artifact: ArtifactPayload) -> str:
    if not artifact.source_code:
        return ""
    return (
        '<details class="artifact-source">'
        "<summary>Source code</summary>"
        f"{highlight_code(artifact.source_code.rstrip(), 'julia')}"
        "</details>"
    )


def _fmt_args(args: Any, *, tool_name: str | None = None) -> str:
    if not args:
        return "<p><em>(no args)</em></p>"
    if isinstance(args, dict):
        language = TOOL_CODE_LANGUAGES.get(tool_name or "", "julia")
        items = "".join(
            f"<dt>{_esc(k)}</dt><dd>{_fmt_arg_value(k, v, code_language=language)}</dd>"
            for k, v in args.items()
        )
        return f"<dl>{items}</dl>"
    return f"<pre>{_esc(repr(args))}</pre>"


def _fmt_hitl_request(payload: dict[str, Any]) -> str:
    """Human-readable approval request: each action's tool and a readable view
    of its arguments (the command for a shell call, the path for a file edit),
    plus any description. The internal interrupt id is left out of the prose."""
    actions = approvals_of(payload.get("value"))
    if not actions:
        return _render_prose("An action is awaiting approval.")
    items: list[str] = []
    for action in actions:
        line = f"<code>{_esc(str(action.get('name', '?')))}</code>"
        summary = _hitl_action_summary(action.get("args"))
        if summary:
            line += f" {summary}"
        desc = str(action.get("description") or "").strip()
        if desc:
            line += f'<div class="approval-desc">{_esc(desc)}</div>'
        items.append(f"<li>{line}</li>")
    return f'<ul class="approval-actions">{"".join(items)}</ul>'


def _hitl_action_summary(args: Any) -> str:
    """Inline summary of an action's args: the command or path if present, else
    a compact key=value list."""
    if not isinstance(args, dict) or not args:
        return ""
    for key in ("command", "path", "file_path"):
        value = args.get(key)
        if isinstance(value, str) and value:
            return f"<code>{_esc(value)}</code>"
    return _esc(", ".join(f"{k}={v}" for k, v in args.items()))


_HITL_DECISION_LABELS = {"approve": "Approved", "reject": "Rejected", "respond": "Responded"}


def _fmt_hitl_response(payload: dict[str, Any]) -> str:
    """Human-readable approval outcome: approved / rejected / responded, with
    any message the reviewer gave."""
    inner = payload.get("payload")
    decisions = inner.get("decisions") if isinstance(inner, dict) else None
    if not isinstance(decisions, list) or not decisions:
        return _render_prose("The request was resolved.")
    lines: list[str] = []
    for decision in decisions:
        if not isinstance(decision, dict):
            continue
        dtype = str(decision.get("type") or "?")
        label = _HITL_DECISION_LABELS.get(dtype, dtype.capitalize())
        out = f"<strong>{_esc(label)}</strong>"
        message = str(decision.get("message") or "").strip()
        if message:
            out += f": {_esc(message)}"
        lines.append(f"<p>{out}</p>")
    return "".join(lines)


def _fmt_answers(answers: list[tuple[str, str | None]]) -> str:
    """What the agent asked and the user answered."""
    return "".join(
        f'<div class="asked">{_render_prose(question)}</div>'
        f"{_render_prose(answer) if answer else '<p><em>No answer</em></p>'}"
        for question, answer in answers
    )


def _first_line(text: str, limit: int = 90) -> str:
    """The first non-empty line of ``text``, truncated for a one-line summary."""
    line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    return f"{line[: limit - 1]}…" if len(line) > limit else line


def _short_time(ts: str) -> str:
    """Just the clock time from an ISO timestamp; the date sits in the header."""
    if "T" not in ts:
        return ts
    return ts.split("T", 1)[1].split("+", 1)[0].split(".", 1)[0]


def _tool_summary(args: Any) -> str:
    """A one-line peek at what a tool call did, for the collapsed summary: what
    the call says it does, else what it acts on (its code, command, pattern or
    file), as a step's line says it in the terminal."""
    if not isinstance(args, dict) or not args:
        return ""
    what = step_what(args)
    if what:
        return _first_line(what, 80)
    todos = args.get("todos")
    if isinstance(todos, list):
        done = sum(1 for t in todos if isinstance(t, dict) and t.get("status") == "completed")
        return f"{done} of {len(todos)} done"
    return ""


def _tool_event(
    *,
    label: str,
    peek: str,
    detail: str,
    ts: str,
    kind: str,
    css_kind: str = "tool",
    how: str = "",
) -> str:
    """A collapsed step row: the tool (or "Thought"), a one-line peek, how it
    went, and the timestamp, with the full args/result tucked inside."""
    peek_html = f'<span class="tool-peek">{_esc(peek)}</span>' if peek else ""
    return (
        f'<article class="event tool-event" {_event_attrs(kind)}>'
        f'<details><summary class="tool-summary">'
        f'<span class="event-kind {css_kind}">{_esc(label)}</span>'
        f"{peek_html}{how}"
        f'<time datetime="{_esc_attr(ts)}">{_esc(_short_time(ts))}</time>'
        f"</summary>"
        f'<div class="tool-body">{detail}</div>'
        f"</details></article>"
    )


@dataclass(frozen=True)
class _Step:
    """One step of the agent's work, rendered, with what its group line needs."""

    html: str
    ts: str
    tool: str | None = None  # None for a thought
    peek: str = ""
    ran: bool = True  # a call with a result; one cancelled has none
    failed: bool = False
    start: float | None = None  # epoch seconds
    seconds: float | None = None


def _epoch(ts: str) -> float | None:
    try:
        return datetime.fromisoformat(ts).timestamp()
    except (TypeError, ValueError):
        return None


def _how_html(*, failed: str, seconds: float | None) -> str:
    """How a step or a group went: a failure, and a duration worth showing."""
    out = f'<span class="step-failed">{_esc(failed)}</span>' if failed else ""
    if seconds is not None and seconds >= WORTH_TIMING:
        out += f'<span class="step-took">{format_seconds(seconds)}</span>'
    return out


def _steps_html(steps: list[_Step]) -> str:
    """A run of steps between two things the agent says or shows: one line saying
    what they did, the steps inside. A lone step is just its own row."""
    if len(steps) == 1:
        return steps[0].html
    tools = [step for step in steps if step.tool is not None]
    # Updating the plan is not work done: the summary leaves it out.
    calls = [step for step in tools if step.tool != "write_todos"]
    ran = [step.tool or "" for step in calls if step.ran]
    if len(calls) == 1:
        # One call and the thinking around it: the call's own line says more.
        what = f"{tool_label(calls[0].tool or '')} {calls[0].peek}".strip()
    elif ran:
        what = activity_summary(ran)
    elif calls:
        what = "Nothing ran"
    else:
        what = "Updated the plan" if tools else "Thought"
    starts = [step.start for step in tools if step.start is not None]
    ends = [
        step.start + step.seconds
        for step in tools
        if step.start is not None and step.seconds is not None
    ]
    seconds = max(ends) - min(starts) if starts and ends else None
    failed = sum(step.failed for step in tools)
    how = _how_html(failed=f"{failed} failed" if failed else "", seconds=seconds)
    ts = steps[0].ts
    # It hides only when every kind of step in it is filtered out.
    filters = " ".join(sorted({"tools" if step.tool else "reasoning" for step in steps}))
    return (
        f'<article class="event tool-event steps" data-filter="{filters}">'
        f'<details><summary class="tool-summary">'
        f'<span class="steps-what">{_esc(what)}</span>{how}'
        f'<time datetime="{_esc_attr(ts)}">{_esc(_short_time(ts))}</time>'
        f"</summary>"
        f'<div class="steps-body">{"".join(step.html for step in steps)}</div>'
        f"</details></article>"
    )


def _event_header(kind: str, label: str, ts: str, css_kind: str) -> str:
    return (
        f'<div class="event-header">'
        f'<span class="event-kind {css_kind}">{_esc(label)}</span>'
        f'<time datetime="{_esc_attr(ts)}">{_esc(_short_time(ts))}</time>'
        f"</div>"
    )


def _tool_result_block(content: str, *, tool_name: str | None = None) -> str:
    lines = content.splitlines()
    rendered = _render_tool_content(content, tool_name=tool_name)
    if len(lines) > 20:
        return f"<details><summary>Result ({len(lines)} lines)</summary>{rendered}</details>"
    return rendered


def _event_attrs(kind: str) -> str:
    group = _FILTER_GROUPS.get(kind, kind)
    return f'data-kind="{_esc_attr(kind)}" data-filter="{_esc_attr(group)}"'


def _index_tool_results(events: list[Event]) -> dict[str, Event]:
    indexed: dict[str, Event] = {}
    for ev in events:
        if ev.kind != schema.TOOL_RESULT:
            continue
        tool_call_id = ev.payload.get("tool_call_id")
        if tool_call_id is not None:
            indexed[str(tool_call_id)] = ev
    return indexed


# A subagent's ``task`` call, None for the agent, and the id of a call of theirs:
# two subagents can both have a call with the same id.
_CallKey = tuple[str | None, str]


def _index_artifacts_by_tool_call(events: list[Event]) -> dict[_CallKey, ArtifactPayload]:
    indexed: dict[_CallKey, ArtifactPayload] = {}
    for ev in events:
        if ev.kind != schema.ARTIFACT:
            continue
        artifact = ArtifactPayload.from_payload(ev.payload)
        if artifact.tool_call_id is not None:
            indexed[artifact.task, artifact.tool_call_id] = artifact
    return indexed


def _index_hitl_responses(events: list[Event]) -> dict[str, dict[str, Any]]:
    """interrupt_id -> response payload, so a request can show its outcome inline."""
    indexed: dict[str, dict[str, Any]] = {}
    for ev in events:
        if ev.kind == schema.HITL_RESPONSE:
            interrupt_id = ev.payload.get("interrupt_id")
            if interrupt_id is not None:
                indexed[str(interrupt_id)] = ev.payload
    return indexed


def _inline_artifact_preview(
    artifact: ArtifactPayload | None, artifact_dirs: Sequence[Path] = ()
) -> str:
    if artifact is None or not artifact.path or not artifact.is_image:
        return ""
    meta = _artifact_meta_html(artifact)
    src = image_src(artifact.path, artifact_dirs)
    return (
        f'<div class="inline-artifact">'
        f"{meta}"
        f"<figure>"
        f'<a href="{_esc_attr(src)}">'
        f'<img src="{_esc_attr(src)}" alt="{_esc_attr(artifact.caption)}">'
        f"</a>"
        f"<figcaption>{_esc(artifact.caption)}</figcaption>"
        f"</figure>"
        f"</div>"
    )


@dataclass(frozen=True)
class _Timeline:
    """A run of events, rendered, with what the page's header says of them."""

    html: str
    counts: dict[str, int]  # cards by event kind
    session_id: str | None = None
    title: str | None = None
    works_with: str | None = None
    started: str | None = None


def _render_timeline(
    event_list: list[Event],
    artifact_dirs: Sequence[Path],
    artifacts_by_call: dict[_CallKey, ArtifactPayload],
    subagents: dict[str, list[Event]],
    task: str | None = None,
) -> _Timeline:
    """``event_list`` as cards and steps. The steps of a subagent, one per
    ``task`` call in ``subagents``, go inside that call; ``task`` is that call
    when the events are a subagent's."""
    tool_results = _index_tool_results(event_list)
    hitl_responses = _index_hitl_responses(event_list)
    answered = answered_in(event_list)
    asked = questions_over(event_list)
    consumed_results: set[str] = set()
    consumed_responses: set[str] = set()
    # Rendered items in order; consecutive steps are folded into one group below.
    parts: list[str | _Step] = []
    kind_counts: dict[str, int] = {}

    session_id: str | None = None
    session_title: str | None = None
    works_with: str | None = None
    started: str | None = None

    for ev in event_list:
        payload = ev.payload
        ts = ev.timestamp
        kind = ev.kind
        if kind in _INTERNAL_KINDS or kind == schema.SUBAGENT:
            continue
        if payload.get("interrupt_id") in asked:
            continue
        answers = answered.get(str(payload.get("id"))) if kind == schema.TOOL_CALL else None
        if answers:
            kind = schema.MESSAGE_USER
        kind_counts[kind] = kind_counts.get(kind, 0) + 1

        if kind == schema.SESSION_START:
            session_id = payload.get("session_id") or session_id
            works_with = schema.started_with(payload)
            started = ts
            continue

        if kind == schema.SESSION_END:
            parts.append(
                f'<div class="session-marker">Session ended · <time datetime="{_esc_attr(ts)}">'
                f"{_esc(ts)}</time></div>"
            )
            continue

        if kind == schema.SESSION_RESUME:
            parts.append(
                f'<div class="session-marker">Session resumed · '
                f'<time datetime="{_esc_attr(ts)}">{_esc(ts)}</time></div>'
            )
            continue

        if kind == schema.REPL_RESTART:
            parts.append(
                f'<div class="session-marker">{_esc(payload.get("name"))} started again · '
                f'<time datetime="{_esc_attr(ts)}">{_esc(ts)}</time></div>'
            )
            continue

        if kind == schema.SESSION_TITLE:
            session_title = str(payload.get("title") or "").strip() or session_title
            continue

        if kind == schema.CONTEXT_OFFLOAD:
            parts.append(
                f'<div class="session-marker">Context: {_esc(offload_line(payload))} · '
                f'<time datetime="{_esc_attr(ts)}">{_esc(ts)}</time></div>'
            )
            continue

        if kind == schema.MODEL:
            parts.append(
                f'<div class="session-marker">Model: {_esc(model_line(payload))} · '
                f'<time datetime="{_esc_attr(ts)}">{_esc(ts)}</time></div>'
            )
            continue

        if kind == schema.PLUGINS:
            # The header names what the session works with as it ends.
            works_with = schema.plugins_after(payload)
            parts.append(
                f'<div class="session-marker">Plugins: {_esc(schema.plugins_changed(payload))} · '
                f'<time datetime="{_esc_attr(ts)}">{_esc(ts)}</time></div>'
            )
            continue

        if kind == schema.TURN_NO_REPLY:
            parts.append(
                f'<div class="session-marker">{_esc(schema.NO_REPLY_NOTE)} · '
                f'<time datetime="{_esc_attr(ts)}">{_esc(ts)}</time></div>'
            )
            continue

        if kind == schema.CONTEXT_COMPACTION:
            trigger = "manual" if payload.get("manual") else "automatic"
            summarized = payload.get("summarized")
            kept = payload.get("kept")
            parts.append(
                f'<div class="session-marker">Context compacted ({trigger}): '
                f"{_esc(summarized if summarized is not None else '?')} messages summarized, "
                f"{_esc(kept if kept is not None else '?')} kept · "
                f'<time datetime="{_esc_attr(ts)}">{_esc(ts)}</time></div>'
            )
            continue

        if kind == schema.MESSAGE_USER:
            if answers:
                consumed_results.add(str(payload.get("id")))
                said = _fmt_answers(answers)
            else:
                said = _render_prose(str(payload.get("content", "")))
            parts.append(
                f'<article class="event" {_event_attrs(kind)}>'
                f"{_event_header(kind, 'User', ts, 'user')}"
                f"{said}"
                f"</article>"
            )
            continue

        if kind == schema.MESSAGE_REASONING:
            content = str(payload.get("content", ""))
            if not content.strip():
                continue
            row = _tool_event(
                label="Thought",
                peek=_first_line(content).replace("**", ""),
                detail=_render_prose(content),
                ts=ts,
                kind=kind,
                css_kind="thought",
            )
            parts.append(_Step(html=row, ts=ts))
            continue

        if kind == schema.MESSAGE_ASSISTANT:
            content = str(payload.get("content", ""))
            if not content.strip():
                continue
            parts.append(
                f'<article class="event" {_event_attrs(kind)}>'
                f"{_event_header(kind, 'Assistant', ts, 'assistant')}"
                f"{inline_images(_render_prose(content), artifact_dirs)}"
                f"</article>"
            )
            continue

        if kind == schema.TOOL_CALL:
            name = payload.get("name", "?")
            tool_call_id = payload.get("id")
            result = tool_results.get(str(tool_call_id)) if tool_call_id is not None else None
            if result is not None:
                consumed_results.add(str(tool_call_id))
            result_payload = result.payload if result is not None else None
            failed = result_payload is not None and schema.result_failed(result_payload)
            start = _epoch(ts)
            end = _epoch(result.timestamp) if result is not None else None
            seconds = end - start if start is not None and end is not None else None

            detail = _fmt_args(payload.get("args"), tool_name=name)
            content = str(result_payload.get("content", "")) if result_payload else ""
            # Its last reply is the call's result, shown as that.
            did = [
                event
                for event in subagents.get(str(tool_call_id), [])
                if event.kind != schema.MESSAGE_ASSISTANT
                or str(event.payload.get("content", "")).strip() != content.strip()
            ]
            if did:
                steps = _render_timeline(
                    did, artifact_dirs, artifacts_by_call, {}, task=str(tool_call_id)
                )
                detail += f'<h4>Steps</h4><div class="steps-body">{steps.html}</div>'
            if result_payload is not None:
                detail += f"<h4>Result</h4>{_tool_result_block(content, tool_name=name)}"
            if tool_call_id is not None and name == "plot_julia":
                preview = _inline_artifact_preview(
                    artifacts_by_call.get((task, str(tool_call_id))), artifact_dirs
                )
                if preview:
                    detail += preview
            peek = _tool_summary(payload.get("args"))
            row = _tool_event(
                label=tool_label(str(name)),
                peek=peek,
                detail=detail,
                ts=ts,
                kind=kind,
                how=_how_html(failed="failed" if failed else "", seconds=seconds),
            )
            parts.append(
                _Step(
                    html=row,
                    ts=ts,
                    tool=str(name),
                    peek=peek,
                    ran=result is not None or bool(did),
                    failed=failed,
                    start=start,
                    seconds=seconds,
                )
            )
            continue

        if kind == schema.TOOL_RESULT:
            tool_call_id = payload.get("tool_call_id")
            if tool_call_id is not None and str(tool_call_id) in consumed_results:
                continue
            name = payload.get("name", "?")
            content = str(payload.get("content", ""))
            parts.append(
                _tool_event(
                    label=f"{tool_label(str(name))} result",
                    peek=_first_line(content, 80),
                    detail=_tool_result_block(content, tool_name=name),
                    ts=ts,
                    kind=kind,
                )
            )
            continue

        if kind == schema.HITL_REQUEST:
            interrupt_id = str(payload.get("interrupt_id") or "")
            outcome = ""
            response = hitl_responses.get(interrupt_id)
            if response is not None:
                consumed_responses.add(interrupt_id)
                outcome = f'<div class="approval-outcome">{_fmt_hitl_response(response)}</div>'
            value = payload.get("value")
            # Once it is over, a question is shown with the call that asked it.
            asks = [] if response else questions_put(value)
            label = "Question" if asks and not approvals_of(value) else "Approval"
            parts.append(
                f'<article class="event approval" {_event_attrs(kind)}>'
                f"{_event_header(kind, label, ts, 'approval')}"
                f"{_fmt_hitl_request(payload) if label == 'Approval' else ''}"
                f"{''.join(_render_prose(each.question) for each in asks)}{outcome}"
                f"</article>"
            )
            continue

        if kind == schema.HITL_RESPONSE:
            # Already shown inline under its request; only a response with no
            # matching request (shouldn't happen) falls through to its own card.
            if str(payload.get("interrupt_id") or "") in consumed_responses:
                continue
            parts.append(
                f'<article class="event approval" {_event_attrs(kind)}>'
                f"{_event_header(kind, 'Approval response', ts, 'approval')}"
                f"{_fmt_hitl_response(payload)}"
                f"</article>"
            )
            continue

        if kind == schema.ARTIFACT:
            artifact = ArtifactPayload.from_payload(payload)
            meta_html = _artifact_meta_html(artifact)
            source_html = _artifact_source_html(artifact)
            if artifact.is_image:
                parts.append(
                    f'<article class="event" {_event_attrs(kind)}>'
                    f"{_event_header(kind, 'Artifact', ts, 'artifact')}"
                    f"{meta_html}"
                    f"<figure>"
                    f'<img src="{_esc_attr(image_src(artifact.path, artifact_dirs))}"'
                    f' alt="{_esc_attr(artifact.caption)}">'
                    f"<figcaption>{_esc(artifact.caption)}</figcaption>"
                    f"</figure>"
                    f"{source_html}"
                    f"</article>"
                )
            else:
                parts.append(
                    f'<article class="event" {_event_attrs(kind)}>'
                    f"{_event_header(kind, 'Artifact', ts, 'artifact')}"
                    f'<p><a href="{_esc_attr(artifact.path)}">'
                    f"{_esc(artifact.caption or artifact.path)}</a></p>"
                    f"</article>"
                )
            continue

        parts.append(
            f'<article class="event" {_event_attrs(kind)}>'
            f"{_event_header(kind, f'Event · {kind}', ts, 'unknown')}"
            f"<details>"
            f"<summary>Raw payload</summary>"
            f"<pre>{_esc(repr(payload))}</pre>"
            f"</details>"
            f"</article>"
        )

    timeline: list[str] = []
    run: list[_Step] = []
    for part in [*parts, ""]:
        if isinstance(part, _Step):
            run.append(part)
            continue
        if run:
            timeline.append(_steps_html(run))
            run = []
        if part:
            timeline.append(part)

    # A tool result folded into its call, or an approval response folded into its
    # request, shows no card of its own, so it must not inflate the tally.
    for folded, consumed in (
        (schema.TOOL_RESULT, consumed_results),
        (schema.HITL_RESPONSE, consumed_responses),
    ):
        if folded in kind_counts:
            kind_counts[folded] -= len(consumed)
    return _Timeline("".join(timeline), kind_counts, session_id, session_title, works_with, started)


def _render_body(events: Iterable[Event], artifact_dirs: Sequence[Path] = ()) -> str:
    event_list = list(events)
    shown = _render_timeline(
        event_list, artifact_dirs, _index_artifacts_by_tool_call(event_list), by_task(event_list)
    )

    # One compact meta line; the date rides on `started` and the session-end
    # marker at the foot carries the end time, so neither needs its own row.
    header_meta = ""
    if shown.title:
        header_meta += f'<p class="title-sub">{_esc(shown.title)}</p>'
    meta_bits: list[str] = []
    if shown.session_id:
        meta_bits.append(f"Session <code>{_esc(shown.session_id)}</code>")
    if shown.works_with:
        meta_bits.append(_esc(shown.works_with))
    if shown.started:
        meta_bits.append(
            f'<time datetime="{_esc_attr(shown.started)}">{_esc(shown.started)}</time>'
        )
    if meta_bits:
        header_meta += f'<p class="meta">{" · ".join(meta_bits)}</p>'

    # Filter chips carry their own count, so there's no separate badges row
    # repeating the same kinds.
    group_counts: dict[str, int] = {}
    for kind, count in shown.counts.items():
        if kind in _SESSION_MARKER_KINDS:
            continue
        label = _FILTER_LABELS.get(_FILTER_GROUPS.get(kind, kind), _FILTER_GROUPS.get(kind, kind))
        group_counts[label] = group_counts.get(label, 0) + count

    filter_groups = sorted(
        {_FILTER_GROUPS.get(k, k) for k in shown.counts if k not in _SESSION_MARKER_KINDS}
    )
    filter_controls = "".join(
        f'<label><input type="checkbox" class="kind-filter" '
        f'data-filter="{_esc_attr(group)}" checked> '
        f'{_esc(label)} <span class="count">{group_counts.get(label, 0)}</span></label>'
        for group in filter_groups
        for label in (_FILTER_LABELS.get(group, group),)
    )

    return (
        f"<header>"
        f"<h1>Makker transcript</h1>"
        f"{header_meta}"
        f"</header>"
        f'<div class="controls">'
        f"<fieldset><legend>Filter</legend>{filter_controls}</fieldset>"
        f'<button type="button" id="collapse-all">Collapse all</button>'
        f'<button type="button" id="expand-all">Expand all</button>'
        f"</div>"
        f'<div class="timeline">{shown.html}</div>'
        f'<p class="share-note">To share this transcript, distribute the session folder '
        f"(<code>transcript.html</code> plus any <code>artifacts/</code>) or run "
        f"<code>makker transcript --bundle</code> to create a zip.</p>"
    )


def render_html(events: Iterable[Event], *, artifact_dirs: Sequence[Path] = ()) -> str:
    """Render trace events as a complete, self-contained HTML document.

    When ``artifact_dirs`` are given, image artifacts are inlined as base64 data
    URIs so the transcript shows its plots wherever it is opened; otherwise they
    keep their recorded relative path (which resolves beside the file, e.g. in a
    ``--bundle`` zip).
    """
    body = _render_body(events, artifact_dirs)
    return (
        "<!doctype html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        f'<meta http-equiv="Content-Security-Policy" content="{_CSP}">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "<title>Makker transcript</title>\n"
        f"<style>{_STYLES}\n{pygments_css()}</style>\n"
        "</head>\n"
        "<body>\n"
        f'<div class="wrap">{body}</div>\n'
        f"<script>{_SCRIPT}</script>\n"
        "</body>\n"
        "</html>\n"
    )
