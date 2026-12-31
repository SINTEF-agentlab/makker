"""Tests for message content helpers."""

from __future__ import annotations

import pytest

from makker.trace.messages import content_to_str, json_in, reasoning_to_str


def test_content_to_str_plain_string() -> None:
    assert content_to_str("hello") == "hello"


def test_content_to_str_list_of_text_parts() -> None:
    content = [{"type": "text", "text": "line one"}, {"type": "text", "text": "line two"}]
    assert content_to_str(content) == "line one\nline two"


def test_content_to_str_mixed_list_keeps_text_only() -> None:
    content = [
        {"type": "text", "text": "answer"},
        {"type": "reasoning", "reasoning": "thinking"},
    ]
    assert content_to_str(content) == "answer"


def test_reasoning_to_str_extracts_reasoning_blocks() -> None:
    content = [
        {"type": "reasoning", "reasoning": "step one"},
        {"type": "text", "text": "answer"},
        {"type": "reasoning", "text": "step two"},
    ]
    assert reasoning_to_str(content) == "step one\nstep two"


def test_reasoning_to_str_non_list_returns_empty() -> None:
    assert reasoning_to_str("plain") == ""


@pytest.mark.parametrize(
    ("reply", "held"),
    [
        ('Sure. {"a": 1} Done.', {"a": 1}),
        ('The {parts} are:\n```json\n{"a": 1}\n```\nand so on {…}', {"a": 1}),
        (
            r'{"a": "\(R_0\) is 3.6", "b": "\underline{x}"}',
            {"a": r"\(R_0\) is 3.6", "b": r"\underline{x}"},
        ),
        (r'{"a": "\\(R_0\\)", "b": "5 \u00b0C\n"}', {"a": r"\(R_0\)", "b": "5 °C\n"}),
    ],
)
def test_json_in_reads_the_object_a_model_wrote(reply: str, held: dict) -> None:
    assert json_in(reply) == held


@pytest.mark.parametrize("reply", ["No.", "[1]", '{"a": '])
def test_json_in_refuses_what_is_no_object(reply: str) -> None:
    with pytest.raises(ValueError):
        json_in(reply)
