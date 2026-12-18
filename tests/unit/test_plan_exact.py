"""La recherche exacte : une recherche en profondeur sur la grille des minutes, pour les petits menus."""

import pytest
from _plan_recipes import ALONE, HANDS, curry, rice, slaw, step, two_pots

from popote_api.domain.plan import exact as exact_module
from popote_api.domain.plan import search as search_module
from popote_api.domain.plan.exact import ExactResult, NoPlanReason, exact_plan
from popote_api.domain.plan.generator import generate
from popote_api.domain.plan.model import Dependency, Instance, Link, LinkKind, Pin, Step
from popote_api.domain.plan.scaling import PREHEAT, Recipe, retain
from popote_api.domain.plan.search import score, search
from popote_api.domain.plan.validation import validate
from popote_api.domain.recipes.durations import StepNature

KITCHEN = {"four": 1, "plaques": 2}
REST = 30


def recipe_step(
    step_id: str,
    nature: StepNature,
    minutes: int,
    *,
    appliance: str | None = None,
    temperature: int | None = None,
    places: int = 0,
) -> Step:
    return Step(step_id, ("r",), None, nature, minutes, appliance, temperature, places)


def exit_of(cooking: str) -> tuple[Step, Link]:
    return recipe_step(f"{cooking}:exit", HANDS, 1), Link(cooking, f"{cooking}:exit", LinkKind.EXIT, 2)


def rests(count: int) -> tuple[Step, ...]:
    """Des repos sans appareil, posables à chaque minute : sous eux, la grille a des milliers de feuilles."""
    return tuple(recipe_step(f"rest{index}", ALONE, REST) for index in range(count))


def nested() -> Instance:
    """Un seul cuisinier ; les deux gestes enchaînés de « slaw » tiennent autour de la sortie du riz si
    elle attend une minute de plus que le plus tôt : 13 minutes, quand des blocs posés au plus tôt en
    prennent 15."""
    return retain([(slaw(), 2), (rice(), 2)], cooks=(0,), appliances=KITCHEN)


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


@pytest.mark.parametrize(
    ("count", "tried"), [(exact_module.MAX_EXACT_STEPS, True), (exact_module.MAX_EXACT_STEPS + 1, False)]
)
def test_the_exact_search_is_kept_for_menus_of_few_steps(
    monkeypatch: pytest.MonkeyPatch, count: int, tried: bool
) -> None:
    """Le coût d'une unité croît avec les étapes : un seul bloc de plus de `MAX_EXACT_STEPS` étapes ne passe
    pas par la recherche exacte."""
    chain = Recipe("chain", 2, tuple(step(rank, HANDS, 1, chained=rank > 1) for rank in range(1, count + 1)))
    instance = retain([(chain, 2)], cooks=(0,), appliances=KITCHEN)
    searched: list[Instance] = []
    real = search_module.exact_plan

    def recording(instance: Instance, *, leave_limit: int) -> ExactResult:
        searched.append(instance)
        return real(instance, leave_limit=leave_limit)

    monkeypatch.setattr(search_module, "exact_plan", recording)
    search(instance, seed=1, units=0)
    assert len(instance.steps) - len(instance.links) == 1
    assert bool(searched) is tried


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
    result = search(instance, seed=1, units=0)
    assert result.plan is None and result.no_plan_reason is reason


def resting(minutes: int) -> Instance:
    """Une seule étape « sans toi », déjà lancée, personne en cuisine : le plan ne retient personne, son
    `leave` vaut 0."""
    return Instance((recipe_step("rest", ALONE, minutes),), (), (), cooks=(), appliances=KITCHEN, chain_gap=2)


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


def test_a_held_step_stays_with_the_cook_who_holds_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """Un recalcul : Léa (2) tient son geste, Sam (1) peut faire l'autre en même temps. Les cuisiniers
    libres ne se valent plus quand l'un d'eux tient une étape."""
    held, other = recipe_step("held", HANDS, 5), recipe_step("other", HANDS, 5)
    instance = Instance(
        (held, other, *rests(2)), (), (), cooks=(1, 2), appliances={}, chain_gap=2, pins=(Pin("held", 2),)
    )
    monkeypatch.setattr(exact_module, "UNITS", 2_000)

    result = exact_plan(instance, leave_limit=exact_module.HORIZON)

    assert result.plan is not None and validate(result.plan) == []
    assert score(result.plan).leave == 5


def test_two_dishes_far_apart_in_temperature_are_spread_before_the_rest_is_tried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Un plat à 200 °C, un à 150 °C : le second attend 5 minutes la fin du premier. Juger cela à chaque
    feuille essaierait tous les repos sous chaque plat trop proche avant de déplacer le plat."""
    hot_exit, hot_link = exit_of("hot")
    cool_exit, cool_link = exit_of("cool")
    steps = (
        recipe_step("hot", ALONE, 10, appliance="four", temperature=200, places=1),
        recipe_step("cool", ALONE, 10, appliance="four", temperature=150, places=1),
        *rests(2),
        hot_exit,
        cool_exit,
    )
    instance = Instance(steps, (hot_link, cool_link), (), cooks=(1,), appliances={"four": 2}, chain_gap=2)
    monkeypatch.setattr(exact_module, "UNITS", 20_000)

    result = exact_plan(instance, leave_limit=exact_module.HORIZON)

    assert result.plan is not None and validate(result.plan) == []
    assert score(result.plan).leave == 10 + 5 + 10 + 1


def test_a_dish_slipped_after_a_preheat_is_cut_before_the_rest_is_tried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Le four préchauffé à 200 °C ne cuit pas d'abord le plat à 150 °C. Les repos, qui suivent le
    préchauffage, se posent après les plats : juger cela à chaque feuille les essaierait tous sous chaque
    plat glissé avant de déplacer le préchauffage."""
    hot_exit, hot_link = exit_of("hot")
    cool_exit, cool_link = exit_of("cool")
    resting = rests(2)
    steps = (
        Step("heat", ("r",), PREHEAT, ALONE, 5, "four", 200, 0),
        recipe_step("hot", ALONE, 10, appliance="four", temperature=200, places=1),
        recipe_step("cool", ALONE, 10, appliance="four", temperature=150, places=1),
        *resting,
        hot_exit,
        cool_exit,
    )
    dependencies = tuple(Dependency("heat", after.id) for after in (steps[1], *resting))
    instance = Instance(
        steps, (hot_link, cool_link), dependencies, cooks=(1,), appliances={"four": 2}, chain_gap=2
    )
    monkeypatch.setattr(exact_module, "UNITS", 20_000)

    result = exact_plan(instance, leave_limit=exact_module.HORIZON)

    assert result.plan is not None and validate(result.plan) == []
    assert score(result.plan).leave == 10 + 5 + 10 + 1


def test_a_cooking_nobody_takes_out_has_no_plan_without_a_single_try(monkeypatch: pytest.MonkeyPatch) -> None:
    instance = Instance(
        (recipe_step("roast", ALONE, 10, appliance="four", places=1), *rests(2)),
        (), (), cooks=(1,), appliances={"four": 1}, chain_gap=2,
    )  # fmt: skip
    monkeypatch.setattr(exact_module, "UNITS", 0)

    result = exact_plan(instance, leave_limit=exact_module.HORIZON)

    assert result.plan is None and result.exhausted
