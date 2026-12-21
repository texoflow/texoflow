"""What node handlers share while a run is in progress.

``Runtime`` is built once per loaded flow or agent (providers, tools, secrets, the run store).
``RunContext`` is one run: its id, budget, declared permissions, events and approvals.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import math
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import urlsplit

from texoflow.errors import PermissionDenied, RunError
from texoflow.project import ModelRef, Project, ProviderConfig, ToolConfig
from texoflow.providers._sdk import DEFAULT_URLS
from texoflow.providers.base import ChatRequest, ChatResponse, Provider, ProviderError
from texoflow.providers.pricing import Price, is_local, price_for
from texoflow.runtime.budget import Budget
from texoflow.runtime.checkpoints import MemoryStore, RunStore
from texoflow.runtime.schema import problems
from texoflow.runtime.values import ensure_json
from texoflow.security.net import Resolver
from texoflow.security.permissions import Grant, always_blocked
from texoflow.security.redact import log, redact, redact_value
from texoflow.security.secrets import (
    Secrets,
    SecretSource,
    check_destination,
    default_source,
    fetch,
)
from texoflow.security.untrusted import wrap, wrap_strings
from texoflow.spec.fields import object_of
from texoflow.spec.yamlio import read_text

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
    "permission_denied",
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
    """What the person is asked to approve; secret values in it are masked."""

    def __post_init__(self) -> None:
        object.__setattr__(self, "value", redact_value(self.value))


@dataclass(frozen=True)
class Decision:
    approved: bool
    note: str | None = None


ApproveCallback = Callable[[ApprovalRequest], "bool | Decision | Awaitable[bool | Decision]"]
EventCallback = Callable[[Event], None]
ToolFunction = Callable[..., Any]


@dataclass
class _Session:
    """Providers built for the runs now active on one event loop."""

    users: int = 0
    built: dict[str, Provider] = field(default_factory=dict)


class Providers:
    """Picks the provider for each model: injected ones first, then ``texo.toml``."""

    def __init__(
        self,
        project: Project,
        provider: Provider | None = None,
        providers: Mapping[str, Provider] | None = None,
        *,
        secret_source: SecretSource | None = None,
        http_client: Any = None,
        record: Path | None = None,
    ) -> None:
        self.project = project
        self.record = record
        """When set, every provider's answers are also saved to this recording file."""
        self.default = provider
        self.named = dict(providers or {})
        self.secret_source = secret_source
        self.http_client = http_client
        """An ``httpx2.AsyncClient`` for the SDKs (tests pass one with a mock transport)."""
        self._sessions: dict[asyncio.AbstractEventLoop, _Session] = {}
        self._outside = _Session()
        """Providers asked for outside a run; whoever asked closes them."""
        self._overrides = {k: Price(v.input, v.output) for k, v in project.config.prices.items()}

    def __repr__(self) -> str:
        return f"Providers(configured={sorted(self.project.config.providers)})"

    @asynccontextmanager
    async def session(self) -> AsyncIterator[None]:
        """Keep provider connections open for one run, and close them after it.

        Connections belong to an event loop and every ``run()`` starts a new one, so they are
        never kept for a later run. Runs active on the same loop share them; the last one closes.
        """
        loop = asyncio.get_running_loop()
        session = self._sessions.setdefault(loop, _Session())
        session.users += 1
        try:
            yield
        finally:
            session.users -= 1
            if session.users == 0:
                del self._sessions[loop]
                for name, provider in session.built.items():
                    try:
                        await _close(provider)
                    except Exception as exc:  # noqa: BLE001 - the run's result matters more
                        log.warning("Could not close provider '%s' (%s).", name, type(exc).__name__)

    def _session(self) -> _Session:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return self._outside
        return self._sessions.get(loop, self._outside)

    def cost(self, ref: ModelRef, response: ChatResponse) -> float:
        """What a call cost: as reported, or priced from models.toml / texo.toml."""
        if response.cost_usd is not None:
            return response.cost_usd
        config = self.project.config.providers.get(ref.provider)
        if config is not None and config.kind == "fake":
            return 0.0
        if config is not None and is_local(config.base_url) and config.secret is None:
            return 0.0  # a local server without a key; a keyed local proxy may forward to paid APIs
        kind = config.kind if config is not None else ""
        priced = price_for(kind, ref.provider, ref.model, self._overrides)
        return priced.price.cost(response.usage)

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
            return self._recorded(self.default)
        session = self._session()
        if ref.provider in session.built:
            return session.built[ref.provider]
        config = self.project.config.providers.get(ref.provider)
        if config is None:
            raise RunError(
                f"Provider '{ref.provider}' is not configured.",
                f"Add [providers.{ref.provider}] to texo.toml, or pass provider= when loading.",
                code="unknown_provider",
            )
        built = self._recorded(self._build(ref.provider, config))
        session.built[ref.provider] = built
        return built

    def _recorded(self, provider: Provider) -> Provider:
        if self.record is None:
            return provider
        from texoflow.providers.fake import Recorder  # noqa: PLC0415 - lazy

        return Recorder(provider, self.record)

    def _build(self, name: str, config: ProviderConfig) -> Provider:
        if config.kind == "fake":
            from texoflow.providers.fake import FakeProvider  # noqa: PLC0415 - lazy

            return FakeProvider()
        adapter: type[Any]
        if config.kind == "openai_compat":
            from texoflow.providers.openai_compat import OpenAICompatProvider  # noqa: PLC0415

            adapter = OpenAICompatProvider
        elif config.kind == "anthropic":
            from texoflow.providers.anthropic import AnthropicProvider  # noqa: PLC0415

            adapter = AnthropicProvider
        else:
            from texoflow.providers.gemini import GeminiProvider  # noqa: PLC0415

            adapter = GeminiProvider
        built: Provider = adapter(
            # The key goes straight into the call, never into a local variable that error
            # reporters capturing frame locals could record.
            api_key=self._key(config) if config.secret is not None else None,
            base_url=config.base_url,
            timeout_s=config.timeout_s,
            name=name,
            http_client=self.http_client,
        )
        return built

    def _key(self, config: ProviderConfig) -> str:
        """The provider's key, after checking it may be sent where texo.toml points."""
        secret = cast(str, config.secret)
        source = self.secret_source or default_source(self.project.root)
        value = fetch(source, secret)
        home = urlsplit(DEFAULT_URLS[config.kind]).hostname or ""
        address = config.base_url or DEFAULT_URLS[config.kind]
        host = (urlsplit(address).hostname or "").lower()
        try:
            check_destination(source, secret, host, home=home, local=is_local(address))
        except RunError:
            del value  # not left in this frame for error reporters that capture locals
            raise
        return value


