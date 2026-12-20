"""The random choices made when an agent is spawned: its type, its model, the assignments it
receives and its report subset.

All functions are pure given the random generator.
"""

import random
from collections.abc import Sequence

from etal.settings import AgentType, ModelChoice
from etal.storage import Assignment, DeliveryReason, Report


def choose_type(
    types: Sequence[AgentType], report_count: int, rng: random.Random
) -> AgentType | None:
    """Draw an agent type by weight among those whose `min_reports` the `report_count`
    research reports reach; None if there is no such type with a weight above 0."""
    eligible = [kind for kind in types if kind.weight > 0 and report_count >= kind.min_reports]
    if not eligible:
        return None
    return rng.choices(eligible, [kind.weight for kind in eligible])[0]


def choose_model(models: Sequence[ModelChoice], rng: random.Random) -> ModelChoice:
    """Draw a model by weight."""
    return rng.choices(models, [model.weight for model in models])[0]


def roll_assignments(
    assignments: Sequence[Assignment], agent_type: str, several: bool, rng: random.Random
) -> list[Assignment]:
    """The assignments a new agent of `agent_type` receives: each one whose type filter matches
    hits with its probability. Unless `several`, one of the hits is chosen at random."""
    hits = [
        assignment
        for assignment in assignments
        if assignment.agent_type in (None, agent_type) and rng.random() < assignment.probability
    ]
    return hits if several or len(hits) < 2 else [rng.choice(hits)]


def sample_reports(
    reports: Sequence[Report],
    *,
    count: int,
    selected: Sequence[str] = (),
    new_report_boost: float,
    new_report_count: int,
    rng: random.Random,
) -> list[tuple[str, DeliveryReason]]:
    """The reports a new researcher is given, each with its delivery reason.

    `reports` are the research reports (no overviews), oldest first. Every agent gets the
    seeds that are given to all, then the reports the human `selected` in an assignment. It is
    then filled up with `count` reports (its type's number), less the selected ones, by
    weighted sampling without replacement, where a report's weight is its human boost, times
    `new_report_boost` if it is among the `new_report_count` newest. Reports of weight 0 are
    never drawn, so the fill can come out smaller.
    """
    seeds = [report.id for report in reports if report.give_to_all]
    known = {report.id for report in reports} - set(seeds)
    chosen = [report_id for report_id in dict.fromkeys(selected) if report_id in known]
    subset = [(report_id, DeliveryReason.SEED) for report_id in seeds]
    subset += [(report_id, DeliveryReason.ASSIGNMENT) for report_id in chosen]
    if count <= len(chosen):
        return subset
    newest = {report.id for report in reports[len(reports) - new_report_count :]}
    # Efraimidis-Spirakis: the k largest of u^(1/weight) are a weighted sample of k.
    keys = {
        report.id: rng.random() ** (1 / weight)
        for report in reports
        if report.id in known
        and report.id not in chosen
        and (weight := report.boost * (new_report_boost if report.id in newest else 1.0)) > 0
    }
    fill = sorted(keys, key=keys.__getitem__, reverse=True)[: count - len(chosen)]
    return subset + [(report_id, DeliveryReason.INITIAL) for report_id in fill]
