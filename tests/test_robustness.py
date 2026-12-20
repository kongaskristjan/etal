"""No route answers bad input with a server error, and how refused and failed requests are
answered: a page, an htmx message or JSON.

Every route of the app, taken from its own schema, gets ids that do not exist, bad query values
and bad form fields, on a data directory with content and on an empty one. The form fields are
every `name` in the templates and the settings form, so a new route or field is covered without
being listed here. The test client raises an unexpected exception instead of answering 500, so a
failure shows its traceback.
"""

import re

import pytest
from fastapi.testclient import TestClient
from test_agent_api import make_agent, make_report

from etal.app import create_app
from etal.config import Config
from etal.settings import Settings, save_settings
from etal.storage import AgentStatus, SpecialType
from etal.web.settings_form import to_form
from etal.web.ui import WEB_DIR

BAD_IDS = ("zzzzzz", "..", "a" * 300, "\u00fc", "-1", "99999999999999999999999")
BAD_VALUES = ("", "nan", "-1", "1e309", "99999999999999999999999", "\u00b2", "x" * 5000, "\0")
FORM = {"Content-Type": "application/x-www-form-urlencoded"}
TEMPLATE_FIELD = re.compile(r'name="([\w.]+)"')


def form_fields() -> set[str]:
    names = set(to_form(Settings())) | {"base", "running"}
    for template in (WEB_DIR / "templates").rglob("*.html"):
        names |= set(TEMPLATE_FIELD.findall(template.read_text()))
    return names


def routes(app) -> list[tuple[str, str, list[str]]]:
    """Every route as (method, path template, query parameters), from the app's own schema."""
    return [
        (method.upper(), path, [p["name"] for p in op.get("parameters", ()) if p["in"] == "query"])
        for path, operations in app.openapi()["paths"].items()
        for method, op in operations.items()
    ]


def sweep(client, real: dict[str, str]) -> int:
    """Send the bad inputs to every route; the number of requests sent."""
    fields = sorted(form_fields())
    token = real.pop("token")
    sent = 0

    def send(method, path, **kwargs):
        nonlocal sent
        sent += 1
        response = client.request(method, path, **kwargs)
        assert response.status_code < 500, (method, path, kwargs, response.text[:300])

    for method, template, queries in routes(client.app):
        params = re.findall(r"{(\w+)}", template)
        real_path = template
        for name in params:
            real_path = real_path.replace(f"{{{name}}}", real.get(name, "x"))
        api = template.startswith("/agent-api")
        auth = {"Authorization": f"Bearer {token}"} if api else {}
        for name in params:
            for bad in BAD_IDS:
                path = template.replace(f"{{{name}}}", bad)
                for other in params:
                    path = path.replace(f"{{{other}}}", real.get(other, "x"))
                send(method, path, headers=auth | {"HX-Request": "true"})
        for value in BAD_VALUES[:5]:
            send(method, real_path, params={q: value for q in queries}, headers=auth)
        send(method, real_path, headers={"Accept": "text/html"})
        if method != "POST":
            continue
        if api:
            for body in (b"{", b'{"directions": NaN, "mb": NaN}', b'{"mb": 1e999}'):
                send(method, real_path, content=body, headers=auth)
            continue
        send(method, real_path, content=b"\xff=%ff", headers={"HX-Request": "true"})
        for value in BAD_VALUES:
            send(method, real_path, data={name: [value, value] for name in fields})
    return sent


@pytest.fixture
def app(tmp_path):
    """The app without harnesses, so that nothing it is asked to launch can start."""
    return create_app(Config(data_dir=tmp_path / "data"), harnesses={})


def test_no_route_answers_bad_input_with_a_server_error(app, tmp_path):
    with TestClient(app, follow_redirects=False) as client:
        storage = app.state.storage
        report = make_report(storage, tmp_path)
        (storage.report_dir(report.id) / "assets").mkdir()
        (storage.report_dir(report.id) / "assets" / "fig.svg").write_text("<svg/>")
        failed = make_agent(storage, status=AgentStatus.FAILED)
        make_agent(storage, type=SpecialType.OVERVIEW, status=AgentStatus.DONE)
        assignment = storage.create_assignment(
            instruction="Look", probability=0.5, max_agents=None, agent_type=None, report_ids=[]
        )
        revision = save_settings(storage, Settings(goal="A goal"))
        real = {
            "agent_id": failed.id,
            "report_id": report.id,
            "assignment_id": str(assignment.id),
            "revision_id": str(revision),
            "name": "session",
            "path": "assets/fig.svg",
            "token": failed.api_token,
        }
        # Files of known agents and reports that are gone.
        (storage.agent_dir(failed.id) / "logs" / "session.log").mkdir(parents=True)
        assert sweep(client, real) > 300


def test_empty_data_directory_has_no_server_error(app):
    with TestClient(app, follow_redirects=False) as client:
        for method, path, _ in routes(app):
            if method == "GET" and "{" not in path:
                assert client.get(path, headers={"Accept": "text/html"}).status_code < 500, path


def test_errors_are_a_page_a_message_or_json_by_who_asked(app):
    with TestClient(app, follow_redirects=False) as client:
        page = client.get("/agents/zzzzzz", headers={"Accept": "text/html"})
        assert page.status_code == 404 and "<h1>Not found</h1>" in page.text
        assert "No such agent." in page.text
        htmx = client.post("/settings/swarm", data={"running": "2"}, headers={"HX-Request": "1"})
        assert htmx.status_code == 422 and htmx.headers["X-Etal-Error"] == "1"
        assert htmx.text == "Running must be 0 or 1."
        api = client.get("/agent-api/status", headers={"Authorization": "Bearer nope"})
        assert api.status_code == 401 and "ETAL_TOKEN" in api.json()["detail"]


def test_an_unexpected_exception_gives_a_page_and_still_reaches_the_log(app, monkeypatch):
    def broken(request):
        raise RuntimeError("broken")

    monkeypatch.setattr("etal.web.pages.settings.swarm_status", broken)
    with TestClient(app, raise_server_exceptions=False) as client:
        page = client.get("/settings/swarm", headers={"Accept": "text/html"})
        htmx = client.get("/settings/swarm", headers={"HX-Request": "true"})
    assert page.status_code == 500 and "Something went wrong" in page.text
    assert "RuntimeError" in page.text and "server log" in page.text
    assert htmx.status_code == 500 and htmx.headers["X-Etal-Error"] == "1"
    with TestClient(app) as client, pytest.raises(RuntimeError, match="broken"):
        client.get("/settings/swarm")


def test_forms_no_browser_sends_are_refused(app):
    with TestClient(app) as client:
        nul = client.post("/reports/overview", data={"message": "a\0b"})
        latin1 = client.post("/reports/overview", content=b"message=%ff", headers=FORM)
    assert nul.status_code == 400 and "NUL" in nul.json()["detail"]
    assert latin1.status_code == 400 and "UTF-8" in latin1.json()["detail"]
