"""GPU VRAM leases: an in-memory pool with a strict FIFO queue, and the agent-facing lease endpoint.

A lease lives exactly as long as the HTTP connection that requested it, so it ends when the
training process exits or its container dies, without the agent doing anything.

`detect_gpus` asks `nvidia-smi` for the node's GPUs, which the pool is built from.
"""

import asyncio
import json
import logging
import subprocess
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel
from starlette.types import Receive, Scope, Send

logger = logging.getLogger(__name__)

NVIDIA_SMI = ("nvidia-smi", "--query-gpu=index,memory.total", "--format=csv,noheader,nounits")


def parse_nvidia_smi(output: str) -> list[int]:
    """The memory of each GPU in MiB, in index order, from the output of `NVIDIA_SMI`: one
    `index, memory.total` line per GPU."""
    rows = sorted(
        tuple(int(cell) for cell in line.split(",")) for line in output.splitlines() if line.strip()
    )
    if any(len(row) != 2 for row in rows) or [row[0] for row in rows] != list(range(len(rows))):
        raise ValueError(f"unexpected nvidia-smi output: {output!r}")
    return [mb for _, mb in rows]


def detect_gpus() -> list[int]:
    """The memory of the node's GPUs in MiB, in `nvidia-smi` index order; empty without any."""
    try:
        done = subprocess.run(NVIDIA_SMI, capture_output=True, text=True, check=True, timeout=30)
        return parse_nvidia_smi(done.stdout)
    except FileNotFoundError:
        return []
    except (subprocess.SubprocessError, ValueError) as error:
        logger.warning("GPU detection failed, using the fake GPU of the settings: %s", error)
        return []


class GpuError(Exception):
    """A lease request that can never be granted; the message is shown to the agent."""


