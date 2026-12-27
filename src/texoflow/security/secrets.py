"""The only way Texo Flow reads or stores secrets: by name, in the OS keychain (via ``keyring``).

Flows and ``texo.toml`` hold secret *names* only. Values are fetched when a call needs them,
remembered for redaction, and never logged, printed, returned in results or saved in run history.

For CI, where there is no keychain, set ``TEXO_ALLOW_ENV_SECRETS=1``: secrets are then also read
from environment variables named ``TEXO_SECRET_<NAME>`` (for ``openai``: ``TEXO_SECRET_OPENAI``),
or from a ``.env`` file in the project folder with the same names.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

from texoflow.errors import RunError
from texoflow.security.permissions import denied
from texoflow.security.redact import ANY_KEY, remember
from texoflow.spec.common import check_host, check_secret_name

SERVICE = "texoflow"
INDEX_ENTRY = "__texoflow_index__"
"""A keychain entry listing the names (never the values) stored by Texo Flow."""
ENV_SWITCH = "TEXO_ALLOW_ENV_SECRETS"
ENV_PREFIX = "TEXO_SECRET_"
_ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")

SecretSource = Callable[[str], str | None]
"""Looks up a secret by name; None when it is not stored."""


class SecretMissing(RunError):  # noqa: N818 - reads naturally at the raise site
    """A secret a run needs is not stored."""

    def __init__(self, name: str, host: str | None = None) -> None:
        super().__init__(
            f"Secret '{name}' is not stored on this computer.",
            f"Store it with: texo secrets set {name}" + (f" --host {host}" if host else ""),
            code="secret_missing",
        )


def env_name(name: str) -> str:
    """The environment variable for a secret: ``openai`` -> ``TEXO_SECRET_OPENAI``."""
    return ENV_PREFIX + re.sub(r"[^A-Za-z0-9]", "_", name).upper()


def _keyring_error(exc: Exception) -> RunError:
    return RunError(
        f"The system keychain could not be used ({type(exc).__name__}).",
        "Check that a keychain is available (on Linux: Secret Service). In CI, set "
        f"{ENV_SWITCH}=1 and provide {ENV_PREFIX}<NAME> variables instead.",
        code="keychain",
    )


def keychain(name: str) -> str | None:
    """Read one secret from the OS keychain."""
    import keyring  # noqa: PLC0415 - imported lazily (keeps 'import texoflow' fast)
    from keyring.errors import KeyringError  # noqa: PLC0415

    try:
        return keyring.get_password(SERVICE, name)
    except KeyringError as exc:
        raise _keyring_error(exc) from None


def _read_dotenv(path: Path) -> dict[str, str]:
    """``NAME=value`` lines; quotes are stripped; nothing is expanded or executed."""
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _ENV_LINE.match(line)
        if match:
            value = match.group(2)
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            values[match.group(1)] = value
    return values


def env_allowed() -> bool:
    """Whether secrets may come from the environment (``TEXO_ALLOW_ENV_SECRETS=1``, for CI)."""
    return os.environ.get(ENV_SWITCH) == "1"


_ENV_SAFE_NAME = re.compile(r"^[a-z0-9_]+$")


class DefaultSource:
    """The keychain, plus environment variables and ``.env`` when ``TEXO_ALLOW_ENV_SECRETS=1``.

    Remembers which secrets came from the keychain: those may only be sent to the hosts they
    were stored for (see ``check_destination`` and ``check_host_for``).
    """

    def __init__(self, project_root: Path | None = None) -> None:
        self.project_root = project_root
        self._from_keychain: set[str] = set()

    def __repr__(self) -> str:
        return f"DefaultSource(env_allowed={env_allowed()})"

    def from_keychain(self, name: str) -> bool:
        """Whether the value that was given came from the keychain, and is bound to its hosts."""
        return name in self._from_keychain

    def from_environment(self, name: str) -> bool:
        """Whether the operator (CI) gives this secret, so no keychain value is involved."""
        return env_allowed() and not self.from_keychain(name) and bool(self._from_env(name))

    def __call__(self, name: str) -> str | None:
        if env_allowed():
            value = self._from_env(name)
            if value:
                return value
        try:
            value = keychain(name)
        except RunError:
            if env_allowed():
                return None  # CI without a keychain: a missing variable is just missing
            raise
        if value:
            self._from_keychain.add(name)
        return value

    def _from_env(self, name: str) -> str | None:
        """A key from ``TEXO_SECRET_<NAME>``, or the project's ``.env`` if allowed."""
        if not _ENV_SAFE_NAME.fullmatch(name):
            # 'open-ai', 'open.ai' and 'Open_AI' would all share TEXO_SECRET_OPEN_AI.
            raise RunError(
                f"Secret '{name}' cannot be read from the environment: only names made of "
                "lowercase letters, digits and '_' map to one variable each.",
                f"Rename the secret (for example '{re.sub(r'[^a-z0-9]', '_', name.lower())}').",
                code="bad_secret_name",
            )
        key = env_name(name)
        if os.environ.get(key):
            return os.environ[key]
        if self.project_root is not None:
            return _read_dotenv(self.project_root / ".env").get(key) or None
        return None


