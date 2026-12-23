"""Real provider calls. Skipped unless TEXO_LIVE=1; each kind also needs its key stored.

Run (the key is typed at a hidden prompt and never shown):

    texo secrets set openai          # or anthropic / gemini
    TEXO_LIVE=1 uv run python -m pytest tests/live -q

Optional: TEXO_LIVE_OPENAI_MODEL, TEXO_LIVE_ANTHROPIC_MODEL, TEXO_LIVE_GEMINI_MODEL to pick
models, and TEXO_LIVE_OPENAI_BASE_URL to aim at another OpenAI-compatible server.
Each test makes one or two short calls (well under one US cent).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from texoflow.project import ModelRef, Project
from texoflow.providers.base import ChatRequest, ChatResponse, Message, ToolSpec
from texoflow.providers.pricing import is_local
from texoflow.runtime.context import Providers
from texoflow.security.secrets import keychain

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("TEXO_LIVE") != "1", reason="set TEXO_LIVE=1 to run"),
]

KINDS = {
    # kind: (secret name, default model, base_url variable)
    "openai_compat": ("openai", "gpt-6-luna", "TEXO_LIVE_OPENAI_BASE_URL"),
    "anthropic": ("anthropic", "claude-haiku-5-5", ""),
    "gemini": ("gemini", "gemini-3.5-flash-lite", ""),
}
MODEL_VARS = {
    "openai_compat": "TEXO_LIVE_OPENAI_MODEL",
    "anthropic": "TEXO_LIVE_ANTHROPIC_MODEL",
    "gemini": "TEXO_LIVE_GEMINI_MODEL",
}
WEATHER = ToolSpec(
    "get_weather",
    "Current weather for a city.",
    {
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"],
        "additionalProperties": False,
    },
)


def _setup(tmp_path: Path, kind: str) -> tuple[Providers, ModelRef]:
    secret, model, url_var = KINDS[kind]
    if not keychain(secret):
        pytest.skip(f"no '{secret}' key stored; run: texo secrets set {secret}")
    base_url = os.environ.get(url_var) if url_var else None
    if base_url and not (base_url.startswith("https://") or is_local(base_url)):
        pytest.fail(f"{url_var} must be https:// or a server on this computer (it gets your key)")
    line = f'base_url = "{base_url}"\n' if base_url else ""
    (tmp_path / "texo.toml").write_text(
        f'[providers.live]\nkind = "{kind}"\napi_key = "secret:{secret}"\n{line}',
        encoding="utf-8",
    )
    project = Project.load(tmp_path)
    return Providers(project), ModelRef("live", os.environ.get(MODEL_VARS[kind], model))


async def _ask(providers: Providers, ref: ModelRef, request: ChatRequest) -> ChatResponse:
    async with providers.session():
        return await providers.get(ref).complete(request)


@pytest.mark.parametrize("kind", list(KINDS))
async def test_text_and_cost(tmp_path: Path, kind: str) -> None:
    providers, ref = _setup(tmp_path, kind)
    request = ChatRequest(
        model=ref.model,
        messages=(Message("user", "Reply with the single word: ready"),),
        max_tokens=2000,  # models that think first spend some of it on that
    )
    response = await _ask(providers, ref, request)
    assert "ready" in response.text.lower()
    assert response.usage.input_tokens > 0
    assert 0 < providers.cost(ref, response) < 0.01


@pytest.mark.parametrize("kind", list(KINDS))
async def test_tool_call_round_trip(tmp_path: Path, kind: str) -> None:
    providers, ref = _setup(tmp_path, kind)
    question = Message("user", "What is the weather in Paris? Use the tool.")
    first = await _ask(
        providers, ref, ChatRequest(model=ref.model, messages=(question,), tools=(WEATHER,))
    )
    assert first.tool_calls, first.text
    call = first.tool_calls[0]
    assert call.name == "get_weather"
    assert "paris" in str(call.arguments.get("city", "")).lower()
    second = await _ask(
        providers,
        ref,
        ChatRequest(
            model=ref.model,
            messages=(
                question,
                Message("assistant", first.text, tool_calls=first.tool_calls),
                *(
                    Message(
                        "tool", '{"sky": "sunny", "celsius": 21}', tool_call_id=c.id, name=c.name
                    )
                    for c in first.tool_calls
                ),
            ),
            tools=(WEATHER,),
        ),
    )
    assert "21" in second.text or "sunny" in second.text.lower()


@pytest.mark.parametrize("kind", list(KINDS))
async def test_structured_output(tmp_path: Path, kind: str) -> None:
    providers, ref = _setup(tmp_path, kind)
    schema = {
        "type": "object",
        "properties": {"capital": {"type": "string"}},
        "required": ["capital"],
        "additionalProperties": False,
    }
    response = await _ask(
        providers,
        ref,
        ChatRequest(
            model=ref.model,
            messages=(Message("user", "What is the capital of France? Answer as JSON."),),
            output_schema=schema,
        ),
    )
    assert json.loads(response.text)["capital"].lower() == "paris"
