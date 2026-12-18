"""Le calcul d'un plan depuis les entrées que lit le travailleur, jusqu'au plan qu'il pose."""

import json
import pickle
import signal
from collections.abc import Mapping, Sequence
from typing import Any, get_args
from uuid import UUID

import pytest
from _plan_recipes import ALONE, HANDS, WATCH, bake, curry, gratin, lasagna, step, two_pots

from popote_api.domain.plan import computation
from popote_api.domain.plan.bounds import bounds
from popote_api.domain.plan.computation import (
    ErrorCode,
    JobFailure,
    MissingDurations,
    MissingRecipes,
    check_before_queueing,
    compute,
    compute_within,
    plan_version,
)
from popote_api.domain.plan.exact import NoPlanReason
from popote_api.domain.plan.fingerprint import fingerprint, inputs_hash, plan_seed
from popote_api.domain.plan.fusion import merged_from
from popote_api.domain.plan.model import precedences
from popote_api.domain.plan.scaling import (
    MAX_PLAN_STEPS,
    ApplianceTooSmall,
    DependencyCycle,
    MissingAppliance,
    PlanTooBig,
    Recipe,
    RecipeStep,
    retain,
)
from popote_api.domain.plan.search import score, search
from popote_api.domain.plan.sentences import Sentence, bottleneck, instead_of

SESSION = UUID("00000000-0000-4000-8000-000000000001")
KITCHEN = {"four": 1, "plaques": 2}
LOAD_TYPES = {HANDS: "actif", WATCH: "bloquant", ALONE: "passif"}
POSED_KEYS = {"version", "chain_gap", "leave_min", "finish_min", "sequential_min", "steps", "phrases",
              "bottleneck", "bounds", "no_plan_reason"}  # fmt: skip


def read_step(recipe_step: RecipeStep) -> dict[str, Any]:
    """L'étape telle que `cuisiner_lit_les_entrees` la rend : un nombre JSON, entier quand il l'est."""
    minutes = recipe_step.minutes
    return {
        "rank": recipe_step.rank,
        "load_type": LOAD_TYPES[recipe_step.nature],
        "minutes": int(minutes) if minutes == int(minutes) else float(minutes),
        "scale_rule": recipe_step.scale_rule.value,
        "appliance": recipe_step.appliance,
        "temperature": recipe_step.temperature,
        "chained": recipe_step.chained,
        "depends_on": list(recipe_step.depends_on),
        "food": recipe_step.food,
        "gesture": recipe_step.gesture,
        "cut": recipe_step.cut,
        "text": "",
        "household_minutes": None,
        "hands_minutes": None if recipe_step.hands is None else int(recipe_step.hands),
    }


def inputs_of(
    menu: Sequence[tuple[Recipe, int]],
    *,
    cooks: Sequence[int] = (1, 2),
    appliances: Mapping[str, int] = KITCHEN,
) -> dict[str, Any]:
    return {
        "session_id": str(SESSION),
        "epoch": 0,
        "menu": [
            {
                "recipe_id": recipe.id,
                "servings": servings,
                "recipe": {
                    "yield_servings": recipe.servings,
                    "foods": {},
                    "steps": [read_step(s) for s in recipe.steps],
                },
            }
            for recipe, servings in menu
        ],
        "cooks": list(cooks),
        "appliances": dict(appliances),
    }


def roast(*, appliance: str) -> RecipeStep:
    return step(1, ALONE, 30, appliance=appliance)


def loop(rank: int, after: int) -> RecipeStep:
    return step(rank, HANDS, 3, depends_on=(after,))


def failure_of(inputs: dict[str, Any]) -> ErrorCode:
    with pytest.raises(JobFailure) as failure:
        compute(inputs)
    return failure.value.code


