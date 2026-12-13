"""Ce que les sessions apprennent des durées (spec § 4.5, K-C9 ; critère 30 ; S12b, A25).

Chaque « Fait » d'une étape de recette à tes gestes ou à surveiller est une mesure : du moment où la carte
est donnée au « Fait », sans les pauses, rapportée au facteur de la session. Une mesure prise hors ligne est
gardée mais écartée ; une étape « sans toi » ne s'apprend jamais, même sortie en retard. À partir de trois
mesures retenues (une mesure sous le quart ou au-delà du quadruple du prévu est écartée), leur médiane ramenée
aux parts écrites devient la durée du foyer pour cette étape ; le plan la lit, la recette écrite ne change
pas.
Données inventées ; un foyer neuf par cas.
"""

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from _fabrique import Fabrique
from _plan import add_step, add_to_menu, ready_session
from test_failed_step import failed
from test_kitchen_cards import STARTED_AT
from test_offline_gestures import offline
from test_plan_current_http import add_cook
from test_step_done import call, done
from test_step_undone import undo
from test_timer_gestures import gesture

from popote_api.domain.plan.computation import compute
from popote_api.domain.recipes.durations import Sample, ScaleRule, learned_duration

pytestmark = pytest.mark.integration

WRITTEN_SERVINGS = 2
CHOP, SIMMER, BAKE, SEASON = 1, 2, 3, 4


def minutes_after_start(minutes: float) -> datetime:
    return STARTED_AT + timedelta(minutes=minutes)


def household_recipe(fabrique: Fabrique) -> tuple[UUID, UUID, UUID, dict[int, UUID]]:
    """Un foyer, son membre et une recette pour deux : hacher (10 min, tes gestes), mijoter (9 min, à
    surveiller), cuire (20 min au four, sans toi), assaisonner (5 min, tes gestes, une durée qui ne suit pas
    la quantité)."""
    household = fabrique.foyer()
    member = fabrique.personne(household).id
    recipe = fabrique.recette(household)
    fabrique.admin.execute(
        "update public.recipe set yield_servings = %s where id = %s", (WRITTEN_SERVINGS, recipe)
    )
    steps = {
        CHOP: add_step(fabrique, recipe, CHOP, load_type="actif", duration_min=10),
        SIMMER: add_step(fabrique, recipe, SIMMER, load_type="bloquant", duration_min=9),
        BAKE: add_step(fabrique, recipe, BAKE, load_type="passif", duration_min=20, appliance_type="four"),
        SEASON: add_step(fabrique, recipe, SEASON, load_type="actif", duration_min=5, scale_rule="fixed"),
    }
    return household, member, recipe, steps


def plan_step_id(recipe: UUID, rank: int) -> str:
    return f"{recipe}:{rank}"


def cooking(fabrique: Fabrique, household: UUID, member: UUID, recipe: UUID, *, servings: int = 2) -> UUID:
    """Une session en cuisine depuis `STARTED_AT`, le membre seul cuisinier, sur les étapes de la recette :
    hacher, mijoter, la cuisson au four, puis assaisonner."""
    session = ready_session(fabrique, household)
    add_to_menu(fabrique, session, recipe, servings=servings, position=0)
    add_cook(fabrique, session, 1, person_id=member, display_name=None)
    fabrique.admin.execute(
        "update public.cook_session set state = 'cooking', started_at = %s where id = %s",
        (STARTED_AT, session),
    )
    for rank, nature, cook, appliance in (
        (CHOP, "hands", 1, None),
        (SIMMER, "watch", 1, None),
        (BAKE, "alone", None, "four"),
        (SEASON, "hands", 1, None),
    ):
        plan_step(
            fabrique, session, recipe, plan_step_id(recipe, rank), rank, nature, cook, appliance=appliance
        )
    return session


def plan_step(
    fabrique: Fabrique,
    session: UUID,
    recipe: UUID,
    step_id: str,
    rank: int,
    nature: str,
    cook: int | None,
    *,
    origins: tuple[str, ...] | None = None,
    label_code: str | None = None,
    appliance: str | None = None,
) -> None:
    """Une étape du plan copiée à « C'est parti ! » ; chaque étape attend la précédente."""
    fabrique.admin.execute(
        "insert into public.cook_step_state (session_id, step_id, recipe_ids, origin_step_ids, rank,"
        " label_code, text, nature, duration_min, appliance, depends_on, cook_index)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, 10, %s,"
        "  coalesce((select array[p.step_id] from public.cook_step_state p"
        "             where p.session_id = %s and p.rank = %s - 1), '{}'), %s)",
        (
            session,
            step_id,
            [recipe],
            list(origins or (step_id,)),
            rank,
            label_code,
            None if label_code else f"Étape {rank}",
            nature,
            appliance,
            session,
            rank,
            cook,
        ),
    )


