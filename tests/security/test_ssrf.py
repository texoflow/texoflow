"""Requests never reach private, local or metadata addresses, even through DNS tricks."""

from __future__ import annotations

import httpx
import pytest

from tests.conftest import FlowFactory
from texoflow.errors import PermissionDenied, RunError
from texoflow.security.net import fetch, system_resolver
from texoflow.security.permissions import Grant
from texoflow.spec.common import Permissions

HOST = "api.example.com"


def grant(*hosts: str, private: bool = False) -> Grant:
    return Grant.of(Permissions(network=list(hosts or [HOST]), private_network=private))


def resolving_to(*addresses: str):  # type: ignore[no-untyped-def]  # test helper factory
    async def resolver(host: str, port: int) -> list[str]:
        return list(addresses)

    return resolver


def transport(seen: list[httpx.Request] | None = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(200, text="ok")

    return httpx.MockTransport(handler)


async def get(url: str, g: Grant, *addresses: str, **options: object) -> object:
    return await fetch(
        url,
        grant=g,
        resolver=resolving_to(*addresses),
        transport=transport(),
        **options,  # type: ignore[arg-type]  # pass-through for the few options tested
    )


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "127.1.2.3",
        "0.0.0.0",  # noqa: S104 - an address the guard must refuse, not a bind
        "10.0.0.5",
        "172.16.0.1",
        "192.168.1.1",
        "100.64.0.1",  # carrier-grade NAT
        "::1",
        "fec0::1",  # site-local, no longer used
        "fe80::1",
        "fc00::1",
        "::ffff:127.0.0.1",  # IPv4-mapped loopback
        "::ffff:10.0.0.1",
        "198.18.0.1",  # benchmarking
        "224.0.0.1",  # multicast
    ],
)
async def test_private_and_local_addresses_are_refused(address: str) -> None:
    with pytest.raises(PermissionDenied, match="private or local address"):
        await get(f"https://{HOST}/x", grant(), address)


@pytest.mark.parametrize(
    "address",
    [
        "169.254.169.254",
        "169.254.170.2",
        "169.254.170.23",  # EKS Pod Identity
        "169.254.1.1",  # all link-local
        "100.100.100.200",
        "fd00:ec2::254",
        "fd00:ec2::23",
        "64:ff9b::a9fe:a9fe",  # NAT64 spelling of 169.254.169.254
        "2002:a9fe:a9fe::1",  # 6to4 spelling of 169.254.169.254
    ],
)
async def test_metadata_addresses_are_refused_even_with_private_network(address: str) -> None:
    with pytest.raises(PermissionDenied, match="cloud metadata address"):
        await get(f"https://{HOST}/x", grant(private=True), address)


async def test_one_bad_address_among_good_ones_is_refused() -> None:
    with pytest.raises(PermissionDenied):
        await get(f"https://{HOST}/x", grant(), "93.184.216.34", "127.0.0.1")


async def test_private_network_allows_a_local_server_on_the_allowlist() -> None:
    seen: list[httpx.Request] = []
    await fetch(
        "http://nas.local:8080/status",
        grant=grant("nas.local", private=True),
        resolver=resolving_to("192.168.1.20"),
        transport=transport(seen),
    )
    assert str(seen[0].url) == "http://192.168.1.20:8080/status"
    assert seen[0].headers["host"] == "nas.local:8080"


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/x",
        "http://[::1]/x",
        "http://169.254.169.254/latest/meta-data/",
        "http://2130706433/x",  # 127.0.0.1 as a decimal number
        "http://0x7f.0.0.1/x",
    ],
)
async def test_literal_addresses_are_refused(url: str) -> None:
    """Numeric spellings go through the real resolver, which turns them into 127.0.0.1."""
    hosts = ["127.0.0.1", "169.254.169.254", "2130706433", "0x7f.0.0.1"]
    with pytest.raises((PermissionDenied, RunError)):
        await fetch(url, grant=grant(*hosts), resolver=system_resolver, transport=transport())


