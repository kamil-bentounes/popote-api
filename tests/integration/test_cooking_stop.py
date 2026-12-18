"""« Arrêter la session » (spec § 11.6 et § 12.4 ; S12a2 ; critères 22 et 33).

Popote demande, pour chaque recette pas finie, si elle est cuite : les cuites vont au rangement, les autres ne
sont pas dressées. Une recette commencée et pas cuite montre la carte du placard de ce qu'elle a pris, retiré
à l'arrêt ; une recette pas commencée laisse ses ingrédients au placard. Sans recette cuite, la session est
arrêtée et « Nouvelle session » est libre. En SQL, puis de bout en bout par `GET …/stop-preview` et
`POST …/stops`. Données inventées ; un foyer neuf par cas.

Le banc : celui de « Terminer quand même » (`two_dishes`), où la soupe est finie et le gratin, commencé par
le hachage qu'il partage avec la soupe, ne l'est pas. Pour deux parts : le gratin prend 400 g de riz et deux
oignons, la soupe 200 g de riz ; le placard tient 1 kg de riz et cinq oignons.
"""

import threading
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _connexions import DSN_ADMIN, DSN_API, connecte
from _dressage import Table
from _fabrique import Fabrique
from _plan import ready_session, start_cooking, wait_until_blocked
from psycopg.types.json import Jsonb
from test_cooking_end import END, cooked, session_row, timer_row
from test_forced_finish import dish_step, two_dishes
from test_kitchen_cards import STARTED_AT, timer
from test_plan_current_http import household_of
from test_plan_jobs_http import WRITE
from test_rangement_route import bought_to_confirm, left_of
from test_step_done import call

from popote_api.domain.rangement import Consume, SetTo
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

ASK = "select public.cuisiner_avant_l_arret(%s)"
STOP = "select public.cuisiner_arrete_la_session(%s, %s, %s, %s, %s)"


@dataclass(frozen=True)
class Stove:
    session: UUID
    household: UUID
    member: UUID
    gratin: UUID
    soup: UUID
    rice: UUID
    onion: UUID


@pytest.fixture
def cooking(table: Table) -> Iterator[Stove]:
    built = stove(table)
    yield built
    # Avant les aliments du banc, que `table` retire.
    table.fabrique.admin.execute(
        "delete from public.recipe_ingredient where recipe_id = any(%s)", ([built.gratin, built.soup],)
    )


def stove(table: Table) -> Stove:
    fabrique = table.fabrique
    session, member, gratin, soup = two_dishes(fabrique)
    household = household_of(fabrique, session)
    onion = table.kitchen.food("oignon")
    table.kitchen.ingredient(gratin, 1, "400 g de riz", food=table.rice, quantity=400, unit="g", grams=400)
    table.kitchen.ingredient(gratin, 2, "2 oignons", food=onion, quantity=2, grams=200)
    table.kitchen.ingredient(soup, 1, "200 g de riz", food=table.rice, quantity=200, unit="g", grams=200)
    for food, quantity, unit in ((table.rice, 1000, "g"), (onion, 5, None)):
        fabrique.admin.execute(
            "insert into public.stock_item (household_id, label, food_id, quantity, unit, location)"
            " values (%s, 'Au placard', %s, %s, %s, 'placard')",
            (household, food, quantity, unit),
        )
    return Stove(session, household, member, gratin, soup, table.rice, onion)


def not_begun(fabrique: Fabrique, stove: Stove) -> None:
    """Le hachage n'est plus que celui de la soupe : rien du gratin n'est fait."""
    fabrique.admin.execute(
        "update public.cook_step_state set recipe_ids = %s where session_id = %s and step_id = 'chop'",
        ([stove.soup], stove.session),
    )


def soup_not_done(fabrique: Fabrique, stove: Stove) -> None:
    fabrique.admin.execute(
        "update public.cook_step_state set state = 'skipped', done_at = null"
        " where session_id = %s and step_id = 'soup'",
        (stove.session,),
    )


