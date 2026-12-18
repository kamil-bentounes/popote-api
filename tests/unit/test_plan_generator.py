"""Le générateur de plans (spec Cuisiner § 10.3, critères 13 et 54) ; le vérificateur juge chaque plan."""

from dataclasses import replace
from random import Random

import pytest
from _plan_recipes import (
    ALONE,
    HANDS,
    bake,
    curry,
    gratin,
    lasagna,
    menus,
    menus_with_gestures_before_waits,
    step,
    two_pots,
)
from hypothesis import given, settings
from hypothesis import strategies as st

from popote_api.domain.plan import generator
from popote_api.domain.plan.generator import Budget, generate
from popote_api.domain.plan.model import Dependency, Instance, Link, LinkKind, Pin, Placement, Plan, Step
from popote_api.domain.plan.scaling import Recipe, retain
from popote_api.domain.plan.validation import validate

KITCHEN = {"four": 2, "plaques": 4}
EVERY_COOK = (0, 1, 2, 3)


def in_menu_order(instance: Instance) -> list[str]:
    return [s.id for s in instance.steps]


def generated(
    instance: Instance, priority: list[str] | None = None, restricted_to: frozenset[int] | None = None
) -> dict[str, Placement]:
    plan = generate(instance, priority or in_menu_order(instance), restricted_to=restricted_to)
    assert plan is not None
    assert validate(plan) == []
    return {placement.step: placement for placement in plan.placements}


def test_criterion_13_the_example_menu_gets_a_valid_plan_shared_by_both_cooks() -> None:
    instance = retain([(lasagna(), 4), (curry(), 4), (gratin(), 2)], cooks=(0, 1), appliances=KITCHEN)
    placements = generated(instance)
    assert placements.keys() == {s.id for s in instance.steps}
    assert {p.cook for p in placements.values()} == {0, 1, None}
    assert generate(instance, in_menu_order(instance)) == generate(instance, in_menu_order(instance))


def two_pots_drained_together(chain_gap: int, cooks: tuple[int, ...]) -> Instance:
    return retain([(two_pots(), 2)], cooks=cooks, appliances=KITCHEN, chain_gap=chain_gap)


@pytest.mark.parametrize(
    ("chain_gap", "cooks", "has_plan"),
    [(2, (0,), False), (3, (0,), True), (5, (0,), True), (2, (0, 1), True)],
)
def test_no_plan_when_one_cook_must_drain_two_pots_at_once(
    chain_gap: int, cooks: tuple[int, ...], has_plan: bool
) -> None:
    instance = two_pots_drained_together(chain_gap, cooks)
    plan = generate(instance, in_menu_order(instance))
    assert (plan is not None) == has_plan
    if plan is not None:
        assert validate(plan) == []


def test_no_plan_without_the_appliance_a_step_needs() -> None:
    instance = retain([(curry(), 4)], cooks=(0,), appliances={})
    assert generate(instance, in_menu_order(instance)) is None


def test_a_gesture_waits_so_that_its_cooking_starts_the_moment_the_appliance_is_free() -> None:
    pot = Recipe("pot", 2, (step(1, ALONE, 10, appliance="plaques"),))
    sauce = Recipe("sauce", 2, (step(1, HANDS, 3), step(2, ALONE, 10, appliance="plaques")))
    instance = retain([(pot, 2), (sauce, 2)], cooks=(0,), appliances={"plaques": 1})
    placements = generated(instance)
    assert placements["pot:1"].end == 11  # après la minute du geste qui l'a mise sur le feu
    assert (placements["sauce:1"].start, placements["sauce:2"].start) == (8, 11)