def close(fabrique: Fabrique, session: UUID) -> None:
    fabrique.admin.execute("update public.cook_session set state = 'stopped' where id = %s", (session,))


def samples(fabrique: Fabrique, household: UUID) -> list[tuple[Any, ...]]:
    return fabrique.admin.execute(
        "select recipe_step_id, factor, scale_rule, minutes, offline from public.cook_duration_sample"
        " where household_id = %s order by created_at, recipe_step_id",
        (household,),
    ).fetchall()


def overlay(fabrique: Fabrique, household: UUID) -> dict[UUID, tuple[int, str, int | None]]:
    rows = fabrique.admin.execute(
        "select recipe_step_id, minutes, origin, learned_from from public.household_step_duration"
        " where household_id = %s",
        (household,),
    ).fetchall()
    return {step: (minutes, origin, learned_from) for step, minutes, origin, learned_from in rows}


def measure(
    fabrique: Fabrique,
    household: UUID,
    recipe_step: UUID,
    minutes: str,
    *,
    factor: str = "1",
    rule: str = "linear",
    is_offline: bool = False,
) -> None:
    """Une mesure d'une session passée, écrite telle que le « Fait » l'aurait écrite."""
    session = ready_session(fabrique, household)
    fabrique.admin.execute(
        "insert into public.cook_duration_sample"
        " (session_id, step_id, household_id, recipe_step_id, factor, scale_rule, minutes, offline)"
        " values (%s, 'past', %s, %s, %s, %s, %s, %s)",
        (session, household, recipe_step, Decimal(factor), rule, Decimal(minutes), is_offline),
    )


def learn(fabrique: Fabrique, household: UUID, recipe_step: UUID) -> None:
    fabrique.admin.execute("select private.cuisiner_apprend(%s, %s)", (household, recipe_step))


def learned(fabrique: Fabrique, household: UUID, recipe_step: UUID) -> tuple[int | None, int | None]:
    row = fabrique.admin.execute(
        "select minutes, learned_from from private.cuisiner_duree_apprise(%s, %s)", (household, recipe_step)
    ).fetchone()
    return (None, None) if row is None else (row[0], row[1])


# ── La mesure ────────────────────────────────────────────────────────────────


def test_a_done_measures_from_the_card_to_the_gesture_at_the_session_factor(fabrique: Fabrique) -> None:
    household, member, recipe, steps = household_recipe(fabrique)
    session = cooking(fabrique, household, member, recipe, servings=4)
    key = uuid4()

    assert (
        done(fabrique, member, session, plan_step_id(recipe, CHOP), key=key, now=minutes_after_start(12))[
            "status"
        ]
        == "ok"
    )
    replayed = done(
        fabrique, member, session, plan_step_id(recipe, CHOP), key=key, now=minutes_after_start(13)
    )

    assert replayed["status"] == "ok"
    assert samples(fabrique, household) == [(steps[CHOP], Decimal(2), "linear", Decimal(12), False)]


def test_the_next_card_is_measured_from_the_end_of_the_previous_one_with_its_own_rule(
    fabrique: Fabrique,
) -> None:
    household, member, recipe, steps = household_recipe(fabrique)
    fabrique.admin.execute(
        "update public.recipe_step set scale_rule = 'linear' where id = %s", (steps[SIMMER],)
    )
    session = cooking(fabrique, household, member, recipe)

    done(fabrique, member, session, plan_step_id(recipe, CHOP), now=minutes_after_start(12))
    done(fabrique, member, session, plan_step_id(recipe, SIMMER), now=minutes_after_start(20.5))

    assert samples(fabrique, household)[1] == (steps[SIMMER], Decimal(1), "linear", Decimal("8.5"), False)


def test_a_watched_step_without_a_written_rule_follows_the_square_root(fabrique: Fabrique) -> None:
    household, member, recipe, _steps = household_recipe(fabrique)
    session = cooking(fabrique, household, member, recipe)

    done(fabrique, member, session, plan_step_id(recipe, CHOP), now=minutes_after_start(12))
    done(fabrique, member, session, plan_step_id(recipe, SIMMER), now=minutes_after_start(20))

    assert samples(fabrique, household)[1][2] == "sqrt"


