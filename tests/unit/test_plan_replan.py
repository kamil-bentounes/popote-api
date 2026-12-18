"""Le recalcul du plan en cours de cuisine (spec Cuisiner § 10.3, tâche S13) : il replanifie ce qui reste,
à partir de maintenant, les étapes en cours gardées où la cuisine les a."""

import json
from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from _plan_recipes import ALONE, HANDS, bake, curry, gratin, lasagna, step
from test_plan_computation import SESSION, inputs_of

from popote_api.domain.plan.computation import ErrorCode, JobFailure, compute
from popote_api.domain.plan.model import Pin
from popote_api.domain.plan.replan import compute_replan, residual
from popote_api.domain.plan.scaling import MAX_PLAN_STEPS, Recipe, retain

KITCHEN = {"four": 1, "plaques": 2}
MENU = [(lasagna(), 4), (curry(), 4), (gratin(), 2)]


def first_plan(menu: Sequence[tuple[Recipe, int]] = MENU) -> dict[str, Any]:
    return compute(inputs_of(menu, cooks=(1, 2), appliances=KITCHEN))


def remaining_of(
    posed: Mapping[str, Any],
    *,
    finished: Sequence[str] = (),
    under_way: Mapping[str, tuple[int | None, int]] | None = None,
    cooks: Sequence[int] = (1, 2),
    appliances: Mapping[str, int] = KITCHEN,
) -> dict[str, Any]:
    """Les entrées du recalcul telles que la base les lit : les étapes du plan posé qui ne sont pas finies,
    `under_way` celles en cours (cuisinier, minutes restantes)."""
    under_way = under_way or {}
    return {
        "session_id": str(SESSION),
        "previous_version": posed["version"],
        "chain_gap": posed["chain_gap"],
        "cooks": list(cooks),
        "appliances": dict(appliances),
        "steps": [
            {
                "id": planned["id"],
                "recipe_ids": planned["recipe_ids"],
                "label_code": planned["label_code"],
                "nature": planned["nature"],
                "duration": planned["duration"],
                "appliance": planned["appliance"],
                "temperature": planned["temperature"],
                "places": planned["places"],
                "link": planned["link"],
                "depends_on": planned["depends_on"],
                "cook": under_way[planned["id"]][0] if planned["id"] in under_way else planned["cook"],
                "start": planned["start"],
                "remaining": under_way[planned["id"]][1] if planned["id"] in under_way else None,
            }
            for planned in posed["steps"]
            if planned["id"] not in finished
        ],
    }


def placed(posed: Mapping[str, Any]) -> dict[str, tuple[int | None, int, int]]:
    """Chaque étape posée : son cuisinier, son début et sa durée."""
    return {s["id"]: (s["cook"], s["start"], s["duration"]) for s in posed["steps"]}


def next_cards(posed: Mapping[str, Any]) -> dict[int, list[str]]:
    """Les deux prochaines cartes de chaque cuisinier."""
    cards: dict[int, list[str]] = {}
    for planned in posed["steps"]:
        if planned["cook"] is not None:
            cards.setdefault(planned["cook"], []).append(planned["id"])
    return {cook: ids[:2] for cook, ids in cards.items()}


def test_with_nothing_done_the_replan_keeps_the_order_and_the_cooks() -> None:
    posed = first_plan()

    replanned = compute_replan(remaining_of(posed))

    assert placed(replanned) == placed(posed)


def test_with_nothing_done_what_remains_is_the_menu_under_the_same_constraints() -> None:
    menu = [(curry(), 4), (gratin(), 2)]
    first = retain(menu, cooks=(1, 2), appliances=KITCHEN)

    instance, _ = residual(remaining_of(first_plan(menu)))

    assert set(instance.links) == set(first.links)
    assert set(instance.dependencies) == set(first.dependencies)
    assert {s.id: (s.duration, s.places) for s in instance.steps} == {
        s.id: (s.duration, s.places) for s in first.steps
    }


def test_a_step_under_way_stays_now_with_its_cook_for_what_it_has_left() -> None:
    posed = first_plan()
    late = next(s for s in reversed(posed["steps"]) if s["nature"] == "hands" and s["start"] > 0)
    before = [s["id"] for s in posed["steps"] if s["start"] < late["start"]]
    other_cook = 3 - late["cook"]

    replanned = placed(
        compute_replan(remaining_of(posed, finished=before, under_way={late["id"]: (other_cook, 2)}))
    )

    assert replanned[late["id"]] == (other_cook, 0, 2)


