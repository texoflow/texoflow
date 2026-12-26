"""What differs between the SDKs an exported file can use."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from texoflow.errors import TexoError
from texoflow.export.code import Code, Expression, Text, call, literal
from texoflow.project import ModelRef, ProviderConfig
from texoflow.providers._openai_models import (
    TOOL_MODELS,
    is_openai,
    takes_temperature,
    tool_effort,
    tools_refused,
)
from texoflow.providers._sdk import DEFAULT_URLS, NO_KEY
from texoflow.providers.gemini import ignores_temperature


@dataclass(frozen=True)
class Target(ABC):
    """An SDK that exported files can be written for."""

    name: str
    title: str
    kind: str
    """The kind of provider (in ``texo.toml``) whose models it reaches."""
    part: str
    """The module in ``texoflow.export.parts`` that speaks to it."""
    package: str
    """What to install, as pip writes it."""
    key: str
    """The environment variable its own documentation uses for the key."""

    extra_headers: tuple[str, ...]
    """Environment variables whose content the SDK adds to every request."""

    @abstractmethod
    def client(self, config: ProviderConfig, key: Expression) -> Expression:
        """A connection to a provider."""

    @abstractmethod
    def model(self, client: str, ref: ModelRef, config: ProviderConfig) -> Expression:
        """One model on such a connection."""

    def refuses_tools(self, ref: ModelRef, config: ProviderConfig) -> str | None:
        """Why this model cannot call functions, if it cannot."""
        del ref, config
        return None


class OpenAITarget(Target):
    """The ``openai`` package: OpenAI, and every server that speaks its Chat Completions."""

    def client(self, config: ProviderConfig, key: Expression) -> Expression:
        return call(
            "AsyncOpenAI",
            base_url=Text(config.base_url or DEFAULT_URLS[self.kind]),
            api_key=key if config.secret else Text(NO_KEY),
            timeout=literal(config.timeout_s),
            max_retries=Code("0"),
            http_client=Code("DefaultAsyncHttpxClient(follow_redirects=False, trust_env=False)"),
        )

    def model(self, client: str, ref: ModelRef, config: ProviderConfig) -> Expression:
        effort = tool_effort(ref.model) if is_openai(config.base_url) else None
        return call(
            "Model",
            Code(client),
            Text(ref.model),
            takes_temperature=None if takes_temperature(ref.model) else Code("False"),
            effort_with_tools=Text(effort) if effort else None,
        )

    def refuses_tools(self, ref: ModelRef, config: ProviderConfig) -> str | None:
        if is_openai(config.base_url) and tools_refused(ref.model):
            return f"Use {TOOL_MODELS} for agents with tools or delegates."
        return None


class AnthropicTarget(Target):
    """The ``anthropic`` package: Claude models."""

    def client(self, config: ProviderConfig, key: Expression) -> Expression:
        return call(
            "AsyncAnthropic",
            base_url=Text(config.base_url or DEFAULT_URLS[self.kind]),
            api_key=key if config.secret else Text(NO_KEY),
            timeout=literal(config.timeout_s),
            max_retries=Code("0"),
            http_client=Code("DefaultAsyncHttpxClient(follow_redirects=False, trust_env=False)"),
        )

    def model(self, client: str, ref: ModelRef, config: ProviderConfig) -> Expression:
        del config
        return call("Model", Code(client), Text(ref.model))


class GeminiTarget(Target):
    """The ``google-genai`` package: Gemini models."""

    def client(self, config: ProviderConfig, key: Expression) -> Expression:
        return call(
            "connect",
            base_url=Text(config.base_url or DEFAULT_URLS[self.kind]),
            api_key=key if config.secret else Text(NO_KEY),
            timeout=literal(config.timeout_s),
        )

    def model(self, client: str, ref: ModelRef, config: ProviderConfig) -> Expression:
        del config
        ignores = ignores_temperature(ref.model)
        return call(
            "Model",
            Code(client),
            Text(ref.model),
            takes_temperature=Code("False") if ignores else None,
        )


TARGETS: dict[str, Target] = {
    "openai": OpenAITarget(
        name="openai",
        title="OpenAI SDK",
        kind="openai_compat",
        part="openai_sdk",
        package="openai>=3.74,<4",
        key="OPENAI_API_KEY",
        extra_headers=("OPENAI_CUSTOM_HEADERS", "OPENAI_ORG_ID", "OPENAI_PROJECT_ID"),
    ),
    "anthropic": AnthropicTarget(
        name="anthropic",
        title="Anthropic SDK",
        kind="anthropic",
        part="anthropic_sdk",
        package="anthropic>=2.23,<3",
        key="ANTHROPIC_API_KEY",
        extra_headers=("ANTHROPIC_CUSTOM_HEADERS",),
    ),
    "gemini": GeminiTarget(
        name="gemini",
        title="Google Gen AI SDK",
        kind="gemini",
        part="gemini_sdk",
        package="google-genai>=3.12,<4",
        key="GEMINI_API_KEY",
        extra_headers=(),
    ),
}
"""By the name ``texo export --to`` takes."""


def target_for(kinds: set[str]) -> Target:
    """The target that reaches all these kinds of provider, or the first one if none does."""
    fitting = (target for target in TARGETS.values() if kinds == {target.kind})
    return next(fitting, next(iter(TARGETS.values())))


_OTHER_NAMES = {"google-genai": "gemini", "claude": "anthropic"}


def target_named(name: str) -> Target:
    """The target, or an error that lists the ones there are."""
    name = _OTHER_NAMES.get(name, name)
    if name not in TARGETS:
        raise TexoError(
            f"There is no export target '{name}'.",
            f"Use one of: {', '.join(TARGETS)}.",
            code="export_target",
        )
    return TARGETS[name]
