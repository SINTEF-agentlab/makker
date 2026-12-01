"""Eval samples end to end on scripted models.

No key and no cost, but the real session and Julia kernel that ``makker eval``
runs. A target Makker has a provider for runs on the model a session builds,
here a scripted one in its place. Any other endpoint goes through Inspect's
agent bridge, here to Inspect's mock model, which records every request it gets,
so a request a real endpoint would refuse shows up.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import struct
import zlib
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("inspect_ai")

from inspect_ai import Task
from inspect_ai import eval as inspect_eval
from inspect_ai._util.constants import NO_CONTENT
from inspect_ai.dataset import Sample
from inspect_ai.model import ChatMessage, ModelOutput, get_model
from langchain_core.messages import AIMessage

from makker.eval.solver import STORE_TRACE_DB, TARGET_TEXT_ONLY_ENV, makker_solver

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("julia") is None, reason="requires `julia` on PATH"),
]


def _scripted(*outputs: ModelOutput) -> tuple[Any, list[list[ChatMessage]]]:
    """A mock model that answers with ``outputs`` in turn, and the requests it got."""
    requests: list[list[ChatMessage]] = []
    replies = iter(outputs)

    def generate(messages: list[ChatMessage], *_: Any) -> ModelOutput:
        requests.append(list(messages))
        return next(replies, ModelOutput.from_content("mockllm/model", "done"))

    model = get_model("mockllm/model", memoize=False, custom_outputs=generate)
    return model, requests


def _call(tool: str, **arguments: Any) -> ModelOutput:
    """A turn that only calls ``tool``, with no text, as models mostly send them."""
    return ModelOutput.for_tool_call("mockllm/model", tool, arguments, content="")


def _run(task: Task, model: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    [log] = inspect_eval(task, model=model, log_dir=str(tmp_path / "logs"), display="none")
    assert log.status == "success", log.error
    return log


def test_the_canary_passes_on_a_scripted_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.eval.tasks.canary import canary

    model, requests = _scripted(
        _call("read_file", file_path="data.jl"),
        _call("run_julia", code="sum([7, 14, 21, 28, 35])"),
        ModelOutput.from_content("mockllm/model", "105"),
    )
    log = _run(canary(), model, tmp_path, monkeypatch)

    scores = log.samples[0].scores
    assert all(score.value == "C" for score in scores.values()), scores
    # One system message, and first: chat templates that allow no other (Qwen's)
    # refuse the request otherwise.
    assert len(requests) >= 3
    for messages in requests:
        assert [m.role for m in messages].count("system") == 1
        assert messages[0].role == "system"
    # The bridge's stand-in for the text of a turn that only called tools is not
    # replayed: models copy it as their final answer.
    replayed = [m.text for m in requests[-1] if m.role == "assistant"]
    assert len(replayed) == 2
    assert NO_CONTENT not in "".join(replayed)


def _png() -> bytes:
    """A one-pixel PNG."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    pixel = zlib.compress(b"\x00\xff\x00\x00")
    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixel) + chunk(b"IEND", b"")
    )


@pytest.mark.parametrize("text_only", [False, True], ids=["images", "text-only"])
def test_a_text_only_target_is_sent_no_images(
    text_only: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if text_only:
        monkeypatch.setenv(TARGET_TEXT_ONLY_ENV, "1")
    model, requests = _scripted(
        _call("run_julia", code=f'write("plot.png", UInt8{list(_png())})'),
        _call("read_file", file_path="plot.png"),
        ModelOutput.from_content("mockllm/model", "seen"),
    )
    task = Task(dataset=[Sample(input="Look at plot.png.")], solver=makker_solver())
    _run(task, model, tmp_path, monkeypatch)

    images = [
        part
        for messages in requests
        for message in messages
        if isinstance(message.content, list)
        for part in message.content
        if part.type == "image"
    ]
    # Without the setting the image reaches the model, which shows the check sees it.
    assert bool(images) is not text_only


# A model id Makker has a provider for, which the sessions below build.
_TARGET = "anthropic:claude-eval-test"
_USAGE = {"input_tokens": 1_000, "output_tokens": 10, "total_tokens": 1_010}


def _built(monkeypatch: pytest.MonkeyPatch, *replies: AIMessage) -> None:
    """Make the eval's target one Makker builds, and have the build answer ``replies``."""
    from makker.agent import builder
    from makker.eval import solver
    from makker.lab.fakes import make_scripted_model

    resolve = builder._resolve_model_for_agent
    monkeypatch.setattr(solver, "makker_model", lambda _name: _TARGET)
    monkeypatch.setattr(
        builder,
        "_resolve_model_for_agent",
        lambda model: make_scripted_model(list(replies)) if model == _TARGET else resolve(model),
    )


def _reply(text: str = "", *, tool: str | None = None, **arguments: Any) -> AIMessage:
    """A reply with content blocks as providers send them: reasoning, text, calls."""
    calls = [{"id": f"call_{tool}", "name": tool, "args": arguments}] if tool else []
    content: list[Any] = [{"type": "reasoning", "reasoning": "Thinking it over."}]
    content += [{"type": "text", "text": text}] if text else []
    content += [{"type": "tool_call", **call} for call in calls]
    return AIMessage(content=content, tool_calls=calls, usage_metadata=dict(_USAGE))


def _window(log: Any) -> int:
    """The context window the sample's session ran with, from its trace."""
    with sqlite3.connect(log.samples[0].store[STORE_TRACE_DB]) as db:
        [(payload,)] = db.execute("select payload_json from events where kind = 'model'")
    return json.loads(payload)["window"]


def test_the_canary_runs_on_the_model_a_session_builds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.eval.tasks.canary import canary
    from makker.model_settings import ModelSettings, save_settings
    from makker.paths import user_config_path

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    # The user's own choice for the model, which an eval must neither use nor change.
    save_settings(_TARGET, ModelSettings(context=20_000))
    saved = user_config_path().read_text(encoding="utf-8")
    _built(
        monkeypatch,
        _reply(tool="read_file", file_path="data.jl"),
        _reply(tool="run_julia", code="sum([7, 14, 21, 28, 35])"),
        _reply("105"),
    )
    log = _run(canary(), get_model("mockllm/model"), tmp_path, monkeypatch)

    sample = log.samples[0]
    assert all(score.value == "C" for score in sample.scores.values()), sample.scores
    # Each call the session made is charged to the sample, and its conversation logged.
    assert sample.model_usage["mockllm/model"].total_tokens == 3 * _USAGE["total_tokens"]
    assert [m.role for m in sample.messages].count("tool") == 2
    assert sample.messages[-1].text == "105"
    assert _window(log) == 200_000
    assert user_config_path().read_text(encoding="utf-8") == saved


def test_a_sample_runs_at_the_context_size_it_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _built(monkeypatch, _reply("hi"))
    sample = Sample(input="Say hi.", metadata={"context_window": 50_000})
    log = _run(
        Task(dataset=[sample], solver=makker_solver()), "mockllm/model", tmp_path, monkeypatch
    )
    assert _window(log) == 50_000


def test_the_token_limit_stops_a_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _built(
        monkeypatch,
        _reply(tool="run_julia", code="1 + 1"),
        _reply(tool="run_julia", code="2 + 2"),
        _reply("done"),
    )
    task = Task(dataset=[Sample(input="Add.")], solver=makker_solver(), token_limit=1_500)
    log = _run(task, "mockllm/model", tmp_path, monkeypatch)

    sample = log.samples[0]
    assert sample.limit is not None and sample.limit.type == "token"
    assert sample.model_usage["mockllm/model"].total_tokens == 2 * _USAGE["total_tokens"]
