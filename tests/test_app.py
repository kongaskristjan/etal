"""Tests for the app factory and the health check."""

from fastapi.testclient import TestClient
from test_agent_api import make_agent, make_report

from etal.app import create_app
from etal.config import Config
from etal.orchestrator.api import create_report_folder, deliver_report
from etal.storage import AgentStatus, DeliveryReason, Storage


def test_healthz_and_data_dir_created(tmp_path):
    data_dir = tmp_path / "data"
    with TestClient(create_app(Config(data_dir=data_dir))) as client:
        assert data_dir.is_dir()
        response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_startup_opens_storage_and_fails_interrupted_agents(tmp_path):
    with Storage(tmp_path / "data") as storage:
        given = make_report(storage, tmp_path)
        agent = make_agent(storage, status=AgentStatus.RESEARCHING)
        deliver_report(storage, agent.id, given.id, DeliveryReason.INITIAL)
        create_report_folder(storage, agent)

    app = create_app(Config(data_dir=tmp_path / "data"))
    with TestClient(app):
        assert app.state.storage.get_agent(agent.id).status is AgentStatus.FAILED
        reports = app.state.storage.workspace_dir(agent.id) / "reports"
        assert [folder.name for folder in reports.iterdir()] == [f"compound-{agent.id}"]
