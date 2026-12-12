"""La recherche exacte : une recherche en profondeur sur la grille des minutes, pour les petits menus."""

import pytest
from _plan_recipes import ALONE, HANDS, curry, step, two_pots

from popote_api.domain.plan import exact as exact_module
from popote_api.domain.plan.exact import NoPlanReason, exact_plan
from popote_api.domain.plan.generator import generate
from popote_api.domain.plan.model import Instance
from popote_api.domain.plan.scaling import Recipe, retain
from popote_api.domain.plan.search import score, search
from popote_api.domain.plan.validation import validate

KITCHEN = {"four": 1, "plaques": 2}


def nested() -> Instance:
    """Un seul cuisinier ; les deux gestes enchaînés de « slaw » tiennent autour de la sortie du riz si
    elle attend une minute de plus que le plus tôt : 13 minutes, quand des blocs posés au plus tôt en
    prennent 15."""
    slaw = Recipe("slaw", 2, (step(1, HANDS, 3), step(2, HANDS, 3, chained=True)))
    rice = Recipe(
        "rice",
        2,
        (step(1, HANDS, 4), step(2, HANDS, 2, chained=True), step(3, ALONE, 2, appliance="plaques")),
    )
    return retain([(slaw, 2), (rice, 2)], cooks=(0,), appliances=KITCHEN)


def drained_together() -> Instance:
    """Un seul cuisinier ne peut pas égoutter deux casseroles à la fois : aucun plan."""
    return retain([(two_pots(), 2)], cooks=(0,), appliances=KITCHEN)


def best_generated_leave(instance: Instance) -> int:
    menu_order = [step.id for step in instance.steps]
    orders = [menu_order, list(reversed(menu_order))]
    return min(score(plan).leave for order in orders if (plan := generate(instance, order)) is not None)


def test_blocks_laid_at_their_earliest_miss_the_nested_plan() -> None:
    assert best_generated_leave(nested()) == 15


def test_the_exact_search_finds_the_nested_plan() -> None:
    result = exact_plan(nested(), leave_limit=14)
    assert result.plan is not None and validate(result.plan) == []
    assert score(result.plan).leave == 13
    assert result.exhausted


def test_the_exact_search_proves_nothing_ends_sooner_than_the_best_plan() -> None:
    result = exact_plan(nested(), leave_limit=12)
    assert result.plan is None and result.exhausted


def test_the_search_ends_a_small_menu_as_soon_as_the_exact_plan() -> None:
    result = search(nested(), seed=1)
    assert result.plan is not None and score(result.plan).leave == 13
    assert result.no_plan_reason is None


def test_the_exact_search_tries_the_merges() -> None:
    soup = Recipe("soup", 2, (step(1, HANDS, 4, food="onion", gesture="slice"),))
    tart = Recipe("tart", 2, (step(1, HANDS, 4, food="onion", gesture="slice"),))
    instance = retain([(soup, 2), (tart, 2)], cooks=(0,), appliances=KITCHEN)
    result = exact_plan(instance, leave_limit=7)
    assert result.plan is not None and score(result.plan).leave == 6
    assert [step.recipes for step in result.plan.instance.steps] == [("soup", "tart")]


def test_no_plan_is_proved_impossible_when_the_exact_search_tries_everything() -> None:
    result = search(drained_together(), seed=1)
    assert result.plan is None and result.no_plan_reason is NoPlanReason.PROVED_IMPOSSIBLE


def test_no_plan_is_not_found_when_the_exact_search_runs_out_of_units(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(exact_module, "UNITS", 3)
    result = search(drained_together(), seed=1)
    assert result.plan is None and result.no_plan_reason is NoPlanReason.NOT_FOUND


@pytest.mark.parametrize(
    ("gestures", "reason"), [(3, NoPlanReason.PROVED_IMPOSSIBLE), (4, NoPlanReason.NOT_FOUND)]
)
def test_the_exact_search_proves_nothing_above_six_blocks(gestures: int, reason: NoPlanReason) -> None:
    """Le curry sans plaques n'a aucun plan ; ses trois blocs plus un bloc par geste."""
    menu = [(Recipe(f"g{index}", 2, (step(1, HANDS, 2),)), 2) for index in range(gestures)]
    instance = retain([(curry(), 4), *menu], cooks=(0,), appliances={})
    assert len(instance.steps) - len(instance.links) == 3 + gestures
    result = search(instance, seed=1, trials=0)
    assert result.plan is None and result.no_plan_reason is reason


def resting(minutes: int) -> Instance:
    """Une seule étape « sans toi », personne en cuisine : le plan ne retient personne, son `leave` vaut 0."""
    return retain([(Recipe("rest", 2, (step(1, ALONE, minutes),)), 2)], cooks=(), appliances=KITCHEN)


@pytest.mark.parametrize(
    ("minutes", "has_plan"), [(exact_module.HORIZON, True), (exact_module.HORIZON + 1, False)]
)
def test_the_exact_search_ends_by_the_horizon(minutes: int, has_plan: bool) -> None:
    result = exact_plan(resting(minutes), leave_limit=0)
    assert (result.plan is not None) == has_plan and result.exhausted


def test_the_exact_search_returns_no_plan_above_its_limit() -> None:
    result = exact_plan(resting(5), leave_limit=-1)
    assert result.plan is None and result.exhausted


def test_the_exact_search_stops_when_its_units_run_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(exact_module, "UNITS", 5)
    result = exact_plan(nested(), leave_limit=14)
    assert result.plan is None and not result.exhausted
