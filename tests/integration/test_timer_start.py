"""Les minuteurs démarrent tout seuls (spec § 11.3) : une étape « sans toi » dont toutes les dépendances sont
finies a son minuteur, dont la fin est une heure posée par le serveur.
Données inventées ; un foyer neuf par cas.
"""

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from _plan import add_step, add_to_menu, one
from test_plan_current_http import household_of, pose
from test_plan_worker import kitchen
from test_session_start_http import start

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

AT = datetime.fromisoformat("2026-12-12T18:00:00+00:00")


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


def timers(fabrique: Fabrique, session: UUID) -> dict[str, dict[str, Any]]:
    cursor = fabrique.admin.execute(
        "select step_id, kind, label_code, minutes, started_at, ends_at, generation, state, done_at,"
        " appliance, recipe_ids, created_by from public.cook_timer"
        " where session_id = %s and state <> 'cancelled'",
        (session,),
    )
    names = [column.name for column in cursor.description or []]
    rows = cursor.fetchall()
    by_step = {str(row[0]): dict(zip(names, row, strict=True)) for row in rows}
    assert len(by_step) == len(rows), "une étape n'a qu'un minuteur"
    return by_step


def running(
    step_id: str, recipe: UUID, started_at: datetime, minutes: int, by: UUID | None
) -> dict[str, Any]:
    return {
        "step_id": step_id,
        "kind": "step",
        "label_code": None,
        "minutes": minutes,
        "started_at": started_at,
        "ends_at": started_at + timedelta(minutes=minutes),
        "generation": 1,
        "state": "running",
        "done_at": None,
        "appliance": None,
        "recipe_ids": [recipe],
        "created_by": by,
    }


def resting_dough(fabrique: Fabrique, session: UUID) -> UUID:
    """Une pâte mise à reposer au départ, puis encore ; étalée, elle repose une dernière fois. Son premier
    repos attend le geste d'une minute qui la met en route, `<recette>:1:hands`."""
    recipe = fabrique.recette(household_of(fabrique, session))
    fabrique.admin.execute("update public.recipe set yield_servings = 2 where id = %s", (recipe,))
    add_step(fabrique, recipe, 1, load_type="passif", duration_min=30)
    add_step(fabrique, recipe, 2, load_type="passif", duration_min=10)
    add_step(fabrique, recipe, 3, load_type="actif", duration_min=5)
    add_step(fabrique, recipe, 4, load_type="passif", duration_min=15)
    add_to_menu(fabrique, session, recipe, servings=2, position=0)
    return recipe


def baked(fabrique: Fabrique, session: UUID) -> UUID:
    """Une garniture préparée, puis enfournée à 180 °C : la cuisson attend le geste et le four chaud."""
    recipe = fabrique.recette(household_of(fabrique, session))
    fabrique.admin.execute("update public.recipe set yield_servings = 2 where id = %s", (recipe,))
    add_step(fabrique, recipe, 1, load_type="actif", duration_min=2)
    add_step(
        fabrique, recipe, 2, load_type="passif", duration_min=25, appliance_type="four", temperature_c=180
    )
    add_to_menu(fabrique, session, recipe, servings=2, position=0)
    return recipe


def cooked_in_the_robot(fabrique: Fabrique, session: UUID, minutes: int, position: int) -> UUID:
    """Un plat qui cuit seul `minutes` dans le robot cuiseur, une fois mis en route (`<recette>:1:hands`)."""
    recipe = fabrique.recette(household_of(fabrique, session))
    fabrique.admin.execute("update public.recipe set yield_servings = 2 where id = %s", (recipe,))
    add_step(fabrique, recipe, 1, load_type="passif", duration_min=minutes, appliance_type="robot_cuiseur")
    add_to_menu(fabrique, session, recipe, servings=2, position=position)
    return recipe


def put_on(fabrique: Fabrique, session: UUID, *recipes: UUID) -> None:
    for recipe in recipes:
        done(fabrique, session, f"{recipe}:1:hands", AT)


def start_timers(fabrique: Fabrique, session: UUID, at: datetime, by: UUID | None = None) -> None:
    fabrique.admin.execute("select private.cuisiner_demarre_les_minuteurs(%s, %s, %s)", (session, at, by))


def done(fabrique: Fabrique, session: UUID, step_id: str, at: datetime) -> None:
    fabrique.admin.execute(
        "update public.cook_step_state set state = 'done', done_at = %s"
        " where session_id = %s and step_id = %s",
        (at, session, step_id),
    )


