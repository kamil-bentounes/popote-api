"""La recherche du plan : candidats obligatoires, essais semés, escalade, stabilité (spec Cuisiner § 10.3)."""

import os
import subprocess
import sys
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from _plan_recipes import ALONE, HANDS, curry, gratin, lasagna, menus, step
from hypothesis import given, settings
from hypothesis import strategies as st

from popote_api.domain.plan import exact
from popote_api.domain.plan import search as search_module
from popote_api.domain.plan.generator import Budget, generate
from popote_api.domain.plan.model import Instance, Pin, Placement, Plan
from popote_api.domain.plan.scaling import PlanRefusal, Recipe, check_size, retain
from popote_api.domain.plan.search import InvalidPlan, Score, score, search
from popote_api.domain.plan.validation import validate

KITCHEN = {"four": 2, "plaques": 4}


def example(cooks: tuple[int, ...] = (0, 1)) -> Instance:
    return retain([(lasagna(), 4), (curry(), 4), (gratin(), 2)], cooks=cooks, appliances=KITCHEN)


def gestures(*minutes: int, cooks: tuple[int, ...] = (0, 1)) -> Instance:
    """Une recette d'un seul geste par durée : `g0`, `g1`…"""
    menu = [
        (Recipe(f"g{index}", 2, (step(1, HANDS, duration),)), 2) for index, duration in enumerate(minutes)
    ]
    return retain(menu, cooks=cooks, appliances=KITCHEN)


def sliced_twice() -> Instance:
    """Deux recettes qui émincent chacune un oignon : la fusion fait gagner du temps à qui cuisine seul."""
    soup = Recipe("soup", 2, (step(1, HANDS, 8, food="onion", gesture="slice", cut="thin"),))
    tart = Recipe(
        "tart", 2, (step(1, HANDS, 8, food="onion", gesture="slice", cut="thin"), step(2, HANDS, 4))
    )
    return retain([(soup, 2), (tart, 2)], cooks=(0,), appliances=KITCHEN)


def handed_over(plan: Plan) -> list[Plan]:
    """Chaque plan qui ne diffère du plan que par le cuisinier d'une étape, donnée à un autre, libre alors."""
    plans = []
    for index, placement in enumerate(plan.placements):
        for cook in plan.instance.cooks:
            if placement.cook in (None, cook) or any(
                other.cook == cook and other.start < placement.end and placement.start < other.end
                for other in plan.placements
            ):
                continue
            placements = list(plan.placements)
            placements[index] = replace(placement, cook=cook)
            plans.append(replace(plan, placements=tuple(placements)))
    return plans


def instants(plan: Plan) -> set[tuple[str, int, int]]:
    return {(placement.step, placement.start, placement.end) for placement in plan.placements}


@dataclass(frozen=True, slots=True)
class Call:
    priority: list[str]
    plan: Plan | None
    leave_limit: int | None
    budget: Budget | None


def recording(monkeypatch: pytest.MonkeyPatch, cost: int | None = None) -> list[Call]:
    """Le générateur, dont chaque appel est noté ; `cost` : les unités que chaque appel dépense à la place
    des siennes."""
    calls: list[Call] = []

    def recorded(
        instance: Instance,
        priority: list[str],
        *,
        restricted_to: frozenset[int] | None = None,
        leave_limit: int | None = None,
        budget: Budget | None = None,
    ) -> Plan | None:
        spent_by_the_generator = budget if cost is None else None
        plan = generate(
            instance,
            priority,
            restricted_to=restricted_to,
            leave_limit=leave_limit,
            budget=spent_by_the_generator,
        )
        if cost is not None and budget is not None:
            budget.left -= cost
        calls.append(Call(list(priority), plan, leave_limit, budget))
        return plan

    monkeypatch.setattr(search_module, "generate", recorded)
    return calls


def test_criterion_13_the_example_gets_a_valid_plan_shorter_than_one_cook_alone() -> None:
    result = search(example(), seed=7)
    assert result.plan is not None and result.sequential is not None
    assert validate(result.plan) == [] and validate(result.sequential) == []
    assert {placement.cook for placement in result.sequential.placements} == {0, None}
    assert score(result.plan).leave < score(result.sequential).leave