def default_source(project_root: Path | None = None) -> DefaultSource:
    """Where secrets come from when the program gives none itself."""
    return DefaultSource(project_root)


def source_from(
    secrets: Mapping[str, str] | SecretSource | None, project_root: Path | None = None
) -> SecretSource:
    """Accept a mapping (tests), a function, or None for the default (keychain) source."""
    if secrets is None:
        return default_source(project_root)
    if isinstance(secrets, Mapping):
        values = dict(secrets)
        return values.get
    return secrets


def check_name(name: str) -> None:
    """Refuse a bad secret name (or a key pasted as one) with a RunError that hides it."""
    try:
        check_secret_name(name)
    except ValueError as exc:
        raise RunError(
            f"Not a usable secret name: {exc}.",
            "Use a short name such as 'openai'; the key itself is typed at the hidden prompt.",
            code="bad_secret_name",
        ) from None


def fetch(source: SecretSource, name: str) -> str:
    """Read a secret through ``source`` and remember it for redaction."""
    check_name(name)
    value = source(name)
    if not value:
        raise SecretMissing(name)
    remember(name, value)
    return value


class Secrets:
    """Secrets a run may use: only names the flow declared, fetched on demand."""

    def __init__(self, source: SecretSource, allowed: frozenset[str]) -> None:
        self._source = source
        self._allowed = allowed

    def get(self, name: str) -> str:
        """The value, for a tool that asked for it. To put it in a request, use ``get_for``."""
        self._check_declared(name)
        return fetch(self._source, name)

    def get_for(self, name: str, host: str, *, local: bool = False, node: str | None = None) -> str:
        """The value, to send to ``host``; refused, before it is read, if it may not go there."""
        self._check_declared(name)
        self.check_host(name, host, local=local, node=node)
        return fetch(self._source, name)

    def check_host(
        self, name: str, host: str, *, local: bool = False, node: str | None = None, why: str = ""
    ) -> None:
        """Raise unless this secret may be sent to ``host`` (see ``check_host_for``)."""
        check_host_for(self._source, name, host, local=local, node=node, why=why)

    def _check_declared(self, name: str) -> None:
        check_name(name)
        if name not in self._allowed:
            denied(
                f"Secret '{name}' is not declared by this flow.",
                f"Add '{name}' to permissions.secrets.",
                None,
            )

    def __repr__(self) -> str:
        return f"Secrets(allowed={sorted(self._allowed)})"


# ----------------------------------------------------------- managing stored secrets


def _index() -> dict[str, list[str]]:
    """Stored names, each with the extra hosts its value may be sent to."""
    raw = keychain(INDEX_ENTRY)
    try:
        data = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        data = {}
    if isinstance(data, list):  # the first format: names only
        data = {n: [] for n in data}
    if not isinstance(data, dict):
        return {}
    return {
        name: sorted({h for h in hosts if isinstance(h, str)})
        for name, hosts in sorted(data.items())
        if isinstance(name, str) and isinstance(hosts, list)
    }


def _save_index(index: Mapping[str, list[str]]) -> None:
    import keyring  # noqa: PLC0415
    from keyring.errors import KeyringError  # noqa: PLC0415

    data = {name: sorted(set(hosts)) for name, hosts in sorted(index.items())}
    try:
        keyring.set_password(SERVICE, INDEX_ENTRY, json.dumps(data))
    except KeyringError as exc:
        raise _keyring_error(exc) from None


def _check_bound_host(host: str) -> str:
    """One exact host, to which a key may be bound."""
    try:
        checked = check_host(host)
    except ValueError as exc:
        raise RunError(f"Not a usable host: {exc}.", "Give one host, like api.groq.com.") from None
    if checked.startswith("*."):
        raise RunError(
            f"'{host}' is a pattern; a key is bound to exact hosts only.",
            "Name each host, like api.groq.com.",
            code="bad_host",
        )
    return checked


