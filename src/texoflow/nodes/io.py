"""``tool`` calls a registered Python function; ``http`` calls a REST API on an allowed host."""

from __future__ import annotations

import json
import zlib
from typing import Any, cast
from urllib.parse import urlsplit

from texoflow.errors import PermissionDenied, RunError
from texoflow.nodes.base import NodeCall
from texoflow.runtime.schema import problems
from texoflow.runtime.values import ensure_json, resolve
from texoflow.spec.fields import object_of
from texoflow.spec.nodes import HttpNode, ToolNode

DEFAULT_HTTP_TIMEOUT_S = 30.0
_DROPPED_RESPONSE_HEADERS = frozenset({"set-cookie", "set-cookie2"})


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


def host_allowed(host: str, allowed: tuple[str, ...]) -> bool:
    """Exact host names, or ``*.example.com`` for its subdomains (not example.com itself)."""
    host = host.lower().rstrip(".")
    for entry in allowed:
        pattern = entry.lower().rstrip(".")
        if pattern.startswith("*."):
            if host.endswith(pattern[1:]) and host != pattern[2:]:
                return True
        elif host == pattern:
            return True
    return False


def _check_url(url: str, call: NodeCall, *, has_secret: bool) -> str:
    import httpx  # noqa: PLC0415 - lazy

    parts = urlsplit(url)
    try:
        parsed = httpx.URL(url)  # the parser that sends the request decides the host
    except httpx.InvalidURL:
        parsed = None
    if (
        parsed is None
        or parts.scheme not in {"https", "http"}
        or not parts.hostname
        or parsed.host.lower() != parts.hostname.lower()
    ):
        raise RunError(
            f"HTTP node '{call.id}' url is not a full web address.",
            "Write it like https://api.example.com/items.",
            node=call.id,
            code="bad_url",
        )
    if parts.username or parts.password:
        raise PermissionDenied(
            f"HTTP node '{call.id}' url contains a user name or password.",
            "Use auth: {secret: <name>} instead of credentials in the url.",
            node=call.id,
        )
    if has_secret and parts.scheme != "https":
        raise PermissionDenied(
            f"HTTP node '{call.id}' would send a secret over plain http://.",
            "Use https://.",
            node=call.id,
        )
    if not host_allowed(parts.hostname, call.ctx.network):
        raise PermissionDenied(
            f"HTTP node '{call.id}' may not call {parts.hostname}: "
            "it is not in permissions.network.",
            f"Add {parts.hostname} to permissions.network in the flow if this call is intended.",
            node=call.id,
        )
    return parts.hostname


