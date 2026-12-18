"""Le dos de la carte (spec § 4.3, § 11.1 ; plan S8b2) : les ingrédients qu'une étape demande, à l'échelle.

`recipe_step_ingredient` lie une étape à des lignes d'ingrédients de sa recette, sous la règle des arcs de la
recette : lus avec elle, posés et retirés par le foyer sur ses recettes, jamais d'une recette à l'autre.
« C'est parti ! » copie les lignes de chaque étape avec les parts de sa recette : corriger la recette ensuite
ne change pas une cuisine commencée. La cuisine les rend à l'échelle, au centième. Données inventées ; chaque
cas a son foyer neuf.
"""

import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import psycopg.errors
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from _plan import add_step, add_to_menu, one
from _suppression import en_tant_que
from test_kitchen_http import read_kitchen
from test_plan_current_http import household_of, pose
from test_plan_worker import kitchen
from test_session_start_http import kitchen_steps, onion_soup, start

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

Ligne = tuple[object, ...]


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


@pytest.fixture
def food(fabrique: Fabrique) -> Iterator[dict[str, Any]]:
    """Un aliment du référentiel, que la liste de courses dit par son nom de tous les jours."""
    butter = one(
        fabrique,
        "insert into public.food (source, source_code, name) values ('ciqual', %s, %s) returning id, name",
        f"test-{secrets.token_hex(8)}",
        "Beurre à 82% MG, doux",
    )
    yield butter | {"everyday_name": "Beurre"}
    fabrique.admin.execute(
        "update public.recipe_ingredient set food_id = null where food_id = %s", (butter["id"],)
    )
    fabrique.admin.execute("update public.recipe_step set food_id = null where food_id = %s", (butter["id"],))
    fabrique.admin.execute("delete from public.food where id = %s", (butter["id"],))


def ingredient(
    fabrique: Fabrique,
    recipe: UUID,
    rank: int,
    text: str,
    *,
    quantity: str | None = None,
    unit: str | None = None,
    food: UUID | None = None,
    confidence: str | None = None,
    state: str | None = None,
) -> UUID:
    row = fabrique.admin.execute(
        "insert into public.recipe_ingredient"
        " (recipe_id, ordinal, raw_text, qty, unit, food_id, confidence, state)"
        " values (%s, %s, %s, %s::numeric, %s, %s, %s::numeric, %s) returning id",
        (recipe, rank, text, quantity, unit, food, confidence, state),
    ).fetchone()
    assert row is not None
    assert isinstance(row[0], UUID)
    return row[0]


def link(fabrique: Fabrique, step: UUID, line: UUID) -> None:
    fabrique.admin.execute(
        "insert into public.recipe_step_ingredient (step_id, ingredient_id) values (%s, %s)", (step, line)
    )


@contextmanager
def as_person(fabrique: Fabrique, person: UUID) -> Iterator[psycopg.Connection[Ligne]]:
    """La connexion d'administration sous la RLS de la personne, dans une transaction toujours annulée."""
    with fabrique.admin.transaction(force_rollback=True):
        en_tant_que(fabrique.admin, person)
        yield fabrique.admin


def links_seen(connection: psycopg.Connection[Ligne], *steps: UUID) -> list[Ligne]:
    return connection.execute(
        "select step_id, ingredient_id from public.recipe_step_ingredient where step_id = any(%s)"
        " order by step_id, ingredient_id",
        (list(steps),),
    ).fetchall()


@pytest.fixture
def catalogue_recipe(fabrique: Fabrique) -> Iterator[UUID]:
    recipe = uuid4()
    fabrique.admin.execute(
        "insert into public.recipe (id, title, origin, visibility, source_url)"
        " values (%s, %s, 'importee', 'publique', %s)",
        (recipe, f"catalogue-{recipe.hex[:8]}", f"https://exemple.test/{recipe}"),
    )
    yield recipe
    fabrique.admin.execute("delete from public.recipe where id = %s", (recipe,))


def line(
    recipe: UUID, text: str, name: str, quantity: float | None, unit: str | None, food: Any = None
) -> dict[str, Any]:
    return {
        "recipe_id": str(recipe),
        "text": text,
        "name": name,
        "quantity": quantity,
        "unit": unit,
        "food": None
        if food is None
        else {"id": str(food["id"]), "name": food["name"], "everyday_name": food["everyday_name"]},
    }