def test_a_place_is_free_the_minute_its_cooking_ends() -> None:
    first = Recipe("first", 2, (step(1, ALONE, 10, appliance="plaques"),))
    third = Recipe("third", 2, (step(1, HANDS, 10), step(2, ALONE, 10, appliance="plaques")))
    second = Recipe("second", 2, (step(1, HANDS, 5), step(2, ALONE, 10, appliance="plaques")))
    instance = retain([(first, 2), (third, 2), (second, 2)], cooks=(0, 1), appliances={"plaques": 2})
    placements = generated(instance)
    assert placements["third:2"].start == 10
    # jamais plus de deux à la fois : « second » prend la place de « first » la minute où elle se libère
    assert (placements["first:1"].end, placements["second:2"].start) == (11, 11)


def two_gestures() -> Instance:
    first = Recipe("first", 2, (step(1, HANDS, 5),))
    second = Recipe("second", 2, (step(1, HANDS, 5),))
    return retain([(first, 2), (second, 2)], cooks=(0, 1), appliances=KITCHEN)


def test_two_cooks_work_at_the_same_time() -> None:
    placements = generated(two_gestures())
    assert placements["first:1"] == Placement("first:1", 0, 0, 5)
    assert placements["second:1"] == Placement("second:1", 1, 0, 5)


@pytest.mark.parametrize("cook", [0, 1])
def test_restricted_to_one_cook_who_then_does_everything_back_to_back(cook: int) -> None:
    placements = generated(two_gestures(), restricted_to=frozenset({cook}))
    assert placements["first:1"] == Placement("first:1", cook, 0, 5)
    assert placements["second:1"] == Placement("second:1", cook, 5, 10)


def test_a_gesture_goes_to_the_cook_with_fewer_minutes_taken() -> None:
    long = Recipe("long", 2, (step(1, HANDS, 6),))
    short = Recipe("short", 2, (step(1, HANDS, 2),))
    rest = Recipe("rest", 2, (step(1, ALONE, 8), step(2, HANDS, 2)))
    instance = retain([(long, 2), (short, 2), (rest, 2)], cooks=(0, 1), appliances=KITCHEN)
    placements = generated(instance)
    assert (placements["long:1"].cook, placements["short:1"].cook) == (0, 1)
    assert placements["rest:2"] == Placement("rest:2", 1, 11, 13)  # tous deux libres ; 1 a moins travaillé


@pytest.mark.parametrize(("first", "second"), [(150, 220), (220, 150)])
def test_criterion_54_changing_the_oven_either_way_adds_five_minutes_never_ten(
    first: int, second: int
) -> None:
    instance = retain([bake("a", first), bake("b", second)], cooks=EVERY_COOK, appliances=KITCHEN)
    priority = [f"oven:{first}:light", "a:1", f"oven:{second}:light", "b:1"]
    placements = generated(instance, priority)
    assert placements["b:2"].start - placements["a:2"].end == 5


@pytest.mark.parametrize(("low", "high"), [(150, 220), (220, 150)])
def test_back_to_a_temperature_already_preheated_waits_five_minutes(low: int, high: int) -> None:
    menu = [bake("a", low), bake("b", high), bake("c", low)]
    instance = retain(menu, cooks=EVERY_COOK, appliances={"four": 1})
    priority = [f"oven:{low}:light", "a:1", f"oven:{high}:light", "b:1", "c:1"]
    placements = generated(instance, priority)
    assert placements["c:2"].start - placements["b:2"].end == 5


def late_dish(name: str, temperature: int, preparation: int, cooking: int = 10) -> tuple[Recipe, int]:
    recipe = Recipe(
        name,
        2,
        (step(1, HANDS, preparation), step(2, ALONE, cooking, appliance="four", temperature=temperature)),
    )
    return recipe, 2


def test_the_dish_of_a_preheat_in_progress_passes_before_a_dish_at_another_temperature() -> None:
    menu = [late_dish("a", 200, preparation=3), late_dish("b", 150, preparation=3)]
    instance = retain(menu, cooks=(0,), appliances=KITCHEN)
    lit = replace(
        instance,
        steps=tuple(s for s in instance.steps if s.id != "oven:200:light"),
        links=tuple(link for link in instance.links if link.before != "oven:200:light"),
        pins=(Pin("oven:200:heat", None),),
    )
    placements = generated(lit, ["b:1", "a:1"])
    assert placements["a:2"].start == placements["oven:200:heat"].end == 5
    assert placements["b:2"].start > placements["a:2"].end


