"""Shared helpers for the provider adapters (official SDKs behind one interface)."""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from typing import Any

from texoflow.providers.base import ProviderError

RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504, 529})
DEFAULT_URLS = {
    "openai_compat": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
    "gemini": "https://generativelanguage.googleapis.com/",
}
"""Where each kind sends requests when texo.toml gives no base_url (its vendor's cloud)."""
NO_KEY = "not-needed"
"""Sent when no key is configured (local servers): never let an SDK read its own env vars."""


class OwnsClient:
    """Closes the HTTP client an adapter made for itself; one the app supplied stays open.

    The adapter's own client works for any number of ``run()`` calls, each on a new event loop.
    A client the app supplied keeps its connections as the app set it up.
    """

    _owned: Any = None

    async def aclose(self) -> None:
        """Close the adapter's connections. It cannot be used afterwards."""
        if self._owned is not None:
            await self._owned.aclose()


def safe_client(
    timeout_s: float, *, transport: Any = None, strip_headers: Iterable[str] = ()
) -> Any:
    """The HTTP client every adapter uses unless the app supplies its own.

    The SDKs' own clients follow redirects (Anthropic and Gemini key headers survive a redirect
    to another host) and read proxy and CA settings from the environment. This one does neither.
    ``strip_headers`` are removed from every request (SDK headers taken from the environment).
    Connections are kept per event loop, so an adapter can serve one ``run()`` after another.
    """
    import httpx2  # noqa: PLC0415 - comes with every provider SDK, not with the core package

    from texoflow.providers._connections import PerLoopTransport  # noqa: PLC0415 - uses httpx2

    names = tuple(strip_headers)

    async def strip(request: Any) -> None:
        for header in names:
            request.headers.pop(header, None)

    return httpx2.AsyncClient(
        timeout=timeout_s,
        follow_redirects=False,
        trust_env=False,
        transport=transport or PerLoopTransport(),
        event_hooks={"request": [strip]} if names else None,
    )


def refuse_env_headers(variable: str, provider: str) -> None:
    """The SDK would add headers from this variable to every request; Texo Flow does not."""
    if os.environ.get(variable):
        raise ProviderError(
            f"{variable} is set; the {provider} SDK would add its headers to every request.",
            f"Unset {variable}. Texo Flow never sends headers taken from the environment.",
        )


def missing_extra(kind: str, extra: str, package: str) -> ProviderError:
    return ProviderError(
        f"Provider kind '{kind}' needs the '{package}' package, which is not installed.",
        f'Install it with: pip install "texoflow[{extra}]"',
    )


_NAMED_FIELDS = frozenset(
    {
        "temperature", "max_tokens", "max_completion_tokens", "max_output_tokens",
        "reasoning_effort", "tools", "response_format", "text.format", "text.format.schema",
    }
)  # fmt: skip
"""Request fields an error may name: a fixed list, so nothing else a server says is repeated."""
_CONNECTION_ERRORS = frozenset({"ConnectError", "ReadError", "WriteError", "RemoteProtocolError"})


def provider_error(exc: Exception, provider: str, *, local: bool = False) -> ProviderError:
    """An SDK exception as a ProviderError: what happened, whether a retry can help, no secrets.

    Only the status code and the exception type are used; SDK messages can echo request details.
    """
    name = type(exc).__name__
    status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if not isinstance(status, int):
        status = None
    timeout = "Timeout" in name or "DeadlineExceeded" in name
    # The OpenAI and Anthropic SDKs wrap connection failures; Gemini's passes on httpx2's own.
    connection = "Connection" in name or name in _CONNECTION_ERRORS
    # Gemini answers 400 for a wrong key, and says so only in the details.
    wrong_key = status == 400 and "API_KEY_INVALID" in str(getattr(exc, "details", ""))
    if status in {401, 403} or wrong_key:
        return ProviderError(
            f"{provider} refused the API key ({status}).",
            "Check the key, then store it again with: texo secrets set <name>",
        )
    if status == 404:
        return ProviderError(
            f"{provider} does not know this model, or the address is wrong (404).",
            "Check the model name in texo.toml [models] and the provider's base_url.",
        )
    field = getattr(exc, "param", None)
    if status in {400, 422} and isinstance(field, str) and field in _NAMED_FIELDS:
        return ProviderError(
            f"{provider} rejected the request ({status}) because of its '{field}'.",
            "This model does not take that setting; try another model.",
        )
    if status in {400, 422}:
        return ProviderError(
            f"{provider} rejected the request ({status}, {name}).",
            "The model may not support tools or structured output; try another model.",
        )
    if timeout or connection or (status is not None and status in RETRYABLE_STATUS):
        what = (
            "timed out"
            if timeout
            else "could not be reached"
            if connection
            else f"answered {status}"
        )
        fix = (
            "Check that the model server on this computer is running (for Ollama: start the "
            "Ollama app or run 'ollama serve') and that base_url in texo.toml matches it."
            if local and connection
            else "Try again later, or give the step a retry setting."
        )
        return ProviderError(f"{provider} {what}.", fix, retryable=True)
    detail = f" ({status})" if status else ""
    return ProviderError(
        f"{provider} call failed: {name}{detail}.", "Try again, or check the provider."
    )


def not_an_answer(provider: str) -> ProviderError:
    """For a reply that says "all is well" but is not what this API answers, such as a web page."""
    return ProviderError(
        f"{provider} sent something that is not a model's answer.",
        "Check the provider's base_url in texo.toml: it may be the address of a web page. For "
        "servers that speak OpenAI's API it usually ends in /v1.",
    )


def parse_arguments(raw: str | dict[str, Any] | None, tool: str) -> dict[str, Any]:
    """Tool-call arguments sent by the model: JSON text, or an object from some servers."""
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, RecursionError):
        raise ProviderError(
            f"The model sent arguments for tool '{tool}' that are not valid JSON.",
            "This is usually a one-off; retry the node, or use a stronger model.",
            retryable=True,
        ) from None
    if value is None:  # what some servers send for a tool that takes nothing
        return {}
    if not isinstance(value, dict):
        raise ProviderError(
            f"The model sent arguments for tool '{tool}' that are not an object.",
            "Retry the node, or use a stronger model.",
            retryable=True,
        )
    return value


def strict_compatible(schema: dict[str, Any]) -> bool:
    """Whether OpenAI's strict mode accepts this schema.

    Strict mode needs every object to list all its properties as required and to forbid extra
    ones. Other schemas are still sent, unenforced, and checked by Texo Flow afterwards.
    """
    if schema.get("type") == "object":
        properties = schema.get("properties", {})
        if set(schema.get("required", [])) != set(properties):
            return False
        if schema.get("additionalProperties") is not False:
            return False
        return all(strict_compatible(p) for p in properties.values())
    if schema.get("type") == "array" and isinstance(schema.get("items"), dict):
        return strict_compatible(schema["items"])
    return True
