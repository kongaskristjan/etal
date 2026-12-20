"""Tests for the configuration switch between the sandbox backends, the credentials passed into
sandboxes, and the Docker backend's wiring: a fake swarm run by the app against a fake `docker`
executable that runs the containers' commands locally."""

import asyncio
import dataclasses
import http.client
import itertools
import urllib.parse
from pathlib import Path

import pytest
from test_loop import until

from etal.app import create_app
from etal.backend import denied_host_logger, sandbox_backend
from etal.config import Config
from etal.harness.credentials import (
    Billing,
    MissingApiKey,
    credentials_env,
    host_claude_login,
    missing_api_keys,
    shared_login_volumes,
)
from etal.settings import current_settings, save_settings
from etal.storage import AgentStatus, Storage

pytestmark = pytest.mark.anyio


def test_sandbox_backend_comes_from_the_environment(monkeypatch):
    monkeypatch.delenv("SANDBOX", raising=False)
    assert Config.from_env().sandbox == "subprocess"

    monkeypatch.delenv("SHARE_HOST_LOGINS", raising=False)
    assert Config.from_env().share_host_logins

    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.setenv("SANDBOX", "docker")
    monkeypatch.setenv("DOCKER_IMAGE", "my-image")
    monkeypatch.setenv("SHARE_HOST_LOGINS", "0")
    config = Config.from_env()
    assert (config.sandbox, config.docker_image, config.share_host_logins) == (
        "docker", "my-image", False,
    )  # fmt: skip

    monkeypatch.setenv("SANDBOX", "podman")
    with pytest.raises(ValueError, match="SANDBOX must be one of subprocess, docker"):
        Config.from_env()

    monkeypatch.setattr("sys.platform", "darwin")
    monkeypatch.setenv("SANDBOX", "docker")
    with pytest.raises(ValueError, match="SANDBOX=docker needs Linux"):
        Config.from_env()


async def test_subprocess_backend_uses_localhost_and_no_docker(tmp_path, fake_docker):
    with Storage(tmp_path / "data") as storage:
        async with sandbox_backend(Config(port=8123), storage) as backend:
            assert backend.base_url == "http://127.0.0.1:8123"
            assert backend.options == {} and backend.agent_app is None
    assert fake_docker.calls() == []


def test_billing_decides_between_subscription_token_and_api_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant")
    monkeypatch.setenv("CODEX_API_KEY", "sk-codex")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-oat")
    subscription, api = Billing.SUBSCRIPTION, Billing.API
    assert credentials_env("claude", subscription) == {"CLAUDE_CODE_OAUTH_TOKEN": "sk-oat"}
    assert credentials_env("codex", subscription) == {}
    assert credentials_env("claude", api) == {"ANTHROPIC_API_KEY": "sk-ant"}
    assert credentials_env("codex", api) == {"CODEX_API_KEY": "sk-codex"}
    assert credentials_env("fake", api) == {}

    monkeypatch.delenv("CODEX_API_KEY")
    assert missing_api_keys(["codex", "fake", "claude", "codex"]) == ["CODEX_API_KEY"]
    with pytest.raises(MissingApiKey, match="but CODEX_API_KEY is not set"):
        credentials_env("codex", api)


def test_host_claude_login_follows_claude_config_dir(monkeypatch, tmp_path):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    assert host_claude_login() == Path.home() / ".claude/.credentials.json"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    assert host_claude_login() == tmp_path / ".credentials.json"


def test_host_login_is_mounted_over_a_placeholder_only_while_shared(tmp_path):
    host_login, home = tmp_path / "host.json", tmp_path / "home"
    placeholder = home / ".claude/.credentials.json"
    assert shared_login_volumes(True, host_login, home, "/h") == []  # the host has no login
    assert not placeholder.parent.exists()

    host_login.write_text("{}")
    volumes = shared_login_volumes(True, host_login, home, "/h")
    assert volumes == [f"{host_login}:/h/.claude/.credentials.json"]
    assert placeholder.read_text() == "" and placeholder.stat().st_mode & 0o777 == 0o600

    assert shared_login_volumes(False, host_login, home, "/h") == []
    assert not placeholder.exists()

    placeholder.write_text("own login")  # by `make login-claude`
    assert shared_login_volumes(True, host_login, home, "/h") == volumes
    assert shared_login_volumes(False, host_login, home, "/h") == []
    assert placeholder.read_text() == "own login"