def preheated(menu: list[tuple[Recipe, int]], oven_places: int) -> Instance:
    """Le four déjà chaud : sans préchauffage, seule la règle entre deux plats voisins joue."""
    instance = retain(menu, cooks=EVERY_COOK, appliances={"four": oven_places})
    return replace(
        instance,
        steps=tuple(s for s in instance.steps if not s.id.startswith("oven:")),
        links=tuple(link for link in instance.links if not link.before.startswith("oven:")),
        dependencies=tuple(d for d in instance.dependencies if not d.before.startswith("oven:")),
    )


def test_a_dish_never_slips_in_less_than_five_minutes_before_a_far_one() -> None:
    menu = [late_dish("a", 220, preparation=15), late_dish("c", 150, preparation=3)]
    placements = generated(preheated(menu, oven_places=2), ["a:1", "c:1"])
    assert placements["a:2"].start == 15
    # c serait prêt à 3 : il finirait 2 minutes avant a.
    assert placements["c:2"].start == placements["a:2"].end + 5


def test_a_preheat_never_slips_between_two_dishes_at_another_temperature() -> None:
    twice = Recipe(
        "a",
        2,
        (
            step(1, HANDS, 2),
            step(2, ALONE, 10, appliance="four", temperature=200),
            step(3, HANDS, 5),
            step(4, ALONE, 10, appliance="four", temperature=200),
        ),
    )
    instance = retain([(twice, 2), late_dish("b", 150, preparation=40)], cooks=EVERY_COOK, appliances=KITCHEN)
    placements = generated(instance, ["oven:200:light", "a:1", "oven:150:light", "b:1"])
    # Libre dès la sortie de a:2, le four ne se règle à 150 °C qu'après a:4, à 200 °C.
    assert placements["oven:150:heat"].start >= placements["a:4"].end
    assert placements["b:2"].start == placements["b:1"].end


def test_a_dish_waits_five_minutes_after_a_far_one_even_behind_a_close_one() -> None:
    menu = [late_dish("a", 230, preparation=11), late_dish("b", 220, preparation=13), bake("c", 200)]
    placements = generated(preheated(menu, oven_places=3), ["a:1", "b:1", "c:1"])
    assert (placements["a:2"].end, placements["b:2"].end) == (21, 23)
    # b finit entre a et c, mais rien ne commence entre eux : c reste le voisin d'après de a.
    assert placements["c:2"].start == placements["a:2"].end + 5


def test_a_dish_starting_between_two_far_ones_does_not_separate_them_alone() -> None:
    menu = [
        late_dish("a", 230, preparation=11),
        late_dish("b", 210, preparation=16),
        late_dish("c", 200, preparation=12),
    ]
    placements = generated(preheated(menu, oven_places=4), ["a:1", "b:1", "c:1"])
    assert placements["b:2"].start == placements["a:2"].end
    assert placements["c:2"].start == placements["a:2"].end + 5


def test_a_dish_starting_as_the_far_one_ends_and_another_ending_after_it_separate_them() -> None:
    menu = [
        late_dish("a", 230, preparation=11),
        late_dish("d", 220, preparation=13),
        late_dish("b", 210, preparation=16),
        late_dish("c", 200, preparation=12),
    ]
    placements = generated(preheated(menu, oven_places=4), ["a:1", "d:1", "b:1", "c:1"])
    assert placements["b:2"].start == placements["a:2"].end == 21
    assert placements["c:2"].start == placements["d:2"].end == 23