def held(fabrique: Fabrique, stove: Stove) -> tuple[Decimal, Decimal]:
    row = fabrique.admin.execute(
        "select coalesce(sum(quantity) filter (where food_id = %s), 0),"
        " coalesce(sum(quantity) filter (where food_id = %s), 0)"
        " from public.stock_item where household_id = %s",
        (stove.rice, stove.onion, stove.household),
    ).fetchone()
    assert row is not None
    return row[0], row[1]


def asked(fabrique: Fabrique, person: UUID, session: UUID, now: datetime = END) -> dict[str, Any]:
    result: dict[str, Any] = call(fabrique.admin, person, ASK, session, now=now)
    return result


def ask(recipe: UUID, *, started: bool) -> dict[str, Any]:
    return {"recipe_id": str(recipe), "started": started}


def stop(
    person: UUID,
    session: UUID,
    answers: dict[UUID, Any],
    debited: Sequence[UUID] = (),
    debits: Sequence[Consume | SetTo] = (),
    now: datetime = END,
) -> dict[str, Any]:
    with connecte(DSN_API) as api, api.transaction():
        api.execute("select set_config('popote.maintenant', %s, true)", (now.isoformat(),))
        row = api.execute(
            STOP,
            (
                person,
                session,
                Jsonb({str(recipe): answer for recipe, answer in answers.items()}),
                list(debited),
                Jsonb([debit.as_json() for debit in debits]),
            ),
        ).fetchone()
    assert row is not None
    return row[0]  # type: ignore[return-value]


def dressed(fabrique: Fabrique, session: UUID) -> list[tuple[UUID, bool]]:
    rows = fabrique.admin.execute(
        "select recipe_id, cooked from public.cook_dressing_recipe where session_id = %s order by recipe_id",
        (session,),
    ).fetchall()
    return sorted((row[0], row[1]) for row in rows)


class TestWhatIsAsked:
    def test_the_recipes_not_finished_are_asked_with_whether_they_began(
        self, table: Table, cooking: Stove
    ) -> None:

        assert asked(table.fabrique, cooking.member, cooking.session) == {
            "status": "ok",
            "recipes": [ask(cooking.gratin, started=True)],
        }

    def test_a_recipe_nothing_of_which_was_done_has_not_begun(self, table: Table, cooking: Stove) -> None:
        not_begun(table.fabrique, cooking)

        assert asked(table.fabrique, cooking.member, cooking.session)["recipes"] == [
            ask(cooking.gratin, started=False)
        ]

    def test_a_card_in_the_hands_of_a_cook_has_begun(self, table: Table, cooking: Stove) -> None:
        not_begun(table.fabrique, cooking)
        dish_step(table.fabrique, cooking.session, "grate", 4, 1, (cooking.gratin,))

        assert asked(table.fabrique, cooking.member, cooking.session)["recipes"] == [
            ask(cooking.gratin, started=True)
        ]

    def test_a_dish_in_the_oven_has_begun(self, table: Table, cooking: Stove) -> None:
        not_begun(table.fabrique, cooking)
        dish_step(table.fabrique, cooking.session, "bake", 4, None, (cooking.gratin,), nature="alone")
        timer(table.fabrique, cooking.session, "bake", END + timedelta(minutes=5))

        assert asked(table.fabrique, cooking.member, cooking.session)["recipes"] == [
            ask(cooking.gratin, started=True)
        ]

    def test_in_the_order_of_the_menu_without_the_dropped_ones(self, table: Table, cooking: Stove) -> None:
        soup_not_done(table.fabrique, cooking)
        assert asked(table.fabrique, cooking.member, cooking.session)["recipes"] == [
            ask(cooking.gratin, started=True),
            ask(cooking.soup, started=True),
        ]
        table.fabrique.admin.execute(
            "update public.cook_session_recipe set dropped_at = %s where session_id = %s and recipe_id = %s",
            (STARTED_AT, cooking.session, cooking.gratin),
        )

        assert asked(table.fabrique, cooking.member, cooking.session)["recipes"] == [
            ask(cooking.soup, started=True)
        ]

    def test_a_paused_session_is_asked_too(self, table: Table, cooking: Stove) -> None:
        table.fabrique.admin.execute(
            "update public.cook_session set state = 'paused' where id = %s", (cooking.session,)
        )

        assert asked(table.fabrique, cooking.member, cooking.session)["status"] == "ok"

    def test_a_session_out_of_the_cooking_and_another_household_are_refused(
        self, table: Table, cooking: Stove
    ) -> None:
        stranger = table.fabrique.personne(table.fabrique.foyer()).id
        assert asked(table.fabrique, stranger, cooking.session) == {"status": "session_introuvable"}
        table.fabrique.admin.execute(
            "update public.cook_session set state = 'to_store' where id = %s", (cooking.session,)
        )

        assert asked(table.fabrique, cooking.member, cooking.session) == {
            "status": "session_etat_incompatible",
            "state": "to_store",
        }


