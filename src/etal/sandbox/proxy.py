"""The allowlisting forward proxy: the Docker sandboxes' only way out to the internet.

It runs in the orchestrator's event loop, on the host's address in the sandboxes' network.
HTTPS goes through `CONNECT` tunnels and plain HTTP requests are forwarded; either way only the
requested host name decides, and the content is passed on untouched (TLS is not opened). A host
is allowed if it is on the allowlist or a subdomain of an entry. A denied request gets a 403
that says so, and is reported once per client and host.
"""

import asyncio
import ipaddress
import logging
import socket
from collections.abc import Callable, Iterable
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

HEADER_TIMEOUT_S = 30.0
CONNECT_TIMEOUT_S = 30.0
_DROPPED_HEADERS = ("proxy-", "connection:", "keep-alive:")


def host_allowed(host: str, allowlist: Iterable[str]) -> bool:
    """Whether `host` is an entry of the allowlist (lower-case host names) or a subdomain of one."""
    host = host.lower().rstrip(".")
    return any(host == entry or host.endswith("." + entry) for entry in allowlist)


class _Refused(Exception):
    """A request the proxy answers itself, with an HTTP status and a line of text."""

    def __init__(self, status: str, text: str) -> None:
        super().__init__(text)
        self.status = status


class AllowlistProxy:
    """`allowed()` gives the current allowlist and is asked on every request, so a changed
    list applies at once. `on_denied(client, host)` is called the first time a client is
    denied a host. `clients` names the clients by their address; others go by the address.

    Destinations on the proxy's own machine (loopback) are refused whatever the allowlist
    says, since the human's interface is served there; `allow_loopback` is for tests.
    """

    def __init__(
        self,
        allowed: Callable[[], Iterable[str]],
        on_denied: Callable[[str, str], None] | None = None,
        *,
        allow_loopback: bool = False,
    ) -> None:
        self.clients: dict[str, str] = {}
        self._allowed = allowed
        self._on_denied = on_denied
        self._allow_loopback = allow_loopback
        self._denied: set[tuple[str, str]] = set()
        self._server: asyncio.Server | None = None
        self._connections: set[asyncio.Task] = set()

    async def start(self, host: str, port: int = 0) -> int:
        """Listen on `host`; returns the port, which is picked by the system if `port` is 0."""
        self._server = await asyncio.start_server(self._handle, host, port)
        return self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server:
            self._server.close()
        connections = list(self._connections)
        for task in connections:
            task.cancel()
        await asyncio.gather(*connections, return_exceptions=True)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        self._connections.add(task)
        upstream: asyncio.StreamWriter | None = None
        try:
            async with asyncio.timeout(HEADER_TIMEOUT_S):
                head = await reader.readuntil(b"\r\n\r\n")
            try:
                host, port, forwarded = _parse(head)
                self._check(writer.get_extra_info("peername")[0], host)
                upstream_reader, upstream = await self._connect(host, port)
            except _Refused as refused:
                text = f"et al. proxy: {refused}\n".encode()
                writer.write(
                    f"HTTP/1.1 {refused.status}\r\nContent-Type: text/plain\r\n"
                    f"Content-Length: {len(text)}\r\nConnection: close\r\n\r\n".encode()
                    + text
                )
                await writer.drain()
                return
            if forwarded is None:
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            else:
                upstream.write(forwarded)
            await _tunnel(reader, writer, upstream_reader, upstream)
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError):
            pass  # the client went away or never sent a request
        finally:
            self._connections.discard(task)
            for stream in (writer, upstream):
                if stream:
                    stream.close()

    def _check(self, address: str, host: str) -> None:
        if host_allowed(host, self._allowed()):
            return
        client = self.clients.get(address, address)
        if (client, host) not in self._denied:
            self._denied.add((client, host))
            logger.warning("Proxy: %s was denied access to %s", client, host)
            if self._on_denied:
                self._on_denied(client, host)
        raise _Refused(
            "403 Forbidden",
            f"{host} is not on the swarm's network allowlist. Only allowlisted package, "
            "dataset and paper sites can be reached from this sandbox.",
        )

    async def _connect(
        self, host: str, port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """Connect to the first address of `host` that answers."""
        error = "it has no address"
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT_S):
                loop = asyncio.get_running_loop()
                for *_, sockaddr in await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM):
                    address = ipaddress.ip_address(sockaddr[0])
                    address = getattr(address, "ipv4_mapped", None) or address
                    if not self._allow_loopback and (address.is_loopback or address.is_unspecified):
                        error = "it is an address of the orchestrator's own machine"
                        continue
                    try:
                        return await asyncio.open_connection(sockaddr[0], port)
                    except OSError as failure:
                        error = str(failure)
        except TimeoutError:
            error = "the connection timed out"
        except (OSError, ValueError) as failure:
            error = str(failure)
        raise _Refused("502 Bad Gateway", f"could not connect to {host}:{port}: {error}")


def _parse(head: bytes) -> tuple[str, int, bytes | None]:
    """The destination host and port of a request head, and the head to send on.

    `CONNECT host:port` has nothing to send on (None). A plain request names its destination
    as an absolute URL; it is sent on in origin form, as the only request of its connection.
    """
    lines = head.decode("latin-1").split("\r\n")
    try:
        method, target, version = lines[0].split(" ")
        if method.upper() == "CONNECT":
            host, _, port = target.rpartition(":")
            return host.strip("[]"), int(port), None
        url = urlsplit(target)
        if url.scheme != "http" or not url.hostname:
            raise ValueError
        port = url.port or 80
    except ValueError:
        raise _Refused(
            "400 Bad Request", "this is an HTTP proxy; send CONNECT or an http:// URL."
        ) from None
    path = (url.path or "/") + (f"?{url.query}" if url.query else "")
    headers = [line for line in lines[1:] if line and not line.lower().startswith(_DROPPED_HEADERS)]
    request = [f"{method} {path} {version}", *headers, "Connection: close", "", ""]
    return url.hostname, port, "\r\n".join(request).encode("latin-1")


async def _tunnel(
    client_reader: asyncio.StreamReader,
    client: asyncio.StreamWriter,
    upstream_reader: asyncio.StreamReader,
    upstream: asyncio.StreamWriter,
) -> None:
    """Copy both directions until both have ended, or until one of them breaks."""
    try:
        async with asyncio.TaskGroup() as group:
            group.create_task(_relay(client_reader, upstream))
            group.create_task(_relay(upstream_reader, client))
    except* OSError:
        pass


async def _relay(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Copy one direction of a connection until its end, then pass the end on."""
    while data := await reader.read(1 << 16):
        writer.write(data)
        await writer.drain()
    writer.write_eof()
