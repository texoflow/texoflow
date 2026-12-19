"""What node handlers share while a run is in progress.

``Runtime`` is built once per loaded flow or agent (providers, tools, secrets, the run store).
``RunContext`` is one run: its id, budget, declared permissions, events and approvals.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import logging
import math
import sys
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, cast

from texoflow.errors import PermissionDenied, RunError
from texoflow.project import ModelRef, Project, ToolConfig
from texoflow.providers.base import ChatRequest, ChatResponse, Provider
from texoflow.runtime.budget import Budget
from texoflow.runtime.checkpoints import MemoryStore, RunStore
from texoflow.runtime.schema import problems
from texoflow.runtime.values import ensure_json
from texoflow.security.secrets import Secrets, SecretSource
from texoflow.spec.fields import object_of
from texoflow.spec.yamlio import read_text

log = logging.getLogger("texoflow")

MAX_RENDERED_CHARS = 1_000_000
MAX_TOOL_ERROR_CHARS = 300

EventKind = Literal[
    "run_started",
    "node_started",
    "node_retry",
    "node_finished",
    "node_skipped",
    "node_failed",
    "approval_needed",
    "run_finished",
]


@dataclass(frozen=True)
class Event:
    """Something that happened during a run (the Studio's run drawer listens to these)."""

    kind: EventKind
    run_id: str
    node: str | None = None
    data: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ApprovalRequest:
    """A ``human_approval`` node waiting for a decision."""

    run_id: str
    node: str
    message: str
    value: Any


@dataclass(frozen=True)
class Decision:
    approved: bool
    note: str | None = None


ApproveCallback = Callable[[ApprovalRequest], "bool | Decision | Awaitable[bool | Decision]"]
EventCallback = Callable[[Event], None]
ToolFunction = Callable[..., Any]


class Providers:
    """Picks the provider for each model: injected ones first, then ``texo.toml``."""

    def __init__(
        self,
        project: Project,
        provider: Provider | None = None,
        providers: Mapping[str, Provider] | None = None,
    ) -> None:
        self.project = project
        self.default = provider
        self.named = dict(providers or {})
        self._built: dict[str, Provider] = {}

    def resolve(self, name: str) -> ModelRef:
        """The provider and model for an alias or ``provider:model``."""
        ref = self.project.resolve_model(name)
        if ref is not None:
            return ref
        if self.default is not None:
            # Outside a project (an Agent used alone), a model name goes straight to the provider.
            return ModelRef(provider="", model=name, alias=None)
        raise RunError(
            f"Model '{name}' is not defined.",
            f'Add it under [models] in texo.toml, e.g. {name} = "ollama:llama3.2", '
            "or pass provider= when loading.",
            code="unknown_model",
        )

    def get(self, ref: ModelRef) -> Provider:
        if ref.provider in self.named:
            return self.named[ref.provider]
        if self.default is not None:
            return self.default
        if ref.provider in self._built:
            return self._built[ref.provider]
        config = self.project.config.providers.get(ref.provider)
        if config is not None and config.kind == "fake":
            from texoflow.providers.fake import FakeProvider  # noqa: PLC0415 - lazy

            self._built[ref.provider] = FakeProvider()
            return self._built[ref.provider]
        kind = config.kind if config else "unknown"
        raise RunError(
            f"Provider '{ref.provider}' ({kind}) cannot be called in this development build yet.",
            "Pass provider= (for example texoflow.providers.FakeProvider) when loading.",
            code="provider_unavailable",
        )


class Tools:
    """Tools registered in ``texo.toml``; functions are imported on first use."""

    def __init__(
        self, project: Project, functions: Mapping[str, ToolFunction] | None = None
    ) -> None:
        self.project = project
        self._functions = dict(functions or {})

    def config(self, name: str) -> ToolConfig:
        tool = self.project.config.tools.get(name)
        if tool is None:
            raise PermissionDenied(
                f"Tool '{name}' is not registered.", f"Add [tools.{name}] to texo.toml."
            )
        return tool

    def function(self, name: str) -> ToolFunction:
        if name in self._functions:
            return self._functions[name]
        module_name, func_name = self.config(name).function.split(":", 1)
        root = str(self.project.root)
        if root not in sys.path:
            # Appended, not prepended: a project file can never shadow the standard library.
            sys.path.append(root)
        top = module_name.split(".", 1)[0]
        local = self.project.root / f"{top}.py"
        local_package = self.project.root / top / "__init__.py"
        try:
            module = importlib.import_module(module_name)
        except ImportError as exc:
            raise RunError(
                f"Tool '{name}': module '{module_name}' could not be imported ({exc}).",
                f"Check [tools.{name}] function in texo.toml, or pass tools= when loading.",
                code="tool_import",
            ) from None
        origin = Path(getattr(sys.modules.get(top), "__file__", "") or "")
        if (local.is_file() or local_package.is_file()) and not origin.resolve().is_relative_to(
            self.project.root.resolve()
        ):
            raise PermissionDenied(
                f"Tool '{name}': an installed package named '{top}' hides your project's "
                f"{top} module.",
                f"Rename the project module (for example to {top}_tools.py) and update texo.toml.",
            )
        function = getattr(module, func_name, None)
        if not callable(function):
            raise RunError(
                f"Tool '{name}': '{module_name}' has no function '{func_name}'.",
                f"Check [tools.{name}] function in texo.toml.",
                code="tool_import",
            )
        self._functions[name] = function
        return cast(ToolFunction, function)


@dataclass
class Runtime:
    """Everything a loaded flow or agent needs to run."""

    project: Project
    providers: Providers
    tools: Tools
    secret_source: SecretSource
    store: RunStore = field(default_factory=MemoryStore)
    http_transport: Any = None
    """An ``httpx`` transport (tests pass ``httpx.MockTransport``); None for the network."""
    on_event: EventCallback | None = None
    _texts: dict[str, str] = field(default_factory=dict)

    def text(self, value: str) -> str:
        """A prompt or instructions: a project file (one line ending .md/.txt) or inline text."""
        stripped = value.strip()
        if "\n" in stripped or not stripped.endswith((".md", ".txt")) or len(stripped) >= 256:
            return value
        if stripped not in self._texts:
            path = self.project.resolve_path(stripped)
            if path is None:
                raise PermissionDenied(
                    f"File '{stripped}' is outside the project folder.",
                    "Keep prompt files inside the project, e.g. prompts/name.md.",
                )
            self._texts[stripped] = read_text(path)
        return self._texts[stripped]


@dataclass
class RunContext:
    """One run in progress."""

    runtime: Runtime
    run_id: str
    budget: Budget
    secrets: Secrets
    network: tuple[str, ...] = ()
    """Hosts the flow declared in ``permissions.network``."""
    approve: ApproveCallback | None = None
    decisions: dict[str, Decision] = field(default_factory=dict)
    """Approvals given when resuming, by node id."""
    on_spend: Callable[[], None] | None = None
    """Called after every paid call (saves the run's spend, so a crash cannot reset it)."""
    threads_started: set[str] = field(default_factory=set)

    def emit(self, kind: EventKind, node: str | None = None, **data: Any) -> None:
        callback = self.runtime.on_event
        if callback is None:
            return
        try:
            callback(Event(kind=kind, run_id=self.run_id, node=node, data=data))
        except Exception:  # a broken listener must never break a run
            log.exception("texoflow: an event listener raised; the run continues")

    async def call_model(
        self, ref: ModelRef, request: ChatRequest, budget: Budget, node: str | None
    ) -> ChatResponse:
        """One provider call, after the budget check. The spend is saved at once."""
        budget.check(node)
        provider = self.runtime.providers.get(ref)
        response = await provider.complete(replace(request, model=ref.model))
        cost = response.cost_usd
        if cost is not None and (not math.isfinite(cost) or cost < 0):
            raise RunError(
                f"The provider reported an impossible cost ({cost!r}).",
                "This is a bug in the provider adapter; please report it.",
                node=node,
                code="bad_cost",
            )
        budget.add(cost or 0.0)
        if self.on_spend is not None:
            self.on_spend()
        return response

    async def call_tool(self, name: str, arguments: Any, node: str | None) -> Any:
        """Run one registered tool after checking its input; its result must be plain JSON."""
        config = self.runtime.tools.config(name)
        if config.input_schema:
            found = problems(arguments, object_of(config.input_schema))
            if found:
                raise RunError(
                    f"Tool '{name}' was given input that does not match its input_schema: "
                    + "; ".join(found[:3])
                    + ".",
                    "Pass only the fields the tool declares, with the declared types.",
                    node=node,
                    code="bad_tool_input",
                )
        function = self.runtime.tools.function(name)
        try:
            if isinstance(arguments, Mapping):
                kwargs = {str(k): v for k, v in arguments.items()}
                call: Callable[[], Any] = lambda: function(**kwargs)  # noqa: E731
            elif arguments is None:
                call = function
            else:
                call = lambda: function(arguments)  # noqa: E731
            if inspect.iscoroutinefunction(function):
                result = await call()
            else:
                # A thread cannot be stopped: if this node times out, it must not be retried
                # while the first call may still be running (it could repeat a side effect).
                self.threads_started.add(node or name)
                result = await asyncio.to_thread(call)
                if inspect.isawaitable(result):
                    result = await result
        except RunError:
            raise
        except Exception as exc:  # noqa: BLE001 - tool code is the user's; any failure is reported
            detail = str(exc)[:MAX_TOOL_ERROR_CHARS]
            raise RunError(
                f"Tool '{name}' failed: {type(exc).__name__}: {detail}",
                "Check the tool's input, or the tool function itself.",
                node=node,
                code="tool_failed",
                retryable=True,
                model_message=f"Tool '{name}' failed ({type(exc).__name__}).",
            ) from None
        return ensure_json(result, f"Tool '{name}' result")


MAX_TEMPLATE_RANGE = 10_000
MAX_POWER = 64


def _bounded_binop(left: Any, right: Any, operator: str) -> None:
    """Refuse ``*`` and ``**`` results that would eat memory or CPU."""
    if operator == "**":
        if isinstance(right, int | float) and abs(right) > MAX_POWER:
            raise ValueError(f"powers above {MAX_POWER} are not allowed in templates")
        return
    for seq, count in ((left, right), (right, left)):
        too_big = isinstance(seq, str | list | tuple) and isinstance(count, int)
        if too_big and len(seq) * count > MAX_RENDERED_CHARS:
            raise ValueError("this repetition is too large for a template")


def _environment() -> Any:
    from jinja2 import StrictUndefined  # noqa: PLC0415 - lazy (lightweight)
    from jinja2.sandbox import SandboxedEnvironment  # noqa: PLC0415

    class BoundedSandbox(SandboxedEnvironment):
        """Jinja2's sandbox, with size limits on repetition, powers and range()."""

        intercepted_binops = frozenset({"*", "**"})

        def call_binop(self, context: Any, operator: str, left: Any, right: Any) -> Any:
            _bounded_binop(left, right, operator)
            return super().call_binop(context, operator, left, right)

    env = BoundedSandbox(autoescape=False, undefined=StrictUndefined)
    env.filters["json"] = lambda v: json.dumps(v, ensure_ascii=False)

    def bounded_range(*args: int) -> range:
        values = range(*args)
        if len(values) > MAX_TEMPLATE_RANGE:
            raise ValueError(f"range() in templates is limited to {MAX_TEMPLATE_RANGE:,} items")
        return values

    env.globals["range"] = bounded_range
    return env


def render(template: str, variables: Mapping[str, Any], what: str) -> str:
    """Fill a template in Jinja2's sandbox: no access to Python internals, files or imports.

    Output is produced piece by piece and stopped as soon as it passes the size limit.
    """
    from jinja2 import TemplateError  # noqa: PLC0415 - lazy (lightweight)

    parts: list[str] = []
    size = 0
    try:
        for piece in _environment().from_string(template).generate(**variables):
            size += len(piece)
            if size > MAX_RENDERED_CHARS:
                raise RunError(
                    f"{what} produced more than {MAX_RENDERED_CHARS:,} characters.",
                    "Pass less data into the template.",
                    code="too_large",
                )
            parts.append(piece)
    except TemplateError as exc:
        raise RunError(
            f"{what} could not be filled in: {exc.message or type(exc).__name__}.",
            "Check that every {{ name }} in the template is an input field.",
            code="template",
        ) from None
    except (ValueError, OverflowError) as exc:
        raise RunError(
            f"{what} could not be filled in: {exc}.", "Simplify the template.", code="template"
        ) from None
    except (RecursionError, MemoryError):
        raise RunError(
            f"{what} is too complex to fill in.", "Simplify it.", code="template"
        ) from None
    return "".join(parts)


def template_variables(value: Any) -> dict[str, Any]:
    """Names a template can use: the fields of a mapping input, plus ``input`` itself."""
    variables: dict[str, Any] = {}
    if isinstance(value, Mapping):
        variables.update({str(k): v for k, v in value.items()})
    variables["input"] = value
    return variables


def as_text(value: Any) -> str:
    """How an input value is shown to a model."""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, indent=2)


def prompt_with_input(prompt: str, value: Any, what: str) -> str:
    """A prompt with its input: filled in when it uses {{ }}, otherwise appended."""
    if "{{" in prompt or "{%" in prompt:
        return render(prompt, template_variables(value), what)
    if value is None:
        return prompt
    return f"{prompt.rstrip()}\n\nInput:\n{as_text(value)}"
