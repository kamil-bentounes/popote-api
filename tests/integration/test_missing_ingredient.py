"""« Il me manque un ingrédient » (spec § 11.2 « Un souci », § 9.4 ; S11c).

Sans choix, Popote dit ce qu'on peut faire : un remplaçant sûr (celui de « Pas trouvé », qui respecte les
allergies), continuer sans un ingrédient mineur, retirer ses recettes si aucune de leurs étapes n'est
commencée ; s'il n'y a rien de tout cela, elle note le manque et la cuisine continue. Un choix l'écrit.
En SQL, puis de bout en bout par `POST /api/v1/cooking-sessions/{id}/problems`. Données inventées ; un foyer
neuf par cas.
"""

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from _client import application_de_test, client_de, cookie
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique
from _plan import one, wait_until_blocked
from test_failed_step import FAILED, menu, set_step, states, two_dishes
from test_kitchen_cards import STARTED_AT, timer
from test_plan_current_http import household_of
from test_replan_triggers import replans
from test_skip_and_pause import LATER, gestures, paused, post, written
from test_step_done import call

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

MISSING = "select public.cuisiner_signale_un_manque(%s, %s, %s, %s, %s, %s)"


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


class Pantry:
    """Les aliments du référentiel que les deux plats demandent."""

    def __init__(self, fabrique: Fabrique) -> None:
        def ciqual(code: str) -> UUID:
            food: UUID = one(
                fabrique, "select id from public.food where source = 'ciqual' and source_code = %s", code
            )["id"]
            return food

        self.spinach = ciqual("20059")
        self.frozen_spinach = ciqual("20083")
        self.onion, self.frozen_onion = ciqual("20034"), ciqual("20235")
        self.leek = ciqual("20039")
        self.raw_rice, self.cooked_rice = ciqual("9100"), ciqual("9104")
        # Des aliments sans voisin : aucun remplaçant.
        self.pasta, self.nutmeg, self.lettuce, self.salt = (
            food
            for (food,) in fabrique.admin.execute(
                "select id from public.food where source = 'ciqual'"
                " and source_code not in (select source_code from private.cuisiner_voisins())"
                " order by source_code limit 4"
            ).fetchall()
        )


@pytest.fixture
def pantry(fabrique: Fabrique) -> Pantry:
    return Pantry(fabrique)


def ingredient(fabrique: Fabrique, recipe: UUID, food: UUID, grams: int | None) -> None:
    fabrique.admin.execute(
        "insert into public.recipe_ingredient"
        " (recipe_id, ordinal, raw_text, food_id, qty, unit, grams_reference)"
        " values (%s, (select count(*) from public.recipe_ingredient where recipe_id = %s), 'un ingrédient',"
        " %s, %s, %s, %s)",
        (recipe, recipe, food, grams, None if grams is None else "g", grams),
    )


def pieces(fabrique: Fabrique, recipe: UUID, food: UUID, count: float) -> None:
    fabrique.admin.execute(
        "insert into public.recipe_ingredient (recipe_id, ordinal, raw_text, food_id, qty)"
        " values (%s, (select count(*) from public.recipe_ingredient where recipe_id = %s), 'un ingrédient',"
        " %s, %s)",
        (recipe, recipe, food, count),
    )


def kitchen(fabrique: Fabrique, pantry: Pantry) -> tuple[UUID, UUID, UUID, UUID]:
    """Les deux plats de `two_dishes`, pour deux parts écrites. Le gratin (râpé, au four, servi) : 800 g
    d'épinards, 400 g de pâtes, de la muscade sans quantité. La salade (lavée, assaisonnée, la carte du
    cuisinier 2) : 200 g de laitue, 5 g de sel, sous 5 % du plat."""
    session, member, gratin, salad = two_dishes(fabrique)
    ingredient(fabrique, gratin, pantry.spinach, 800)
    ingredient(fabrique, gratin, pantry.pasta, 400)
    ingredient(fabrique, gratin, pantry.nutmeg, None)
    ingredient(fabrique, salad, pantry.lettuce, 200)
    ingredient(fabrique, salad, pantry.salt, 5)
    return session, member, gratin, salad


def salad_not_started(fabrique: Fabrique, session: UUID) -> None:
    """La salade n'est pas lavée : son lavage est la carte du cuisinier 2, rien d'autre n'est commencé."""
    set_step(fabrique, session, "wash", "todo", None)


