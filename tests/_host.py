"""A session host on the real agent, whose model says what a test wrote for it."""

from __future__ import annotations

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver

from makker.agent.approval import ApprovalPolicy
from makker.agent.builder import build_agent
from makker.lab.fakes import make_scripted_model
from makker.session import Session
from makker.session_host import SessionHost


def scripted_host(
    session: Session,
    *replies: AIMessage,
    mode: str = "auto",
    attended: bool = True,
    saver: BaseCheckpointSaver | None = None,
    model: str | None = None,
    says: BaseChatModel | None = None,
) -> SessionHost:
    """A host for ``session`` as a front end starts one. ``model`` is the name its model
    goes by, and ``says`` one to answer in place of ``replies``."""
    policy = ApprovalPolicy(
        mode,
        workspace=session.workspace,
        store=session.state_dir / "approval-gate.json",
        attended=attended,
    )
    agent, backend = build_agent(
        session,
        model=says or make_scripted_model(replies),
        checkpointer=saver or InMemorySaver(),
        approval_mode=policy,
    )
    return SessionHost(
        session=session,
        agent=agent,
        backend=backend,
        model=model,
        approval_mode=policy,
        surface="web",
    )
