"""Tests for the swarm settings model and its revisions in storage."""

import dataclasses

import pytest

from etal.harness.models import CURRENT_MODELS, harness_of
from etal.harness.pricing import PRICES
from etal.settings import (
    DEFAULT_OBJECTIVES,
    ModelChoice,
    ModelRef,
    Settings,
    SettingsError,
    current_settings,
    save_settings,
    settings_at,
)
from etal.storage import AgentType, Storage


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
    assert settings.type_probabilities == {
        AgentType.INDEPENDENT: 0.3,
        AgentType.COMPOUND: 0.4,
        AgentType.CRITICIZE: 0.3,
    }
    assert settings.models == (ModelChoice("fake", "mocked", 1.0),)
    assert settings.checker_model == ModelRef("fake", "checker")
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


def test_missing_and_unknown_keys():
    settings = Settings.from_dict(
        {
            "concurrency": 5,
            "type_objectives": {"compound": "Combine.", "overview": "ignored"},
            "models": [{"harness": "claude", "model": "opus"}],
            "added_later": True,
        }
    )
    assert settings == dataclasses.replace(
        Settings(),
        concurrency=5,
        type_objectives=DEFAULT_OBJECTIVES | {AgentType.COMPOUND: "Combine."},
        models=(ModelChoice("claude", "opus", 1.0),),
    )


def test_numbers_may_come_as_text():
    settings = Settings.from_dict(
        {"concurrency": "3", "time_budget_s": "90.5", "cost_budget_usd": "", "spend_cap_usd": ""}
    )
    assert (settings.concurrency, settings.time_budget_s) == (3, 90.5)
    assert settings.cost_budget_usd is settings.spend_cap_usd is None


def test_probabilities_are_normalised_and_text_stripped():
    settings = Settings.from_dict(
        {
            "goal": "  Goal \n",
            "type_probabilities": {"independent": 1, "compound": 1, "criticize": 2},
        }
    )
    assert settings.goal == "Goal"
    assert settings.type_probabilities == {
        AgentType.INDEPENDENT: 0.25,
        AgentType.COMPOUND: 0.25,
        AgentType.CRITICIZE: 0.5,
    }


def test_all_problems_are_reported_at_once():
    found = problems(
        concurrency="many",
        subset_size=0,
        cost_budget_usd=0,
        spend_cap_usd=-1,
        type_probabilities={"independent": 0, "compound": 0, "criticize": 0},
        type_objectives={"criticize": " "},
        models=[{"harness": "fake", "model": "mocked", "weight": 0}],
        checker_model={"harness": "", "model": "mocked"},
        checker_prompt=" ",
    )
    assert found == [
        "Concurrent agents must be a whole number, not 'many'.",
        "Duplicate checker prompt must not be empty.",
        "The objective of criticize agents is empty; describe their task.",
        "At least one type probability must be greater than 0.",
        "At least one model needs a weight greater than 0.",
        "Duplicate checker model needs both a harness and a model name.",
        "Prior reports per agent must be at least 1.",
        "Cost budget per agent (USD) must be greater than 0, or left empty.",
        "Swarm spend cap (USD) must be greater than 0, or left empty.",
    ]


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"running": "yes"}, "Running must be true or false, not 'yes'."),
        ({"concurrency": 2.5}, "Concurrent agents must be a whole number, not 2.5."),
        ({"type_probabilities": {"compound": -1}}, "Type probabilities must be 0 or greater."),
        ({"models": "fake"}, "Models must be a list of harness, model and weight."),
        ({"models": []}, "At least one model needs a weight greater than 0."),
        (
            {"overview_model": {"harness": "claude", "model": " "}},
            "Overview model needs both a harness and a model name.",
        ),
        ({"overview_prompt": ""}, "Overview prompt must not be empty."),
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
