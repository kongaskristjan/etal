"""Tests for the agent kit against a real server: the `etal` command and the fake agent."""

import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import uvicorn
from fastapi import FastAPI
from test_agent_api import SETTINGS, make_agent, make_report

import etal.harness.fake_agent as fake_agent
from etal.agentkit import cli, install_kit
from etal.orchestrator.api import agent_api_router, deliver_report, gpu_usage_logger
from etal.orchestrator.checker import AcceptFirstChecker
from etal.orchestrator.gpu import GpuPool
from etal.storage import AgentStatus, CitationType, DeliveryReason, Storage


@pytest.fixture(scope="module")
def swarm(tmp_path_factory):
    """A served agent API with its storage, and the sandbox environment of an agent."""
    tmp_path = tmp_path_factory.mktemp("swarm")
    storage = Storage(tmp_path / "data")
    pool = GpuPool([1000], on_release=gpu_usage_logger(storage))
    app = FastAPI()
    app.include_router(agent_api_router(storage, pool, AcceptFirstChecker(), lambda: SETTINGS))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    config = uvicorn.Config(app, log_level="warning", lifespan="off", timeout_graceful_shutdown=1)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]})
    thread.start()
    while not server.started:
        time.sleep(0.005)
    kit = tmp_path / "kit"
    install_kit(kit)

    def env(agent):
        return {
            "ETAL_URL": f"http://127.0.0.1:{sock.getsockname()[1]}",
            "ETAL_TOKEN": agent.api_token,
            "PATH": f"{kit}{os.pathsep}{os.environ['PATH']}",
            "PYTHONPATH": str(kit),
        }

    yield SimpleNamespace(storage=storage, pool=pool, env=env)
    server.should_exit = True
    thread.join()
    storage.close()


def run_fake(swarm, agent, *args):
    """Run the fake agent in the agent's workspace; returns the process and its output lines."""
    done = subprocess.run(
        [sys.executable, fake_agent.__file__, *args, "Research the smoke task."],
        cwd=swarm.storage.workspace_dir(agent.id),
        env=os.environ | swarm.env(agent),
        capture_output=True,
        text=True,
        timeout=30,
    )
    return done, [json.loads(line) for line in done.stdout.splitlines()]


