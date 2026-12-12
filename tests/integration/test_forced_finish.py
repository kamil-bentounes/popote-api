"""« Terminer quand même » (spec § 11.6 ; S12a1) : finir la cuisine sans les étapes qui restent.

Offert quand il reste des étapes non finies, passées comprises, et que plus aucune n'est en cours : ni la
carte d'un cuisinier, ni un plat au four. Popote nomme les étapes, puis demande, pour chaque recette qu'elles
touchent, si elle est cuite : les cuites vont au rangement, et si aucune ne l'est, la session est arrêtée.
Sans débit du placard, qui vient avec l'arrêt (S12a2). En SQL, puis de bout en bout par
`POST /api/v1/cooking-sessions/{id}/forced-finishes`. Données inventées ; un foyer neuf par cas.
"""

import threading
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique
from _plan import wait_until_blocked
from psycopg.types.json import Jsonb
from test_cooking_end import END, PLANNED_MIN, bilan, cooked, kitchen, session_row, step_row, timer_row
from test_kitchen_cards import STARTED_AT, step, timer
from test_plan_current_http import household_of, pose
from test_plan_jobs_http import WRITE
from test_plan_worker import kitchen as ready_kitchen
from test_step_done import call

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

FORCE = "select public.cuisiner_termine_quand_meme(%s, %s)"


def two_dishes(fabrique: Fabrique) -> tuple[UUID, UUID, UUID, UUID]:
    """Une session prévue en 1 h 40, en cuisine depuis `STARTED_AT`, avec un gratin et une soupe ; le membre
    est le cuisinier 1. Tout est fait, sauf la cuisson du gratin, que le cuisinier 2 a passée."""
    session = ready_kitchen(fabrique, recipes=2)
    pose(fabrique, session)
    member = fabrique.personne(household_of(fabrique, session)).id
    fabrique.admin.execute(
        "update public.cook_session set state = 'cooking', started_at = %s where id = %s",
        (STARTED_AT, session),
    )
    fabrique.admin.execute(
        "update public.cook_plan p set finish_min = %s from public.cook_session s"
        " where s.id = %s and p.id = s.current_plan_id",
        (PLANNED_MIN, session),
    )
    fabrique.admin.execute(
        "update public.cook_session_cook set person_id = %s, display_name = null"
        " where session_id = %s and rank = 1",
        (member, session),
    )
    gratin, soup = (
        row[0]
        for row in fabrique.admin.execute(
            "select recipe_id from public.cook_session_recipe where session_id = %s order by position",
            (session,),
        ).fetchall()
    )
    dish_step(fabrique, session, "chop", 1, 1, (gratin, soup), state="done")
    dish_step(fabrique, session, "soup", 2, 1, (soup,), state="done", depends_on=("chop",))
    dish_step(fabrique, session, "gratin", 3, 2, (gratin,), state="skipped", depends_on=("chop",))
    return session, member, gratin, soup


def dish_step(
    fabrique: Fabrique,
    session: UUID,
    step_id: str,
    rank: int,
    cook: int | None,
    recipes: tuple[UUID, ...],
    **columns: Any,
) -> None:
    step(fabrique, session, step_id, rank, cook, **columns)
    fabrique.admin.execute(
        "update public.cook_step_state set recipe_ids = %s where session_id = %s and step_id = %s",
        (list(recipes), session, step_id),
    )


def finish(fabrique: Fabrique, person: UUID, session: UUID, answers: dict[UUID, Any]) -> dict[str, Any]:
    body = Jsonb({str(recipe): value for recipe, value in answers.items()})
    result: dict[str, Any] = call(fabrique.admin, person, FORCE, session, body, now=END)
    return result


def offer(fabrique: Fabrique, person: UUID, session: UUID) -> dict[str, Any] | None:
    forced_finish: dict[str, Any] | None = kitchen(fabrique, person, session)["forced_finish"]
    return forced_finish


def left(step_id: str, *recipes: UUID) -> dict[str, Any]:
    return {
        "step_id": step_id,
        "label_code": None,
        "text": f"Étape {step_id}",
        "recipe_ids": [str(r) for r in recipes],
    }