def test_the_pauses_are_taken_out_of_the_measure(fabrique: Fabrique) -> None:
    """La carte de mijoter est donnée à 12 min et dite faite à 22 : une pause de 10 à 14 en mord 2 minutes,
    une autre de 16 à 17 en prend une ; une pause d'avant la carte ne compte pas."""
    household, member, recipe, _steps = household_recipe(fabrique)
    session = cooking(fabrique, household, member, recipe)
    done(fabrique, member, session, plan_step_id(recipe, CHOP), now=minutes_after_start(12))
    fabrique.admin.execute(
        "insert into public.cook_pause (session_id, from_at, to_at)"
        " values (%s, %s, %s), (%s, %s, %s), (%s, %s, %s)",
        (
            session, minutes_after_start(1), minutes_after_start(3),
            session, minutes_after_start(10), minutes_after_start(14),
            session, minutes_after_start(16), minutes_after_start(17),
        ),
    )  # fmt: skip

    done(fabrique, member, session, plan_step_id(recipe, SIMMER), now=minutes_after_start(22))

    assert samples(fabrique, household)[1][3] == Decimal(7)


def test_a_done_sent_offline_is_measured_but_set_aside(fabrique: Fabrique) -> None:
    household, member, recipe, steps = household_recipe(fabrique)
    session = cooking(fabrique, household, member, recipe)

    result = offline(
        fabrique,
        member,
        session,
        "done",
        plan_step_id(recipe, CHOP),
        at=minutes_after_start(12),
        now=minutes_after_start(30),
    )

    assert result["status"] == "ok"
    assert samples(fabrique, household) == [(steps[CHOP], Decimal(1), "linear", Decimal(12), True)]


def test_a_step_whose_time_does_not_follow_the_quantity_is_not_measured(fabrique: Fabrique) -> None:
    household, member, recipe, _steps = household_recipe(fabrique)
    session = cooking(fabrique, household, member, recipe)
    fabrique.admin.execute(
        "update public.cook_step_state set state = 'done', done_at = %s"
        " where session_id = %s and rank in (%s, %s, %s)",
        (minutes_after_start(30), session, CHOP, SIMMER, BAKE),
    )

    assert (
        done(fabrique, member, session, plan_step_id(recipe, SEASON), now=minutes_after_start(36))["status"]
        == "ok"
    )
    assert samples(fabrique, household) == []


@pytest.mark.parametrize(
    ("origins", "label_code"),
    [((CHOP, SIMMER), None), ((), "turn_on_oven")],
    ids=["two merged steps", "a step of the plan"],
)
def test_a_step_that_is_not_one_written_step_is_not_measured(
    fabrique: Fabrique, origins: tuple[int, ...], label_code: str | None
) -> None:
    household, member, recipe, _ = household_recipe(fabrique)
    session = ready_session(fabrique, household)
    add_to_menu(fabrique, session, recipe, servings=2, position=0)
    add_cook(fabrique, session, 1, person_id=member, display_name=None)
    fabrique.admin.execute(
        "update public.cook_session set state = 'cooking', started_at = %s where id = %s",
        (STARTED_AT, session),
    )
    step_id = "merged" if origins else "preheat:four"
    plan_step(
        fabrique,
        session,
        recipe,
        step_id,
        1,
        "hands",
        1,
        origins=tuple(plan_step_id(recipe, rank) for rank in origins) or (step_id,),
        label_code=label_code,
    )

    assert done(fabrique, member, session, step_id, now=minutes_after_start(12))["status"] == "ok"
    assert samples(fabrique, household) == []


def test_a_bake_taken_out_late_three_times_teaches_nothing(fabrique: Fabrique) -> None:
    """Critère 30 : sortir un plat en retard ne rallonge pas sa cuisson, même à trois sessions."""
    household, member, recipe, steps = household_recipe(fabrique)
    for _ in range(3):
        session = cooking(fabrique, household, member, recipe)
        done(fabrique, member, session, plan_step_id(recipe, CHOP), now=minutes_after_start(10))
        done(fabrique, member, session, plan_step_id(recipe, SIMMER), now=minutes_after_start(19))
        timer = fabrique.admin.execute(
            "select id from public.cook_timer where session_id = %s and step_id = %s",
            (session, plan_step_id(recipe, BAKE)),
        ).fetchone()
        assert timer is not None
        assert (
            gesture(fabrique, member, session, "out", timer[0], now=minutes_after_start(70))["status"] == "ok"
        )
        close(fabrique, session)

    assert {row[0] for row in samples(fabrique, household)} == {steps[CHOP], steps[SIMMER]}
    assert steps[BAKE] not in overlay(fabrique, household)


# ── La médiane ───────────────────────────────────────────────────────────────


