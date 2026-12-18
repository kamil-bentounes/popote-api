"""Le plan : recettes mises à l'échelle, étapes ajoutées, refus d'avance (spec Cuisiner § 4.5, § 10.3)."""

from decimal import Decimal
from fractions import Fraction

import pytest
from _plan_recipes import ALONE, HANDS, curry, gratin, lasagna, menus, step
from hypothesis import given, settings

from popote_api.domain.plan.fusion import merge_candidates
from popote_api.domain.plan.model import Dependency, Link, LinkKind
from popote_api.domain.plan.scaling import (
    MAX_PLAN_STEPS,
    ApplianceTooSmall,
    DependencyCycle,
    MissingAppliance,
    PlanTooBig,
    Recipe,
    RecipeStep,
    check_size,
    group_temperatures,
    places_taken,
    retain,
)

KITCHEN = {"four": 2, "plaques": 4}


def test_criterion_29_a_recipe_retained_twice() -> None:
    instance = retain([(lasagna(), 8)], cooks=(0, 1), appliances=KITCHEN)
    steps = {s.id: s for s in instance.steps}
    assert steps["lasagna:2"].duration == 2 * 6  # tes gestes : linéaire
    assert steps["lasagna:3"].duration == round(10 * 2**0.5)  # à surveiller : racine, 14
    assert steps["lasagna:5"].duration == 40  # sans toi : ne bouge pas
    assert steps["lasagna:5"].places == 2  # deux fois la recette : deux places dans le four
    assert steps["lasagna:3"].places == 2
    assert steps["lasagna:2"].places == 0


@pytest.mark.parametrize(
    ("factor", "expected"),
    [("1/2", 1), (1, 1), ("3/2", 1), ("8/5", 2), (2, 2), (3, 2), ("7/2", 3), (14, 10)],
)
def test_places_taken_is_one_per_started_time_and_a_half(factor: str | int, expected: int) -> None:
    assert places_taken(Fraction(factor)) == expected


def test_a_learned_duration_replaces_the_estimate_and_is_scaled() -> None:
    instance = retain([(lasagna(), 8)], cooks=(0,), appliances=KITCHEN, learned={"lasagna:2": Decimal(7)})
    steps = {s.id: s for s in instance.steps}
    assert steps["lasagna:2"].duration == 14
    assert steps["lasagna:1"].duration == 16


def test_without_a_written_dependency_each_step_follows_the_previous_one() -> None:
    instance = retain([(curry(), 4)], cooks=(0,), appliances=KITCHEN)
    assert Dependency("curry:1", "curry:2") in instance.dependencies
    assert Dependency("curry:2", "curry:3") in instance.dependencies
    assert not any(d.after == "curry:1" for d in instance.dependencies)


def test_a_written_dependency_replaces_the_previous_step() -> None:
    recipe = Recipe("soup", 2, (step(1, HANDS, 5), step(2, HANDS, 5), step(3, HANDS, 5, depends_on=(1,))))
    instance = retain([(recipe, 2)], cooks=(0,), appliances=KITCHEN)
    assert Dependency("soup:1", "soup:3") in instance.dependencies
    assert not any(d.before == "soup:2" for d in instance.dependencies)


def test_a_cooking_step_is_launched_by_the_gesture_before_it() -> None:
    instance = retain([(lasagna(), 4), (curry(), 4)], cooks=(0,), appliances=KITCHEN)
    assert Link("lasagna:4", "lasagna:5", LinkKind.LAUNCH, 0) in instance.links
    assert Link("curry:3", "curry:4", LinkKind.LAUNCH, 0) in instance.links
    assert Dependency("lasagna:4", "lasagna:5") not in instance.dependencies


