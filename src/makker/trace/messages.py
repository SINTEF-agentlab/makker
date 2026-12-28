"""Helpers for working with LangChain message content.

LangChain messages may carry their content as a plain string or as a list
of structured parts. ``content_to_str`` projects the prose; ``reasoning_to_str``
projects just the reasoning blocks. ``json_in`` reads the object a model was asked for.
"""

from __future__ import annotations

import json
import re
from typing import Any


def content_to_str(content: Any) -> str:
    """Flatten message content to plain prose; non-text parts are dropped."""

    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return str(content)

    parts: list[str] = []
    for part in content:
        if isinstance(part, str):
            parts.append(part)
            continue
        if isinstance(part, dict) and part.get("type") == "text":
            text = part.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "\n".join(parts)


def reasoning_to_str(content: Any) -> str:
    """Flatten reasoning blocks to plain text, separate from assistant prose."""

    if not isinstance(content, list):
        return ""

    parts: list[str] = []
    for part in content:
        if not isinstance(part, dict) or part.get("type") != "reasoning":
            continue
        reasoning = part.get("reasoning") or part.get("text")
        if isinstance(reasoning, str):
            parts.append(reasoning)
    return "\n".join(parts)


def json_in(reply: str) -> dict[str, Any]:
    """The JSON object in a model's ``reply``, whatever it wrote around it. A backslash
    that begins no escape, as in LaTeX's ``\\(``, stands for itself. Raises ``ValueError``
    where there is none."""

    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", reply, re.DOTALL)
    found = fenced or re.search(r"(\{.*\})", reply, re.DOTALL)
    text = found[1] if found else reply
    whole = re.sub(r'(\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))|\\', lambda m: m.group(1) or r"\\", text)
    value = json.loads(whole, strict=False)
    if not isinstance(value, dict):
        raise ValueError(f"{value!r} is not an object")
    return value
