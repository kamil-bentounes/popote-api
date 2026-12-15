"""Le vérificateur du plan, juge indépendant du générateur (spec Cuisiner § 10.3, critères 13 et 54)."""

from dataclasses import replace

import pytest
from _plan_recipes import ALONE, HANDS, WATCH, bake, curry, step

from popote_api.domain.plan.model import Instance, Pin, Placement, Plan
from popote_api.domain.plan.scaling import Recipe, retain
from popote_api.domain.plan.validation import Rule, Violation, validate

# Curry pour 4, un cuisinier : 1 et 2 à la main, 3 surveillé aux plaques, 4 mijote, puis on éteint.
CURRY = {"curry:1": 0, "curry:2": 8, "curry:3": 18, "curry:4": 26, "curry:4:exit": 51}


def plan_of(instance: Instance, starts: dict[str, int], cooks: dict[str, int] | None = None) -> Plan:
    """Chaque étape commence à l'heure dite et dure sa durée ; les gestes vont au cuisinier 0 sauf mention."""
    durations = {s.id: (s.duration, s.nature) for s in instance.steps}
    placements = []
    for step_id, start in starts.items():
        duration, nature = durations[step_id]
        cook = None if nature is ALONE else (cooks or {}).get(step_id, 0)
        placements.append(Placement(step_id, cook, start, start + duration))
    return Plan(instance, tuple(placements))


def rules(plan: Plan) -> set[Rule]:
    return {violation.rule for violation in validate(plan)}


def curry_alone() -> Instance:
    return retain([(curry(), 4)], cooks=(0,), appliances={"plaques": 4})


def test_a_plan_that_keeps_every_rule_has_no_violation() -> None:
    assert validate(plan_of(curry_alone(), CURRY)) == []


def test_every_step_is_placed_once() -> None:
    missing = {k: v for k, v in CURRY.items() if k != "curry:2"}
    assert validate(plan_of(curry_alone(), missing)) == [Violation(Rule.PLACEMENT, ("curry:2",))]
    twice = plan_of(curry_alone(), CURRY)
    twice = replace(twice, placements=(*twice.placements, twice.placements[0]))
    assert validate(twice) == [Violation(Rule.PLACEMENT, ("curry:1",))]


def test_a_step_lasts_its_duration_and_never_zero() -> None:
    plan = plan_of(curry_alone(), CURRY)
    stretched = replace(plan.placements[0], end=9)
    assert Violation(Rule.DURATION, ("curry:1",)) in validate(
        replace(plan, placements=(stretched, *plan.placements[1:]))
    )
    instance = curry_alone()
    empty = replace(instance, steps=(replace(instance.steps[0], duration=0), *instance.steps[1:]))
    assert Violation(Rule.DURATION, ("curry:1",)) in validate(plan_of(empty, {**CURRY, "curry:2": 0}))


def test_a_step_never_starts_before_the_end_of_what_it_waits_for() -> None:
    assert validate(plan_of(curry_alone(), {**CURRY, "curry:2": 7})) == [
        Violation(Rule.DEPENDENCY, ("curry:1", "curry:2")),
        Violation(Rule.COOK_OVERLAP, ("curry:1", "curry:2")),
    ]


def test_a_cooking_starts_at_the_instant_its_gesture_ends() -> None:
    late = {**CURRY, "curry:4": 27, "curry:4:exit": 52}
    assert validate(plan_of(curry_alone(), late)) == [Violation(Rule.LINK, ("curry:3", "curry:4"))]


@pytest.mark.parametrize(("exit_start", "valid"), [(51, True), (53, True), (54, False)])
def test_the_exit_gesture_comes_within_the_chain_gap(exit_start: int, valid: bool) -> None:
    violations = validate(plan_of(curry_alone(), {**CURRY, "curry:4:exit": exit_start}))
    assert violations == ([] if valid else [Violation(Rule.LINK, ("curry:4", "curry:4:exit"))])


def test_a_plan_made_by_hand_that_forgets_the_exit_is_refused() -> None:
    instance = curry_alone()
    without_exit = replace(
        instance,
        steps=tuple(s for s in instance.steps if s.id != "curry:4:exit"),
        links=tuple(link for link in instance.links if link.after != "curry:4:exit"),
    )
    starts = {k: v for k, v in CURRY.items() if k != "curry:4:exit"}
    assert validate(plan_of(without_exit, starts)) == [Violation(Rule.EXIT, ("curry:4",))]


def test_a_cook_does_one_gesture_at_a_time() -> None:
    hands = Recipe("hands", 2, (step(1, HANDS, 5),))
    watch = Recipe("watch", 2, (step(1, WATCH, 5, appliance="plaques"),))
    instance = retain([(hands, 2), (watch, 2)], cooks=(0, 1), appliances={"plaques": 4})
    overlap = Violation(Rule.COOK_OVERLAP, ("hands:1", "watch:1"))
    assert validate(plan_of(instance, {"hands:1": 0, "watch:1": 4})) == [overlap]
    assert validate(plan_of(instance, {"hands:1": 0, "watch:1": 5})) == []  # bord à bord
    assert validate(plan_of(instance, {"hands:1": 0, "watch:1": 0}, {"watch:1": 1})) == []