class TestTheOffer:
    def test_the_steps_left_and_their_recipes_are_named(self, fabrique: Fabrique) -> None:
        session, member, gratin, _ = two_dishes(fabrique)

        assert offer(fabrique, member, session) == {
            "steps": [left("gratin", gratin)],
            "recipe_ids": [str(gratin)],
        }

    def test_a_step_nobody_has_is_named_in_the_order_of_the_plan(self, fabrique: Fabrique) -> None:
        # Le cuisinier parti n'a plus de carte : son étape reste, sans être en cours.
        session, member, gratin, soup = two_dishes(fabrique)
        dish_step(fabrique, session, "ladle", 0, None, (soup,), depends_on=("chop",))

        assert offer(fabrique, member, session) == {
            "steps": [left("ladle", soup), left("gratin", gratin)],
            "recipe_ids": [str(gratin), str(soup)],
        }

    def test_a_card_in_progress_hides_it(self, fabrique: Fabrique) -> None:
        session, member, _, soup = two_dishes(fabrique)
        dish_step(fabrique, session, "ladle", 4, 1, (soup,), depends_on=("soup",))

        assert offer(fabrique, member, session) is None

    def test_a_dish_in_the_oven_hides_it_even_once_it_rang(self, fabrique: Fabrique) -> None:
        session, member, gratin, _ = two_dishes(fabrique)
        dish_step(fabrique, session, "bake", 4, None, (gratin,), nature="alone", appliance="four")
        timer(fabrique, session, "bake", END - timedelta(minutes=5))

        assert offer(fabrique, member, session) is None

    def test_a_rest_its_timer_ended_is_not_left(self, fabrique: Fabrique) -> None:
        session, member, gratin, soup = two_dishes(fabrique)
        dish_step(fabrique, session, "rest", 4, None, (soup,), nature="alone", depends_on=("soup",))
        timer(fabrique, session, "rest", END - timedelta(minutes=5))

        assert offer(fabrique, member, session) == {
            "steps": [left("gratin", gratin)],
            "recipe_ids": [str(gratin)],
        }

    def test_a_dropped_recipe_is_not_asked(self, fabrique: Fabrique) -> None:
        session, member, gratin, _ = two_dishes(fabrique)
        fabrique.admin.execute(
            "update public.cook_session_recipe set dropped_at = %s where session_id = %s and recipe_id = %s",
            (STARTED_AT + timedelta(minutes=20), session, gratin),
        )

        assert offer(fabrique, member, session) == {"steps": [left("gratin", gratin)], "recipe_ids": []}

    def test_a_paused_session_offers_nothing(self, fabrique: Fabrique) -> None:
        session, member, _, _ = two_dishes(fabrique)
        fabrique.admin.execute("update public.cook_session set state = 'paused' where id = %s", (session,))

        assert offer(fabrique, member, session) is None