def test_help_is_enough_to_use_the_command(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    text = capsys.readouterr().out
    for command in ["status", "reports", "citations", "fetch", "propose", "submit"]:
        assert f"\n  etal {command} " in text
    assert "from etal_gpu import request_gpu" in text
    assert 'etal propose "<direction 1>" "<direction 2>" "<direction 3>"' in text

    with pytest.raises(SystemExit):
        cli.main(["submit", "--help"])
    text = capsys.readouterr().out
    assert all(kind in text for kind in CitationType)


def test_installed_command_runs_from_path(swarm):
    agent = make_agent(swarm.storage)
    done = subprocess.run(
        ["etal", "status"], env=os.environ | swarm.env(agent), capture_output=True, text=True
    )
    assert done.returncode == 0 and f"Agent {agent.id}" in done.stdout


def test_cli_prints_the_budget_and_explains_refusals(swarm, monkeypatch, capsys):
    agent = make_agent(swarm.storage)
    for name, value in swarm.env(agent).items():
        monkeypatch.setenv(name, value)

    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert f"Agent {agent.id}, type: compound" in out
    assert "Direction: none yet" in out
    assert "Budget left: $1.00 of $1.00, 10 min of 10 min." in out
    time_only = make_agent(swarm.storage, cost_budget_usd=None)
    unlimited = make_agent(swarm.storage, cost_budget_usd=None, time_budget_s=None)
    for other, line in ((time_only, "Budget left: 10 min of 10 min."), (unlimited, "")):
        monkeypatch.setenv("ETAL_TOKEN", other.api_token)
        assert cli.main(["status"]) == 0
        out = capsys.readouterr().out
        assert line in out and ("Budget" in out) == bool(line)
    monkeypatch.setenv("ETAL_TOKEN", agent.api_token)
    assert "GPU memory limit: 500 MB." in out
    swarm.pool.fake = True  # a node without a GPU
    try:
        assert cli.main(["status"]) == 0
    finally:
        swarm.pool.fake = False
    out = capsys.readouterr().out
    assert "GPU: none on this node. Use the CPU for any experiments." in out
    assert "etal_gpu" not in out

    assert cli.main(["propose", "only one direction"]) == 1
    assert "etal: You gave 1 direction(s)" in capsys.readouterr().err
    assert cli.main(["submit"]) == 1
    assert "First run `etal propose" in capsys.readouterr().err

    monkeypatch.setenv("ETAL_TOKEN", "wrong")
    assert cli.main(["reports"]) == 1
    assert "does not know this agent token" in capsys.readouterr().err

    closed = socket.socket()
    closed.bind(("127.0.0.1", 0))
    monkeypatch.setenv("ETAL_URL", f"http://127.0.0.1:{closed.getsockname()[1]}")
    closed.close()
    assert cli.main(["status"]) == 3
    assert "cannot reach the orchestrator" in capsys.readouterr().err


def test_fake_agent_mocked_ends_with_a_stored_report(swarm, tmp_path):
    storage = swarm.storage
    cited = make_report(storage, tmp_path)
    given = make_report(storage, tmp_path, cites=[(cited.id, "builds upon")])
    agent = make_agent(storage, status=AgentStatus.STARTING)
    deliver_report(storage, agent.id, given.id, DeliveryReason.INITIAL)

    done, lines = run_fake(swarm, agent, "--model", "mocked")
    assert done.returncode == 0, done.stderr + done.stdout
    assert lines[0]["type"] == "session" and lines[0]["session_id"].startswith("fake-")
    steps = len(lines) - 2
    assert lines[1] == {"type": "usage", **fake_agent.STEP_USAGE}
    assert [line["input_tokens"] for line in lines[1:-1]] == [1000 * n for n in range(1, steps + 1)]
    assert lines[-2]["cost_usd"] == pytest.approx(0.006 * steps)
    assert lines[-1]["type"] == "result" and lines[-1]["ok"] is True

    report_id = f"compound-{agent.id}"
    report = storage.get_report(report_id)
    assert report.title.startswith("Logistic regression") and "One seed" in report.abstract
    folder = storage.report_dir(report_id)
    for name in ["report.md", "assets/loss.svg", "assets/results.json", "code/train.py"]:
        assert (folder / name).is_file(), name
    assert {c.target_id for c in storage.citations_from(report_id)} == {given.id, cited.id}
    reasons = {d.report_id: d.reason for d in storage.deliveries_to_agent(agent.id)}
    assert reasons == {given.id: "initial", cited.id: "citation"}
    assert storage.get_agent(agent.id).status == AgentStatus.DONE
    assert storage.agent_usage(agent.id).gpu_mb_seconds > 0


def test_fake_agent_bad_report_fixes_the_problems(swarm):
    agent = make_agent(swarm.storage, type="independent")
    done, lines = run_fake(swarm, agent, "--model", "bad-report")
    assert done.returncode == 0, done.stderr + done.stdout
    assert "after fixing 2 problems" in lines[-1]["text"]
    assert swarm.storage.get_report(f"independent-{agent.id}") is not None


def test_fake_agent_crash_and_resume(swarm):
    agent = make_agent(swarm.storage, type="independent")
    done, lines = run_fake(swarm, agent, "--model", "crash")
    assert done.returncode == 3
    assert lines[-1]["type"] == "usage"
    assert swarm.storage.get_agent(agent.id).status == AgentStatus.RESEARCHING

    session = lines[0]["session_id"]
    done, lines = run_fake(swarm, agent, "--model", "slow", "--resume", session)
    assert done.returncode == 0, done.stderr + done.stdout
    assert lines[0] == {"type": "session", "session_id": session}
    assert Path(swarm.storage.report_dir(f"independent-{agent.id}"), "report.md").is_file()


def test_fake_agent_flocks_and_reproduces_when_its_instruction_allows(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    given = "compound-1a2b3c"
    question = "How does the seed change the loss curve?"
    (tmp_path / "reports" / given).mkdir(parents=True)
    (tmp_path / "reports" / given / "report.md").write_text(f"# T\n\n## Direction\n\n{question}\n")

    reproducing = "Test claims. May reproduce prior results."
    own = fake_agent.directions("00000b", "Explore.", [])
    assert len(set(own)) == 3 and own == fake_agent.directions("00000b", "Build.", ["no-file"])
    assert fake_agent.directions("00000b", reproducing, [given]) == [question, *own[:2]]
    assert fake_agent.directions("00000a", "Build.", [given])[0] == question
    reproduction = f"Reproduce the loss curve of {given} with a new seed"
    assert fake_agent.directions("00000a", reproducing, [given])[0] == reproduction

    folder = tmp_path / "reports" / "criticize-00000a"
    (folder / "assets").mkdir(parents=True)
    result = {"losses": [0.7, 0.2], "learning_rate": 0.5, "accuracy": 0.9, "seed": 1, "device": "c"}
    fake_agent.write_report(folder, "00000a", result, [given], reproduction)
    report = (folder / "report.md").read_text()
    assert f"[{given} (reproduces)](../{given}/report.md)" in report
    assert f"## Direction\n\n{reproduction}\n" in report