def out(fabrique: Fabrique, session: UUID, step_id: str, at: datetime) -> None:
    """« Sorti » : l'étape et son minuteur finissent ensemble."""
    done(fabrique, session, step_id, at)
    fabrique.admin.execute(
        "update public.cook_timer set state = 'done', done_at = %s"
        " where session_id = %s and step_id = %s and state = 'running'",
        (at, session, step_id),
    )


async def cooking(application: httpx.AsyncClient, fabrique: Fabrique, session: UUID) -> UUID:
    """Lance la session par « C'est parti ! » ; rend la personne qui l'a lancée."""
    person = fabrique.personne(household_of(fabrique, session)).id
    response = await start(
        application, cookie(fabrique.session(person)), session, pose(fabrique, session)["version"]
    )
    assert response.status_code == 200, response.text
    return person


class TestAtTheStart:
    async def test_a_step_without_you_that_waits_for_nothing_starts_with_the_gesture_that_puts_it_on(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique, recipes=0, cooks=1)
        recipe = resting_dough(fabrique, session)
        person = await cooking(application, fabrique, session)
        assert timers(fabrique, session) == {}, "rien ne repose tant que personne n'a mis la pâte en route"

        done(fabrique, session, f"{recipe}:1:hands", AT)
        start_timers(fabrique, session, AT, person)

        assert timers(fabrique, session) == {f"{recipe}:1": running(f"{recipe}:1", recipe, AT, 30, person)}


