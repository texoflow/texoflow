"""The Studio's JSON API. ``guard.Guard`` has already checked every request that gets here.

No route takes code, a file path or a shell command: they read and write flow, agent and layout
files through the spec models, run workflows that are saved in the project, and write one as a
Python file whose text and place the server decides.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict
from typing import Any, Literal, TypeVar, get_args

from pydantic import Field, ValidationError
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from texoflow.advisor import QUESTIONS, recommend
from texoflow.cli.scaffold import drawing, templates
from texoflow.errors import SpecError, TexoError
from texoflow.runtime.values import deeper_than
from texoflow.security.redact import log
from texoflow.spec.common import SpecModel
from texoflow.spec.explain import explain
from texoflow.spec.schema import SchemaKind, json_schema
from texoflow.spec.yamlio import MAX_NESTING
from texoflow.studio import export
from texoflow.studio.events import Hub
from texoflow.studio.guard import MAX_BODY_BYTES
from texoflow.studio.runs import Runs
from texoflow.studio.trial import Trials
from texoflow.studio.workspace import ConflictError, NotFoundError, Workspace

Handler = Callable[[Request], Awaitable[Response]]
B = TypeVar("B", bound=SpecModel)


class _Json(JSONResponse):
    """JSON in ASCII only. Half a character (a lone surrogate) in a request can then be named in
    the answer; as UTF-8 it could not be sent, and the error would end in a traceback."""

    def render(self, content: Any) -> bytes:
        return json.dumps(content, allow_nan=False, separators=(",", ":")).encode("ascii")


class SaveBody(SpecModel):
    """``revision`` is the one the editor loaded, or null to create a new file."""

    spec: dict[str, Any]
    revision: str | None


class LayoutBody(SpecModel):
    layout: dict[str, Any]


class CheckBody(SpecModel):
    spec: dict[str, Any]


class TryBody(SpecModel):
    """One test input: text, or the fields of the agent's input schema."""

    input: Any = None


class DraftBody(SpecModel):
    description: str = Field(min_length=1, max_length=2_000)


class AdviceBody(SpecModel):
    """One answer to each question of the offline wizard."""

    answers: dict[str, str] = Field(max_length=10)


class ExportBody(SpecModel):
    """``revision`` and ``accepted`` come from the file and the list of losses that were shown."""

    revision: str = Field(max_length=64)
    accepted: list[str] = Field(max_length=50)
    replace: bool = Field(default=False, strict=True)


class RunBody(SpecModel):
    """The workflow to run, and its inputs."""

    flow: str
    inputs: dict[str, Any] = Field(default_factory=dict)


class ResumeBody(SpecModel):
    """``approved`` answers the approval at ``node``; without them a failed run continues."""

    approved: bool | None = Field(default=None, strict=True)
    node: str | None = None
    note: str | None = Field(default=None, max_length=2_000)
    seal: str | None = Field(default=None, max_length=64)
    """From the pending value that was on screen."""


