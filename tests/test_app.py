"""Tests for the app factory and the health check."""

from fastapi.testclient import TestClient

from etal.app import create_app
from etal.config import Config


def test_healthz_and_data_dir_created(tmp_path):
    data_dir = tmp_path / "data"
    with TestClient(create_app(Config(data_dir=data_dir))) as client:
        assert data_dir.is_dir()
        response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
