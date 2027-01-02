"""The MCP servers of one run: started at the first call, kept open, and ended with the run.

Each server belongs to one task, which opens the connection, compares the tools with ``mcp.lock``
and closes it again; the SDK asks for that. Calls wait beside it, so a step that is stopped never
takes the server down with it.

A call that was sent and not answered may have taken effect. It ends the step for good
(``OutcomeUnknown``), since every kind of second try could do the same thing twice.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
from collections.abc import AsyncIterator, Callable, Coroutine
from concurrent.futures import Future
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from texoflow._version import __version__
from texoflow.errors import OutcomeUnknown, RunError, ToolUnusable
from texoflow.mcp import launch, trust
from texoflow.mcp.folders import working_folder
from texoflow.mcp.lock import Definition
from texoflow.mcp.results import answered_with_error, checked_arguments, plain_result
from texoflow.project import Project
from texoflow.security.hidden import visible
from texoflow.security.net import Resolver, system_resolver
from texoflow.security.permissions import Grant, denied
from texoflow.security.redact import redact, unlogged
from texoflow.spec.common import SECRET_PREFIX, Permissions

if TYPE_CHECKING:
    from mcp import Client
    from texoflow.mcp.http import CheckedTransport
    from texoflow.runtime.context import Tools
    from texoflow.security.secrets import Secrets

START_LIMIT_S = 120.0
"""The first start of a package is also its download."""
CLOSE_LIMIT_S = 15.0
MAX_PAGES = 20
MAX_TOOLS = 1_000
SHOWN_CHARS = 300
_LIBRARIES = ("mcp", "client", "httpx2", "httpcore2", "httpcore")
"""They log whole messages and addresses."""
T = TypeVar("T")


def _in_task(work: Coroutine[Any, Any, T]) -> asyncio.Task[T]:
    """Run ``work`` apart from the caller's context.

    The SDK sends the caller's tracing context along, which an app may have filled with its own
    data, and logs what it does.
    """

    async def quiet() -> T:
        with unlogged(*_LIBRARIES):
            return await work

    return asyncio.create_task(quiet(), context=contextvars.Context())


def sdk() -> None:
    """Raise, with the command to type, unless the ``[mcp]`` extra is installed."""
    try:
        import httpcore2  # noqa: F401, PLC0415 - its loggers must be there to be silenced
        import httpx2  # noqa: F401, PLC0415 - only looked for

        import mcp  # noqa: F401, PLC0415 - only looked for
    except ModuleNotFoundError as exc:
        raise ToolUnusable(
            f"Tools from MCP servers need the package '{exc.name}', which is not installed.",
            'Install it with: pip install "texoflow[mcp]"',
            code="missing_package",
        ) from None


class Connection:
    """One server, from its start to its end."""

    def __init__(self, servers: Servers, server: str, grant: Grant) -> None:
        self.servers = servers
        self.server = server
        self.what = f"MCP server '{server}'"
        self.client: Client | None = None
        self.transport: CheckedTransport | None = None
        self.failure: RunError | None = None
        self._grant = grant
        self._settled = asyncio.Event()
        self._end = asyncio.Event()
        self.task = _in_task(self._hold())

    @property
    def over(self) -> bool:
        """Whether a new call needs a new connection."""
        return self._end.is_set() or self.task.done()

    def end(self) -> None:
        """Ask the task to close the connection."""
        self._end.set()

    async def ready(self) -> Client:
        """The open connection, or the reason why there is none."""
        await self._settled.wait()
        if self.client is None or self.failure is not None:
            raise self._why()
        return self.client

    def _why(self) -> RunError:
        """A new error each time: several steps can wait for the same server."""
        error = self.failure or RunError(f"The {self.what} ended.", "Start a new run.")
        return ToolUnusable(
            error.message, error.fix, code=error.diagnostic.code, retryable=error.retryable
        )

    async def _hold(self) -> None:
        errors: launch.ErrorOutput | None = None
        try:
            # The limit holds for the start only. It is not one of anyio's: theirs would have to
            # end before the connection, which opens inside it.
            async with asyncio.timeout(START_LIMIT_S) as limit, AsyncExitStack() as stack:
                if self.servers.project.config.mcp[self.server].command:
                    errors = launch.ErrorOutput()
                    stack.callback(errors.release)
                client = await stack.enter_async_context(self._connect(errors))
                await compare(client, self.server, self.servers.definitions(self.server))
                self.client = client
                limit.reschedule(None)
                self._settled.set()
                await self._end.wait()
        except BaseException as exc:
            self.failure = await self._explain(exc, errors)
            if isinstance(exc, asyncio.CancelledError):
                raise
        finally:
            self._settled.set()

    @asynccontextmanager
    async def _connect(self, errors: launch.ErrorOutput | None) -> AsyncIterator[Client]:
        """Check once more that this is what the person agreed to, then start or reach it."""
        from mcp_types import Implementation  # noqa: PLC0415 - as above

        from mcp import Client  # noqa: PLC0415 - an extra, and slow to import

        start = await asyncio.to_thread(self.servers.verify, self.server)
        async with AsyncExitStack() as stack:
            if start is not None and errors is not None:
                folder = await asyncio.to_thread(stack.enter_context, working_folder())
                transport = self._program(start, folder, errors)
            else:
                transport = self._service(stack)
            yield await stack.enter_async_context(
                Client(
                    transport,
                    client_info=Implementation(name="texoflow", version=__version__),
                    validate_tool_results=False,  # a pattern in a schema could run for ever
                    input_required_max_rounds=1,
                    cache=None,
                )
            )

    def _program(self, start: launch.Start, folder: Path, errors: launch.ErrorOutput) -> Any:
        from mcp.client.stdio import stdio_client  # noqa: PLC0415 - as above

        from mcp import StdioServerParameters  # noqa: PLC0415 - an extra

        servers, config = self.servers, self.servers.project.config.mcp[self.server]
        environment = start.environment(servers.project, config, self.server, folder)
        return stdio_client(
            StdioServerParameters(
                command=str(start.program),
                args=list(start.python_cache(folder, launch.python_script(config))),
                env=launch.add_secrets(environment, config, servers.secrets.get),
                cwd=folder,
            ),
            errlog=errors.writer,
        )

    def _service(self, stack: AsyncExitStack[bool | None]) -> Any:
        from mcp.client.streamable_http import streamable_http_client  # noqa: PLC0415 - an extra

        from texoflow.mcp.http import CheckedTransport, http_client  # noqa: PLC0415 - as above

        config = self.servers.project.config.mcp[self.server]
        url = config.url or ""

        def authorize(host: str, local: bool) -> dict[str, str]:
            if config.token is None:
                return {}
            name = config.token.removeprefix(SECRET_PREFIX)
            token = self.servers.secrets.get_for(name, host, local=local)
            header = config.token_header
            return {header: token} if header else {"Authorization": f"Bearer {token}"}

        self.transport = CheckedTransport(
            url,
            what=self.what,
            grant=self._grant,
            resolver=self.servers.resolver,
            authorize=authorize,
        )
        client = http_client(self.transport, config.timeout_s)
        stack.push_async_callback(client.aclose)
        return streamable_http_client(url, http_client=client)

    async def _explain(self, exc: BaseException, errors: launch.ErrorOutput | None) -> RunError:
        """The failure in our words, with the end of what the program wrote."""
        if self.transport is not None and self.transport.refused is not None:
            return self.transport.refused
        if own := _own_error(exc):
            return own
        said = await asyncio.to_thread(errors.text) if errors is not None else ""
        said = " | ".join(line.strip() for line in said.split("\n") if line.strip())
        reason = (
            f"it was not ready after {START_LIMIT_S:g} s"
            if isinstance(exc, TimeoutError)
            else _reason(exc)
        )
        verb = "could not be reached" if errors is None else "did not start"
        return RunError(
            f"The {self.what} {verb}: {reason}." + (f" It wrote: {said}" if said else ""),
            f"Check the settings under [mcp.{self.server}] in texo.toml, and whether it works "
            f"with: texo mcp trust {self.server}",
            code="mcp_start",
            retryable=True,
        )


def _own_error(exc: BaseException) -> RunError | None:
    """One of our errors, also from inside a group that the SDK's tasks made."""
    if isinstance(exc, RunError):
        return exc
    if isinstance(exc, BaseExceptionGroup):
        return next((own for inner in exc.exceptions if (own := _own_error(inner))), None)
    return None


