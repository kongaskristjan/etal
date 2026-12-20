"""The human user interface: server-rendered pages with htmx, mounted on the app by `install`.

Every module in `pages/` is one page. It exposes `router` (an APIRouter with the page's
routes) and `NAV` (its `NavEntry` in the top navigation), keeps its templates in
`templates/<page>/` and extends `templates/base.html`. Pages are discovered, so adding one
touches no shared file.
"""

import importlib
import pkgutil

from fastapi import Depends, FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from etal.web import errors, pages
from etal.web.swarm import swarm_status
from etal.web.ui import WEB_DIR, require_same_origin, templates


def install(app: FastAPI) -> None:
    """Mount the static files and every page, and answer errors (see `errors`); `/` opens the
    first page of the navigation."""
    errors.install(app)
    modules = [
        importlib.import_module(f"{pages.__name__}.{info.name}")
        for info in pkgutil.iter_modules(pages.__path__)
    ]
    modules.sort(key=lambda module: module.NAV.order)
    for module in modules:
        app.include_router(module.router, dependencies=[Depends(require_same_origin)])
    templates.env.globals.update(nav=[module.NAV for module in modules], swarm_status=swarm_status)
    app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")
    home = modules[0].NAV.href

    @app.get("/", include_in_schema=False)
    def index() -> RedirectResponse:
        return RedirectResponse(home)