class TestTheEnd:
    def test_the_cooked_recipes_go_to_store_with_the_bilan(self, fabrique: Fabrique) -> None:
        session, member, gratin, _ = two_dishes(fabrique)

        result = finish(fabrique, member, session, {gratin: True})

        assert result == {"status": "ok", "state": "to_store", "finished": bilan(112)}
        assert session_row(fabrique, session) == ("to_store", END)
        assert cooked(fabrique, session) == [True, True]
        assert kitchen(fabrique, member, session)["finished"] == bilan(112)

    def test_a_recipe_not_cooked_is_not_dressed(self, fabrique: Fabrique) -> None:
        session, member, gratin, _ = two_dishes(fabrique)

        result = finish(fabrique, member, session, {gratin: False})

        assert result["state"] == "to_store"
        assert cooked(fabrique, session) == [False, True]

    def test_nothing_cooked_stops_the_session_without_a_bilan(self, fabrique: Fabrique) -> None:
        session, member, gratin, soup = two_dishes(fabrique)
        fabrique.admin.execute(
            "update public.cook_step_state set state = 'skipped', done_at = null"
            " where session_id = %s and step_id = 'soup'",
            (session,),
        )

        result = finish(fabrique, member, session, {gratin: False, soup: False})

        assert result == {"status": "ok", "state": "stopped", "finished": None}
        assert session_row(fabrique, session) == ("stopped", END)
        assert cooked(fabrique, session) == [False, False]
        assert kitchen(fabrique, member, session)["finished"] is None

    def test_a_dropped_recipe_is_not_cooked(self, fabrique: Fabrique) -> None:
        session, member, gratin, soup = two_dishes(fabrique)
        fabrique.admin.execute(
            "update public.cook_session_recipe set dropped_at = %s where session_id = %s and recipe_id = %s",
            (STARTED_AT + timedelta(minutes=20), session, soup),
        )

        finish(fabrique, member, session, {gratin: True})

        assert cooked(fabrique, session) == [True, False]

    def test_the_steps_left_stay_as_they_were_and_a_rest_over_is_done(self, fabrique: Fabrique) -> None:
        session, member, gratin, soup = two_dishes(fabrique)
        dish_step(fabrique, session, "rest", 4, None, (soup,), nature="alone", depends_on=("soup",))
        rest_ended = END - timedelta(minutes=5)
        rest_timer = timer(fabrique, session, "rest", rest_ended)

        finish(fabrique, member, session, {gratin: True})

        assert step_row(fabrique, session, "gratin") == ("skipped", None, None)
        assert step_row(fabrique, session, "rest") == ("done", rest_ended, None)
        assert timer_row(fabrique, rest_timer) == ("done", rest_ended)

    @pytest.mark.parametrize("answered", [(), ("gratin", "soup"), ("soup",)])
    def test_the_answers_must_be_the_recipes_left(
        self, fabrique: Fabrique, answered: tuple[str, ...]
    ) -> None:
        # La soupe est finie : on ne la demande pas ; le gratin ne l'est pas : on ne peut pas le taire.
        session, member, gratin, soup = two_dishes(fabrique)
        recipes = {"gratin": gratin, "soup": soup}

        result = finish(fabrique, member, session, {recipes[name]: True for name in answered})

        assert result == {"status": "recettes_a_revoir"}
        assert session_row(fabrique, session) == ("cooking", None)

    def test_an_answer_that_is_not_yes_or_no_is_refused(self, fabrique: Fabrique) -> None:
        session, member, gratin, _ = two_dishes(fabrique)

        assert finish(fabrique, member, session, {gratin: "oui"}) == {"status": "parametre_invalide"}

    @pytest.mark.parametrize("answers", [["gratin"], None])
    def test_answers_that_are_not_an_object_are_refused(self, fabrique: Fabrique, answers: object) -> None:
        session, member, _, _ = two_dishes(fabrique)

        result = call(fabrique.admin, member, FORCE, session, Jsonb(answers), now=END)

        assert result == {"status": "parametre_invalide"}

    def test_a_card_in_progress_refuses_it(self, fabrique: Fabrique) -> None:
        session, member, gratin, soup = two_dishes(fabrique)
        dish_step(fabrique, session, "ladle", 4, 1, (soup,), depends_on=("soup",))

        result = finish(fabrique, member, session, {gratin: True, soup: True})

        assert result == {"status": "terminer_impossible"}
        assert session_row(fabrique, session) == ("cooking", None)

    @pytest.mark.parametrize("state", ["paused", "to_store"])
    def test_a_session_out_of_the_cooking_is_refused(self, fabrique: Fabrique, state: str) -> None:
        session, member, gratin, _ = two_dishes(fabrique)
        fabrique.admin.execute("update public.cook_session set state = %s where id = %s", (state, session))

        assert finish(fabrique, member, session, {gratin: True}) == {
            "status": "session_etat_incompatible",
            "state": state,
        }

    def test_another_household_does_not_find_the_session(self, fabrique: Fabrique) -> None:
        session, _, gratin, _ = two_dishes(fabrique)
        stranger = fabrique.personne(fabrique.foyer()).id

        assert finish(fabrique, stranger, session, {gratin: True}) == {"status": "session_introuvable"}
        assert session_row(fabrique, session) == ("cooking", None)

    def test_two_phones_at_once_finish_once(self, fabrique: Fabrique) -> None:
        session, member, gratin, _ = two_dishes(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        results: list[dict[str, Any]] = []

        with connecte(DSN_ADMIN) as holder, holder.transaction():
            holder.execute("select 1 from public.cook_session where id = %s for update", (session,))
            phones = [finish_elsewhere(results, person, session, gratin) for person in (member, other)]
            wait_until_blocked(fabrique, "cuisiner_termine_quand_meme", connections=2)
        for phone in phones:
            phone.join(10)

        assert sorted(result["status"] for result in results) == ["ok", "session_etat_incompatible"]
        assert session_row(fabrique, session) == ("to_store", END)


def finish_elsewhere(
    results: list[dict[str, Any]], person: UUID, session: UUID, recipe: UUID
) -> threading.Thread:
    def run() -> None:
        with connecte(DSN_ADMIN) as connection:
            results.append(call(connection, person, FORCE, session, Jsonb({str(recipe): True}), now=END))

    phone = threading.Thread(target=run)
    phone.start()
    return phone


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


async def post_finish(
    application: httpx.AsyncClient, headers: dict[str, str], session: UUID, cooked_answers: dict[str, Any]
) -> httpx.Response:
    return await application.post(
        f"/api/v1/cooking-sessions/{session}/forced-finishes",
        json={"cooked": cooked_answers},
        headers=headers | WRITE | {"Idempotency-Key": f'"{uuid4()}"'},
    )


class TestTheRoute:
    async def test_the_kitchen_names_what_is_left_and_the_answers_end_it(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, gratin, _ = two_dishes(fabrique)
        headers = cookie(fabrique.session(member))
        read = await application.get(f"/api/v1/cooking-sessions/{session}/kitchen", headers=headers)
        assert read.json()["forced_finish"] == {
            "steps": [left("gratin", gratin)],
            "recipe_ids": [str(gratin)],
        }

        response = await post_finish(application, headers, session, {str(gratin): True})

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["state"] == "to_store"
        assert body["finished"]["delta_min"] == body["finished"]["real_min"] - PLANNED_MIN
        assert cooked(fabrique, session) == [True, True]

    async def test_nothing_cooked_answers_the_stop(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, gratin, _ = two_dishes(fabrique)
        fabrique.admin.execute(
            "update public.cook_session_recipe set dropped_at = %s where session_id = %s and recipe_id <> %s",
            (STARTED_AT, session, gratin),
        )

        response = await post_finish(
            application, cookie(fabrique.session(member)), session, {str(gratin): False}
        )

        assert response.status_code == 200, response.text
        assert response.json() == {"state": "stopped", "finished": None}

    async def test_a_card_in_progress_is_refused_with_the_kitchen(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, gratin, soup = two_dishes(fabrique)
        dish_step(fabrique, session, "ladle", 4, 1, (soup,), depends_on=("soup",))

        response = await post_finish(
            application, cookie(fabrique.session(member)), session, {str(gratin): True}
        )

        assert response.status_code == 409, response.text
        problem = response.json()
        assert problem["code"] == "terminer_impossible"
        assert (problem["kitchen"]["current"]["step_id"], problem["kitchen"]["forced_finish"]) == (
            "ladle",
            None,
        )

    async def test_answers_for_other_recipes_are_refused_with_the_kitchen(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, gratin, soup = two_dishes(fabrique)

        response = await post_finish(
            application, cookie(fabrique.session(member)), session, {str(soup): True}
        )

        assert response.status_code == 409, response.text
        problem = response.json()
        assert problem["code"] == "recettes_a_revoir"
        assert problem["kitchen"]["forced_finish"]["recipe_ids"] == [str(gratin)]
        assert session_row(fabrique, session) == ("cooking", None)

    @pytest.mark.parametrize("answers", [{"gratin": True}, {"{gratin}": "oui"}])
    async def test_an_answer_that_is_not_a_recipe_and_yes_or_no_is_invalid(
        self, application: httpx.AsyncClient, fabrique: Fabrique, answers: dict[str, Any]
    ) -> None:
        session, member, gratin, _ = two_dishes(fabrique)
        body = {key.format(gratin=gratin): value for key, value in answers.items()}

        response = await post_finish(application, cookie(fabrique.session(member)), session, body)

        assert response.status_code == 422, response.text

    async def test_a_session_out_of_the_cooking_is_refused_with_its_state(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, gratin, _ = two_dishes(fabrique)
        fabrique.admin.execute("update public.cook_session set state = 'paused' where id = %s", (session,))

        response = await post_finish(
            application, cookie(fabrique.session(member)), session, {str(gratin): True}
        )

        assert response.status_code == 409, response.text
        assert (response.json()["code"], response.json()["state"]) == ("session_etat_incompatible", "paused")

    async def test_another_household_finds_no_session(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, _, gratin, _ = two_dishes(fabrique)
        stranger = cookie(fabrique.session(fabrique.personne(fabrique.foyer()).id))

        response = await post_finish(application, stranger, session, {str(gratin): True})

        assert response.status_code == 404, response.text
        assert response.json()["code"] == "session_introuvable"