async def _close(provider: Provider) -> None:
    close = getattr(provider, "aclose", None)
    if close is not None:
        await close()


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
    resolver: Resolver | None = None
    """Host name lookup for outbound requests; None for the system resolver (tests fake it)."""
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
            if always_blocked(self.project, path):
                raise PermissionDenied(
                    f"File '{stripped}' may not be used as a prompt (secrets and run history).",
                    "Keep prompts in prompts/.",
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
    grant: Grant = field(default_factory=lambda: Grant(()))
    """What the flow (or the agent run alone) may reach; agents narrow it further."""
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
            callback(Event(kind=kind, run_id=self.run_id, node=node, data=redact_value(data)))
        except Exception:  # noqa: BLE001 - a broken listener must never break a run
            log.exception("texoflow: an event listener raised; the run continues")

    async def call_model(
        self, ref: ModelRef, request: ChatRequest, budget: Budget, node: str | None
    ) -> ChatResponse:
        """One provider call, after the budget check. The spend is saved at once."""
        budget.check(node)
        provider = self.runtime.providers.get(ref)
        try:
            response = await provider.complete(replace(request, model=ref.model))
        except ProviderError as error:
            if error.usage is not None:  # answered, but unusably: still paid for
                self._charge(ref, ChatResponse(usage=error.usage), budget, node)
            raise
        self._charge(ref, response, budget, node)
        return response

    def _charge(
        self, ref: ModelRef, response: ChatResponse, budget: Budget, node: str | None
    ) -> None:
        cost = self.runtime.providers.cost(ref, response)
        if not math.isfinite(cost) or cost < 0:
            raise RunError(
                f"The provider reported an impossible cost ({cost!r}).",
                "This is a bug in the provider adapter; please report it.",
                node=node,
                code="bad_cost",
            )
        budget.add(cost)
        if self.on_spend is not None:
            self.on_spend()

    async def call_tool(
        self, name: str, arguments: Any, node: str | None, grant: Grant | None = None
    ) -> Any:
        """Run one registered tool after checking its input; its result must be plain JSON.

        ``grant`` is what the caller may reach (an agent's narrowed grant; the flow's for a
        tool node). A tool with a ``texo`` parameter receives a ``ToolContext`` bound to it.
        """
        config = self.runtime.tools.config(name)
        _check_tool_input(name, config, arguments, node)
        function = self.runtime.tools.function(name)
        extra: dict[str, Any] = {}
        if _wants_context(function):
            from texoflow.tools import ToolContext  # noqa: PLC0415 - lazy

            extra[CONTEXT_PARAMETER] = ToolContext(
                self, grant if grant is not None else self.grant, name, config, node
            )
        try:
            if isinstance(arguments, Mapping):
                kwargs = {str(k): v for k, v in arguments.items()} | extra
                call: Callable[[], Any] = lambda: function(**kwargs)  # noqa: E731
            elif arguments is None:
                call = lambda: function(**extra)  # noqa: E731
            else:
                call = lambda: function(arguments, **extra)  # noqa: E731
            if inspect.iscoroutinefunction(function):
                result = await call()
            else:
                # A thread cannot be stopped: if this node times out, it must not be retried
                # while the first call may still be running (it could repeat a side effect).
                self.threads_started.add(node or name)
                result = await asyncio.to_thread(call)
                if inspect.isawaitable(result):
                    result = await result
        except RunError as error:
            if isinstance(error, PermissionDenied):
                self.emit("permission_denied", node, tool=name, message=error.message)
            raise
        except Exception as exc:  # noqa: BLE001 - tool code is the user's; any failure is reported
            detail = redact(str(exc))[:MAX_TOOL_ERROR_CHARS]  # redact first: a cut hides a key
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


def prompt_with_input(prompt: str, value: Any, what: str, *, untrusted: bool = False) -> str:
    """A prompt with its input: filled in when it uses {{ }}, otherwise appended.

    With ``untrusted``, every piece of the input is wrapped in ``<untrusted>`` tags.
    """
    if "{{" in prompt or "{%" in prompt:
        if untrusted:
            value = wrap_strings(value, "input")
        return render(prompt, template_variables(value), what)
    if value is None:
        return prompt
    text = wrap(as_text(value), "input") if untrusted else as_text(value)
    return f"{prompt.rstrip()}\n\nInput:\n{text}"


CONTEXT_PARAMETER = "texo"


def _wants_context(function: Callable[..., Any]) -> bool:
    try:
        return CONTEXT_PARAMETER in inspect.signature(function).parameters
    except (TypeError, ValueError):  # builtins without a signature
        return False


def _check_tool_input(name: str, config: ToolConfig, arguments: Any, node: str | None) -> None:
    if isinstance(arguments, Mapping) and CONTEXT_PARAMETER in arguments:
        raise RunError(
            f"Tool '{name}' was given an argument named '{CONTEXT_PARAMETER}', which is "
            "reserved for Texo Flow.",
            "Rename the argument.",
            node=node,
            code="bad_tool_input",
        )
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