class Api:
    """The answers to the page's requests: files, runs, trials and events."""

    def __init__(self, workspace: Workspace, runs: Runs, hub: Hub, trials: Trials) -> None:
        self.workspace = workspace
        self.runs = runs
        self.hub = hub
        self.trials = trials

    def routes(self) -> list[Route]:
        """Every API route; ``tests/studio/test_routes.py`` pins this list."""
        return [
            self._route("GET", "/api/project", self.project),
            self._route("GET", "/api/schema/{kind}", self.schema),
            self._route("GET", "/api/flows", self.flows),
            self._route("GET", "/api/flows/{name}", self.flow),
            self._route("PUT", "/api/flows/{name}", self.save_flow),
            self._route("PUT", "/api/flows/{name}/layout", self.save_layout),
            self._route("POST", "/api/check/flow", self.check_flow),
            self._route("GET", "/api/flows/{name}/runs", self.recent_runs),
            self._route("GET", "/api/flows/{name}/export/{target}", self.show_export),
            self._route("POST", "/api/flows/{name}/export/{target}", self.write_export),
            self._route("GET", "/api/agents", self.agents),
            self._route("GET", "/api/agents/{name}", self.agent),
            self._route("PUT", "/api/agents/{name}", self.save_agent),
            self._route("POST", "/api/agents/{name}/try", self.try_agent),
            self._route("POST", "/api/drafts/agent", self.draft_agent),
            self._route("GET", "/api/templates", self.templates),
            self._route("POST", "/api/templates/{name}", self.add_template),
            self._route("GET", "/api/advice", self.questions),
            self._route("POST", "/api/advice", self.advise),
            self._route("POST", "/api/runs", self.start_run),
            self._route("GET", "/api/runs/{run_id}", self.run),
            self._route("POST", "/api/runs/{run_id}/resume", self.resume_run),
            self._route("POST", "/api/runs/{run_id}/stop", self.stop_run),
            self._route("GET", "/api/events", self.events),
        ]

    def _route(self, method: Literal["GET", "PUT", "POST"], path: str, handler: Handler) -> Route:
        return Route(path, self._safely(handler), methods=[method])

    def _safely(self, handler: Handler) -> Handler:
        """Errors become JSON with a fix. Nothing unexpected shows more than its type."""

        async def call(request: Request) -> Response:
            try:
                return await handler(request)
            except TexoError as exc:
                return self._error(exc)
            except Exception as exc:  # noqa: BLE001 - a traceback could hold a key
                kind = type(exc).__name__
                log.error("texoflow: the Studio could not answer a request: %s", kind)
                return self._error(
                    TexoError(
                        f"Unexpected error: {kind}.",
                        "Please report it at https://github.com/texoflow/texoflow/issues.",
                        code="internal",
                    ),
                    status=500,
                )

        return call

    def _error(self, exc: TexoError, status: int = 400) -> Response:
        if isinstance(exc, NotFoundError):
            status = 404
        elif isinstance(exc, ConflictError):
            status = 409
        found = exc.diagnostics if isinstance(exc, SpecError) else [exc.diagnostic]
        shown = [self.workspace.diagnostic(d) for d in found]
        return _Json({"error": {**shown[0], "diagnostics": shown}}, status_code=status)

    # ------------------------------------------------------------- project

    async def project(self, request: Request) -> Response:
        return _Json(await asyncio.to_thread(self.workspace.overview))

    async def schema(self, request: Request) -> Response:
        kind = request.path_params["kind"]
        if kind not in get_args(SchemaKind):
            raise NotFoundError(
                "There is no such format.",
                f"Use one of these: {', '.join(get_args(SchemaKind))}.",
                code="not_found",
            )
        return _Json(json_schema(kind))

    async def templates(self, request: Request) -> Response:
        found = await asyncio.to_thread(templates)
        keys = ("name", "title", "description", "flow")
        drawn = await asyncio.to_thread(lambda: {name: drawing(name) for name in found})
        return _Json([{k: getattr(t, k) for k in keys} | drawn[t.name] for t in found.values()])

    async def add_template(self, request: Request) -> Response:
        """Copy a bundled template into the project. Existing files are never overwritten."""
        await _body(request)
        name = request.path_params["name"]
        known = await asyncio.to_thread(templates)
        if name not in known:
            raise NotFoundError(
                "There is no such template.", f"Pick one of: {', '.join(known)}.", code="not_found"
            )
        written = await asyncio.to_thread(self.workspace.add_template, name)
        return _Json({"flow": known[name].flow, "created": written.created, "kept": written.kept})

    async def questions(self, request: Request) -> Response:
        return _Json([asdict(question) for question in QUESTIONS])

    async def advise(self, request: Request) -> Response:
        """The offline wizard: rules only, no model and no network."""
        body = _parse(AdviceBody, await _body(request))
        return _Json(asdict(recommend(body.answers)))

    # ----------------------------------------------------- flows and agents

    async def flows(self, request: Request) -> Response:
        return _Json(await asyncio.to_thread(self.workspace.flows))

    async def flow(self, request: Request) -> Response:
        return _Json(await asyncio.to_thread(self.workspace.flow, request.path_params["name"]))

    async def save_flow(self, request: Request) -> Response:
        body = _parse(SaveBody, await _body(request))
        name = request.path_params["name"]
        return _Json(
            await asyncio.to_thread(self.workspace.save_flow, name, body.spec, body.revision)
        )

    async def save_layout(self, request: Request) -> Response:
        body = _parse(LayoutBody, await _body(request))
        name = request.path_params["name"]
        return _Json(await asyncio.to_thread(self.workspace.save_layout, name, body.layout))

    async def check_flow(self, request: Request) -> Response:
        body = _parse(CheckBody, await _body(request))
        return _Json(await asyncio.to_thread(self.workspace.check_flow, body.spec))

    async def show_export(self, request: Request) -> Response:
        name, target = request.path_params["name"], request.path_params["target"]
        return _Json(await asyncio.to_thread(export.preview, self.workspace, name, target))

    async def write_export(self, request: Request) -> Response:
        """Write the file that was shown, to its usual place in the project folder."""
        body = _parse(ExportBody, await _body(request))
        name, target = request.path_params["name"], request.path_params["target"]
        return _Json(
            await asyncio.to_thread(export.write, self.workspace, name, target, **body.model_dump())
        )

    async def agents(self, request: Request) -> Response:
        return _Json(await asyncio.to_thread(self.workspace.agents))

    async def agent(self, request: Request) -> Response:
        return _Json(await asyncio.to_thread(self.workspace.agent, request.path_params["name"]))

    async def save_agent(self, request: Request) -> Response:
        body = _parse(SaveBody, await _body(request))
        name = request.path_params["name"]
        return _Json(
            await asyncio.to_thread(self.workspace.save_agent, name, body.spec, body.revision)
        )

    async def try_agent(self, request: Request) -> Response:
        body = _parse(TryBody, await _body(request))
        return _Json(await self.trials.try_agent(request.path_params["name"], body.input))

    async def draft_agent(self, request: Request) -> Response:
        body = _parse(DraftBody, await _body(request))
        return _Json(await self.trials.draft_agent(body.description))

    # ---------------------------------------------------------------- runs

    async def recent_runs(self, request: Request) -> Response:
        return _Json(await asyncio.to_thread(self.runs.recent, request.path_params["name"]))

    async def start_run(self, request: Request) -> Response:
        body = _parse(RunBody, await _body(request))
        return _Json({"run_id": await self.runs.start(body.flow, body.inputs)})

    async def run(self, request: Request) -> Response:
        return _Json(await asyncio.to_thread(self.runs.get, request.path_params["run_id"]))

    async def resume_run(self, request: Request) -> Response:
        body = _parse(ResumeBody, await _body(request))
        if (body.approved is None) != (body.node is None):
            raise TexoError(
                "An answer needs both the step it is for and approved: true or false.",
                "Send node and approved together.",
                code="bad_request",
            )
        run_id = await self.runs.resume(request.path_params["run_id"], **body.model_dump())
        return _Json({"run_id": run_id})

    async def stop_run(self, request: Request) -> Response:
        await _body(request)
        run_id = request.path_params["run_id"]
        await self.runs.stop(run_id)
        return _Json(await asyncio.to_thread(self.runs.get, run_id))

    async def events(self, request: Request) -> Response:
        if self.hub.full:
            raise TexoError(
                "Too many Studio pages are open.", "Close some of them.", code="too_many_pages"
            )
        return StreamingResponse(self.hub.stream(), media_type="text/event-stream")


async def _body(request: Request) -> dict[str, Any]:
    """The request's JSON object, within the size limit."""
    kind = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if kind != "application/json":
        raise TexoError("The request must be JSON.", "Send application/json.", code="bad_request")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_BODY_BYTES:
            raise TexoError(
                f"The request is larger than {MAX_BODY_BYTES:,} bytes.",
                "Move long prompts into prompts/*.md files.",
                code="too_large",
            )
    try:
        parsed = json.loads(data)
    except (ValueError, RecursionError):
        raise TexoError(
            "The request is not valid JSON.", "Send one JSON object.", code="bad_request"
        ) from None
    if not isinstance(parsed, dict):
        raise TexoError(
            "The request is not a JSON object.", "Send one JSON object.", code="bad_request"
        )
    if deeper_than(parsed, MAX_NESTING):
        raise TexoError(
            f"The request is nested more than {MAX_NESTING} levels deep.",
            "Use a simpler structure.",
            code="too_deep",
        )
    return parsed


def _parse(model: type[B], data: Mapping[str, Any]) -> B:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        first = exc.errors(include_input=False, include_url=False)[0]
        where = ".".join(str(p) for p in first["loc"]) or "The request"
        raise TexoError(*explain(first, where), code="bad_request") from None
