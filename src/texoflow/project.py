"""The project: ``texo.toml`` settings and the files around it.

``texo.toml`` holds providers, model aliases (``fast``, ``smart``), the tool registry and
project-wide limits. It never holds secret values: providers name a keychain entry with
``api_key = "secret:<name>"``.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import Field, ValidationError, field_validator, model_validator

from texoflow.errors import Diagnostic, SpecError
from texoflow.providers.pricing import is_local
from texoflow.spec.agent import AgentSpec
from texoflow.spec.common import Identifier, SpecModel, check_secret_name
from texoflow.spec.fields import FieldSpec
from texoflow.spec.yamlio import AGENT_SUFFIX, Document, load_agent, read_text

CONFIG_NAME = "texo.toml"
# A prefix that marks a secret name in texo.toml, not a secret value.
SECRET_PREFIX = "secret:"  # noqa: S105  # nosec B105
_DEVICE_NAMES = frozenset(
    {"con", "prn", "aux", "nul", "conin$", "conout$", "clock$"}
    | {f"{p}{n}" for p in ("com", "lpt") for n in [*"123456789", "¹", "²", "³"]}
)
_FORBIDDEN_TOOL_MODULES = frozenset(
    {
        "builtins", "os", "posix", "nt", "sys", "subprocess", "importlib", "shutil", "pickle",
        "marshal", "shelve", "ctypes", "code", "codeop", "runpy", "pty", "socket", "platform",
        "inspect", "gc", "types", "operator", "functools", "multiprocessing", "threading",
        "asyncio", "signal", "texoflow",
    }
)  # fmt: skip
_FUNCTION_RE = re.compile(r"^[A-Za-z_][\w.]*:[A-Za-z_]\w*$")
_MODEL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*:\S+$")


def _safe_part(part: str) -> bool:
    """One path segment that is safe on every OS (Windows rules included)."""
    if part in {"", "."}:
        return True
    if ":" in part or part != part.rstrip(". ") or any(ord(c) < 32 for c in part):
        return False
    return part.split(".", 1)[0].lower() not in _DEVICE_NAMES


class ProviderConfig(SpecModel):
    """One model provider. ``kind`` picks the adapter."""

    kind: Literal["openai_compat", "anthropic", "gemini", "fake"]
    base_url: str | None = None
    api_key: str | None = None
    timeout_s: float = Field(default=120.0, gt=0, le=3_600)

    @field_validator("base_url")
    @classmethod
    def _web_address(cls, value: str | None) -> str | None:
        if value is not None and not value.startswith(("https://", "http://")):
            raise ValueError("base_url must be a full address, like https://api.openai.com/v1")
        return value

    @field_validator("api_key")
    @classmethod
    def _reference_only(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.startswith(SECRET_PREFIX):
            raise ValueError(
                'api_key must name a stored secret, like "secret:openai", never hold the key; '
                "store the key with: texo secrets set openai"
            )
        check_secret_name(value.removeprefix(SECRET_PREFIX))
        return value

    @model_validator(mode="after")
    def _safe_address(self) -> ProviderConfig:
        if self.kind != "fake" and self.base_url is None and self.api_key is None:
            raise ValueError(
                f"a {self.kind} provider without base_url uses the vendor's cloud, which needs "
                f'api_key = "secret:<name>"; store the key with: texo secrets set <name>'
            )
        if self.base_url is None:
            return self
        parts = urlsplit(self.base_url)
        if parts.username or parts.password:
            raise ValueError(
                "base_url must not contain a user name or password; "
                'use api_key = "secret:<name>" instead'
            )
        if parts.scheme == "http" and self.api_key is not None and not is_local(self.base_url):
            raise ValueError(
                "base_url uses plain http://, which would send the key unencrypted; "
                "use https://, or remove api_key for a server on this computer"
            )
        return self

    @property
    def secret(self) -> str | None:
        """The keychain entry holding this provider's key, if it needs one."""
        return self.api_key.removeprefix(SECRET_PREFIX) if self.api_key else None


