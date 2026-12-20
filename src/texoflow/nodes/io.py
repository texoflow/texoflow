"""``tool`` calls a registered Python function; ``http`` calls a REST API on an allowed host."""

from __future__ import annotations

import json
from typing import Any, cast
from urllib.parse import urlsplit

from texoflow.errors import RunError
from texoflow.nodes.base import NodeCall
from texoflow.runtime.schema import problems
from texoflow.runtime.values import ensure_json, resolve
from texoflow.security.net import DEFAULT_TIMEOUT_S, check_url, fetch
from texoflow.security.permissions import host_allowed
from texoflow.spec.fields import object_of
from texoflow.spec.nodes import HttpNode, ToolNode


async def run_tool(call: NodeCall) -> Any:
    spec = cast(ToolNode, call.pn.spec)
    config = call.ctx.runtime.tools.config(spec.tool)
    value = resolve(spec.input, call.scope)
    result = await call.ctx.call_tool(spec.tool, value, call.id)
    if config.output_schema:
        found = problems(result, object_of(config.output_schema))
        if found:
            raise RunError(
                f"Tool '{spec.tool}' returned data that does not match its output_schema: "
                + "; ".join(found[:3])
                + ".",
                f"Fix the tool function, or its output_schema in [tools.{spec.tool}].",
                node=call.id,
                code="schema",
            )
    return result


async def run_http(call: NodeCall) -> Any:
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
    # The url is checked before the secret is even fetched.
    check_url(spec.url, has_secret=spec.auth is not None, node=call.id, what=what)
    headers = dict(spec.headers or {})
    if spec.auth is not None:
        secret = call.ctx.secrets.get(spec.auth.secret)
        if spec.auth.scheme == "bearer":
            headers["Authorization"] = f"Bearer {secret}"
        else:
            headers[spec.auth.header] = secret
    fetched = await fetch(
        spec.url,
        grant=call.ctx.grant,
        resolver=call.ctx.runtime.resolver,
        transport=call.ctx.runtime.http_transport,
        method=spec.method,
        params=query,
        json_body=body if body is not None and spec.method != "GET" else None,
        headers=headers,
        has_secret=spec.auth is not None,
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
            parsed = json.loads(text) if text.strip() else None
        except (json.JSONDecodeError, RecursionError):
            raise RunError(
                f"{what}: {host} did not return valid JSON.",
                "Set response: text on the node to read the body as text.",
                node=call.id,
                code="http",
            ) from None
    return ensure_json(
        {"status": fetched.status, "headers": fetched.headers, "body": parsed},
        f"{what} response",
    )


__all__ = ["host_allowed", "run_http", "run_tool"]
