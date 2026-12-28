"""Human-in-the-loop approval for the workspace file and shell tools, web pages, and MCP tools.

The agent's own questions to the user (``agent/ask.py``) stop the turn by the same way, and
are answered beside the approvals that came with them.

Every gated tool sits in the graph's ``interrupt_on`` map with a ``when`` check
that asks the session's :class:`ApprovalPolicy` whether this one call needs a
person. The policy is live, so a change of mode or of "always allow" applies to
the next tool call, mid-turn included, with no rebuild; and an approval card
only ever holds the calls the policy could not allow.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import re
from collections.abc import Iterable
from copy import deepcopy
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from makker.agent.ask import ASK_USER, Question, questions_of
from makker.mcp_servers import safe_server_name, server_of, split_tool_name
from makker.paths import resolve_in_workspace, site_of, write_json
from makker.preview import task_title
from makker.trace.messages import content_to_str
from makker.trace.subagents import current_task

if TYPE_CHECKING:
    from langchain.agents.middleware import InterruptOnConfig

# Tools that require human approval. Action name → human-readable description
# shown in the approval card. All entries use approve/reject only.
_APPROVAL_TOOLS: dict[str, str] = {
    "execute": "Run a shell command in the workspace.",
    "start_job": "Start a shell command as a background job.",
    "write_file": "Write a file.",
    "edit_file": "Edit a file.",
    "delete": "Delete a file or directory (directories go recursively).",
    "add_plugin": "Add a plugin to this session and to the project.",
    "use_page": "Use a web page.",
}

# The only calls "accept edits" and "always allow" wave through, and only when
# the file is inside the workspace. A recursive delete and a shell command always
# get their own prompt outside auto mode.
_EDIT_TOOLS = frozenset({"write_file", "edit_file"})

_THIS_COMPUTER = re.compile(r"(localhost|127\.0\.0\.1|\[::1\])(:\d+)?")

# What a session can "always allow": file edits in the workspace, the tools of one
# MCP server (``mcp:<server>``), and the pages of one site (``site:<host>``). A server
# and a site are someone else's, so using one asks outside auto mode, and it is the
# unit a person trusts.
ALLOWLIST_FILE_EDITS = "file_edits"
ALLOWLIST_MCP_PREFIX = "mcp:"
ALLOWLIST_SITE_PREFIX = "site:"


def always_allow_label(categories: Iterable[str]) -> str:
    """What an "always allow" choice covers, in words: "file edits in this workspace"."""
    parts = []
    for category in sorted(categories):
        if category == ALLOWLIST_FILE_EDITS:
            parts.append("file edits in this workspace")
        elif category.startswith((ALLOWLIST_MCP_PREFIX, ALLOWLIST_SITE_PREFIX)):
            parts.append(category.partition(":")[2])
        else:
            parts.append(category.replace("_", " "))
    return ", ".join(parts)


class ApprovalMode(StrEnum):
    """How side-effecting Deep Agents tools are gated before execution."""

    ASK = "ask"
    """Prompt before every gated tool (default)."""

    WORKSPACE = "workspace"
    """Auto-allow write_file and edit_file inside the workspace; prompt for the rest."""

    AUTO = "auto"
    """Auto-allow all gated tools (non-interactive trust mode)."""

    def display_label(self) -> str:
        return {
            ApprovalMode.ASK: "default",
            ApprovalMode.WORKSPACE: "accept edits",
            ApprovalMode.AUTO: "auto",
        }[self]

    def cycle_next(self) -> ApprovalMode:
        order = (ApprovalMode.ASK, ApprovalMode.WORKSPACE, ApprovalMode.AUTO)
        index = order.index(self)
        return order[(index + 1) % len(order)]


def parse_approval_mode(value: str | None) -> ApprovalMode:
    if not value:
        return ApprovalMode.ASK
    normalized = value.strip().lower()
    for mode in ApprovalMode:
        if mode == normalized:
            return mode
    raise ValueError(
        f"unknown approval mode {value!r}; expected one of: "
        + ", ".join(m.value for m in ApprovalMode)
    )


def _actions(value: Any) -> list[dict[str, Any]]:
    """The ``action_requests`` of an interrupt payload (empty when malformed)."""

    actions = value.get("action_requests") if isinstance(value, dict) else None
    if not isinstance(actions, list):
        return []
    return [action for action in actions if isinstance(action, dict)]


def approvals_of(value: Any) -> list[dict[str, Any]]:
    """The actions of an interrupt that wait for an approval, so not the questions."""
    return [action for action in _actions(value) if action.get("name") != ASK_USER]


def questions_put(value: Any) -> list[Question]:
    """The questions of an interrupt, in the order they were asked."""
    return [
        question
        for action in _actions(value)
        if action.get("name") == ASK_USER
        for question in questions_of(action.get("args"))
    ]


def pending_questions(interrupts: Iterable[SupportsInterrupt]) -> list[Question]:
    """The questions among pending interrupts."""
    return [question for interrupt in interrupts for question in questions_put(interrupt.value)]


def _site(args: Any) -> str | None:
    """The site a ``use_page`` call is for; none for a page of the user's own, a file or
    what a program on this computer serves, which the agent's code reaches anyway."""
    site = site_of(args.get("page")) if isinstance(args, dict) else None
    return None if site and _THIS_COMPUTER.fullmatch(site) else site