def test_a_cooking_under_way_keeps_its_exit_within_the_gap() -> None:
    posed = first_plan([(curry(), 4)])
    simmer = next(s for s in posed["steps"] if s["nature"] == "alone" and s["appliance"] == "plaques")
    exit_step = next(s for s in posed["steps"] if (s["link"] or {}).get("before") == simmer["id"])
    done = [s["id"] for s in posed["steps"] if s["start"] < simmer["start"]]

    inputs = remaining_of(posed, finished=done, under_way={simmer["id"]: (None, 5)})
    replanned = placed(compute_replan(inputs))

    assert replanned[simmer["id"]] == (None, 0, 5)
    assert 5 <= replanned[exit_step["id"]][1] <= 5 + posed["chain_gap"]


def test_a_cooking_under_way_whose_exit_is_no_longer_to_do_stays_in_the_plan() -> None:
    posed = first_plan([(curry(), 4)])
    simmer = next(s for s in posed["steps"] if s["nature"] == "alone" and s["appliance"] == "plaques")
    exit_step = next(s for s in posed["steps"] if (s["link"] or {}).get("before") == simmer["id"])
    done = [s["id"] for s in posed["steps"] if s["start"] < simmer["start"]] + [exit_step["id"]]

    replanned = placed(
        compute_replan(remaining_of(posed, finished=done, under_way={simmer["id"]: (None, 5)}))
    )

    assert replanned[simmer["id"]] == (None, 0, 5)


def test_a_cooking_not_started_whose_exit_is_no_longer_to_do_is_an_invalid_input() -> None:
    posed = first_plan([(curry(), 4)])
    simmer = next(s for s in posed["steps"] if s["nature"] == "alone" and s["appliance"] == "plaques")
    exit_step = next(s for s in posed["steps"] if (s["link"] or {}).get("before") == simmer["id"])

    with pytest.raises(JobFailure) as failure:
        compute_replan(remaining_of(posed, finished=[exit_step["id"]]))

    assert failure.value.code is ErrorCode.INVALID_INPUT


def test_finished_steps_leave_the_plan_and_free_what_waited_for_them() -> None:
    posed = first_plan([(Recipe("salad", 2, (step(1, HANDS, 10), step(2, HANDS, 5))), 2)])

    replanned = placed(compute_replan(remaining_of(posed, finished=["salad:1"], cooks=(1,))))

    assert replanned == {"salad:2": (1, 0, 5)}


def test_the_steps_of_a_cook_who_left_go_to_those_who_stayed() -> None:
    posed = first_plan()
    held = next(s for s in posed["steps"] if s["cook"] == 2)

    replanned = compute_replan(remaining_of(posed, cooks=(1,), under_way={held["id"]: (2, 3)}))

    cooks = {cook for cook, _, _ in placed(replanned).values()}
    assert cooks == {1, None}
    assert placed(replanned)[held["id"]][2] == held["duration"]


def test_a_step_three_minutes_longer_moves_none_of_the_next_cards() -> None:
    # sans le gratin : la première carte serait le geste qui le met au four, et ce geste en retard retarde
    # forcément les cartes qui suivent la cuisson
    posed = first_plan([(lasagna(), 4), (curry(), 4)])
    late = next(s for s in posed["steps"] if s["cook"] == 1 and s["start"] == 0)

    replanned = compute_replan(remaining_of(posed, under_way={late["id"]: (1, late["duration"] + 3)}))

    assert placed(replanned)[late["id"]] == (1, 0, late["duration"] + 3)
    assert next_cards(replanned) == next_cards(posed)


def test_the_replan_is_the_same_for_the_same_remains_and_has_its_own_version() -> None:
    posed = first_plan()
    inputs = remaining_of(posed, finished=[posed["steps"][0]["id"]])

    replanned = compute_replan(inputs)

    assert replanned == compute_replan(json.loads(json.dumps(inputs)))
    assert replanned["version"] != posed["version"]


def test_two_replans_of_the_same_remains_that_find_two_plans_have_two_versions() -> None:
    """La base garde un plan par version : deux recalculs des mêmes restes, partis de plans différents,
    trouvent deux plans, qui ne peuvent pas porter la même."""
    inputs = remaining_of(first_plan())
    swapped = inputs | {"steps": [s | {"cook": 3 - s["cook"]} if s["cook"] else s for s in inputs["steps"]]}

    kept, other = compute_replan(inputs), compute_replan(swapped)

    assert placed(kept) != placed(other)
    assert kept["version"] != other["version"]


