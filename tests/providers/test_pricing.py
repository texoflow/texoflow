"""Costs from the bundled price table, texo.toml overrides, and the safe fallback."""

from __future__ import annotations

import logging
import math
from pathlib import Path

import pytest

from texoflow.project import ModelRef, Project
from texoflow.providers.base import ChatResponse, Usage
from texoflow.providers.pricing import FREE, Price, as_of, bundled, is_local, price_for
from texoflow.runtime.context import Providers

MILLION = Usage(1_000_000, 1_000_000)


def test_bundled_table_is_well_formed() -> None:
    table = bundled()
    assert set(table) == {"openai_compat", "anthropic", "gemini"}
    for models in table.values():
        assert models
        for price in models.values():
            assert math.isfinite(price.input)
            assert price.input >= 0
            assert math.isfinite(price.output)
            assert price.output >= price.input
    assert as_of() == "2026-12-19"


def test_cost_arithmetic() -> None:
    assert Price(2.0, 8.0).cost(Usage(1000, 500)) == pytest.approx(0.006)
    assert FREE.cost(MILLION) == 0


@pytest.mark.parametrize(
    ("kind", "model", "expected"),
    [
        ("openai_compat", "gpt-4.1-mini", Price(0.40, 1.60)),
        ("openai_compat", "gpt-4.1-mini-2025-04-14", Price(0.40, 1.60)),  # dated snapshot
        ("openai_compat", "gpt-4.1-2025-04-14", Price(2.0, 8.0)),  # longest prefix wins
        ("anthropic", "claude-opus-5-5", Price(4.0, 20.0)),
        ("anthropic", "claude-opus-5", Price(5.0, 25.0)),
        ("anthropic", "claude-haiku-5-5", Price(0.10, 0.50)),
        ("gemini", "gemini-2.5-flash-lite", Price(0.10, 0.40)),
    ],
)
def test_known_models(kind: str, model: str, expected: Price) -> None:
    priced = price_for(kind, "p", model)
    assert priced.known
    assert priced.price == expected


@pytest.mark.parametrize(
    ("model", "base"),
    [
        ("gpt-4o-2024-08-06", "gpt-4o"),
        ("claude-haiku-4-5-20251001", "claude-haiku-4-5"),
        ("gemini-2.5-flash-001", "gemini-2.5-flash"),
        ("gemini-2.5-pro-preview-06-05", "gemini-2.5-pro"),
        ("gpt-5-latest", "gpt-5"),
    ],
)
def test_snapshots_share_their_model_price(model: str, base: str) -> None:
    kind = next(k for k, t in bundled().items() if base in t)
    assert price_for(kind, "p", model).price == bundled()[kind][base]


@pytest.mark.parametrize(
    "model", ["gpt-4.1x", "gpt-5-codex-max", "o3-deep-research", "gpt-4o-audio-preview"]
)
def test_other_suffixes_are_different_models(model: str) -> None:
    # A dearer variant must not be charged at its base model's price.
    assert not price_for("openai_compat", "p", model).known


def test_known_premium_variants() -> None:
    assert price_for("openai_compat", "p", "gpt-5-pro").price == Price(15.0, 120.0)
    assert price_for("openai_compat", "p", "gpt-5-pro-2025-10-06").price == Price(15.0, 120.0)


def test_unknown_models_cost_the_most_and_warn_once(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="texoflow")
    priced = price_for("anthropic", "claude", "claude-unknown-9")
    everything = [p for t in bundled().values() for p in t.values()]
    assert not priced.known
    assert priced.price == Price(
        max(p.input for p in everything), max(p.output for p in everything)
    )
    price_for("anthropic", "claude", "claude-unknown-9")
    assert caplog.text.count("claude-unknown-9") == 1
    assert "[prices" in caplog.text  # says how to fix it


def test_gateway_models_use_the_highest_price_of_all() -> None:
    # OpenRouter-style names are unknown; the cap covers every vendor in the table.
    priced = price_for("openai_compat", "router", "anthropic/claude-fable-5")
    everything = [p for t in bundled().values() for p in t.values()]
    assert priced.price.output == max(p.output for p in everything)


def test_overrides_win_exact_and_by_prefix() -> None:
    overrides = {"openai:gpt-4.1": Price(1.0, 2.0), "local:my-model": Price(0.0, 0.0)}
    assert price_for("openai_compat", "openai", "gpt-4.1", overrides).price == Price(1.0, 2.0)
    snapshot = price_for("openai_compat", "openai", "gpt-4.1-2025-04-14", overrides)
    assert snapshot.price == Price(1.0, 2.0)
    other = price_for("openai_compat", "other", "gpt-4.1", overrides)
    assert other.price == Price(2.0, 8.0)  # overrides are per provider name


@pytest.mark.parametrize(
    ("url", "local"),
    [
        ("http://localhost:11434/v1", True),
        ("http://127.0.0.1:8000", True),
        ("http://127.5.5.5", True),
        ("http://[::1]:8080/v1", True),
        ("https://api.openai.com/v1", False),
        ("http://localhost.attacker.test", False),
        ("http://0.0.0.0", False),
        (None, False),
        ("", False),
    ],
)
def test_is_local(url: str | None, local: bool) -> None:
    assert is_local(url) is local


def _project(tmp_path: Path, extra: str = "") -> Project:
    (tmp_path / "texo.toml").write_text(
        """
[providers.openai]
kind = "openai_compat"
api_key = "secret:openai"

[providers.ollama]
kind = "openai_compat"
base_url = "http://127.0.0.1:11434/v1"

[providers.proxy]
kind = "openai_compat"
base_url = "http://localhost:4000"
api_key = "secret:proxy"

[providers.fake]
kind = "fake"
"""
        + extra,
        encoding="utf-8",
    )
    return Project.load(tmp_path)


def _cost(providers: Providers, ref: str, response: ChatResponse) -> float:
    provider, model = ref.split(":", 1)
    return providers.cost(ModelRef(provider, model), response)


def test_runtime_prices_calls_without_a_reported_cost(tmp_path: Path) -> None:
    providers = Providers(
        _project(tmp_path, '\n[prices."openai:gpt-custom"]\ninput = 1.0\noutput = 3.0\n')
    )
    priced = ChatResponse(usage=MILLION)
    assert _cost(providers, "openai:gpt-4.1", priced) == pytest.approx(10.0)
    assert _cost(providers, "openai:gpt-custom", priced) == pytest.approx(4.0)
    assert _cost(providers, "ollama:llama3.2", priced) == 0.0  # local, no key
    # A keyed local proxy may forward to paid APIs, so it is priced.
    assert _cost(providers, "proxy:gpt-4.1", priced) == pytest.approx(10.0)
    assert _cost(providers, "fake:any", priced) == 0.0
    assert _cost(providers, "openai:gpt-4.1", ChatResponse(usage=MILLION, cost_usd=0.5)) == 0.5
    assert "openai" in repr(providers)