def test_one_cook_alone_wins_when_sharing_the_work_ends_later(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(exact, "UNITS", 0)  # la recherche exacte trouverait ce plan sur un si petit menu
    watched = Recipe(
        "watched",
        2,
        (
            step(1, HANDS, 7),
            step(2, ALONE, 4, appliance="plaques", chained=True, depends_on=(1,)),
            step(3, ALONE, 8, appliance="four", temperature=220, chained=True, depends_on=(2,)),
        ),
    )
    baked = Recipe("baked", 2, (step(1, ALONE, 3, appliance="four", temperature=220),))
    instance = retain([(watched, 2), (baked, 2)], cooks=(0, 1), appliances={"four": 1, "plaques": 1})
    shared = generate(instance, [s.id for s in instance.steps])
    assert shared is not None

    result = search(instance, seed=1, units=0)

    assert result.evaluations == 2
    assert result.plan is not None and result.sequential is not None
    assert instants(result.plan) == instants(result.sequential)
    assert score(result.plan).leave < score(shared).leave


def test_the_one_cook_plan_goes_to_the_first_cook_present() -> None:
    result = search(gestures(3, 4, cooks=(2, 3)), seed=1, units=0)
    assert result.sequential is not None
    assert {placement.cook for placement in result.sequential.placements} == {2}


def test_no_plan_and_no_one_cook_plan_without_the_appliance_a_step_needs() -> None:
    result = search(retain([(curry(), 4)], cooks=(0,), appliances={}), seed=1)
    assert (result.plan, result.sequential) == (None, None)


def test_an_empty_menu_gives_an_empty_plan() -> None:
    result = search(retain([], cooks=(0,), appliances=KITCHEN), seed=1)
    assert result.plan is not None and result.plan.placements == ()


def test_the_same_inputs_and_seed_give_the_same_plan() -> None:
    first, second = search(example(), seed=11), search(example(), seed=11)
    assert first == second


def test_the_plan_does_not_depend_on_the_hash_seed_of_the_process() -> None:
    code = """
import sys
sys.path.insert(0, sys.argv[1])
from _plan_recipes import curry, gratin, lasagna
from popote_api.domain.plan.scaling import retain
from popote_api.domain.plan.search import search
menu = [(lasagna(), 4), (curry(), 4), (gratin(), 2)]
print(search(retain(menu, cooks=(0, 1), appliances={"four": 2, "plaques": 4}), seed=11).plan)
"""
    outputs = {
        subprocess.run(  # noqa: S603  # arguments écrits ici
            [sys.executable, "-c", code, str(Path(__file__).parent)],
            env={**os.environ, "PYTHONHASHSEED": hash_seed},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for hash_seed in ("1", "2")
    }
    assert len(outputs) == 1


def test_the_budget_grows_with_the_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(search_module, "UNITS_PER_STEP", 10)
    for minutes in ((3, 4), (3, 4, 5)):
        calls = recording(monkeypatch, cost=1)
        search(gestures(*minutes), seed=1)
        assert len(calls) == 2 + 10 * len(minutes)


def test_the_trials_stop_once_the_budget_is_spent(monkeypatch: pytest.MonkeyPatch) -> None:
    recording(monkeypatch, cost=7)
    assert search(example(), seed=1, units=100).evaluations == 2 + 15


def test_the_trials_stop_at_six_hundred(monkeypatch: pytest.MonkeyPatch) -> None:
    recording(monkeypatch, cost=0)
    assert search(example(), seed=1, units=1).evaluations == 2 + 600


def test_the_mandatory_candidates_spend_nothing_and_are_never_pruned(monkeypatch: pytest.MonkeyPatch) -> None:
    previous = search(example(), seed=1).plan
    calls = recording(monkeypatch)
    assert search(example(), seed=1, previous=previous, units=0).evaluations == 3
    assert [(call.leave_limit, call.budget) for call in calls] == [(None, None)] * 3


def test_each_trial_is_pruned_at_the_best_leave_and_charged(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = recording(monkeypatch)
    search(example(), seed=2, units=3000)
    best: Plan | None = None
    for index, call in enumerate(calls):
        if index >= 2:
            assert best is not None
            assert call.leave_limit == score(best).leave and call.budget is not None
        if call.plan is not None and (best is None or score(call.plan) < score(best)):
            best = call.plan
    assert any(call.plan is None for call in calls[2:])


def test_with_a_previous_plan_each_trial_also_pays_for_its_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    instance = gestures(3, 4, 5)
    plan = search(instance, seed=1, units=0).plan
    assert plan is not None and len(plan.placements) == 3
    monkeypatch.setattr(search_module, "generate", lambda *args, **kwargs: plan)
    assert search(instance, seed=1, previous=plan, units=30).evaluations == 3 + 10
    assert search(instance, seed=1, units=30).evaluations == 2 + 600


def test_the_previous_plan_is_one_more_candidate() -> None:
    previous = search(example(), seed=1).plan
    assert search(example(), seed=1, previous=previous, units=0).evaluations == 3


def test_the_search_merges_the_same_gesture_of_two_recipes_when_it_ends_sooner() -> None:
    result = search(sliced_twice(), seed=5)
    assert result.plan is not None and result.sequential is not None
    assert any(len(step.recipes) == 2 for step in result.plan.instance.steps)
    assert score(result.plan).leave < score(result.sequential).leave


def test_the_previous_plan_keeps_its_merges() -> None:
    previous = search(sliced_twice(), seed=5).plan
    assert previous is not None
    result = search(sliced_twice(), seed=5, previous=previous, units=0)
    assert result.plan == previous


def test_at_equal_end_the_plan_keeps_the_cards_of_the_previous_one() -> None:
    instance = gestures(5, 5)
    previous = Plan(instance, (Placement("g0:1", 1, 0, 5), Placement("g1:1", 0, 0, 5)))
    fresh = search(instance, seed=3).plan
    assert fresh is not None and set(fresh.placements) != set(previous.placements)

    kept = search(instance, seed=3, previous=previous).plan

    assert kept is not None and set(kept.placements) == set(previous.placements)


def test_a_step_lengthened_at_the_end_moves_no_other_card() -> None:
    previous = search(example(), seed=18).plan
    assert previous is not None
    longer = lasagna()
    longer = Recipe(longer.id, longer.servings, (*longer.steps[:-1], step(6, ALONE, 15)))
    instance = retain([(longer, 4), (curry(), 4), (gratin(), 2)], cooks=(0, 1), appliances=KITCHEN)
    fresh = search(instance, seed=18).plan
    assert fresh is not None and len(set(fresh.placements) - set(previous.placements)) > 1

    plan = search(instance, seed=18, previous=previous).plan

    assert plan is not None
    assert {placement.step for placement in set(plan.placements) - set(previous.placements)} == {"lasagna:6"}


def test_a_shorter_plan_wins_over_keeping_the_cards() -> None:
    instance = gestures(5, 5)
    previous = Plan(instance, (Placement("g0:1", 0, 0, 5), Placement("g1:1", 0, 5, 10)))
    plan = search(instance, seed=3, previous=previous).plan
    assert plan is not None
    assert score(plan, previous).leave == 5
    assert score(plan, previous).changed > 0


def test_no_step_handed_over_to_the_other_cook_gives_a_better_plan() -> None:
    """La recherche faisait sortir le gratin par un cuisinier resté vingt-cinq minutes sans rien faire, quand
    l'autre était libre au même instant (spec § 10.3, critères 3 et 4)."""
    instance = retain([(gratin(), 6), (curry(), 6)], cooks=(0, 1), appliances={"four": 2, "plaques": 2})

    result = search(instance, seed=1)

    assert result.plan is not None and validate(result.plan) == []
    best = score(result.plan)
    assert [plan for plan in handed_over(result.plan) if score(plan) < best] == []


def test_the_score_of_a_plan() -> None:
    menu = [
        (Recipe(f"g{index}", 2, (step(1, HANDS, minutes),)), 2) for index, minutes in enumerate((2, 3, 4, 1))
    ]
    instance = retain(
        [*menu, (Recipe("rest", 2, (step(1, ALONE, 20),)), 2)], cooks=(0, 1, 2), appliances=KITCHEN
    )
    plan = Plan(
        instance,
        (
            Placement("g0:1", 0, 0, 2),
            Placement("g1:1", 0, 5, 8),
            Placement("g2:1", 1, 1, 5),
            Placement("g3:1", 1, 5, 6),
            Placement("rest:1", None, 0, 20),
        ),
    )
    previous = Plan(
        instance,
        (
            Placement("g2:1", 0, 0, 4),
            Placement("g0:1", 0, 4, 6),
            Placement("g1:1", 0, 6, 9),
            Placement("g3:1", 0, 9, 10),
            Placement("gone:1", 1, 0, 3),
        ),
    )
    # 0 : 2 + 3 minutes de 0 à 8, un trou de 3 ; 1 : 4 + 1 de 1 à 6, sans trou ; 2 : rien.
    # Changés : g2 et g3 de cuisinier, et une paire d'étapes dans l'autre ordre, g0 et g2.
    assert score(plan, previous) == Score(leave=8, finish=20, changed=3, idle=3, imbalance=5)
    assert score(plan).changed == 0


@pytest.mark.parametrize(("max_trials", "units", "cost"), [(30, 10**6, None), (600, 300, 10)])
def test_the_local_search_follows_the_random_trials_and_starts_from_the_best_plan(
    monkeypatch: pytest.MonkeyPatch, max_trials: int, units: int, cost: int | None
) -> None:
    """Les essais au hasard prennent leur part des essais permis ou des unités, la limite atteinte d'abord :
    ici 30 essais, dont 18 au hasard."""
    monkeypatch.setattr(search_module, "MAX_TRIALS", max_trials)
    calls = recording(monkeypatch, cost)
    search(example(), seed=2, units=units)

    assert len(calls) == 2 + 30
    best: Plan | None = None
    for index, call in enumerate(calls):
        if index >= 2 + 18:
            assert best is not None
            order = [placement.step for placement in best.placements]
            differences = [
                position for position, (a, b) in enumerate(zip(order, call.priority, strict=True)) if a != b
            ]
            assert len(differences) == 2 and differences[1] == differences[0] + 1
        if call.plan is not None and (best is None or score(call.plan) < score(best)):
            best = call.plan


def test_every_plan_is_judged_only_when_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Un essai faux mais plus long ne gagne jamais : seul le drapeau des tests le fait juger."""
    instance = gestures(5, 5, cooks=(0, 1))
    clash = Plan(instance, (Placement("g0:1", 0, 10, 15), Placement("g1:1", 0, 10, 15)))

    def clashing_trials(
        instance: Instance,
        priority: list[str],
        *,
        restricted_to: frozenset[int] | None = None,
        leave_limit: int | None = None,
        budget: Budget | None = None,
    ) -> Plan | None:
        return clash if budget is not None else generate(instance, priority, restricted_to=restricted_to)

    monkeypatch.setattr(search_module, "generate", clashing_trials)
    assert search(instance, seed=1, units=1).plan != clash
    with pytest.raises(InvalidPlan):
        search(instance, seed=1, units=1, check_every_plan=True)


def test_a_plan_the_checker_refuses_is_an_error_not_a_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    instance = gestures(5, 5, cooks=(0,))
    clash = Plan(instance, (Placement("g0:1", 0, 0, 5), Placement("g1:1", 0, 0, 5)))
    monkeypatch.setattr(search_module, "generate", lambda *args, **kwargs: clash)
    with pytest.raises(InvalidPlan):
        search(instance, seed=1, units=0)


@given(menus(), st.sampled_from([(0,), (0, 1), (0, 1, 2)]), st.integers(0, 2**32))
@settings(max_examples=40, deadline=None)
def test_the_plan_is_valid_and_never_longer_than_one_cook_alone(
    menu: list[tuple[Recipe, int]], cooks: tuple[int, ...], seed: int
) -> None:
    instance = retain(menu, cooks=cooks, appliances=KITCHEN)
    try:
        check_size(instance)
    except PlanRefusal:
        return
    result = search(instance, seed=seed, units=100)
    if result.plan is not None:
        assert validate(result.plan) == []
        assert all(score(plan) >= score(result.plan) for plan in handed_over(result.plan))
    if result.sequential is not None:
        assert result.plan is not None
        assert score(result.plan).leave <= score(result.sequential).leave


def test_the_search_keeps_the_pinned_steps_even_where_the_exact_search_would_run() -> None:
    """Lancer la cuisson d'abord finirait dix minutes plus tôt ; le cuisinier a déjà l'autre geste en main."""
    stew = Recipe("stew", 2, (step(1, HANDS, 2), step(2, ALONE, 30, appliance="plaques")))
    chop = Recipe("chop", 2, (step(1, HANDS, 10),))
    menu = retain([(stew, 2), (chop, 2)], cooks=(0,), appliances=KITCHEN)
    instance = replace(menu, pins=(Pin("chop:1", 0),))
    assert len(instance.steps) <= exact.MAX_EXACT_STEPS

    result = search(instance, seed=1, check_every_plan=True)

    assert result.plan is not None
    placements = {p.step: (p.cook, p.start) for p in result.plan.placements}
    assert (placements["chop:1"], placements["stew:1"]) == ((0, 0), (0, 10))
