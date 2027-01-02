"""The project: ``texo.toml`` settings and the files around it.

``texo.toml`` holds providers, model aliases (``fast``, ``smart``), the tool registry and
project-wide limits. It never holds secret values: providers name a keychain entry with
``api_key = "secret:<name>"``.
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import re
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from pydantic import Field, ValidationError, field_validator, model_validator

from texoflow.errors import Diagnostic, SpecError
from texoflow.mcp.config import MAX_SERVERS, McpConfig
from texoflow.providers._openai_models import is_openai
from texoflow.providers.pricing import is_local
from texoflow.security.own_code import own_module_file
from texoflow.spec.agent import AgentSpec
from texoflow.spec.common import SECRET_PREFIX, Identifier, SpecModel, check_secret_name
from texoflow.spec.explain import explain
from texoflow.spec.fields import FieldSpec
from texoflow.spec.flow import is_labelled
from texoflow.spec.yamlio import AGENT_SUFFIX, Document, load_agent, read_text

if TYPE_CHECKING:
    from texoflow.mcp.lock import Definition, Lock
    from texoflow.skills import Skill

CONFIG_NAME = "texo.toml"
MAX_DOTS_IN_LINE = 1_000
MAX_DOTS_IN_NAME = 100
"""Python's TOML reader takes minutes for names with very many dots (a.a.a.a...), and keeps every
part of every name in memory."""
_DEVICE_NAMES = frozenset(
    {"con", "prn", "aux", "nul", "conin$", "conout$", "clock$"}
    | {f"{p}{n}" for p in ("com", "lpt") for n in [*"123456789", "¹", "²", "³"]}
)
PYTHON_MODULES = sys.stdlib_module_names | {"test"}
"""Python's own modules, never tools: many (timeit, pdb, pydoc...) run any code they are given.
Its ``test`` package is not in the official list, but can start programs too."""
_FUNCTION_RE = re.compile(r"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*:[A-Za-z_]\w*$")
_IMPORT_LINE_RE = re.compile(r"^.*import(?:.*\\\r?\n)*.*$", re.MULTILINE)
"""A line with an import, and the lines it is continued on with a backslash."""
_HOST_RE = re.compile(r"[\w.:-]+", re.ASCII)
"""Commands shown to the user name the host: nothing in it may mean something to a shell, and
no letter may look like another one."""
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
    api: Literal["responses", "chat_completions"] | None = None
    """Which of OpenAI's two APIs to use, at OpenAI itself. Every other server gets the second."""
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
        """Keys must not travel unencrypted, stand in an address, or go to a look-alike host."""
        if self.api is not None and not self._at_openai:
            raise ValueError(
                "api chooses between OpenAI's two APIs, so it only fits a provider of kind "
                '"openai_compat" at OpenAI\'s own address; remove the line'
            )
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
        if not _HOST_RE.fullmatch(parts.hostname or ""):
            raise ValueError(
                "base_url needs a plain host name or address, like https://api.openai.com/v1; "
                "write a name with other letters in its xn-- form"
            )
        if parts.scheme == "http" and self.api_key is not None and not is_local(self.base_url):
            raise ValueError(
                "base_url uses plain http://, which would send the key unencrypted; "
                "use https://, or remove api_key for a server on this computer"
            )
        return self

    @property
    def _at_openai(self) -> bool:
        return self.kind == "openai_compat" and is_openai(self.base_url)

    @property
    def uses_responses(self) -> bool:
        """Whether models are asked through OpenAI's Responses API."""
        return self._at_openai and self.api != "chat_completions"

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


_MCP_TOOL_RE = re.compile(r"([A-Za-z][A-Za-z0-9_]*):([A-Za-z0-9_./-]{1,128})", re.ASCII)
_STRICTEST = {"output_trust": "untrusted", "reads_private": True, "outbound": True}
"""What holds for the tool of an MCP server until the project says otherwise. What a server says
about its own tools is never believed."""