def test_a_cooking_step_gets_an_exit_gesture_that_its_successors_wait_for() -> None:
    instance = retain([(lasagna(), 4), (curry(), 4)], cooks=(0,), appliances=KITCHEN, chain_gap=3)
    steps = {s.id: s for s in instance.steps}
    take_out, turn_off = steps["lasagna:5:exit"], steps["curry:4:exit"]
    assert (take_out.label_code, take_out.nature, take_out.duration) == ("exit_take_out", HANDS, 1)
    assert (take_out.appliance, take_out.places, take_out.recipes) == (None, 0, ("lasagna",))
    assert turn_off.label_code == "exit_turn_off"
    assert Link("lasagna:5", "lasagna:5:exit", LinkKind.EXIT, 3) in instance.links
    assert Dependency("lasagna:5:exit", "lasagna:6") in instance.dependencies
    assert Dependency("lasagna:5", "lasagna:6") not in instance.dependencies


def test_no_exit_gesture_when_the_next_step_is_chained_to_the_cooking() -> None:
    instance = retain([(gratin(), 2)], cooks=(0,), appliances=KITCHEN, chain_gap=2)
    ids = {s.id for s in instance.steps}
    assert "gratin:1:exit" not in ids
    assert Link("gratin:1", "gratin:2", LinkKind.CHAINED, 2) in instance.links
    assert "gratin:4:exit" in ids


def test_one_preheat_for_two_dishes_ten_degrees_apart() -> None:
    instance = retain([(lasagna(), 4), (gratin(185), 2)], cooks=(0,), appliances=KITCHEN)
    steps = {s.id: s for s in instance.steps}
    light, heat = steps["oven:185:light"], steps["oven:185:heat"]
    assert (light.label_code, light.nature, light.duration) == ("light_oven", HANDS, 1)
    assert (light.appliance, light.places, light.temperature) == ("four", 0, 185)
    assert (heat.label_code, heat.nature, heat.duration) == ("preheat", ALONE, 5)
    assert (heat.appliance, heat.places, heat.temperature) == ("four", 0, 185)
    assert heat.recipes == light.recipes == ("gratin", "lasagna")
    assert Link("oven:185:light", "oven:185:heat", LinkKind.LAUNCH, 0) in instance.links
    assert Dependency("oven:185:heat", "lasagna:5") in instance.dependencies
    assert Dependency("oven:185:heat", "gratin:4") in instance.dependencies
    assert sum(s.label_code == "preheat" for s in instance.steps) == 1


def test_two_preheats_for_180_and_220_degrees() -> None:
    instance = retain([(lasagna(), 4), (gratin(220), 2)], cooks=(0,), appliances=KITCHEN)
    heats = sorted(s.id for s in instance.steps if s.label_code == "preheat")
    assert heats == ["oven:180:heat", "oven:220:heat"]
    assert Dependency("oven:180:heat", "lasagna:5") in instance.dependencies
    assert Dependency("oven:220:heat", "gratin:4") in instance.dependencies


def test_an_oven_step_without_temperature_bakes_at_the_one_its_recipe_set_before() -> None:
    """« Préchauffez le four à 200 °C », puis « Enfournez 15 min » : le gratin cuit à 200 °C, pas avec le plat
    à 150 °C d'une autre recette. Ce que les autres recettes ont réglé ne compte pas."""
    gratin = Recipe(
        "gratin",
        2,
        (
            step(1, ALONE, 10, appliance="four", temperature=200),
            step(2, HANDS, 3),
            step(3, ALONE, 15, appliance="four"),
        ),
    )
    custard = Recipe("custard", 2, (step(1, ALONE, 40, appliance="four", temperature=150),))
    unknown = Recipe("unknown", 2, (step(1, ALONE, 20, appliance="four"),))
    menu = [(custard, 2), (gratin, 2), (unknown, 2)]

    instance = retain(menu, cooks=(0,), appliances=KITCHEN)

    steps = {s.id: s for s in instance.steps}
    assert (steps["gratin:3"].temperature, steps["unknown:1"].temperature) == (200, None)
    assert Dependency("oven:200:heat", "gratin:3") in instance.dependencies


