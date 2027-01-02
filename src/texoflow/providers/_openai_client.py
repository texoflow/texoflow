"""The connection to OpenAI's SDK, shared by the adapters for its two APIs."""

from __future__ import annotations

from typing import Any

from texoflow.providers._openai_models import is_openai
from texoflow.providers._sdk import (
    DEFAULT_URLS,
    NO_KEY,
    OwnsClient,
    missing_extra,
    refuse_env_headers,
    safe_client,
)

DEFAULT_URL = DEFAULT_URLS["openai_compat"]


class OpenAIClient(OwnsClient):
    """Everything about a provider but how it asks. Retries are left to Texo Flow's executor."""

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str | None = None,
        timeout_s: float = 120.0,
        name: str = "openai",
        http_client: Any = None,
    ) -> None:
        try:
            import openai  # noqa: PLC0415 - an optional extra, imported only when used
        except ImportError:
            raise missing_extra("openai_compat", "openai", "openai") from None
        self.name = name
        self.base_url = base_url
        self._errors: tuple[type[Exception], ...] = (openai.OpenAIError,)
        refuse_env_headers("OPENAI_CUSTOM_HEADERS", name)
        address = base_url or DEFAULT_URL  # explicit, so OPENAI_BASE_URL is never used
        # OPENAI_ORG_ID / OPENAI_PROJECT_ID are read by the SDK; only OpenAI itself gets them.
        self._is_openai = is_openai(base_url)
        self._owned = (
            None
            if http_client
            else safe_client(
                timeout_s,
                strip_headers=() if self._is_openai else ("openai-organization", "openai-project"),
            )
        )
        self._client = openai.AsyncOpenAI(
            api_key=api_key or NO_KEY,
            base_url=address,
            timeout=timeout_s,
            max_retries=0,
            http_client=http_client or self._owned,
        )

    def __repr__(self) -> str:  # never shows the key
        return f"{type(self).__name__}(name={self.name!r}, base_url={self.base_url!r})"


__all__ = ["DEFAULT_URL", "OpenAIClient"]