class TestWhenTheirStepsAreDone:
    async def test_a_step_without_you_starts_when_the_one_before_is_out(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique, recipes=0, cooks=1)
        recipe = resting_dough(fabrique, session)
        await cooking(application, fabrique, session)
        done(fabrique, session, f"{recipe}:1:hands", AT)
        start_timers(fabrique, session, AT)
        first = timers(fabrique, session)[f"{recipe}:1"]
        rested = AT + timedelta(minutes=31)
        out(fabrique, session, f"{recipe}:1", rested)

        start_timers(fabrique, session, rested)

        assert timers(fabrique, session) == {
            f"{recipe}:1": first | {"state": "done", "done_at": rested},
            f"{recipe}:2": running(f"{recipe}:2", recipe, rested, 10, None),
        }

    async def test_a_step_without_you_starts_when_the_gesture_that_launches_it_is_done(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique, recipes=0, cooks=1)
        recipe = resting_dough(fabrique, session)
        person = await cooking(application, fabrique, session)
        done(fabrique, session, f"{recipe}:1:hands", AT)
        out(fabrique, session, f"{recipe}:1", AT + timedelta(minutes=30))
        out(fabrique, session, f"{recipe}:2", AT + timedelta(minutes=40))
        rolled = AT + timedelta(minutes=47)
        done(fabrique, session, f"{recipe}:3", rolled)

        start_timers(fabrique, session, rolled, person)

        assert timers(fabrique, session)[f"{recipe}:4"] == running(f"{recipe}:4", recipe, rolled, 15, person)

    async def test_a_dish_goes_in_once_the_oven_is_hot(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique, recipes=0, cooks=1)
        recipe = baked(fabrique, session)
        await cooking(application, fabrique, session)
        assert timers(fabrique, session) == {}, "rien ne chauffe tant que personne n'a allumé le four"
        done(fabrique, session, "oven:180:light", AT)
        start_timers(fabrique, session, AT)
        heat = running("oven:180:heat", recipe, AT, 5, None) | {"label_code": "preheat", "appliance": "four"}
        assert timers(fabrique, session) == {"oven:180:heat": heat}

        prepared = AT + timedelta(minutes=2)
        done(fabrique, session, f"{recipe}:1", prepared)
        start_timers(fabrique, session, prepared)
        assert timers(fabrique, session) == {"oven:180:heat": heat}, "le plat attend le four chaud"

        hot = AT + timedelta(minutes=5)
        out(fabrique, session, "oven:180:heat", hot)
        start_timers(fabrique, session, hot)
        assert timers(fabrique, session)[f"{recipe}:2"] == running(f"{recipe}:2", recipe, hot, 25, None) | {
            "appliance": "four"
        }

    async def test_a_gesture_replayed_late_starts_no_sooner_than_the_steps_it_waits_for(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique, recipes=0, cooks=1)
        recipe = baked(fabrique, session)
        await cooking(application, fabrique, session)
        done(fabrique, session, "oven:180:light", AT)
        start_timers(fabrique, session, AT)
        hot = AT + timedelta(minutes=6)
        out(fabrique, session, "oven:180:heat", hot)
        start_timers(fabrique, session, hot)
        prepared_offline = AT + timedelta(minutes=2)
        done(fabrique, session, f"{recipe}:1", prepared_offline)

        start_timers(fabrique, session, prepared_offline)

        assert timers(fabrique, session)[f"{recipe}:2"]["started_at"] == hot

    async def test_a_timer_never_starts_before_the_call(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique, recipes=0, cooks=1)
        baked(fabrique, session)
        await cooking(application, fabrique, session)
        done(fabrique, session, "oven:180:light", AT)
        later = AT + timedelta(minutes=3)

        start_timers(fabrique, session, later)

        assert timers(fabrique, session)["oven:180:heat"]["started_at"] == later

    async def test_a_step_already_timed_keeps_its_timer(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique, recipes=0, cooks=1)
        recipe = resting_dough(fabrique, session)
        await cooking(application, fabrique, session)
        done(fabrique, session, f"{recipe}:1:hands", AT)
        start_timers(fabrique, session, AT)
        before = timers(fabrique, session)
        assert list(before) == [f"{recipe}:1"]

        start_timers(fabrique, session, AT + timedelta(minutes=1))

        assert timers(fabrique, session) == before

    async def test_a_timer_stopped_by_an_undone_gesture_starts_again_with_the_gesture(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique, recipes=0, cooks=1)
        recipe = baked(fabrique, session)
        await cooking(application, fabrique, session)
        done(fabrique, session, "oven:180:light", AT)
        start_timers(fabrique, session, AT)
        fabrique.admin.execute(
            "update public.cook_step_state set state = 'todo', done_at = null"
            " where session_id = %s and step_id = %s",
            (session, "oven:180:light"),
        )
        fabrique.admin.execute(
            "update public.cook_timer set state = 'cancelled' where session_id = %s and step_id = %s",
            (session, "oven:180:heat"),
        )
        again = AT + timedelta(minutes=2)
        done(fabrique, session, "oven:180:light", again)

        start_timers(fabrique, session, again)

        assert timers(fabrique, session) == {
            "oven:180:heat": running("oven:180:heat", recipe, again, 5, None)
            | {"label_code": "preheat", "appliance": "four"}
        }

    async def test_a_session_starts_only_its_own_timers(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        first, second = kitchen(fabrique, recipes=0, cooks=1), kitchen(fabrique, recipes=0, cooks=1)
        baked(fabrique, first)
        baked(fabrique, second)
        await cooking(application, fabrique, first)
        await cooking(application, fabrique, second)
        done(fabrique, first, "oven:180:light", AT)

        start_timers(fabrique, second, AT)
        assert timers(fabrique, second) == {}, "le four de l'autre cuisine n'est pas allumé ici"

        done(fabrique, second, "oven:180:light", AT)
        start_timers(fabrique, first, AT)
        assert list(timers(fabrique, first)) == ["oven:180:heat"]
        assert timers(fabrique, second) == {}

        start_timers(fabrique, second, AT)
        assert list(timers(fabrique, second)) == ["oven:180:heat"]


class TestOnAnApplianceOutOfOrder:
    async def test_a_step_on_an_appliance_out_of_order_gets_no_timer_and_the_cooking_can_finish_without_it(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique, recipes=0, cooks=1)
        recipe = baked(fabrique, session)
        await cooking(application, fabrique, session)
        fabrique.admin.execute(
            "update public.cook_session_appliance set available = false"
            " where session_id = %s and appliance_code = 'four'",
            (session,),
        )
        done(fabrique, session, "oven:180:light", AT)
        done(fabrique, session, f"{recipe}:1", AT)

        start_timers(fabrique, session, AT)

        assert timers(fabrique, session) == {}
        left = one(
            fabrique,
            "select private.cuisiner_reste_a_finir(%s, %s) as left",
            session,
            AT + timedelta(minutes=1),
        )["left"]
        assert left is not None, "« Terminer quand même » est offert"
        assert {"oven:180:heat", f"{recipe}:2"} <= {step["step_id"] for step in left["steps"]}

    async def test_an_appliance_still_on_keeps_its_timers(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique, recipes=0, cooks=1)
        baked(fabrique, session)
        await cooking(application, fabrique, session)
        fabrique.admin.execute(
            "update public.cook_session_appliance set available = false"
            " where session_id = %s and appliance_code = 'plaques'",
            (session,),
        )
        done(fabrique, session, "oven:180:light", AT)

        start_timers(fabrique, session, AT)

        assert list(timers(fabrique, session)) == ["oven:180:heat"]


# Vérification du monde Cuisiner (18/12, tour 7) : le risotto et le velouté cuisaient ensemble dans un robot
# cuiseur à une place, alors que le plan faisait attendre le velouté que le risotto sorte.
class TestOnAnApplianceAlreadyFull:
    def robot(self, fabrique: Fabrique, session: UUID, places: int) -> None:
        fabrique.admin.execute(
            "insert into public.cook_session_appliance (session_id, appliance_code, places, available)"
            " values (%s, 'robot_cuiseur', %s, true)",
            (session, places),
        )

    async def test_a_step_waits_for_the_place_and_starts_when_the_dish_before_is_out(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique, recipes=0, cooks=1)
        risotto = cooked_in_the_robot(fabrique, session, 18, 0)
        soup = cooked_in_the_robot(fabrique, session, 25, 1)
        self.robot(fabrique, session, 1)
        await cooking(application, fabrique, session)
        first, second = (
            str(row[0])
            for row in fabrique.admin.execute(
                "select step_id from public.cook_step_state where session_id = %s and step_id = any (%s)"
                " order by rank",
                (session, [f"{risotto}:1", f"{soup}:1"]),
            )
        )
        put_on(fabrique, session, risotto, soup)

        start_timers(fabrique, session, AT)
        assert list(timers(fabrique, session)) == [first], "le robot n'a qu'une place"

        start_timers(fabrique, session, AT + timedelta(minutes=1))
        assert list(timers(fabrique, session)) == [first], "un appel de plus ne le remplit pas"

        out_at = AT + timedelta(minutes=19)
        out(fabrique, session, first, out_at)
        start_timers(fabrique, session, out_at)
        assert timers(fabrique, session)[second]["started_at"] == out_at

    async def test_a_ringing_dish_still_holds_its_place(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique, recipes=0, cooks=1)
        dishes = cooked_in_the_robot(fabrique, session, 18, 0), cooked_in_the_robot(fabrique, session, 25, 1)
        self.robot(fabrique, session, 1)
        await cooking(application, fabrique, session)
        put_on(fabrique, session, *dishes)
        start_timers(fabrique, session, AT)

        start_timers(fabrique, session, AT + timedelta(minutes=30))

        assert len(timers(fabrique, session)) == 1, "pas sorti, le plat est encore dans le robot"

    async def test_a_dish_bigger_than_the_appliance_still_starts_when_it_is_empty(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique, recipes=0, cooks=1)
        risotto = cooked_in_the_robot(fabrique, session, 18, 0)
        self.robot(fabrique, session, 1)
        await cooking(application, fabrique, session)
        fabrique.admin.execute(
            "update public.cook_step_state set places = 2 where session_id = %s and step_id = %s",
            (session, f"{risotto}:1"),
        )
        put_on(fabrique, session, risotto)

        start_timers(fabrique, session, AT)

        assert list(timers(fabrique, session)) == [f"{risotto}:1"]

    async def test_an_appliance_with_room_for_both_starts_both(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique, recipes=0, cooks=1)
        risotto = cooked_in_the_robot(fabrique, session, 18, 0)
        soup = cooked_in_the_robot(fabrique, session, 25, 1)
        self.robot(fabrique, session, 2)
        await cooking(application, fabrique, session)
        put_on(fabrique, session, risotto, soup)

        start_timers(fabrique, session, AT)

        assert set(timers(fabrique, session)) == {f"{risotto}:1", f"{soup}:1"}

    async def test_a_session_without_its_appliances_starts_both_as_before(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session = kitchen(fabrique, recipes=0, cooks=1)
        dishes = cooked_in_the_robot(fabrique, session, 18, 0), cooked_in_the_robot(fabrique, session, 25, 1)
        self.robot(fabrique, session, 1)
        await cooking(application, fabrique, session)
        fabrique.admin.execute("delete from public.cook_session_appliance where session_id = %s", (session,))
        put_on(fabrique, session, *dishes)

        start_timers(fabrique, session, AT)

        assert len(timers(fabrique, session)) == 2