class TestTheStop:
    def test_a_gratin_not_cooked_nor_begun_is_not_dressed_and_leaves_the_pantry(
        self, table: Table, cooking: Stove
    ) -> None:
        # Critère 22.
        not_begun(table.fabrique, cooking)

        result = stop(cooking.member, cooking.session, {cooking.gratin: False})

        assert result["status"] == "ok"
        assert result["state"] == "to_store"
        assert cooked(table.fabrique, cooking.session) == [False, True]
        assert dressed(table.fabrique, cooking.session) == sorted(
            [(cooking.gratin, False), (cooking.soup, True)]
        )
        assert held(table.fabrique, cooking) == (1000, 5)

    def test_nothing_cooked_stops_after_the_pantry_and_frees_a_new_session(
        self, table: Table, cooking: Stove
    ) -> None:
        # Critère 33.
        soup_not_done(table.fabrique, cooking)

        result = stop(
            cooking.member,
            cooking.session,
            {cooking.gratin: False, cooking.soup: False},
            debited=(cooking.gratin, cooking.soup),
            debits=(Consume(cooking.rice, "mass", Decimal(600)), SetTo(cooking.onion, "count", Decimal(4))),
        )

        assert result == {"status": "ok", "state": "stopped", "finished": None}
        assert session_row(table.fabrique, cooking.session) == ("stopped", END)
        assert held(table.fabrique, cooking) == (400, 4)
        assert dressed(table.fabrique, cooking.session) == []
        start_cooking(table.fabrique, ready_session(table.fabrique, cooking.household), END)

    def test_the_cooked_recipes_are_left_to_storing(self, table: Table, cooking: Stove) -> None:

        result = stop(cooking.member, cooking.session, {cooking.gratin: True})

        assert (result["state"], result["finished"]["planned_min"]) == ("to_store", 100)
        assert cooked(table.fabrique, cooking.session) == [True, True]
        assert held(table.fabrique, cooking) == (1000, 5)

    def test_a_paused_session_stops_and_its_pause_ends_with_it(self, table: Table, cooking: Stove) -> None:
        paused_at = END - timedelta(minutes=30)
        table.fabrique.admin.execute(
            "update public.cook_session set state = 'paused' where id = %s", (cooking.session,)
        )
        table.fabrique.admin.execute(
            "insert into public.cook_pause (session_id, from_at) values (%s, %s)",
            (cooking.session, paused_at),
        )

        result = stop(cooking.member, cooking.session, {cooking.gratin: True})

        assert (result["state"], result["finished"]["real_min"]) == ("to_store", 112 - 30)
        pause = table.fabrique.admin.execute(
            "select to_at from public.cook_pause where session_id = %s", (cooking.session,)
        ).fetchone()
        assert pause == (END,)

    def test_the_timers_still_running_stop_with_it(self, table: Table, cooking: Stove) -> None:
        dish_step(table.fabrique, cooking.session, "bake", 4, None, (cooking.gratin,), nature="alone")
        oven = timer(table.fabrique, cooking.session, "bake", END + timedelta(minutes=5))
        egg = timer(table.fabrique, cooking.session, None, END + timedelta(minutes=2))

        stop(cooking.member, cooking.session, {cooking.gratin: False}, debited=(cooking.gratin,))

        assert timer_row(table.fabrique, oven) == ("cancelled", None)
        assert timer_row(table.fabrique, egg) == ("cancelled", None)

    @pytest.mark.parametrize("answered", [(), ("gratin", "soup"), ("soup",)])
    def test_the_answers_must_be_the_recipes_not_finished(
        self, table: Table, cooking: Stove, answered: tuple[str, ...]
    ) -> None:
        recipes = {"gratin": cooking.gratin, "soup": cooking.soup}

        result = stop(cooking.member, cooking.session, {recipes[name]: True for name in answered})

        assert result == {"status": "recettes_a_revoir"}
        assert session_row(table.fabrique, cooking.session) == ("cooking", None)

    @pytest.mark.parametrize("debited", ["none", "gratin_not_begun"])
    def test_the_pantry_card_must_be_that_of_the_recipes_begun_and_not_cooked(
        self, table: Table, cooking: Stove, debited: str
    ) -> None:
        # La route a lu la carte avant le verrou : un « Fait » de plus entre-temps la change.
        if debited == "gratin_not_begun":
            not_begun(table.fabrique, cooking)

        result = stop(
            cooking.member,
            cooking.session,
            {cooking.gratin: False},
            debited=() if debited == "none" else (cooking.gratin,),
            debits=(Consume(cooking.rice, "mass", Decimal(400)),),
        )

        assert result == {"status": "recettes_a_revoir"}
        assert held(table.fabrique, cooking) == (1000, 5)

    @pytest.mark.parametrize("state", ["to_store", "stopped"])
    def test_a_session_out_of_the_cooking_is_refused(self, table: Table, cooking: Stove, state: str) -> None:
        table.fabrique.admin.execute(
            "update public.cook_session set state = %s where id = %s", (state, cooking.session)
        )

        assert stop(cooking.member, cooking.session, {cooking.gratin: True}) == {
            "status": "session_etat_incompatible",
            "state": state,
        }

    def test_another_household_does_not_find_the_session(self, table: Table, cooking: Stove) -> None:
        stranger = table.fabrique.personne(table.fabrique.foyer()).id

        assert stop(stranger, cooking.session, {cooking.gratin: True}) == {"status": "session_introuvable"}
        assert session_row(table.fabrique, cooking.session) == ("cooking", None)

    def test_a_person_without_a_household_is_refused(self, table: Table, cooking: Stove) -> None:

        assert stop(uuid4(), cooking.session, {cooking.gratin: True}) == {"status": "aucun_foyer"}

    def test_a_person_who_left_while_waiting_for_the_household_stops_nothing(
        self, table: Table, cooking: Stove
    ) -> None:
        results: list[dict[str, Any]] = []

        with connecte(DSN_ADMIN) as holder, holder.transaction():
            holder.execute("select public.verrou_du_foyer(%s)", (cooking.household,))
            phone = stop_elsewhere(results, cooking.member, cooking, debited=(cooking.gratin,))
            wait_until_blocked(table.fabrique, "cuisiner_arrete_la_session")
            holder.execute(
                "update public.user_profile set household_id = %s where id = %s",
                (table.fabrique.foyer(), cooking.member),
            )
        phone.join(10)

        assert results == [{"status": "aucun_foyer"}]
        assert session_row(table.fabrique, cooking.session) == ("cooking", None)

    def test_two_phones_at_once_stop_once(self, table: Table, cooking: Stove) -> None:
        other = table.fabrique.personne(cooking.household).id
        results: list[dict[str, Any]] = []

        with connecte(DSN_ADMIN) as holder, holder.transaction():
            holder.execute("select 1 from public.cook_session where id = %s for update", (cooking.session,))
            phones = [
                stop_elsewhere(results, person, cooking, debited=(cooking.gratin,))
                for person in (cooking.member, other)
            ]
            wait_until_blocked(table.fabrique, "cuisiner_arrete_la_session", connections=2)
        for phone in phones:
            phone.join(10)

        assert sorted(result["status"] for result in results) == ["ok", "session_etat_incompatible"]
        assert held(table.fabrique, cooking) == (600, 5)