class ToolConfig(SpecModel):
    """A Python function, or the tool of an MCP server, made available to flows and agents.

    The labels feed the lethal-trifecta check: ``output_trust: untrusted`` for tools that
    return web, email or file content; ``reads_private`` for tools that reach private data;
    ``outbound`` for tools that can send data out.
    """

    function: str = ""
    """``package.module:function``; empty for the tool of an MCP server."""
    mcp: str | None = None
    """``server:tool``, where ``[mcp.server]`` says how the server is started or reached."""
    description: str = ""
    input_schema: dict[str, FieldSpec] | None = None
    output_schema: dict[str, FieldSpec] | None = None
    output_trust: Literal["trusted", "untrusted"] = "trusted"
    reads_private: bool = False
    outbound: bool = False
    installed: bool = False
    """The function belongs to an installed package, not to this project's own files."""

    @property
    def module(self) -> str:
        """The dotted name of the module that holds the function."""
        return self.function.split(":", 1)[0]

    @property
    def server(self) -> str | None:
        """The ``[mcp.*]`` name of the server the tool belongs to; None for a function."""
        return self.mcp.split(":", 1)[0] if self.mcp else None

    @property
    def server_tool(self) -> str:
        """What the server calls the tool."""
        return (self.mcp or "").partition(":")[2]

    @model_validator(mode="before")
    @classmethod
    def _server_labels(cls, data: Any) -> Any:
        """The tool of a server starts with the strictest labels, and its output stays untrusted."""
        if not isinstance(data, dict) or data.get("mcp") is None:
            return data
        if data.get("output_trust", "untrusted") != "untrusted":
            raise ValueError(
                "what an MCP server sends back is always untrusted; remove output_trust"
            )
        for name in ("function", "installed"):
            if name in data:
                raise ValueError(f"has both mcp and {name}; keep the one that is meant")
        for name in ("input_schema", "output_schema"):
            if name in data:
                raise ValueError(f"{name} comes from the server, through mcp.lock; remove it here")
        return {**_STRICTEST, **data}

    @model_validator(mode="after")
    def _one_source(self) -> ToolConfig:
        if not self.function and self.mcp is None:
            raise ValueError(
                'needs function = "module:function", or mcp = "server:tool" for the tool of an '
                "MCP server"
            )
        return self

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
        """A tool is a public function of the project, never a part of Python or of Texo Flow."""
        if value in BUILTIN_TOOLS:
            return value
        if not _FUNCTION_RE.fullmatch(value):
            raise ValueError(f"function '{value}' must look like 'package.module:function'")
        module, function = value.split(":", 1)
        top = module.split(".", 1)[0]
        if top in PYTHON_MODULES:
            raise ValueError(
                f"function '{value}' points into '{top}', which is part of Python itself and "
                "could run any code; write the tool as a function in your project, "
                "e.g. tools:search for search() in tools.py"
            )
        if top == "texoflow" or any(p.startswith("_") for p in module.split(".")):
            raise ValueError(
                f"function '{value}' points into a private module; write the tool as a function "
                "in your project, e.g. tools:search for search() in tools.py"
            )
        if function.startswith("_"):
            raise ValueError(f"function '{value}' names a private function; use a public one")
        return value

    @field_validator("mcp")
    @classmethod
    def _tool_of_a_server(cls, value: str | None) -> str | None:
        if value is not None and not _MCP_TOOL_RE.fullmatch(value):
            raise ValueError(
                "mcp must name a server and one of its tools, like 'files:read_text_file'"
            )
        return value

    @field_validator("input_schema")
    @classmethod
    def _no_input_labels(cls, value: dict[str, FieldSpec] | None) -> dict[str, FieldSpec] | None:
        for name, spec in (value or {}).items():
            if is_labelled(spec):
                raise ValueError(
                    f"'{name}' has a trust or sensitivity label, which means nothing on a tool's "
                    'input; label what the tool gives back instead: output_trust = "untrusted" '
                    "for web, email or file content, reads_private = true for private data"
                )
        return value


class ProjectLimits(SpecModel):
    """``[limits]``: what the workflows and agents of a project may cost."""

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
    mcp: dict[Identifier, McpConfig] = Field(default_factory=dict, max_length=MAX_SERVERS)
    limits: ProjectLimits = Field(default_factory=ProjectLimits)
    prices: dict[str, PriceConfig] = Field(default_factory=dict)
    """Prices per million tokens by ``provider:model``, overriding the bundled table."""

    @model_validator(mode="after")
    def _known_servers(self) -> ProjectConfig:
        for name, tool in self.tools.items():
            if tool.server is not None and tool.server not in self.mcp:
                raise ValueError(
                    f"tools.{name} names the MCP server '{tool.server}', which is not there; add "
                    f"[mcp.{tool.server}] with its command or url"
                )
            if tool.server is not None:
                self._true_labels(name, tool, self.mcp[tool.server])
        return self

    @staticmethod
    def _true_labels(name: str, tool: ToolConfig, server: McpConfig) -> None:
        """Labels decide whether a workflow is safe, so they may not say what cannot be."""
        if not tool.outbound and server.url is not None and not is_local(server.url):
            raise ValueError(
                f"tools.{name} says outbound = false, but what it is given goes to {server.host}; "
                "remove the line"
            )
        if not tool.reads_private and server.secrets:
            raise ValueError(
                f"tools.{name} says reads_private = false, but its server has the secret "
                f"'{server.secrets[0]}', which may open private data; remove the line"
            )

    def tools_of(self, server: str) -> dict[str, ToolConfig]:
        """The ``[tools.*]`` entries that belong to an MCP server."""
        return {name: tool for name, tool in self.tools.items() if tool.server == server}

    @field_validator("prices")
    @classmethod
    def _price_keys(cls, value: dict[str, PriceConfig]) -> dict[str, PriceConfig]:
        for key in value:
            if not (_MODEL_RE.fullmatch(key) and key.isprintable()):
                raise ValueError(
                    f"price '{key}' must be named 'provider:model', like 'openai:gpt-6-luna'"
                )
        return value

    @field_validator("models")
    @classmethod
    def _provider_model(cls, value: dict[str, str]) -> dict[str, str]:
        for alias, target in value.items():
            if not (_MODEL_RE.fullmatch(target) and target.isprintable()):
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