def test_the_plan_is_the_search_on_the_menu_the_session_retained() -> None:
    menu = [(lasagna(), 6), (curry(), 4)]
    instance = retain(menu, cooks=(1, 2), appliances=KITCHEN)
    version = fingerprint(instance)
    seed = plan_seed(SESSION, inputs_hash(version, None))
    result = search(instance, seed=seed)
    assert result.plan is not None

    posed = compute(inputs_of(menu))

    assert set(posed) == POSED_KEYS
    plan_score = score(result.plan)
    found = bottleneck(instance, result.plan, seed=seed)
    expected_bounds = bounds(result.plan.instance)
    assert posed["version"] == version
    assert (posed["leave_min"], posed["finish_min"]) == (plan_score.leave, plan_score.finish)
    assert posed["sequential_min"] == instead_of(result)
    assert posed["chain_gap"] == instance.chain_gap == 2
    assert posed["no_plan_reason"] is None
    assert posed["bounds"] == {
        "critical_path": expected_bounds.critical_path,
        "held_path": expected_bounds.held_path,
        "hands_per_cook": expected_bounds.hands_per_cook,
        "appliance_load": expected_bounds.appliance_load,
    }
    assert posed["bottleneck"] == (
        None
        if found is None
        else {"appliance": found.appliance, "places": found.places,
              "places_plus_one": found.places_plus_one, "gain_minutes": found.gain_minutes}
    )  # fmt: skip
    steps = {s.id: s for s in result.plan.instance.steps}
    links = {
        link.after: {"before": link.before, "kind": link.kind.value, "max_gap": link.max_gap}
        for link in result.plan.instance.links
    }
    assert links
    assert posed["steps"] == [
        {
            "id": placement.step,
            "recipe_ids": list(steps[placement.step].recipes),
            "label_code": steps[placement.step].label_code,
            "nature": steps[placement.step].nature.value,
            "appliance": steps[placement.step].appliance,
            "temperature": steps[placement.step].temperature,
            "food": steps[placement.step].food,
            "gesture": steps[placement.step].gesture,
            "cut": steps[placement.step].cut,
            "cook": placement.cook,
            "start": placement.start,
            "duration": placement.end - placement.start,
            "places": steps[placement.step].places,
            "link": links.get(placement.step),
            "depends_on": sorted(
                {before for before, after in precedences(result.plan.instance) if after == placement.step}
            ),
            "origin_step_ids": list(merged_from(placement.step)),
        }
        for placement in sorted(
            result.plan.placements, key=lambda p: (p.start, p.cook is None, p.cook or 0, p.step)
        )
    ]
    assert json.loads(json.dumps(posed)) == posed


def test_the_same_inputs_give_the_same_plan() -> None:
    inputs = inputs_of([(lasagna(), 4), (gratin(), 2), (curry(), 4)])
    assert compute(inputs) == compute(json.loads(json.dumps(inputs)))


def test_a_phrase_carries_its_code_and_its_fields() -> None:
    posed = compute(inputs_of([(lasagna(), 4), (curry(), 4)]))
    assert posed["phrases"] == [{"code": "shared_work", "cooks": [1, 2], "minutes": [26, 32]}]


def test_every_phrase_has_a_code() -> None:
    assert set(computation._PHRASE_CODES) == set(get_args(Sentence.__value__))


def test_a_missing_scale_rule_takes_the_default_of_its_nature() -> None:
    written = Recipe("soup", 2, (step(1, HANDS, 10), step(2, WATCH, 9), step(3, ALONE, 20)))
    inputs = inputs_of([(written, 6)])
    for read in inputs["menu"][0]["recipe"]["steps"]:
        read["scale_rule"] = None
    assert compute(inputs)["version"] == compute(inputs_of([(written, 6)]))["version"]


def test_a_step_of_unknown_nature_is_planned_as_a_gesture_that_holds_a_cook() -> None:
    """Une recette du foyer où l'on a répondu « je ne sais pas » : l'étape se planifie comme un geste des
    mains, plutôt que d'échouer à chaque demande de plan."""
    written = Recipe("gratin", 2, (step(1, HANDS, 10), step(2, ALONE, 20)))
    unknown = inputs_of([(written, 4)], cooks=(1,))
    hands = inputs_of([(written, 4)], cooks=(1,))
    for inputs in (unknown, hands):
        inputs["menu"][0]["recipe"]["steps"][0]["scale_rule"] = None
    unknown["menu"][0]["recipe"]["steps"][0]["load_type"] = None

    posed = compute(unknown)

    assert posed == compute(hands)
    assert {s["id"]: (s["nature"], s["cook"]) for s in posed["steps"]}["gratin:1"] == (HANDS, 1)


def test_a_decimal_duration_keeps_its_half_minute() -> None:
    """7,5 min pour 2, triplées : 22,5 qui s'arrondit à 23 ; lue en entier, elle donnerait 21 ou 24."""
    inputs = inputs_of([(Recipe("salad", 2, (step(1, HANDS, 1),)), 6)], cooks=(1,))
    inputs["menu"][0]["recipe"]["steps"][0]["minutes"] = 7.5
    assert compute(inputs)["steps"][0]["duration"] == 23