def test_denied_hosts_are_logged_per_agent(tmp_path):
    with Storage(tmp_path) as storage:
        agent = storage.create_agent(
            type="independent", harness="fake", model="mocked",
            cost_budget_usd=1.0, time_budget_s=60.0,
        )  # fmt: skip
        log = denied_host_logger(storage)
        log(str(storage.workspace_dir(agent.id).resolve()), "example.com")
        log(str(storage.agent_dir(agent.id).resolve() / "checker"), "example.org")
        log("172.18.0.9", "example.net")
        denied = storage.logs_dir(agent.id) / "denied-hosts.log"
        assert denied.read_text() == "example.com\nexample.org\n"


def get(url: str, proxy: str | None = None) -> tuple[int, str]:
    """A GET without a token, directly or through an HTTP proxy; status and body."""
    target = urllib.parse.urlsplit(proxy or url)
    connection = http.client.HTTPConnection(target.netloc, timeout=5)
    connection.request("GET", url if proxy else urllib.parse.urlsplit(url).path)
    response = connection.getresponse()
    return response.status, response.read().decode()


async def test_fake_swarm_runs_in_docker_sandboxes(tmp_path, fake_docker, monkeypatch):
    (fake_docker.state / "stale").write_text("0ld1\n")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    host_login = tmp_path / "claude/.credentials.json"
    host_login.parent.mkdir()
    host_login.write_text("{}")
    data_dir = (tmp_path / "data").resolve()
    config = Config(data_dir=data_dir, sandbox="docker", docker_image="image")
    app = create_app(config, tick_s=0.01)
    async with app.router.lifespan_context(app):
        storage = app.state.storage
        settings = dataclasses.replace(current_settings(storage)[0], running=True, goal="Go.")
        save_settings(storage, dataclasses.replace(settings, concurrency=1))
        await until(lambda: storage.list_agents())
        save_settings(storage, dataclasses.replace(settings, running=False))
        await until(lambda: not app.state.orchestrator.active_agent_ids)
        [agent] = storage.list_agents()
        assert (agent.status, agent.failure_reason) == (AgentStatus.DONE, None)
        api = app.state.orchestrator._new_sandbox(Billing.API)
        assert all(".credentials.json" not in volume for volume in api._volumes)

        run = next(call for call in fake_docker.calls() if call[0] == "run")
        env = dict(
            value.split("=", 1) for flag, value in itertools.pairwise(run) if flag == "--env"
        )
        api, proxy = env["ETAL_URL"], env["HTTPS_PROXY"]
        assert (await asyncio.to_thread(get, f"{api}/agent-api/status"))[0] == 401
        assert (await asyncio.to_thread(get, f"{api}/settings"))[0] == 404
        assert (await asyncio.to_thread(get, f"{api}/healthz"))[0] == 404
        denied = await asyncio.to_thread(get, "http://example.com/", proxy)
        assert denied[0] == 403 and "allowlist" in denied[1]

    calls = fake_docker.calls()
    assert [call[:2] for call in calls[:4]] == [
        ["network", "inspect"], ["network", "create"], ["network", "inspect"], ["ps", "--all"],
    ]  # fmt: skip
    assert calls[4] == ["rm", "--force", "0ld1"]
    workspace = storage.workspace_dir(agent.id)
    volumes = [value for flag, value in itertools.pairwise(run) if flag == "--volume"]
    assert volumes == [
        f"{workspace}:{workspace}",
        f"{data_dir}/kit:/opt/etal/kit:ro",
        f"{Path('src/etal/harness/fake_agent.py').resolve()}:/opt/etal/fake_agent.py:ro",
        f"{data_dir}/home:/home/agent",
        f"{host_login}:/home/agent/.claude/.credentials.json",
    ]
    assert (data_dir / "home/.claude/.credentials.json").is_file() and "--gpus" not in run
    assert env == {
        "HOME": "/home/agent",
        **dict.fromkeys(("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"), proxy),
        "NO_PROXY": "127.0.0.1,localhost,127.0.0.1",
        "no_proxy": "127.0.0.1,localhost,127.0.0.1",
        "CUDA_DEVICE_ORDER": "PCI_BUS_ID",
        "ETAL_URL": api,
        "ETAL_TOKEN": agent.api_token,
        "PYTHONPATH": "/opt/etal/kit",
    }
    assert api.startswith("http://127.0.0.1:") and proxy.startswith("http://127.0.0.1:")
    name = run[run.index("--name") + 1]
    assert ["rm", "--force", name] in calls
    session = next(call for call in calls if call[0] == "exec")
    assert session[-5:-1] == ["python3", "/opt/etal/fake_agent.py", "--model", "mocked"]
