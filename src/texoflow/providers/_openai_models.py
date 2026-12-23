"""What OpenAI's models accept on Chat Completions, the API ``openai_compat`` uses.

From OpenAI's model pages and migration guides, checked on 2026-12-23:
https://developers.openai.com/api/docs/guides/latest-model/gpt-6-astra.md and
https://developers.openai.com/api/docs/guides/migrate-to-responses

Names only, and no SDK import: the compiler asks here too.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from texoflow.providers._sdk import DEFAULT_URLS
from texoflow.providers.pricing import base_name

_GPT = re.compile(r"(?:ft:)?gpt-(\d+)(?:\.(\d+))?(?![\w.])(.*)", re.DOTALL)
_O_SERIES = re.compile(r"(?:ft:)?o\d+(?![\w.])")

NO_TOOLS = frozenset(
    {
        "gpt-6-astra", "gpt-6.2-astra", "gpt-6.3-astra",
        "gpt-6.1-sol", "gpt-6.2-sol", "gpt-6.1-terra",
    }
)  # fmt: skip
"""Models that take tools only through OpenAI's Responses API."""
TOOLS_WITHOUT_REASONING = frozenset(
    {"gpt-5.5", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna", "gpt-6-sol", "gpt-6-luna"}
)
"""Models that take tools here only with ``reasoning_effort: "none"``."""
TOOL_MODELS = "gpt-6-luna, gpt-6-sol or gpt-5.4"
"""What to suggest instead of a model in ``NO_TOOLS``."""


def is_openai(base_url: str | None) -> bool:
    """Whether an ``openai_compat`` provider is OpenAI itself, not a server that speaks like it."""
    home = urlsplit(DEFAULT_URLS["openai_compat"]).hostname
    return not base_url or urlsplit(base_url).hostname == home


def takes_temperature(model: str) -> bool:
    """Whether a model accepts ``temperature``: OpenAI's reasoning models answer 400 to it.

    GPT-5.1 to 5.4 do not reason unless asked to, so they take it. Gateways put the vendor first
    (``openai/gpt-6-luna``). Any other name, like a local model's, is assumed to take it.
    """
    name = model.rsplit("/", 1)[-1].lower()
    if _O_SERIES.match(name):
        return False
    found = _GPT.match(name)
    if found is None:
        return True
    version = (int(found[1]), int(found[2] or 0))
    if version < (5, 0) or found[3].startswith("-chat"):
        return True
    reasons_always = found[3].startswith(("-pro", "-codex"))
    return (5, 1) <= version <= (5, 4) and not reasons_always


def tools_refused(model: str) -> bool:
    return base_name(model) in NO_TOOLS


def tool_effort(model: str) -> str | None:
    """The ``reasoning_effort`` a request with tools must carry, if any."""
    return "none" if base_name(model) in TOOLS_WITHOUT_REASONING else None


__all__ = ["TOOL_MODELS", "is_openai", "takes_temperature", "tool_effort", "tools_refused"]
