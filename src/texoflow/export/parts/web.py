"""Parts for ``http`` steps and the ``fetch_url`` tool."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx2

from texoflow.export.parts.common import StepFailed
from texoflow.security.net import _charset


async def request(
    method: str,
    url: str,
    *,
    query: dict[str, Any] | None = None,
    body: Any = None,
    headers: dict[str, str] | None = None,
    as_json: bool = True,
    max_bytes: int = 1_000_000,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Send one request to exactly this address: redirects are not followed.

    Returns ``{"status", "headers", "body"}``. Anything but a success is an error.
    """
    address = httpx2.URL(url).copy_merge_params(query or {})  # the url may have a query already
    host = address.host
    content = b""
    try:
        async with (
            asyncio.timeout(timeout),
            httpx2.AsyncClient(follow_redirects=False, trust_env=False, timeout=timeout) as client,
            client.stream(method, address, json=body, headers=headers) as response,
        ):
            async for chunk in response.aiter_bytes(65_536):
                content += chunk
                if len(content) > max_bytes:
                    raise StepFailed(f"The answer of {host} is larger than {max_bytes:,} bytes.")
    except (TimeoutError, httpx2.TimeoutException):
        raise StepFailed(f"{host} did not answer within {timeout:g} s.", again=True) from None
    except httpx2.HTTPError as error:
        reason = type(error).__name__
        raise StepFailed(f"The request to {host} failed ({reason}).", again=True) from None
    if response.status_code >= 300:
        busy = response.status_code == 429 or response.status_code >= 500
        raise StepFailed(f"{host} answered {response.status_code}.", again=busy)
    text: Any = content.decode(_charset(response.encoding), errors="replace")
    if as_json:
        text = text.removeprefix("\ufeff")  # a mark that some Windows servers begin with
        try:
            text = json.loads(text) if text.strip() else None
        except (ValueError, RecursionError):
            raise StepFailed(f"{host} did not return valid JSON.") from None
    kept = {k: v for k, v in response.headers.items() if not k.startswith("set-cookie")}
    return {"status": response.status_code, "headers": kept, "body": text}


async def fetch_url(allowed: list[list[str]], /, url: str) -> dict[str, Any]:
    """Read a web page or API response, from the ``allowed`` hosts only."""
    try:
        address = httpx2.URL(url)
        host = address.raw_host.decode("ascii").lower().rstrip(".")
    except (httpx2.InvalidURL, UnicodeError, TypeError):
        raise StepFailed("This is not a full web address, like https://example.com.") from None
    impossible = (address.port or 0) > 65535
    if address.scheme not in {"https", "http"} or not host or address.userinfo or impossible:
        raise StepFailed("This is not a full web address, like https://example.com.")
    if not all(is_allowed_host(host, hosts) for hosts in allowed):
        raise StepFailed(f"{host} is not one of the hosts that may be reached.")
    page = await request("GET", str(address), as_json=False)
    return {"status": page["status"], "text": page["body"][:20_000]}


def is_allowed_host(host: str, hosts: list[str]) -> bool:
    """Exact names, or ``*.example.com`` for its subdomains."""
    return any(
        host.endswith(name[1:]) if name.startswith("*.") else host == name.rstrip(".")
        for name in hosts
    )