def test_a_gesture_needs_a_present_cook_and_a_cooking_needs_none() -> None:
    plan = plan_of(curry_alone(), CURRY, {"curry:1": 3})
    assert validate(plan) == [Violation(Rule.COOK, ("curry:1",))]
    placements = list(plan_of(curry_alone(), CURRY).placements)
    placements[3] = replace(placements[3], cook=0)
    assert validate(Plan(curry_alone(), tuple(placements))) == [Violation(Rule.COOK, ("curry:4",))]
    placements[3] = replace(placements[3], cook=None)
    placements[0] = replace(placements[0], cook=None)
    assert validate(Plan(curry_alone(), tuple(placements))) == [Violation(Rule.COOK, ("curry:1",))]


def oven_plan(
    menu: list[tuple[Recipe, int]], starts: dict[str, int], places: int = 2, *, preheated: bool = False
) -> Plan:
    """`starts` donne le début de chaque plat et des préchauffages ; la préparation d'un plat finit juste
    avant lui, sa sortie suit. Chaque geste a son cuisinier : seules les règles du four jouent.
    `preheated` retire les préchauffages, pour isoler la règle entre deux plats."""
    instance = retain(menu, cooks=tuple(range(20)), appliances={"four": places})
    if preheated:
        instance = replace(
            instance,
            steps=tuple(s for s in instance.steps if not s.id.startswith("oven:")),
            links=tuple(link for link in instance.links if not link.before.startswith("oven:")),
            dependencies=tuple(d for d in instance.dependencies if not d.before.startswith("oven:")),
        )
    durations = {s.id: s.duration for s in instance.steps}
    every = {k: v for k, v in starts.items() if k.startswith("oven:")}
    for recipe, _ in menu:
        dish, preparation = starts[recipe.id], f"{recipe.id}:1"
        every |= {
            preparation: dish - durations[preparation],
            f"{recipe.id}:2": dish,
            f"{recipe.id}:2:exit": dish + 10,
        }
    return plan_of(instance, every, {step_id: index for index, step_id in enumerate(every)})


PREHEAT_180 = {"oven:180:light": 0, "oven:180:heat": 1}


def test_criterion_13_the_oven_never_holds_more_dishes_than_places() -> None:
    menu = [bake("a", 180), bake("b", 180)]
    assert validate(oven_plan(menu, {**PREHEAT_180, "a": 6, "b": 9}, places=1)) == [
        Violation(Rule.PLACES, ("a:2", "b:2"))
    ]
    assert validate(oven_plan(menu, {**PREHEAT_180, "a": 6, "b": 16}, places=1)) == []
    assert validate(oven_plan(menu, {**PREHEAT_180, "a": 6, "b": 9}, places=2)) == []


def test_a_dish_that_takes_two_places() -> None:
    menu = [bake("a", 180, servings=4), bake("b", 180)]  # deux fois la recette : deux places
    assert validate(oven_plan(menu, {**PREHEAT_180, "a": 6, "b": 9}, places=2)) == [
        Violation(Rule.PLACES, ("a:2", "b:2"))
    ]
    assert validate(oven_plan(menu, {**PREHEAT_180, "a": 6, "b": 9}, places=3)) == []


def test_dishes_at_180_and_190_share_the_oven_but_not_180_and_200() -> None:
    close = [bake("a", 180), bake("b", 190)]
    assert validate(oven_plan(close, {"oven:190:light": 0, "oven:190:heat": 1, "a": 6, "b": 9})) == []
    far = [bake("a", 180), bake("b", 200)]
    preheats = {"oven:200:light": 0, "oven:200:heat": 1, "oven:180:light": 5, "oven:180:heat": 6}
    assert validate(oven_plan(far, {**preheats, "a": 11, "b": 14})) == [
        Violation(Rule.OVEN_TEMPERATURE, ("a:2", "b:2")),
        Violation(Rule.OVEN_PREHEAT, ("a:2", "oven:200:heat")),
    ]


@pytest.mark.parametrize(
    ("preheat_150", "valid"),
    [
        (16, False),  # entre deux plats à 200 °C : le second cuirait dans un four réglé à 150 °C
        (31, True),
    ],
)
def test_a_preheat_sets_the_oven_for_the_first_dish_after_it(preheat_150: int, valid: bool) -> None:
    menu = [bake("a", 200), bake("b", 150), bake("c", 200)]
    preheats = {
        "oven:200:light": 0,
        "oven:200:heat": 1,
        "oven:150:light": preheat_150 - 1,
        "oven:150:heat": preheat_150,
    }
    plan = oven_plan(menu, {**preheats, "a": 6, "c": 21, "b": 36})
    assert validate(plan) == ([] if valid else [Violation(Rule.OVEN_PREHEAT, ("c:2", "oven:150:heat"))])