_TEXT = {"type": "string"}
BUILTIN_TOOLS: dict[str, dict[str, Any]] = {
    "texoflow.tools:fetch_url": {
        "description": "Read a web page or API response.",
        "input_schema": {"url": _TEXT},
        "output_trust": "untrusted",
        "reads_private": False,
        "outbound": True,
    },
    "texoflow.tools:read_file": {
        "description": "Read a text file from the project.",
        "input_schema": {"path": _TEXT},
        "output_trust": "untrusted",
        "reads_private": True,
        "outbound": False,
    },
    "texoflow.tools:read_folder": {
        "description": "Read the text files (.md, .txt) in a project folder.",
        "input_schema": {"folder": _TEXT},
        "output_trust": "untrusted",
        "reads_private": True,
        "outbound": False,
    },
    "texoflow.tools:write_file": {
        "description": "Write a text file in the project.",
        "input_schema": {"path": _TEXT, "text": _TEXT},
        "output_trust": "trusted",
        "reads_private": False,
        "outbound": False,
    },
}
"""Ready-made tools (``texoflow.tools``). Their trifecta labels are fixed: texo.toml cannot
weaken them; description and input_schema are filled in when not given."""


class ToolConfig(SpecModel):
    """A Python function made available to flows and agents.

    The labels feed the lethal-trifecta check: ``output_trust: untrusted`` for tools that
    return web, email or file content; ``reads_private`` for tools that reach private data;
    ``outbound`` for tools that can send data out.
    """

    function: str
    description: str = ""
    input_schema: dict[str, FieldSpec] | None = None
    output_schema: dict[str, FieldSpec] | None = None
    output_trust: Literal["trusted", "untrusted"] = "trusted"
    reads_private: bool = False
    outbound: bool = False

    @model_validator(mode="before")
    @classmethod
    def _builtin_labels(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("function") in BUILTIN_TOOLS:
            fixed = BUILTIN_TOOLS[data["function"]]
            labels = {k: fixed[k] for k in ("output_trust", "reads_private", "outbound")}
            defaults = {k: fixed[k] for k in ("description", "input_schema")}
            return {**defaults, **data, **labels}
        return data

    @field_validator("function")
    @classmethod
    def _import_path(cls, value: str) -> str:
        if value in BUILTIN_TOOLS:
            return value
        if not _FUNCTION_RE.match(value):
            raise ValueError(f"function '{value}' must look like 'package.module:function'")
        module, function = value.split(":", 1)
        top = module.split(".", 1)[0]
        if top in _FORBIDDEN_TOOL_MODULES or any(p.startswith("_") for p in module.split(".")):
            raise ValueError(
                f"function '{value}' points into '{top}', which could run any code; "
                "write the tool as a function in your project, e.g. tools.py:search"
            )
        if function.startswith("_"):
            raise ValueError(f"function '{value}' names a private function; use a public one")
        return value


class ProjectLimits(SpecModel):
    max_cost_usd_per_run: float | None = Field(default=None, ge=0)
    max_cost_usd_per_day: float | None = Field(default=None, ge=0)


class ProjectInfo(SpecModel):
    name: str = "texo-project"


class PriceConfig(SpecModel):
    """US dollars per million tokens."""

    input: float = Field(ge=0, le=10_000)
    output: float = Field(ge=0, le=10_000)


class ProjectConfig(SpecModel):
    """The contents of ``texo.toml``."""

    project: ProjectInfo = Field(default_factory=ProjectInfo)
    providers: dict[Identifier, ProviderConfig] = Field(default_factory=dict)
    models: dict[Identifier, str] = Field(default_factory=dict)
    tools: dict[Identifier, ToolConfig] = Field(default_factory=dict)
    limits: ProjectLimits = Field(default_factory=ProjectLimits)
    prices: dict[str, PriceConfig] = Field(default_factory=dict)
    """Prices per million tokens by ``provider:model``, overriding the bundled table."""

    @field_validator("prices")
    @classmethod
    def _price_keys(cls, value: dict[str, PriceConfig]) -> dict[str, PriceConfig]:
        for key in value:
            if not _MODEL_RE.match(key):
                raise ValueError(
                    f"price '{key}' must be named 'provider:model', like 'openai:gpt-4.1'"
                )
        return value

    @field_validator("models")
    @classmethod
    def _provider_model(cls, value: dict[str, str]) -> dict[str, str]:
        for alias, target in value.items():
            if not _MODEL_RE.match(target):
                raise ValueError(
                    f"model alias '{alias}' must point to 'provider:model', like 'ollama:llama3.2'"
                )
        return value


@dataclass(frozen=True)
class ModelRef:
    """A model resolved through the project: which provider, which model name."""

    provider: str
    model: str
    alias: str | None = None


@dataclass
class Project:
    """A folder with ``texo.toml``, ``agents/``, ``workflows/`` and ``prompts/``."""

    root: Path
    config: ProjectConfig = field(default_factory=ProjectConfig)
    _agents: dict[str, Document[AgentSpec]] | None = field(default=None, repr=False)

    @classmethod
    def load(cls, root: Path) -> Project:
        """Load ``root/texo.toml``."""
        root = Path(root).resolve()
        path = root / CONFIG_NAME
        text = read_text(path)
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError as exc:
            raise SpecError(
                [
                    Diagnostic(
                        f"texo.toml is not valid TOML: {exc}.",
                        "Fix the syntax near the reported line.",
                        file=path,
                        code="toml_syntax",
                    )
                ]
            ) from None
        try:
            config = ProjectConfig.model_validate(data)
        except ValidationError as exc:
            raise SpecError(
                [
                    Diagnostic(
                        f"texo.toml: {'.'.join(str(p) for p in e['loc'])}: "
                        f"{e['msg'].removeprefix('Value error, ')}.",
                        "Correct texo.toml.",
                        file=path,
                        code=e["type"],
                    )
                    for e in exc.errors()
                ]
            ) from None
        return cls(root=root, config=config)

    @classmethod
    def find(cls, start: Path) -> Project:
        """Find ``texo.toml`` in ``start`` or any parent folder."""
        start = Path(start).resolve()
        folder = start if start.is_dir() else start.parent
        for candidate in (folder, *folder.parents):
            if (candidate / CONFIG_NAME).is_file():
                return cls.load(candidate)
        raise SpecError(
            [
                Diagnostic(
                    f"No texo.toml found in {folder.as_posix()} or its parent folders.",
                    "Run 'texo init' in your project folder.",
                    code="no_project",
                )
            ]
        )

    def resolve_model(self, name: str) -> ModelRef | None:
        """Resolve an alias (``fast``) or a direct ``provider:model``; None if unknown."""
        target = self.config.models.get(name)
        alias = name if target is not None else None
        target = target or name
        if ":" not in target:
            return None
        provider, model = target.split(":", 1)
        if provider not in self.config.providers:
            return None
        return ModelRef(provider=provider, model=model, alias=alias)

    def resolve_path(self, relative: str) -> Path | None:
        """A project-relative path, or None if it would leave the project folder.

        Refused on every OS, so a project behaves the same on Windows: absolute, drive and
        UNC paths, ``:`` (alternate data streams), device names such as ``NUL`` or
        ``COM1.txt``, control characters, and segments ending in a dot or space.
        """
        candidate = Path(relative)
        if candidate.is_absolute() or candidate.drive or relative.startswith(("/", "\\")):
            return None
        if not all(_safe_part(part) for part in relative.replace("\\", "/").split("/")):
            return None
        resolved = (self.root / candidate).resolve()
        return resolved if resolved.is_relative_to(self.root.resolve()) else None

    def agents(self) -> dict[str, Document[AgentSpec]]:
        """Every agent in ``agents/``, by id (loaded once)."""
        if self._agents is None:
            found: dict[str, Document[AgentSpec]] = {}
            folder = self.root / "agents"
            problems: list[Diagnostic] = []
            root = self.root.resolve()
            for path in sorted(folder.glob(f"*{AGENT_SUFFIX}")) if folder.is_dir() else []:
                if not path.resolve().is_relative_to(root):
                    problems.append(
                        Diagnostic(
                            f"Agent file {path.name} links to a file outside the project.",
                            "Copy the agent file into agents/ instead of linking to it.",
                            file=path,
                            code="path_outside",
                        )
                    )
                    continue
                try:
                    doc = load_agent(path)
                except SpecError as exc:
                    problems.extend(exc.diagnostics)
                    continue
                found[doc.model.id] = doc
            if problems:
                raise SpecError(problems)
            self._agents = found
        return self._agents

    def add_agent(self, doc: Document[AgentSpec]) -> None:
        """Register an agent that is not (yet) on disk, e.g. created in code."""
        self.agents()[doc.model.id] = doc