def test_the_preheat_step_of_a_recipe_is_the_preheat_of_the_plan() -> None:
    """« Mixez », « Préchauffez le four à 200 °C », « Versez dans un plat », « Enfournez » : le plan
    préchauffe déjà le four pour le plat. L'étape de la recette ne cuit rien, personne ne la sort, et ce qui
    la suit n'attend que ce qu'elle attendait."""
    gratin = Recipe(
        "gratin",
        2,
        (
            step(1, HANDS, 3, gesture="mixer"),
            step(2, ALONE, 12, appliance="four", temperature=200, gesture="préchauffer"),
            step(3, HANDS, 1, gesture="verser"),
            step(4, ALONE, 20, appliance="four", gesture="enfourner"),
        ),
    )

    instance = retain([(gratin, 2)], cooks=(0,), appliances=KITCHEN)

    steps = {s.id: s for s in instance.steps}
    assert {"gratin:2", "gratin:2:exit"}.isdisjoint(steps)
    assert steps["gratin:4"].temperature == 200
    assert Dependency("gratin:1", "gratin:3") in instance.dependencies
    assert Link("gratin:3", "gratin:4", LinkKind.LAUNCH, 0) in instance.links
    assert [s.id for s in instance.steps if s.label_code == "preheat"] == ["oven:200:heat"]


def test_a_step_waiting_on_two_recipe_preheats_waits_on_what_they_waited_on() -> None:
    """Une recette écrite à la main peut dire qu'une étape attend une étape plus loin : chaque préchauffage
    cède sa place à ce qu'il attendait, même en chaîne, même en boucle."""
    tart = Recipe(
        "tart",
        2,
        (
            step(1, ALONE, 12, appliance="four", temperature=180, gesture="préchauffer", depends_on=(4,)),
            step(2, HANDS, 5, depends_on=(1,)),
            step(3, HANDS, 2),
            step(4, ALONE, 12, appliance="four", temperature=180, gesture="préchauffer", depends_on=(1, 3)),
            step(5, ALONE, 30, appliance="four", depends_on=(2, 4)),
        ),
    )

    instance = retain([(tart, 2)], cooks=(0,), appliances=KITCHEN)

    assert {s.id for s in instance.steps if s.id.startswith("tart:")} == {
        "tart:2",
        "tart:3",
        "tart:5",
        "tart:5:exit",
    }
    assert Dependency("tart:3", "tart:2") in instance.dependencies
    assert Link("tart:3", "tart:5", LinkKind.LAUNCH, 0) in instance.links
    assert Dependency("tart:2", "tart:5") in instance.dependencies
    assert instance.dependencies.count(Dependency("oven:180:heat", "tart:5")) == 1


def test_a_step_alone_holds_a_cook_for_the_gestures_written_before_its_wait() -> None:
    """« Coupez les courgettes, mettez-les dans le plat et enfournez 40 min » : 10 minutes de gestes pour
    deux, doublées pour quatre, puis la cuisson qui ne bouge pas. Les gestes attendent l'étape d'avant et
    lancent la cuisson ; le four préchauffé n'est attendu que par elle."""
    tian = Recipe(
        "tian",
        2,
        (
            step(1, HANDS, 5),
            step(2, ALONE, 40, appliance="four", temperature=180, hands=10),
            step(3, HANDS, 2),
        ),
    )

    instance = retain([(tian, 4)], cooks=(0,), appliances=KITCHEN, chain_gap=3)

    steps = {s.id: s for s in instance.steps}
    gestures, baking = steps["tian:2:hands"], steps["tian:2"]
    assert (gestures.label_code, gestures.nature, gestures.duration) == (None, HANDS, 20)
    assert (gestures.appliance, gestures.temperature, gestures.places, gestures.recipes) == (
        None,
        None,
        0,
        ("tian",),
    )
    assert (baking.nature, baking.duration, baking.appliance, baking.places) == (ALONE, 40, "four", 2)
    assert Dependency("tian:1", "tian:2:hands") in instance.dependencies
    assert Link("tian:2:hands", "tian:2", LinkKind.LAUNCH, 0) in instance.links
    assert [link for link in instance.links if link.after == "tian:2:hands"] == []
    assert not any(d.after == "tian:2" and d.before.startswith("tian:") for d in instance.dependencies)
    assert Dependency("oven:180:heat", "tian:2") in instance.dependencies
    assert not any(d.after == "tian:2:hands" and d.before.startswith("oven:") for d in instance.dependencies)
    assert Dependency("tian:2:exit", "tian:3") in instance.dependencies