def test_a_household_duration_replaces_the_written_one_at_the_session_servings() -> None:
    """Le curry écrit pour 4, cuisiné pour 8 : l'émincé appris en 5 min dure 10 min ; l'autre étape garde la
    sienne, et la version change avec la durée."""
    written = inputs_of([(curry(), 8)])
    inputs = inputs_of([(curry(), 8)])
    inputs["menu"][0]["recipe"]["steps"][0]["household_minutes"] = 5

    durations = {step["id"]: step["duration"] for step in compute(inputs)["steps"]}

    assert (durations["curry:1"], durations["curry:2"]) == (10, 20)
    assert plan_version(inputs) != plan_version(written)


def test_a_menu_without_a_plan_says_why() -> None:
    """Un seul cuisinier ne peut pas égoutter deux casseroles à la fois."""
    posed = compute(inputs_of([(two_pots(), 2)], cooks=(1,)))
    assert posed | {"version": None} == {
        "version": None,
        "chain_gap": 2,
        "leave_min": None,
        "finish_min": None,
        "sequential_min": None,
        "steps": [],
        "phrases": [],
        "bottleneck": None,
        "bounds": None,
        "no_plan_reason": NoPlanReason.PROVED_IMPOSSIBLE.value,
    }


def test_a_menu_over_the_size_limit_is_too_big() -> None:
    long = Recipe("long", 2, tuple(step(rank, HANDS, 1) for rank in range(1, MAX_PLAN_STEPS + 2)))
    assert failure_of(inputs_of([(long, 2)])) is ErrorCode.TOO_BIG


@pytest.mark.parametrize(
    "menu",
    [
        pytest.param([(Recipe("roast", 2, (roast(appliance="vapeur"),)), 2)], id="appareil absent"),
        pytest.param([(Recipe("roast", 2, (roast(appliance="four"),)), 6)], id="four trop petit"),
        pytest.param([(Recipe("loop", 2, (loop(1, 2), loop(2, 1))), 2)], id="boucle"),
    ],
)
def test_a_menu_the_route_would_refuse_is_an_invalid_input(menu: list[tuple[Recipe, int]]) -> None:
    """La route refuse ces menus avant de mettre un travail en file ; lus à la même époque, ils sont faux."""
    assert failure_of(inputs_of(menu)) is ErrorCode.INVALID_INPUT


@pytest.mark.parametrize(
    ("path", "value"),
    [
        pytest.param(("recipe",), None, id="recette disparue"),
        pytest.param(("recipe", "yield_servings"), None, id="recette sans parts"),
        pytest.param(("recipe", "steps", 0, "minutes"), None, id="durée manquante"),
    ],
)
def test_a_recipe_the_plan_cannot_read_is_an_invalid_input(path: tuple[str | int, ...], value: None) -> None:
    inputs = inputs_of([(curry(), 4)])
    target: Any = inputs["menu"][0]
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    assert failure_of(inputs) is ErrorCode.INVALID_INPUT


@pytest.mark.parametrize(
    "inputs",
    [
        pytest.param(inputs_of([(curry(), 4)], cooks=()), id="aucun cuisinier"),
        pytest.param(inputs_of([]), id="menu vide"),
        pytest.param(inputs_of([(Recipe("empty", 2, ()), 2)]), id="aucune étape"),
    ],
)
def test_a_session_with_nothing_to_plan_is_an_invalid_input(inputs: dict[str, Any]) -> None:
    assert failure_of(inputs) is ErrorCode.INVALID_INPUT


def without_minutes(inputs: dict[str, Any], *ranks: int) -> dict[str, Any]:
    for read in inputs["menu"][0]["recipe"]["steps"]:
        if read["rank"] in ranks:
            read["minutes"] = None
    return inputs


def test_a_posed_step_names_the_steps_it_waits_for() -> None:
    """Le lancement du four, une dépendance, puis la sortie d'une cuisson : ce que la cuisine attend."""
    steps = {posed["id"]: posed for posed in compute(inputs_of([(lasagna(), 4)]))["steps"]}
    assert steps["oven:180:heat"]["depends_on"] == ["oven:180:light"]
    assert steps["lasagna:5"]["depends_on"] == ["lasagna:4", "oven:180:heat"]
    assert steps["lasagna:5:exit"]["depends_on"] == ["lasagna:5"]
    assert steps["lasagna:6"]["depends_on"] == ["lasagna:5:exit"]
    assert steps["lasagna:1"]["depends_on"] == []