async def run_http(call: NodeCall) -> Any:
    import httpx  # noqa: PLC0415 - imported lazily (keeps 'import texoflow' fast)

    spec = cast(HttpNode, call.pn.spec)
    host = _check_url(spec.url, call, has_secret=spec.auth is not None)
    query = resolve(spec.query, call.scope)
    body = resolve(spec.body, call.scope)
    if query is not None and not isinstance(query, dict):
        raise RunError(
            f"HTTP node '{call.id}' query must be a mapping of names to values.",
            "Write query: {name: value}.",
            node=call.id,
        )
    headers = {"Accept-Encoding": "gzip, deflate", **(spec.headers or {})}
    if spec.auth is not None:
        secret = call.ctx.secrets.get(spec.auth.secret)
        if spec.auth.scheme == "bearer":
            headers["Authorization"] = f"Bearer {secret}"
        else:
            headers[spec.auth.header] = secret
    timeout = spec.timeout_s or DEFAULT_HTTP_TIMEOUT_S
    async with httpx.AsyncClient(
        transport=call.ctx.runtime.http_transport,
        follow_redirects=False,  # a redirect could lead to a host outside the allowlist
        timeout=timeout,
        trust_env=False,  # no proxies or .netrc credentials picked up from the environment
    ) as client:
        try:
            async with client.stream(
                spec.method,
                spec.url,
                params=query,
                json=body if body is not None and spec.method != "GET" else None,
                headers=headers,
            ) as response:
                raw = await _read_limited(response, spec.max_bytes, call)
                status = response.status_code
                response_headers = {
                    k.lower(): v
                    for k, v in response.headers.items()
                    if k.lower() not in _DROPPED_RESPONSE_HEADERS
                }
                encoding = response.encoding or "utf-8"
        except httpx.TimeoutException:
            raise RunError(
                f"HTTP node '{call.id}': {host} did not answer within {timeout:g} s.",
                "Try again later, or raise timeout_s on the node.",
                node=call.id,
                code="timeout",
                retryable=True,
            ) from None
        except httpx.HTTPError as exc:
            raise RunError(
                f"HTTP node '{call.id}': the request to {host} failed ({type(exc).__name__}).",
                "Check the address and your network connection.",
                node=call.id,
                code="http",
                retryable=True,
            ) from None
    _check_status(status, host, call)
    text = raw.decode(encoding, errors="replace")
    if spec.response == "text":
        parsed: Any = text
    else:
        try:
            parsed = json.loads(text) if text.strip() else None
        except (json.JSONDecodeError, RecursionError):
            raise RunError(
                f"HTTP node '{call.id}': {host} did not return valid JSON.",
                "Set response: text on the node to read the body as text.",
                node=call.id,
                code="http",
            ) from None
    return ensure_json(
        {"status": status, "headers": response_headers, "body": parsed},
        f"HTTP node '{call.id}' response",
    )


def _too_large(call: NodeCall, limit: int) -> RunError:
    return RunError(
        f"HTTP node '{call.id}': the response is larger than max_bytes ({limit:,}).",
        "Raise max_bytes on the node if this size is expected.",
        node=call.id,
        code="too_large",
    )


async def _read_limited(response: Any, limit: int, call: NodeCall) -> bytes:
    """The body, capped at ``limit`` both before and after decompression (no zip bombs)."""
    if response.is_stream_consumed:  # a body already held in memory (test transports)
        body = bytes(response.content)
        if len(body) > limit:
            raise _too_large(call, limit)
        return body
    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    if encoding not in {"identity", "", "gzip", "deflate"}:
        raise RunError(
            f"HTTP node '{call.id}': the response uses '{encoding}' compression, "
            "which is not supported.",
            "Ask the API for gzip or uncompressed responses.",
            node=call.id,
            code="http",
        )
    # wbits 47 reads both gzip and zlib streams; raw deflate is tried if that fails.
    inflate = zlib.decompressobj(47) if encoding in {"gzip", "deflate"} else None
    chunks: list[bytes] = []
    size = 0
    async for raw in response.aiter_raw():
        if inflate is None:
            data = raw
        else:
            try:
                data = inflate.decompress(raw, limit - size + 1)
            except zlib.error:
                raise RunError(
                    f"HTTP node '{call.id}': the response could not be decompressed.",
                    "Check the API's response.",
                    node=call.id,
                    code="http",
                ) from None
            if inflate.unconsumed_tail:
                raise _too_large(call, limit)
        size += len(data)
        if size > limit:
            raise _too_large(call, limit)
        chunks.append(data)
    return b"".join(chunks)


def _check_status(status: int, host: str, call: NodeCall) -> None:
    if 300 <= status < 400:
        raise RunError(
            f"HTTP node '{call.id}': {host} answered with a redirect ({status}), "
            "which is not followed.",
            "Use the final address in url.",
            node=call.id,
            code="http",
        )
    if status >= 400:
        retryable = status == 429 or status >= 500
        raise RunError(
            f"HTTP node '{call.id}': {host} answered {status}.",
            "Try again later." if retryable else "Check the request: url, query, body and auth.",
            node=call.id,
            code="http",
            retryable=retryable,
        )


__all__ = ["host_allowed", "run_http", "run_tool"]
