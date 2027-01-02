"""Keep secret values out of errors, logs, run history and results.

Every secret Texo Flow fetches is remembered here (in memory only), and ``redact`` replaces it
with ``[secret:<name>]`` wherever text leaves the runtime: exception messages, log records,
saved node results and ``RunResult``. Text that merely looks like a well-known key format
(``sk-...``, ``ghp_...``, ``AIza...``) is masked in errors and logs too, even if Texo Flow never
fetched it.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from urllib.parse import quote, quote_plus

from texoflow.security.hidden import visible

MIN_SECRET_LENGTH = 8
"""Shorter values are not redacted: masking '1234' everywhere would mangle ordinary text."""

_lock = threading.Lock()
_known: dict[str, str] = {}

_KEY_PATTERN = re.compile(
    # Not inside a word, but right after an escape such as \n (in JSON) or %3D (in a URL).
    r"(?:(?<![A-Za-z0-9])|(?<=\\[nrt])|(?<=%[0-9A-Fa-f]{2}))("
    r"sk-(?:ant-|proj-|live-|test-)?[A-Za-z0-9_\-]{16,}"
    r"|[spr]k_(?:live|test)_[A-Za-z0-9]{16,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|glpat-[A-Za-z0-9_\-]{16,}"
    r"|AIza[0-9A-Za-z_\-]{30,}|ya29\.[A-Za-z0-9_\-]{20,}|AQ\.[A-Za-z0-9_\-]{30,}"
    r"|xox[abpr]-[A-Za-z0-9\-]{10,}|xapp-[A-Za-z0-9\-]{10,}"
    r"|hf_[A-Za-z0-9]{20,}"
    r"|gsk_[A-Za-z0-9]{20,}"
    r"|r8_[A-Za-z0-9]{30,}|xai-[A-Za-z0-9]{40,}|pplx-[A-Za-z0-9]{30,}"
    r"|npm_[A-Za-z0-9]{30,}|pypi-[A-Za-z0-9_\-]{50,}"
    r"|(?:AKIA|ASIA)[0-9A-Z]{16}"
    r"|-----BEGIN [A-Z ]{0,20}PRIVATE KEY-----"
    r"(?:[\s\S]{0,8000}?-----END [A-Z ]{0,20}PRIVATE KEY-----)?"
    r")"
)


KEY_KINDS = (
    ("sk-ant-", "an Anthropic key"),
    ("sk-", "an OpenAI-style key"),
    ("github_pat_", "a GitHub token"),
    ("gh", "a GitHub token"),
    ("glpat-", "a GitLab token"),
    ("AIza", "a Google API key"),
    ("AQ.", "a Google API key"),
    ("ya29.", "a Google access token"),
    ("xox", "a Slack token"),
    ("xapp-", "a Slack token"),
    ("hf_", "a Hugging Face token"),
    ("gsk_", "a Groq key"),
    ("AKIA", "an AWS access key"),
    ("ASIA", "an AWS access key"),
    ("sk_", "a Stripe key"),
    ("pk_", "a Stripe key"),
    ("rk_", "a Stripe key"),
    ("r8_", "a Replicate key"),
    ("xai-", "an xAI key"),
    ("pplx-", "a Perplexity key"),
    ("npm_", "an npm token"),
    ("pypi-", "a PyPI token"),
    ("-----BEGIN", "a private key"),
)
"""How well-known keys begin. ``spec.common`` refuses the same ones as names of secrets."""
ANY_KEY = "an API key"
OWN_KEYS = {
    "openai_compat": "an OpenAI-style key",
    "anthropic": "an Anthropic key",
    "gemini": "a Google API key",
}
"""What the key of each kind of provider looks like at the provider's own address."""


def key_matches(text: str) -> list[str]:
    """Every substring of ``text`` that looks like a well-known API key or token."""
    return [m.group(1) for m in _KEY_PATTERN.finditer(text)]