def test_a_cook_does_the_gestures_written_before_a_wait_and_leaves_it_alone() -> None:
    """« Coupez les courgettes et enfournez 40 min » : les 10 minutes de gestes, doublées pour quatre,
    retiennent un cuisinier ; la cuisson commence à leur fin, sans lui. Les gestes viennent de l'étape de la
    recette : la cuisine en lit le texte."""
    tian = Recipe("tian", 2, (step(1, ALONE, 40, appliance="four", temperature=180, hands=10),))

    steps = {
        posed["id"]: posed
        for posed in compute(inputs_of([(tian, 4)], cooks=(1,), appliances={"four": 2}))["steps"]
    }

    gestures, baking = steps["tian:1:hands"], steps["tian:1"]
    assert (gestures["nature"], gestures["cook"], gestures["duration"]) == (HANDS, 1, 20)
    assert gestures["origin_step_ids"] == ["tian:1:hands"]
    assert (baking["cook"], baking["duration"], baking["start"]) == (None, 40, gestures["start"] + 20)
    assert baking["link"] == {"before": "tian:1:hands", "kind": "launch", "max_gap": 0}


def test_the_oven_lit_for_another_temperature_waits_for_the_dishes_before_it() -> None:
    """Un gratin à 150 °C et un hachis à 220 °C, four à deux places : la cuisine ne donne « Allumer le four »
    pour le second plat qu'une fois le premier cuit, et la carte dit le four et sa température."""
    menu = [(gratin(150), 2), bake("hachis", 220)]
    posed = compute(inputs_of(menu, appliances={"four": 2, "plaques": 2}))
    steps = {planned["id"]: planned for planned in posed["steps"]}
    lights = [planned for planned in posed["steps"] if planned["label_code"] == "light_oven"]
    first, second = sorted(lights, key=lambda light: light["start"])
    earlier = steps["gratin:4"] if first["temperature"] == 150 else steps["hachis:2"]

    assert {(light["appliance"], light["temperature"]) for light in lights} == {("four", 150), ("four", 220)}
    assert first["depends_on"] == []
    assert second["depends_on"] == [earlier["id"]]


def test_a_merged_step_keeps_the_steps_it_merged_and_the_next_ones_wait_for_it() -> None:
    """Un seul cuisinier émince en une fois les oignons des trois recettes (12 minutes au lieu de 16)."""
    onion = step(1, HANDS, 4, food="onion", gesture="slice", cut="thin")
    menu = [(Recipe(name, 2, (onion, step(2, HANDS, 3))), 2) for name in ("a", "b", "c")]

    steps = {posed["id"]: posed for posed in compute(inputs_of(menu, cooks=(1,)))["steps"]}

    merged = "fusion:a:1+b:1+c:1"
    assert steps[merged]["recipe_ids"] == ["a", "b", "c"]
    assert steps[merged]["origin_step_ids"] == ["a:1", "b:1", "c:1"]
    assert [steps[f"{name}:2"]["depends_on"] for name in ("a", "b", "c")] == [[merged]] * 3
    assert steps["a:2"]["origin_step_ids"] == ["a:2"]


def test_a_step_opening_with_meanwhile_is_given_during_the_cooking_before_it() -> None:
    """« Pendant ce temps, lavez puis coupez les tomates cerises en deux. » après les haricots qui cuisent :
    la cuisine donne les tomates sans attendre « Couper le feu »."""
    salad = Recipe("salad", 4, (step(1, ALONE, 8, appliance="plaques"), step(2, HANDS, 3), step(3, HANDS, 2)))
    inputs = inputs_of([(salad, 4)])
    texts = ("Faites cuire les haricots 8 minutes.", "Pendant ce temps, lavez puis coupez les tomates.", "")
    for read, text in zip(inputs["menu"][0]["recipe"]["steps"], texts, strict=True):
        read["text"] = text

    steps = {posed["id"]: posed for posed in compute(inputs)["steps"]}

    assert steps["salad:2"]["depends_on"] == []
    assert steps["salad:2"]["start"] < steps["salad:1:exit"]["start"]
    assert steps["salad:3"]["depends_on"] == ["salad:1:exit", "salad:2"]


