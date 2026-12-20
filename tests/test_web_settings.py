"""Tests for the Settings page: the form, saving, revisions, and the swarm control in the header."""

import dataclasses
from dataclasses import fields
from html import escape

import pytest
from fastapi.testclient import TestClient

from etal.app import create_app
from etal.config import Config
from etal.settings import (
    DEFAULT_AGENT_TYPES,
    AgentType,
    ModelChoice,
    Settings,
    current_settings,
    save_settings,
)
from etal.storage import AgentStatus, Usage
from etal.web.settings_diff import line_diff
from etal.web.settings_form import FIELDS, to_form

GOAL = "Make small transformers train faster."


@pytest.fixture
def client(tmp_path):
    """A client on an empty data directory; the orchestrator never gets to spawn agents, and
    `client.wakes` counts the calls that would make it look at the settings at once."""
    app = create_app(Config(data_dir=tmp_path), tick_s=3600)
    with TestClient(app, follow_redirects=False) as client:
        client.storage = client.app.state.storage
        client.wakes = []
        client.app.state.orchestrator.wake = lambda: client.wakes.append(True)
        yield client


def revisions(client):
    return client.storage.list_settings_revisions()


def save(client, base=None, **changes):
    """Post the form as the page shows it for the settings in effect, with some fields changed."""
    settings, revision_id = current_settings(client.storage)
    form = to_form(settings) | {"base": "" if revision_id is None else str(revision_id)}
    if base is not None:
        form = to_form(Settings.from_dict(revisions(client)[base - 1].document)) | {"base": base}
    return client.post("/settings", data=form | changes)


def test_form_covers_every_setting_and_shows_the_values_in_effect(client):
    assert {field.name for field in FIELDS} == {f.name for f in fields(Settings)} - {"running"}

    page = client.get("/settings").text
    assert '<a href="/settings" aria-current="page">Settings</a>' in page
    assert "The defaults are in effect" in page
    assert 'name="concurrency" value="2"' in page
    assert 'name="agent_types.1.name" value="compound"' in page
    assert 'name="agent_types.1.weight" value="30"' in page
    assert 'name="agent_types.3.name" value="online"' in page
    assert 'name="agent_types.3.weight" value="10"' in page
    assert 'name="agent_types.3.min_reports" value="0"' in page
    assert '<option value="compound" selected>compound</option>' in page
    assert 'name="cost_budget_usd" value="" placeholder="no limit"' in page
    assert '<option value="fake" selected>fake</option>' in page
    assert 'name="models.0.model" value="mocked"' in page
    assert "Cost budget per agent</label>" in page
    # The type cards' group title stands for their label and carries its tooltip.
    assert '<h2>Agent types<button type="button" class="tip" id="tip-agent_types"' in page
    assert "Agent types</label>" not in page
    assert '<span id="label-models">Models</span>' in page
    assert 'role="group" aria-labelledby="label-models"' in page
    for editor in ("models", "agent_types"):
        assert f'for="input-{editor}"' not in page
    assert '<option value="claude">claude</option>' in page
    assert "You are the duplicate checker of a research swarm." in page

    save_settings(client.storage, dataclasses.replace(Settings(), goal=GOAL, concurrency=7))
    page = client.get("/settings").text
    assert f">{GOAL}</textarea>" in page
    assert 'name="concurrency" value="7"' in page
    assert "Revision 1</a> is in effect" in page


def test_save_creates_a_revision_that_is_in_effect(client):
    response = save(
        client,
        **{
            "goal": f"  {GOAL}\r\nIn two lines. ",
            "time_budget_s": "900",
            "spend_cap_usd": "50",
            "agent_types.2.weight": "2",
            "models.0.weight": "2",
            "models.3.harness": "claude",
            "models.3.model": "claude-opus-4-8",
            "models.3.weight": "1",
        },
    )
    assert response.headers["location"] == "/settings?saved=1"
    settings, revision_id = current_settings(client.storage)
    assert revision_id == 1
    assert settings.goal == f"{GOAL}\nIn two lines."
    assert (settings.time_budget_s, settings.spend_cap_usd) == (900, 50)
    assert settings.agent_types[2].weight == 2
    assert settings.models == (
        ModelChoice("fake", "mocked", 2.0),
        ModelChoice("claude", "claude-opus-4-8", 1.0),
    )

    page = client.get(response.headers["location"]).text
    assert 'Saved as <a href="/settings/revisions/1">revision 1</a>, now in effect.' in page
    assert 'name="agent_types.2.weight" value="2"' in page
    assert 'name="models.1.model" value="claude-opus-4-8"' in page