def test_the_residual_never_merges_and_pins_only_the_steps_of_present_cooks() -> None:
    soup = Recipe("soup", 2, (step(1, HANDS, 8, food="onion", gesture="slice"),))
    posed = first_plan([(lasagna(), 4), (soup, 2)])
    inputs = remaining_of(posed, cooks=(1,), under_way={"soup:1": (1, 4), "lasagna:2": (2, 3)})

    instance, previous = residual(inputs)

    assert all(s.food is None and s.gesture is None and s.cut is None for s in instance.steps)
    assert instance.pins == (Pin("soup:1", 1),)
    assert {p.step: p.cook for p in previous.placements} == {s["id"]: s["cook"] for s in inputs["steps"]}


def test_the_residual_leaves_the_order_of_the_oven_to_the_replan() -> None:
    """Le plan posé fait attendre l'allumage du four pour le second plat après le premier, à une autre
    température : le recalcul choisit de nouveau quel plat passe d'abord."""
    posed = first_plan([(gratin(150), 2), bake("hachis", 220)])
    lights = [planned for planned in posed["steps"] if planned["label_code"] == "light_oven"]
    assert any(light["depends_on"] for light in lights)

    instance, _ = residual(remaining_of(posed))

    assert not [d for d in instance.dependencies if d.after in {light["id"] for light in lights}]


def test_a_step_under_way_while_a_step_before_it_is_not_finished_is_an_invalid_input() -> None:
    posed = first_plan([(curry(), 4)])
    second = posed["steps"][1]
    assert second["depends_on"]

    with pytest.raises(JobFailure) as failure:
        compute_replan(remaining_of(posed, under_way={second["id"]: (1, 4)}))

    assert failure.value.code is ErrorCode.INVALID_INPUT


def test_no_plan_for_what_remains_leaves_the_plan_as_it_is() -> None:
    posed = first_plan([(Recipe("roast", 2, (step(1, ALONE, 30, appliance="four"),)), 2)])
    roast = posed["steps"][0]["id"]

    with pytest.raises(JobFailure) as failure:
        compute_replan(remaining_of(posed, under_way={roast: (None, 10)}, appliances={"plaques": 2}))

    assert failure.value.code is ErrorCode.NO_PLAN


def test_a_cooking_launched_by_a_step_under_way_waits_for_the_oven_rather_than_fail() -> None:
    """verif-banc T3-16 : l'épluchage, en cours, finit avant que le four, pas encore allumé, soit chaud ; la
    cuisson qu'il lance attend le four, et le cuisinier resté seul a un plan."""
    peel_then_bake = Recipe(
        "gratin", 2, (step(1, HANDS, 6), step(2, ALONE, 3, appliance="four", temperature=200))
    )
    posed = first_plan([(peel_then_bake, 2)])
    peeler = placed(posed)["gratin:1"][0]
    assert {s["id"]: s["link"]["kind"] for s in posed["steps"] if s["link"]}["gratin:2"] == "launch"

    for cooks in ((1, 2), (peeler,)):
        inputs = remaining_of(posed, under_way={"gratin:1": (peeler, 5)}, cooks=cooks)
        replanned = placed(compute_replan(inputs))

        assert replanned["gratin:1"] == (peeler, 0, 5)
        heat = replanned["oven:200:heat"]
        assert replanned["gratin:2"][1] == heat[1] + heat[2]


def test_a_replan_too_big_fails_as_the_first_plan_does() -> None:
    inputs = remaining_of(first_plan([(Recipe("salad", 2, (step(1, HANDS, 1),)), 2)]))
    inputs["steps"] = [inputs["steps"][0] | {"id": f"salad:{rank}"} for rank in range(MAX_PLAN_STEPS + 1)]

    with pytest.raises(JobFailure) as failure:
        compute_replan(inputs)

    assert failure.value.code is ErrorCode.TOO_BIG


@pytest.mark.parametrize("minutes", [0, -1])
def test_a_step_without_minutes_left_is_an_invalid_input(minutes: int) -> None:
    posed = first_plan([(curry(), 4)])

    with pytest.raises(JobFailure) as failure:
        compute_replan(remaining_of(posed, under_way={posed["steps"][0]["id"]: (1, minutes)}))

    assert failure.value.code is ErrorCode.INVALID_INPUT
