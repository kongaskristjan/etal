"""FastAPI app factory; the lifespan hook owns the process-wide resources."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI

from etal.config import HOST, Config
from etal.orchestrator.loop import Orchestrator
from etal.storage import Storage
from etal.web import install as install_web


def create_app(config: Config, **orchestrator_options: Any) -> FastAPI:
    """The app serving on `config.port`; `orchestrator_options` go to the `Orchestrator`."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        with Storage(config.data_dir) as storage:
            app.state.storage = storage
            storage.fail_interrupted_agents()
            orchestrator = Orchestrator(
                storage, f"http://{HOST}:{config.port}", **orchestrator_options
            )
            app.state.orchestrator = orchestrator
            app.include_router(orchestrator.router)
            async with orchestrator:
                yield

    app = FastAPI(title="et al.", lifespan=lifespan)
    app.state.config = config

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    install_web(app)
    return app
