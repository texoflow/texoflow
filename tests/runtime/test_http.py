"""The http node: allowlisted hosts, no redirects, size caps, retries and secret handling."""

from __future__ import annotations

import json

import httpx
import pytest

from tests.runtime.conftest import FlowFactory
from texoflow.errors import PermissionDenied
from texoflow.runtime.checkpoints import SqliteStore
from texoflow.security import redact
from texoflow.security.permissions import host_allowed
from texoflow.security.secrets import Secrets

SECRET_VALUE = "hk_live_5c9d2e7f1a3b4c6d8e0f"


def _flow(node: str, network: str = "[api.example.com]", secrets: str = "[hooks]") -> str:
    return f"""
nodes:
  call:
    type: http
{node}
permissions:
  network: {network}
  secrets: {secrets}
"""


def _node(**fields: str) -> str:
    return "\n".join(f"    {k}: {v}" for k, v in fields.items())


def test_get_with_query_returns_status_headers_and_body(make_flow: FlowFactory) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200, json={"items": [1, 2]}, headers={"X-Total": "2", "Set-Cookie": "session=abc"}
        )

    flow = make_flow(
        _flow(_node(url="https://api.example.com/items", query="{page: 2}")),
        http_transport=httpx.MockTransport(handler),
    )
    output = flow.run().raise_for_status().nodes["call"].output
    assert output["status"] == 200
    assert output["body"] == {"items": [1, 2]}
    assert output["headers"]["x-total"] == "2"
    assert "set-cookie" not in output["headers"]  # session cookies are not kept in history
    # Connected to the address that was checked; the name goes in Host and TLS (SNI).
    assert str(seen[0].url) == "https://93.184.216.34/items?page=2"
    assert seen[0].headers["host"] == "api.example.com"
    assert seen[0].extensions["sni_hostname"] == "api.example.com"


@pytest.mark.parametrize(
    ("url", "query", "sent"),
    [
        ("/find?api-version=2", "{q: x}", "/find?api-version=2&q=x"),
        ("/find?api-version=2", "{}", "/find?api-version=2"),
        ("/find?api-version=2&q=old", "{q: new}", "/find?api-version=2&q=new"),
        (
            "/find?api-version=2",
            "{tag: [a, b], all: true}",
            "/find?api-version=2&tag=a&tag=b&all=true",
        ),
        ("/find", "{q: x}", "/find?q=x"),
    ],
)
def test_query_is_added_to_the_one_in_the_url(
    make_flow: FlowFactory, url: str, query: str, sent: str
) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.raw_path.decode())
        return httpx.Response(200, json={})

    flow = make_flow(
        _flow(_node(url=f"https://api.example.com{url}", query=query)),
        http_transport=httpx.MockTransport(handler),
    )
    flow.run().raise_for_status()
    assert seen == [sent]


def test_post_sends_a_json_body(make_flow: FlowFactory) -> None:
    bodies: list[object] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(201, json={"id": 7})

    flow = make_flow(
        _flow(_node(method="POST", url="https://api.example.com/items", body="{name: tea}")),
        http_transport=httpx.MockTransport(handler),
    )
    assert flow.run().nodes["call"].output["body"] == {"id": 7}
    assert bodies == [{"name": "tea"}]


def test_hosts_outside_permissions_are_blocked_before_any_request(
    make_flow: FlowFactory,
) -> None:
    sent: list[httpx.Request] = []
    flow = make_flow(
        _flow(_node(url="https://evil.example.net/steal")),
        http_transport=httpx.MockTransport(lambda r: sent.append(r) or httpx.Response(200)),
    )
    result = flow.run()
    assert result.status == "failed"
    assert "may not reach evil.example.net" in (result.error or "")
    assert sent == []


@pytest.mark.parametrize(
    ("host", "allowed", "expected"),
    [
        ("api.example.com", ("api.example.com",), True),
        ("API.Example.com.", ("api.example.com",), True),
        ("api.example.com", ("*.example.com",), True),
        ("example.com", ("*.example.com",), False),
        ("evilexample.com", ("*.example.com",), False),
        ("api.example.com.evil.net", ("api.example.com",), False),
        ("api.example.com", (), False),
    ],
)
def test_host_allowlist(host: str, allowed: tuple[str, ...], expected: bool) -> None:
    assert host_allowed(host, allowed) is expected


def test_redirects_are_not_followed(make_flow: FlowFactory) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://evil.example.net/"})

    flow = make_flow(
        _flow(_node(url="https://api.example.com/x")), http_transport=httpx.MockTransport(handler)
    )
    result = flow.run()
    assert result.status == "failed"
    assert "redirect (302), which is not followed" in (result.error or "")


def test_server_errors_are_retried(make_flow: FlowFactory) -> None:
    answers = iter([httpx.Response(503), httpx.Response(200, json={"ok": True})])
    flow = make_flow(
        _flow(_node(url="https://api.example.com/x", retry="{attempts: 2, backoff_s: 0}")),
        http_transport=httpx.MockTransport(lambda r: next(answers)),
    )
    result = flow.run()
    assert result.nodes["call"].output["body"] == {"ok": True}
    assert result.nodes["call"].attempts == 2


