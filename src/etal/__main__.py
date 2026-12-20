"""Entry point: `python -m etal` serves the app on localhost."""

import dataclasses
import sys

import uvicorn

from etal.app import create_app
from etal.config import HOST, Config
from etal.orchestrator.gpu import detect_gpus
from etal.storage import OutdatedDataDir, Storage


def main() -> None:
    config = dataclasses.replace(Config.from_env(), gpus_mb=tuple(detect_gpus()))
    try:
        # Opened once before serving, so an outdated one ends the start with its message alone.
        Storage(config.data_dir).close()
    except OutdatedDataDir as error:
        sys.exit(f"et al. cannot start: {error}")
    # Open GPU lease connections never end by themselves, so shutdown must not wait for them.
    uvicorn.run(create_app(config), host=HOST, port=config.port, timeout_graceful_shutdown=2)


if __name__ == "__main__":
    main()