@pytest.mark.parametrize(
    "first",
    [
        step(1, ALONE, 25, appliance="plaques"),
        step(1, ALONE, 120, gesture="tremper", food="pois chiches"),
    ],
    ids=["cuisson", "attente"],
)
def test_a_first_step_alone_is_started_by_a_gesture(first: RecipeStep) -> None:
    """« Cuire les lentilles dans l'eau salée, 25 min » en tête de recette : quelqu'un les met sur le feu,
    et c'est ce geste qui lance le minuteur, jamais « C'est parti »."""
    salad = Recipe("salad", 4, (first, step(2, HANDS, 5)))

    instance = retain([(salad, 8)], cooks=(0,), appliances=KITCHEN)

    steps = {s.id: s for s in instance.steps}
    gesture = steps["salad:1:hands"]
    assert (gesture.label_code, gesture.nature, gesture.duration) == (None, HANDS, 1)
    assert (gesture.appliance, gesture.places, gesture.recipes) == (None, 0, ("salad",))
    assert Link("salad:1:hands", "salad:1", LinkKind.LAUNCH, 0) in instance.links
    assert steps["salad:1"].duration == first.minutes


def test_a_step_alone_after_a_preheat_alone_is_put_in_by_a_gesture() -> None:
    """« Préchauffez le four à 200 °C », puis « Enfournez 30 min » : quelqu'un enfourne, four chaud."""
    cake = Recipe(
        "cake",
        2,
        (
            step(1, ALONE, 10, appliance="four", temperature=200, gesture="préchauffer"),
            step(2, ALONE, 30, appliance="four"),
        ),
    )

    instance = retain([(cake, 2)], cooks=(0,), appliances=KITCHEN)

    assert Link("cake:2:hands", "cake:2", LinkKind.LAUNCH, 0) in instance.links
    assert Dependency("oven:200:heat", "cake:2") in instance.dependencies


def test_the_gestures_of_a_chained_step_alone_follow_the_step_before_without_a_gap() -> None:
    """« Égouttez, puis mélangez la sauce et laissez reposer 30 min » enchaîné sur la cuisson : les gestes
    suivent la cuisson, le repos suit les gestes."""
    pasta = Recipe(
        "pasta",
        2,
        (step(1, ALONE, 10, appliance="plaques"), step(2, ALONE, 30, chained=True, hands=4)),
    )

    instance = retain([(pasta, 2)], cooks=(0,), appliances=KITCHEN, chain_gap=3)

    assert Link("pasta:1", "pasta:2:hands", LinkKind.CHAINED, 3) in instance.links
    assert Link("pasta:2:hands", "pasta:2", LinkKind.LAUNCH, 0) in instance.links
    assert "pasta:1:exit" not in {s.id for s in instance.steps}


def test_a_preheat_step_keeps_only_the_gestures_written_with_it() -> None:
    """« Préchauffez le four à 200 °C 10 min et beurrez le moule » : le plan préchauffe lui-même, il reste
    à beurrer le moule, qu'attend ce qui suivait l'étape."""
    cake = Recipe(
        "cake",
        2,
        (
            step(1, ALONE, 10, appliance="four", temperature=200, gesture="préchauffer", hands=3),
            step(2, HANDS, 4),
            step(3, ALONE, 20, appliance="four"),
        ),
    )

    instance = retain([(cake, 2)], cooks=(0,), appliances=KITCHEN)

    steps = {s.id: s for s in instance.steps}
    assert {"cake:1", "cake:1:exit"}.isdisjoint(steps)
    assert (steps["cake:1:hands"].nature, steps["cake:1:hands"].duration) == (HANDS, 3)
    assert steps["cake:1:hands"].appliance is None
    assert Dependency("cake:1:hands", "cake:2") in instance.dependencies
    assert steps["cake:3"].temperature == 200
    assert Dependency("oven:200:heat", "cake:3") in instance.dependencies