def test_the_step_after_a_cooking_left_for_the_time_of_the_next_is_given_during_it() -> None:
    """« Enfournez le temps de réaliser l'étape 2. » : la cuisine dore le poulet pendant que les grenailles
    cuisent, et ce qui suit attend les deux."""
    chicken = Recipe(
        "chicken", 2, (step(1, ALONE, 25, appliance="four"), step(2, HANDS, 6), step(3, HANDS, 2))
    )
    inputs = inputs_of([(chicken, 2)])
    texts = ("Enfournez le temps de réaliser l'étape 2.", "Faites dorer le poulet côté peau.", "")
    for read, text in zip(inputs["menu"][0]["recipe"]["steps"], texts, strict=True):
        read["text"] = text

    steps = {posed["id"]: posed for posed in compute(inputs)["steps"]}

    assert steps["chicken:2"]["depends_on"] == []
    assert steps["chicken:3"]["depends_on"] == ["chicken:1:exit", "chicken:2"]


def written_menu(*texts: str) -> dict[str, Any]:
    """Une recette par texte, d'une étape « émincer » sans aliment dit (rien ne l'écrit en base), de 8 puis 4
    minutes, et une étape après elle ; les lignes de chaque recette ont l'oignon rouge et le poulet."""
    menu = [
        (
            Recipe(
                f"r{rank}", 2, (step(1, HANDS, 8 if rank == 0 else 4, gesture="émincer"), step(2, HANDS, 3))
            ),
            2,
        )
        for rank in range(len(texts))
    ]
    inputs = inputs_of(menu, cooks=(1,))
    for item, text in zip(inputs["menu"], texts, strict=True):
        item["recipe"]["foods"] = {"onion": "Oignon rouge, cru", "chicken": "Poulet, filet, cru"}
        item["recipe"]["steps"][0]["text"] = text
    return inputs


def test_criterion_28_the_food_and_the_cut_of_a_step_are_read_in_its_text() -> None:
    steps = {
        posed["id"]: posed
        for posed in compute(
            written_menu("Épluchez puis émincez finement les oignons rouges.", "Émincez l'oignon.")
        )["steps"]
    }
    merged = steps["fusion:r0:1+r1:1"]
    assert (merged["duration"], merged["food"], merged["gesture"]) == (10, "onion", "émincer")


@pytest.mark.parametrize(
    "texts",
    [
        ("Émincez les oignons en rondelles.", "Émincez les oignons en dés."),
        ("Émincez les oignons.", "Émincez le poulet."),
        ("Émincez les oignons et le poulet.", "Émincez les oignons et le poulet."),
    ],
)
def test_criterion_28_another_cut_or_food_does_not_merge(texts: tuple[str, str]) -> None:
    assert not any(posed["id"].startswith("fusion:") for posed in compute(written_menu(*texts))["steps"])


class TestPlanVersion:
    def test_it_is_the_version_the_computation_poses(self) -> None:
        inputs = inputs_of([(lasagna(), 4), (curry(), 2)])
        assert plan_version(inputs) == compute(inputs)["version"]

    def test_it_changes_with_a_recipe_corrected_since(self) -> None:
        inputs = inputs_of([(curry(), 4)])
        corrected = json.loads(json.dumps(inputs))
        corrected["menu"][0]["recipe"]["steps"][1]["minutes"] = 12
        assert plan_version(corrected) != plan_version(inputs)

    @pytest.mark.parametrize(
        ("path", "value"),
        [
            pytest.param(("recipe",), None, id="recette disparue"),
            pytest.param(("recipe", "yield_servings"), None, id="recette sans parts"),
            pytest.param(("recipe", "steps", 0, "minutes"), None, id="durée manquante"),
        ],
    )
    def test_inputs_no_computation_reads_have_none(self, path: tuple[str | int, ...], value: None) -> None:
        inputs = inputs_of([(curry(), 4)])
        target: Any = inputs["menu"][0]
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value
        assert plan_version(inputs) is None


