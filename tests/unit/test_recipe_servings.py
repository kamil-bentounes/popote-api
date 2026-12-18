"""Une recette à l'échelle des parts choisies : quantités, durées, trois temps (spec Cuisiner § 4.3)."""

from decimal import Decimal
from fractions import Fraction

import pytest

from popote_api.domain.recipes.durations import ScaleRule, StepNature
from popote_api.domain.recipes.servings import (
    SheetStep,
    Times,
    recipe_times,
    scale_factor,
    scaled_quantity,
    step_minutes,
)

HANDS = StepNature.HANDS
WATCH = StepNature.WATCH
ALONE = StepNature.ALONE


def step(
    rank: int,
    nature: StepNature | None,
    minutes: int | None,
    depends_on: tuple[int, ...] = (),
    scale_rule: ScaleRule | None = None,
    verb: str | None = None,
    appliance: str | None = None,
    hands: int | None = None,
    meanwhile: bool = False,
) -> SheetStep:
    return SheetStep(
        rank=rank,
        nature=nature,
        minutes=None if minutes is None else Decimal(minutes),
        scale_rule=scale_rule,
        depends_on=depends_on,
        verb=verb,
        appliance=appliance,
        hands_minutes=None if hands is None else Decimal(hands),
        meanwhile=meanwhile,
    )


def preheat(rank: int, minutes: int, depends_on: tuple[int, ...] = ()) -> SheetStep:
    return step(rank, ALONE, minutes, depends_on, verb="préchauffer", appliance="four")


def bake(rank: int, minutes: int) -> SheetStep:
    return step(rank, ALONE, minutes, verb="cuire", appliance="four")


def test_six_servings_of_a_recipe_written_for_four_multiply_quantities_by_one_and_a_half() -> None:
    factor = scale_factor(servings=6, recipe_servings=4)  # critère 4
    assert factor == Fraction(3, 2)
    assert scaled_quantity(Decimal(200), factor) == Decimal(300)
    assert scaled_quantity(Decimal("0.5"), factor) == Decimal("0.75")


def test_a_scaled_quantity_is_rounded_to_the_hundredth() -> None:
    assert scaled_quantity(Decimal(1), Fraction(1, 3)) == Decimal("0.33")
    assert scaled_quantity(Decimal(1), Fraction(2, 3)) == Decimal("0.67")
    assert scaled_quantity(Decimal("0.005"), Fraction(1)) == Decimal("0.01")


@pytest.mark.parametrize(("servings", "recipe_servings"), [(0, 4), (4, 0), (-1, 4)])
def test_a_factor_needs_positive_servings(servings: int, recipe_servings: int) -> None:
    with pytest.raises(ValueError, match="servings"):
        scale_factor(servings=servings, recipe_servings=recipe_servings)


@pytest.mark.parametrize(
    ("nature", "rule", "factor", "expected"),
    [
        (HANDS, None, Fraction(2), 20),  # « tes gestes » suit la quantité
        (WATCH, None, Fraction(4), 20),  # « à surveiller » suit un peu : √4
        (ALONE, None, Fraction(3), 10),  # « sans toi » ne bouge pas
        (ALONE, ScaleRule.LINEAR, Fraction(2), 20),  # la règle dite prime sur celle de la nature
        (None, ScaleRule.SQRT, Fraction(4), 20),
        (None, None, Fraction(1), 10),  # sans règle, la durée écrite vaut pour les parts écrites
        (None, None, Fraction(2), None),  # mais ne se met pas à l'échelle
    ],
)
def test_step_minutes_follow_the_rule_of_the_step(
    nature: StepNature | None, rule: ScaleRule | None, factor: Fraction, expected: int | None
) -> None:
    assert step_minutes(step(1, nature, 10, scale_rule=rule), factor) == expected


def test_a_step_without_duration_has_no_minutes() -> None:
    assert step_minutes(step(1, HANDS, None), Fraction(1)) is None


def test_for_you_sums_hands_and_watch_while_in_all_lets_what_cooks_alone_overlap() -> None:
    steps = [
        step(1, HANDS, 10),  # émince
        step(2, ALONE, 30, depends_on=(1,)),  # au four
        step(3, WATCH, 5, depends_on=(1,)),  # la sauce, pendant la cuisson
        step(4, HANDS, 2, depends_on=(2, 3)),  # nappe
    ]
    assert recipe_times(steps, Fraction(1)) == Times(for_you=17, in_all=42)


def test_without_dependencies_each_step_waits_for_the_one_before() -> None:
    steps = [step(1, HANDS, 10), step(2, ALONE, 30), step(3, HANDS, 5)]
    assert recipe_times(steps, Fraction(1)) == Times(for_you=15, in_all=45)