def test_a_step_written_meanwhile_runs_during_the_step_before_it() -> None:
    """« Faites cuire les haricots 8 min. » puis « Pendant ce temps, coupez les tomates. » : les tomates se
    coupent pendant la cuisson, pas après « Couper le feu » ; ce qui suit attend les deux, et la cuisson
    reste celle dont il sort."""
    salad = Recipe(
        "salad",
        4,
        (
            step(1, HANDS, 2),
            step(2, ALONE, 8, appliance="plaques"),
            step(3, HANDS, 4, meanwhile=True),
            step(4, HANDS, 3, meanwhile=True),
            step(5, HANDS, 2, chained=True),
        ),
    )

    instance = retain([(salad, 4)], cooks=(0, 1), appliances=KITCHEN, chain_gap=2)

    waits = {(d.before, d.after) for d in instance.dependencies}
    assert {("salad:1", "salad:3"), ("salad:1", "salad:4")} <= waits
    assert not any(after in {"salad:3", "salad:4"} and "salad:2" in before for before, after in waits)
    assert {("salad:3", "salad:5"), ("salad:4", "salad:5")} <= waits
    assert Link("salad:2", "salad:5", LinkKind.CHAINED, 2) in instance.links
    assert "salad:2:exit" not in {s.id for s in instance.steps}


def test_a_meanwhile_step_runs_during_the_step_before_its_default_arc() -> None:
    """Une recette gardée écrit la chaîne par défaut en arcs : l'arc vers l'étape d'avant ne retient pas plus
    l'étape « pendant ce temps » qu'une recette sans arc ; un arc vers une autre étape, si."""
    stew = Recipe(
        "stew",
        2,
        (
            step(1, HANDS, 2),
            step(2, ALONE, 30, appliance="plaques", depends_on=(1,)),
            step(3, HANDS, 4, depends_on=(2,), meanwhile=True),
            step(4, HANDS, 3, depends_on=(3,)),
            step(5, HANDS, 3, depends_on=(1,), meanwhile=True),
        ),
    )

    instance = retain([(stew, 2)], cooks=(0, 1), appliances=KITCHEN)

    assert Dependency("stew:1", "stew:3") in instance.dependencies
    assert Dependency("stew:2:exit", "stew:4") in instance.dependencies
    assert Dependency("stew:3", "stew:4") in instance.dependencies
    assert Dependency("stew:1", "stew:5") in instance.dependencies
    assert not any(d.after == "stew:5" and d.before != "stew:1" for d in instance.dependencies)


def test_the_gestures_before_a_wait_never_merge() -> None:
    """Le verbe d'une étape sans toi dit son attente, pas ses gestes : deux gestes d'avant une attente ne
    se fusionnent pas sur lui."""
    first, second = (
        Recipe(name, 2, (step(1, ALONE, 30, gesture="mariner", food="poulet", hands=5),))
        for name in ("tajine", "brochettes")
    )

    instance = retain([(first, 2), (second, 2)], cooks=(0,), appliances=KITCHEN)

    assert {"tajine:1:hands", "brochettes:1:hands"} <= {s.id for s in instance.steps}
    assert merge_candidates(instance) == []


@pytest.mark.parametrize(
    ("temperatures", "groups"),
    [
        ([180, 185], [[180, 185]]),
        ([150, 220], [[150], [220]]),
        ([200, 180, 190, 191], [[180, 190], [191, 200]]),
        ([180, 180], [[180]]),
    ],
)
def test_group_temperatures_within_ten_degrees(temperatures: list[int], groups: list[list[int]]) -> None:
    assert group_temperatures(temperatures) == groups