def stop_elsewhere(
    results: list[dict[str, Any]], person: UUID, cooking: Stove, debited: Sequence[UUID]
) -> threading.Thread:
    def run() -> None:
        results.append(
            stop(
                person,
                cooking.session,
                {cooking.gratin: False},
                debited=debited,
                debits=(Consume(cooking.rice, "mass", Decimal(400)),),
            )
        )

    phone = threading.Thread(target=run)
    phone.start()
    return phone


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


async def preview(
    application: httpx.AsyncClient, table: Table, cooking: Stove, *not_cooked: UUID
) -> httpx.Response:
    return await application.get(
        f"/api/v1/cooking-sessions/{cooking.session}/stop-preview",
        params={"not_cooked": [str(recipe) for recipe in not_cooked]},
        headers=cookie(table.fabrique.session(cooking.member)),
    )


async def post_stop(
    application: httpx.AsyncClient, table: Table, cooking: Stove, answers: dict[UUID, bool], **body: Any
) -> httpx.Response:
    return await application.post(
        f"/api/v1/cooking-sessions/{cooking.session}/stops",
        json={"cooked": {str(recipe): answer for recipe, answer in answers.items()}} | body,
        headers=cookie(table.fabrique.session(cooking.member)) | WRITE | {"Idempotency-Key": f'"{uuid4()}"'},
    )