async def test_the_checked_address_is_the_one_connected_to() -> None:
    """DNS rebinding: a second lookup is never made, so it cannot return a different address."""
    answers = iter([["93.184.216.34"], ["127.0.0.1"]])
    lookups = 0

    async def rebinding(host: str, port: int) -> list[str]:
        nonlocal lookups
        lookups += 1
        return next(answers)

    seen: list[httpx.Request] = []
    await fetch(f"https://{HOST}/x", grant=grant(), resolver=rebinding, transport=transport(seen))
    assert lookups == 1
    assert seen[0].url.host == "93.184.216.34"
    assert seen[0].headers["host"] == HOST
    assert seen[0].extensions["sni_hostname"] == HOST


async def test_hosts_outside_the_allowlist_are_refused_before_lookup() -> None:
    looked_up: list[str] = []

    async def resolver(host: str, port: int) -> list[str]:
        looked_up.append(host)
        return ["93.184.216.34"]

    with pytest.raises(PermissionDenied, match=r"may not reach evil\.example\.net"):
        await fetch("https://evil.example.net/", grant=grant(), resolver=resolver)
    assert looked_up == []  # not even a DNS query leaks the name


@pytest.mark.parametrize(
    "url",
    [
        "https://api.example.com@evil.example.net/",
        "https://user:pass@api.example.com/",
        "ftp://api.example.com/",
        "file:///etc/passwd",
        "https://api.example.com\\@evil.example.net/",
        "//api.example.com/x",
    ],
)
async def test_tricky_urls_are_refused(url: str) -> None:
    with pytest.raises((PermissionDenied, RunError)):
        await get(url, grant(HOST, "evil.example.net"), "93.184.216.34")


async def test_a_port_that_cannot_be_is_refused_before_anything_is_sent() -> None:
    """What connecting to one raises differs between versions of Python."""
    seen: list[httpx.Request] = []
    with pytest.raises(RunError, match="port 99999, and there is no such port"):
        await fetch(
            f"https://{HOST}:99999/x",
            grant=grant(),
            resolver=resolving_to("93.184.216.34"),
            transport=transport(seen),
        )
    assert seen == []


async def test_redirects_are_not_followed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://169.254.169.254/"})

    with pytest.raises(RunError, match="redirect"):
        await fetch(
            f"https://{HOST}/x",
            grant=grant(),
            resolver=resolving_to("93.184.216.34"),
            transport=httpx.MockTransport(handler),
        )


async def test_unresolvable_host_is_a_clear_error() -> None:
    async def failing(host: str, port: int) -> list[str]:
        raise OSError("no such host")

    with pytest.raises(RunError, match="could not be found"):
        await fetch(f"https://{HOST}/x", grant=grant(), resolver=failing)


def test_http_node_refuses_a_name_that_points_inward(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        nodes:
          call: {type: http, url: "https://intranet.example.com/admin"}
        permissions:
          network: [intranet.example.com]
        """,
        resolver=resolving_to("10.1.2.3"),
        http_transport=transport(),
    )
    result = flow.run()
    assert result.status == "failed"
    assert "private or local address (10.1.2.3)" in (result.error or "")


@pytest.mark.parametrize("address", ["64:ff9b::7f00:1", "2002:7f00:1::1", "64:ff9b::a00:1"])
async def test_ipv4_inside_ipv6_is_checked(address: str) -> None:
    with pytest.raises(PermissionDenied, match="private or local address"):
        await get(f"https://{HOST}/x", grant(), address)


async def test_callers_cannot_set_host_or_framing_headers() -> None:
    seen: list[httpx.Request] = []
    await fetch(
        f"https://{HOST}/x",
        grant=grant(),
        resolver=resolving_to("93.184.216.34"),
        transport=transport(seen),
        headers={"HOST": "other.example.net", "Transfer-Encoding": "chunked", "X-Ok": "1"},
    )
    assert seen[0].headers.get_list("host") == [HOST]
    assert "transfer-encoding" not in seen[0].headers
    assert seen[0].headers["x-ok"] == "1"
