"""Entry point: `python -m etal` serves the app on localhost."""

import uvicorn

from etal.app import create_app
from etal.config import HOST, Config


def main() -> None:
    config = Config.from_env()
    # Open GPU lease connections never end by themselves, so shutdown must not wait for them.
    uvicorn.run(create_app(config), host=HOST, port=config.port, timeout_graceful_shutdown=2)


if __name__ == "__main__":
    main()
