"""``[mcp.*]`` in ``texo.toml``: how a server is started or reached.

Nothing here runs or reads anything. A setting that could change what is started without showing
it, or that holds a key, is refused when the file is read.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import PurePosixPath
from urllib.parse import parse_qsl, urlsplit

from pydantic import Field, field_validator, model_validator

from texoflow.mcp.command import (
    PLACE,
    PROJECT,
    PYTHON,
    check_command,
    check_env_name,
    holds_credentials,
    is_code,
    is_on_network,
    is_plain_place,
    needs_secret,
    program_name,
    script_of,
)
from texoflow.providers.pricing import is_local
from texoflow.security.redact import written_key
from texoflow.spec.common import SECRET_PREFIX, SpecModel, check_secret_name

MAX_SERVERS = 20
DEFAULT_TIMEOUT_S = 60.0
_HEADER = re.compile(r"[A-Za-z][A-Za-z0-9-]{0,63}", re.ASCII)
_TAKEN = frozenset(
    {"connection", "cookie", "host", "keep-alive", "origin", "referer", "te", "trailer", "upgrade"}
)
_TAKEN_PREFIXES = ("accept", "content-", "last-event", "mcp-", "proxy-", "transfer-", "user-agent")
"""Headers with a meaning of their own; the token may not take their place."""
_HOST = re.compile(r"[A-Za-z0-9.-]+", re.ASCII)


class McpConfig(SpecModel):
    """One MCP server: a program on this computer (``command``) or a service (``url``)."""

    command: list[str] | None = None
    url: str | None = None
    env: dict[str, str] = Field(default_factory=dict)
    """Settings for the program. A value ``secret:<name>`` comes from the keychain."""
    token: str | None = None
    """``secret:<name>``, sent to ``url`` with every request."""
    token_header: str | None = None
    """For a service that wants the token alone in a header of its own, like ``X-Api-Key``."""
    timeout_s: float = Field(default=DEFAULT_TIMEOUT_S, ge=1, le=600)
    """How long one call may take."""
    data: list[str] = Field(default_factory=list)
    """Files and folders the server only reads or writes, never runs: changes in them do not ask
    for trust again."""

    @field_validator("command")
    @classmethod
    def _command(cls, value: list[str] | None) -> list[str] | None:
        if value is not None:
            check_command(value)
            _no_key(value, "command")
        return value

    @field_validator("url")
    @classmethod
    def _address(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parts = urlsplit(value)
        if parts.scheme not in {"https", "http"} or not value.isascii() or not value.isprintable():
            raise ValueError("url must be a full address, like https://mcp.example.com/mcp")
        if parts.username is not None or parts.password is not None:
            raise ValueError('url must not hold a name or password; use token = "secret:<name>"')
        if not _HOST.fullmatch(parts.hostname or ""):
            raise ValueError(
                "url needs a plain host name or address, like https://mcp.example.com/mcp; write "
                "a name with other letters in its xn-- form"
            )
        if parts.fragment or "#" in value:
            raise ValueError("url must not have a part after '#'; remove it")
        if parts.scheme == "http" and not is_local(value):
            raise ValueError(
                "url uses plain http://, which anybody on the way can read and change; use "
                "https:// (http:// is only for a server on this computer)"
            )
        if any(needs_secret(name) for name, _ in parse_qsl(parts.query, keep_blank_values=True)):
            raise ValueError('url holds a key or token; use token = "secret:<name>" instead')
        _no_key(value, "url")
        return value

    @field_validator("env")
    @classmethod
    def _environment(cls, value: dict[str, str]) -> dict[str, str]:
        seen: set[str] = set()
        for name, text in value.items():
            check_env_name(name)
            if name.upper() in seen:
                raise ValueError(f"env sets {name} twice, in different letters; keep one of them")
            seen.add(name.upper())
            if text.startswith(SECRET_PREFIX):
                check_secret_name(text.removeprefix(SECRET_PREFIX))
                continue
            if needs_secret(name) or holds_credentials(text) or written_key(text):
                raise ValueError(
                    f'env writes the value of {name} down; write {name} = "secret:<name>" and '
                    "store the value with: texo secrets set <name>"
                )
            if not text.isprintable():
                raise ValueError(f"env gives {name} characters that do not show; remove them")
            if is_on_network(text):
                raise ValueError(
                    f"env gives {name} a place on another computer; copy what is there to this one"
                )
            if PROJECT in text and not PLACE.fullmatch(text):
                raise ValueError(
                    f"env gives {name} {PROJECT} in the middle; start the path with it"
                )
            if ".." in PurePosixPath(text.replace("\\", "/")).parts or not is_plain_place(text):
                raise ValueError(
                    f"env gives {name} a path with '.', '..' or '//'; write it without"
                )
        return value

    @field_validator("token")
    @classmethod
    def _token(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.startswith(SECRET_PREFIX):
            raise ValueError(
                'token must name a stored secret, like "secret:tracker", never hold the token; '
                "store it with: texo secrets set tracker"
            )
        check_secret_name(value.removeprefix(SECRET_PREFIX))
        return value

    @field_validator("token_header")
    @classmethod
    def _header(cls, value: str | None) -> str | None:
        if value is not None and (
            not _HEADER.fullmatch(value)
            or value.lower() in _TAKEN
            or value.lower().startswith(_TAKEN_PREFIXES)
        ):
            raise ValueError("token_header must be the name of a header for keys, like X-Api-Key")
        return value

    @field_validator("data")
    @classmethod
    def _data(cls, value: list[str]) -> list[str]:
        for place in value:
            if not PLACE.fullmatch(place) or place[0] == "-" or not is_plain_place(place):
                raise ValueError(
                    f'data must name files or folders of the project, like "{PROJECT}/notes.db"'
                )
            if is_code(place):
                raise ValueError(
                    f"data names '{place}', which is code; changed code is asked about"
                )
        return [place.removesuffix("/") for place in value]

    @model_validator(mode="after")
    def _one_kind(self) -> McpConfig:
        if (self.command is None) == (self.url is None):
            raise ValueError(
                "needs either command (a program on this computer) or url (a service), not both"
            )
        if self.url is not None and (self.env or self.data):
            raise ValueError("env and data are for a program on this computer; remove them")
        if self.command is not None and (self.token or self.token_header):
            raise ValueError(
                "token is for a service with a url; give a program its key in env, as "
                '"secret:<name>"'
            )
        if self.token_header and not self.token:
            raise ValueError('token_header needs token = "secret:<name>" beside it')
        script = script_of(self.command) if self.command else None
        if self.command and script is not None and self.command[script] in self.data:
            raise ValueError("data names the script itself; changed code is asked about")
        return self

    @property
    def secrets(self) -> tuple[str, ...]:
        """The names of the stored secrets this server is given."""
        named = [self.token, *self.env.values()]
        found = [n.removeprefix(SECRET_PREFIX) for n in named if n and n.startswith(SECRET_PREFIX)]
        return tuple(dict.fromkeys(found))

    @property
    def host(self) -> str | None:
        """The host of ``url``."""
        return urlsplit(self.url).hostname if self.url else None

    def places(self) -> Iterator[tuple[int | str, str]]:
        """Each ``{project}/...`` in the command (by position) and in env (by name)."""
        parts: list[tuple[int | str, str]] = [*enumerate(self.command or []), *self.env.items()]
        for where, text in parts:
            found = PLACE.fullmatch(text)
            if found:
                yield where, text[len(found["flag"] or "") :].removesuffix("/")

    def describe(self) -> str:
        """In a few words: ``npx, a program on this computer`` or the service's host."""
        if self.command:
            own = self.command[0] == PYTHON
            name = "Python" if own else program_name(self.command[0])
            return f"{name}, a program on this computer"
        return f"{self.host}, a service"


def _no_key(value: object, where: str) -> None:
    kind = written_key(value)
    if kind is not None:
        raise ValueError(
            f"{where} holds what looks like {kind}; take it out, replace it at its provider, and "
            'name the new one as "secret:<name>"'
        )


__all__ = ["DEFAULT_TIMEOUT_S", "MAX_SERVERS", "McpConfig"]
