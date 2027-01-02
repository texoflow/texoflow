"""Input that a provider reads from its cache, or writes to it, is charged as the provider does."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import FlowFactory
from tests.providers import test_anthropic as claude
from tests.providers import test_gemini as google
from tests.providers import test_openai_compat as openai
from tests.providers.conftest import Server
from texoflow.project import ModelRef, Project
from texoflow.providers import ChatRequest, FakeProvider
from texoflow.providers.base import ChatResponse, Message, ProviderError, ToolCall, Usage
from texoflow.providers.fake import Recorder, Replayer
from texoflow.providers.pricing import Price, bundled, price_for
from texoflow.runtime.context import Providers, _expected_usage

ONE = "nodes: {a: {type: llm, model: fast, prompt: Hello}}"


def dollars(kind: str, model: str, usage: Usage) -> float:
    priced = price_for(kind, "p", model)
    assert priced.known
    return priced.price.cost(usage)


# ---------------------------------------------------------------- what the providers say


async def test_openai_counts_the_cache_inside_the_prompt(server: Server) -> None:
    answer = openai.completion("Hi")
    answer["usage"] = {
        "prompt_tokens": 12_000,
        "completion_tokens": 7,
        "total_tokens": 12_007,
        "prompt_tokens_details": {"cached_tokens": 4_000, "cache_write_tokens": 7_000},
    }
    server.answer(answer)
    response = await openai.provider(server).complete(openai.ask())
    assert response.usage == Usage(12_000, 7, 4_000, 7_000)


@pytest.mark.parametrize("details", [None, {}, {"cached_tokens": None}])
async def test_servers_that_say_nothing_about_a_cache(server: Server, details: Any) -> None:
    answer = openai.completion("Hi")
    answer["usage"]["prompt_tokens_details"] = details
    server.answer(answer)
    assert (await openai.provider(server).complete(openai.ask())).usage == Usage(11, 7)


async def test_anthropic_counts_the_cache_beside_the_prompt(server: Server) -> None:
    answer = claude.message(claude.text("Hi"))
    answer["usage"] |= {"cache_read_input_tokens": 3_000, "cache_creation_input_tokens": 500}
    server.answer(answer)
    response = await claude.provider(server).complete(claude.ask())
    assert response.usage == Usage(3_520, 5, 3_000, 500)


@pytest.mark.parametrize(
    ("model", "prompt", "written"),
    [
        ("gemini-4-carbon", 9_000, 6_000),
        ("models/gemini-4-neon-001", 9_000, 6_000),
        ("gemini-helium", 9_000, 6_000),
        ("gemini-4-carbon", 4_095, 0),  # too short for Google's cache
        ("gemini-3.8-flash", 9_000, 0),  # filling its cache is free
        ("gemini-40-future", 9_000, 0),
    ],
)
async def test_google_does_not_say_what_it_wrote(
    server: Server, model: str, prompt: int, written: int
) -> None:
    answer = google.answer({"text": "Hi"})
    answer["usageMetadata"] |= {"promptTokenCount": prompt, "cachedContentTokenCount": 3_000}
    server.answer(answer)
    response = await google.provider(server).complete(replace(google.ask(), model=model))
    assert response.usage == Usage(prompt, 6, 3_000, written)


# ---------------------------------------------------------------- what it costs


@pytest.mark.parametrize(
    ("kind", "model", "usage", "expected"),
    [
        # A new prompt of 200,000 tokens: 200,000 x $10.00, and not x $8.00.
        ("openai_compat", "gpt-6.3-astra", Usage(200_000, 0, 0, 200_000), 2.00),
        ("openai_compat", "gpt-6.3-astra", Usage(200_000, 0, 200_000, 0), 0.08),
        # Over 272,000 tokens every price doubles, also where most of them came from the cache.
        ("openai_compat", "gpt-6.3-astra", Usage(300_000, 0, 300_000, 0), 0.24),
        ("openai_compat", "gpt-6.3-astra", Usage(300_000, 0, 0, 300_000), 6.00),
        ("anthropic", "claude-opus-5-6", Usage(110_000, 1_000, 100_000, 10_000), 0.09),
        ("anthropic", "claude-haiku-5-5", Usage(200_000, 0, 200_000, 0), 0.01),
        ("anthropic", "claude-haiku-5-5", Usage(200_000, 0, 0, 200_000), 0.125),
        ("gemini", "gemini-4-carbon", Usage(100_000, 0, 0, 100_000), 0.50),
        ("gemini", "gemini-3.1-pro-preview", Usage(300_000, 0, 300_000, 0), 0.12),
    ],
)
def test_cost_is_what_the_price_page_says(
    kind: str, model: str, usage: Usage, expected: float
) -> None:
    assert dollars(kind, model, usage) == pytest.approx(expected)


def test_every_known_model_reads_its_cache_for_less() -> None:
    for models in bundled().values():
        for name, price in models.items():
            if price.cached is not None:
                assert 0.02 * price.input < price.cached <= 0.5 * price.input, name


def test_a_model_without_a_price_for_the_cache_pays_the_full_one() -> None:
    assert Price(2.0, 8.0).cost(Usage(1_000, 0, 1_000, 0)) == pytest.approx(0.002)
    unknown = price_for("openai_compat", "p", "somebody/elses-model")
    assert not unknown.known
    full = unknown.price.cost(Usage(1_000, 0))
    assert unknown.price.cost(Usage(1_000, 0, 1_000, 0)) == full


def test_counts_that_contradict_each_other_make_nothing_cheaper() -> None:
    price = Price(1.0, 1.0, cached=0.1)
    honest = price.cost(Usage(1_000, 0))
    assert price.cost(Usage(1_000, 0, 5_000, 0)) >= honest
    assert price.cost(Usage(1_000, 0, 900, 900)) >= honest


def test_free_stays_free() -> None:
    assert Price(0.0, 0.0, cached=0.0).cost(Usage(1_000, 1_000, 500, 500)) == 0


# ---------------------------------------------------------------- the run's own account


def test_a_run_is_charged_for_what_was_cached(make_flow: FlowFactory) -> None:
    usage = Usage(100_000, 0, 40_000, 50_000)
    flow = make_flow(ONE, provider=FakeProvider([ChatResponse("ok", usage=usage)]))
    ref = flow.project.resolve_model("fast")
    assert ref is not None
    expected = flow.runtime.providers.cost(ref, ChatResponse(usage=usage))
    flow.runtime.providers.default = _Plain(ChatResponse("ok", usage=usage))
    assert flow.run().cost_usd == pytest.approx(expected)
    assert expected != pytest.approx(
        flow.runtime.providers.cost(ref, ChatResponse(usage=Usage(100_000, 0)))
    )


@pytest.mark.parametrize("wrong", [-1, 2_000_000_000, "many"])
def test_an_impossible_cache_count_is_ignored(make_flow: FlowFactory, wrong: Any) -> None:
    answer = ChatResponse("ok", usage=Usage(1_000, 10, wrong, 0))
    flow = make_flow(ONE, provider=_Plain(answer))
    ref = flow.project.resolve_model("fast")
    assert ref is not None
    plain = flow.runtime.providers.cost(ref, ChatResponse(usage=Usage(1_000, 10)))
    assert flow.run().cost_usd == pytest.approx(plain)


class _Plain:
    """A provider that costs money, unlike ``FakeProvider``."""

    def __init__(self, answer: ChatResponse) -> None:
        self.answer = answer

    async def complete(self, request: ChatRequest) -> ChatResponse:
        return self.answer


def test_what_is_set_aside_covers_a_prompt_that_is_written_to_the_cache(tmp_path: Path) -> None:
    (tmp_path / "texo.toml").write_text(
        '[providers.openai]\nkind = "openai_compat"\napi_key = "secret:openai"\n', encoding="utf-8"
    )
    providers = Providers(Project.load(tmp_path))
    ref = ModelRef("openai", "gpt-6.3-astra")
    request = ChatRequest("gpt-6.3-astra", (Message("user", "word" * 100_000),), max_tokens=100)
    dearest = ChatResponse(usage=Usage(100_000, 100, 0, 100_000))
    set_aside = providers.estimate(ref, request, _Plain(dearest), longest=True)
    assert set_aside >= providers.cost(ref, dearest)


def test_an_estimate_counts_the_reasoning_that_goes_back() -> None:
    call = ToolCall("1", "look", {"q": "x"}, {"anthropic": "r" * 40_000})
    asked = ChatRequest("m", (Message("assistant", "Let me look.", (call,)),))
    assert _expected_usage(asked, None, 0, 4).input_tokens == 10_000


async def test_recordings_keep_the_counts(tmp_path: Path) -> None:
    usage = Usage(10, 5, 3, 2)
    file, request = tmp_path / "a.recording.json", ChatRequest("m", ())
    await Recorder(FakeProvider([ChatResponse("ok", usage=usage)]), file).complete(request)
    assert (await Replayer(file).complete(request)).usage == usage


# ---------------------------------------------------------------- Anthropic's broken schema


async def test_a_tool_call_that_broke_its_schema_is_not_run(server: Server) -> None:
    call = {"type": "tool_use", "id": "t1", "name": "send", "input": {"to": 7}}
    server.answer(claude.message(call, stop="schema_enforcement_failed"))
    with pytest.raises(ProviderError, match="'send' did not fit its schema") as caught:
        await claude.provider(server).complete(claude.ask())
    assert caught.value.retryable
    assert caught.value.usage == Usage(20, 5)  # it was paid for


async def test_a_text_that_broke_its_schema_is_left_to_our_own_check(server: Server) -> None:
    server.answer(claude.message(claude.text("{}"), stop="schema_enforcement_failed"))
    assert (await claude.provider(server).complete(claude.ask())).text == "{}"
