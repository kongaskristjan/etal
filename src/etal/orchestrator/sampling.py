"""The random choices made when an agent is spawned: its type, its model, the assignments it
receives and its report subset.

All functions are pure given the random generator.
"""

import random
from collections.abc import Mapping, Sequence

from etal.settings import ModelChoice
from etal.storage import AgentType, Assignment, DeliveryReason, Report

PRIOR_TYPES = frozenset({AgentType.COMPOUND, AgentType.CRITICIZE})
"""The types that are given a subset of the prior reports."""


def choose_type(
    probabilities: Mapping[AgentType, float],
    report_count: int,
    min_reports_for_prior_types: int,
    rng: random.Random,
) -> AgentType:
    """Draw a regular agent type; the types that need prior reports are left out until
    `report_count` research reports exist.

    The probability of the left-out types is spread over the others in proportion; if the
    others have no probability at all, they are drawn uniformly.
    """
    eligible = [
        kind
        for kind in probabilities
        if kind not in PRIOR_TYPES or report_count >= min_reports_for_prior_types
    ]
    weights = [probabilities[kind] for kind in eligible]
    return rng.choices(eligible, weights if any(weights) else None)[0]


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
    agent_type: AgentType,
    reports: Sequence[Report],
    *,
    selected: Sequence[str] = (),
    subset_size: int,
    new_report_boost: float,
    new_report_count: int,
    rng: random.Random,
) -> list[tuple[str, DeliveryReason]]:
    """The reports a new researcher is given, each with its delivery reason.

    `reports` are the research reports (no overviews), oldest first. Every agent gets the
    seeds that are given to all, then the reports the human `selected` in an assignment. A
    Compound or Criticize agent is then filled up with `subset_size` reports, less the
    selected ones, by weighted sampling without replacement, where a report's weight is its
    human boost, times `new_report_boost` if it is among the `new_report_count` newest.
    Reports of weight 0 are never drawn, so the fill can come out smaller.
    """
    seeds = [report.id for report in reports if report.give_to_all]
    known = {report.id for report in reports} - set(seeds)
    chosen = [report_id for report_id in dict.fromkeys(selected) if report_id in known]
    subset = [(report_id, DeliveryReason.SEED) for report_id in seeds]
    subset += [(report_id, DeliveryReason.ASSIGNMENT) for report_id in chosen]
    if agent_type not in PRIOR_TYPES:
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
    fill = sorted(keys, key=keys.__getitem__, reverse=True)[: max(0, subset_size - len(chosen))]
    return subset + [(report_id, DeliveryReason.INITIAL) for report_id in fill]
