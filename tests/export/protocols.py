"""How each SDK's server is spoken to, so that one set of tests serves all of them.

A request is read into ``Asked``, which looks the same for every SDK. Rules in the tests answer
with ``answer(...)``, and the protocol writes that the way its server would.
"""

from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

Body = dict[str, Any]


@dataclass(frozen=True)
class Asked:
    """What a request asks a model."""

    model: str
    system: str
    turns: list[tuple[str, str]]
    """Who said it (``user``, ``model`` or ``tool``) and what."""
    tools: dict[str, Body]
    schema: Body | None

    @property
    def used(self) -> int:
        """How many results of functions it holds."""
        return sum(role == "tool" for role, _ in self.turns)


@dataclass(frozen=True)
class Answer:
    text: str | None = None
    calls: list[tuple[str, Any]] = field(default_factory=list)
    ended: str = "done"
    """Why it ended: ``done``, ``cut off`` at the length limit, ``blocked`` by a filter, or (only
    Anthropic says this) ``misfit``: what the model wrote does not fit the schema it was given."""


def answer(
    content: Any = None, calls: list[tuple[str, Any]] | None = None, *, ended: str = "done"
) -> Answer:
    """A model's answer: text (or JSON), or functions to call."""
    text = content if content is None or isinstance(content, str) else json.dumps(content)
    return Answer(text, calls or [], ended)


def made_up(schema: Body, seed: str) -> Any:
    """A value that fits a JSON schema, always the same one for the same seed."""
    number = int(hashlib.sha256(seed.encode()).hexdigest()[:6], 16)
    if "enum" in schema:
        return schema["enum"][number % len(schema["enum"])]
    kind = schema.get("type", "string")
    if kind == "object":
        properties = schema.get("properties", {})
        return {name: made_up(inner, f"{seed}.{name}") for name, inner in properties.items()}
    if kind == "array":
        items = schema.get("items", {"type": "string"})
        return [made_up(items, f"{seed}.{index}") for index in range(2 + number % 2)]
    values = {"boolean": number % 2 == 0, "integer": number % 90, "number": number % 90 + 0.5}
    return values.get(kind, f"text {number:x}")


class Protocol(ABC):
    """One SDK and the server it talks to."""

    target: str
    kind: str
    """The provider kind in ``texo.toml``."""
    path: str
    """What follows the server's address in ``base_url``."""
    key_header: str

    @abstractmethod
    def asked(self, path: str, body: Body) -> Asked: ...

    @abstractmethod
    def written(self, said: Answer) -> Body:
        """The response with this answer."""


class OpenAI(Protocol):
    target, kind, path, key_header = "openai", "openai_compat", "/v1", "Authorization"

    def asked(self, path: str, body: Body) -> Asked:
        assert path == "/v1/chat/completions"
        messages = body["messages"]
        names = {"assistant": "model"}
        form = body.get("response_format")
        return Asked(
            model=body["model"],
            system="".join(m["content"] for m in messages if m["role"] == "system"),
            turns=[
                (names.get(m["role"], m["role"]), m["content"] or "")
                for m in messages
                if m["role"] != "system"
            ],
            tools={
                t["function"]["name"]: t["function"]["parameters"] for t in body.get("tools", [])
            },
            schema=form["json_schema"]["schema"] if form else None,
        )

    def written(self, said: Answer) -> Body:
        message: Body = {"role": "assistant", "content": said.text}
        if said.calls:
            message["tool_calls"] = [
                {
                    "id": f"call_{index}",
                    "type": "function",
                    "function": {
                        "name": name,
                        "arguments": given if isinstance(given, str) else json.dumps(given),
                    },
                }
                for index, (name, given) in enumerate(said.calls)
            ]
        return {
            "id": "c", "object": "chat.completion", "created": 0, "model": "m",
            "choices": [
                {
                    "index": 0,
                    "message": message,
                    "finish_reason": {"cut off": "length", "blocked": "content_filter"}.get(
                        said.ended, "stop"
                    ),
                }
            ],
            "usage": {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10},
        }  # fmt: skip


class Anthropic(Protocol):
    target, kind, path, key_header = "anthropic", "anthropic", "", "Authorization"

    def asked(self, path: str, body: Body) -> Asked:
        assert path == "/v1/messages"
        turns: list[tuple[str, str]] = []
        for message in body["messages"]:
            role = "model" if message["role"] == "assistant" else "user"
            content = message["content"]
            assert content, "Anthropic refuses empty messages"
            if isinstance(content, str):
                turns.append((role, content))
                continue
            for block in content:
                kind = "tool" if block["type"] == "tool_result" else role
                turns.append((kind, block.get("text") or block.get("content") or ""))
        form = body.get("output_config")
        return Asked(
            model=body["model"],
            system=body.get("system", ""),
            turns=turns,
            tools={tool["name"]: tool["input_schema"] for tool in body.get("tools", [])},
            schema=form["format"]["schema"] if form else None,
        )

    def written(self, said: Answer) -> Body:
        content: list[Body] = []
        if said.calls:  # thinking has to come back unchanged with the results
            content.append({"type": "thinking", "thinking": "Hm.", "signature": "c2lnbmVk"})
        if said.text:
            content.append({"type": "text", "text": said.text})
        content += [
            {"type": "tool_use", "id": f"call_{index}", "name": name, "input": given}
            for index, (name, given) in enumerate(said.calls)
        ]
        return {
            "id": "m", "type": "message", "role": "assistant", "model": "m", "content": content,
            "stop_reason": {
                "cut off": "max_tokens",
                "blocked": "refusal",
                "misfit": "schema_enforcement_failed",
            }.get(
                said.ended, "tool_use" if said.calls else "end_turn"
            ),
            "stop_sequence": None,
            "usage": {"input_tokens": 5, "output_tokens": 5},
        }  # fmt: skip


class Gemini(Protocol):
    target, kind, path, key_header = "gemini", "gemini", "/", "x-goog-api-key"

    def asked(self, path: str, body: Body) -> Asked:
        start, _, rest = path.partition("/models/")
        model, _, method = rest.partition(":")
        assert (start, method) == ("/v1", "generateContent"), path
        turns = []
        for content in body["contents"]:
            for part in content["parts"]:
                if "functionResponse" in part:
                    turns.append(("tool", json.dumps(part["functionResponse"]["response"])))
                else:
                    turns.append((content["role"], part.get("text", "")))
        config = body.get("generationConfig", {})
        system = body.get("systemInstruction", {"parts": []})["parts"]
        offered = [f for tool in body.get("tools", []) for f in tool["functionDeclarations"]]
        return Asked(
            model=model,
            system="".join(part["text"] for part in system),
            turns=turns,
            tools={function["name"]: function["parameters_json_schema"] for function in offered},
            schema=config.get("responseJsonSchema"),
        )

    def written(self, said: Answer) -> Body:
        parts: list[Body] = []
        if said.text:
            parts += [{"text": "Hm.", "thought": True}, {"text": said.text}]
        parts += [
            {
                "functionCall": {"name": name, "args": given},
                **({"thoughtSignature": "c2lnbmVk"} if index == 0 else {}),
            }
            for index, (name, given) in enumerate(said.calls)
        ]
        ended = {"cut off": "MAX_TOKENS", "blocked": "SAFETY"}.get(said.ended, "STOP")
        return {
            "candidates": [
                {"content": {"role": "model", "parts": parts}, "finishReason": ended, "index": 0}
            ],
            "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 5},
        }


PROTOCOLS: dict[str, Protocol] = {p.target: p for p in (OpenAI(), Anthropic(), Gemini())}
