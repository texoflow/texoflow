"""The only way Texo Flow reads secrets: by name, from the OS keychain (via ``keyring``).

Flows and ``texo.toml`` hold secret *names* only. Values are fetched when a call needs them, are
never logged, printed or returned in results, and never written to checkpoints.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from texoflow.errors import RunError
from texoflow.spec.common import check_secret_name

SERVICE = "texoflow"

SecretSource = Callable[[str], str | None]
"""Looks up a secret by name; None when it is not stored."""


class SecretMissing(RunError):  # noqa: N818 - reads naturally at the raise site
    def __init__(self, name: str) -> None:
        super().__init__(
            f"Secret '{name}' is not stored on this computer.",
            f"Store it with: texo secrets set {name}",
            code="secret_missing",
        )


def keychain(name: str) -> str | None:
    """Read one secret from the OS keychain."""
    import keyring  # noqa: PLC0415 - imported lazily (keeps 'import texoflow' fast)
    from keyring.errors import KeyringError  # noqa: PLC0415

    try:
        return keyring.get_password(SERVICE, name)
    except KeyringError as exc:
        raise RunError(
            f"The system keychain could not be read ({type(exc).__name__}).",
            "Check that a keychain is available (on Linux: Secret Service), then try again.",
            code="keychain",
        ) from None


def source_from(secrets: Mapping[str, str] | SecretSource | None) -> SecretSource:
    """Accept a mapping (tests, CI), a function, or None for the OS keychain."""
    if secrets is None:
        return keychain
    if isinstance(secrets, Mapping):
        values = dict(secrets)
        return values.get
    return secrets


class Secrets:
    """Secrets a run may use: only names the flow declared, fetched on demand."""

    def __init__(self, source: SecretSource, allowed: frozenset[str]) -> None:
        self._source = source
        self._allowed = allowed

    def get(self, name: str) -> str:
        check_secret_name(name)
        if name not in self._allowed:
            from texoflow.errors import PermissionDenied  # noqa: PLC0415

            raise PermissionDenied(
                f"Secret '{name}' is not declared by this flow.",
                f"Add '{name}' to permissions.secrets.",
            )
        value = self._source(name)
        if not value:
            raise SecretMissing(name)
        return value

    def __repr__(self) -> str:
        return f"Secrets(allowed={sorted(self._allowed)})"
