"""A local server that answers as each model provider's API streams a reply.

Tests run the provider's own package against it, so that what they see is what the
package makes of the real wire format. The first reply thinks, says something and
calls ``add`` twice at once; every later one thinks and answers.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from uuid import uuid4

from langchain_core.language_models import BaseChatModel

THOUGHT = "There are two sums to make. " * 40  # long, as thoughts are
SAID, ANSWER = "Adding.", "Both added."
SIGNATURE = "U0lHTkVE"  # what a provider signs a thought with, base64 as Gemini's is
CALLS = [{"x": 1}, {"x": 2}]
Events = list[dict[str, Any]]


def _parts(text: str) -> tuple[str, str]:
    """``text`` in the two chunks it is streamed as."""
    return text[:3], text[3:]


def _arguments(args: dict[str, Any]) -> str:
    """The text a call's arguments are streamed as, for the APIs that send text."""
    return json.dumps(args)


def _sse(events: Events) -> str:
    def named(event: dict[str, Any]) -> str:
        return f"event: {event['type']}\n" if "type" in event else ""

    return "".join(f"{named(event)}data: {json.dumps(event)}\n\n" for event in events)


def _anthropic(first: bool) -> str:
    message = {
        "id": f"msg_{uuid4()}",
        "type": "message",
        "role": "assistant",
        "model": "claude-haiku-5-5",
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
        "usage": {"input_tokens": 100, "output_tokens": 1},
    }
    events: Events = [{"type": "message_start", "message": message}]

    def block(start: dict[str, Any], *deltas: dict[str, Any]) -> None:
        at = {"index": sum(e["type"] == "content_block_start" for e in events)}
        events.append({"type": "content_block_start", **at, "content_block": start})
        events.extend({"type": "content_block_delta", **at, "delta": d} for d in deltas)
        events.append({"type": "content_block_stop", **at})

    block(
        {"type": "thinking", "thinking": "", "signature": ""},
        *({"type": "thinking_delta", "thinking": text} for text in _parts(THOUGHT)),
        {"type": "signature_delta", "signature": SIGNATURE},
    )
    block(
        {"type": "text", "text": ""},
        *({"type": "text_delta", "text": t} for t in _parts(SAID if first else ANSWER)),
    )
    for i, args in enumerate(CALLS if first else ()):
        block(
            {"type": "tool_use", "id": f"toolu_{i}", "name": "add", "input": {}},
            *({"type": "input_json_delta", "partial_json": p} for p in _parts(_arguments(args))),
        )
    stop = {"stop_reason": "tool_use" if first else "end_turn", "stop_sequence": None}
    events.append({"type": "message_delta", "delta": stop, "usage": {"output_tokens": 25}})
    return _sse([*events, {"type": "message_stop"}])


def _openai(first: bool) -> str:
    """The Responses API."""
    response = {
        "id": f"resp_{uuid4()}",
        "object": "response",
        "created_at": 1,
        "model": "gpt-6-luna",
        "status": "in_progress",
        "output": [],
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
    }
    events: Events = [{"type": "response.created", "response": response}]
    items: Events = []

    def item(start: dict[str, Any], done: dict[str, Any], *deltas: dict[str, Any]) -> None:
        at = {"output_index": len(items)}
        events.append({"type": "response.output_item.added", **at, "item": {**done, **start}})
        events.extend({"item_id": done["id"], **at, **delta} for delta in deltas)
        items.append(done)
        events.append({"type": "response.output_item.done", **at, "item": done})

    summary = {"type": "summary_text", "text": THOUGHT}
    kind = "response.reasoning_summary"
    item(
        {"summary": []},
        {"type": "reasoning", "id": "rs_1", "summary": [summary], "encrypted_content": SIGNATURE},
        {"type": f"{kind}_part.added", "summary_index": 0, "part": {**summary, "text": ""}},
        *(
            {"type": f"{kind}_text.delta", "summary_index": 0, "delta": text}
            for text in _parts(THOUGHT)
        ),
    )
    said = {"type": "output_text", "text": SAID if first else ANSWER, "annotations": []}
    item(
        {"content": [], "status": "in_progress"},
        {
            "type": "message",
            "id": "msg_1",
            "role": "assistant",
            "status": "completed",
            "content": [said],
        },
        {"type": "response.content_part.added", "content_index": 0, "part": {**said, "text": ""}},
        *(
            {"type": "response.output_text.delta", "content_index": 0, "delta": t, "logprobs": []}
            for t in _parts(said["text"])
        ),
    )
    for i, args in enumerate(CALLS if first else ()):
        call = {"type": "function_call", "id": f"fc_{i}", "call_id": f"call_{i}", "name": "add"}
        item(
            {"arguments": "", "status": "in_progress"},
            {**call, "arguments": _arguments(args), "status": "completed"},
            *(
                {"type": "response.function_call_arguments.delta", "delta": part}
                for part in _parts(_arguments(args))
            ),
        )
    usage = {
        "input_tokens": 100,
        "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
        "output_tokens": 25,
        "output_tokens_details": {"reasoning_tokens": 7},
        "total_tokens": 125,
    }
    done = {**response, "status": "completed", "output": items, "usage": usage}
    events.append({"type": "response.completed", "response": done})
    return _sse([{**event, "sequence_number": i} for i, event in enumerate(events)])


