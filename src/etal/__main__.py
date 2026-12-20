"""Entry point: `python -m etal` upgrades the data directory, then serves the app on localhost."""

import dataclasses
import sys

import uvicorn

from etal.app import create_app
from etal.config import HOST, Config
from etal.orchestrator.gpu import detect_gpus
from etal.settings import document_problems
from etal.storage import DataDirError, upgrade


def main() -> None:
    try:
        config = dataclasses.replace(Config.from_env(), gpus_mb=tuple(detect_gpus()))
    except ValueError as error:
        sys.exit(f"et al. cannot start: {error}")
    try:
        # Before anything else opens it, so a refusal ends the start with its message alone.
        if done := upgrade(config.data_dir, check=document_problems):
            print(f"et al.: {done}", file=sys.stderr, flush=True)
    except DataDirError as error:
        sys.exit(f"et al. cannot start: {error}")
    # Open GPU lease connections never end by themselves, so shutdown must not wait for them.
    uvicorn.run(create_app(config), host=HOST, port=config.port, timeout_graceful_shutdown=2)


if __name__ == "__main__":
    main()