def test_a_dish_starts_as_soon_as_a_dish_starting_before_it_separates_it_from_a_far_one() -> None:
    menu = [
        late_dish("a", 230, preparation=11),
        late_dish("d", 220, preparation=12),
        late_dish("b", 210, preparation=23),
        late_dish("c", 200, preparation=5, cooking=15),
    ]
    priority = ["b:1", "a:1", "d:1", "c:1", "a:2", "d:2", "b:2", "c:2"]
    placements = generated(preheated(menu, oven_places=4), priority)
    assert (placements["a:2"].end, placements["d:2"].end, placements["b:2"].start) == (21, 22, 23)
    # Aucune fin ne tombe à 24 : seul le début de b, plus une minute, propose ce début à c.
    assert placements["c:2"].start == 24


def test_a_long_plan_is_found_however_far_it_ends() -> None:
    steps = [step(1, ALONE, 1, appliance="four", temperature=150)]
    for index in range(1, 60):
        steps.append(step(len(steps) + 1, HANDS, 1))
        steps.append(step(len(steps) + 1, ALONE, 1, appliance="four", temperature=150 + 70 * (index % 2)))
    instance = retain([(Recipe("alternating", 2, tuple(steps)), 2)], cooks=EVERY_COOK, appliances=KITCHEN)
    placements = generated(instance)
    # Chaque plat attend 5 minutes le précédent : bien plus que la somme des durées.
    assert max(p.end for p in placements.values()) > sum(s.duration for s in instance.steps) + 120


def test_dishes_at_180_and_190_share_the_oven_but_not_180_and_200() -> None:
    close = retain([bake("a", 180), bake("b", 190)], cooks=EVERY_COOK, appliances=KITCHEN)
    placements = generated(close)
    assert placements["a:2"].start == placements["b:2"].start
    far = retain([bake("a", 180), bake("b", 200)], cooks=EVERY_COOK, appliances=KITCHEN)
    placements = generated(far)
    assert placements["b:2"].start == placements["a:2"].end + 5  # le préchauffage à 200 °C


@pytest.mark.parametrize(("oven_places", "together"), [(2, False), (3, True)])
def test_a_dish_for_four_takes_two_places(oven_places: int, together: bool) -> None:
    menu = [bake("a", 180, servings=4), bake("b", 180)]
    instance = retain(menu, cooks=EVERY_COOK, appliances={"four": oven_places})
    placements = generated(instance)
    assert (placements["a:2"].start == placements["b:2"].start) == together


@pytest.mark.parametrize(("cooks", "has_plan"), [((0,), False), ((0, 1), True)])
def test_a_block_waiting_for_a_step_that_waits_for_the_block_is_placed_with_it(
    cooks: tuple[int, ...], has_plan: bool
) -> None:
    pasta = Recipe(
        "pasta",
        2,
        (
            step(1, ALONE, 10, appliance="plaques"),
            step(2, HANDS, 4, depends_on=(1,)),  # la sauce, une fois les pâtes cuites
            step(3, HANDS, 3, chained=True, depends_on=(1,)),  # égoutte
            step(4, HANDS, 2, chained=True, depends_on=(2, 3)),  # mélange : enchaîné à « égoutte »
        ),
    )
    instance = retain([(pasta, 2)], cooks=cooks, appliances=KITCHEN)
    plan = generate(instance, in_menu_order(instance))
    assert (plan is not None) == has_plan
    if plan is not None:
        assert validate(plan) == []


def test_the_search_gives_up_beyond_its_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    instance = retain([(lasagna(), 4), (curry(), 4), (gratin(), 2)], cooks=(0, 1), appliances=KITCHEN)
    monkeypatch.setattr(generator, "ATTEMPTS_PER_STEP", 1)
    assert generate(instance, in_menu_order(instance)) is None
    monkeypatch.setattr(generator, "ATTEMPTS_PER_STEP", 10)
    assert generate(instance, in_menu_order(instance)) is not None


