"""Tests for the swarm settings model and its revisions in storage."""

import dataclasses

import pytest

from etal.harness.models import CURRENT_MODELS, harness_of
from etal.harness.pricing import PRICES
from etal.settings import (
    DEFAULT_AGENT_TYPES,
    AgentType,
    ModelChoice,
    ModelRef,
    Settings,
    SettingsError,
    current_settings,
    save_settings,
    settings_at,
)
from etal.storage import Storage


@pytest.fixture
def storage(tmp_path):
    with Storage(tmp_path) as storage:
        yield storage


def problems(**values):
    with pytest.raises(SettingsError) as error:
        Settings.from_dict(values)
    return error.value.problems


def test_defaults_when_nothing_is_stored(storage):
    settings, revision_id = current_settings(storage)
    assert revision_id is None
    assert settings == Settings()
    assert not settings.running
    assert settings.cost_budget_usd is settings.time_budget_s is settings.spend_cap_usd is None
    assert settings.grace_cost_usd == 50.0
    assert settings.grace_time_s == 1800.0
    assert [(t.name, t.weight, t.reports, t.min_reports) for t in settings.agent_types] == [
        ("independent", 30, 0, 2),
        ("compound", 30, 4, 3),
        ("criticize", 30, 4, 3),
        ("online", 10, 4, 0),
    ]
    assert settings.fallback_type == "compound"
    assert settings.models == (ModelChoice("fake", "mocked", 1.0),)
    assert settings.checker_model == ModelRef("fake", "checker")
    assert settings.checker_time_s == 1800
    assert settings.overview_model == ModelRef("fake", "overview")
    assert "index.json" in settings.overview_prompt
    assert (
        "etal --help" in settings.agent_instructions and "verdict.json" in settings.checker_prompt
    )
    assert "look at each figure you made before you describe it" in settings.agent_instructions


def test_save_round_trip_and_unchanged_save(storage):
    changed = dataclasses.replace(
        Settings(),
        running=True,
        goal="Train a better tiny model",
        spend_cap_usd=50.0,
        grace_cost_usd=0.5,
        grace_time_s=600.0,
        models=(ModelChoice("claude", "opus", 2.0), ModelChoice("codex", "gpt", 1.0)),
    )
    revision_id = save_settings(storage, changed)

    assert current_settings(storage) == (changed, revision_id)
    assert settings_at(storage, revision_id) == changed
    assert settings_at(storage, revision_id + 1) is None
    assert save_settings(storage, Settings.from_dict(changed.to_dict())) == revision_id
    assert len(storage.list_settings_revisions()) == 1


def test_first_save_of_defaults_pins_them_as_a_revision(storage):
    revision_id = save_settings(storage, Settings())
    assert current_settings(storage) == (Settings(), revision_id)


def test_model_overrides_round_trip_and_distinguish_weighted_rows(storage):
    row = ModelChoice(
        "codex",
        "gpt-6.3-astra",
        2,
        effort="persistent",
        subagent_model="gpt-6-luna",
        subagent_effort="low",
    )
    settings = Settings(
        models=(row, dataclasses.replace(row, effort="medium")),
        checker_model=ModelRef("claude", "opus", effort="max"),
        overview_model=ModelRef("codex", "gpt-6.2-sol", subagent_effort="ultra"),
    )
    save_settings(storage, settings)
    assert current_settings(storage)[0] == settings
    with pytest.raises(SettingsError, match="listed more than once"):
        Settings(models=(row, dataclasses.replace(row, weight=3)))


def test_model_overrides_are_validated_for_the_selected_cli_and_model():
    found = problems(
        models=[{"harness": "fake", "model": "mocked", "effort": "low"}],
        checker_model={"harness": "claude", "model": "opus", "subagent_model": "gpt-6-luna"},
        overview_model={
            "harness": "codex",
            "model": "gpt-6.3-astra",
            "subagent_model": "gpt-6-luna",
            "subagent_effort": "ultra",
        },
    )
    assert len(found) == 3
    assert "mocked does not support effort" in found[0]
    assert "choose a claude sub-agent model" in found[1].lower()
    assert "gpt-6-luna does not support sub-agent effort" in found[2]


def test_missing_and_unknown_keys():
    settings = Settings.from_dict(
        {
            "concurrency": 5,
            "type_objectives": {"compound": "Combine.", "overview": "ignored"},
            "agent_types": [{"name": "solo", "instruction": "Work alone."}],
            "fallback_type": "solo",
            "models": [{"harness": "claude", "model": "opus"}],
            "added_later": True,
        }
    )
    assert settings == dataclasses.replace(
        Settings(),
        concurrency=5,
        agent_types=(AgentType("solo", "Work alone.", weight=1.0, reports=0, min_reports=0),),
        fallback_type="solo",
        models=(ModelChoice("claude", "opus", 1.0),),
    )


def test_numbers_may_come_as_text():
    settings = Settings.from_dict(
        {"concurrency": "3", "time_budget_s": "90.5", "cost_budget_usd": "", "spend_cap_usd": ""}
    )
    assert (settings.concurrency, settings.time_budget_s) == (3, 90.5)
    assert settings.cost_budget_usd is settings.spend_cap_usd is None