def test_the_limits_are_set_and_removed_by_emptying_their_fields(client):
    limits = {"cost_budget_usd": "2.5", "time_budget_s": "600", "spend_cap_usd": "40"}
    assert save(client, **limits).status_code == 303
    settings = current_settings(client.storage)[0]
    assert (settings.cost_budget_usd, settings.time_budget_s, settings.spend_cap_usd) == (
        2.5,
        600,
        40,
    )
    assert save(client, **dict.fromkeys(limits, "")).status_code == 303
    assert current_settings(client.storage)[0] == Settings()


def test_gpu_settings_are_shown_and_saved_only_on_a_node_with_a_gpu(client, tmp_path):
    save_settings(client.storage, dataclasses.replace(Settings(), gpu_limit_mb=1000))
    page = client.get("/settings").text
    assert 'id="section-gpu"' not in page and 'name="gpu_limit_mb"' not in page
    form = {k: v for k, v in to_form(Settings()).items() if "gpu" not in k} | {"base": "1"}
    assert client.post("/settings", data=form | {"concurrency": "3"}).status_code == 303
    assert current_settings(client.storage)[0].gpu_limit_mb == 1000

    app = create_app(Config(data_dir=tmp_path / "gpu", gpus_mb=(24576,)), tick_s=3600)
    with TestClient(app) as on_gpu_node:
        page = on_gpu_node.get("/settings").text
    assert 'name="gpu_limit_mb"' in page and 'name="fake_gpu_mb"' not in page


def test_a_switch_is_off_when_its_checkbox_is_not_posted(client):
    assert 'name="delete_workspaces" value="on" checked' in client.get("/settings").text
    form = to_form(Settings()) | {"base": ""}
    del form["delete_workspaces"]
    client.post("/settings", data=form)
    assert not current_settings(client.storage)[0].delete_workspaces
    assert 'name="delete_workspaces" value="on" aria' in client.get("/settings").text


def test_delegation_prompt_survives_switching_off_and_on(client):
    client.storage.add_settings_revision({"agent_instructions": "My existing instructions."})
    assert 'name="encourage_delegation" value="on" checked' in client.get("/settings").text
    text = "Ask one sub-agent to run the experiment."
    assert save(client, encourage_delegation="", delegation_prompt=text).status_code == 303
    settings, revision = current_settings(client.storage)
    assert not settings.encourage_delegation
    assert settings.agent_instructions == "My existing instructions."
    assert text in client.get(f"/settings/revisions/{revision}").text
    assert save(client, encourage_delegation="on").status_code == 303
    assert current_settings(client.storage)[0] == dataclasses.replace(
        settings, encourage_delegation=True, delegation_prompt=text
    )