def _chat_completions(first: bool, *, details: bool) -> str:
    reply = f"gen-{uuid4()}"

    def chunk(delta: dict[str, Any], finish: str | None = None) -> dict[str, Any]:
        choice = {"index": 0, "delta": delta, "finish_reason": finish}
        kind = "chat.completion.chunk"
        return {"id": reply, "object": kind, "created": 1, "model": "m", "choices": [choice]}

    def thought(text: str) -> dict[str, Any]:
        if not details:
            return {"reasoning_content": text}
        detail = {"type": "reasoning.text", "text": text, "format": "unknown", "index": 0}
        return {"reasoning": text, "reasoning_details": [detail]}

    events = [chunk({"role": "assistant", "content": "", **thought(t)}) for t in _parts(THOUGHT)]
    events += [chunk({"content": text}) for text in _parts(SAID if first else ANSWER)]
    for i, args in enumerate(CALLS if first else ()):
        named = {"index": i, "id": f"call_{i}", "type": "function"}
        named["function"] = {"name": "add", "arguments": ""}
        events.append(chunk({"tool_calls": [named]}))
        events += [
            chunk({"tool_calls": [{"index": i, "function": {"arguments": part}}]})
            for part in _parts(_arguments(args))
        ]
    events.append(chunk({"content": ""}, "tool_calls" if first else "stop"))
    usage = {"prompt_tokens": 100, "completion_tokens": 25, "total_tokens": 125}
    events.append({**chunk({}), "choices": [], "usage": usage})
    return _sse(events) + "data: [DONE]\n\n"


def _openrouter(first: bool) -> str:
    return _chat_completions(first, details=True)


def _compatible(first: bool) -> str:
    return _chat_completions(first, details=False)


def _ollama(first: bool) -> str:
    def chunk(message: dict[str, Any], **end: Any) -> str:
        message = {"role": "assistant", "content": "", **message}
        return json.dumps({"model": "m", "message": message, "done": bool(end), **end}) + "\n"

    said = _parts(SAID if first else ANSWER)
    # Each call comes whole, in a chunk of its own and without an index.
    calls = [{"function": {"name": "add", "arguments": args}} for args in CALLS if first]
    return "".join(
        [
            *(chunk({"thinking": text}) for text in _parts(THOUGHT)),
            *(chunk({"content": text}) for text in said),
            *(chunk({"tool_calls": [call]}) for call in calls),
            chunk({}, done_reason="stop", prompt_eval_count=100, eval_count=25),
        ]
    )


def _gemini(first: bool) -> str:
    reply = str(uuid4())
    usage = {"promptTokenCount": 100, "thoughtsTokenCount": 7, "totalTokenCount": 107}

    def chunk(*parts: dict[str, Any], **end: Any) -> dict[str, Any]:
        candidate = {"content": {"role": "model", "parts": list(parts)}, "index": 0, **end}
        return {
            "candidates": [candidate],
            "usageMetadata": usage,
            "modelVersion": "gemini-3.5-flash",
            "responseId": reply,
        }

    events = [chunk({"text": text, "thought": True}) for text in _parts(THOUGHT)]
    events += [chunk({"text": text}) for text in _parts(SAID if first else ANSWER)]
    calls: Events = [
        {"functionCall": {"name": "add", "args": args, "id": f"g{i}"}}
        for i, args in enumerate(CALLS)
        if first
    ]
    # The signature of the thought comes on the first call, or on an empty text.
    signed = [{**(calls[0] if calls else {"text": ""}), "thoughtSignature": SIGNATURE}, *calls[1:]]
    return _sse([*events, chunk(*signed), chunk(finishReason="STOP")])


def _model(provider: str, url: str) -> BaseChatModel:
    """The provider's model as Makker builds it, at the stand-in."""
    key: dict[str, Any] = {"api_key": "test-key"}
    if provider == "anthropic":
        from langchain_anthropic import ChatAnthropic

        thinking = {"type": "adaptive", "display": "summarized"}
        return ChatAnthropic(
            model="claude-haiku-5-5", base_url=url, max_tokens=4000, thinking=thinking, **key
        )
    if provider == "openai":
        from langchain_openai import ChatOpenAI

        reasoning = {"effort": "medium", "summary": "auto"}
        return ChatOpenAI(
            model="gpt-6-luna",
            base_url=f"{url}/v1",
            reasoning=reasoning,
            use_responses_api=True,
            **key,
        )
    if provider == "openrouter":
        from makker.agent.openrouter import ChatOpenRouterWithToolImages

        return ChatOpenRouterWithToolImages(
            model="openai/gpt-oss-120b", base_url=f"{url}/api/v1", **key
        )
    if provider == "compatible":
        from makker.agent.openai_compatible import ChatOpenAICompatible

        return ChatOpenAICompatible(model="m", base_url=f"{url}/v1", stream_usage=True, **key)
    if provider == "ollama":
        from langchain_ollama import ChatOllama

        return ChatOllama(model="m", base_url=url, reasoning=True)
    from langchain_google_genai import ChatGoogleGenerativeAI

    return ChatGoogleGenerativeAI(
        model="gemini-3.5-flash", base_url=url, include_thoughts=True, **key
    )


_REPLIES = {
    "anthropic": _anthropic,
    "openai": _openai,
    "openrouter": _openrouter,
    "compatible": _compatible,
    "ollama": _ollama,
    "gemini": _gemini,
}
PROVIDERS = tuple(_REPLIES)


@contextmanager
def stand_in(provider: str, *, first: bool = True) -> Iterator[tuple[BaseChatModel, Events]]:
    """The provider's model, and the requests it has sent; ``first=False`` only answers."""
    requests: Events = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def do_POST(self) -> None:
            requests.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
            body = _REPLIES[provider](first and len(requests) == 1).encode()
            self.send_response(200)
            kind = "application/x-ndjson" if provider == "ollama" else "text/event-stream"
            self.send_header("content-type", kind)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    try:
        yield _model(provider, f"http://127.0.0.1:{server.server_port}"), requests
    finally:
        server.shutdown()
        server.server_close()
