"""The Settings page: the form over all settings, their revisions, and the swarm start/pause."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from itertools import zip_longest

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from etal.harness.credentials import missing_api_keys
from etal.harness.models import CURRENT_MODELS, effort_levels
from etal.settings import Settings, SettingsError, current_settings
from etal.storage import SettingsRevision, Storage
from etal.web.settings_diff import Change, changes, grouped_leaves, line_diff
from etal.web.settings_form import (
    FIELDS,
    assign_problems,
    from_form,
    hidden_fields,
    shown_groups,
    to_form,
)
from etal.web.swarm import save_checked, set_running, swarm_status
from etal.web.ui import NavEntry, RowId, form_values, get_storage, render, whole_number

NAV = NavEntry("Settings", "/settings", order=40)
router = APIRouter(prefix="/settings")

RECENT_REVISIONS = 6


@dataclass(frozen=True)
class RevisionRow:
    """A revision with what it changed against the one before (the defaults for the first)."""

    revision: SettingsRevision
    settings: Settings
    changes: list[Change]
    agents: int
    replaced_at: str | None

    @property
    def seconds_in_effect(self) -> float | None:
        if self.replaced_at is None:
            return None
        saved = datetime.fromisoformat(self.revision.created_at)
        return (datetime.fromisoformat(self.replaced_at) - saved).total_seconds()


def _history(storage: Storage) -> list[RevisionRow]:
    """Every revision, oldest first."""
    revisions = storage.list_settings_revisions()
    spawned = Counter(agent.settings_revision_id for agent in storage.list_agents())
    rows = []
    previous = Settings()
    for revision, successor in zip_longest(revisions, revisions[1:]):
        settings = Settings.from_dict(revision.document)
        rows.append(
            RevisionRow(
                revision,
                settings,
                changes(previous, settings),
                spawned[revision.id],
                successor.created_at if successor else None,
            )
        )
        previous = settings
    return rows


def _hidden(request: Request) -> frozenset[str]:
    return hidden_fields(real_gpu=not request.app.state.orchestrator.pool.fake)


def _form_page(
    request: Request,
    form: dict[str, str],
    base_id: int | None,
    problems: list[str] | None = None,
    **context,
) -> HTMLResponse:
    history = _history(get_storage(request))
    assigned = assign_problems(problems or [])
    field_problems: dict[str, list[str]] = {}
    for problem, field in assigned:
        if field:
            field_problems.setdefault(field.name, []).append(problem)
    context |= {
        "groups": shown_groups(_hidden(request)),
        "values": form,
        "base_id": base_id,
        "problems": assigned,
        "field_problems": field_problems,
        "current": history[-1] if history else None,
        "recent": history[: -RECENT_REVISIONS - 1 : -1],
        "revision_count": len(history),
        "options": {
            "field_problems": field_problems,
            "harnesses": tuple(request.app.state.orchestrator.harnesses),
            "models": CURRENT_MODELS,
            "efforts": {
                harness: {model: effort_levels(harness, model) for model in (*models, "")}
                for harness, models in CURRENT_MODELS.items()
            },
            # The API keys that agents of the harnesses in the form would lack.
            "missing_api_keys": missing_api_keys(
                value for key, value in form.items() if key.endswith(".harness")
            ),
        },
    }
    response = render(request, "settings/form.html", context)
    response.status_code = 422 if problems else 200
    return response


@router.get("")
async def settings_form(
    request: Request,
    revision: RowId | None = None,
    saved: RowId | None = None,
    unchanged: bool = False,
) -> HTMLResponse:
    """The form with the settings in effect, or with those of `revision` to save them again."""
    storage = get_storage(request)
    settings, current_id = current_settings(storage)
    needs_goal = not settings.goal
    loaded = None
    if revision is not None and revision != current_id:
        loaded = storage.get_settings_revision(revision)
        if loaded is None:
            raise HTTPException(404, "no such revision")
        settings = Settings.from_dict(loaded.document)
    return _form_page(
        request,
        to_form(settings),
        loaded.id if loaded else current_id,
        loaded=loaded,
        saved=saved if saved == current_id else None,
        unchanged=unchanged,
        needs_goal=needs_goal and not loaded,
    )


@router.post("")
async def save(request: Request) -> Response:
    """Save the form as a new revision; problems are shown with the entered values."""
    storage = get_storage(request)
    form = await form_values(request)
    current, current_id = current_settings(storage)
    base_id = whole_number(form.get("base", ""))
    revision = storage.get_settings_revision(base_id) if base_id is not None else None
    base = Settings.from_dict(revision.document) if revision else Settings()
    try:
        document = from_form(form, base, _hidden(request)) | {"running": current.running}
        settings = Settings.from_dict(document)
        if mismatches := settings.model_mismatches():
            raise SettingsError(mismatches)
        revision_id = save_checked(storage, settings)
        request.app.state.orchestrator.wake()
    except SettingsError as error:
        loaded = revision if revision and revision.id != current_id else None
        return _form_page(request, form, base_id, error.problems, loaded=loaded)
    outcome = "unchanged=1" if revision_id == current_id else f"saved={revision_id}"
    return RedirectResponse(f"{router.prefix}?{outcome}", 303)


@router.get("/revisions")
async def revision_list(request: Request) -> HTMLResponse:
    history = _history(get_storage(request))
    return render(request, "settings/revisions.html", {"rows": history[::-1]})


@router.get("/revisions/{revision_id}")
async def revision_view(request: Request, revision_id: RowId) -> HTMLResponse:
    """One revision: what it changed, and every setting that was in effect under it."""
    history = _history(get_storage(request))
    position = next((i for i, row in enumerate(history) if row.revision.id == revision_id), None)
    if position is None:
        raise HTTPException(404, "no such revision")
    row = history[position]
    context = {
        "row": row,
        "older": history[position - 1] if position else None,
        "newer": history[position + 1] if position + 1 < len(history) else None,
        "groups": grouped_leaves(row.settings),
        "line_diff": line_diff,
    }
    return render(request, "settings/revision.html", context)


@router.get("/swarm")
async def swarm(request: Request) -> HTMLResponse:
    """The swarm status control of the page header, which polls this."""
    return render(request, "_swarm.html", {"swarm": swarm_status(request)})


@router.get("/swarm/start")
async def start_confirmation(request: Request) -> HTMLResponse:
    """Show the settings in effect, in a dialog or on a page for navigation without htmx."""
    settings, revision_id = current_settings(get_storage(request))
    return _start_confirmation(request, settings, revision_id)


def _start_confirmation(
    request: Request, settings: Settings, revision_id: int | None, *, changed: bool = False
) -> HTMLResponse:
    modal = "hx-request" in request.headers
    response = render(
        request,
        "settings/_start.html" if modal else "settings/start.html",
        {
            "settings": settings,
            "revision_id": revision_id,
            "changed": changed,
            "fields": {field.name: field for field in FIELDS},
            "modal": modal,
        },
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.post("/swarm")
async def toggle_swarm(request: Request) -> Response:
    """Pause immediately; start only after confirmation of the settings revision in effect."""
    form = await form_values(request)
    if form.get("running") not in ("0", "1"):
        raise HTTPException(422, "running must be 0 or 1")
    storage = get_storage(request)
    running = form["running"] == "1"
    settings, revision_id = current_settings(storage)
    if running and not settings.running:
        confirmed = form.get("revision")
        if not settings.goal or confirmed != str(revision_id):
            return _start_confirmation(
                request, settings, revision_id, changed=confirmed is not None
            )
    if running != settings.running:
        set_running(storage, running)
        request.app.state.orchestrator.wake()
    if "hx-request" not in request.headers:
        return RedirectResponse(router.prefix, 303)
    return render(request, "_swarm.html", {"swarm": swarm_status(request), "swarm_oob": running})