def test_the_attempts_are_charged_to_the_budget_that_bounds_them() -> None:
    instance = retain([(lasagna(), 4), (curry(), 4), (gratin(), 2)], cooks=(0, 1), appliances=KITCHEN)
    order = in_menu_order(instance)
    plan = generate(instance, order)
    budget = Budget(10**6)
    assert generate(instance, order, budget=budget) == plan
    spent = 10**6 - budget.left
    assert spent >= len(instance.steps)
    assert generate(instance, order, budget=Budget(spent)) == plan
    short = Budget(spent - 1)
    assert generate(instance, order, budget=short) is None
    assert short.left <= 0


def test_a_plan_that_holds_a_cook_past_the_limit_is_given_up_early() -> None:
    instance = retain([(lasagna(), 4), (curry(), 4), (gratin(), 2)], cooks=(0, 1), appliances=KITCHEN)
    order = in_menu_order(instance)
    plan = generate(instance, order)
    assert plan is not None
    leave = max(placement.end for placement in plan.placements if placement.cook is not None)
    assert generate(instance, order, leave_limit=leave) == plan
    whole, pruned = Budget(10**6), Budget(10**6)
    generate(instance, order, budget=whole)
    assert generate(instance, order, leave_limit=leave - 1, budget=pruned) is None
    assert pruned.left > whole.left


def test_a_start_given_up_leaves_no_minutes_on_its_cook() -> None:
    """Le geste qui lance la cuisson essaie le cuisinier 1 aux minutes 0 à 3, où le four est pris : à la
    minute 5, ce cuisinier n'a fait que sortir le premier plat et passe avant le cuisinier 0."""

    def exit_of(step_id: str) -> Step:
        return Step(f"{step_id}:exit", (step_id,), "exit_take_out", HANDS, 1, None, None, 0)

    steps = (
        Step("first", ("first",), None, HANDS, 5, None, None, 0),
        Step("oven", ("oven",), None, ALONE, 10, "four", 180, 1),
        exit_of("oven"),
        Step("launch", ("dish",), None, HANDS, 5, None, None, 0),
        Step("dish", ("dish",), None, ALONE, 3, "four", 180, 1),
        exit_of("dish"),
    )
    links = (
        Link("oven", "oven:exit", LinkKind.EXIT, 2),
        Link("launch", "dish", LinkKind.LAUNCH, 0),
        Link("dish", "dish:exit", LinkKind.EXIT, 2),
    )
    placements = generated(Instance(steps, links, (), cooks=(0, 1), appliances={"four": 1}, chain_gap=2))
    assert placements["first"].cook == 0 and placements["oven:exit"].cook == 1
    assert placements["launch"] == Placement("launch", 1, 5, 10)


def test_a_cycle_is_a_bug_not_a_missing_plan() -> None:
    steps = tuple(Step(name, ("r",), None, HANDS, 1, None, None, 0) for name in ("a", "b"))
    looping = (Dependency("a", "b"), Dependency("b", "a"))
    instance = Instance(steps, (), looping, cooks=(0,), appliances={}, chain_gap=2)
    with pytest.raises(RuntimeError):
        generate(instance, in_menu_order(instance))


def kitchen_for(instance: Instance, spare_places: int) -> dict[str, int]:
    needed = {"four": 1, "plaques": 1}
    for s in instance.steps:
        if s.appliance is not None:
            needed[s.appliance] = max(needed[s.appliance], s.places)
    return {appliance: places + spare_places for appliance, places in needed.items()}


@settings(max_examples=200, derandomize=True, deadline=None)
@given(menus(), st.integers(1, 3), st.integers(1, 5), st.integers(0, 1), st.randoms(use_true_random=False))
def test_every_plan_the_generator_returns_is_valid(
    menu: list[tuple[Recipe, int]], cook_count: int, chain_gap: int, spare_places: int, random: Random
) -> None:
    draft = retain(menu, cooks=tuple(range(cook_count)), appliances={}, chain_gap=chain_gap)
    instance = replace(draft, appliances=kitchen_for(draft, spare_places))
    priority = in_menu_order(instance)
    random.shuffle(priority)
    plan = generate(instance, priority)
    if plan is not None:
        assert validate(plan) == []
        assert generate(instance, priority) == plan


