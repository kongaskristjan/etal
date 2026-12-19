"""GPU memory lease for training scripts in an et al. sandbox. Standard library only.

Shipped into the sandbox as a single file; it talks to the orchestrator at `ETAL_URL` with
the bearer token `ETAL_TOKEN`.
"""

import http.client
import json
import os
import select
import sys
import threading
import urllib.parse

_held: list[object] = []


class GpuLeaseError(RuntimeError):
    """The orchestrator refused the GPU memory request."""


def request_gpu(mb: int) -> str:
    """Reserve `mb` MB of GPU memory for this process and return the torch device to use.

        from etal_gpu import request_gpu
        device = request_gpu(8000)
        model = Model().to(device)

    Call it once, at the start of the script. It waits while other agents use the GPU memory.
    The memory stays reserved until the process exits, and torch cannot allocate more than
    `mb` MB. Returns e.g. "cuda:0", or "cpu" if there is no CUDA. Raises GpuLeaseError if the
    request is above your limit.
    """
    if _held:
        raise GpuLeaseError("request_gpu() was already called in this process.")
    try:
        url = urllib.parse.urlsplit(os.environ["ETAL_URL"])
        token = os.environ["ETAL_TOKEN"]
    except KeyError as e:
        raise GpuLeaseError(f"{e.args[0]} is not set; run this inside the et al. sandbox.") from e
    connection_class = (
        http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    )
    connection = connection_class(url.netloc)
    connection.request(
        "POST",
        url.path.rstrip("/") + "/agent-api/gpu/lease",
        json.dumps({"mb": mb}),
        {"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    if not select.select([connection.sock], [], [], 1.0)[0]:
        print(f"Waiting in the GPU queue for {mb} MB...", file=sys.stderr, flush=True)
    response = connection.getresponse()
    if response.status != 200:
        raise GpuLeaseError(_detail(response))
    grant = json.loads(response.readline())
    _held.extend([connection, response])
    threading.Thread(target=_drain, args=(response,), daemon=True).start()
    return _limit_torch(grant["device"], grant["mb"])


def _detail(response: http.client.HTTPResponse) -> str:
    body = response.read().decode(errors="replace")
    try:
        detail = json.loads(body)["detail"]
    except (ValueError, KeyError, TypeError):
        detail = body
    return f"GPU request refused ({response.status}): {detail}"


def _drain(response: http.client.HTTPResponse) -> None:
    """Read the keep-alive bytes so the socket buffers never fill up."""
    try:
        while response.read1(1024):
            pass
    except (OSError, http.client.HTTPException):
        pass
    print("Lost the connection to the orchestrator: the GPU lease ended.", file=sys.stderr)


def _limit_torch(device: int, mb: int) -> str:
    try:
        import torch
    except ImportError:
        return "cpu"
    if not torch.cuda.is_available():
        return "cpu"
    total = torch.cuda.get_device_properties(device).total_memory
    torch.cuda.set_per_process_memory_fraction(min(1.0, mb * 2**20 / total), device)
    return f"cuda:{device}"