def _reason(exc: BaseException) -> str:
    """What went wrong, as one short line. Parts of it can come from the server."""
    while isinstance(exc, BaseExceptionGroup):
        exc = exc.exceptions[0]
    text = _line(str(exc))
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def _line(text: str) -> str:
    """Text from outside as one short line."""
    return " ".join(visible(redact(text)).split()).rstrip(".")[:SHOWN_CHARS]


# ---------------------------------------------------------------- the tools it offers


def definition_of(tool: Any) -> Definition:
    """What the SDK read about a tool, as it is kept in ``mcp.lock``."""
    said = tool.annotations
    hints = said.model_dump(mode="json", by_alias=True, exclude_none=True) if said else {}
    return Definition(
        description=tool.description or "",
        input_schema=tool.input_schema,
        output_schema=tool.output_schema,
        title=tool.title or "",
        hints=hints or None,
    )


async def offered(client: Client, server: str) -> dict[str, Definition]:
    """Every tool of a server, by name."""
    found: dict[str, Definition] = {}
    cursor: str | None = None
    for _ in range(MAX_PAGES):
        page = await client.list_tools(cursor=cursor)
        for tool in page.tools:
            if tool.name in found:
                raise ToolUnusable(
                    f"The MCP server '{server}' offers two tools named "
                    f"'{visible(tool.name)[:100]}'.",
                    "Nobody could tell which one is called. Report it to the makers of the server.",
                    code="mcp_changed",
                )
            found[tool.name] = definition_of(tool)
        cursor = page.next_cursor
        if cursor is None:
            return found
        if len(found) > MAX_TOOLS:
            break
    raise ToolUnusable(
        f"The MCP server '{server}' offers more than {MAX_TOOLS:,} tools, or its list does not "
        "end.",
        "Start it with fewer tools, if it has a setting for that.",
        code="mcp_changed",
    )