class TestCheckBeforeQueueing:
    def test_a_menu_the_computation_can_plan_passes(self) -> None:
        check_before_queueing(inputs_of([(curry(), 4), (gratin(), 2)]))

    def test_steps_without_minutes_are_named_by_recipe_and_rank(self) -> None:
        inputs = inputs_of([(curry(), 4), (gratin(), 2)])
        for item in inputs["menu"]:
            item["recipe"]["steps"][-1]["minutes"] = None

        with pytest.raises(MissingDurations) as refusal:
            check_before_queueing(inputs)

        last = [(recipe.id, recipe.steps[-1].rank) for recipe in (curry(), gratin())]
        assert refusal.value.steps == tuple(last)

    def test_recipes_gone_from_the_base_are_named_before_any_other_refusal(self) -> None:
        long = Recipe("long", 2, tuple(step(rank, HANDS, 1) for rank in range(1, MAX_PLAN_STEPS + 2)))
        inputs = without_minutes(inputs_of([(curry(), 4), (long, 2), (gratin(), 2)]), 1)
        inputs["menu"][0]["recipe"] = None
        inputs["menu"][2]["recipe"] = None

        with pytest.raises(MissingRecipes) as refusal:
            check_before_queueing(inputs)

        assert refusal.value.recipe_ids == (curry().id, gratin().id)

    def test_a_menu_too_big_is_refused_before_its_missing_minutes(self) -> None:
        long = Recipe("long", 2, tuple(step(rank, HANDS, 1) for rank in range(1, MAX_PLAN_STEPS + 2)))
        with pytest.raises(PlanTooBig):
            check_before_queueing(without_minutes(inputs_of([(long, 2)]), 1))

    @pytest.mark.parametrize(
        ("menu", "refusal"),
        [
            pytest.param(
                [(Recipe("roast", 2, (roast(appliance="vapeur"),)), 2)], MissingAppliance, id="absent"
            ),
            pytest.param(
                [(Recipe("roast", 2, (roast(appliance="four"),)), 6)], ApplianceTooSmall, id="petit"
            ),
            pytest.param([(Recipe("loop", 2, (loop(1, 2), loop(2, 1))), 2)], DependencyCycle, id="boucle"),
        ],
    )
    def test_a_menu_no_plan_can_hold_is_refused_whatever_minutes_it_misses(
        self, menu: list[tuple[Recipe, int]], refusal: type[Exception]
    ) -> None:
        with pytest.raises(refusal):
            check_before_queueing(without_minutes(inputs_of(menu), 1))

    @pytest.mark.parametrize(
        ("path", "value"),
        [
            pytest.param(("recipe", "yield_servings"), None, id="recette sans parts"),
        ],
    )
    def test_inputs_the_computation_cannot_read_pass_to_fail_as_its_job(
        self, path: tuple[str | int, ...], value: None
    ) -> None:
        inputs = without_minutes(inputs_of([(curry(), 4)]), 2)
        target: Any = inputs["menu"][0]
        for key in path[:-1]:
            target = target[key]
        target[path[-1]] = value

        check_before_queueing(inputs)
        assert failure_of(inputs) is ErrorCode.INVALID_INPUT


def test_a_computation_past_its_time_stops_as_too_long() -> None:
    """La garde tient dans le processus du calcul : elle l'arrête sans tuer le processus."""
    heavy = [(Recipe(f"r{index}", 2, tuple(step(rank, HANDS, 2 + rank % 5) for rank in range(1, 31))), 2)
             for index in range(4)]  # fmt: skip
    handler = signal.getsignal(signal.SIGALRM)

    with pytest.raises(JobFailure) as failure:
        compute_within(compute, inputs_of(heavy, cooks=(1, 2, 3)), 0.05)

    assert failure.value.code is ErrorCode.TOO_LONG
    assert signal.getsignal(signal.SIGALRM) is handler
    assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)


def test_a_computation_in_time_leaves_no_timer_behind() -> None:
    handler = signal.getsignal(signal.SIGALRM)
    assert compute_within(compute, inputs_of([(curry(), 4)]), 60) == compute(inputs_of([(curry(), 4)]))
    assert signal.getsignal(signal.SIGALRM) is handler
    assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)


def test_a_failure_crosses_the_process_boundary() -> None:
    """Le travailleur reçoit l'échec par `pickle`, depuis le processus du calcul."""
    failure = pickle.loads(pickle.dumps(JobFailure(ErrorCode.TOO_BIG)))  # noqa: S301 : notre propre objet
    assert failure.code is ErrorCode.TOO_BIG