def test_three_sessions_teach_the_median_brought_back_to_the_written_servings(fabrique: Fabrique) -> None:
    """Hacher pour deux en 12 min, pour quatre en 22 (11 pour deux), pour deux en 9 : la médiane, 11 min,
    remplace les 10 min écrites pour ce foyer ; deux sessions n'y suffisent pas, et la recette écrite ne
    change pas."""
    household, member, recipe, steps = household_recipe(fabrique)
    for servings, minutes in ((2, 12), (4, 22), (2, 9)):
        assert overlay(fabrique, household) == {}
        session = cooking(fabrique, household, member, recipe, servings=servings)
        done(fabrique, member, session, plan_step_id(recipe, CHOP), now=minutes_after_start(minutes))
        close(fabrique, session)

    assert overlay(fabrique, household) == {steps[CHOP]: (11, "learned", 3)}
    assert fabrique.admin.execute(
        "select duration_min, time_origin from public.recipe_step where id = %s", (steps[CHOP],)
    ).fetchone() == (Decimal(10), None)


def test_a_measure_outside_a_quarter_to_four_times_the_written_time_is_set_aside(fabrique: Fabrique) -> None:
    household, _, _, steps = household_recipe(fabrique)
    for minutes in ("12", "9", "41"):
        measure(fabrique, household, steps[CHOP], minutes)
    measure(fabrique, household, steps[CHOP], "2.4")
    assert learned(fabrique, household, steps[CHOP]) == (None, None)

    measure(fabrique, household, steps[CHOP], "40")

    assert learned(fabrique, household, steps[CHOP]) == (12, 3)


def test_an_offline_measure_does_not_count(fabrique: Fabrique) -> None:
    household, _, _, steps = household_recipe(fabrique)
    measure(fabrique, household, steps[CHOP], "12")
    measure(fabrique, household, steps[CHOP], "11")
    measure(fabrique, household, steps[CHOP], "13", is_offline=True)

    assert learned(fabrique, household, steps[CHOP]) == (None, None)


def test_an_even_count_takes_the_middle_of_the_two_middle_measures(fabrique: Fabrique) -> None:
    household, _, _, steps = household_recipe(fabrique)
    for minutes in ("8", "11", "12", "20"):
        measure(fabrique, household, steps[CHOP], minutes)

    assert learned(fabrique, household, steps[CHOP]) == (12, 4)


@pytest.mark.parametrize(
    ("rule", "base", "measures"),
    [
        ("linear", "10", [("12", "1"), ("21", "2"), ("4.6", "0.25"), ("33", "3.5")]),
        ("sqrt", "9", [("13", "2"), ("9.5", "1"), ("6", "0.25"), ("11", "1.5"), ("40", "4")]),
        ("sqrt", "7.5", [("7.4", "1.3"), ("8.1", "1.7"), ("2", "1")]),
        ("linear", "3", [("0.5", "0.5"), ("2.5", "0.5"), ("1.5", "0.5")]),
    ],
)
def test_the_median_of_the_base_is_the_one_of_the_domain(
    fabrique: Fabrique, rule: str, base: str, measures: list[tuple[str, str]]
) -> None:
    household, _, _, steps = household_recipe(fabrique)
    fabrique.admin.execute(
        "update public.recipe_step set duration_min = %s where id = %s", (Decimal(base), steps[CHOP])
    )
    for minutes, factor in measures:
        measure(fabrique, household, steps[CHOP], minutes, factor=factor, rule=rule)

    expected = learned_duration(
        [Sample(Decimal(minutes), Decimal(factor)) for minutes, factor in measures],
        ScaleRule(rule),
        Decimal(base),
    )

    assert learned(fabrique, household, steps[CHOP])[0] == expected


# ── La durée du foyer ────────────────────────────────────────────────────────


def test_undoing_the_done_forgets_its_measure_and_what_it_taught(fabrique: Fabrique) -> None:
    household, member, recipe, steps = household_recipe(fabrique)
    measure(fabrique, household, steps[CHOP], "12")
    measure(fabrique, household, steps[CHOP], "11")
    session = cooking(fabrique, household, member, recipe)
    # Une étape qui en dépend, donnée au cuisinier, interdirait l'annulation : mijoter n'attend pas hacher.
    fabrique.admin.execute(
        "update public.cook_step_state set depends_on = '{}' where session_id = %s and step_id = %s",
        (session, plan_step_id(recipe, SIMMER)),
    )
    key = uuid4()
    done(fabrique, member, session, plan_step_id(recipe, CHOP), key=key, now=minutes_after_start(9))
    assert overlay(fabrique, household) == {steps[CHOP]: (11, "learned", 3)}

    assert undo(fabrique, member, session, key, now=minutes_after_start(10))["status"] == "ok"

    assert len(samples(fabrique, household)) == 2
    assert overlay(fabrique, household) == {}


