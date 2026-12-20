"""FastAPI app factory; the lifespan hook owns the process-wide resources."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI

from etal.backend import sandbox_backend
from etal.config import Config
from etal.orchestrator.api import clear_workspace
from etal.orchestrator.loop import Orchestrator
from etal.settings import current_settings
from etal.storage import Storage
from etal.web import install as install_web


def create_app(config: Config, **orchestrator_options: Any) -> FastAPI:
    """The app serving on `config.port`; `orchestrator_options` go to the `Orchestrator`, over
    those of the sandbox backend."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        with Storage(config.data_dir) as storage:
            app.state.storage = storage
            interrupted = storage.fail_interrupted_agents()
            if current_settings(storage)[0].delete_workspaces:
                for agent_id in interrupted:
                    clear_workspace(storage, storage.get_agent(agent_id))
            async with sandbox_backend(config, storage) as backend:
                options = {"gpus_mb": config.gpus_mb, **backend.options, **orchestrator_options}
                orchestrator = Orchestrator(storage, backend.base_url, **options)
                app.state.orchestrator = orchestrator
                app.include_router(orchestrator.router)
                if backend.agent_app:
                    backend.agent_app.include_router(orchestrator.router)
                async with orchestrator:
                    yield

    app = FastAPI(title="et al.", lifespan=lifespan)
    app.state.config = config

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    install_web(app)
    return app