def test_criterion_54_a_dish_larger_than_the_oven_is_refused_before_any_computation() -> None:
    instance = retain([(lasagna(), 56)], cooks=(0, 1), appliances={"four": 8, "plaques": 12})  # 14 fois
    with pytest.raises(ApplianceTooSmall) as refusal:
        check_size(instance)
    assert (refusal.value.appliance, refusal.value.needed, refusal.value.places) == ("four", 10, 8)


def test_a_switched_off_appliance_names_the_recipes_that_need_it() -> None:
    instance = retain([(lasagna(), 4), (gratin(), 2), (curry(), 4)], cooks=(0,), appliances={"plaques": 4})
    with pytest.raises(MissingAppliance) as refusal:
        check_size(instance)
    assert (refusal.value.appliance, refusal.value.recipes) == ("four", ("gratin", "lasagna"))


def test_a_dependency_loop_names_its_recipe_and_steps() -> None:
    steps = tuple(step(rank, HANDS, 2) for rank in range(1, 8))
    looping = (
        *steps[:3],
        step(4, HANDS, 2, depends_on=(6,)),
        steps[4],
        step(6, HANDS, 2, depends_on=(4,)),
        steps[6],
    )
    instance = retain([(Recipe("loop", 2, looping), 2)], cooks=(0,), appliances=KITCHEN)
    with pytest.raises(DependencyCycle) as refusal:
        check_size(instance)
    assert (refusal.value.recipe, refusal.value.steps) == ("loop", ("loop:4", "loop:6"))


def test_a_plan_larger_than_the_limit_is_refused() -> None:
    longest = Recipe("long", 2, tuple(step(rank, HANDS, 1) for rank in range(1, MAX_PLAN_STEPS + 1)))
    check_size(retain([(longest, 2)], cooks=(0,), appliances=KITCHEN))
    too_long = Recipe("long", 2, tuple(step(rank, HANDS, 1) for rank in range(1, MAX_PLAN_STEPS + 2)))
    with pytest.raises(PlanTooBig):
        check_size(retain([(too_long, 2)], cooks=(0,), appliances=KITCHEN))


def test_synthetic_steps_count_toward_the_limit() -> None:
    hands = tuple(step(rank, HANDS, 1) for rank in range(1, MAX_PLAN_STEPS - 1))
    baking = step(MAX_PLAN_STEPS - 1, ALONE, 20, appliance="four", temperature=200)
    cooking = Recipe("big", 2, (*hands, baking))
    # Une étape de moins que la limite, plus une sortie et un préchauffage en deux gestes.
    with pytest.raises(PlanTooBig) as refusal:
        check_size(retain([(cooking, 2)], cooks=(0,), appliances=KITCHEN))
    assert refusal.value.max_steps == MAX_PLAN_STEPS


@settings(max_examples=300, derandomize=True)
@given(menus())
def test_scaling_is_deterministic_and_launches_every_cooking(menu: list[tuple[Recipe, int]]) -> None:
    instance = retain(menu, cooks=(0, 1), appliances=KITCHEN)
    assert instance == retain(menu, cooks=(0, 1), appliances=KITCHEN)
    assert all(s.duration >= 1 for s in instance.steps)
    launched = {link.after for link in instance.links if link.kind is LinkKind.LAUNCH}
    for recipe, _ in menu:
        for recipe_step in recipe.steps:
            if recipe_step.nature is ALONE and recipe_step.appliance is not None:
                assert f"{recipe.id}:{recipe_step.rank}" in launched
    # Rien ne se fait seul sans qu'une étape de sa recette l'ait précédé : le four chaud n'y suffit pas.
    started = {link.after for link in instance.links} | {
        d.after for d in instance.dependencies if not d.before.startswith("oven:")
    }
    assert all(s.id in started for s in instance.steps if s.nature is ALONE and not s.id.startswith("oven:"))
    assert len({link.after for link in instance.links}) == len(instance.links)  # au plus un lien entrant