class TestLinks:
    def test_a_household_links_the_steps_of_its_recipe_to_their_ingredients_and_unlinks_them(
        self, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        person = fabrique.personne(household).id
        recipe = fabrique.recette(household)
        step = add_step(fabrique, recipe, 1)
        onions = ingredient(fabrique, recipe, 1, "2 oignons", quantity="2")

        with as_person(fabrique, person) as connection:
            connection.execute(
                "insert into public.recipe_step_ingredient (step_id, ingredient_id) values (%s, %s)",
                (step, onions),
            )
            assert links_seen(connection, step) == [(step, onions)]
            deleted = connection.execute(
                "delete from public.recipe_step_ingredient where step_id = %s", (step,)
            ).rowcount
            assert (deleted, links_seen(connection, step)) == (1, [])

    def test_a_step_is_never_linked_to_an_ingredient_of_another_recipe(self, fabrique: Fabrique) -> None:
        household = fabrique.foyer()
        soup, pie = fabrique.recette(household), fabrique.recette(household)
        step = add_step(fabrique, soup, 1)
        apples = ingredient(fabrique, pie, 1, "3 pommes", quantity="3")

        with pytest.raises(psycopg.errors.CheckViolation), fabrique.admin.transaction():
            link(fabrique, step, apples)
        with (
            pytest.raises(psycopg.errors.CheckViolation),
            as_person(fabrique, fabrique.personne(household).id) as connection,
        ):
            connection.execute(
                "insert into public.recipe_step_ingredient (step_id, ingredient_id) values (%s, %s)",
                (step, apples),
            )

    @pytest.mark.parametrize("owner", ["catalogue", "another household"])
    def test_a_household_neither_links_nor_unlinks_a_recipe_that_is_not_its_own(
        self, fabrique: Fabrique, catalogue_recipe: UUID, owner: str
    ) -> None:
        recipe = catalogue_recipe if owner == "catalogue" else fabrique.recette(fabrique.foyer())
        step = add_step(fabrique, recipe, 1)
        linked, unlinked = (ingredient(fabrique, recipe, rank, f"ligne {rank}") for rank in (1, 2))
        link(fabrique, step, linked)
        person = fabrique.personne(fabrique.foyer()).id

        with as_person(fabrique, person) as connection:
            deleted = connection.execute(
                "delete from public.recipe_step_ingredient where step_id = %s", (step,)
            ).rowcount
            assert deleted == 0
        with pytest.raises(psycopg.errors.InsufficientPrivilege), as_person(fabrique, person) as connection:
            connection.execute(
                "insert into public.recipe_step_ingredient (step_id, ingredient_id) values (%s, %s)",
                (step, unlinked),
            )
        assert links_seen(fabrique.admin, step) == [(step, linked)]

    def test_links_are_read_with_their_recipe(self, fabrique: Fabrique, catalogue_recipe: UUID) -> None:
        mine, other = fabrique.foyer(), fabrique.foyer()
        steps = []
        for recipe in (fabrique.recette(mine), fabrique.recette(other), catalogue_recipe):
            steps.append(add_step(fabrique, recipe, 1))
            link(fabrique, steps[-1], ingredient(fabrique, recipe, 1, "1 citron", quantity="1"))
        own, private, shared = steps

        with as_person(fabrique, fabrique.personne(mine).id) as connection:
            assert [step for step, _ in links_seen(connection, *steps)] == sorted([own, shared])
        assert private in {step for step, _ in links_seen(fabrique.admin, *steps)}

    def test_a_link_is_never_rewritten(self, fabrique: Fabrique) -> None:
        household = fabrique.foyer()
        recipe = fabrique.recette(household)
        step = add_step(fabrique, recipe, 1)
        first, second = (ingredient(fabrique, recipe, rank, f"ligne {rank}") for rank in (1, 2))
        link(fabrique, step, first)

        with (
            pytest.raises(psycopg.errors.InsufficientPrivilege),
            as_person(fabrique, fabrique.personne(household).id) as connection,
        ):
            connection.execute(
                "update public.recipe_step_ingredient set ingredient_id = %s where step_id = %s",
                (second, step),
            )


def soup_with_its_ingredients(
    fabrique: Fabrique, household: UUID, food: dict[str, Any], name: str
) -> tuple[UUID, dict[str, UUID]]:
    """La soupe de `onion_soup` (pour deux) : l'émincé demande les oignons et une pincée de sel, le mélange
    le bouillon ; le four ne demande rien."""
    recipe, _ = onion_soup(fabrique, household, food["id"], name)
    steps = {
        rank: one(
            fabrique, "select id from public.recipe_step where recipe_id = %s and ordinal = %s", recipe, rank
        )["id"]
        for rank in (1, 2)
    }
    onions = ingredient(fabrique, recipe, 1, "3 oignons", quantity="3", food=food["id"])
    salt = ingredient(fabrique, recipe, 2, "Sel")
    stock = ingredient(fabrique, recipe, 3, "50 cl de bouillon", quantity="0.5", unit="l")
    for step, linked in ((steps[1], onions), (steps[1], salt), (steps[2], stock)):
        link(fabrique, step, linked)
    return recipe, steps


async def started_alone(
    application: httpx.AsyncClient, fabrique: Fabrique, menu: list[tuple[UUID, int]], session: UUID
) -> dict[str, str]:
    """Le menu dans la session d'un seul cuisinier, un membre ; son plan posé, puis « C'est parti ! »."""
    for position, (recipe, servings) in enumerate(menu):
        add_to_menu(fabrique, session, recipe, servings=servings, position=position)
    member = fabrique.personne(household_of(fabrique, session)).id
    fabrique.admin.execute(
        "update public.cook_session_cook set person_id = %s, display_name = null where session_id = %s",
        (member, session),
    )
    headers = cookie(fabrique.session(member))
    plan = pose(fabrique, session)
    response = await start(application, headers, session, plan["version"])
    assert response.status_code == 200, response.text
    return headers


def copied(fabrique: Fabrique, session: UUID) -> dict[str, list[dict[str, Any]]]:
    return {
        step["origin_step_ids"][0]: step["ingredients"]
        for step in kitchen_steps(fabrique, session)
        if step["label_code"] is None
    }


class TestCopy:
    async def test_the_start_copies_the_ingredients_of_each_recipe_step_with_the_servings_of_its_recipe(
        self, application: httpx.AsyncClient, fabrique: Fabrique, food: dict[str, Any]
    ) -> None:
        session = kitchen(fabrique, recipes=0, cooks=1)
        recipe, _ = soup_with_its_ingredients(fabrique, household_of(fabrique, session), food, "Soupe")

        await started_alone(application, fabrique, [(recipe, 3)], session)

        written = {"servings": 3, "recipe_servings": 2, "recipe_id": str(recipe)}
        assert copied(fabrique, session) == {
            f"{recipe}:1": [
                {"text": "3 oignons", "food_id": str(food["id"]), "quantity": "3", "unit": None} | written,
                {"text": "Sel", "food_id": None, "quantity": None, "unit": None} | written,
            ],
            f"{recipe}:2": [
                {"text": "50 cl de bouillon", "food_id": None, "quantity": "0.5", "unit": "l"} | written
            ],
            f"{recipe}:3": [],
        }
        assert {
            str(step["ingredients"]) for step in kitchen_steps(fabrique, session) if step["label_code"]
        } == {"[]"}

    async def test_the_gestures_before_a_wait_are_a_card_with_the_text_and_the_lines_of_their_step(
        self, application: httpx.AsyncClient, fabrique: Fabrique, food: dict[str, Any]
    ) -> None:
        """« Mélange le bouillon, puis laisse reposer » : ses 2 minutes de gestes pour deux, 3 pour trois,
        retiennent le cuisinier avec le texte et les lignes de l'étape ; l'attente les suit, sans lui."""
        session = kitchen(fabrique, recipes=0, cooks=1)
        recipe, steps = soup_with_its_ingredients(fabrique, household_of(fabrique, session), food, "Soupe")
        fabrique.admin.execute(
            "update public.recipe_step set load_type = 'passif', hands_min = 2 where id = %s", (steps[2],)
        )

        await started_alone(application, fabrique, [(recipe, 3)], session)

        cards = {card["step_id"]: card for card in kitchen_steps(fabrique, session)}
        gestures, wait = cards[f"{recipe}:2:hands"], cards[f"{recipe}:2"]
        assert (gestures["nature"], gestures["duration_min"], gestures["text"]) == (
            "hands",
            3,
            "Soupe : mélange",
        )
        assert gestures["cook_index"] is not None
        assert gestures["ingredients"] == [
            {"text": "50 cl de bouillon", "food_id": None, "quantity": "0.5", "unit": "l", "servings": 3,
             "recipe_servings": 2, "recipe_id": str(recipe)}
        ]  # fmt: skip
        assert (wait["nature"], wait["cook_index"], wait["link_before"]) == (
            "alone",
            None,
            gestures["step_id"],
        )

    async def test_a_recipe_corrected_once_cooking_has_started_keeps_the_back_of_its_cards(
        self, application: httpx.AsyncClient, fabrique: Fabrique, food: dict[str, Any]
    ) -> None:
        session = kitchen(fabrique, recipes=0, cooks=1)
        recipe, steps = soup_with_its_ingredients(fabrique, household_of(fabrique, session), food, "Soupe")
        await started_alone(application, fabrique, [(recipe, 3)], session)
        before = copied(fabrique, session)

        fabrique.admin.execute("update public.recipe_ingredient set qty = 9 where recipe_id = %s", (recipe,))
        fabrique.admin.execute("update public.recipe set yield_servings = 6 where id = %s", (recipe,))
        fabrique.admin.execute("delete from public.recipe_step_ingredient where step_id = %s", (steps[2],))

        assert copied(fabrique, session) == before


class TestKitchen:
    async def test_the_cards_give_the_quantities_at_the_servings_of_the_session(
        self, application: httpx.AsyncClient, fabrique: Fabrique, food: dict[str, Any]
    ) -> None:
        session = kitchen(fabrique, recipes=0, cooks=1)
        recipe, _ = soup_with_its_ingredients(fabrique, household_of(fabrique, session), food, "Soupe")
        headers = await started_alone(application, fabrique, [(recipe, 3)], session)

        response = await read_kitchen(application, headers, session)

        assert response.status_code == 200, response.text
        cards = [response.json()["current"], *response.json()["ahead"]]
        backs = {card["text"]: card["ingredients"] for card in cards if card["label_code"] is None}
        assert backs == {
            "Soupe : émince les oignons": [
                line(recipe, "3 oignons", "oignons", 4.5, None, food),
                line(recipe, "Sel", "Sel", None, None),
            ],
            "Soupe : mélange": [line(recipe, "50 cl de bouillon", "bouillon", 0.75, "l")],
        }
        assert {str(card["ingredients"]) for card in cards if card["label_code"]} == {"[]"}

    async def test_a_food_the_session_does_without_is_not_asked_by_its_cards(
        self, application: httpx.AsyncClient, fabrique: Fabrique, food: dict[str, Any]
    ) -> None:
        """« On fait sans » les oignons aux courses (spec § 9.4 : chaque recette le note) : l'émincé ne les
        demande plus, le reste de la recette garde ses lignes."""
        session = kitchen(fabrique, recipes=0, cooks=1)
        recipe, _ = soup_with_its_ingredients(fabrique, household_of(fabrique, session), food, "Soupe")
        fabrique.admin.execute(
            "insert into public.cook_need_override (session_id, food_id, mode) values (%s, %s, 'without')",
            (session, food["id"]),
        )
        headers = await started_alone(application, fabrique, [(recipe, 3)], session)

        response = await read_kitchen(application, headers, session)

        assert response.status_code == 200, response.text
        cards = [response.json()["current"], *response.json()["ahead"]]
        backs = {card["text"]: card["ingredients"] for card in cards if card["label_code"] is None}
        assert backs == {
            "Soupe : émince les oignons": [line(recipe, "Sel", "Sel", None, None)],
            "Soupe : mélange": [line(recipe, "50 cl de bouillon", "bouillon", 0.75, "l")],
        }

    @pytest.mark.parametrize("done_without", ["line", "food"])
    async def test_a_food_to_confirm_is_done_without_by_its_own_line(
        self, application: httpx.AsyncClient, fabrique: Fabrique, food: dict[str, Any], done_without: str
    ) -> None:
        """Vérification monde Cuisiner : « On fait sans » une ligne à confirmer nomme sa ligne de recette, pas
        l'aliment deviné (0700). La carte la laisse de côté pour elle seule, et faire sans l'aliment sûr d'une
        autre recette ne la touche pas."""
        session = kitchen(fabrique, recipes=0, cooks=1)
        recipe, _ = soup_with_its_ingredients(fabrique, household_of(fabrique, session), food, "Soupe")
        onions = one(
            fabrique,
            "update public.recipe_ingredient set confidence = 0.5 where recipe_id = %s and ordinal = 1"
            " returning id",
            recipe,
        )["id"]
        fabrique.admin.execute(
            "insert into public.cook_need_override (session_id, food_id, mode) values (%s, %s, 'without')",
            (session, onions if done_without == "line" else food["id"]),
        )
        headers = await started_alone(application, fabrique, [(recipe, 3)], session)

        response = await read_kitchen(application, headers, session)

        assert response.status_code == 200, response.text
        cards = [response.json()["current"], *response.json()["ahead"]]
        backs = {card["text"]: card["ingredients"] for card in cards if card["label_code"] is None}
        asked = [line(recipe, "3 oignons", "oignons", 4.5, None)] if done_without == "food" else []
        assert backs["Soupe : émince les oignons"] == [*asked, line(recipe, "Sel", "Sel", None, None)]

    async def test_a_quantity_is_scaled_exactly_then_rounded_to_the_hundredth(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        """Pour sept, une recette pour trois : 100 g font 233,333… g, et 0,15 l font 0,35 l tout rond."""
        session = kitchen(fabrique, recipes=0, cooks=1)
        recipe = fabrique.recette(household_of(fabrique, session))
        fabrique.admin.execute("update public.recipe set yield_servings = 3 where id = %s", (recipe,))
        step = add_step(fabrique, recipe, 1, load_type="actif", duration_min=5)
        for rank, (text, quantity, unit) in enumerate(
            (("100 g de riz", "100", "g"), ("0,15 l d'eau", "0.15", "l"))
        ):
            link(fabrique, step, ingredient(fabrique, recipe, rank + 1, text, quantity=quantity, unit=unit))
        headers = await started_alone(application, fabrique, [(recipe, 7)], session)

        response = await read_kitchen(application, headers, session)

        assert response.status_code == 200, response.text
        assert response.json()["current"]["ingredients"] == [
            line(recipe, "100 g de riz", "riz", 233.33, "g"),
            line(recipe, "0,15 l d'eau", "eau", 0.35, "l"),
        ]

    async def test_a_food_recognized_without_certainty_is_not_named_the_line_is(
        self, application: httpx.AsyncClient, fabrique: Fabrique, food: dict[str, Any]
    ) -> None:
        """Lue avec moins de 0,80 de confiance, la ligne ne nomme pas l'aliment supposé ; confirmée par le
        foyer, elle le nomme quelle que soit sa confiance."""
        session = kitchen(fabrique, recipes=0, cooks=1)
        recipe = fabrique.recette(household_of(fabrique, session))
        fabrique.admin.execute("update public.recipe set yield_servings = 2 where id = %s", (recipe,))
        step = add_step(fabrique, recipe, 1, load_type="actif", duration_min=5)
        doubtful = ingredient(
            fabrique,
            recipe,
            1,
            "100 g Pois chiches (cuits)",
            quantity="100",
            unit="g",
            food=food["id"],
            confidence="0.5",
        )
        confirmed = ingredient(
            fabrique,
            recipe,
            2,
            "3 oignons",
            quantity="3",
            food=food["id"],
            confidence="0.5",
            state="recognized",
        )
        for linked in (doubtful, confirmed):
            link(fabrique, step, linked)
        headers = await started_alone(application, fabrique, [(recipe, 2)], session)

        response = await read_kitchen(application, headers, session)

        assert response.status_code == 200, response.text
        assert response.json()["current"]["ingredients"] == [
            line(recipe, "100 g Pois chiches (cuits)", "Pois chiches", 100, "g"),
            line(recipe, "3 oignons", "oignons", 3, None, food),
        ]

    async def test_a_merged_step_lists_the_ingredients_of_each_recipe_at_its_own_servings(
        self, application: httpx.AsyncClient, fabrique: Fabrique, food: dict[str, Any]
    ) -> None:
        session = kitchen(fabrique, recipes=0, cooks=1)
        household = household_of(fabrique, session)
        soup, _ = soup_with_its_ingredients(fabrique, household, food, "Soupe")
        gratin, _ = soup_with_its_ingredients(fabrique, household, food, "Gratinée")
        headers = await started_alone(application, fabrique, [(soup, 2), (gratin, 1)], session)

        response = await read_kitchen(application, headers, session)

        assert response.status_code == 200, response.text
        [merged] = [
            card
            for card in [response.json()["current"], *response.json()["ahead"]]
            if len(card["recipe_ids"]) > 1 and card["label_code"] is None
        ]
        [origins] = [
            step["origin_step_ids"]
            for step in kitchen_steps(fabrique, session)
            if step["step_id"] == merged["step_id"]
        ]
        backs = {
            str(soup): [
                line(soup, "3 oignons", "oignons", 3, None, food),
                line(soup, "Sel", "Sel", None, None),
            ],
            str(gratin): [
                line(gratin, "3 oignons", "oignons", 1.5, None, food),
                line(gratin, "Sel", "Sel", None, None),
            ],
        }
        assert len(origins) == 2
        assert merged["ingredients"] == [line for origin in origins for line in backs[origin.split(":")[0]]]
