"""How refused and failed requests are answered: a page, an htmx message or JSON."""

import pytest
from fastapi.testclient import TestClient

from etal.app import create_app
from etal.config import Config


@pytest.fixture
def app(tmp_path):
    """The app without harnesses, so that nothing it is asked to launch can start."""
    return create_app(Config(data_dir=tmp_path / "data"), harnesses={})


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