async def compare(client: Client, server: str, expected: dict[str, Definition]) -> None:
    """Refuse a server whose tools are not those a person read."""
    found = await offered(client, server)
    for name, known in expected.items():
        if name not in found:
            what = "is no longer offered"
        elif _text(found[name].compared) != _text(known.compared):
            parts = [
                k for k, v in known.compared.items() if _text(v) != _text(found[name].compared[k])
            ]
            what = f"has another {' and '.join(parts).replace('_', ' ')}"
        else:
            continue
        raise ToolUnusable(
            f"The tool '{name}' of the MCP server '{server}' {what} than the one in mcp.lock."
            if name in found
            else f"The tool '{name}' of the MCP server '{server}' {what}.",
            f"See what is new, and decide, with: texo mcp trust {server}",
            code="mcp_changed",
        )


def _text(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=True)


# ---------------------------------------------------------------- all servers of a run


class Servers:
    """What a run knows about its MCP servers."""

    def __init__(
        self,
        tools: Tools,
        secrets: Secrets,
        warn: Callable[[str, str | None], None],
        resolver: Resolver | None = None,
    ) -> None:
        self.tools = tools
        self.project = tools.project
        self.secrets = secrets
        self.resolver = resolver or system_resolver
        self._warn = warn
        self._current: dict[str, Connection] = {}
        self._all: list[Connection] = []
        self._closed = False

    def definitions(self, server: str) -> dict[str, Definition]:
        """The tools of a server that this project uses, as they are in ``mcp.lock``."""
        known = self.project.lock().servers.get(server, {})
        used = {tool.server_tool for tool in self.project.config.tools_of(server).values()}
        return {name: known[name] for name in sorted(used) if name in known}

    def verify(self, server: str) -> launch.Start | None:
        """Raise unless the server is, at this moment, what was loaded and what is trusted."""
        pinned = trust.pin(self.project, server)
        if pinned.hash != self.tools.server_hash(server):
            raise ToolUnusable(
                f"The MCP server '{server}' changed after this workflow was loaded.",
                "Load it again and start a new run. A run that was already going must not go on "
                "with a server nobody saw.",
                code="tool_changed",
            )
        command = self.project.config.mcp[server].command
        start = launch.prepare(self.project, server) if command else None
        if trust.check(self.project, pinned, str(start.program) if start else ""):
            self._warn(f"the MCP server '{server}' is trusted through {trust.ENV_TRUST}", None)
        return start

    def check_before_start(self, tools: set[str]) -> None:
        """Look at every server of these tools before a run begins, so nothing is paid in vain."""
        used = {
            server
            for name in tools
            if not self.tools.is_given(name) and (server := self.project.config.tools[name].server)
        }
        if used:
            sdk()
        for server in sorted(used):
            self.verify(server)

    def _check_permissions(self, server: str, grant: Grant, node: str | None) -> None:
        """The caller must be allowed everything that the server has: its host and its secrets."""
        config = self.project.config.mcp[server]
        what = f"MCP server '{server}'"
        if config.host is not None:
            grant.check_host(config.host, node=node, what=what)
        for name in config.secrets:
            if launch.is_model_key(self.project, name):
                denied(
                    f"{what} would get '{name}', a model provider's key.",
                    "Model keys are only sent to their model provider. Store a separate key for "
                    "the server with: texo secrets set <name>",
                    node,
                )
            grant.check_secret(name, node=node)

    async def call(
        self,
        name: str,
        arguments: Any,
        grant: Grant,
        node: str | None,
        started: Callable[[Future[Any]], None],
    ) -> dict[str, Any]:
        """Call one tool and return ``{text, data}``.

        ``started`` is told about the call, so that a step whose time runs out while it is under
        way is not tried again.
        """
        config = self.project.config.tools[name]
        server = config.server or ""
        self._check_permissions(server, grant, node)
        definition = self.definitions(server).get(config.server_tool)
        if definition is None:
            raise ToolUnusable(
                f"mcp.lock does not say what the tool '{config.server_tool}' of the MCP server "
                f"'{server}' is.",
                f"Look at it and decide with: texo mcp trust {server}",
                node=node,
                code="mcp_trust",
            )
        given = checked_arguments(name, definition, arguments, node)
        connection = self.connection(server, grant)
        client = await connection.ready()
        if connection.transport is not None and grant not in connection.transport.grants:
            connection.transport.grants.append(grant)
        under_way: Future[Any] = Future()
        started(under_way)
        work = _in_task(client.call_tool(config.server_tool, given))
        work.add_done_callback(lambda task: _settle(task, under_way, name, node))
        result = await self._answer(work, connection, name, node)
        return plain_result(name, result, node)

    def connection(self, server: str, grant: Grant) -> Connection:
        if self._closed:
            raise ToolUnusable(
                f"The MCP server '{server}' was asked for after the run had ended.",
                "This looks like a bug in Texo Flow; please report it with the flow file.",
                code="internal",
            )
        connection = self._current.get(server)
        if connection is None or connection.over:
            sdk()
            connection = Connection(self, server, grant)
            self._current[server] = connection
            self._all.append(connection)
        return connection

    async def _answer(
        self, work: asyncio.Task[Any], connection: Connection, name: str, node: str | None
    ) -> Any:
        """Wait for the answer, for the end of the connection or for the time to run out."""
        limit = self.project.config.mcp[connection.server].timeout_s
        try:
            await asyncio.wait(
                {work, connection.task}, timeout=limit, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            if not work.done():
                work.cancel()
        if not work.done():
            gone = connection.task.done()
            reason = "its server ended" if gone else f"there was no answer within {limit:g} s"
            raise _unknown(name, reason, node)
        try:
            return work.result()
        except asyncio.CancelledError:
            raise _unknown(name, "its server ended", node) from None
        except Exception as exc:  # noqa: BLE001 - every failure is told apart below
            raise self._failed(exc, connection, name, node) from None

    def _failed(
        self, exc: Exception, connection: Connection, name: str, node: str | None
    ) -> RunError:
        from mcp.shared.exceptions import (  # noqa: PLC0415 - as above
            ConnectionClosedError,
            MCPError,
            RequestTimeoutError,
            SessionNotFoundError,
        )
        from mcp_types import (  # noqa: PLC0415 - an extra
            CONNECTION_CLOSED,
            INVALID_PARAMS,
            INVALID_REQUEST,
            METHOD_NOT_FOUND,
            PARSE_ERROR,
        )

        from texoflow.mcp.http import MAYBE_DONE  # noqa: PLC0415 - needs the extra

        refused = connection.transport.refused if connection.transport is not None else None
        if refused is not None:
            connection.end()
            return ToolUnusable(
                refused.message, refused.fix, node=node, code=refused.diagnostic.code
            )
        if isinstance(exc, SessionNotFoundError):  # not done: the service had forgotten us
            connection.end()
            return ToolUnusable(
                f"The {connection.what} ended its session.",
                "Run the step again; it then starts a new one.",
                node=node,
                code="mcp_start",
                retryable=True,
            )
        if isinstance(exc, MCPError) and not isinstance(
            exc, ConnectionClosedError | RequestTimeoutError
        ):
            code, said = exc.error.code, exc.error.message
            if code == PARSE_ERROR:  # said by the SDK itself
                return _unknown(name, "its answer cannot be read", node)
            if code == MAYBE_DONE:  # said by our own transport
                return _unknown(name, f"its server answered with {_line(said)}", node)
            if code != CONNECTION_CLOSED:  # the SDK says that one about a broken stream
                not_done = code in {INVALID_PARAMS, INVALID_REQUEST, METHOD_NOT_FOUND}
                return answered_with_error(name, said, node, retryable=not_done)
        connection.end()
        return _unknown(name, f"the connection broke ({_reason(exc)})", node)

    async def close(self) -> None:
        """End every server. Returns when they are gone, or after a while in any case."""
        self._closed = True
        tasks = {connection.task for connection in self._all}
        for connection in self._all:
            connection.end()
        if not tasks:
            return
        _, left = await asyncio.wait(tasks, timeout=CLOSE_LIMIT_S)
        for task in left:
            task.cancel()
        if left:  # so that the SDK can still end the program
            await asyncio.wait(left, timeout=CLOSE_LIMIT_S / 3)


class _Look(Servers):
    """Opens a server that a person agreed to start, only to see what it offers."""

    def __init__(
        self, project: Project, seen: trust.Pin, start: launch.Start | None, secrets: Secrets
    ) -> None:
        from texoflow.runtime.context import Tools  # noqa: PLC0415 - it imports this module

        super().__init__(Tools(project), secrets, lambda message, node: None)
        self._seen, self._start = seen, start

    def verify(self, server: str) -> launch.Start | None:
        """The person has just looked at it: it must still be that."""
        command = self.project.config.mcp[server].command
        start = launch.prepare(self.project, server) if command else None
        if trust.pin(self.project, server).hash != self._seen.hash or start != self._start:
            raise ToolUnusable(
                f"The MCP server '{server}' changed while you were looking at it.",
                f"Nothing was started. Run it again: texo mcp trust {server}",
                code="mcp_changed",
            )
        return start

    def definitions(self, server: str) -> dict[str, Definition]:
        """Nothing to compare with yet."""
        return {}


async def look(
    project: Project, seen: trust.Pin, start: launch.Start | None
) -> dict[str, Definition]:
    """Start or reach a server, and return all of its tools. Nobody is asked here."""
    from texoflow.security.secrets import Secrets, default_source  # noqa: PLC0415 - as above

    server = seen.server
    config = project.config.mcp[server]
    hosts = [config.host] if config.host else []
    grant = Grant.of(
        Permissions(network=hosts, private_network=True, secrets=list(config.secrets)),
        "person at the terminal",
    )
    secrets = Secrets(default_source(project.root), frozenset(config.secrets))
    servers = _Look(project, seen, start, secrets)
    try:
        client = await servers.connection(server, grant).ready()
        async with asyncio.timeout(START_LIMIT_S):
            return await _in_task(offered(client, server))
    finally:
        await servers.close()


def _settle(task: asyncio.Task[Any], under_way: Future[Any], name: str, node: str | None) -> None:
    """Say that a call is over, and look at its error, which asyncio would log otherwise.

    One that was stopped, because another part of the step failed, may have taken effect. The step
    sees that here and is not tried again.
    """
    if task.cancelled():
        reason = "another part of the step failed before it had answered"
        under_way.set_exception(_unknown(name, reason, node))
        return
    task.exception()
    under_way.set_result(None)


def _unknown(name: str, reason: str, node: str | None) -> OutcomeUnknown:
    return OutcomeUnknown(
        f"Tool '{name}' was called, but {reason}. It may have taken effect all the same.",
        "Look at what it did before you run it again; texo resume would call it once more. If it "
        "only needs longer, raise timeout_s of its server in texo.toml.",
        node=node,
    )


__all__ = ["Connection", "Servers", "compare", "definition_of", "look", "offered", "sdk"]
