"""FastAPI app factory; the lifespan hook owns the process-wide resources."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from etal.config import Config
from etal.storage import Storage
from etal.web import install as install_web


def create_app(config: Config) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        with Storage(config.data_dir) as storage:
            app.state.storage = storage
            storage.fail_interrupted_agents()
            yield

    app = FastAPI(title="et al.", lifespan=lifespan)
    app.state.config = config

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    install_web(app)
    return app