def _call_key(call: dict[str, Any]) -> str:
    """What tells one tool call from every other of the turn. Its id alone does not:
    some models number their calls, so two subagents can both make a ``write_file:0``."""
    parts = [current_task(), call.get("id"), call.get("name"), call.get("args")]
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


class ApprovalPolicy:
    """Decides, for each gated tool call, whether a person must approve it.

    One per session, held by the session host and read by the agent graph, so
    front ends change the mode and "always allow" here and nowhere else.
    """

    def __init__(
        self,
        mode: ApprovalMode | str | None = None,
        *,
        workspace: Path | None = None,
        store: Path | None = None,
        allowed_servers: Iterable[str] = (),
        attended: bool = False,
    ) -> None:
        self.mode = mode if isinstance(mode, ApprovalMode) else parse_approval_mode(mode)
        self.attended = attended  # whether there is a person to put a question to
        self._workspace = workspace
        self._allow_edits = False
        # MCP servers whose tools run unasked: the user's lasting choices, and
        # those allowed for this session. By the name in their tool names.
        self._allowed_servers = {safe_server_name(s) for s in allowed_servers}
        self._allowed_sites: set[str] = set()  # for this session
        # The gate's answers for the turn in progress. Kept in ``store`` (a file
        # beside the session's checkpoints) so that a card left pending when
        # Makker stops is answered, after a restart, as the card that was shown.
        self._store = store
        self._frozen: dict[str, bool] = self._stored()

    @property
    def allowlist(self) -> frozenset[str]:
        """The categories this session always allows."""
        return frozenset(
            ({ALLOWLIST_FILE_EDITS} if self._allow_edits else set())
            | {ALLOWLIST_MCP_PREFIX + s for s in self._allowed_servers}
            | {ALLOWLIST_SITE_PREFIX + s for s in self._allowed_sites}
        )

    def allow(self, category: str) -> None:
        """Always allow ``category`` for the rest of the session."""
        if category == ALLOWLIST_FILE_EDITS:
            self._allow_edits = True
        elif category.startswith(ALLOWLIST_MCP_PREFIX):
            self._allowed_servers.add(safe_server_name(category[len(ALLOWLIST_MCP_PREFIX) :]))
        elif category.startswith(ALLOWLIST_SITE_PREFIX):
            self._allowed_sites.add(category[len(ALLOWLIST_SITE_PREFIX) :])

    def disallow(self, category: str) -> None:
        """Ask again for an MCP server this session allowed."""
        if category.startswith(ALLOWLIST_MCP_PREFIX):
            self._allowed_servers.discard(safe_server_name(category[len(ALLOWLIST_MCP_PREFIX) :]))

    def reset_servers(self, *, keep: Iterable[str], lasting: Iterable[str]) -> None:
        """After the servers started again: keep the allows of the servers in ``keep``
        (the same programs as before), and add the user's ``lasting`` ones."""
        kept = {safe_server_name(s) for s in keep}
        self._allowed_servers = {s for s in self._allowed_servers if s in kept} | {
            safe_server_name(s) for s in lasting
        }

    def needs_approval(self, name: str, args: Any) -> bool:
        """Whether a call to tool ``name`` with ``args`` must wait for a person."""
        if name == ASK_USER:
            return self.attended and bool(questions_of(args))
        server = server_of(name)
        if server is not None:
            return self.mode is not ApprovalMode.AUTO and server not in self._allowed_servers
        if name not in _APPROVAL_TOOLS or self.mode is ApprovalMode.AUTO:
            return False
        if name in _EDIT_TOOLS and (self.mode is ApprovalMode.WORKSPACE or self._allow_edits):
            return not self._in_workspace(args)
        if name == "use_page":
            site = _site(args)
            return site is not None and site not in self._allowed_sites
        return True

    def _in_workspace(self, args: Any) -> bool:
        path = args.get("file_path") if isinstance(args, dict) else None
        return isinstance(path, str) and (
            resolve_in_workspace(path, workspace=self._workspace) is not None
        )

    def gate(self, request: Any) -> bool:
        """The ``when`` check on every gated tool: interrupt for this call?

        The answer is frozen per tool call (``_call_key``). Resuming a paused turn runs the check
        again for the same model message, and the calls it picks must match the
        decisions sent, or deepagents raises; worse, a call it now lets through
        would run whatever the decision was. The resume may come after a restart,
        under another mode, so the answers are stored with the session.
        """
        call = request.tool_call
        if not call.get("id"):
            return self.needs_approval(call["name"], call.get("args"))
        key = _call_key(call)
        if key not in self._frozen:
            self._frozen[key] = self.needs_approval(call["name"], call.get("args"))
            self._store_frozen()
        return self._frozen[key]

    def settled(self) -> None:
        """Forget the frozen answers once a turn ends with nothing pending."""
        if self._frozen:
            self._frozen.clear()
            self._store_frozen()

    def _stored(self) -> dict[str, bool]:
        """The answers a session stopped mid-turn left behind (none when unreadable)."""
        if self._store is None:
            return {}
        try:
            saved = json.loads(self._store.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(saved, dict):
            return {}
        return {key: asks for key, asks in saved.items() if isinstance(asks, bool)}

    def _store_frozen(self) -> None:
        """Write the answers through, whole or not at all (best-effort)."""
        if self._store is None:
            return
        with contextlib.suppress(OSError):
            if not self._frozen:
                self._store.unlink(missing_ok=True)
                return
            write_json(self._store, self._frozen)

    def approves(self, interrupts: Iterable[SupportsInterrupt], *, answered: bool = False) -> bool:
        """Whether every action of these pending interrupts is now allowed.

        True after a change such as switching to auto, so the front end can
        resume a card that no longer needs anyone. ``answered`` when the user has
        answered the questions among them.
        """
        waiting = approvals_of if answered else _actions
        actions = [action for interrupt in interrupts for action in waiting(interrupt.value)]
        return (answered or bool(actions)) and not any(
            self.needs_approval(str(action.get("name") or ""), action.get("args"))
            for action in actions
        )

    def always_allow_offer(self, value: Any) -> frozenset[str]:
        """What a card may offer to "always allow": file edits, one MCP server or one site.

        File edits only when every action is an edit inside the workspace, so the
        choice never covers a delete, a shell command, or a file elsewhere; a
        server or a site only when every action is a call to that one.
        """
        actions = approvals_of(value)
        servers = {server_of(str(action.get("name") or "")) for action in actions}
        if actions and len(servers) == 1 and None not in servers:
            return frozenset({ALLOWLIST_MCP_PREFIX + str(servers.pop())})
        sites = {_site(action.get("args")) for action in actions}
        if {action.get("name") for action in actions} == {"use_page"} and len(sites) == 1:
            return frozenset({f"{ALLOWLIST_SITE_PREFIX}{sites.pop()}"})
        if actions and all(
            action.get("name") in _EDIT_TOOLS and self._in_workspace(action.get("args"))
            for action in actions
        ):
            return frozenset({ALLOWLIST_FILE_EDITS})
        return frozenset()


def _describe(what: str, call: Any, state: Any, runtime: Any) -> str:
    """What a card says of a call: what the tool does, and which subagent asks."""
    if current_task() is None:
        return what
    task = task_title(content_to_str(state["messages"][0].content))
    return f'{what} Asked by the subagent "{task}".' if task else f"{what} Asked by a subagent."


def interrupt_on_config(
    policy: ApprovalPolicy | None = None, *, tools: Iterable[str] = ()
) -> dict[str, InterruptOnConfig]:
    """``interrupt_on`` map keyed by tool name (used by `create_deep_agent`).

    The file and shell tools, and every MCP tool among ``tools``. With a
    ``policy``, each tool interrupts only for the calls the policy says need a
    person; without one, every call interrupts.
    """

    gated = dict(_APPROVAL_TOOLS)
    for name in tools:
        if parts := split_tool_name(name):
            gated[name] = f"Call {parts[1]} on the {parts[0]} MCP server."
    config: dict[str, InterruptOnConfig] = {}
    for name, description in gated.items():
        config[name] = {
            "allowed_decisions": ["approve", "reject"],
            "description": functools.partial(_describe, description),
        }
        if policy is not None:
            config[name]["when"] = policy.gate
    if policy is not None:
        # Nothing to decline: the answers are what the call returns.
        config[ASK_USER] = {"allowed_decisions": ["approve"], "when": policy.gate}
    return config


# ---------------------------------------------------------------------------
# Interrupt decisions and resume payloads.
#
# Shared across interfaces (TUI, server) so every front end resolves an
# approval interrupt the same way. An interrupt payload follows deepagents'
# contract: a dict with an ``action_requests`` list and a parallel
# ``review_configs`` list of allowed-decision policies.

# The decisions a front end can resolve an interrupt with.
SUPPORTED_APPROVAL_DECISIONS = frozenset({"approve", "reject", "respond"})


class SupportsInterrupt(Protocol):
    """A pending interrupt: an id and its raw payload value."""

    interrupt_id: str
    value: Any


def review_config_map(review_configs: Any) -> dict[str, frozenset[str]]:
    """Map each action name to its allowed decisions from a ``review_configs`` list."""

    config_map: dict[str, frozenset[str]] = {}
    if not isinstance(review_configs, list):
        return config_map
    for review in review_configs:
        if not isinstance(review, dict):
            continue
        action_name = review.get("action_name")
        allowed = review.get("allowed_decisions")
        if isinstance(action_name, str) and isinstance(allowed, list):
            config_map[action_name] = frozenset(str(item) for item in allowed)
    return config_map


def allowed_decisions_for_interrupt(value: Any) -> frozenset[str]:
    """Return the intersection of decisions allowed across an interrupt's actions.

    An interrupt may bundle multiple ``action_requests``; each can declare its
    own ``allowed_decisions`` in a sibling ``review_configs`` block. A front end
    can only resume an interrupt with a decision every action accepts, so we
    intersect; a question is answered by itself. Empty / malformed payloads fall
    back to all supported decisions, matching deepagents' default.
    """

    if not isinstance(value, dict):
        return SUPPORTED_APPROVAL_DECISIONS

    config_map = review_config_map(value.get("review_configs"))
    shared: frozenset[str] | None = None
    for action in approvals_of(value):
        action_name = str(action.get("name") or "")
        allowed = config_map.get(action_name, SUPPORTED_APPROVAL_DECISIONS)
        shared = allowed if shared is None else shared & allowed
    return shared if shared is not None else SUPPORTED_APPROVAL_DECISIONS


def pending_allowed_decisions(interrupts: Iterable[SupportsInterrupt]) -> frozenset[str]:
    """Decisions every pending interrupt accepts, scoped to the supported set."""

    shared: frozenset[str] | None = None
    for interrupt in interrupts:
        allowed = allowed_decisions_for_interrupt(interrupt.value)
        shared = allowed if shared is None else shared & allowed
    if shared is None:
        return frozenset()
    return shared & SUPPORTED_APPROVAL_DECISIONS


def build_resume_payload(
    interrupts: Iterable[SupportsInterrupt],
    decision: dict[str, str],
) -> dict[str, dict[str, list[dict[str, str]]]]:
    """Apply one decision to every action of every pending interrupt, for ``resume``.
    A question goes through whatever it is, for ``ask_user`` to return the answers.

    The result is the ``Command(resume=...)`` payload deepagents expects: keyed
    by interrupt id, each carrying one decision per ``action_request``.
    """

    payload: dict[str, dict[str, list[dict[str, str]]]] = {}
    for interrupt in interrupts:
        value = interrupt.value if isinstance(interrupt.value, dict) else {}
        action_requests = value.get("action_requests")
        actions = action_requests if isinstance(action_requests, list) else [None]
        payload[interrupt.interrupt_id] = {
            "decisions": [
                {"type": "approve"}
                if isinstance(action, dict) and action.get("name") == ASK_USER
                else deepcopy(decision)
                for action in actions
            ]
        }
    return payload
