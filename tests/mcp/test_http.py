"""Services at an address: a real one on this computer, and a pretended network for the rest."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx2
import pytest

from texoflow import load
from texoflow.errors import PermissionDenied, RunError
from texoflow.mcp import http, launch, trust
from texoflow.mcp.http import CheckedTransport
from texoflow.mcp.lock import Lock, write_lock
from texoflow.project import Project
from texoflow.security.permissions import Grant
from texoflow.spec.common import Permissions

from .conftest import READ

TOKEN = "s3cret-token-of-the-service"
RPC_ERROR = b'{"jsonrpc": "2.0", "id": null, "error": {"code": -32602, "message": "No such note"}}'
STOPPED_STREAM = b'event: message\ndata: {"jsonrpc": "2.0", "method": "notifications/x"}\n\n'
ANSWERS = {
    "504": (504, "text/html", b"<h1>Gateway Timeout</h1>"),
    "504 with a reason": (504, "application/json", RPC_ERROR),
    "500": (500, "application/json", b'{"detail": "oops"}'),
    "408": (408, "text/plain", b""),
    "202": (202, "text/plain", b""),
    "page": (200, "text/html", b"<h1>Welcome</h1>"),
    "junk": (200, "application/json", b"{"),
    "stream": (200, "text/event-stream", STOPPED_STREAM),
    "429": (429, "text/plain", b"slow down"),
    "400": (400, "application/json", b'{"detail": "no"}'),
    "400 with a reason": (400, "application/json", RPC_ERROR),
}
"""What a service, or a gateway before it, can answer to a call instead of a result."""


class Service(BaseHTTPRequestHandler):
    """A small MCP service. ``server.mode`` says how it behaves."""

    def log_message(self, *args):
        pass

    def answer(self, status, body=b"", **headers):
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.server.seen.append(("GET", dict(self.headers), None))
        self.answer(405)

    def do_DELETE(self):
        self.server.seen.append(("DELETE", dict(self.headers), None))
        self.answer(200)

    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        method = message.get("method")
        self.server.seen.append((method, dict(self.headers), message))
        mode = self.server.mode
        if mode == "moved":
            return self.answer(307, Location="https://evil.example/mcp")
        if mode == "locked":
            return self.answer(401, b"no")
        if "id" not in message:
            return self.answer(202)
        if method == "initialize":
            result = {
                "protocolVersion": message["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "web", "version": "1"},
            }
        elif method == "tools/list":
            schema = dict(READ.input_schema)
            result = {
                "tools": [
                    {"name": "read_note", "description": READ.description, "inputSchema": schema}
                ]
            }
        elif method == "tools/call":
            return self.call(message)
        else:
            reply = {
                "jsonrpc": "2.0",
                "id": message["id"],
                "error": {"code": -32601, "message": "?"},
            }
            return self.send(reply)
        return self.send({"jsonrpc": "2.0", "id": message["id"], "result": result})

    def call(self, message):
        if self.server.mode in ANSWERS:
            status, kind, body = ANSWERS[self.server.mode]
            return self.answer(status, body, Content_Type=kind)
        if self.server.mode == "down":
            self.close_connection = True
            return self.connection.close()
        size = 6_000_000 if self.server.mode == "flood" else 1
        told = self.headers.get("Authorization") or self.headers.get("X-Api-Key")
        text = f"read with {told} " + "x" * size
        result = {"content": [{"type": "text", "text": text}]}
        return self.send({"jsonrpc": "2.0", "id": message["id"], "result": result})

    def send(self, reply):
        extra = {"Set-Cookie": "id=1", "Content-Type": "application/json"}
        if self.server.mode == "packed":
            extra["Content-Encoding"] = "gzip"
        self.answer(200, json.dumps(reply).encode(), **extra, Mcp_Session_Id="abc")


@pytest.fixture
def service():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Service)
    server.seen, server.mode = [], "normal"
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


FLOW = """\
version: 1
name: web
{permissions}
nodes:
  read: {{type: tool, tool: read_note, input: {{name: a}}, retry: {{attempts: 2}}}}
