"""What a model call cost, from the bundled price table (``models.toml``) and ``texo.toml``.

Used when a provider does not report a cost. Unknown models are charged the highest price in
the table, so a cost limit keeps applying (for a model dearer still, add it under [prices]);
a local server (``localhost``, ``127.0.0.1``, ``::1``) without a key costs nothing.
"""

from __future__ import annotations

import ipaddress
import re
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date
from functools import cache
from importlib import resources
from typing import Any
from urllib.parse import urlsplit

from texoflow.providers.base import Usage
from texoflow.security.redact import log

PER_TOKENS = 1_000_000
CACHE_WRITE = 1.25
"""What input costs that a provider writes to its cache for some minutes, in times the normal
price. OpenAI (from GPT-5.6), Anthropic and Google (Gemini 4) all ask for this much."""


@dataclass(frozen=True)
class Price:
    """US dollars per million input and output tokens.

    Some models cost more for long prompts: above ``long_from`` input tokens the whole call is
    charged at ``long_input`` and ``long_output``, and what was cached rises with the input.
    """

    input: float
    output: float
    long_from: int | None = None
    long_input: float = 0.0
    long_output: float = 0.0
    cached: float | None = None
    """Input read from the provider's cache. None: not known, so it is charged like any other."""

    def cost(self, usage: Usage) -> float:
        long = self.long_from is not None and usage.input_tokens > self.long_from
        per_input = self.long_input if long else self.input
        per_output = self.long_output if long else self.output
        read, written = usage.cached_tokens, usage.cache_write_tokens
        # Parts that are more than the whole cannot be right: then nothing counts as cheap.
        rest = usage.input_tokens - read - written
        if rest < 0:
            read, rest = 0, usage.input_tokens
        per_read = per_input
        if self.cached is not None and self.input:
            per_read = per_input * self.cached / self.input
        paid = rest * per_input + read * per_read + written * per_input * CACHE_WRITE
        return (paid + usage.output_tokens * per_output) / PER_TOKENS


FREE = Price(0.0, 0.0)


@dataclass(frozen=True)
class Priced:
    """The price of a model, and whether it is really known."""

    price: Price
    known: bool
    """False when the model is not in any table and the highest price was used."""


@cache
def _table() -> dict[str, Any]:
    text = resources.files("texoflow.providers").joinpath("models.toml").read_text("utf-8")
    return tomllib.loads(text)


@cache
def bundled() -> dict[str, dict[str, Price]]:
    """The bundled table, by provider kind."""
    table: dict[str, dict[str, Price]] = {}
    for kind, models in _table().items():
        if isinstance(models, dict):
            table[kind] = {name: _price(row) for name, row in models.items()}
    return table


def _price(row: Mapping[str, Any]) -> Price:
    cached = row.get("cached")
    price = Price(
        float(row["input"]),
        float(row["output"]),
        cached=None if cached is None else float(cached),
    )
    if "long" not in row:
        return price
    long = row["long"]
    return replace(
        price,
        long_from=int(long["from"]),
        long_input=float(long["input"]),
        long_output=float(long["output"]),
    )


def _highest(prices: Iterable[Price]) -> Price:
    """At least as dear as every one of ``prices``, for short and for long prompts.

    Cached input gets no lower price: how much lower is not known.
    """
    known = list(prices)
    return Price(
        max(p.input for p in known),
        max(p.output for p in known),
        min((p.long_from for p in known if p.long_from is not None), default=None),
        max(max(p.input, p.long_input) for p in known),
        max(max(p.output, p.long_output) for p in known),
    )


def as_of() -> str:
    """The day on which the bundled prices were last compared with the providers' pages."""
    return str(_table().get("as_of", "unknown"))


@dataclass(frozen=True)
class Ending:
    """The day on which a vendor shuts a model down, and the model it suggests instead."""

    day: date
    successor: str


def ending(kind: str, model: str) -> Ending | None:
    """When this model ends at its own vendor, if that is known. A gateway may keep it longer."""
    rows = {name: row for name, row in _table().get(kind, {}).items() if "ends" in row}
    row = rows.get(model) or rows.get(base_name(model))
    return Ending(row["ends"], str(row["next"])) if row else None


def is_local(base_url: str | None) -> bool:
    """Whether a provider runs on this computer (its calls cost nothing)."""
    if not base_url:
        return False
    host = (urlsplit(base_url).hostname or "").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


_SNAPSHOT = re.compile(
    r"-(?:\d{4}-\d{2}-\d{2}|\d{8}|\d{3}|\d{2}-\d{4}|latest"
    r"|(?:preview|exp)(?:-\d{2}-\d{2,4})?)$"
)
"""Suffixes that name a snapshot of the same model: -2025-04-14, -20251001, -001, -latest.

Anything else (-pro, -audio-preview, -deep-research) may be a different, dearer model."""


def base_name(model: str) -> str:
    """The model a snapshot name stands for: ``gpt-5.4-2026-03-05`` is ``gpt-5.4``."""
    return _SNAPSHOT.sub("", model)


def _match(models: Mapping[str, Price], model: str) -> Price | None:
    if model in models:
        return models[model]
    best = ""
    for name in models:
        if model.startswith(name) and _SNAPSHOT.fullmatch(model[len(name) :]):
            best = max(best, name, key=len)
    return models[best] if best else None


def price_for(
    kind: str,
    provider: str,
    model: str,
    overrides: Mapping[str, Price] | None = None,
) -> Priced:
    """The price of ``model`` on ``provider`` (a name from texo.toml) of type ``kind``."""
    if overrides:
        override = overrides.get(f"{provider}:{model}") or _match(
            {k.split(":", 1)[1]: v for k, v in overrides.items() if k.startswith(provider + ":")},
            model,
        )
        if override is not None:
            return Priced(override, known=True)
    table = bundled()
    known = _match(table.get(kind, {}), model)
    if known is not None:
        return Priced(known, known=True)
    # Not just this kind's table: an openai_compat gateway (OpenRouter...) serves every vendor.
    highest = _highest(p for t in table.values() for p in t.values())
    _warn_unknown(provider, model)
    return Priced(highest, known=False)


@cache
def _warn_unknown(provider: str, model: str) -> None:
    log.warning(
        "texoflow: no price known for %s:%s; charging the highest known price so cost limits "
        "still hold. Add it under [prices] in texo.toml.",
        provider,
        model,
    )