def test_one_cook_never_does_two_gestures_at_once() -> None:
    steps = [step(1, HANDS, 10), step(2, HANDS, 5, depends_on=(1,)), step(3, WATCH, 8, depends_on=(1,))]
    assert recipe_times(steps, Fraction(1)) == Times(for_you=23, in_all=23)


def test_the_cook_takes_the_step_that_can_start_soonest_then_the_recipe_order() -> None:
    steps = [
        step(1, HANDS, 5),
        step(2, HANDS, 4, depends_on=(3,)),  # écrite avant, elle attend la fin de la cuisson
        step(3, ALONE, 20, depends_on=(1,)),
        step(4, HANDS, 3, depends_on=(1,)),  # se fait pendant la cuisson
    ]
    assert recipe_times(steps, Fraction(1)) == Times(for_you=12, in_all=29)


def test_the_three_times_are_at_the_scale_of_the_chosen_servings() -> None:
    steps = [step(1, HANDS, 10), step(2, WATCH, 10), step(3, ALONE, 30)]
    assert recipe_times(steps, Fraction(4)) == Times(for_you=50, in_all=80)


def test_an_unknown_duration_of_a_step_that_cooks_alone_only_hides_in_all() -> None:
    steps = [step(1, HANDS, 10), step(2, ALONE, None)]
    assert recipe_times(steps, Fraction(1)) == Times(for_you=10, in_all=None)


def test_an_unknown_duration_of_a_gesture_hides_both_times() -> None:
    steps = [step(1, HANDS, None), step(2, ALONE, 30)]
    assert recipe_times(steps, Fraction(1)) == Times(for_you=None, in_all=None)


def test_an_unknown_nature_hides_both_times() -> None:
    steps = [step(1, HANDS, 10), step(2, None, 30)]
    assert recipe_times(steps, Fraction(1)) == Times(for_you=None, in_all=None)


def test_a_recipe_where_everything_cooks_alone_has_no_time_for_you() -> None:
    # Aucune étape ne prend le cuisinier : « 0 min pour toi » ne se croit pas, comme dans la liste (0721).
    steps = [step(1, ALONE, 60), step(2, ALONE, 12)]
    assert recipe_times(steps, Fraction(1)) == Times(for_you=None, in_all=72)


def test_the_gestures_before_a_step_left_alone_are_for_you_and_come_before_the_wait() -> None:
    """« Coupez, mettez au plat, enfournez 40 min » : 6 min pour toi, puis 40 sans toi (verif-banc)."""
    gratin = [step(1, ALONE, 40, appliance="four", hands=6)]

    assert recipe_times(gratin, Fraction(1)) == Times(for_you=6, in_all=46)
    assert recipe_times(gratin, Fraction(2)) == Times(for_you=12, in_all=52)


def test_the_cook_is_free_once_the_gestures_of_a_step_left_alone_are_done() -> None:
    steps = [
        step(1, HANDS, 4),
        step(2, ALONE, 20, depends_on=(1,), hands=6),  # gestes de 4 à 10, au four jusqu'à 30
        step(3, HANDS, 10, depends_on=(1,)),  # pendant la cuisson, de 10 à 20
    ]
    assert recipe_times(steps, Fraction(1)) == Times(for_you=20, in_all=30)


def test_the_gestures_of_a_step_whose_wait_is_unknown_are_still_for_you() -> None:
    assert recipe_times([step(1, ALONE, None, hands=6)], Fraction(1)) == Times(for_you=6, in_all=None)


def test_a_dependency_cycle_hides_in_all() -> None:
    steps = [step(1, HANDS, 10, depends_on=(2,)), step(2, HANDS, 5, depends_on=(1,))]
    assert recipe_times(steps, Fraction(1)) == Times(for_you=15, in_all=None)


def test_a_recipe_without_steps_has_no_times() -> None:
    assert recipe_times([], Fraction(1)) == Times(for_you=None, in_all=None)


@pytest.mark.parametrize("minutes", [10, None])
def test_a_dependency_on_a_step_outside_the_recipe_is_a_programming_error(minutes: int | None) -> None:
    with pytest.raises(ValueError, match="rank 9"):
        recipe_times([step(1, HANDS, minutes, depends_on=(9,))], Fraction(1))


def test_the_gestures_written_after_a_preheat_are_done_while_the_oven_heats() -> None:
    # Quiche lorraine : le four chauffe pendant qu'on prépare l'appareil, la cuisson attend les deux.
    steps = [preheat(1, 12), step(2, HANDS, 10), step(3, HANDS, 7), bake(4, 48)]
    assert recipe_times(steps, Fraction(1)) == Times(for_you=17, in_all=65)


