"""Tests for the allowlisting proxy against local servers; every host name resolves to localhost."""

import asyncio
import socket
from contextlib import asynccontextmanager

import pytest

from etal.sandbox.proxy import AllowlistProxy, host_allowed

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
def resolve_locally(monkeypatch):
    real = socket.getaddrinfo
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda host, *args, **kwargs: real("127.0.0.1", *args, **kwargs)
    )


@asynccontextmanager
async def upstream():
    """A server that notes the head of each request and answers `seen`, then echoes in capitals."""
    heads = []

    async def handle(reader, writer):
        heads.append((await reader.readuntil(b"\r\n\r\n")).decode())
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\nseen")
        while data := await reader.read(100):
            writer.write(data.upper())
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    async with server:
        yield server.sockets[0].getsockname()[1], heads


@asynccontextmanager
async def proxy(allowlist, **options):
    denied = []
    proxy = AllowlistProxy(
        lambda: allowlist, lambda client, host: denied.append((client, host)), **options
    )
    proxy.port = await proxy.start("127.0.0.1")
    proxy.denied = denied
    try:
        yield proxy
    finally:
        await proxy.stop()


async def ask(proxy, request: str, then: bytes = b"") -> str:
    """Send a request head to the proxy, and `then` once it has answered; the whole reply."""
    reader, writer = await asyncio.open_connection("127.0.0.1", proxy.port)
    writer.write(request.encode() + b"\r\n\r\n")
    reply = await reader.readuntil(b"\r\n\r\n") if then else b""
    writer.write(then)
    writer.write_eof()
    reply += await reader.read()
    writer.close()
    return reply.decode()


def test_a_host_is_allowed_by_its_own_name_or_a_parent_domain():
    allowlist = ("pypi.org", "files.example.com")
    assert host_allowed("pypi.org", allowlist)
    assert host_allowed("Upload.PyPI.org.", allowlist)
    assert not host_allowed("evilpypi.org", allowlist)
    assert not host_allowed("pypi.org.evil.com", allowlist)
    assert not host_allowed("example.com", allowlist)


async def test_plain_http_is_forwarded_in_origin_form():
    async with upstream() as (port, heads), proxy(["pypi.test"], allow_loopback=True) as p:
        reply = await ask(
            p,
            f"GET http://pypi.test:{port}/simple/?q=1 HTTP/1.1\r\nHost: pypi.test:{port}\r\n"
            "Proxy-Connection: keep-alive",
        )

    assert reply.startswith("HTTP/1.1 200 OK") and reply.endswith("seen")
    assert heads == [
        f"GET /simple/?q=1 HTTP/1.1\r\nHost: pypi.test:{port}\r\nConnection: close\r\n\r\n"
    ]


async def test_connect_tunnels_to_a_subdomain_of_an_allowed_host():
    async with upstream() as (port, heads), proxy(["pypi.test"], allow_loopback=True) as p:
        reply = await ask(
            p, f"CONNECT files.pypi.test:{port} HTTP/1.1", then=b"GET / HTTP/1.1\r\n\r\ntls bytes"
        )

    established, _, tunnelled = reply.partition("\r\n\r\n")
    assert established == "HTTP/1.1 200 Connection established"
    assert tunnelled == "HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\nseenTLS BYTES"
    assert heads == ["GET / HTTP/1.1\r\n\r\n"]


async def test_a_denied_host_is_refused_and_reported_once_per_client():
    allowlist = ["pypi.test"]
    async with upstream() as (port, heads), proxy(allowlist, allow_loopback=True) as p:
        connect = await ask(p, f"CONNECT example.test:{port} HTTP/1.1")
        p.clients["127.0.0.1"] = "/data/agents/ab12cd/workspace"
        plain = await ask(p, f"GET http://example.test:{port}/ HTTP/1.1\r\nHost: example.test")
        await ask(p, f"CONNECT example.test:{port} HTTP/1.1")
        allowlist.append("example.test")
        allowed_now = await ask(p, f"GET http://example.test:{port}/ HTTP/1.1")

    assert connect.startswith("HTTP/1.1 403 Forbidden")
    assert "example.test is not on the swarm's network allowlist" in connect
    assert plain.startswith("HTTP/1.1 403 Forbidden")
    assert p.denied == [
        ("127.0.0.1", "example.test"),
        ("/data/agents/ab12cd/workspace", "example.test"),
    ]
    assert allowed_now.startswith("HTTP/1.1 200 OK") and len(heads) == 1


async def test_the_orchestrators_own_machine_is_never_a_destination():
    async with upstream() as (port, heads), proxy(["localhost"]) as p:
        reply = await ask(p, f"CONNECT localhost:{port} HTTP/1.1")

    assert reply.startswith("HTTP/1.1 502 Bad Gateway")
    assert "an address of the orchestrator's own machine" in reply
    assert heads == [] and p.denied == []


async def test_other_requests_and_unreachable_hosts_get_an_error_reply():
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
        async with proxy(["pypi.test"], allow_loopback=True) as p:
            not_a_proxy_request = await ask(p, "GET /settings HTTP/1.1\r\nHost: pypi.test")
            unreachable = await ask(p, f"CONNECT pypi.test:{port} HTTP/1.1")

    assert not_a_proxy_request.startswith("HTTP/1.1 400 Bad Request")
    assert unreachable.startswith("HTTP/1.1 502 Bad Gateway")