def test_redoing_a_failed_step_forgets_its_measure(fabrique: Fabrique) -> None:
    household, member, recipe, _ = household_recipe(fabrique)
    session = cooking(fabrique, household, member, recipe)
    done(fabrique, member, session, plan_step_id(recipe, CHOP), now=minutes_after_start(12))

    result = failed(fabrique, member, session, plan_step_id(recipe, CHOP), "redo")

    assert result["status"] == "ok"
    assert samples(fabrique, household) == []


def test_a_new_measure_moves_the_learned_duration(fabrique: Fabrique) -> None:
    household, _, _, steps = household_recipe(fabrique)
    for minutes in ("12", "11", "9"):
        measure(fabrique, household, steps[CHOP], minutes)
    learn(fabrique, household, steps[CHOP])
    measure(fabrique, household, steps[CHOP], "14")
    measure(fabrique, household, steps[CHOP], "15")

    learn(fabrique, household, steps[CHOP])

    assert overlay(fabrique, household) == {steps[CHOP]: (12, "learned", 5)}


def test_a_duration_the_household_said_is_never_replaced_by_learning(fabrique: Fabrique) -> None:
    household, _, _, steps = household_recipe(fabrique)
    fabrique.admin.execute(
        "insert into public.household_step_duration"
        " (household_id, recipe_step_id, minutes, origin, updated_at) values (%s, %s, 15, 'said', now())",
        (household, steps[CHOP]),
    )
    learn(fabrique, household, steps[CHOP])
    assert overlay(fabrique, household) == {steps[CHOP]: (15, "said", None)}

    for minutes in ("12", "11", "9"):
        measure(fabrique, household, steps[CHOP], minutes)
    learn(fabrique, household, steps[CHOP])

    assert overlay(fabrique, household) == {steps[CHOP]: (15, "said", None)}


def test_a_household_reads_only_its_own_measures_and_durations_and_writes_none(fabrique: Fabrique) -> None:
    household, member, _, steps = household_recipe(fabrique)
    for minutes in ("12", "11", "9"):
        measure(fabrique, household, steps[CHOP], minutes)
    learn(fabrique, household, steps[CHOP])
    stranger = fabrique.personne(fabrique.foyer()).id
    counts = (
        "select array[(select count(*) from public.cook_duration_sample),"
        " (select count(*) from public.household_step_duration)]"
    )

    assert call(fabrique.admin, member, counts) == [3, 1]
    assert call(fabrique.admin, stranger, counts) == [0, 0]
    for table in ("cook_duration_sample", "household_step_duration"):
        writable = fabrique.admin.execute(
            "select has_table_privilege('authenticated', %s, 'insert, update, delete')", (f"public.{table}",)
        ).fetchone()
        assert writable == (False,)


# ── Le plan ──────────────────────────────────────────────────────────────────


def test_the_plan_reads_the_household_duration_scaled_to_the_session(fabrique: Fabrique) -> None:
    """Hacher appris en 7 min pour deux : 14 min pour quatre. La durée d'un autre foyer pour la même étape
    n'est pas lue."""
    household, member, recipe, steps = household_recipe(fabrique)
    fabrique.admin.execute(
        "insert into public.household_step_duration"
        " (household_id, recipe_step_id, minutes, origin, learned_from, updated_at)"
        " values (%s, %s, 7, 'learned', 3, now()), (%s, %s, 30, 'said', null, now())",
        (household, steps[CHOP], fabrique.foyer(), steps[SIMMER]),
    )
    session = ready_session(fabrique, household)
    add_to_menu(fabrique, session, recipe, servings=4, position=0)
    add_cook(fabrique, session, 1, person_id=member, display_name=None)
    fabrique.admin.execute(
        "insert into public.cook_session_appliance (session_id, appliance_code, places, available)"
        " values (%s, 'four', 2, true)",
        (session,),
    )

    inputs = call(fabrique.admin, member, "select public.cuisiner_entrees_de_la_session(%s)", session)
    durations = {step["id"]: step["duration"] for step in compute(inputs)["steps"]}

    assert [step["household_minutes"] for step in inputs["menu"][0]["recipe"]["steps"]] == [
        7,
        None,
        None,
        None,
    ]
    assert durations[plan_step_id(recipe, CHOP)] == 14
    assert durations[plan_step_id(recipe, SIMMER)] == 13