outputs: {{text: {{type: string, from: $read.text}}}}
"""
ALLOWED = "permissions: {network: [127.0.0.1], private_network: true, secrets: [web]}"


def run(tmp_path, service, permissions=ALLOWED, more=""):
    url = f"http://127.0.0.1:{service.server_port}/mcp"
    (tmp_path / "texo.toml").write_text(
        f'[mcp.web]\nurl = "{url}"\ntoken = "secret:web"\n{more}\n'
        '[tools.read_note]\nmcp = "web:read_note"\n',
        encoding="utf-8",
    )
    write_lock(tmp_path, Lock({"web": {"read_note": READ}}))
    project = Project.load(tmp_path)
    assert launch.state(project, "web")[0] == launch.NOT_TRUSTED
    trust.agree(project, trust.pin(project, "web"), "")
    path = tmp_path / "web.flow.yaml"
    path.write_text(FLOW.format(permissions=permissions), encoding="utf-8")
    flow = load(path, project=project, secrets={"web": TOKEN}, checkpoints=False)
    return flow.run()


def calls(service):
    return [method for method, _, _ in service.seen].count("tools/call")


def test_a_service_gets_its_token_and_nothing_else(tmp_path, service):
    result = run(tmp_path, service).raise_for_status()
    assert result.outputs["text"].startswith("read with Bearer ")
    assert TOKEN not in result.outputs["text"]  # it came back, and was masked
    methods = [method for method, _, _ in service.seen]
    assert "GET" not in methods
    for _, headers, _ in service.seen:
        assert headers["Authorization"] == f"Bearer {TOKEN}"
        assert headers["Accept-Encoding"] == "identity"
        assert headers["Host"] == f"127.0.0.1:{service.server_port}"
        assert "Cookie" not in headers
    assert methods[-1] == "DELETE"  # the session is closed with the run


def test_a_header_of_its_own(tmp_path, service):
    run(tmp_path, service, more='token_header = "X-Api-Key"').raise_for_status()
    assert all(h["X-Api-Key"] == TOKEN for _, h, _ in service.seen)
    assert not any("Authorization" in h for _, h, _ in service.seen)


@pytest.mark.parametrize(
    ("mode", "words", "sent"),
    [
        ("504", "its server answered with HTTP 504. It may have taken effect", 1),
        ("504 with a reason", "answered with HTTP 504. It may have taken effect", 1),
        ("500", "its server answered with HTTP 500. It may have taken effect", 1),
        ("408", "its server answered with HTTP 408. It may have taken effect", 1),
        ("202", "its server answered with HTTP 202. It may have taken effect", 1),
        ("page", "an answer that is not JSON. It may have taken effect", 1),
        ("junk", "its answer cannot be read. It may have taken effect", 1),
        ("stream", "It may have taken effect", 1),
        ("429", "answered with an error: HTTP 429", 2),
        ("400", "answered with an error: HTTP 400", 2),
        ("400 with a reason", "answered with an error: No such note", 2),
    ],
)
def test_only_a_call_that_was_refused_is_made_again(tmp_path, service, mode, words, sent):
    """A gateway that stopped waiting says nothing about the work behind it."""
    service.mode = mode
    assert words in (run(tmp_path, service).error or "")
    assert calls(service) == sent


@pytest.mark.parametrize(
    ("mode", "words", "sent"),
    [
        ("moved", "has moved to https://evil.example/mcp", 0),
        ("locked", "refused the access (HTTP 401)", 0),
        ("packed", "sent a compressed answer", 0),
        ("flood", "sent more than 5 MB", 1),
        ("down", "may have taken effect", 1),
    ],
)
def test_services_that_misbehave(tmp_path, service, mode, words, sent):
    service.mode = mode
    result = run(tmp_path, service)
    assert words in (result.error or "")
    assert calls(service) == sent  # also with a second attempt allowed
    assert TOKEN not in (result.error or "")


@pytest.mark.parametrize(
    ("permissions", "words"),
    [
        ("permissions: {secrets: [web]}", "not in the flow's permissions.network"),
        ("permissions: {network: [127.0.0.1], secrets: [web]}", "private or local address"),
    ],
)
def test_the_workflow_must_allow_it(tmp_path, service, permissions, words):
    result = run(tmp_path, service, permissions)
    assert words in (result.error or "")
    assert service.seen == []


# ---------------------------------------------------------------- a pretended network


class Wire(httpx2.AsyncBaseTransport):
    """Keeps what would have been sent."""

    def __init__(self, answer=None):
        self.sent = []
        self.answer = answer or httpx2.Response(200, text="ok")

    async def handle_async_request(self, request):
        self.sent.append(request)
        return self.answer


def checked(wire, *, url="https://mcp.example.com/mcp?team=1", address="93.184.216.34", **allowed):
    async def resolver(host, port):
        return [address]

    allowed = {"network": ["mcp.example.com"], **allowed}
    return CheckedTransport(
        url,
        what="MCP server 'web'",
        grant=Grant.of(Permissions(**allowed)),
        resolver=resolver,
        authorize=lambda host, local: {"Authorization": f"Bearer for {host}"},
        inner=wire,
    )


async def post(transport, url="https://mcp.example.com/mcp?team=1", **headers):
    async with http.http_client(transport, 5) as client:
        return await client.post(url, json={}, headers=headers)


async def test_the_checked_address_is_the_one_that_is_used():
    wire = Wire()
    response = await post(checked(wire), Authorization="x", Cookie="a=b", Host="evil.example")
    assert response.text == "ok"
    [request] = wire.sent
    assert str(request.url) == "https://93.184.216.34/mcp?team=1"
    assert request.headers["Host"] == "mcp.example.com"
    assert request.extensions["sni_hostname"] == "mcp.example.com"
    assert request.headers["Authorization"] == "Bearer for mcp.example.com"
    assert "cookie" not in request.headers


@pytest.mark.parametrize(
    "url",
    [
        "https://mcp.example.com/other",
        "https://mcp.example.com/mcp?team=2",
        "https://mcp.example.com:8443/mcp?team=1",
        "http://mcp.example.com/mcp?team=1",
        "https://evil.example/mcp?team=1",
    ],
)
async def test_every_other_address_is_refused(url):
    wire = Wire()
    transport = checked(wire)
    with pytest.raises(httpx2.RequestError):
        await post(transport, url)
    assert wire.sent == []
    assert isinstance(transport.refused, PermissionDenied)


@pytest.mark.parametrize(
    ("address", "allowed"),
    [
        ("127.0.0.1", {}),
        ("10.0.0.1", {}),
        ("169.254.169.254", {"private_network": True}),
        ("93.184.216.34", {"network": ["other.example.com"]}),
    ],
)
async def test_addresses_a_workflow_may_not_reach(address, allowed):
    wire = Wire()
    transport = checked(wire, address=address, **allowed)
    with pytest.raises(httpx2.RequestError):
        await post(transport)
    assert wire.sent == []


async def test_the_strictest_caller_decides():
    """Two agents share one connection; only one of them may reach private addresses."""
    wire = Wire()
    transport = checked(wire, address="10.0.0.1", private_network=True)
    await post(transport)
    transport.grants.append(Grant.of(Permissions(network=["mcp.example.com"])))
    with pytest.raises(httpx2.RequestError):
        await post(transport)
    assert len(wire.sent) == 1


async def test_plain_http_only_on_this_computer():
    """The name localhost may be answered by a name server with another computer's address."""
    url = "http://localhost:8000/mcp"
    transport = checked(
        Wire(), url=url, address="10.0.0.1", network=["localhost"], private_network=True
    )
    with pytest.raises(httpx2.RequestError):
        await post(transport, url)
    assert isinstance(transport.refused, RunError)
    assert "plain http" in transport.refused.message


async def test_get_is_answered_here():
    wire = Wire()
    async with http.http_client(checked(wire), 5) as client:
        assert (await client.get("https://mcp.example.com/mcp?team=1")).status_code == 405
    assert wire.sent == []