def test_billing_warns_of_the_api_keys_missing_for_the_listed_harnesses(client, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("CODEX_API_KEY", "sk-secret")
    page = client.get("/settings").text
    assert '<option value="subscription" selected>Subscription</option>' in page
    assert "data-billing-warning" not in page  # only fake agents, which need no key

    models = (ModelChoice("claude", "claude-opus-5-5"), ModelChoice("codex", "gpt-6-luna"))
    save_settings(client.storage, dataclasses.replace(Settings(), models=models))
    page = client.get("/settings").text
    assert '<p class="field-warning" data-billing-warning hidden>' in page
    assert "ANTHROPIC_API_KEY is not set on the server" in page and "sk-secret" not in page

    assert save(client, billing="api").status_code == 303
    assert current_settings(client.storage)[0].billing == "api"
    page = client.get("/settings").text
    assert '<option value="api" selected>API key</option>' in page
    assert '<p class="field-warning" data-billing-warning>' in page


def test_problems_are_shown_with_the_entered_values(client):
    response = save(client, goal=GOAL, concurrency="0", **{"models.0.model": " "})
    assert response.status_code == 422
    assert revisions(client) == []
    page = response.text
    assert '<a href="#concurrency">Concurrent agents must be at least 1.</a>' in page
    assert '<p class="field-problem">Concurrent agents must be at least 1.</p>' in page
    assert '<a href="#models">Every model needs both a harness and a model name.</a>' in page
    assert f">{GOAL}</textarea>" in page
    assert 'name="concurrency" value="0"' in page
    assert "data-dirty" in page


def test_model_controls_offer_the_models_of_their_harness(client):
    models = (ModelChoice("claude", "claude-opus-5-5"), ModelChoice("codex", "gpt-6.2-sol-2026"))
    save_settings(client.storage, dataclasses.replace(Settings(), models=models))
    page = client.get("/settings").text
    first, second = page.index('name="models.0.harness"'), page.index('name="models.1.harness"')
    listed, custom = (
        page[first:second],
        page[second : page.index("<template data-row-template>", second)],
    )
    assert '<option value="claude-opus-5-5" selected>claude-opus-5-5</option>' in listed
    assert "gpt-" not in listed and "claude-opus-4-8" not in listed
    assert 'name="models.0.model" value="claude-opus-5-5"' in listed
    assert 'autocapitalize="off" hidden>' in listed
    assert '<option value="other" selected>other…</option>' in custom
    assert 'name="models.1.model" value="gpt-6.2-sol-2026"' in custom
    assert 'autocapitalize="off">' in custom


def test_model_efforts_and_subagents_survive_save_history_and_reload(client):
    legacy = {"harness": "codex", "model": "gpt-6-luna"}
    client.storage.add_settings_revision({"models": [legacy], "checker_model": legacy})
    changes = {
        "models.0.effort": "high",
        "models.0.subagent_model": "gpt-custom",
        "models.0.subagent_effort": "low",
        "checker_model.effort": "medium",
        "checker_model.subagent_model": "gpt-6.2-sol",
        "checker_model.subagent_effort": "ultra",
        "overview_model.harness": "claude",
        "overview_model.model": "claude-opus-5-5",
        "overview_model.effort": "max",
        "overview_model.subagent_model": "claude-haiku-5-5",
        "overview_model.subagent_effort": "low",
    }
    assert save(client, **changes).headers["location"] == "/settings?saved=2"
    assert to_form(current_settings(client.storage)[0]).items() >= changes.items()
    assert save(client).headers["location"] == "/settings?unchanged=1"
    page = client.get("/settings").text
    assert 'name="models.0.subagent_model" value="gpt-custom"' in page
    assert '<option value="ultra" selected>ultra</option>' in page
    history = client.get("/settings/revisions/2").text
    assert "effort high, sub-agent model gpt-custom, sub-agent effort low" in history
    assert "effort medium, sub-agent model gpt-6.2-sol, sub-agent effort ultra" in history
    assert "effort max, sub-agent model claude-haiku-5-5, sub-agent effort low" in history
    previous = client.get("/settings?revision=1").text
    assert 'name="models.0.subagent_model" value=""' in previous
    assert save(client, base=1).headers["location"] == "/settings?saved=3"
    assert current_settings(client.storage)[0] == Settings.from_dict(revisions(client)[0].document)


def test_save_refuses_a_model_under_a_harness_that_cannot_run_it(client):
    mismatched = {
        "models.0.harness": "codex",
        "models.0.model": "claude-opus-5-5",
        "checker_model.harness": "claude",
        "checker_model.model": "gpt-6.3-astra",
    }
    response = save(client, **mismatched)
    assert response.status_code == 422
    assert revisions(client) == []
    assert (
        '<a href="#models">Models: claude-opus-5-5 is a claude model; '
        "choose the claude harness or a codex model.</a>" in response.text
    )
    assert (
        '<a href="#checker_model">Duplicate checker model: gpt-6.3-astra is a codex model; '
        "choose the codex harness or a claude model.</a>" in response.text
    )

    unknown = save(client, **{"models.0.harness": "codex", "models.0.model": "o9-preview"})
    assert unknown.headers["location"] == "/settings?saved=1"


def test_unchanged_save_creates_no_revision(client):
    assert save(client, goal=GOAL).headers["location"] == "/settings?saved=1"
    response = save(client)
    assert response.headers["location"] == "/settings?unchanged=1"
    assert "Nothing was changed" in client.get(response.headers["location"]).text

    # Weights are shown rounded; saving the form as shown must not store the rounding.
    third = dataclasses.replace(DEFAULT_AGENT_TYPES[0], weight=1 / 3)
    uneven = Settings(goal=GOAL, agent_types=(third, *DEFAULT_AGENT_TYPES[1:]))
    save_settings(client.storage, uneven)
    assert 'name="agent_types.0.weight" value="0.333333333333"' in client.get("/settings").text
    assert save(client, concurrency="3").headers["location"] == "/settings?saved=3"
    assert current_settings(client.storage)[0].agent_types == uneven.agent_types
    assert save(client).headers["location"] == "/settings?unchanged=1"
    assert len(revisions(client)) == 3


def test_revisions_show_what_changed(client):
    save(client, goal=f"{GOAL}\nUse three seeds.")
    save(client, goal=f"{GOAL}\nUse five seeds.", concurrency="4")
    agent = client.storage.create_agent(
        type="independent",
        harness="fake",
        model="mocked",
        cost_budget_usd=5.0,
        time_budget_s=60.0,
        settings_revision_id=2,
    )
    assert agent.settings_revision_id == 2

    listing = client.get("/settings/revisions").text
    assert listing.index("Revision 2</a>") < listing.index("Revision 1</a>")
    assert '<span class="chip">Concurrent agents <b>2 → 4</b></span>' in listing
    assert '<span class="chip" title="Edited">Research goal</span>' in listing

    view = client.get("/settings/revisions/2").text
    assert 'Changed against <a href="/settings/revisions/1">revision 1</a>' in view
    assert (
        '<span class="old">2</span> <span class="arrow">→</span> <span class="new">4</span>' in view
    )
    assert f'<div class="line same">{GOAL}</div>' in view
    assert '<div class="line del">Use <mark>three</mark> seeds.</div>' in view
    assert '<div class="line add">Use <mark>five</mark> seeds.</div>' in view
    assert '<a href="/agents?revision=2">1 agent</a> spawned under it' in view
    assert '<a href="/agents?revision=2">1</a>' in listing
    assert '<dt>Time budget per agent<button type="button" class="tip"' in view
    assert "<dd>no limit</dd>" in view
    assert 'href="/settings?revision=2"' not in view

    first = client.get("/settings/revisions/1").text
    assert "Changed against the defaults" in first
    assert 'href="/settings?revision=1"' in first
    assert client.get("/settings/revisions/3").status_code == 404


def test_an_old_revision_is_loaded_into_the_form_and_saved_as_a_new_one(client):
    save(client, goal=GOAL, concurrency="3")
    save(client, concurrency="5")
    client.post("/settings/swarm", data={"running": "1", "revision": "2"})

    page = client.get("/settings?revision=1").text
    assert 'name="concurrency" value="3"' in page
    assert 'name="base" value="1"' in page
    assert 'These are the values of <a href="/settings/revisions/1">revision 1</a>' in page
    assert client.get("/settings?revision=9").status_code == 404

    assert save(client, base=1).headers["location"] == "/settings?saved=4"
    settings, _ = current_settings(client.storage)
    assert (settings.concurrency, settings.running) == (3, True)


def test_line_diff_leaves_out_distant_unchanged_lines():
    old = "\n".join(f"line {n}" for n in range(1, 11))
    diff = line_diff(old, old.replace("line 6", "another 6") + "\nline 11")
    assert [(line.kind, "".join(text for text, _ in line.parts)) for line in diff] == [
        ("skip", "3 unchanged lines"),
        ("same", "line 4"),
        ("same", "line 5"),
        ("del", "line 6"),
        ("add", "another 6"),
        ("same", "line 7"),
        ("same", "line 8"),
        ("same", "line 9"),
        ("same", "line 10"),
        ("add", "line 11"),
    ]
    assert diff[3].parts == (("line", True), (" 6", False))


def test_header_shows_the_swarm_state_and_live_numbers_on_every_page(client):
    page = client.get("/reports").text
    assert 'class="swarm swarm-paused"' in page
    assert 'set a research goal in <a href="/settings#goal">Settings</a>' in page
    assert 'hx-get="/settings/swarm" hx-trigger="every 5s"' in page
    assert "<b>0</b>/2 agents" in page and "<b>$0.00</b> spent" in page

    save_settings(
        client.storage,
        dataclasses.replace(Settings(), goal=GOAL, running=True, spend_cap_usd=10.0),
    )
    agents = [
        client.storage.create_agent(
            type="independent",
            harness="fake",
            model="mocked",
            cost_budget_usd=5.0,
            time_budget_s=60.0,
            status=status,
        )
        for status in (AgentStatus.RESEARCHING, AgentStatus.DONE, AgentStatus.FAILED)
    ]
    client.storage.log_usage(agents[0].id, Usage(cost_usd=1.25))
    client.storage.log_usage(agents[1].id, Usage(cost_usd=3.0))
    control = client.get("/settings/swarm").text
    assert 'class="swarm swarm-running"' in control
    assert "<b>1</b>/2 agents" in control and "<b>$4.25</b> of $10.00" in control
    assert ">Pause</button>" in control

    client.storage.log_usage(agents[0].id, Usage(cost_usd=6.0))
    control = client.get("/settings/swarm").text
    assert 'class="swarm swarm-capped"' in control and "Spend cap reached" in control


def test_header_shows_why_the_orchestrator_paused_the_swarm_or_spawns_nothing(client):
    reason = "Paused after 3 failed agents in a row. Last failure: Not logged in"
    client.app.state.orchestrator.pause_reason = reason
    control = client.get("/settings/swarm").text
    assert f'<span class="swarm-reason" title="{reason}">{reason}</span>' in control

    save_settings(client.storage, Settings(goal=GOAL, running=True))
    idle = "No agent can be spawned: every agent type with a weight needs more reports"
    client.app.state.orchestrator.idle_reason = idle
    control = client.get("/settings/swarm").text
    assert f'<span class="swarm-reason" title="{idle}">{idle}</span>' in control


def test_start_confirmation_reviews_saved_settings(client):
    save(client, goal=GOAL, concurrency="4", spend_cap_usd="75")
    htmx = {"HX-Request": "true"}
    page = client.get("/reports").text
    assert 'hx-get="/settings/swarm/start" hx-target="#start-confirmation"' in page
    confirmation = client.get("/settings/swarm/start", headers=htmx)
    assert confirmation.headers["Cache-Control"] == "no-store"
    assert GOAL in confirmation.text
    assert '<p class="start-billing">Subscription</p>' in confirmation.text
    assert "start-warning" not in confirmation.text
    assert "fake / mocked" in confirmation.text and "fake / checker" in confirmation.text
    assert "fake / overview" not in confirmation.text
    assert "<dd>4</dd>" in confirmation.text and "<dd>$75.00</dd>" in confirmation.text
    assert 'name="revision" value="1"' in confirmation.text
    assert not current_settings(client.storage)[0].running

    # A click alone, without a confirmation revision, still cannot start the swarm.
    unconfirmed = client.post("/settings/swarm", data={"running": "1"}, headers=htmx)
    assert "Start the swarm?" in unconfirmed.text
    assert not current_settings(client.storage)[0].running
    assert len(revisions(client)) == 1


def test_start_requires_confirmation_again_after_settings_change(client):
    save(client, goal=GOAL)
    htmx = {"HX-Request": "true"}
    client.get("/settings/swarm/start", headers=htmx)
    save_settings(
        client.storage,
        Settings(
            goal="<new> goal",
            billing="api",
            models=(ModelChoice("fake", "mocked"), ModelChoice("fake", "unused", weight=0)),
        ),
    )
    stale = client.post("/settings/swarm", data={"running": "1", "revision": "1"}, headers=htmx)
    assert "Settings have changed" in stale.text
    assert "&lt;new&gt; goal" in stale.text
    assert '<p class="start-billing">API key</p>' in stale.text
    assert 'class="start-warning"' in stale.text and "real money" in stale.text
    assert "fake / unused" not in stale.text
    assert "<dd>No limit</dd>" in stale.text
    assert 'name="revision" value="2"' in stale.text
    assert not current_settings(client.storage)[0].running
    assert len(revisions(client)) == 2

    started = client.post("/settings/swarm", data={"running": "1", "revision": "2"}, headers=htmx)
    assert 'class="swarm swarm-running"' in started.text
    assert 'hx-swap-oob="true"' in started.text
    assert current_settings(client.storage)[0].running and client.wakes
    assert '<span class="chip chip-good">Started</span>' in client.get("/settings/revisions").text

    paused = client.post("/settings/swarm", data={"running": "0"}, headers=htmx)
    assert 'class="swarm swarm-paused"' in paused.text
    settings, revision_id = current_settings(client.storage)
    assert (settings.running, settings.goal, revision_id) == (False, "<new> goal", 4)
    assert client.post("/settings/swarm", data={"running": "maybe"}).status_code == 422


def test_start_confirmation_without_htmx(client):
    save(client, goal=GOAL)
    page = client.get("/settings/swarm/start").text
    assert '<section class="start-panel"' in page
    assert 'name="revision" value="1"' in page
    unconfirmed = client.post("/settings/swarm", data={"running": "1"})
    assert "Start the swarm?" in unconfirmed.text
    assert not current_settings(client.storage)[0].running
    plain = client.post("/settings/swarm", data={"running": "1", "revision": "1"})
    assert (plain.status_code, plain.headers["location"]) == (303, "/settings")
    assert current_settings(client.storage)[0].running


def test_swarm_does_not_run_without_a_goal(client):
    htmx = {"HX-Request": "true"}
    for response in (
        client.get("/settings/swarm/start", headers=htmx),
        client.post("/settings/swarm", data={"running": "1"}, headers=htmx),
        client.post("/settings/swarm", data={"running": "1"}),
    ):
        assert '<a href="/settings#goal"' in response.text and "Set the goal</a>" in response.text
        assert 'name="running" value="1"' not in response.text
    assert revisions(client) == []

    save_settings(client.storage, dataclasses.replace(Settings(), goal=GOAL, running=True))
    cleared = save(client, goal="")
    assert cleared.status_code == 422
    assert escape("Research goal is empty") in cleared.text
    assert current_settings(client.storage)[0].goal == GOAL


def test_network_allowlist_is_edited_one_host_per_line(client):
    save(client, network_allowlist="pypi.org\r\n  arxiv.org, example.com\r\n")
    assert current_settings(client.storage)[0].network_allowlist == (
        "pypi.org",
        "arxiv.org",
        "example.com",
    )
    assert "pypi.org\narxiv.org\nexample.com</textarea>" in client.get("/settings").text


def without_type(form, number):
    return {
        key: value for key, value in form.items() if not key.startswith(f"agent_types.{number}.")
    }


def test_agent_types_are_added_and_removed_and_show_in_the_revisions(client):
    save(client, goal=GOAL)
    form = without_type(to_form(current_settings(client.storage)[0]), 0) | {"base": "1"}
    added = {"name": " Deep-Dive", "instruction": "Dig.\r\nThen dig more.", "weight": "5"}
    added |= {"reports": "2", "min_reports": "1"}
    form |= {f"agent_types.7.{part}": value for part, value in added.items()}
    response = client.post("/settings", data=form | {"fallback_type": "deep-dive"})
    assert response.headers["location"] == "/settings?saved=2"
    settings = current_settings(client.storage)[0]
    assert [kind.name for kind in settings.agent_types] == [
        "compound",
        "criticize",
        "online",
        "deep-dive",
    ]
    assert settings.agent_types[3] == AgentType("deep-dive", "Dig.\nThen dig more.", 5, 2, 1)
    assert settings.fallback_type == "deep-dive"

    page = client.get("/settings").text
    assert 'name="agent_types.3.name" value="deep-dive"' in page
    assert '<option value="deep-dive" selected>deep-dive</option>' in page

    view = client.get("/settings/revisions/2").text
    names = 'independent, compound, criticize, online</span> <span class="arrow">→</span> '
    assert names + '<span class="new">compound, criticize, online, deep-dive</span>' in view
    assert "<h3>Agent type deep-dive: instruction</h3>" in view
    assert '<div class="line add">Then dig more.</div>' in view
    assert "<h3>Agent type independent: instruction</h3>" in view
    assert '<div class="line del">Uncover and understand' in view
    listing = client.get("/settings/revisions").text
    assert '<span class="chip">Fallback type <b>compound → deep-dive</b></span>' in listing


def test_agent_type_problems_are_shown_at_their_card(client):
    form = to_form(Settings()) | {"base": ""}
    bad = form | {
        "agent_types.1.name": "a/b",
        "agent_types.2.name": "independent",
        "agent_types.2.reports": "-1",
    }
    response = client.post("/settings", data=bad)
    assert response.status_code == 422
    page = response.text
    assert '<a href="#agent_types">Agent type 2: `a/b` cannot be a name.' in page
    cards = page.split('<fieldset class="type-card')[1:]
    assert cards[0].startswith('" aria-label="Agent type independent"')
    assert cards[1].startswith(' invalid"') and "Agent type 2: `a/b` cannot be a name." in cards[1]
    assert "Agent type 3: `independent` is also the name of agent type 1" in cards[2]
    assert "Agent type 3: the number of prior reports must be 0 or greater." in cards[2]
    assert '<a href="#fallback_type">Fallback type: `compound` is not in the list' in page
    assert '<option value="compound" selected>compound (not listed)</option>' in page
    assert revisions(client) == []

    response = client.post("/settings", data={"base": "", "fallback_type": "compound"})
    assert "Keep at least one agent type." in response.text
