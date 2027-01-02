"""Outbound HTTP for flows and tools, with SSRF and DNS-rebinding protection.

Every request: the URL is parsed by the same parser that sends it; the host must be granted
(``permissions.network``); the name is resolved and *every* address checked (loopback, private,
link-local and other non-public addresses need ``private_network: true``; cloud metadata
addresses are always refused); then the connection goes to the checked address, with the
original name kept for the Host header and TLS (so a second, different DNS answer cannot be
used). Redirects are never followed, proxies and ``.netrc`` are ignored, bodies are capped
before and after decompression, and ``timeout_s`` limits the whole request, not each read.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import ipaddress
import socket
import zlib
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from texoflow.errors import RunError
from texoflow.security.permissions import Grant, denied
from texoflow.security.redact import unlogged_request

Resolver = Callable[[str, int], Awaitable[list[str]]]
"""``(host, port) -> addresses``. Injectable so tests never touch real DNS."""
Authorize = Callable[[str, bool], Mapping[str, str]]
"""``(host, local) -> headers``: decides whether the caller's secrets may go to ``host``.

Called once, after every other check, with the host the request is about to go to. Raises to
refuse; returns the headers that carry a secret, if any. ``local`` is a server on this computer."""

DEFAULT_TIMEOUT_S = 30.0
RESOLVE_TIMEOUT_S = 10.0
METADATA_ADDRESSES = frozenset(
    ipaddress.ip_address(a)
    for a in (
        "169.254.169.254",
        "169.254.170.2",
        "100.100.100.200",  # Alibaba Cloud
        "168.63.129.16",  # Azure's service for its own machines, on a public address
        "192.0.0.192",  # Oracle Cloud, older machines
        "fd00:ec2::254",
        "fd20:ce::254",  # Google Cloud
        "fd00:c1::a9fe:a9fe",  # Oracle Cloud
    )
)
"""Cloud instance metadata services: they hand out credentials, so they are never reachable."""
_DROPPED_RESPONSE_HEADERS = frozenset({"set-cookie", "set-cookie2"})
_FIXED_HEADERS = frozenset(
    {"host", "content-length", "transfer-encoding", "connection", "upgrade", "te", "trailer"}
)


_CHARSETS = (
    "utf-8", "utf-16", "utf-32", "ascii", "iso8859", "iso2022", "cp125", "cp874", "cp93", "cp94",
    "cp95", "koi8", "mac-", "gb", "big5", "euc", "shift_jis", "johab", "tis-620",
)  # fmt: skip


async def system_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


IP = ipaddress.IPv4Address | ipaddress.IPv6Address
METADATA_NETWORKS = (
    ipaddress.ip_network("169.254.0.0/16"),  # link-local: AWS, GCP, Azure, EKS Pod Identity
    ipaddress.ip_network("fd00:ec2::/32"),  # AWS over IPv6
)
"""Never reachable, even with ``private_network``: credential services live here."""
_NAT64 = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"))


def _address(text: str) -> IP:
    ip = ipaddress.ip_address(text.split("%", 1)[0])  # drop an IPv6 zone id
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped  # ::ffff:127.0.0.1 is 127.0.0.1
    return ip


def _addresses(text: str) -> list[IP]:
    """The address and any IPv4 address carried inside it (6to4, Teredo, NAT64)."""
    ip = _address(text)
    found: list[IP] = [ip]
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.sixtofour is not None:
            found.append(ip.sixtofour)
        if ip.teredo is not None:
            found.extend(ip.teredo)
        if any(ip in net for net in _NAT64):
            found.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    return found


def _metadata(ip: IP) -> bool:
    return ip in METADATA_ADDRESSES or any(
        ip.version == net.version and ip in net for net in METADATA_NETWORKS
    )


async def checked_address(
    host: str,
    port: int,
    *,
    grant: Grant,
    resolver: Resolver,
    node: str | None,
    what: str,
) -> str:
    """The address to connect to, after every address the name resolves to was checked."""
    try:
        addresses = (
            [host]
            if _is_ip(host)
            else await asyncio.wait_for(resolver(host, port), RESOLVE_TIMEOUT_S)
        )
    except (OSError, TimeoutError):
        raise RunError(
            f"{what}: the address of {host} could not be found.",
            "Check the host name and your network connection.",
            node=node,
            code="dns",
            retryable=True,
        ) from None
    if not addresses:
        raise RunError(
            f"{what}: {host} has no address.", "Check the host name.", node=node, code="dns"
        )
    for ip in (found for text in addresses for found in _addresses(text)):
        if _metadata(ip):
            denied(
                f"{what} may not reach {host}: it points to a link-local or cloud metadata "
                f"address ({ip}).",
                "These addresses hand out cloud credentials and are never reachable from a flow.",
                node,
            )
        if not _public(ip) and not grant.private_network:
            denied(
                f"{what} may not reach {host}: it points to a private or local address ({ip}).",
                "If this server is meant to be on your own network, set "
                "permissions.private_network: true (in the flow, and in the agent if any).",
                node,
            )
    return addresses[0]


def _public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """A public unicast address (``is_global`` alone lets multicast through)."""
    # fec0::/10: private networks of old, which Python still takes for public.
    site_local = isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local
    return ip.is_global and not (
        ip.is_multicast or ip.is_reserved or ip.is_unspecified or site_local
    )


def on_this_computer(host: str, address: str) -> bool:
    """Named as this computer (localhost, 127.0.0.1) and found here too.

    The name alone could be answered by a DNS server; the address alone could be a public name
    that points here today and elsewhere tomorrow.
    """
    named = host.rstrip(".") == "localhost" or _is_ip(host)
    return named and all(ip.is_loopback for ip in _addresses(address))


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


@dataclass(frozen=True)
class Fetched:
    """A response, read within the size limit. ``encoding`` is a safe name for ``decode``."""

    status: int
    headers: dict[str, str]
    body: bytes
    encoding: str


MAX_PORT = 65535


def _ascii_host(parsed: Any) -> str:
    """The host as it is looked up and sent; ``permissions.network`` names hosts like this."""
    return str(parsed.raw_host.decode("ascii")).lower()


def check_url(url: str, *, has_secret: bool, node: str | None, what: str) -> Any:
    """The parsed ``httpx.URL``: a full http(s) address without credentials."""
    import httpx  # noqa: PLC0415 - lazy

    parts = parsed = None
    with contextlib.suppress(httpx.InvalidURL, ValueError):
        parts = urlsplit(url)
        parsed = httpx.URL(url)  # the parser that sends the request decides the host
    if (
        parsed is None
        or parts is None
        or parts.scheme not in {"https", "http"}
        or not parts.hostname
        # Both spellings of an international name: bücher.example and xn--bcher-kva.example.
        or parts.hostname.lower() not in {parsed.host.lower(), _ascii_host(parsed)}
    ):
        raise RunError(
            f"{what}: the url is not a full web address.",
            "Write it like https://api.example.com/items.",
            node=node,
            code="bad_url",
        )
    if (parsed.port or 0) > MAX_PORT:
        raise RunError(
            f"{what}: the url has port {parsed.port}, and there is no such port.",
            f"Ports go from 1 to {MAX_PORT}.",
            node=node,
            code="bad_url",
        )
    if parts.username or parts.password:
        denied(
            f"{what}: the url contains a user name or password.",
            "Use auth: {secret: <name>} instead of credentials in the url.",
            node,
        )
    if has_secret and parts.scheme != "https":
        denied(f"{what} would send a secret over plain http://.", "Use https://.", node)
    return parsed


async def fetch(
    url: str,
    *,
    grant: Grant,
    resolver: Resolver | None,
    transport: Any = None,
    method: str = "GET",
    params: Mapping[str, Any] | None = None,
    json_body: Any = None,
    headers: Mapping[str, str] | None = None,
    has_secret: bool = False,
    authorize: Authorize | None = None,
    max_bytes: int = 1_000_000,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    any_status: bool = False,
    node: str | None = None,
    what: str = "A request",
) -> Fetched:
    """Send one request with every check above; raise RunError or PermissionDenied.

    A caller with a secret passes ``has_secret`` (https only) and ``authorize`` (which hosts).
    With ``any_status``, a redirect or an error from the server is returned, not raised.
    """
    import httpx  # noqa: PLC0415 - lazy

    parsed = check_url(url, has_secret=has_secret, node=node, what=what)
    host = _ascii_host(parsed)
    grant.check_host(host, node=node, what=what)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        # httpx only limits each read: a server sending a byte now and then would never end.
        async with asyncio.timeout(timeout_s):
            address = await checked_address(
                host, port, grant=grant, resolver=resolver or system_resolver, node=node, what=what
            )
            secret = authorize(host, on_this_computer(host, address)) if authorize else {}
            with unlogged_request():
                fetched = await _send(
                    parsed,
                    address,
                    transport=transport,
                    method=method,
                    params=params,
                    json_body=json_body,
                    headers={**(headers or {}), **secret},
                    max_bytes=max_bytes,
                    timeout_s=timeout_s,
                    node=node,
                    what=what,
                )
    except (TimeoutError, httpx.TimeoutException):
        raise RunError(
            f"{what}: {host} did not answer within {timeout_s:g} s.",
            "Try again later, or raise timeout_s.",
            node=node,
            code="timeout",
            retryable=True,
        ) from None
    except httpx.HTTPError as exc:
        raise RunError(
            f"{what}: the request to {host} failed ({type(exc).__name__}).",
            "Check the address and your network connection.",
            node=node,
            code="http",
            retryable=True,
        ) from None
    if not any_status:
        _check_status(fetched.status, host, node, what)
    return fetched


async def _send(
    parsed: Any,
    address: str,
    *,
    transport: Any,
    method: str,
    params: Mapping[str, Any] | None,
    json_body: Any,
    headers: Mapping[str, str],
    max_bytes: int,
    timeout_s: float,
    node: str | None,
    what: str,
) -> Fetched:
    """The exchange itself, with a destination that was already checked."""
    import httpx  # noqa: PLC0415 - lazy

    pinned = parsed.copy_with(host=address)  # connect to the address that was checked
    if params:  # added here: httpx would drop the query that the url already has
        pinned = pinned.copy_merge_params(params)
    # The caller may not set headers that decide where or how the request is framed.
    own = {k: v for k, v in headers.items() if k.lower() not in _FIXED_HEADERS}
    sent = {"Accept-Encoding": "gzip, deflate", **own}
    sent["Host"] = parsed.netloc.decode("ascii")  # the name the server and TLS expect
    async with (
        httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,  # a redirect could lead to a host outside the allowlist
            timeout=timeout_s,
            # Reading the known certificates takes a moment, and only https needs them.
            verify=parsed.scheme == "https",
            trust_env=False,  # no proxies or .netrc credentials picked up from the environment
        ) as client,
        client.stream(
            method,
            pinned,
            json=json_body,
            headers=sent,
            extensions={"sni_hostname": _ascii_host(parsed)},
        ) as response,
    ):
        body = await _read_limited(response, max_bytes, node, what)
        kept = {
            k.lower(): v
            for k, v in response.headers.items()
            if k.lower() not in _DROPPED_RESPONSE_HEADERS
        }
        return Fetched(response.status_code, kept, body, _charset(response.encoding))


def _charset(named: str | None) -> str:
    """The server's text encoding if it is an ordinary one, else UTF-8.

    Python also knows "encodings" that are none for web pages (zlib, idna) or that take seconds
    for a large page (punycode), and the server chooses.
    """
    try:
        name = codecs.lookup(named or "utf-8").name
    except LookupError:
        return "utf-8"
    return name if name.startswith(_CHARSETS) else "utf-8"


def _check_status(status: int, host: str, node: str | None, what: str) -> None:
    """Only a success is a result: redirects and errors are raised."""
    if 300 <= status < 400:
        raise RunError(
            f"{what}: {host} answered with a redirect ({status}), which is not followed.",
            "Use the final address in the url.",
            node=node,
            code="http",
        )
    if status >= 400:
        retryable = status == 429 or status >= 500
        raise RunError(
            f"{what}: {host} answered {status}.",
            "Try again later." if retryable else "Check the request: url, query, body and auth.",
            node=node,
            code="http",
            retryable=retryable,
        )


def _too_large(node: str | None, what: str, limit: int) -> RunError:
    return RunError(
        f"{what}: the response is larger than max_bytes ({limit:,}).",
        "Raise max_bytes if this size is expected.",
        node=node,
        code="too_large",
    )


async def _read_limited(response: Any, limit: int, node: str | None, what: str) -> bytes:
    """The body, capped at ``limit`` both before and after decompression (no zip bombs)."""
    if response.is_stream_consumed:  # a body already held in memory (test transports)
        body = bytes(response.content)
        if len(body) > limit:
            raise _too_large(node, what, limit)
        return body
    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    if encoding not in {"identity", "", "gzip", "deflate"}:
        # Only known names are repeated: the server chooses this text, and a model may read it.
        named = f"'{encoding}'" if encoding in {"br", "zstd", "compress"} else "an unknown kind of"
        raise RunError(
            f"{what}: the response uses {named} compression, which is not supported.",
            "Ask the API for gzip or uncompressed responses.",
            node=node,
            code="http",
        )
    # wbits 47 reads both gzip and zlib streams.
    inflate = zlib.decompressobj(47) if encoding in {"gzip", "deflate"} else None
    # Data that does not compress grows a little (headers, block marks): that is not too large.
    raw_limit = limit if inflate is None else limit + limit // 1_000 + 1_024
    chunks: list[bytes] = []
    size = raw_size = 0
    async for raw in response.aiter_raw():
        raw_size += len(raw)  # compressed data can be endless and still hold nothing
        if raw_size > raw_limit:
            raise _too_large(node, what, limit)
        if inflate is None:
            data = raw
        else:
            try:
                data = inflate.decompress(raw, limit - size + 1)
            except zlib.error:
                raise RunError(
                    f"{what}: the response could not be decompressed.",
                    "Check the API's response.",
                    node=node,
                    code="http",
                ) from None
            if inflate.unconsumed_tail:
                raise _too_large(node, what, limit)
            if inflate.unused_data:  # padding, or a second gzip member: never dropped silently
                raise RunError(
                    f"{what}: the response has data after the end of its compressed content.",
                    "Ask the API for an uncompressed response, with the request header "
                    "Accept-Encoding: identity.",
                    node=node,
                    code="http",
                )
        size += len(data)
        if size > limit:
            raise _too_large(node, what, limit)
        chunks.append(data)
    return b"".join(chunks)


__all__ = [
    "METADATA_ADDRESSES",
    "Authorize",
    "Fetched",
    "Resolver",
    "checked_address",
    "fetch",
    "on_this_computer",
    "system_resolver",
]
