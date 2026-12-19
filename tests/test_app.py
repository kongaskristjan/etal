"""Tests for the app factory and the health check."""

from fastapi.testclient import TestClient

from etal.app import create_app
from etal.config import Config
from etal.storage import AgentStatus, AgentType, Storage


def test_healthz_and_data_dir_created(tmp_path):
    data_dir = tmp_path / "data"
    with TestClient(create_app(Config(data_dir=data_dir))) as client:
        assert data_dir.is_dir()
        response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_startup_opens_storage_and_fails_interrupted_agents(tmp_path):
    with Storage(tmp_path) as storage:
        agent = storage.create_agent(
            type=AgentType.COMPOUND,
            harness="fake",
            model="fake-1",
            cost_budget_usd=1.0,
            time_budget_s=60.0,
            status=AgentStatus.RESEARCHING,
        )

    app = create_app(Config(data_dir=tmp_path))
    with TestClient(app):
        assert app.state.storage.get_agent(agent.id).status is AgentStatus.FAILED
