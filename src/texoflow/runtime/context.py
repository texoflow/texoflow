"""What node handlers share while a run is in progress.

``Runtime`` is built once per loaded flow or agent (providers, tools, secrets, the run store).
``RunContext`` is one run: its id, budget, declared permissions, events and approvals.
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import importlib
import importlib.util
import inspect
import json
import math
import sys
import threading
import time
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Iterable,
    Iterator,
    Mapping,
)
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass, field, replace
from functools import cache, partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast
from urllib.parse import urlsplit

from texoflow.errors import BudgetError, PermissionDenied, RunError
from texoflow.project import (
    BUILTIN_TOOLS,
    PYTHON_MODULES,
    ModelRef,
    Project,
    ProviderConfig,
    ToolConfig,
    not_in_project,
    opt_in_fix,
)
from texoflow.providers._sdk import DEFAULT_URLS
from texoflow.providers.base import (
    ChatRequest,
    ChatResponse,
    Message,
    Provider,
    ProviderError,
    Usage,
    cut_off_call,
)
from texoflow.providers.fake import FakeProvider, Recorder, Replayer
from texoflow.providers.pricing import FREE, Price, is_local, price_for
from texoflow.runtime.budget import Budget
from texoflow.runtime.checkpoints import STALE_AFTER_S, MemoryStore, RunStore
from texoflow.runtime.schema import input_with_defaults, problems
from texoflow.runtime.templates import render as render  # noqa: PLC0414 - others import it here
from texoflow.runtime.values import copy_json, ensure_json, whole_text
from texoflow.security.net import Resolver
from texoflow.security.own_code import run_from_text
from texoflow.security.permissions import Grant, always_blocked
from texoflow.security.redact import OWN_KEYS, key_kind, log, redact, redact_value
from texoflow.security.secrets import (
    Secrets,
    SecretSource,
    check_destination,
    default_source,
    fetch,
)
from texoflow.security.untrusted import wrap, wrap_strings
from texoflow.spec.common import names_text_file
from texoflow.spec.fields import object_of
from texoflow.spec.yamlio import read_text

if TYPE_CHECKING:
    from concurrent.futures import Future, ThreadPoolExecutor

    from texoflow.mcp.client import Servers

MAX_TOOL_ERROR_CHARS = 300
BYTES_PER_TOKEN = 4
"""Of ordinary text, which also suits non-Latin scripts."""
DENSE_BYTES_PER_TOKEN = 3
"""Of digits and dense JSON: what is set aside may be too much, but not too little."""
MAX_TOOL_THREADS = 32
"""Plain tool functions one run may have working at the same time (a map's highest concurrency)."""
EXPECTED_OUTPUT_TOKENS = 1_000
"""How long an answer is taken to have been when nobody says, and the request sets no max_tokens."""
TOKENS_PER_SECOND = 200
"""More than most models write. A call that never answered counts by the time it took, since a
model can have thought all along."""
LONGEST_OUTPUT_TOKENS = 16_000
"""How long an answer may turn out to be. Calls that run at the same time set aside this much, so
that long answers cannot pass a limit together. It only makes calls wait; it is never charged."""

MIN_WORDS_TO_COMPARE = 500
"""Shorter prompts fit every model, so a count that is too low must have another reason."""

EventKind = Literal[
    "run_started",
    "node_started",
    "node_retry",
    "node_finished",
    "node_skipped",
    "node_failed",
    "approval_needed",
    "permission_denied",
    "warning",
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
        # A copy: a callback that edits what it is shown must not change what is then sent.
        object.__setattr__(self, "value", copy_json(redact_value(self.value)))

    @property
    def seal(self) -> str:
        """Names exactly this value at this step of this run (see ``Workflow.resume``)."""
        return approval_seal(self.run_id, self.node, self.value)


def approval_seal(run_id: str, node: str, value: Any) -> str:
    """A hash of what a person was shown, so an answer cannot land on something else."""
    written = json.dumps([run_id, node, value], sort_keys=True, default=str)
    return hashlib.sha256(written.encode()).hexdigest()


@dataclass(frozen=True)
class Decision:
    """An answer to an approval. Only a literal ``True`` approves."""

    approved: bool
    note: str | None = None

    def __post_init__(self) -> None:
        # "false" from a web form is a true value in Python: never guess what was meant.
        if not isinstance(self.approved, bool):
            raise RunError(
                "Decision(approved=...) must be True or False.",
                "Convert the answer first, for example approved=form['answer'] == 'yes'.",
                code="bad_decision",
            )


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
        return self._price(ref).cost(response.usage)

    def estimate(
        self,
        ref: ModelRef,
        request: ChatRequest,
        provider: Provider,
        answer: ChatResponse | None = None,
        *,
        longest: bool = False,
        seconds: float = 0.0,
    ) -> float:
        """What a call may cost: at most (``longest``) before it is made, or when its answer does
        not say, or when there is none after so many ``seconds``.

        Zero for the providers that cost nothing: fakes, replays and servers on this computer.
        """
        if isinstance(_answering(provider), FakeProvider | Replayer):
            return 0.0
        unset = getattr(_answering(provider), "longest_answer", LONGEST_OUTPUT_TOKENS)
        if not longest:
            written = max(EXPECTED_OUTPUT_TOKENS, int(seconds * TOKENS_PER_SECOND))
            unset = min(unset, written)
        each = DENSE_BYTES_PER_TOKEN if longest else BYTES_PER_TOKEN
        return self._price(ref).cost(_expected_usage(request, answer, unset, each))

    def _price(self, ref: ModelRef) -> Price:
        config = self.project.config.providers.get(ref.provider)
        if config is not None and config.kind == "fake":
            return FREE
        if config is not None and is_local(config.base_url) and config.secret is None:
            return FREE  # with a key it may be a proxy that forwards to paid APIs
        kind = config.kind if config is not None else ""
        return price_for(kind, ref.provider, ref.model, self._overrides).price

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
            return self._recorded(self.named[ref.provider])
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
        return Recorder(provider, self.record)

    def _build(self, name: str, config: ProviderConfig) -> Provider:
        """A new connection to the provider that ``texo.toml`` describes."""
        if config.kind == "fake":
            return FakeProvider()
        adapter: type[Any]
        if config.uses_responses:
            from texoflow.providers.openai_responses import (  # noqa: PLC0415
                OpenAIResponsesProvider,
            )

            adapter = OpenAIResponsesProvider
        elif config.kind == "openai_compat":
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
            check_destination(
                source,
                secret,
                host,
                home=home,
                local=is_local(address),
                looks_like=key_kind(value),
                own=OWN_KEYS[config.kind],
            )
        except RunError:
            del value  # not left in this frame for error reporters that capture locals
            raise
        return value


def _is_count(tokens: Any) -> bool:
    return isinstance(tokens, int) and 0 <= tokens <= 1_000_000_000


def _tokens(text: str, each: int) -> int:
    """About how many tokens a text is, at so many bytes ``each``."""
    return len(text.encode("utf-8", "replace")) // each


def _expected_usage(
    request: ChatRequest, answer: ChatResponse | None, unset: int, each: int
) -> Usage:
    """The tokens a call should take, for when the provider has not said (or never will).

    All of the input counts as written to the provider's cache, which is the dearest it can be.
    """
    sent = [_message_text(m) for m in request.messages]
    sent += [t.name + t.description + json.dumps(t.parameters) for t in request.tools]
    if request.output_schema is not None:
        sent.append(json.dumps(request.output_schema))
    output = request.max_tokens or unset
    if answer is not None:
        calls = [call.name + json.dumps(call.arguments) for call in answer.tool_calls]
        output = max(output, sum(_tokens(text, each) for text in (answer.text, *calls)))
    tokens = sum(_tokens(text, each) for text in sent)
    return Usage(tokens, output, cache_write_tokens=tokens)


def _message_text(message: Message) -> str:
    """What is sent for one message: the text and tool calls, or the provider's own form of them
    (with the model's reasoning) if that is longer."""
    plain = message.content + "".join(json.dumps(call.arguments) for call in message.tool_calls)
    own = "".join(data for call in message.tool_calls for data in call.provider_data.values())
    return max(plain, own, key=len)


_TIMED_OUT = frozenset({408, 504, 524})
"""Answers from a gateway that stopped waiting: the model behind it may have done the work."""
_NEVER_SENT = frozenset(
    {"ConnectError", "ConnectTimeout", "PoolTimeout", "ConnectionRefusedError", "gaierror"}
)


def _not_billed(error: ProviderError, handled: BaseException | None) -> bool:
    """Whether the provider certainly did no paid work: it was never reached, or said no.

    The adapters hide the SDK's exception (``raise ... from None``), but Python keeps it as the
    error's context. ``handled`` was already being handled before the call (the app may run a
    flow in an ``except`` block), so it says nothing. Anything unclear counts as billed.
    """
    cause = error.__context__ if error.__context__ is not handled else None
    while cause is not None:
        status = getattr(cause, "status_code", None) or getattr(cause, "code", None)
        if isinstance(status, int):
            return status >= 400 and status not in _TIMED_OUT
        if type(cause).__name__ in _NEVER_SENT:
            return True
        cause = cause.__cause__
    return False


@cache
def _warn_no_usage(provider: str, model: str) -> None:
    log.warning(
        "texoflow: %s:%s answers without saying how many tokens it used; an estimate is charged, "
        "so cost limits still hold.",
        provider,
        model,
    )


def _answering(provider: Provider) -> Provider:
    """Who answers in the end: the provider behind the recorders around it."""
    while isinstance(provider, Recorder):
        provider = provider.provider
    return provider


async def _close(provider: Provider) -> None:
    close = getattr(provider, "aclose", None)
    if close is not None:
        await close()


_SEEN: dict[Path, tuple[Any, str]] = {}
"""For each project file that a tool's code may come from: the import that loaded it (None before
that) and the hash it had then. By full path, so projects in one program stay apart."""


def _loaded_code(root: Path, file: str, digest: str) -> str:
    """The hash of the version of a project file that this program runs, or would import now.

    ``digest`` is the file's hash now. Python loads a module once, so a file that is edited later
    does not change what runs. A module the app imported before Texo Flow first looked at its file
    counts as that version: Python does not say what it read.
    """
    path = (root / file).resolve()
    parts = file.removesuffix(".py").removesuffix("/__init__").split("/")
    module = sys.modules.get(".".join(parts))
    if module is None or Path(getattr(module, "__file__", None) or "").resolve() != path:
        _SEEN[path] = (None, digest)
        return digest
    spec, known = _SEEN.get(path, (None, digest))
    if spec is not None and spec is not module.__spec__:  # the app reloaded it
        known = digest
    _SEEN[path] = (module.__spec__, known)
    return known


class Tools:
    """Tools registered in ``texo.toml``; functions are imported on first use."""

    def __init__(
        self, project: Project, functions: Mapping[str, ToolFunction] | None = None
    ) -> None:
        self.project = project
        self._given = dict(functions or {})
        self._functions = dict(self._given)
        self._pinned: dict[str, dict[str, str]] = {}
        self._servers: dict[str, str] = {}

    def is_given(self, name: str) -> bool:
        """Whether the app passed a function for this tool, which is then used instead."""
        return name in self._given

    @property
    def pinned(self) -> frozenset[str]:
        """Every tool a loaded workflow can use."""
        return frozenset(self._pinned)

    def server_hash(self, server: str) -> str:
        """What an MCP server was when it was first asked for; see ``mcp.trust``."""
        if server not in self._servers:
            from texoflow.mcp.trust import pin  # noqa: PLC0415 - most projects have no servers

            self._servers[server] = pin(self.project, server).hash
        return self._servers[server]

    def config(self, name: str) -> ToolConfig:
        tool = self.project.config.tools.get(name)
        if tool is None:
            raise PermissionDenied(
                f"Tool '{name}' is not registered.", f"Add [tools.{name}] to texo.toml."
            )
        return tool

    def pin(self, names: Iterable[str]) -> dict[str, dict[str, str]]:
        """What the code of these tools is now, for a flow's fingerprint; nothing is imported.

        From here on, ``function`` refuses to import a tool whose code has changed since. Two
        things are not covered: a function given to ``load(tools=...)`` counts by its module and
        name only, and an installed package by its name only, not by their code.
        """
        for name in names:
            if name not in self._pinned:
                self._pinned[name] = self._current(name)
        return {name: self._pinned[name] for name in names}

    def _current(self, name: str) -> dict[str, str]:
        """``_code``, refused when this program still runs an older version of one of the files."""
        code = self._code(name)
        config = self.project.config.tools.get(name)
        if name not in self._given and not (config and config.mcp):
            for file, digest in code.items():
                if _loaded_code(self.project.root, file, digest) != digest:
                    raise RunError(
                        f"Tool '{name}': {file} changed after this program loaded it.",
                        "Restart the program (for Texo Studio: stop it and run texo studio again) "
                        "to use the new code.",
                        code="tool_changed",
                    )
        return code

    def _code(self, name: str) -> dict[str, str]:
        given = self._given.get(name)
        if given is not None:
            called = getattr(given, "__qualname__", type(given).__qualname__)
            return {"function": f"{getattr(given, '__module__', None)}:{called}"}
        config = self.project.config.tools.get(name)
        if config is None or config.function in BUILTIN_TOOLS:
            return {}
        if config.server is not None:
            return {"server": self.server_hash(config.server)}
        return self.project.module_hashes(config.module)

    def function(self, name: str) -> ToolFunction:
        """The tool's Python function, imported on first use after checking where it is from."""
        if name in self._functions:
            return self._functions[name]
        config = self.config(name)
        if config.mcp:  # pragma: no cover - ``call_tool`` takes another way for these
            raise RunError(
                f"Tool '{name}' belongs to an MCP server and has no function.",
                "This looks like a bug in Texo Flow; please report it with the flow file.",
                code="internal",
            )
        module_name, func_name = config.function.split(":", 1)
        try:
            module = self._import(name, config)
            self._current(name)  # also notes which import loaded each file
        except ImportError as exc:
            raise RunError(
                f"Tool '{name}': module '{module_name}' could not be imported ({exc}).",
                f"Check [tools.{name}] function in texo.toml, or pass tools= when loading.",
                code="tool_import",
            ) from None
        function = getattr(module, func_name, None)
        if not callable(function):
            raise RunError(
                f"Tool '{name}': '{module_name}' has no function '{func_name}'.",
                f"Check [tools.{name}] function in texo.toml.",
                code="tool_import",
            )
        self._check_author(name, config, function)
        self._functions[name] = function
        return cast(ToolFunction, function)

    def _import(self, name: str, config: ToolConfig) -> Any:
        """Import a tool's module, package by package, checking each one before its code runs."""
        root = str(self.project.root)
        run_from_text(self.project.root)
        if root not in sys.path:
            # Appended, not prepended: a project file can never shadow the standard library.
            sys.path.append(root)
            importlib.invalidate_caches()
        if config.function in BUILTIN_TOOLS:
            return importlib.import_module(config.module)
        own_file = self.project.module_file(config.module)
        top = config.module.split(".", 1)[0]
        if own_file is None and self.project.needs_opt_in(config):
            raise PermissionDenied(f"Tool '{name}': {not_in_project(top)}", opt_in_fix(name))
        parts = config.module.split(".")
        for depth in range(1, len(parts) + 1):
            dotted = ".".join(parts[:depth])
            # The parent is imported and checked by now, so this finds the module and no more.
            if own_file is not None and not self._is_own(dotted):
                raise PermissionDenied(
                    f"Tool '{name}': another module named '{top}' hides your project's "
                    f"{top} module.",
                    f"Rename the project module (for example to {top}_tools.py) and update "
                    "texo.toml.",
                )
            if depth == 1:
                self._check_pinned(name)
            importlib.import_module(dotted)
        return sys.modules[config.module]

    def _check_pinned(self, name: str) -> None:
        code = self._current(name)
        if self._pinned.get(name, code) != code:
            raise RunError(
                f"Tool '{name}': its code changed after this flow was loaded.",
                "Load the flow again and start a new run. A run that was already going must not "
                "continue with code nobody saw when it was approved.",
                code="tool_changed",
            )

    def _is_own(self, module: str) -> bool:
        """Whether importing ``module`` runs this project's file of that name, and no other."""
        try:
            spec = importlib.util.find_spec(module)
        except ValueError:  # already loaded, but it does not say from where
            return False
        if spec is None:
            raise ModuleNotFoundError(f"No module named '{module}'")
        own_file = self.project.module_file(module)
        if own_file is not None:
            return spec.has_location and Path(spec.origin or "").resolve() == own_file.resolve()
        # A folder without __init__.py: its modules are checked one by one after this.
        return not spec.has_location and spec.submodule_search_locations is not None

    def _check_author(self, name: str, config: ToolConfig, function: Any) -> None:
        """Refuse a function that the tool's module only imported from somewhere else.

        ``from subprocess import run`` in tools.py is no decision to give agents
        ``tools:run``, and that takes one line of texo.toml.
        """
        while isinstance(function, partial):
            function = function.func
        if not (inspect.isroutine(function) or isinstance(function, type)):
            return  # an object the module made
        author = function.__module__ or type(getattr(function, "__self__", None)).__module__
        top = author.split(".", 1)[0]
        if top in PYTHON_MODULES:
            raise PermissionDenied(
                f"Tool '{name}': '{config.function}' is {author}.{function.__name__}, which is "
                "part of Python itself and could run any code.",
                "Write a function of your own that calls it with fixed or checked arguments.",
            )
        ours = config.function in BUILTIN_TOOLS or self.project.module_file(author) is not None
        if not ours and not config.installed:
            raise PermissionDenied(
                f"Tool '{name}': '{config.function}' comes from the package '{top}', not from "
                "this project.",
                opt_in_fix(name),
            )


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
        if not names_text_file(value):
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

    @property
    def prompt_files(self) -> frozenset[str]:
        """The prompt and instructions files loaded so far, named as in the flow or agent file."""
        return frozenset(self._texts) | self.project.skill_files


class RunClock:
    """The workflow's ``timeout_s``. It measures the work, not how long a person takes to answer.

    It stands still while all steps that run wait for a person. As soon as another one works it
    goes on, with the time that was left, so a question never gives a slow step more time.
    """

    def __init__(self) -> None:
        self._limit: asyncio.Timeout | None = None
        self._left: float | None = None
        """What was left when the clock was stopped; None while it goes."""
        self._running: frozenset[str] = frozenset()
        self._asking: set[str] = set()

    def start(self, limit: asyncio.Timeout) -> None:
        self._limit = limit

    def steps(self, running: Iterable[str]) -> None:
        """Which steps of the workflow itself run now (a loop or a map counts as one step)."""
        self._running = frozenset(running)
        self._set()

    @contextmanager
    def person(self, step: str) -> Iterator[None]:
        """``step`` waits for a person, and leaves the other steps time to work."""
        self._asking.add(step)
        self._set()
        try:
            yield
        finally:
            self._asking.discard(step)
            self._set()

    @contextmanager
    def standstill(self) -> Iterator[None]:
        """An ordinary function asks a person: no step goes on until it returns."""
        loop = asyncio.get_running_loop()
        since = loop.time()
        try:
            yield
        finally:
            limit = self._limit
            when = None if limit is None or limit.expired() else limit.when()
            if limit is not None and when is not None:
                limit.reschedule(when + loop.time() - since)

    def _set(self) -> None:
        limit = self._limit
        if limit is None or limit.expired():
            return
        now = asyncio.get_running_loop().time()
        when = limit.when()
        if self._running and self._running <= self._asking:
            if when is not None:
                self._left = when - now
                limit.reschedule(None)
        elif self._left is not None:
            limit.reschedule(now + self._left)
            self._left = None


_THREADS: contextvars.ContextVar[tuple[list[Future[Any]], ...]] = contextvars.ContextVar(
    "texoflow_threads", default=()
)


@contextmanager
def tools_in_threads() -> Iterator[list[Future[Any]]]:
    """The plain (not async) tools that are called while this is open, however far inside.

    Their threads cannot be stopped, so a step or an agent that called one is never tried again
    after a timeout: the tool would run twice at the same time. Each step keeps a list of its own,
    because steps in different loops and maps can have the same id.
    """
    started: list[Future[Any]] = []
    token = _THREADS.set((*_THREADS.get(), started))
    try:
        yield started
    finally:
        _THREADS.reset(token)


_WARNINGS: contextvars.ContextVar[list[str] | None] = contextvars.ContextVar(
    "texoflow_warnings", default=None
)


@contextmanager
def warnings_in(found: list[str]) -> Iterator[None]:
    """Collect the warnings of a step in ``found``, to save them with its result.

    Steps inside a loop or a map have no result of their own in the history, so their warnings go
    to the loop or map: the outermost list that is open.
    """
    if _WARNINGS.get() is not None:
        yield
        return
    token = _WARNINGS.set(found)
    try:
        yield
    finally:
        _WARNINGS.reset(token)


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
    clock: RunClock = field(default_factory=RunClock)
    on_spend: Callable[[], None] | None = None
    """Called after every paid call (saves the run's spend, so a crash cannot reset it)."""
    threads_started: set[str] = field(default_factory=set)
    """Steps that called a plain (not async) tool, by id. See also ``tools_in_threads``."""
    max_steps: int | None = None
    """The flow's ``limits.max_steps``: model calls in this run, whichever node makes them."""
    max_delegations: int | None = None
    """The flow's ``limits.max_delegations``: hand-offs between agents in this run."""
    steps: int = 0
    delegations: int = 0
    _call_ended: asyncio.Event = field(default_factory=asyncio.Event)
    _threads: ThreadPoolExecutor | None = None
    _servers: Servers | None = None

    @contextmanager
    def person_asked(self) -> Iterator[None]:
        """An ordinary function asks a person, and nothing else goes on until it returns.

        That time does not count for the workflow's timeout. The event loop stands still too, so
        a thread says that the run is alive: a run that is quiet for long could be continued
        elsewhere, as if its program had crashed.
        """
        answered = threading.Event()

        def say_so() -> None:
            while self.on_spend is not None and not answered.wait(STALE_AFTER_S / 4):
                with suppress(Exception):  # the next step to be saved says what is wrong
                    self.on_spend()

        thread = threading.Thread(target=say_so, name="texoflow-alive", daemon=True)
        thread.start()
        try:
            with self.clock.standstill():
                yield
        finally:
            answered.set()
            thread.join()  # it must not write any more once the run goes on

    async def in_thread(self, call: Callable[[], Any]) -> Any:
        """Run a plain tool function in a thread that belongs to this run.

        Not in the event loop's own threads: the loop looks up host names there, so tools that
        fill them while they wait for ``fetch_sync`` would wait for each other. Those threads are
        also waited for when ``run()`` ends, which would undo the workflow's timeout.
        """
        if self._threads is None:
            from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415 - lazy

            self._threads = ThreadPoolExecutor(MAX_TOOL_THREADS, thread_name_prefix="texoflow-tool")
        work = self._threads.submit(contextvars.copy_context().run, call)
        for started in _THREADS.get():
            started.append(work)
        return await asyncio.wrap_future(work)

    @property
    def servers(self) -> Servers:
        """The MCP servers of this run. None is started before a tool of it is called."""
        if self._servers is None:
            from texoflow.mcp.client import Servers  # noqa: PLC0415 - most runs have none

            runtime = self.runtime
            self._servers = Servers(runtime.tools, self.secrets, self.warn, runtime.resolver)
        return self._servers

    def check_servers(self, tools: Iterable[str]) -> None:
        """Before anything is paid: every MCP server of these tools must be trusted."""
        config = self.runtime.project.config.tools
        used = {name for name in tools if name in config and config[name].mcp}
        if used:
            self.servers.check_before_start(used)

    async def close(self) -> None:
        """Let go of the tool threads and the MCP servers when the run ends.

        A thread that still works is not waited for. A server is: it must not outlive the run.
        """
        if self._threads is not None:
            self._threads.shutdown(wait=False, cancel_futures=True)
        if self._servers is not None:
            await self._servers.close()

    def emit(self, kind: EventKind, node: str | None = None, **data: Any) -> None:
        callback = self.runtime.on_event
        if callback is None:
            return
        try:
            callback(Event(kind=kind, run_id=self.run_id, node=node, data=redact_value(data)))
        except Exception:  # noqa: BLE001 - a broken listener must never break a run
            log.exception("texoflow: an event listener raised; the run continues")

    def warn(self, message: str, node: str | None) -> None:
        """Tell the person about something that is not right, although the run goes on.

        It is written to the terminal, sent to the listener and saved with the step.
        """
        log.warning("texoflow: %s%s", f"step '{node}': " if node else "", message)
        kept = _WARNINGS.get()
        # A map can say the same for each of its items: once is enough.
        if kept is not None and message not in kept:
            kept.append(message)
        self.emit("warning", node, message=message)

    async def call_model(
        self, ref: ModelRef, request: ChatRequest, budget: Budget, node: str | None
    ) -> ChatResponse:
        """One provider call inside the budget. The spend is saved at once.

        What a long answer would cost is set aside first, so calls running at the same time count
        against each other. A call that is cancelled, times out or breaks off may still be billed,
        and nobody will say how much: it is charged an estimate.
        """
        self._take_step(node)
        providers = self.runtime.providers
        provider = providers.get(ref)
        request = replace(request, model=ref.model)
        reserved = providers.estimate(ref, request, provider, longest=True)
        while not budget.reserve(reserved, node):
            await self._call_ended.wait()
        cost: float | None = None
        started = time.monotonic()
        handled = sys.exc_info()[1]
        try:
            response = await provider.complete(request)
            cost = self._cost(ref, request, provider, response, node)
        except ProviderError as error:
            if error.usage is not None:  # answered, but unusably: still paid for
                unusable = ChatResponse(usage=error.usage)
                cost = self._cost(ref, request, provider, unusable, node)
            elif _not_billed(error, handled):
                cost = 0.0
            raise
        finally:  # also when this call is cancelled (a timeout, or the run being stopped)
            if cost is None:
                seconds = time.monotonic() - started
                cost = providers.estimate(ref, request, provider, seconds=seconds)
            budget.settle(reserved, cost)
            self._call_ended.set()  # wakes the calls that wait for room
            self._call_ended = asyncio.Event()
            if self.on_spend is not None:
                self.on_spend()
        if response.cut_off:
            self._check_cut_off(request, response, node)
        elif response.filtered and response.text.strip():
            self.warn(
                f"The provider's safety filter stopped the answer of {request.model}; the run "
                "goes on with the part there is. Change what the step asks for, or what it reads.",
                node,
            )
        self._check_all_read(ref, request, response, node)
        return _plain_response(response)

    def _check_all_read(
        self, ref: ModelRef, request: ChatRequest, response: ChatResponse, node: str | None
    ) -> None:
        """Say so when a model server on this computer seems to have cut the prompt.

        Ollama drops what does not fit its context and says nothing. Every word takes a token at
        least, so a prompt with more words than the tokens that were read was not read whole.
        """
        config = self.runtime.project.config.providers.get(ref.provider)
        if config is None or not is_local(config.base_url):
            return
        words = sum(len(message.content.split()) for message in request.messages)
        read = response.usage.input_tokens
        if _is_count(read) and 0 < read < words and words >= MIN_WORDS_TO_COMPARE:
            self.warn(
                f"{request.model} seems to have read only a part of what it was given: about "
                f"{read:,} tokens, and the text has {words:,} words. Its server probably cut the "
                "beginning. Start the server with a longer context, or give the step less to "
                "read; texo doctor shows how long the context is.",
                node,
            )

    def _cost(
        self,
        ref: ModelRef,
        request: ChatRequest,
        provider: Provider,
        response: ChatResponse,
        node: str | None,
    ) -> float:
        """What an answered call cost; an estimate if the answer does not say."""
        if isinstance(_answering(provider), Replayer):
            return 0.0  # paid when it was recorded
        providers = self.runtime.providers
        # Some gateways send null, no usage at all (which arrives here as zero tokens), or numbers
        # that cannot be right. A wrong count must not make a call free.
        said = response.usage
        usage = replace(
            said, input_tokens=said.input_tokens or 0, output_tokens=said.output_tokens or 0
        )
        if not (_is_count(usage.input_tokens) and _is_count(usage.output_tokens)):
            usage = Usage()
        if not (_is_count(usage.cached_tokens) and _is_count(usage.cache_write_tokens)):
            usage = replace(usage, cached_tokens=0, cache_write_tokens=0)
        if response.cost_usd is None and usage == Usage():
            cost = providers.estimate(ref, request, provider, response)
            if cost:
                _warn_no_usage(ref.provider, ref.model)
        else:
            cost = providers.cost(ref, replace(response, usage=usage))
        if not math.isfinite(cost) or cost < 0:
            raise RunError(
                f"The provider reported an impossible cost ({cost!r}).",
                "This is a bug in the provider adapter; please report it.",
                node=node,
                code="bad_cost",
            )
        return cost

    def _check_cut_off(
        self, request: ChatRequest, response: ChatResponse, node: str | None
    ) -> None:
        """What to do with an answer that ends at the model's length limit.

        Half a tool call is not run. Half a text is still of use, so the run goes on with it. Half
        an answer in JSON does not fit its schema, which ``check_reply`` finds.
        """
        if response.tool_calls:
            raise cut_off_call(whole_text(response.tool_calls[-1].name))
        if not response.text.strip():
            raise ProviderError(
                f"{request.model} reached its length limit before it wrote anything.",
                "Give it less to read or to think about, or use a model that allows longer "
                "answers.",
                code="cut_off",
            )
        if request.output_schema is None:
            self.warn(
                f"The answer of {request.model} was cut off at the model's length limit; the run "
                "goes on with the part there is. Ask for less at a time, or use a model that "
                "allows longer answers.",
                node,
            )

    def _take_step(self, node: str | None) -> None:
        if self.max_steps is not None and self.steps >= self.max_steps:
            raise BudgetError(
                f"The run used all {self.max_steps} model calls that the flow allows.",
                "Raise limits.max_steps in the flow, or give it less to do.",
                node=node,
            )
        self.steps += 1

    def may_delegate(self) -> bool:
        """Count one hand-off between agents; False when the flow's limit is reached."""
        if self.max_delegations is not None and self.delegations >= self.max_delegations:
            return False
        self.delegations += 1
        return True

    async def call_tool(
        self, name: str, arguments: Any, node: str | None, grant: Grant | None = None
    ) -> Any:
        """Run one registered tool after checking its input; its result must be plain JSON.

        ``grant`` is what the caller may reach (an agent's narrowed grant; the flow's for a
        tool node). A tool with a ``texo`` parameter receives a ``ToolContext`` bound to it.
        """
        config = self.runtime.tools.config(name)
        if config.mcp and not self.runtime.tools.is_given(name):
            return await self._call_server(name, arguments, node, grant or self.grant)
        if arguments is None and config.input_schema:
            arguments = {}  # no input: is that all right for the fields it declares?
        _check_tool_input(name, config, arguments, node)
        arguments = input_with_defaults(arguments, config.input_schema, f"tool '{name}'")
        function = self.runtime.tools.function(name)
        extra: dict[str, Any] = {}
        if _wants_context(function):
            from texoflow.tools import ToolContext  # noqa: PLC0415 - lazy

            extra[CONTEXT_PARAMETER] = ToolContext(
                self, grant if grant is not None else self.grant, name, config, node
            )
        try:
            if isinstance(arguments, Mapping):
                fields = config.input_schema or {}
                kwargs = {
                    str(k): v
                    for k, v in arguments.items()
                    # Null for an optional field means "left out": the function's default counts.
                    if v is not None or k not in fields or fields[k].required
                } | extra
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
                result = await self.in_thread(call)
                if inspect.isawaitable(result):
                    result = await result
        except RunError as error:
            if isinstance(error, PermissionDenied):
                self.emit("permission_denied", node, tool=name, message=error.message)
            raise
        # Tool code is the user's: any failure is reported, and sys.exit() must not end the app.
        except (Exception, SystemExit) as exc:  # noqa: BLE001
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

    async def _call_server(
        self, name: str, arguments: Any, node: str | None, grant: Grant
    ) -> dict[str, Any]:
        """Call the tool of an MCP server; see ``texoflow.mcp``."""
        lists = _THREADS.get()

        def started(call: Future[Any]) -> None:
            self.threads_started.add(node or name)
            for each in lists:
                each.append(call)

        try:
            return await self.servers.call(name, arguments, grant, node, started)
        except PermissionDenied as error:
            self.emit("permission_denied", node, tool=name, message=error.message)
            raise


def _plain_response(response: ChatResponse) -> ChatResponse:
    """A model's answer as text and values that can be saved, shown and sent on."""
    calls = tuple(
        replace(
            call,
            name=whole_text(call.name),
            arguments=ensure_json(call.arguments, "The model's tool call", outside=True),
        )
        for call in response.tool_calls
    )
    return replace(response, text=whole_text(response.text), tool_calls=calls)


def template_variables(value: Any, empty: Iterable[str] = ()) -> dict[str, Any]:
    """Names a template can use: the fields of a mapping input, plus ``input`` for all of it
    (unless one of the fields has that name). Fields in ``empty`` are null if they are missing."""
    variables: dict[str, Any] = {}
    if isinstance(value, Mapping):
        variables.update(dict.fromkeys(empty))
        variables.update({str(k): v for k, v in value.items()})
    variables.setdefault("input", value)
    return variables


def as_text(value: Any) -> str:
    """How an input value is shown to a model."""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, indent=2)


def prompt_with_input(
    prompt: str, value: Any, what: str, *, untrusted: bool = False, empty: Iterable[str] = ()
) -> str:
    """A prompt with its input: filled in when it uses {{ }}, otherwise appended.

    With ``untrusted``, every piece of the input is wrapped in ``<untrusted>`` tags. ``empty``
    names fields that are null in a template if the input lacks them.
    """
    if "{{" in prompt or "{%" in prompt:
        if untrusted:
            value = wrap_strings(value, "input")
        return render(prompt, template_variables(value, empty), what)
    if value is None:
        return prompt
    text = wrap(as_text(value), "input") if untrusted else as_text(value)
    return f"{prompt.rstrip()}\n\nInput:\n{text}"


def in_event_loop() -> bool:
    """Whether the caller is async code, where ``asyncio.run`` cannot be used."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


CONTEXT_PARAMETER = "texo"


def _wants_context(function: Callable[..., Any]) -> bool:
    try:
        return CONTEXT_PARAMETER in inspect.signature(function).parameters
    except (TypeError, ValueError):  # builtins without a signature
        return False


def _check_tool_input(name: str, config: ToolConfig, arguments: Any, node: str | None) -> None:
    """Refuse input that the tool did not declare, before any of its code runs."""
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
