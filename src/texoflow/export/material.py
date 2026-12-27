"""What an exported file is made of besides its steps: prompts, agents, tools, models and keys."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from texoflow.export.code import (
    Code,
    Expression,
    Group,
    Names,
    Text,
    block_text,
    call,
    flat,
    lay_out,
    listing,
    literal,
    mapping,
    quoted,
)
from texoflow.export.targets import Target
from texoflow.export.tool_code import own_modules
from texoflow.project import BUILTIN_TOOLS, ModelRef, ProviderConfig, ToolConfig
from texoflow.providers._sdk import DEFAULT_URLS
from texoflow.providers.pricing import is_local
from texoflow.runtime.context import Runtime
from texoflow.runtime.schema import json_schema
from texoflow.security.secrets import env_name
from texoflow.spec.agent import AgentBody
from texoflow.spec.common import Permissions, names_text_file
from texoflow.spec.fields import FieldSpec, field_labels, object_of

LONG_TEXT = 300
"""A text on one line gets a constant of its own from this length on."""


def schema_for_checking(spec: FieldSpec) -> dict[str, Any]:
    """The JSON schema with what only our own check needs: defaults, and items that may be null.

    Models never see these two: some refuse schemas with defaults.
    """
    out = json_schema(spec)
    if spec.default is not None:
        out["default"] = spec.default
    if spec.items is not None:
        out["items"] = schema_for_checking(spec.items)
        if not spec.items.required:
            out["items"]["nullable"] = True
    if spec.properties is not None:
        out["properties"] = {k: schema_for_checking(v) for k, v in spec.properties.items()}
    return out


@dataclass
class Schemas:
    """A schema for the model, and the one for checking if that says more."""

    sent: Expression
    check: Expression | None


def schemas(fields: Mapping[str, FieldSpec]) -> Schemas:
    spec = object_of(dict(fields))
    sent, check = json_schema(spec), schema_for_checking(spec)
    return Schemas(literal(sent), literal(check) if check != sent else None)


@dataclass
class Material:
    """Collects the constants, models and keys that the steps ask for."""

    runtime: Runtime
    target: Target
    names: Names
    with_tools: bool
    """Whether any agent calls functions or other agents: only then do agents have such fields."""
    constants: list[str] = field(default_factory=list)
    """``NAME = ...``, in an order in which each uses only those above it."""
    models: dict[str, ModelRef] = field(default_factory=dict)
    environment: dict[str, str] = field(default_factory=dict)
    """Environment variable -> what its key is for."""
    imports: dict[str, tuple[str, str]] = field(default_factory=dict)
    """The project's own functions: name in the file -> (module, function)."""
    modules: dict[str, str] = field(default_factory=dict)
    """The project's own modules that those come from -> the file of each."""
    _named: dict[str, str] = field(default_factory=dict)
    _variables: dict[tuple[str, str], str] = field(default_factory=dict)
    """(Secret, server) -> the environment variable that holds the key."""

    # ------------------------------------------------------------ constants

    def constant(self, wish: str, value: Expression) -> Code:
        """The name of a constant with this value. The same value gets the same name."""
        text = flat(value)
        if text not in self._named:
            name = self.names.new(wish.upper())
            self.constants.append(lay_out(value, before=f"{name} = "))
            self._named[text] = name
        return Code(self._named[text])

    def text(self, text: str, wish: str) -> Code:
        """The name of a constant that holds a prompt."""
        if "\n" not in text:
            return self.constant(wish, Text(text))
        if text not in self._named:
            name = self.names.new(wish.upper())
            self.constants.append(f"{name} = {block_text(text)}")
            self._named[text] = name
        return Code(self._named[text])

    def _short(self, text: str, wish: str) -> Expression:
        """A text where it is used if it is short, else the name of a constant."""
        return self.text(text, wish) if "\n" in text or len(text) > LONG_TEXT else Text(text)

    # ------------------------------------------------------------ models and keys

    def provider(self, ref: ModelRef) -> ProviderConfig:
        return self.runtime.project.config.providers[ref.provider]

    def reaches(self, ref: ModelRef) -> bool:
        """Whether the file's SDK can speak to this model."""
        return self.provider(ref).kind == self.target.kind

    def model(self, ref: ModelRef) -> str:
        """The key of a model in the file's table of models."""
        key = ref.alias or f"{ref.provider}:{ref.model}"
        self.models.setdefault(key, ref)
        return key

    def key(
        self, secret: str, url: str, used_for: str, *, variable: str | None = None
    ) -> Expression:
        """The code that reads a key. A stored secret becomes an environment variable.

        ``variable``: the name everybody uses, only for the vendor it belongs to. Otherwise a
        workflow could have a key that this computer already has sent to any server. For the same
        reason, each server gets a variable of its own, and the person is told its address.
        """
        host = urlsplit(url).netloc
        if (secret, host) not in self._variables:
            wish = variable or env_name(secret)
            name, number = wish, 2
            while name in self._variables.values():
                name, number = f"{wish}_{number}", number + 1
            self._variables[secret, host] = name
            self.environment[name] = f"the key for {host} ({used_for})"
        return call("key_from", Text(self._variables[secret, host]))

    def guards(self, indent: str) -> list[str]:
        """Lines that keep the SDK from sending more than the workflow says to other servers."""
        lines = []
        for provider in dict.fromkeys(ref.provider for ref in self.models.values()):
            url = self.runtime.project.config.providers[provider].base_url
            other = url not in {None, DEFAULT_URLS[self.target.kind]} and not is_local(url)
            if other and self.target.extra_headers:
                given = map(Text, (urlsplit(url or "").netloc, *self.target.extra_headers))
                lines.append(lay_out(call("no_extra_headers", *given), indent=indent))
        return lines

    def clients(self) -> tuple[list[tuple[str, Expression]], list[tuple[str, Expression]]]:
        """The connections to open (variable, client) and the models on them (key, model)."""
        variables: dict[str, str] = {}
        connections: list[tuple[str, Expression]] = []
        models: list[tuple[str, Expression]] = []
        for key, ref in self.models.items():
            config = self.provider(ref)
            if ref.provider not in variables:
                variables[ref.provider] = self.names.new(ref.provider, f"{ref.provider}_client")
                secret: Expression = Text("")
                if config.secret is not None:
                    vendor = DEFAULT_URLS[self.target.kind]
                    url = config.base_url or vendor
                    usual = self.target.key if url == vendor else None
                    models_of = f"the models of '{ref.provider}'"
                    secret = self.key(config.secret, url, models_of, variable=usual)
                connections.append((variables[ref.provider], self.target.client(config, secret)))
            models.append((key, self.target.model(variables[ref.provider], ref, config)))
        return connections, models

    # ------------------------------------------------------------ agents

    def agent(
        self, agent: AgentBody, name: str, layers: tuple[Permissions, ...], *, chosen: bool = False
    ) -> Code:
        """The name of an agent's constant. ``chosen``: others read its description to pick it."""
        inner = (*layers, agent.permissions)
        form = schemas(agent.output_schema) if agent.output_schema is not None else None
        ref = self.runtime.providers.resolve(agent.model)
        named: dict[str, Expression | None] = {
            "name": Text(agent.name),
            "model": Text(self.model(ref)),
            "instructions": self._instructions(agent, name),
            "task": self._short(agent.task, f"{name}_task"),
            "answer": form.sent if form else None,
            "check": form.check if form else None,
            "description": Text(agent.description) if chosen else None,
            "timeout": literal(agent.limits.timeout_s) if agent.limits.timeout_s else None,
        }
        if self.with_tools:
            named |= self._tool_fields(agent, inner, delegated=chosen)
        return self.constant(name, call("Agent", **named))

    def _instructions(self, agent: AgentBody, name: str) -> Expression:
        if not agent.instructions:
            return Text(f"You are {agent.name}. {agent.description}")
        text = self.runtime.text(agent.instructions).strip()
        if names_text_file(agent.instructions):
            name = PurePosixPath(agent.instructions.strip().replace("\\", "/")).stem
        return self._short(text, f"{name}_instructions")

    def _tool_fields(
        self, agent: AgentBody, layers: tuple[Permissions, ...], *, delegated: bool
    ) -> dict[str, Expression | None]:
        """What an agent with tools or delegates has besides the others; None is left out."""
        library = self.runtime.project.agents()
        tools = [self.tool(tool, layers) for tool in agent.tools]
        inside = tuple(("", tool) for tool in tools)
        one = "," if len(tools) == 1 else ""
        delegates = [
            (key, self.agent(library[key].model, key, layers, chosen=True))
            for key in agent.delegates
        ]
        limits = agent.limits
        takes = schemas(agent.input_schema) if delegated and agent.input_schema else None
        untrusted_input = delegated and field_labels(agent.input_schema).untrusted
        untrusted_answer = delegated and field_labels(agent.output_schema).untrusted
        steps, handoffs = limits.max_steps or 8, limits.max_delegations
        return {
            "tools": Group("(", inside, f"{one})") if tools else None,
            "delegates": mapping(delegates) if delegates else None,
            "max_steps": literal(steps) if steps != 8 else None,
            "max_delegations": literal(handoffs) if handoffs not in {None, 4} else None,
            "takes": takes.sent if takes else None,
            "takes_check": takes.check if takes else None,
            "untrusted_input": Code("True") if untrusted_input else None,
            "untrusted_answer": Code("True") if untrusted_answer else None,
        }

    # ------------------------------------------------------------ tools

    def tool(self, name: str, layers: tuple[Permissions, ...]) -> Code:
        """The name of a tool's constant. ``layers``: what the workflow and the agent allow."""
        config = self.runtime.project.config.tools[name]
        takes = schemas(config.input_schema) if config.input_schema else None
        untrusted = (
            config.output_trust == "untrusted" or field_labels(config.output_schema).untrusted
        )
        function = (
            _ready_made(config.function, layers)
            if config.function in BUILTIN_TOOLS
            else Code(self.function(config))
        )
        return self.constant(
            name,
            call(
                "Tool",
                Text(name),
                function,
                description=Text(config.description) if config.description else None,
                takes=takes.sent if takes else None,
                check=takes.check if takes else None,
                untrusted=Code("True") if untrusted else None,
            ),
        )

    def function(self, tool: ToolConfig) -> str:
        """The name under which one of the project's own functions is imported."""
        module, function = tool.function.split(":", 1)
        self.modules.update(own_modules(self.runtime.project, tool))
        for name, known in self.imports.items():
            if known == (module, function):
                return name
        name = self.names.new(function, f"{function}_tool")
        self.imports[name] = (module, function)
        return name


def _ready_made(path: str, layers: tuple[Permissions, ...]) -> Expression:
    """One of Texo Flow's own tools, bound to the files or hosts it may use."""
    name = path.split(":", 1)[1]
    allowed: Iterable[list[str]]
    if name == "fetch_url":
        allowed = [layer.network for layer in layers]
    elif name == "write_file":
        allowed = [layer.files.write for layer in layers]
    else:  # what may be written may be read
        allowed = [[*layer.files.read, *layer.files.write] for layer in layers]
    lists = listing(literal(patterns) for patterns in allowed)
    return call("partial", Code(name), lists)


def assignment(name: str, value: Expression, indent: str = "") -> str:
    """``name = value``."""
    return lay_out(value, indent=indent, before=f"{name} = ")


__all__ = ["Material", "Schemas", "assignment", "quoted", "schema_for_checking", "schemas"]
