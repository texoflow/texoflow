"""``tool`` calls a registered Python function; ``http`` calls a REST API on an allowed host."""

from __future__ import annotations

import json
from typing import Any, cast
from urllib.parse import urlsplit

from texoflow.errors import RunError
from texoflow.nodes.base import NodeCall
from texoflow.runtime.schema import problems, with_defaults
from texoflow.runtime.values import ensure_json, resolve
from texoflow.security.net import DEFAULT_TIMEOUT_S, fetch
from texoflow.security.permissions import denied, is_provider_key
from texoflow.security.redact import redact_value
from texoflow.spec.fields import object_of
from texoflow.spec.nodes import HttpAuth, HttpNode, ToolNode


async def run_tool(call: NodeCall) -> Any:
    """Call a registered tool, with its input and output checked against its schemas."""
    spec = cast(ToolNode, call.pn.spec)
    config = call.ctx.runtime.tools.config(spec.tool)
    value = resolve(spec.input, call.scope)
    result = await call.ctx.call_tool(spec.tool, value, call.id)
    if config.output_schema:
        expected = object_of(config.output_schema)
        found = problems(result, expected)
        if found:
            raise RunError(
                f"Tool '{spec.tool}' returned data that does not match its output_schema: "
                + "; ".join(found[:3])
                + ".",
                f"Fix the tool function, or its output_schema in [tools.{spec.tool}].",
                node=call.id,
                code="schema",
            )
        result = with_defaults(result, expected)
    return result


def _auth_header(call: NodeCall, auth: HttpAuth, host: str, local: bool) -> dict[str, str]:
    """The header with the node's secret, if that secret may go to ``host``."""
    if is_provider_key(call.ctx.runtime.project, auth.secret):  # lint says so too
        denied(
            f"HTTP node '{call.id}' would send '{auth.secret}', a model provider's key.",
            "Model keys are only sent to their model provider. Store a separate key for this "
            f"request with: texo secrets set <name> --host {host}",
            call.id,
        )
    secret = call.ctx.secrets.get_for(auth.secret, host, local=local, node=call.id)
    if auth.scheme == "bearer":
        return {"Authorization": f"Bearer {secret}"}
    return {auth.header: secret}


async def run_http(call: NodeCall) -> Any:
    """Send one request to an address that is fixed in the file."""
    spec = cast(HttpNode, call.pn.spec)
    what = f"HTTP node '{call.id}'"
    query = resolve(spec.query, call.scope)
    body = resolve(spec.body, call.scope)
    if query is not None and not isinstance(query, dict):
        raise RunError(
            f"{what} query must be a mapping of names to values.",
            "Write query: {name: value}.",
            node=call.id,
        )
    auth = spec.auth
    fetched = await fetch(
        spec.url,
        grant=call.ctx.grant,
        resolver=call.ctx.runtime.resolver,
        transport=call.ctx.runtime.http_transport,
        method=spec.method,
        params=query,
        json_body=body if body is not None and spec.method != "GET" else None,
        headers=spec.headers,
        has_secret=auth is not None,
        # Called by fetch with the host it is about to connect to, after every other check.
        authorize=(lambda host, local: _auth_header(call, auth, host, local)) if auth else None,
        max_bytes=spec.max_bytes,
        timeout_s=spec.timeout_s or DEFAULT_TIMEOUT_S,
        node=call.id,
        what=what,
    )
    host = urlsplit(spec.url).hostname
    text = fetched.body.decode(fetched.encoding, errors="replace")
    if spec.response == "text":
        parsed: Any = text
    else:
        try:
            text = text.removeprefix("\ufeff")  # a byte order mark, as some Windows servers send
            parsed = json.loads(text) if text.strip() else None
        except (ValueError, RecursionError):  # ValueError: also a number with 5,000 digits
            raise RunError(
                f"{what}: {host} did not return valid JSON.",
                "Set response: text on the node to read the body as text.",
                node=call.id,
                code="http",
            ) from None
    # A server may send back the key it was given; a later step could then pass it to any host.
    response = {"status": fetched.status, "headers": fetched.headers, "body": parsed}
    return redact_value(ensure_json(response, f"{what} response", outside=True))
