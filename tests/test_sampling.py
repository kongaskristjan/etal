"""Tests for the random choices at spawn: agent type, model, assignments and report subset."""

import dataclasses
import random
from collections import Counter

from etal.orchestrator.sampling import choose_model, choose_type, roll_assignments, sample_reports
from etal.settings import DEFAULT_PROBABILITIES, ModelChoice
from etal.storage import REGULAR_TYPES, Assignment, DeliveryReason, Report, ReportType

INDEPENDENT, COMPOUND, CRITICIZE = REGULAR_TYPES


def make_reports(*boosts, kind=ReportType.INDEPENDENT, give_to_all=False):
    return [
        Report(f"{kind}-{n:06x}", None, kind, "Title", "Abstract", f"t{n}", boost, give_to_all)
        for n, boost in enumerate(boosts)
    ]


def sample(agent_type, reports, rng=None, **overrides):
    options = {"subset_size": 2, "new_report_boost": 1.0, "new_report_count": 0} | overrides
    return sample_reports(agent_type, reports, rng=rng or random.Random(0), **options)


def test_prior_types_are_only_drawn_once_enough_reports_exist():
    rng = random.Random(0)
    early = Counter(choose_type(DEFAULT_PROBABILITIES, 2, 3, rng) for _ in range(50))
    assert early == {INDEPENDENT: 50}
    only_prior = {INDEPENDENT: 0.0, COMPOUND: 0.5, CRITICIZE: 0.5}
    assert choose_type(only_prior, 0, 3, rng) == INDEPENDENT

    late = Counter(choose_type(DEFAULT_PROBABILITIES, 3, 3, rng) for _ in range(2000))
    assert [round(late[kind] / 2000, 1) for kind in REGULAR_TYPES] == [0.3, 0.4, 0.3]
    assert set(choose_type(only_prior, 3, 3, rng) for _ in range(50)) == {COMPOUND, CRITICIZE}


class Scripted:
    """A random source that returns the given numbers in turn, also to pick by `choice`."""

    def __init__(self, *numbers):
        self.numbers = list(numbers)

    def random(self):
        return self.numbers.pop(0)

    def choice(self, items):
        return items[int(self.random() * len(items))]


def test_assignments_hit_with_their_probability_if_their_type_matches():
    half, sure, never, gone = (
        Assignment(n, "do it", p, None, kind, (), "t", None, 0)
        for n, (p, kind) in enumerate([(0.5, None), (1.0, "compound"), (0.0, None), (1.0, "gone")])
    )
    every = [half, sure, never, gone]

    assert roll_assignments(every, COMPOUND, True, Scripted(0.49, 0.99, 0.0)) == [half, sure]
    assert roll_assignments(every, COMPOUND, False, Scripted(0.49, 0.99, 0.0, 0.5)) == [sure]
    assert roll_assignments(every, COMPOUND, False, Scripted(0.5, 0.0, 0.0)) == [sure]
    rng = Scripted(0.5, 0.0)
    assert roll_assignments(every, INDEPENDENT, True, rng) == [] and not rng.numbers


def test_models_are_drawn_by_weight():
    models = (
        ModelChoice("fake", "a", 4.0),
        ModelChoice("fake", "b", 1.0),
        ModelChoice("x", "c", 0),
    )
    rng = random.Random(0)
    drawn = Counter(choose_model(models, rng).model for _ in range(2000))
    assert round(drawn["a"] / 2000, 1) == 0.8 and drawn["c"] == 0


def test_subset_is_sampled_without_replacement_by_boost():
    reports = make_reports(1.0, 4.0, 0.0)
    rng = random.Random(0)
    first = Counter(sample(COMPOUND, reports, rng, subset_size=1)[0] for _ in range(2000))
    assert set(first) == {(reports[0].id, DeliveryReason.INITIAL), (reports[1].id, "initial")}
    assert round(first[(reports[1].id, "initial")] / 2000, 1) == 0.8

    both = sample(CRITICIZE, reports, subset_size=5)
    assert sorted(report_id for report_id, _ in both) == [reports[0].id, reports[1].id]
    assert sample(INDEPENDENT, reports) == []
    assert sample(COMPOUND, make_reports(0.0, 0.0), new_report_boost=5.0, new_report_count=1) == []
    extremes = make_reports(1e-300, 1e300)
    assert len(sample(COMPOUND, extremes, new_report_boost=1e300, new_report_count=1)) == 2


def test_newest_reports_are_boosted():
    reports = make_reports(*[1.0] * 20)
    rng = random.Random(0)
    options = {"subset_size": 2, "new_report_boost": 1e9, "new_report_count": 2}
    for _ in range(20):
        subset = sample(COMPOUND, reports, rng, **options)
        assert {report_id for report_id, _ in subset} == {reports[-1].id, reports[-2].id}


def test_reports_selected_in_an_assignment_come_first():
    reports = make_reports(1.0, 1.0, 1.0, 0.0)
    picked = [reports[3].id, reports[0].id, "compound-gone00", reports[3].id]
    subset = sample(COMPOUND, reports, selected=picked, subset_size=3)
    assert subset[:2] == [(reports[3].id, "assignment"), (reports[0].id, "assignment")]
    assert subset[2][1] == "initial" and subset[2][0] in {reports[1].id, reports[2].id}

    assert sample(COMPOUND, reports, selected=picked, subset_size=1) == subset[:2]
    assert sample(INDEPENDENT, reports, selected=picked) == subset[:2]


def test_seeds_given_to_all_come_first_and_other_seeds_are_sampled():
    [seed] = make_reports(1.0, kind=ReportType.SEED, give_to_all=True)
    reports = [seed, *make_reports(1.0, 1.0)]
    assert sample(INDEPENDENT, reports) == [(seed.id, DeliveryReason.SEED)]
    picked = [reports[1].id, seed.id]
    assert sample(COMPOUND, reports, selected=picked, subset_size=2) == [
        (seed.id, "seed"),
        (reports[1].id, "assignment"),
        (reports[2].id, "initial"),
    ]

    ordinary = dataclasses.replace(seed, give_to_all=False)
    assert sample(INDEPENDENT, [ordinary]) == []
    assert sample(COMPOUND, [ordinary]) == [(ordinary.id, "initial")]