def set_secret(name: str, value: str, hosts: Iterable[str] = ()) -> None:
    """Store a secret in the OS keychain (replacing any earlier value).

    ``hosts`` are servers, besides the provider's own, that this key may be sent to.
    """
    import keyring  # noqa: PLC0415
    from keyring.errors import KeyringError  # noqa: PLC0415

    check_name(name)
    bound = [_check_bound_host(h) for h in hosts]
    if not value or value != value.strip():
        raise RunError(
            "The secret is empty or has spaces at either end.",
            "Paste the key again, without extra spaces or new lines.",
            code="bad_secret",
        )
    remember(name, value)
    try:
        keyring.set_password(SERVICE, name, value)
    except KeyringError as exc:
        raise _keyring_error(exc) from None
    index = _index()
    index[name] = [*index.get(name, []), *bound]
    _save_index(index)


def allow_host(name: str, host: str) -> None:
    """Let a stored key be sent to one more host."""
    check_name(name)
    checked = _check_bound_host(host)
    if not keychain(name):
        raise SecretMissing(name)
    index = _index()
    index[name] = [*index.get(name, []), checked]
    _save_index(index)


def allowed_hosts(name: str) -> frozenset[str]:
    """Extra hosts a stored key may be sent to (its provider's own host is always allowed)."""
    return frozenset(_index().get(name, []))


def _plain_host(host: str) -> str:
    """The spelling hosts are stored in: ``API.Example.com.`` is ``api.example.com``."""
    return host.lower().rstrip(".")


def check_host_for(
    source: SecretSource,
    name: str,
    host: str,
    *,
    local: bool,
    node: str | None = None,
    why: str = "",
) -> None:
    """Refuse to send a keychain secret from a flow or tool to a host it was not stored for.

    Keychain entries are shared by every project, so a flow file naming a secret and a host is
    not enough: the owner of the computer must have allowed the pair. ``local`` is a server on
    this computer; ``why`` is added to the message when it is not obvious that the secret is
    involved. As in ``check_destination``, secrets given by the app or the environment pass.
    """
    if not isinstance(source, DefaultSource) or local or source.from_environment(name):
        return
    host = _plain_host(host)
    try:
        index = _index()
        stored = name in index or bool(keychain(name))
    except RunError:
        if env_allowed():  # CI without a keychain: a missing variable is just missing
            raise SecretMissing(name, host) from None
        raise
    if host in index.get(name, []):
        return
    if not stored:
        raise SecretMissing(name, host)
    denied(
        f"Secret '{name}' may not go to {host}: it was not stored for that host."
        + (f" {why}" if why else ""),
        f"If you trust {host} with it, allow it once with: texo secrets allow {name} {host}",
        node,
    )


def check_destination(
    source: SecretSource,
    name: str,
    host: str,
    *,
    home: str,
    local: bool,
    looks_like: str = "",
    own: str = "",
) -> None:
    """Refuse to send a model provider's keychain key to a host it was not stored for.

    ``home`` is the provider's own host (api.openai.com for openai_compat). Even there, a key that
    ``looks_like`` somebody else's (not ``own``) is refused: texo.toml names the secret, and a
    cloned project could name any. Keys given by the app (``secrets=``) or read from the
    environment in CI are the operator's choice and pass.
    """
    if not isinstance(source, DefaultSource) or not source.from_keychain(name):
        return
    host = _plain_host(host)
    if local or host in allowed_hosts(name):
        return
    if host == home:
        if looks_like in {"", own, ANY_KEY}:
            return
        denied(
            f"The secret '{name}' looks like {looks_like}, so it was not sent to {host}.",
            f"Store this provider's key under a name of its own and use that in texo.toml. If it "
            f"is right after all, allow it once with: texo secrets allow {name} {host}",
            None,
        )
    denied(
        f"The key '{name}' is not allowed to go to {host} (set by base_url in texo.toml).",
        f"If you trust {host}, allow it once with: texo secrets allow {name} {host}",
        None,
    )


def delete_secret(name: str) -> bool:
    """Remove a stored secret. False if there was none."""
    import keyring  # noqa: PLC0415
    from keyring.errors import KeyringError, PasswordDeleteError  # noqa: PLC0415

    check_name(name)
    try:
        keyring.delete_password(SERVICE, name)
    except PasswordDeleteError:
        found = False
    except KeyringError as exc:
        raise _keyring_error(exc) from None
    else:
        found = True
    index = _index()
    index.pop(name, None)
    _save_index(index)
    return found


def stored_secrets() -> dict[str, list[str]]:
    """Stored names with their extra allowed hosts (values are never shown)."""
    return {n: hosts for n, hosts in _index().items() if keychain(n)}