def test_client_errors_are_not_retried(make_flow: FlowFactory) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(404)

    flow = make_flow(
        _flow(_node(url="https://api.example.com/x", retry="{attempts: 3, backoff_s: 0}")),
        http_transport=httpx.MockTransport(handler),
    )
    result = flow.run()
    assert "answered 404" in (result.error or "")
    assert len(calls) == 1


def test_responses_larger_than_max_bytes_are_refused(make_flow: FlowFactory) -> None:
    flow = make_flow(
        _flow(_node(url="https://api.example.com/x", max_bytes="10", response="text")),
        http_transport=httpx.MockTransport(lambda r: httpx.Response(200, text="x" * 100)),
    )
    result = flow.run()
    assert "larger than max_bytes (10)" in (result.error or "")


def test_text_responses_and_invalid_json(make_flow: FlowFactory) -> None:
    transport = httpx.MockTransport(lambda r: httpx.Response(200, text="<html>hi</html>"))
    as_text = make_flow(
        _flow(_node(url="https://api.example.com/x", response="text")), http_transport=transport
    )
    assert as_text.run().nodes["call"].output["body"] == "<html>hi</html>"
    as_json = make_flow(_flow(_node(url="https://api.example.com/x")), http_transport=transport)
    assert "did not return valid JSON" in (as_json.run().error or "")


def test_json_may_start_with_a_byte_order_mark(make_flow: FlowFactory) -> None:
    body = b'\xef\xbb\xbf{"ok": true}'  # as some Windows servers send it
    flow = make_flow(
        _flow(_node(url="https://api.example.com/x")),
        http_transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body)),
    )
    assert flow.run().raise_for_status().nodes["call"].output["body"] == {"ok": True}


def test_auth_secret_is_sent_but_never_stored(make_flow: FlowFactory) -> None:
    headers: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        headers.append(request.headers["Authorization"])
        return httpx.Response(200, json={"echo": "fine"})

    flow = make_flow(
        _flow(_node(url="https://api.example.com/x", auth="{secret: hooks}")),
        http_transport=httpx.MockTransport(handler),
        secrets={"hooks": SECRET_VALUE},
    )
    result = flow.run()
    assert headers == [f"Bearer {SECRET_VALUE}"]
    assert SECRET_VALUE not in json.dumps([n.__dict__ for n in result.nodes.values()])
    database = (flow.project.root / ".texo" / "runs.sqlite").read_bytes()
    assert SECRET_VALUE.encode() not in database


def test_an_input_with_a_key_is_masked_once_the_key_is_known(make_flow: FlowFactory) -> None:
    """The run is saved when it starts; the key is looked up only when a step sends it."""
    redact.forget_all()
    flow = make_flow(
        "inputs: {pasted: {type: string}}\n"
        + _flow(_node(url="https://api.example.com/x", auth="{secret: hooks}")),
        http_transport=httpx.MockTransport(lambda r: httpx.Response(204)),
        secrets={"hooks": SECRET_VALUE},
    )
    result = flow.run(pasted=f"my key: {SECRET_VALUE}")
    assert result.status == "completed"
    saved = SqliteStore(flow.project.root / ".texo" / "runs.sqlite").get(result.run_id)
    assert saved is not None
    assert saved.inputs == {"pasted": "my key: [secret:hooks]"}


def test_auth_header_scheme(make_flow: FlowFactory) -> None:
    seen: list[str] = []
    flow = make_flow(
        _flow(
            _node(
                url="https://api.example.com/x",
                auth="{secret: hooks, scheme: header, header: X-Hook-Key}",
            )
        ),
        http_transport=httpx.MockTransport(
            lambda r: seen.append(r.headers["X-Hook-Key"]) or httpx.Response(204)
        ),
        secrets={"hooks": SECRET_VALUE},
    )
    assert flow.run().status == "completed"
    assert seen == [SECRET_VALUE]


def test_missing_secret_says_how_to_store_it(make_flow: FlowFactory) -> None:
    flow = make_flow(
        _flow(_node(url="https://api.example.com/x", auth="{secret: hooks}")),
        http_transport=httpx.MockTransport(lambda r: httpx.Response(200)),
        secrets={},
    )
    result = flow.run()
    assert "Secret 'hooks' is not stored" in (result.error or "")
    assert "texo secrets set hooks" in (result.error or "")


def test_credentials_in_the_url_are_refused(make_flow: FlowFactory) -> None:
    flow = make_flow(
        _flow(_node(url="https://user:pw@api.example.com/x")),
        http_transport=httpx.MockTransport(lambda r: httpx.Response(200)),
    )
    assert "contains a user name or password" in (flow.run().error or "")


def test_secrets_outside_the_declared_list_are_refused() -> None:
    secrets = Secrets({"a": "1", "b": "2"}.get, frozenset({"a"}))
    assert secrets.get("a") == "1"
    with pytest.raises(PermissionDenied, match="not declared"):
        secrets.get("b")
    assert "1" not in repr(secrets)