def strings_in(value: Any) -> Iterator[str]:
    """Every string in a value, the names in mappings included."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            yield item
        elif isinstance(item, Mapping):
            stack.extend(item)
            stack.extend(item.values())
        elif isinstance(item, list | tuple):
            stack.extend(item)


def written_key(value: Any) -> str | None:
    """What kind of key is written somewhere in ``value`` ("an OpenAI-style key"), if any."""
    # A digit tells a key from words with hyphens.
    keys = (k for text in strings_in(value) for k in key_matches(text) if re.search(r"\d", k))
    return next(map(key_kind, keys), None)


def key_kind(key: str) -> str:
    """What a key looks like ("an OpenAI-style key"), safe to show: never the key itself."""
    return next((kind for prefix, kind in KEY_KINDS if key.startswith(prefix)), ANY_KEY)


def remember(name: str, value: str) -> None:
    """Record a secret value so it is masked from now on, also as part of a URL or of JSON."""
    if len(value) >= MIN_SECRET_LENGTH:
        with _lock:
            _known[value] = name
            for spelling in _spellings(value):
                _known.setdefault(spelling, name)


def _spellings(value: str) -> set[str]:
    """How libraries write ``value`` in the URLs and JSON that end up in their error messages."""
    in_json = {json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1]}
    return {
        quote(value),
        quote(value, safe=""),
        quote_plus(value),
        *in_json,
        *(text.replace("/", "\\/") for text in in_json),
    }


def forget_all() -> None:  # used by tests
    with _lock:
        _known.clear()


def redact(text: str) -> str:
    """``text`` with every known secret and anything key-shaped masked."""
    if not text:
        return text
    return _KEY_PATTERN.sub("[redacted]", _masked_text(text, _longest_first()))


def redact_value(value: Any) -> Any:
    """A copy of a JSON value with known secrets masked inside every string."""
    known = _longest_first()
    return _masked(value, known) if known else value


def _longest_first() -> list[tuple[str, str]]:
    """The known secrets with their names. A long one may hold a shorter one, so it goes first."""
    with _lock:
        return sorted(_known.items(), key=lambda kv: len(kv[0]), reverse=True)


def _masked(value: Any, known: list[tuple[str, str]]) -> Any:
    if isinstance(value, str):
        return _masked_text(value, known)
    if isinstance(value, Mapping):
        return {
            (_masked_text(k, known) if isinstance(k, str) else k): _masked(v, known)
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [_masked(v, known) for v in value]
    return value


def _masked_text(text: str, known: list[tuple[str, str]]) -> str:
    if len(text) < MIN_SECRET_LENGTH:  # nothing shorter is known: most names of fields end here
        return text
    for value, name in known:
        if value in text:
            text = text.replace(value, f"[secret:{name}]")
    return text


class RedactingFilter(logging.Filter):
    """Masks secrets in every record logged through the ``texoflow`` logger.

    Hidden characters are written as codes: a path chosen by a model could otherwise clear the
    terminal or rewrite the text around an approval.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """Rewrite a record as one line without secrets. It is always kept."""
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - a malformed record is kept, but masked too
            message = f"{record.msg!s} {record.args!r}"
        if record.exc_info and record.exc_info[1] is not None:
            record.exc_text = visible(redact(logging.Formatter().formatException(record.exc_info)))
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = visible(redact(record.exc_text))
        if record.stack_info:
            record.stack_info = visible(redact(record.stack_info))
        # One record is one line: the rest of it could pass for something Texo Flow says.
        record.msg = visible(redact(message)).replace("\n", "[U+000A]")
        record.args = None
        return True


_quiet: ContextVar[bool] = ContextVar("texoflow_quiet", default=False)


class _QuietFilter(logging.Filter):
    """Drops what libraries log about work done inside ``unlogged``."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not _quiet.get()


_QUIET_FILTER = _QuietFilter()


@contextmanager
def unlogged_request() -> Iterator[None]:
    """httpx logs every address in full; the query of ours may hold a key or private data.

    Only requests made in here are left out: an app keeps its own log lines.
    """
    with unlogged("httpx"):
        yield


@contextmanager
def unlogged(*libraries: str) -> Iterator[None]:
    """Nothing that these libraries log in here is written anywhere."""
    for name in list(logging.root.manager.loggerDict):
        # The filter of a logger does not count for the loggers below it.
        if name in libraries or name.startswith(tuple(f"{library}." for library in libraries)):
            logging.getLogger(name).addFilter(_QUIET_FILTER)  # adding it twice changes nothing
    before = _quiet.set(True)
    try:
        yield
    finally:
        _quiet.reset(before)


def install() -> logging.Logger:
    """The ``texoflow`` logger, with the filter attached (once).

    Logger filters do not apply to records from child loggers, so every Texo Flow module logs
    through this one logger (``from texoflow.security.redact import log``); a test enforces it.
    """
    logger = logging.getLogger("texoflow")
    if not any(isinstance(f, RedactingFilter) for f in logger.filters):
        logger.addFilter(RedactingFilter())
    return logger


log = install()
