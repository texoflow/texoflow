"""Keep secret values out of errors, logs, run history and results.

Every secret Texo Flow fetches is remembered here (in memory only), and ``redact`` replaces it
with ``[secret:<name>]`` wherever text leaves the runtime: exception messages, log records,
saved node results and ``RunResult``. Text that merely looks like a well-known key format
(``sk-...``, ``ghp_...``, ``AIza...``) is masked in errors and logs too, even if Texo Flow never
fetched it.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Mapping
from typing import Any

MIN_SECRET_LENGTH = 8
"""Shorter values are not redacted: masking '1234' everywhere would mangle ordinary text."""

_lock = threading.Lock()
_known: dict[str, str] = {}

_KEY_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])("
    r"sk-(?:ant-|proj-|live-|test-)?[A-Za-z0-9_\-]{16,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|AIza[0-9A-Za-z_\-]{30,}"
    r"|xox[abpr]-[A-Za-z0-9\-]{10,}"
    r"|hf_[A-Za-z0-9]{20,}"
    r"|gsk_[A-Za-z0-9]{20,}"
    r"|AKIA[0-9A-Z]{16}"
    r")"
)


_KINDS = (
    ("sk-ant-", "an Anthropic key"),
    ("sk-", "an OpenAI-style key"),
    ("github_pat_", "a GitHub token"),
    ("gh", "a GitHub token"),
    ("AIza", "a Google API key"),
    ("xox", "a Slack token"),
    ("hf_", "a Hugging Face token"),
    ("gsk_", "a Groq key"),
    ("AKIA", "an AWS access key"),
)


def key_matches(text: str) -> list[str]:
    """Every substring of ``text`` that looks like a well-known API key or token."""
    return [m.group(1) for m in _KEY_PATTERN.finditer(text)]


def key_kind(key: str) -> str:
    """What a key looks like ("an OpenAI-style key"), safe to show: never the key itself."""
    return next((kind for prefix, kind in _KINDS if key.startswith(prefix)), "an API key")


def remember(name: str, value: str) -> None:
    """Record a secret value so it is masked from now on."""
    if len(value) >= MIN_SECRET_LENGTH:
        with _lock:
            _known[value] = name


def forget_all() -> None:  # used by tests
    with _lock:
        _known.clear()


def redact(text: str) -> str:
    """``text`` with every known secret and anything key-shaped masked."""
    if not text:
        return text
    with _lock:
        known = sorted(_known.items(), key=lambda kv: len(kv[0]), reverse=True)
    for value, name in known:
        if value in text:
            text = text.replace(value, f"[secret:{name}]")
    return _KEY_PATTERN.sub("[redacted]", text)


def redact_value(value: Any) -> Any:
    """A copy of a JSON value with known secrets masked inside every string."""
    with _lock:
        if not _known:
            return value
    if isinstance(value, str):
        return _redact_known(value)
    if isinstance(value, Mapping):
        return {
            (_redact_known(k) if isinstance(k, str) else k): redact_value(v)
            for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [redact_value(v) for v in value]
    return value


def _redact_known(text: str) -> str:
    with _lock:
        known = sorted(_known.items(), key=lambda kv: len(kv[0]), reverse=True)
    for value, name in known:
        if value in text:
            text = text.replace(value, f"[secret:{name}]")
    return text


class RedactingFilter(logging.Filter):
    """Masks secrets in every record logged through the ``texoflow`` logger."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - a malformed record is kept, but masked too
            message = f"{record.msg!s} {record.args!r}"
        if record.exc_info and record.exc_info[1] is not None:
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        elif record.exc_text:
            record.exc_text = redact(record.exc_text)
        if record.stack_info:
            record.stack_info = redact(record.stack_info)
        record.msg, record.args = redact(message), None
        return True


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