@settings(max_examples=200, derandomize=True, deadline=None)
@given(menus_with_gestures_before_waits(), st.integers(1, 3), st.integers(0, 1))
def test_every_plan_with_gestures_before_a_wait_is_valid(
    menu: list[tuple[Recipe, int]], cook_count: int, spare_places: int
) -> None:
    """Les gestes d'avant une attente lancent l'attente sans écart, comme le geste qui enfourne."""
    draft = retain(menu, cooks=tuple(range(cook_count)), appliances={})
    instance = replace(draft, appliances=kitchen_for(draft, spare_places))
    plan = generate(instance, in_menu_order(instance))
    if plan is not None:
        assert validate(plan) == []


@settings(max_examples=100, derandomize=True, deadline=None)
@given(menus())
def test_with_nothing_scarce_there_is_always_a_plan(menu: list[tuple[Recipe, int]]) -> None:
    draft = retain(menu, cooks=(0,), appliances={})
    instance = replace(
        draft,
        steps=tuple(replace(s, temperature=None) for s in draft.steps),
        cooks=tuple(range(len(draft.steps))),
        appliances={"four": 1000, "plaques": 1000},
    )
    plan = generate(instance, in_menu_order(instance))
    assert plan is not None
    assert validate(plan) == []


def test_an_empty_menu_gives_an_empty_plan() -> None:
    instance = retain([], cooks=(0,), appliances=KITCHEN)
    assert generate(instance, []) == Plan(instance, ())


def three_gestures(*pins: Pin) -> Instance:
    """Trois gestes de 10 minutes sans ordre, deux cuisiniers, et deux plats de 20 minutes pour un four
    d'une place. Un plat épinglé est déjà au four : le geste qui l'y a mis est fait, il sort du plan."""
    instance = retain(
        [
            (Recipe("a", 2, (step(1, HANDS, 10),)), 2),
            (Recipe("b", 2, (step(1, HANDS, 10),)), 2),
            (Recipe("c", 2, (step(1, HANDS, 10),)), 2),
            (Recipe("d", 2, (step(1, ALONE, 20, appliance="four"),)), 2),
            (Recipe("e", 2, (step(1, ALONE, 20, appliance="four"),)), 2),
        ],
        cooks=(0, 1),
        appliances={"four": 1},
    )
    launched = {f"{pin.step}:hands" for pin in pins}
    return replace(
        instance,
        steps=tuple(step for step in instance.steps if step.id not in launched),
        links=tuple(link for link in instance.links if link.before not in launched),
        pins=pins,
    )


def test_a_pinned_step_starts_now_with_its_cook_whatever_the_priority() -> None:
    instance = three_gestures(Pin("c:1", 1))
    placements = generated(instance, ["a:1", "b:1", "c:1", "d:1", "e:1"])
    assert placements["c:1"] == Placement("c:1", 1, 0, 10)
    assert {placements["a:1"].cook, placements["b:1"].cook} == {0}


def test_a_pinned_cooking_holds_its_appliance_from_now() -> None:
    instance = three_gestures(Pin("e:1", None))
    placements = generated(instance, ["d:1", "e:1", "a:1", "b:1", "c:1"])
    assert (placements["e:1"].start, placements["d:1"].start) == (0, 20)


def test_a_plan_for_one_cook_keeps_the_step_pinned_on_another() -> None:
    instance = three_gestures(Pin("c:1", 1))
    placements = generated(instance, restricted_to=frozenset({0}))
    assert placements["c:1"] == Placement("c:1", 1, 0, 10)
    assert {placements["a:1"].cook, placements["b:1"].cook} == {0}


def test_no_plan_when_a_pinned_step_cannot_start_now() -> None:
    instance = three_gestures(Pin("d:1", None), Pin("e:1", None))
    assert generate(instance, in_menu_order(instance)) is None