def not_in_project(module: str) -> str:
    """Why a tool function was refused: its module lies outside the project."""
    return f"'{module}' is not part of this project: it is imported from outside its folder."


def opt_in_fix(tool: str) -> str:
    """How to use such a function all the same."""
    return (
        "Write the tool as a function in your project (it can call the package). If you trust "
        f"every way a model may call the package's own function, add installed = true to "
        f"[tools.{tool}] in texo.toml."
    )


def _in_a_project(place: Path) -> bool:
    """Whether a top-level module (its file, ``__init__.py`` or folder) is a project's own."""
    folder = place.parent.parent if place.name == "__init__.py" else place.parent
    return (folder / CONFIG_NAME).is_file()


def _python_files(root: Path, top: str) -> list[Path]:
    """The project's files for a top-level module: ``top.py`` and everything in ``top/``."""
    found = [path] if (path := root / f"{top}.py").is_file() else []
    for folder, folders, names in os.walk(root / top):
        # Only names Python can import: skips .venv, site-packages and other tools' folders.
        folders[:] = sorted(f for f in folders if f.isidentifier() and f != "__pycache__")
        found += [Path(folder, name) for name in sorted(names) if name.endswith(".py")]
    return found


def _read_toml(text: str) -> dict[str, Any]:
    if any(line.count(".") > MAX_DOTS_IN_LINE for line in text.splitlines()):
        raise ValueError(f"a line has more than {MAX_DOTS_IN_LINE:,} dots")
    if any(line.split("=", 1)[0].count(".") > MAX_DOTS_IN_NAME for line in text.splitlines()):
        raise ValueError(f"a name has more than {MAX_DOTS_IN_NAME} dots")
    return tomllib.loads(text)