def pantry_line(food: UUID, measure: str, before: float, after: float) -> dict[str, Any]:
    return {
        "food_id": str(food),
        "label": "Au placard",
        "measure": measure,
        "before": before,
        "after": after,
        "unit": None,
        "volume": False,
    }


class TestTheRoutes:
    async def test_the_preview_shows_what_the_recipes_begun_and_not_cooked_took(
        self, application: httpx.AsyncClient, table: Table, cooking: Stove
    ) -> None:
        soup_not_done(table.fabrique, cooking)

        response = await preview(application, table, cooking, cooking.gratin, cooking.soup)

        assert response.status_code == 200, response.text
        read = response.json()
        # Les lignes suivent l'ordre du placard, et ces deux-là y sont entrées au même instant.
        read["pantry"]["items"].sort(key=lambda line: line["food_id"])
        assert read == {
            "recipes": [ask(cooking.gratin, started=True), ask(cooking.soup, started=True)],
            "pantry": {
                "items": sorted(
                    [pantry_line(cooking.rice, "mass", 1000, 400), pantry_line(cooking.onion, "count", 5, 3)],
                    key=lambda line: line["food_id"],
                ),
                "uncountable": 0,
            },
        }

    async def test_the_preview_card_leaves_out_what_was_cooked_or_not_begun(
        self, application: httpx.AsyncClient, table: Table, cooking: Stove
    ) -> None:
        not_begun(table.fabrique, cooking)

        response = await preview(application, table, cooking, cooking.gratin)
        alone = await preview(application, table, cooking)

        assert response.status_code == 200, response.text
        assert response.json() == {
            "recipes": [ask(cooking.gratin, started=False)],
            "pantry": {"items": [], "uncountable": 0},
        }
        assert alone.json() == response.json()

    async def test_the_preview_of_a_recipe_not_asked_is_refused_with_those_asked(
        self, application: httpx.AsyncClient, table: Table, cooking: Stove
    ) -> None:

        response = await preview(application, table, cooking, cooking.soup)

        assert response.status_code == 409, response.text
        assert response.json()["code"] == "recettes_a_revoir"
        assert response.json()["recipes"] == [ask(cooking.gratin, started=True)]

    async def test_nothing_cooked_stops_and_takes_what_the_cook_says_from_the_pantry(
        self, application: httpx.AsyncClient, table: Table, cooking: Stove
    ) -> None:
        # Critère 33, de bout en bout : « Il reste 4 oignons ».
        soup_not_done(table.fabrique, cooking)

        response = await post_stop(
            application,
            table,
            cooking,
            {cooking.gratin: False, cooking.soup: False},
            pantry_corrections=[{"food_id": str(cooking.onion), "remaining": 4}],
        )

        assert response.status_code == 200, response.text
        assert response.json() == {"state": "stopped", "finished": None}
        assert held(table.fabrique, cooking) == (400, 4)

    async def test_a_food_to_confirm_brought_home_is_taken_by_the_recipe_begun(
        self, application: httpx.AsyncClient, table: Table, cooking: Stove
    ) -> None:
        """Vérification monde Cuisiner : le gratin commencé, pas cuit, a pris deux des trois pavés de saumon à
        confirmer que la liste a fait entrer sans aliment."""
        salmon = table.kitchen.food("saumon")
        table.kitchen.ingredient(
            cooking.gratin, 3, "2 pavés de saumon", food=salmon, quantity=2, confidence=0.5
        )
        line = bought_to_confirm(table, cooking.household, cooking.gratin, 3, "Pavés de saumon", "3", "u")

        read = (await preview(application, table, cooking, cooking.gratin)).json()
        response = await post_stop(application, table, cooking, {cooking.gratin: False})

        assert {
            "food_id": str(line),
            "label": "Pavés de saumon",
            "measure": "count",
            "before": 3,
            "after": 1,
            "unit": None,
            "volume": False,
        } in read["pantry"]["items"]
        assert response.status_code == 200, response.text
        assert left_of(table, cooking.household, line) == [1]

    async def test_a_food_to_confirm_shelved_by_hand_under_its_name_is_taken_by_the_recipe_begun(
        self, application: httpx.AsyncClient, table: Table, cooking: Stove
    ) -> None:
        """Vérification monde Cuisiner (tour 7) : les pavés de saumon rangés à la main, sans aliment, sont
        ceux de la ligne à confirmer du même nom ; ceux d'un autre nom restent."""
        salmon = table.kitchen.food("saumon")
        table.kitchen.ingredient(
            cooking.gratin, 3, "2 pavés de saumon", food=salmon, quantity=2, confidence=0.5
        )
        line = table.fabrique.admin.execute(
            "select id from public.recipe_ingredient where recipe_id = %s and ordinal = 3", (cooking.gratin,)
        ).fetchone()
        assert line is not None
        for label in ("pavés de SAUMON", "Pavés de cabillaud"):
            table.fabrique.admin.execute(
                "insert into public.stock_item (household_id, label, quantity, unit, location)"
                " values (%s, %s, 3, 'u', 'frigo')",
                (cooking.household, label),
            )

        read = (await preview(application, table, cooking, cooking.gratin)).json()
        response = await post_stop(application, table, cooking, {cooking.gratin: False})

        assert {
            "food_id": str(line[0]),
            "label": "pavés de SAUMON",
            "measure": "count",
            "before": 3,
            "after": 1,
            "unit": None,
            "volume": False,
        } in read["pantry"]["items"]
        assert response.status_code == 200, response.text
        left = table.fabrique.admin.execute(
            "select label, quantity from public.stock_item"
            " where household_id = %s and food_id is null order by label",
            (cooking.household,),
        ).fetchall()
        assert left == [("Pavés de cabillaud", 3), ("pavés de SAUMON", 1)]

    async def test_a_gratin_not_cooked_nor_begun_goes_nowhere_and_takes_nothing(
        self, application: httpx.AsyncClient, table: Table, cooking: Stove
    ) -> None:
        # Critère 22, de bout en bout.
        not_begun(table.fabrique, cooking)

        response = await post_stop(application, table, cooking, {cooking.gratin: False})

        assert response.status_code == 200, response.text
        assert response.json()["state"] == "to_store"
        assert dressed(table.fabrique, cooking.session) == sorted(
            [(cooking.gratin, False), (cooking.soup, True)]
        )
        assert held(table.fabrique, cooking) == (1000, 5)

    async def test_leaving_the_pantry_alone_takes_nothing(
        self, application: httpx.AsyncClient, table: Table, cooking: Stove
    ) -> None:

        response = await post_stop(application, table, cooking, {cooking.gratin: False}, touch_pantry=False)

        assert response.status_code == 200, response.text
        assert held(table.fabrique, cooking) == (1000, 5)

    async def test_answers_for_other_recipes_are_refused_with_those_asked(
        self, application: httpx.AsyncClient, table: Table, cooking: Stove
    ) -> None:

        response = await post_stop(application, table, cooking, {cooking.soup: False})

        assert response.status_code == 409, response.text
        assert response.json()["code"] == "recettes_a_revoir"
        assert response.json()["recipes"] == [ask(cooking.gratin, started=True)]
        assert (session_row(table.fabrique, cooking.session), held(table.fabrique, cooking)) == (
            ("cooking", None),
            (1000, 5),
        )

    async def test_a_correction_off_the_card_is_refused(
        self, application: httpx.AsyncClient, table: Table, cooking: Stove
    ) -> None:
        not_begun(table.fabrique, cooking)

        response = await post_stop(
            application,
            table,
            cooking,
            {cooking.gratin: False},
            pantry_corrections=[{"food_id": str(cooking.onion), "remaining": 4}],
        )

        assert response.status_code == 422, response.text
        assert response.json()["code"] == "correction_hors_carte"
        assert session_row(table.fabrique, cooking.session) == ("cooking", None)

    async def test_more_left_than_there_was_is_refused(
        self, application: httpx.AsyncClient, table: Table, cooking: Stove
    ) -> None:
        # « Il en reste 6 » de 5 oignons : refusé, plutôt qu'un arrêt qui ne retire rien sans le dire.
        soup_not_done(table.fabrique, cooking)

        response = await post_stop(
            application,
            table,
            cooking,
            {cooking.gratin: False, cooking.soup: False},
            pantry_corrections=[{"food_id": str(cooking.onion), "remaining": 6}],
        )

        assert response.status_code == 422, response.text
        assert response.json()["code"] == "correction_au_dela_du_placard"
        assert (session_row(table.fabrique, cooking.session), held(table.fabrique, cooking)) == (
            ("cooking", None),
            (1000, 5),
        )

    async def test_corrections_without_touching_the_pantry_contradict_each_other(
        self, application: httpx.AsyncClient, table: Table, cooking: Stove
    ) -> None:

        response = await post_stop(
            application,
            table,
            cooking,
            {cooking.gratin: False},
            touch_pantry=False,
            pantry_corrections=[{"food_id": str(cooking.onion), "remaining": 4}],
        )

        assert response.status_code == 422, response.text

    async def test_a_session_out_of_the_cooking_is_refused_with_its_state(
        self, application: httpx.AsyncClient, table: Table, cooking: Stove
    ) -> None:
        table.fabrique.admin.execute(
            "update public.cook_session set state = 'to_store' where id = %s", (cooking.session,)
        )

        stopped = await post_stop(application, table, cooking, {cooking.gratin: True})
        previewed = await preview(application, table, cooking)

        for response in (stopped, previewed):
            assert response.status_code == 409, response.text
            assert (response.json()["code"], response.json()["state"]) == (
                "session_etat_incompatible",
                "to_store",
            )

    async def test_another_household_finds_nothing(
        self, application: httpx.AsyncClient, table: Table, cooking: Stove
    ) -> None:
        stranger = replace(cooking, member=table.fabrique.personne(table.fabrique.foyer()).id)

        stopped = await post_stop(application, table, stranger, {cooking.gratin: True})
        previewed = await preview(application, table, stranger)

        assert (stopped.status_code, previewed.status_code) == (404, 404)
        assert session_row(table.fabrique, cooking.session) == ("cooking", None)