def test_the_first_step_using_the_preheated_oven_waits_until_it_is_hot() -> None:
    steps = [preheat(1, 15), step(2, HANDS, 5), bake(3, 30)]
    assert recipe_times(steps, Fraction(1)) == Times(for_you=5, in_all=45)


def test_a_preheat_written_mid_recipe_waits_for_the_step_before_it_only() -> None:
    # Le four s'allume après l'émincé ; le mélange se fait pendant qu'il chauffe.
    steps = [step(1, HANDS, 10), preheat(2, 12), step(3, HANDS, 5), bake(4, 20)]
    assert recipe_times(steps, Fraction(1)) == Times(for_you=15, in_all=42)


def test_a_preheat_no_step_uses_does_not_hold_up_the_recipe() -> None:
    steps = [preheat(1, 12), step(2, HANDS, 5), step(3, ALONE, 30, verb="cuire", appliance="plaques")]
    assert recipe_times(steps, Fraction(1)) == Times(for_you=5, in_all=35)


def test_the_dependencies_of_a_step_prevail_over_the_preheat_rule() -> None:
    steps = [preheat(1, 12), step(2, HANDS, 5, depends_on=(1,)), bake(3, 20)]
    assert recipe_times(steps, Fraction(1)) == Times(for_you=5, in_all=37)


def test_heating_an_appliance_with_another_verb_still_holds_up_what_follows() -> None:
    # « Faire chauffer le lait » se verse ensuite : seule l'attente du four se passe à préparer.
    steps = [
        step(1, ALONE, 3, verb="faire chauffer", appliance="poele"),
        step(2, HANDS, 2),
        step(3, WATCH, 5, verb="faire revenir", appliance="poele"),
    ]
    assert recipe_times(steps, Fraction(1)) == Times(for_you=7, in_all=10)


def test_a_step_written_meanwhile_is_done_during_the_step_before_it() -> None:
    """« Laissez mijoter 30 min. » puis « Pendant ce temps, râpez le fromage. » : le fromage se râpe pendant
    que ça mijote, et le service attend les deux (le plan le fait déjà, la fiche comptait 42 min)."""
    steps = [
        step(1, HANDS, 5),
        step(2, ALONE, 30),
        step(3, HANDS, 4, meanwhile=True),
        step(4, HANDS, 3),
    ]
    assert recipe_times(steps, Fraction(1)) == Times(for_you=12, in_all=38)


def test_the_steps_written_meanwhile_one_after_the_other_all_wait_what_the_first_one_waited() -> None:
    steps = [
        step(1, HANDS, 5),
        step(2, ALONE, 30),
        step(3, HANDS, 20, meanwhile=True),
        step(4, HANDS, 20, meanwhile=True),
        step(5, HANDS, 3),
    ]
    assert recipe_times(steps, Fraction(1)) == Times(for_you=48, in_all=48)


def test_a_step_written_meanwhile_does_not_wait_for_the_preheated_oven() -> None:
    # Le gratin cuit au four préchauffé ; la salade se lave pendant, sans attendre que le four chauffe.
    steps = [preheat(1, 15), bake(2, 30), step(3, HANDS, 5, meanwhile=True), step(4, HANDS, 2)]
    assert recipe_times(steps, Fraction(1)) == Times(for_you=7, in_all=47)


def test_a_meanwhile_step_keeps_the_default_arc_a_kept_recipe_writes_but_not_another_arc() -> None:
    """Une recette gardée écrit la chaîne par défaut en arcs, comme le plan les lit : l'arc vers l'étape
    d'avant ne retient pas l'étape « pendant ce temps » ; un arc vers une autre étape, si."""
    chained = [
        step(1, HANDS, 5),
        step(2, ALONE, 30, depends_on=(1,)),
        step(3, HANDS, 4, depends_on=(2,), meanwhile=True),
        step(4, HANDS, 3, depends_on=(3,)),
    ]
    elsewhere = [
        step(1, HANDS, 5),
        step(2, ALONE, 30, depends_on=(1,)),
        step(3, HANDS, 4, depends_on=(1, 2), meanwhile=True),
        step(4, HANDS, 3, depends_on=(3,)),
    ]
    assert recipe_times(chained, Fraction(1)).in_all == 38
    assert recipe_times(elsewhere, Fraction(1)).in_all == 42


def test_the_first_step_is_never_written_meanwhile() -> None:
    steps = [step(1, HANDS, 5, meanwhile=True), step(2, ALONE, 30)]
    assert recipe_times(steps, Fraction(1)) == Times(for_you=5, in_all=35)