@dataclass
class Project:
    """A folder with ``texo.toml``, ``agents/``, ``workflows/`` and ``prompts/``."""

    root: Path
    config: ProjectConfig = field(default_factory=ProjectConfig)
    _agents: tuple[dict[str, Document[AgentSpec]], list[Diagnostic]] | None = field(
        default=None, repr=False
    )
    _lock: Lock | None = field(default=None, repr=False)
    _skills: dict[str, Skill] = field(default_factory=dict, repr=False)
    read_agent: Callable[[Path], Document[AgentSpec]] = field(default=load_agent, repr=False)
    """How agent files are read; the Studio keeps what it has read."""

    @classmethod
    def load(cls, root: Path) -> Project:
        """Load ``root/texo.toml``."""
        root = Path(root).resolve()
        path = root / CONFIG_NAME
        text = read_text(path)
        try:
            data = _read_toml(text)
        except (ValueError, RecursionError) as exc:  # ValueError: syntax, or 5,000 digits
            why = "it is nested too deeply" if isinstance(exc, RecursionError) else exc
            raise SpecError(
                [
                    Diagnostic(
                        f"texo.toml is not valid TOML: {why}.",
                        "Each [section] and each name may appear once: put these settings into the "
                        "one that is there."
                        if "twice" in str(why) or "overwrite" in str(why)
                        else "Fix the syntax near the reported line.",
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
                    Diagnostic(f"texo.toml: {message}", fix, file=path, code=e["type"])
                    for e in exc.errors()
                    for message, fix in [explain(e, ".".join(str(p) for p in e["loc"]))]
                ]
            ) from None
        project = cls(root=root, config=config)
        outside = [
            name for name, tool in config.tools.items() if project.needs_opt_in(tool, loading=True)
        ]
        if outside:
            raise SpecError(
                [
                    Diagnostic(
                        f"texo.toml: tools.{name}: "
                        + not_in_project(config.tools[name].module.split(".", 1)[0]),
                        opt_in_fix(name),
                        file=path,
                        code="tool_outside",
                    )
                    for name in outside
                ]
            )
        return project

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

    def module_file(self, module: str) -> Path | None:
        """The project file behind a dotted module name, or None if the project has none."""
        return own_module_file(self.root.resolve(), module)

    def needs_opt_in(self, tool: ToolConfig, *, loading: bool = False) -> bool:
        """Whether a tool's module is installed somewhere, not in the project, and not allowed.

        A module found nowhere is left alone: the app may pass the function itself, and
        ``Tools.function`` checks again before it imports anything. While ``loading``, so is one
        that is only there because this program also uses another project that has it.
        """
        if tool.installed or tool.mcp or tool.function in BUILTIN_TOOLS:
            return False
        if self.module_file(tool.module):
            return False
        top = tool.module.split(".", 1)[0]
        try:
            spec = importlib.util.find_spec(top)  # finds a top-level module without running it
        except (ImportError, ValueError):  # ValueError: loaded, but it does not say from where
            return top in sys.modules
        if spec is None:
            return False
        root = self.root.resolve()
        own = {root / f"{top}.py", root / top / "__init__.py", root / top}
        found = [spec.origin or ""] if spec.has_location else spec.submodule_search_locations
        places = [Path(place).resolve() for place in found or ()]
        if loading and places and all(_in_a_project(place) for place in places):
            return False
        return not places or any(place not in own for place in places)

    def module_hashes(self, module: str) -> dict[str, str]:
        """A hash of each project file a module's code comes from, without importing it.

        That is the module's file, or every ``.py`` file of its package, and the same for each
        project module they import. Imports are read from the text: every project module named on
        a line with ``import`` counts. One that is named in some other way is missed.
        """
        root = self.root.resolve()
        own = {p.name.removesuffix(".py") for p in root.iterdir()} if root.is_dir() else set()
        found: dict[str, str] = {}
        seen: set[str] = set()
        waiting = [module.split(".", 1)[0]]
        while waiting:
            top = waiting.pop()
            if top in seen:
                continue
            seen.add(top)
            for path in _python_files(root, top):
                try:
                    data = path.read_bytes()
                except OSError:  # it cannot be imported either
                    data = b""
                found[path.relative_to(root).as_posix()] = hashlib.sha256(data).hexdigest()
                for line in _IMPORT_LINE_RE.findall(data.decode("utf-8", "replace")):
                    waiting += own.intersection(re.findall(r"\w+", line))
        return found

    def lock(self) -> Lock:
        """The definitions of the tools from MCP servers (``mcp.lock``), read once."""
        if self._lock is None:
            from texoflow.mcp.lock import read_lock  # noqa: PLC0415 - most projects have none

            self._lock = read_lock(self.root)
        return self._lock

    def definition(self, tool: str) -> Definition | None:
        """What ``mcp.lock`` says about a tool of a server; None if it is not in there."""
        config = self.config.tools[tool]
        if config.server is None:
            return None
        return self.lock().servers.get(config.server, {}).get(config.server_tool)

    def skill(self, name: str) -> Skill:
        """A skill in ``.agents/skills/``, read once. A ``SpecError`` if it cannot be used."""
        if name not in self._skills:
            from texoflow.skills import read_skill  # noqa: PLC0415 - most projects have none

            self._skills[name] = read_skill(self.root, name)
        return self._skills[name]

    @property
    def skill_files(self) -> frozenset[str]:
        """The files of the skills read so far, relative to the project."""
        return frozenset(
            f".agents/skills/{skill.name}/{path}"
            for skill in self._skills.values()
            for path in skill.files
        )

    def agents(self) -> dict[str, Document[AgentSpec]]:
        """Every agent in ``agents/``, by id. A ``SpecError`` if one of the files is broken."""
        found, problems = self.readable_agents()
        if problems:
            raise SpecError(problems)
        return found

    def readable_agents(self) -> tuple[dict[str, Document[AgentSpec]], list[Diagnostic]]:
        """The agents whose files can be read, and what is wrong with the others (loaded once)."""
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
                    doc = self.read_agent(path)
                except SpecError as exc:
                    problems.extend(exc.diagnostics)
                    continue
                found[doc.model.id] = doc
            self._agents = (found, problems)
        return self._agents
