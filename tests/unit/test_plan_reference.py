"""Les cas de référence : la recherche mesurée aux oracles exacts."""

import hashlib
import math

import pytest
from _plan_exact_grid import exact_grid
from _plan_exact_orders import exact_orders
from _plan_recipes import HANDS, rice, slaw, step
from _plan_reference import KITCHEN, ReferenceCase, fabricated_cases, onion_salads, reference_cases

from popote_api.domain.plan.fingerprint import fingerprint
from popote_api.domain.plan.model import Instance
from popote_api.domain.plan.scaling import Recipe, retain
from popote_api.domain.plan.search import score, search

CASES = reference_cases()


def searched_leave(instance: Instance) -> int:
    result = search(instance, seed=1)
    assert result.plan is not None
    return score(result.plan).leave


@pytest.mark.parametrize("case", [case for case in CASES if case.on_the_grid], ids=lambda case: case.name)
def test_the_search_finds_the_shortest_plan_of_a_small_menu(case: ReferenceCase) -> None:
    assert searched_leave(case.instance) == exact_grid(case.instance)


@pytest.mark.parametrize("case", [case for case in CASES if not case.on_the_grid], ids=lambda case: case.name)
def test_the_search_ends_within_five_percent_of_the_best_generated_plan(case: ReferenceCase) -> None:
    exact = exact_orders(case.instance)
    assert exact is not None
    assert searched_leave(case.instance) <= math.ceil(1.05 * exact)


def test_the_fabricated_cases_stay_the_same() -> None:
    """Un changement de la fabrique change les cas : ils se revoient avant que cette empreinte ne change."""
    fingerprints = "".join(fingerprint(case.instance) for case in fabricated_cases())
    assert (
        hashlib.sha256(fingerprints.encode()).hexdigest()
        == "b7ad25076fbe3a98fb85995061976c01a35fb27ac0542421c9d261418e6ea225"
    )


@pytest.mark.parametrize(("cooks", "leave"), [((0,), 7), ((0, 1), 4)])
def test_the_grid_oracle_shares_the_gestures_between_the_cooks(cooks: tuple[int, ...], leave: int) -> None:
    menu = [(Recipe("a", 2, (step(1, HANDS, 4),)), 2), (Recipe("b", 2, (step(1, HANDS, 3),)), 2)]
    assert exact_grid(retain(menu, cooks=cooks, appliances=KITCHEN)) == leave


def test_the_grid_oracle_finds_the_nested_plan_the_generator_misses() -> None:
    nested = retain([(slaw(), 2), (rice(), 2)], cooks=(0,), appliances=KITCHEN)
    assert exact_grid(nested) == 13
    assert exact_orders(nested) == 15


def test_both_oracles_try_the_merges() -> None:
    assert exact_grid(onion_salads()) == 10
    assert exact_orders(onion_salads()) == 10


def test_the_grid_oracle_finds_no_plan_past_its_horizon() -> None:
    menu = [(Recipe(f"long{index}", 2, (step(1, HANDS, 5), step(2, HANDS, 5))), 2) for index in range(3)]
    instance = retain(menu, cooks=(0,), appliances=KITCHEN)
    assert exact_grid(instance) is None
    assert exact_orders(instance) == 30