def missing(
    fabrique: Fabrique,
    person: UUID,
    session: UUID,
    step_id: str,
    food: UUID,
    choice: str | None = None,
    replacement: UUID | None = None,
    *,
    key: UUID | None = None,
    connection: psycopg.Connection[Any] | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = call(
        connection or fabrique.admin,
        person,
        MISSING,
        session,
        key or uuid4(),
        step_id,
        food,
        choice,
        replacement,
    )
    return result


def substitutions(fabrique: Fabrique, session: UUID) -> list[tuple[Any, ...]]:
    return fabrique.admin.execute(
        "select recipe_id, from_food_id, to_food_id, to_amount, to_unit from public.cook_substitution"
        " where session_id = %s order by recipe_id, from_food_id",
        (session,),
    ).fetchall()


def overrides(fabrique: Fabrique, session: UUID) -> list[tuple[Any, ...]]:
    return fabrique.admin.execute(
        "select food_id, mode from public.cook_need_override where session_id = %s order by food_id",
        (session,),
    ).fetchall()


def epoch_of(fabrique: Fabrique, session: UUID) -> int:
    epoch: int = one(fabrique, "select inputs_epoch from public.cook_session where id = %s", session)[
        "inputs_epoch"
    ]
    return epoch


def everything(fabrique: Fabrique, session: UUID) -> list[Any]:
    """Tout ce que le geste peut écrire : la cuisine, le menu, les remplacements, les « sans », les
    recalculs."""
    return [
        written(fabrique, session),
        menu(fabrique, session),
        substitutions(fabrique, session),
        overrides(fabrique, session),
        replans(fabrique, session),
    ]


@contextmanager
def allergic_to_sulphites(fabrique: Fabrique, food: UUID) -> Iterator[psycopg.Connection[Any]]:
    """Le double de test de R10 : le foyer a dit une allergie aux sulfites, que `food` contient. Une connexion
    à part, dans une transaction annulée à la fin : les autres bancs ne voient rien."""
    with connecte(DSN_ADMIN) as connection, connection.transaction(force_rollback=True):
        connection.execute(
            "create or replace function private.allergies_du_foyer(p_household uuid)"
            " returns table (allergen text) language sql stable set search_path = '' as $$"
            " select 'sulphite'::text $$"
        )
        connection.execute(
            "create or replace function private.allergies_connues(p_household uuid)"
            " returns boolean language sql stable set search_path = '' as $$ select true $$"
        )
        connection.execute(
            "insert into public.food_allergen (food_id, contains, unverifiable)"
            " values (%s, array['sulphite'], '{}')"
            " on conflict (food_id) do update set contains = array['sulphite'], unverifiable = '{}'",
            (food,),
        )
        yield connection


class TestTheQuestion:
    def test_a_safe_neighbour_is_offered_and_nothing_is_written(
        self, fabrique: Fabrique, pantry: Pantry
    ) -> None:
        session, member, gratin, _ = kitchen(fabrique, pantry)
        before = everything(fabrique, session)

        result = missing(fabrique, member, session, "serve", pantry.spinach)

        assert result == {
            "status": "ok",
            "outcome": "options",
            "step_id": "serve",
            "food_id": str(pantry.spinach),
            "replacement": {
                "food_id": str(pantry.frozen_spinach),
                "name": "Épinard surgelé",
                "quantities": [{"amount": 800, "unit": "g"}],
            },
            "allergies_known": False,
            "can_continue_without": False,
            "can_drop_recipe": False,
            "recipe_ids": [str(gratin)],
            "state": "cooking",
            "finished": None,
        }
        assert everything(fabrique, session) == before

    def test_the_replacement_is_named_and_counted_as_on_the_shopping_list(
        self, fabrique: Fabrique, pantry: Pantry
    ) -> None:
        # « Oignon, surgelé, cru » se dit « Oignon surgelé », et une pièce entamée s'achète entière.
        session, member, gratin, _ = kitchen(fabrique, pantry)
        pieces(fabrique, gratin, pantry.onion, 1.5)

        result = missing(fabrique, member, session, "serve", pantry.onion)

        assert result["replacement"] == {
            "food_id": str(pantry.frozen_onion),
            "name": "Oignon surgelé",
            "quantities": [{"amount": 2, "unit": "piece"}],
        }

    def test_without_any_choice_the_lack_is_noted_and_the_cooking_goes_on(
        self, fabrique: Fabrique, pantry: Pantry
    ) -> None:
        # Les pâtes comptent, n'ont pas de voisin, et le gratin est commencé.
        session, member, _, _ = kitchen(fabrique, pantry)
        cooking_before = [states(fabrique, session), menu(fabrique, session)]

        result = missing(fabrique, member, session, "serve", pantry.pasta)

        assert (result["outcome"], result["replacement"]) == ("noted", None)
        assert (result["can_continue_without"], result["can_drop_recipe"]) == (False, False)
        [(_, person, kind, target, _, _, written_result)] = gestures(fabrique, session)
        assert (person, kind, target, written_result) == (member, "missing", f"serve {pantry.pasta}", result)
        assert [states(fabrique, session), menu(fabrique, session)] == cooking_before
        assert replans(fabrique, session) == []

    @pytest.mark.parametrize(("step_id", "food"), [("serve", "nutmeg"), ("toss", "salt")])
    def test_an_ingredient_without_quantity_or_under_five_percent_can_be_done_without(
        self, fabrique: Fabrique, pantry: Pantry, step_id: str, food: str
    ) -> None:
        session, member, _, _ = kitchen(fabrique, pantry)

        result = missing(fabrique, member, session, step_id, getattr(pantry, food))

        assert (result["outcome"], result["can_continue_without"]) == ("options", True)

    def test_a_recipe_with_no_step_started_can_be_dropped_from_its_first_card(
        self, fabrique: Fabrique, pantry: Pantry
    ) -> None:
        # Le lavage est la carte en main de celui qui dit le manque : il ne l'a pas commencé.
        session, member, _, salad = kitchen(fabrique, pantry)
        salad_not_started(fabrique, session)

        result = missing(fabrique, member, session, "wash", pantry.lettuce)

        assert (result["outcome"], result["can_drop_recipe"], result["recipe_ids"]) == (
            "options",
            True,
            [str(salad)],
        )

    @pytest.mark.parametrize("started", ["done", "in_hand", "timer"])
    def test_another_step_started_keeps_the_recipe(
        self, fabrique: Fabrique, pantry: Pantry, started: str
    ) -> None:
        # Le lavage fini, ou en main du cuisinier 2 quand le manque est dit sur l'assaisonnement, ou
        # l'assaisonnement au minuteur quand il est dit sur le lavage.
        session, member, _, _ = kitchen(fabrique, pantry)
        salad_not_started(fabrique, session)
        if started == "done":
            set_step(fabrique, session, "wash", "done", STARTED_AT + timedelta(minutes=5))
        if started == "timer":
            timer(fabrique, session, "toss", ends_at=LATER)

        result = missing(fabrique, member, session, "wash" if started == "timer" else "toss", pantry.lettuce)

        assert result["can_drop_recipe"] is False

    def test_an_ingredient_named_by_its_replacement_is_the_replacement(
        self, fabrique: Fabrique, pantry: Pantry
    ) -> None:
        session, member, _, _ = kitchen(fabrique, pantry)
        missing(fabrique, member, session, "serve", pantry.spinach, "replace", pantry.frozen_spinach)

        frozen = missing(fabrique, member, session, "serve", pantry.frozen_spinach)
        fresh = missing(fabrique, member, session, "serve", pantry.spinach)

        assert frozen["replacement"]["food_id"] == str(pantry.spinach)
        assert fresh == {"status": "ingredient_hors_etape"}


class TestReplace:
    def test_the_recipes_note_the_replacement_as_much_as_the_original(
        self, fabrique: Fabrique, pantry: Pantry
    ) -> None:
        session, member, gratin, _ = kitchen(fabrique, pantry)
        before = epoch_of(fabrique, session)

        result = missing(fabrique, member, session, "serve", pantry.spinach, "replace", pantry.frozen_spinach)

        assert (result["status"], result["outcome"]) == ("ok", "replaced")
        assert substitutions(fabrique, session) == [(gratin, pantry.spinach, pantry.frozen_spinach, 800, "g")]
        assert epoch_of(fabrique, session) == before
        assert replans(fabrique, session) == []

    def test_going_back_to_the_original_forgets_the_replacement(
        self, fabrique: Fabrique, pantry: Pantry
    ) -> None:
        session, member, _, _ = kitchen(fabrique, pantry)
        missing(fabrique, member, session, "serve", pantry.spinach, "replace", pantry.frozen_spinach)

        missing(fabrique, member, session, "serve", pantry.frozen_spinach, "replace", pantry.spinach)

        assert substitutions(fabrique, session) == []

    def test_cooked_rice_for_raw_rice_is_offered_and_noted_at_its_cooking_yield(
        self, fabrique: Fabrique, pantry: Pantry
    ) -> None:
        session, member, gratin, _ = kitchen(fabrique, pantry)
        ingredient(fabrique, gratin, pantry.raw_rice, 200)

        question = missing(fabrique, member, session, "serve", pantry.raw_rice)
        missing(fabrique, member, session, "serve", pantry.raw_rice, "replace", pantry.cooked_rice)

        assert question["replacement"]["quantities"] == [{"amount": 500, "unit": "g"}]
        assert (gratin, pantry.raw_rice, pantry.cooked_rice, 500, "g") in substitutions(fabrique, session)

    def test_a_food_that_was_not_offered_is_refused(self, fabrique: Fabrique, pantry: Pantry) -> None:
        session, member, _, _ = kitchen(fabrique, pantry)
        before = everything(fabrique, session)

        assert missing(fabrique, member, session, "serve", pantry.spinach, "replace", pantry.leek) == {
            "status": "remplacant_refuse"
        }
        assert everything(fabrique, session) == before

    def test_a_neighbour_holding_an_allergen_of_the_household_is_neither_offered_nor_taken(
        self, fabrique: Fabrique, pantry: Pantry
    ) -> None:
        session, member, _, _ = kitchen(fabrique, pantry)

        with allergic_to_sulphites(fabrique, pantry.frozen_spinach) as connection:
            question = missing(fabrique, member, session, "serve", pantry.spinach, connection=connection)
            taken = missing(
                fabrique,
                member,
                session,
                "serve",
                pantry.spinach,
                "replace",
                pantry.frozen_spinach,
                connection=connection,
            )

        assert (question["outcome"], question["replacement"], question["allergies_known"]) == (
            "noted",
            None,
            True,
        )
        assert taken == {"status": "remplacant_refuse"}


class TestWithout:
    def test_a_minor_ingredient_leaves_the_session_needs(self, fabrique: Fabrique, pantry: Pantry) -> None:
        session, member, _, _ = kitchen(fabrique, pantry)

        result = missing(fabrique, member, session, "toss", pantry.salt, "without")

        assert (result["status"], result["outcome"]) == ("ok", "without")
        assert overrides(fabrique, session) == [(pantry.salt, "without")]
        needs = fabrique.admin.execute(
            "select food_id from private.cuisiner_besoins(%s) where session_id = %s",
            (household_of(fabrique, session), session),
        ).fetchall()
        assert (pantry.salt,) not in needs
        assert (pantry.lettuce,) in needs

    def test_an_ingredient_that_counts_cannot_be_done_without(
        self, fabrique: Fabrique, pantry: Pantry
    ) -> None:
        session, member, _, _ = kitchen(fabrique, pantry)
        before = everything(fabrique, session)

        assert missing(fabrique, member, session, "serve", pantry.spinach, "without") == {
            "status": "ingredient_majeur"
        }
        assert everything(fabrique, session) == before


class TestDropRecipe:
    def test_the_recipe_leaves_the_menu_and_the_plan_is_redone(
        self, fabrique: Fabrique, pantry: Pantry
    ) -> None:
        session, member, _, salad = kitchen(fabrique, pantry)
        salad_not_started(fabrique, session)

        result = missing(fabrique, member, session, "wash", pantry.lettuce, "drop_recipe")

        assert (result["outcome"], result["recipe_ids"], result["state"]) == (
            "recipe_dropped",
            [str(salad)],
            "cooking",
        )
        assert [dropped is not None for _, dropped in menu(fabrique, session)] == [False, True]
        assert {states(fabrique, session)[step_id] for step_id in ("wash", "toss")} == {"dropped"}
        assert replans(fabrique, session) == ["retiree"]

    def test_the_last_recipe_dropped_stops_the_cooking(self, fabrique: Fabrique, pantry: Pantry) -> None:
        session, member, _, _ = kitchen(fabrique, pantry)
        call(fabrique.admin, member, FAILED, session, uuid4(), "bake", "drop")
        salad_not_started(fabrique, session)

        result = missing(fabrique, member, session, "wash", pantry.lettuce, "drop_recipe")

        assert (result["state"], result["finished"]) == ("stopped", None)

    def test_a_recipe_started_is_kept(self, fabrique: Fabrique, pantry: Pantry) -> None:
        session, member, _, _ = kitchen(fabrique, pantry)
        before = everything(fabrique, session)

        assert missing(fabrique, member, session, "toss", pantry.lettuce, "drop_recipe") == {
            "status": "recette_commencee"
        }
        assert everything(fabrique, session) == before


class TestReplay:
    def test_the_same_key_answers_the_same_without_writing(self, fabrique: Fabrique, pantry: Pantry) -> None:
        session, member, _, _ = kitchen(fabrique, pantry)
        key = uuid4()
        first = missing(fabrique, member, session, "toss", pantry.salt, "without", key=key)
        fabrique.admin.execute("delete from public.cook_need_override where session_id = %s", (session,))

        assert missing(fabrique, member, session, "toss", pantry.salt, "without", key=key) == first
        assert overrides(fabrique, session) == []

    def test_the_same_key_for_another_gesture_is_taken(self, fabrique: Fabrique, pantry: Pantry) -> None:
        session, member, _, _ = kitchen(fabrique, pantry)
        key = uuid4()
        missing(fabrique, member, session, "toss", pantry.salt, "without", key=key)

        for other in (
            ("toss", pantry.lettuce, "without", None),
            ("serve", pantry.spinach, "replace", pantry.frozen_spinach),
            ("toss", pantry.salt, None, None),
        ):
            assert missing(fabrique, member, session, *other, key=key) == {"status": "identifiant_pris"}

    def test_the_key_of_another_account_is_refused(self, fabrique: Fabrique, pantry: Pantry) -> None:
        session, member, _, _ = kitchen(fabrique, pantry)
        other = fabrique.personne(household_of(fabrique, session)).id
        key = uuid4()
        missing(fabrique, member, session, "toss", pantry.salt, "without", key=key)

        assert missing(fabrique, other, session, "toss", pantry.salt, "without", key=key) == {
            "status": "geste_d_un_autre_compte"
        }


class TestRefusals:
    def test_a_food_the_step_does_not_call_for(self, fabrique: Fabrique, pantry: Pantry) -> None:
        session, member, _, _ = kitchen(fabrique, pantry)

        assert missing(fabrique, member, session, "serve", pantry.lettuce) == {
            "status": "ingredient_hors_etape"
        }

    @pytest.mark.parametrize("step_id", ["nowhere", "toss"])
    def test_a_step_unknown_or_dropped_is_out_of_date(
        self, fabrique: Fabrique, pantry: Pantry, step_id: str
    ) -> None:
        session, member, _, _ = kitchen(fabrique, pantry)
        set_step(fabrique, session, "toss", "dropped", None)

        assert missing(fabrique, member, session, step_id, pantry.salt) == {"status": "plan_perime"}

    def test_out_of_the_cooking_nothing_changes(self, fabrique: Fabrique, pantry: Pantry) -> None:
        session, member, _, _ = kitchen(fabrique, pantry)
        paused(fabrique, session)
        before = everything(fabrique, session)

        assert missing(fabrique, member, session, "toss", pantry.salt, "without") == {
            "status": "session_etat_incompatible",
            "state": "paused",
        }
        assert everything(fabrique, session) == before

    def test_another_household_finds_no_session(self, fabrique: Fabrique, pantry: Pantry) -> None:
        session, _, _, _ = kitchen(fabrique, pantry)
        stranger = fabrique.personne(fabrique.foyer()).id

        assert missing(fabrique, stranger, session, "toss", pantry.salt) == {"status": "session_introuvable"}

    @pytest.mark.parametrize(
        ("choice", "replacement"), [("replace", None), ("without", "leek"), (None, "leek"), ("burn", None)]
    )
    def test_a_choice_out_of_shape_is_invalid(
        self, fabrique: Fabrique, pantry: Pantry, choice: str | None, replacement: str | None
    ) -> None:
        session, member, _, _ = kitchen(fabrique, pantry)
        food = None if replacement is None else getattr(pantry, replacement)

        assert missing(fabrique, member, session, "serve", pantry.spinach, choice, food) == {
            "status": "parametre_invalide"
        }


class TestTwoPhones:
    def test_two_drops_at_once_drop_the_recipe_once(self, fabrique: Fabrique, pantry: Pantry) -> None:
        session, member, _, _ = kitchen(fabrique, pantry)
        salad_not_started(fabrique, session)
        results: list[dict[str, Any]] = []

        def drop() -> None:
            with connecte(DSN_ADMIN) as connection:
                result = missing(
                    fabrique, member, session, "wash", pantry.lettuce, "drop_recipe", connection=connection
                )
                results.append(result)

        with connecte(DSN_ADMIN) as holder, holder.transaction():
            holder.execute("select 1 from public.cook_session where id = %s for update", (session,))
            phones = [threading.Thread(target=drop) for _ in range(2)]
            for phone in phones:
                phone.start()
            wait_until_blocked(fabrique, "cuisiner_signale_un_manque", connections=2)
        for phone in phones:
            phone.join(10)

        assert sorted(result["status"] for result in results) == ["ok", "plan_perime"]
        assert replans(fabrique, session) == ["retiree"]


class TestTheRoute:
    async def test_the_question_answers_what_can_be_done(
        self, application: httpx.AsyncClient, fabrique: Fabrique, pantry: Pantry
    ) -> None:
        session, member, gratin, _ = kitchen(fabrique, pantry)

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "problems",
            {
                "key": str(uuid4()),
                "kind": "missing_ingredient",
                "step_id": "serve",
                "food_id": str(pantry.spinach),
            },
        )

        assert response.status_code == 200, response.text
        assert response.json() == {
            "outcome": "options",
            "step_id": "serve",
            "food_id": str(pantry.spinach),
            "replacement": {
                "food_id": str(pantry.frozen_spinach),
                "name": "Épinard surgelé",
                "quantities": [{"amount": 800, "unit": "g"}],
            },
            "allergies_known": False,
            "can_continue_without": False,
            "can_drop_recipe": False,
            "recipe_ids": [str(gratin)],
            "state": "cooking",
            "finished": None,
        }

    async def test_a_replacement_is_taken(
        self, application: httpx.AsyncClient, fabrique: Fabrique, pantry: Pantry
    ) -> None:
        session, member, gratin, _ = kitchen(fabrique, pantry)

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "problems",
            {
                "key": str(uuid4()),
                "kind": "missing_ingredient",
                "step_id": "serve",
                "food_id": str(pantry.spinach),
                "choice": "replace",
                "replacement_food_id": str(pantry.frozen_spinach),
            },
        )

        assert response.status_code == 200, response.text
        assert response.json()["outcome"] == "replaced"
        assert substitutions(fabrique, session) == [(gratin, pantry.spinach, pantry.frozen_spinach, 800, "g")]

    @pytest.mark.parametrize(
        ("step_id", "food", "choice", "code"),
        [
            ("serve", "spinach", "without", "ingredient_majeur"),
            ("toss", "lettuce", "drop_recipe", "recette_commencee"),
            ("serve", "lettuce", None, "ingredient_hors_etape"),
            ("nowhere", "lettuce", None, "plan_perime"),
        ],
    )
    async def test_a_choice_that_cannot_be_is_409(
        self,
        application: httpx.AsyncClient,
        fabrique: Fabrique,
        pantry: Pantry,
        step_id: str,
        food: str,
        choice: str | None,
        code: str,
    ) -> None:
        session, member, _, _ = kitchen(fabrique, pantry)

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "problems",
            {
                "key": str(uuid4()),
                "kind": "missing_ingredient",
                "step_id": step_id,
                "food_id": str(getattr(pantry, food)),
                "choice": choice,
            },
        )

        assert (response.status_code, response.json()["code"]) == (409, code)

    async def test_a_replacement_not_offered_is_409(
        self, application: httpx.AsyncClient, fabrique: Fabrique, pantry: Pantry
    ) -> None:
        session, member, _, _ = kitchen(fabrique, pantry)

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "problems",
            {
                "key": str(uuid4()),
                "kind": "missing_ingredient",
                "step_id": "serve",
                "food_id": str(pantry.spinach),
                "choice": "replace",
                "replacement_food_id": str(pantry.leek),
            },
        )

        assert (response.status_code, response.json()["code"]) == (409, "remplacant_refuse")

    @pytest.mark.parametrize(
        "body",
        [
            {"choice": "replace"},
            {"choice": "without", "replacement_food_id": str(uuid4())},
            {"replacement_food_id": str(uuid4())},
            {"choice": "redo"},
        ],
    )
    async def test_a_choice_out_of_shape_is_422(
        self, application: httpx.AsyncClient, fabrique: Fabrique, pantry: Pantry, body: dict[str, Any]
    ) -> None:
        session, member, _, _ = kitchen(fabrique, pantry)

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "problems",
            {
                "key": str(uuid4()),
                "kind": "missing_ingredient",
                "step_id": "serve",
                "food_id": str(pantry.spinach),
            }
            | body,
        )

        assert response.status_code == 422, response.text