def test_a_preheat_followed_at_once_by_a_close_and_a_far_dish_sets_the_oven_for_neither() -> None:
    menu = [bake("a", 150), bake("b", 200)]
    starts = {"oven:150:light": 0, "oven:150:heat": 1, "oven:200:light": 0, "oven:200:heat": 1}
    assert Violation(Rule.OVEN_PREHEAT, ("b:2", "oven:150:heat")) in validate(
        oven_plan(menu, {**starts, "a": 6, "b": 6})
    )


def test_a_dish_without_temperature_takes_places_but_no_temperature_rule() -> None:
    menu = [bake("a", 220), bake("b", None)]
    assert validate(oven_plan(menu, {"oven:220:light": 0, "oven:220:heat": 1, "a": 6, "b": 6})) == []
    assert validate(oven_plan(menu, {"oven:220:light": 0, "oven:220:heat": 1, "a": 6, "b": 6}, places=1)) == [
        Violation(Rule.PLACES, ("a:2", "b:2"))
    ]


def test_criterion_54_from_150_to_220_the_preheat_is_the_five_minutes() -> None:
    menu = [bake("a", 150), bake("b", 220)]
    preheat_150 = {"oven:150:light": 0, "oven:150:heat": 1}
    in_time = {**preheat_150, "oven:220:light": 15, "oven:220:heat": 16, "a": 6, "b": 21}
    assert validate(oven_plan(menu, in_time)) == []
    no_gap = {**preheat_150, "oven:220:light": 10, "oven:220:heat": 11, "a": 6, "b": 16}
    assert validate(oven_plan(menu, no_gap)) == [
        Violation(Rule.OVEN_TEMPERATURE, ("a:2", "oven:220:heat")),
        Violation(Rule.OVEN_CHANGE, ("a:2", "b:2")),
    ]


def test_criterion_54_from_220_to_150_the_oven_cools_five_minutes_never_ten() -> None:
    menu = [bake("a", 220), bake("b", 150)]
    preheat_220 = {"oven:220:light": 0, "oven:220:heat": 1}
    in_time = {**preheat_220, "oven:150:light": 15, "oven:150:heat": 16, "a": 6, "b": 21}
    assert validate(oven_plan(menu, in_time)) == []
    early = {**preheat_220, "oven:150:light": 14, "oven:150:heat": 15, "a": 6, "b": 20}
    assert validate(oven_plan(menu, early)) == [
        Violation(Rule.OVEN_TEMPERATURE, ("a:2", "oven:150:heat")),
        Violation(Rule.OVEN_CHANGE, ("a:2", "b:2")),
    ]


@pytest.mark.parametrize(("low", "high"), [(150, 220), (220, 150)])
@pytest.mark.parametrize(("third", "valid"), [(36, True), (35, False)])
def test_back_to_a_temperature_already_preheated_still_waits_five_minutes(
    low: int, high: int, third: int, valid: bool
) -> None:
    menu = [bake("a", low), bake("b", high), bake("c", low)]  # c profite du préchauffage de a
    preheats = {
        f"oven:{low}:light": 0,
        f"oven:{low}:heat": 1,
        f"oven:{high}:light": 15,
        f"oven:{high}:heat": 16,
    }
    plan = oven_plan(menu, {**preheats, "a": 6, "b": 21, "c": third})
    assert validate(plan) == ([] if valid else [Violation(Rule.OVEN_CHANGE, ("b:2", "c:2"))])


@pytest.mark.parametrize(
    ("menu", "starts"),
    [
        # 220 finit à 21, juste avant 200 : mais le plus proche après 230 est 200, à 2 minutes.
        ([bake("a", 230), bake("b", 220), bake("c", 200)], {"a": 10, "b": 11, "c": 22}),
        # 210 suit 230 sans écart permis ; 200 commence 2 minutes après 230, son plus proche avant.
        ([bake("a", 230), bake("b", 210), bake("c", 200)], {"a": 10, "b": 20, "c": 22}),
    ],
)
def test_the_neighbours_are_the_closest_before_and_the_closest_after(
    menu: list[tuple[Recipe, int]], starts: dict[str, int]
) -> None:
    plan = oven_plan(menu, starts, places=3, preheated=True)
    assert validate(plan) == [Violation(Rule.OVEN_CHANGE, ("a:2", "c:2"))]


def test_an_appliance_switched_off_is_a_violation() -> None:
    plan = plan_of(replace(curry_alone(), appliances={}), CURRY)
    assert validate(plan) == [
        Violation(Rule.APPLIANCE, ("curry:3",)),
        Violation(Rule.APPLIANCE, ("curry:4",)),
    ]


@pytest.mark.parametrize(
    ("start", "cook", "valid"), [(0, 0, True), (1, 0, False), (0, 1, False)], ids=["kept", "moved", "given"]
)
def test_a_pinned_step_stays_where_the_kitchen_has_it(start: int, cook: int, valid: bool) -> None:
    menu = retain([(curry(), 4)], cooks=(0, 1), appliances={"plaques": 4})
    instance = replace(menu, pins=(Pin("curry:1", 0),))
    starts = {step_id: minute + start for step_id, minute in CURRY.items()}
    plan = plan_of(instance, starts, cooks=dict.fromkeys(CURRY, cook))
    assert (Rule.PIN not in rules(plan)) == valid