def test_type_names_are_lower_case_and_text_stripped():
    kind = {"name": " Deep-Dive ", "instruction": " Go deep. \n", "weight": "2.5", "reports": "2"}
    settings = Settings.from_dict(
        {"goal": "  Goal \n", "agent_types": [kind], "fallback_type": "DEEP-dive"}
    )
    assert settings.goal == "Goal"
    assert settings.agent_types == (AgentType("deep-dive", "Go deep.", 2.5, 2, 0),)
    assert settings.fallback_type == "deep-dive"
    assert settings.agent_type("deep-dive") is settings.agent_types[0]
    assert settings.agent_type("compound") is None
    assert Settings.from_dict(settings.to_dict()) == settings


def test_all_problems_are_reported_at_once():
    found = problems(
        concurrency="many",
        cost_budget_usd=0,
        spend_cap_usd=-1,
        agent_types=[{"name": "solo", "instruction": " ", "weight": 0}],
        models=[{"harness": "fake", "model": "mocked", "weight": 0}],
        checker_model={"harness": "", "model": "mocked"},
        checker_prompt=" ",
    )
    assert found == [
        "Concurrent agents must be a whole number, not 'many'.",
        "Duplicate checker prompt must not be empty.",
        "Agent type 1: the instruction is empty; describe the agents' task.",
        "Give at least one agent type a weight greater than 0.",
        "Fallback type: `compound` is not in the list of types; choose one of them.",
        "At least one model needs a weight greater than 0.",
        "Duplicate checker model needs both a harness and a model name.",
        "Cost budget per agent (USD) must be greater than 0, or left empty.",
        "Swarm spend cap (USD) must be greater than 0, or left empty.",
    ]


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"running": "yes"}, "Running must be true or false, not 'yes'."),
        ({"concurrency": 2.5}, "Concurrent agents must be a whole number, not 2.5."),
        ({"models": "fake"}, "Models must be a list of harness, model and weight."),
        ({"models": []}, "At least one model needs a weight greater than 0."),
        (
            {"overview_model": {"harness": "claude", "model": " "}},
            "Overview model needs both a harness and a model name.",
        ),
        ({"overview_prompt": ""}, "Overview prompt must not be empty."),
        (
            {"delegation_prompt": " "},
            "Delegation prompt must not be empty when delegation is encouraged.",
        ),
        (
            {
                "models": [
                    {"harness": "fake", "model": "mocked"},
                    {"harness": "fake", "model": "mocked"},
                ]
            },
            "fake mocked is listed more than once; keep one entry.",
        ),
    ],
)
def test_invalid_values(values, message):
    assert message in problems(**values)


def with_type(**changes):
    """The default types with the second one changed."""
    types = [dataclasses.asdict(kind) for kind in DEFAULT_AGENT_TYPES]
    types[1] |= changes
    return {"agent_types": types, "fallback_type": "independent"}


@pytest.mark.parametrize(
    ("values", "message"),
    [
        (with_type(name=""), "Agent type 2: enter a name."),
        (with_type(name="deep dive"), "Agent type 2: `deep dive` cannot be a name."),
        (with_type(name="a/b"), "Agent type 2: `a/b` cannot be a name."),
        (with_type(name="2nd"), "Agent type 2: `2nd` cannot be a name."),
        (with_type(name="a" * 31), "cannot be a name."),
        (with_type(name="seed"), "Agent type 2: `seed` is the type of the seed reports"),
        (with_type(name="Overview"), "Agent type 2: `overview` is the type of the overview"),
        (with_type(name="independent"), "`independent` is also the name of agent type 1"),
        (with_type(weight=-1), "Agent type 2: the weight must be 0 or greater."),
        (with_type(weight="x"), "Agent type 2: the weight must be a number, not 'x'."),
        (with_type(reports=-1), "Agent type 2: the number of prior reports must be 0 or"),
        (with_type(min_reports=1.5), "Agent type 2: the minimum of reports must be a whole"),
        (with_type(min_reports=-2), "Agent type 2: the minimum of reports must be 0 or"),
        ({"agent_types": []}, "Keep at least one agent type."),
        ({"agent_types": "compound"}, "Agent types must be a list of types."),
        ({"fallback_type": "deleted"}, "Fallback type: `deleted` is not in the list of types"),
    ],
)
def test_invalid_agent_types(values, message):
    assert any(message in problem for problem in problems(**values))


def test_network_allowlist_is_normalised_and_checked():
    settings = Settings.from_dict({"network_allowlist": [" PyPI.org ", "*.hf.co", "pypi.org"]})
    assert settings.network_allowlist == ("pypi.org", "hf.co")
    assert Settings.from_dict(settings.to_dict()) == settings
    assert Settings(network_allowlist=()).network_allowlist == ()

    [problem] = problems(network_allowlist=["https://pypi.org/simple"])
    assert "`https://pypi.org/simple` is not a host name" in problem
    assert problems(network_allowlist="pypi.org") == [
        "Network allowlist must be a list of host names."
    ]


@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_current_models_are_priced_and_named_for_their_harness(harness):
    for model in CURRENT_MODELS[harness]:
        assert model in PRICES
        assert harness_of(model) == harness