@dataclass(eq=False)
class Lease:
    agent_id: str
    mb: int
    since: str
    """UTC time the request was queued, then the time it was granted."""
    device: int | None = None
    """None while the request is queued."""
    started: float = field(default=0.0, repr=False)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class GpuPool:
    """VRAM of the node's GPUs, leased in MB to agents first-fit from a strict FIFO queue.

    The head of the queue is never overtaken, so a large request cannot starve.
    `on_release(lease, mb_seconds)` is called whenever a granted lease ends. A `fake` pool
    stands in for the GPU of a node that has none, for the fake agent and the tests.
    """

    def __init__(
        self,
        devices_mb: Sequence[int],
        on_release: Callable[[Lease, float], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        fake: bool = False,
    ) -> None:
        self.totals = list(devices_mb)
        self.fake = fake
        self._on_release = on_release
        self._clock = clock
        self._granted: list[Lease] = []
        self._waiting: dict[Lease, asyncio.Future[None]] = {}

    async def acquire(self, agent_id: str, mb: int, limit_mb: int) -> Lease:
        """Wait for a lease of `mb` MB; raises GpuError at once if it can never be granted."""
        self._check(agent_id, mb, limit_mb)
        lease = Lease(agent_id, mb, since=_now())
        future = asyncio.get_running_loop().create_future()
        self._waiting[lease] = future
        self._dispatch()
        try:
            await future
        except asyncio.CancelledError:
            if lease.device is None:
                self._waiting.pop(lease, None)
                self._dispatch()
            else:
                self.release(lease)
            raise
        return lease

    def release(self, lease: Lease) -> float:
        """End a granted lease and return its usage in MB-seconds (0 if it is not held)."""
        if lease not in self._granted:
            return 0.0
        self._granted.remove(lease)
        mb_seconds = lease.mb * (self._clock() - lease.started)
        if self._on_release:
            self._on_release(lease, mb_seconds)
        self._dispatch()
        return mb_seconds

    def snapshot(self) -> dict[str, Any]:
        """Per device the total, used MB and leases, plus the queue in order."""

        def info(lease: Lease) -> dict[str, Any]:
            return {"agent_id": lease.agent_id, "mb": lease.mb, "since": lease.since}

        return {
            "devices": [
                {
                    "index": i,
                    "total_mb": total,
                    "used_mb": self._used(i),
                    "leases": [info(lease) for lease in self._granted if lease.device == i],
                }
                for i, total in enumerate(self.totals)
            ],
            "queue": [info(lease) for lease in self._waiting],
        }

    def _check(self, agent_id: str, mb: int, limit_mb: int) -> None:
        if mb <= 0:
            raise GpuError(f"Requested {mb} MB of GPU memory; request a positive amount.")
        if mb > limit_mb:
            raise GpuError(
                f"Requested {mb} MB of GPU memory, but your limit is {limit_mb} MB. Request less."
            )
        reserved = sum(
            lease.mb for lease in [*self._granted, *self._waiting] if lease.agent_id == agent_id
        )
        if reserved + mb > limit_mb:
            raise GpuError(
                f"Requested {mb} MB of GPU memory, but your other processes already hold or wait "
                f"for {reserved} MB and your limit is {limit_mb} MB. Request less, or end those "
                "processes first."
            )
        largest = max(self.totals, default=0)
        if mb > largest:
            raise GpuError(
                f"Requested {mb} MB of GPU memory, but the largest GPU has {largest} MB."
            )

    def _used(self, device: int) -> int:
        return sum(lease.mb for lease in self._granted if lease.device == device)

    def _dispatch(self) -> None:
        """Grant queued requests in order until the head does not fit on any device."""
        while self._waiting:
            lease, future = next(iter(self._waiting.items()))
            if future.done():
                del self._waiting[lease]
                continue
            device = next(
                (i for i, total in enumerate(self.totals) if total - self._used(i) >= lease.mb),
                None,
            )
            if device is None:
                return
            del self._waiting[lease]
            lease.device, lease.since, lease.started = device, _now(), self._clock()
            self._granted.append(lease)
            future.set_result(None)


class LeaseRequest(BaseModel):
    mb: int


def gpu_router(
    pool: GpuPool,
    current_agent: Callable[..., Any],
    limit_for: Callable[[str], int],
    keepalive: float = 15.0,
) -> APIRouter:
    """`POST /agent-api/gpu/lease {"mb": n}`: hold a VRAM lease for the life of the connection.

    `current_agent` is a FastAPI dependency returning the caller's agent id, and `limit_for`
    gives that agent's limit in MB.
    """
    router = APIRouter(prefix="/agent-api")

    @router.post("/gpu/lease")
    async def lease(
        body: LeaseRequest, agent_id: Annotated[str, Depends(current_agent)]
    ) -> Response:
        return _LeaseResponse(pool, agent_id, body.mb, limit_for(agent_id), keepalive)

    return router


async def _wait_disconnect(receive: Receive) -> None:
    while (await receive())["type"] != "http.disconnect":
        pass


class _LeaseResponse(Response):
    """Waits for the lease, streams the grant line and keep-alive newlines until the client
    disconnects, then releases the lease.

    A refused request gets a 400 with `{"detail": message}` instead.
    """

    def __init__(self, pool: GpuPool, agent_id: str, mb: int, limit_mb: int, keepalive: float):
        super().__init__()
        self.args = pool, agent_id, mb, limit_mb
        self.keepalive = keepalive

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        pool, agent_id, mb, limit_mb = self.args
        disconnected = asyncio.ensure_future(_wait_disconnect(receive))
        acquiring = asyncio.ensure_future(pool.acquire(agent_id, mb, limit_mb))
        try:
            await asyncio.wait({disconnected, acquiring}, return_when=asyncio.FIRST_COMPLETED)
            if disconnected.done():
                return
            try:
                lease = acquiring.result()
            except GpuError as e:
                await _send_json(send, 400, {"detail": str(e)}, more_body=False)
                return
            grant = {"device": lease.device, "mb": lease.mb, "total_mb": pool.totals[lease.device]}
            await _send_json(send, 200, grant, more_body=True)
            while not (await asyncio.wait({disconnected}, timeout=self.keepalive))[0]:
                await send({"type": "http.response.body", "body": b"\n", "more_body": True})
        except OSError:
            pass
        finally:
            disconnected.cancel()
            acquiring.cancel()
            if acquiring.done() and not acquiring.cancelled() and not acquiring.exception():
                pool.release(acquiring.result())


async def _send_json(send: Send, status: int, payload: dict[str, Any], more_body: bool) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/x-ndjson")],
        }
    )
    body = json.dumps(payload).encode() + b"\n"
    await send({"type": "http.response.body", "body": body, "more_body": more_body})
