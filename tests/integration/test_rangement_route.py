"""Ranger une session par ses routes (spec § 12.2 à § 12.4 ; plan Cuisiner C7c ; critères 20, 22, 38).

`GET …/storage-preview` propose où ranger les barquettes et ce que la session a pris au placard ;
`PUT …/storage-placements` change une barquette de place, pour les deux téléphones ; `POST …/storages` range
tout, une fois. Le banc et le plat de référence (4 parts, 1 450 g, 2 120 kcal) sont
dans `_dressage.py`.
"""

import asyncio
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de
from _dressage import Eater, Table
from _plan import one

from popote_api.domain.rangement import freezer_until, fridge_until
from popote_api.domain.recipes.quantity import PIECE_MARGIN
from popote_api.formats import PARIS, aujourdhui_a_paris
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

WRITE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


async def preview(
    application: httpx.AsyncClient, eater: Eater, session: UUID, cooked_on: date | None = None
) -> httpx.Response:
    return await application.get(
        f"/api/v1/cooking-sessions/{session}/storage-preview",
        headers=eater.headers,
        params={} if cooked_on is None else {"cooked_on": cooked_on.isoformat()},
    )


async def store(
    application: httpx.AsyncClient, eater: Eater, session: UUID, body: dict[str, Any]
) -> httpx.Response:
    return await application.post(
        f"/api/v1/cooking-sessions/{session}/storages",
        headers=eater.headers | WRITE | {"Idempotency-Key": f'"{uuid4()}"'},
        json=body,
    )


async def as_proposed(
    application: httpx.AsyncClient, eater: Eater, session: UUID, **changes: Any
) -> dict[str, Any]:
    """« Tout ranger » tel que proposé, avec une clé neuve."""
    proposal = (await preview(application, eater, session)).json()
    return {
        "key": str(uuid4()),
        "dressing_version": proposal["version"],
        "cooked_on": proposal["cooked_on"],
        "placements": proposal["placements"],
    } | changes


async def dressing_of(application: httpx.AsyncClient, eater: Eater, session: UUID) -> httpx.Response:
    return await application.get(f"/api/v1/cooking-sessions/{session}/dressing", headers=eater.headers)


async def place(
    application: httpx.AsyncClient,
    eater: Eater,
    session: UUID,
    placements: list[dict[str, Any]],
    version: int = 1,
) -> httpx.Response:
    return await application.put(
        f"/api/v1/cooking-sessions/{session}/storage-placements",
        headers=eater.headers | WRITE | {"If-Match": f'"v{version}"', "Idempotency-Key": f'"{uuid4()}"'},
        json={"placements": placements},
    )


def placement(recipe: UUID, eater: Eater, fridge: int, freezer: int) -> dict[str, Any]:
    return {"recipe_id": str(recipe), "person_id": str(eater.person), "fridge": fridge, "freezer": freezer}


def plan_meals(table: Table, eater: Eater, *days: date) -> None:
    for day in days:
        table.fabrique.admin.execute(
            "insert into public.meal_slot (household_id, user_profile_id, day, meal)"
            " values (%s, %s, %s, 'diner')",
            (table.household, eater.person, day),
        )


def shelf(table: Table, food: UUID, quantity: str, unit: str | None = "g") -> None:
    table.fabrique.admin.execute(
        "insert into public.stock_item (household_id, label, food_id, quantity, unit, location)"
        " values (%s, 'Au placard', %s, %s, %s, 'placard')",
        (table.household, food, quantity, unit),
    )


def weighed(table: Table, session: UUID) -> None:
    """Chaque plat pesé : une recette dont un ingrédient compté n'a pas de poids attend la balance."""
    table.fabrique.admin.execute(
        "update public.cook_dressing_recipe set weighed_g = 1450 where session_id = %s", (session,)
    )


def held(table: Table, food: UUID) -> Decimal:
    total: Decimal = one(
        table.fabrique,
        "select coalesce(sum(quantity), 0) as total from public.stock_item"
        " where household_id = %s and food_id = %s",
        table.household,
        food,
    )["total"]
    return total


def ciqual(table: Table, code: str) -> UUID:
    food: UUID = one(
        table.fabrique, "select id from public.food where source = 'ciqual' and source_code = %s", code
    )["id"]
    return food


def bought_to_confirm(
    table: Table, household: UUID, recipe: UUID, ordinal: int, label: str, quantity: str, unit: str
) -> UUID:
    """Ce que la coche de la ligne de recette `ordinal`, à confirmer, a fait entrer chez `household` (0700) :
    sans aliment, sous le nom de la recette, lié à sa ligne de la liste. Rend la ligne de recette."""
    line: UUID = one(
        table.fabrique,
        "select id from public.recipe_ingredient where recipe_id = %s and ordinal = %s",
        recipe,
        ordinal,
    )["id"]
    table.fabrique.admin.execute(
        "insert into public.stock_item"
        " (household_id, label, quantity, unit, location, source, shopping_line_id)"
        " values (%s, %s, %s, %s, 'frigo', 'courses', %s)",
        (household, label, quantity, unit, f"label:a-confirmer--{line}"),
    )
    return line


def left_of(table: Table, household: UUID, line: UUID) -> list[Decimal]:
    return [
        row[0]  # type: ignore[misc]
        for row in table.fabrique.admin.execute(
            "select quantity from public.stock_item where household_id = %s and shopping_line_id = %s",
            (household, f"label:a-confirmer--{line}"),
        ).fetchall()
    ]


def name_of(table: Table, eater: Eater) -> str:
    name: str = one(
        table.fabrique, "select display_name from public.user_profile where id = %s", eater.person
    )["display_name"]
    return name


def portions_of(table: Table, session: UUID) -> list[dict[str, Any]]:
    return cursor_rows(
        table,
        "select id, for_user_id, location, grams, kcal, values_unknown, expires_at from public.portion"
        " where cook_session_id = %s order by created_at, id",
        session,
    )


def cursor_rows(table: Table, sql: str, *parameters: Any) -> list[dict[str, Any]]:
    cursor = table.fabrique.admin.execute(sql, parameters)
    names = [column.name for column in cursor.description or []]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def today() -> date:
    return aujourdhui_a_paris()


class TestThePreview:
    async def test_the_planned_meals_stay_in_the_fridge_and_the_rest_is_frozen(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam, lea = table.eater(), table.eater()
        recipe = table.rice_and_chicken(freezable=True)
        session = table.to_store(recipe)
        plan_meals(table, sam, today() + timedelta(days=1))

        response = await preview(application, sam, session)

        assert response.status_code == 200, response.text
        assert response.json() | {"pantry": None} == {
            "version": 1,
            "cooked_on": today().isoformat(),
            # La barquette se périme le quatrième jour à 0 h : le dernier jour pour la manger est la veille.
            "to_eat_before": {
                "fridge": (today() + timedelta(days=3)).isoformat(),
                "freezer": (today() + timedelta(days=89)).isoformat(),
            },
            "freezer_offered": True,
            "placements": [placement(recipe, sam, 1, 1), placement(recipe, lea, 2, 0)],
            "warnings": [],
            "pantry": None,
        }

    async def test_a_meal_on_the_last_day_of_the_fridge_does_not_count(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken(freezable=True)
        session = table.to_store(recipe)
        cooked_on = today() - timedelta(days=2)
        plan_meals(table, sam, today() + timedelta(days=1), today() + timedelta(days=2))

        response = await preview(application, sam, session, cooked_on)

        assert response.json()["placements"] == [placement(recipe, sam, 1, 3)]
        assert response.json()["to_eat_before"]["fridge"] == (today() + timedelta(days=1)).isoformat()

    async def test_cooked_three_days_ago_it_is_too_late_to_freeze_and_all_stays_in_the_fridge(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        """Spec Semaine et Frigo § 4.2 : « Congeler n'est offert que jusqu'au jour de cuisson + 2 jours » ;
        même une place choisie au congélateur revient au frigo, sans l'avertissement d'une recette qui ne se
        congèle pas."""
        sam, lea = table.eater(), table.eater()
        freezes, unknown = table.rice_and_chicken(freezable=True), table.rice_and_chicken("Gâteau marbré")
        session = table.to_store(freezes, unknown)
        chosen = [
            placement(freezes, sam, 0, 2),
            placement(freezes, lea, 2, 0),
            placement(unknown, sam, 2, 0),
            placement(unknown, lea, 2, 0),
        ]
        assert (await place(application, sam, session, chosen)).status_code == 200

        late = (await preview(application, sam, session, today() - timedelta(days=3))).json()
        in_time = (await preview(application, sam, session, today() - timedelta(days=2))).json()

        assert (late["freezer_offered"], late["warnings"]) == (False, [])
        assert late["placements"] == [
            placement(freezes, sam, 2, 0),
            placement(freezes, lea, 2, 0),
            placement(unknown, sam, 2, 0),
            placement(unknown, lea, 2, 0),
        ]
        assert (in_time["freezer_offered"], in_time["placements"]) == (True, chosen)

    async def test_a_recipe_that_may_not_freeze_stays_in_the_fridge_with_a_warning(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam, lea = table.eater(), table.eater()
        recipe = table.rice_and_chicken(freezable=None)
        session = table.to_store(recipe)
        plan_meals(table, sam, today())
        plan_meals(table, lea, today())

        body = (await preview(application, sam, session)).json()

        assert body["placements"] == [placement(recipe, sam, 2, 0), placement(recipe, lea, 2, 0)]
        assert body["warnings"] == [
            {
                "kind": "not_freezable",
                "recipe_id": str(recipe),
                "count": 4,
                "until": (today() + timedelta(days=3)).isoformat(),
                "known": False,
            }
        ]

    async def test_the_pantry_card_shows_what_the_session_took(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        onion, salt, pepper = (table.kitchen.food(name) for name in ("oignon", "sel", "poivre"))
        recipes = [table.rice_and_chicken(), table.rice_and_chicken("Riz au poulet du lendemain")]
        for recipe in recipes:
            table.kitchen.ingredient(recipe, 3, "1,5 oignon", food=onion, quantity=1.5)
            table.kitchen.ingredient(recipe, 4, "du sel", food=salt)
            table.kitchen.ingredient(recipe, 5, "5 g de poivre", food=pepper, quantity=5, unit="g", grams=5)
        session = table.to_store(*recipes)
        weighed(table, session)
        shelf(table, table.rice, "1000")
        shelf(table, onion, "5", None)
        shelf(table, salt, "500")
        shelf(table, pepper, "1", "pot")

        pantry = (await preview(application, sam, session)).json()["pantry"]

        assert pantry == {
            "items": [
                {
                    "food_id": str(table.rice),
                    "label": "Au placard",
                    "measure": "mass",
                    "before": 1000,
                    "after": 200,
                    "unit": None,
                    "volume": False,
                },
                {
                    "food_id": str(onion),
                    "label": "Au placard",
                    "measure": "count",
                    "before": 5,
                    "after": 2,
                    "unit": None,
                    "volume": False,
                },
            ],
            "uncountable": 2,
        }

    async def test_a_liquid_the_list_stored_in_centilitres_is_counted_in_millilitres(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        session = table.to_store(table.rice_and_chicken())
        shelf(table, table.rice, "40", "cl")
        shelf(table, table.rice, "0.6", "l")

        pantry = (await preview(application, sam, session)).json()["pantry"]

        assert pantry == {
            "items": [
                {
                    "food_id": str(table.rice),
                    "label": "Au placard",
                    "measure": "mass",
                    "before": 1000,
                    "after": 600,
                    "unit": None,
                    "volume": True,
                }
            ],
            "uncountable": 0,
        }

    async def test_pieces_and_cloves_written_in_the_fridge_are_counted(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        """Vérification monde Cuisiner : « Oignons 3 pièce » et « Ail 3 gousses », tapés au Frigo, se comptent
        contre « 1 oignon » et « 3 gousses d'ail » de la recette (cuite pour 4, écrite pour 4)."""
        sam = table.eater()
        onion, garlic = (table.kitchen.food(name) for name in ("oignon", "ail"))
        recipe = table.rice_and_chicken()
        table.kitchen.ingredient(recipe, 3, "1 oignon", food=onion, quantity=1)
        table.kitchen.ingredient(
            recipe, 4, "3 gousses d'ail", food=garlic, quantity=3, unit="gousse", grams=15
        )
        session = table.to_store(recipe)
        weighed(table, session)
        shelf(table, onion, "3", "pièce")
        shelf(table, garlic, "3", "gousses")

        pantry = (await preview(application, sam, session)).json()["pantry"]

        assert sorted(pantry["items"], key=lambda item: item["food_id"] == str(garlic)) == [
            {
                "food_id": str(onion),
                "label": "Au placard",
                "measure": "count",
                "before": 3,
                "after": 2,
                "unit": None,
                "volume": False,
            },
            {
                "food_id": str(garlic),
                "label": "Au placard",
                "measure": "count",
                "before": 3,
                "after": 0,
                "unit": "gousse",
                "volume": False,
            },
        ]
        assert pantry["uncountable"] == 0

    async def test_the_card_names_what_it_counts_in(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        """Banc du 18/12 (692) : « 2 boîtes de pois chiches » du Houmous, deux boîtes au placard ; « Voir »
        écrivait « Pois chiche : 2, il en reste 0 », sans dire deux quoi."""
        sam = table.eater()
        chickpeas = table.kitchen.food("pois chiche")
        recipe = table.rice_and_chicken()
        table.kitchen.ingredient(
            recipe, 3, "2 boîtes de pois chiches", food=chickpeas, quantity=2, unit="boîtes"
        )
        session = table.to_store(recipe)
        weighed(table, session)
        shelf(table, chickpeas, "2", "boîtes")

        pantry = (await preview(application, sam, session)).json()["pantry"]

        assert pantry["items"] == [
            {
                "food_id": str(chickpeas),
                "label": "Au placard",
                "measure": "count",
                "before": 2,
                "after": 0,
                "unit": "boîte",
                "volume": False,
            }
        ]

    @pytest.mark.parametrize(("state", "confidence"), [("to_confirm", None), (None, 0.5)])
    async def test_a_food_guessed_without_certainty_is_not_taken_from_the_pantry(
        self, application: httpx.AsyncClient, table: Table, state: str | None, confidence: float | None
    ) -> None:
        """Vérification monde Cuisiner : « 4 pavés de saumon », Saumon à confirmer, ne débite pas les 2
        saumons du congélateur ; la liste ne les déduit pas non plus (0700)."""
        sam = table.eater()
        salmon = table.kitchen.food("saumon")
        recipe = table.rice_and_chicken()
        table.kitchen.ingredient(
            recipe, 3, "4 pavés de saumon", food=salmon, quantity=4, confidence=confidence
        )
        table.fabrique.admin.execute(
            "update public.recipe_ingredient set state = %s where recipe_id = %s and ordinal = 3",
            (state, recipe),
        )
        session = table.to_store(recipe)
        weighed(table, session)
        shelf(table, salmon, "2", "pièce")

        pantry = (await preview(application, sam, session)).json()["pantry"]
        response = await store(application, sam, session, await as_proposed(application, sam, session))

        assert pantry == {"items": [], "uncountable": 0}
        assert response.status_code == 200, response.text
        assert held(table, salmon) == 2

    @pytest.mark.parametrize(
        ("written", "quantity", "unit", "label", "bought", "bought_unit", "measure", "after"),
        [
            ("4 pavés de saumon", 4, None, "Pavés de saumon", "4", "u", "count", []),
            ("200 g de saumon", 200, "g", "Saumon", "300", "g", "mass", [Decimal(100)]),
        ],
    )
    async def test_what_a_food_to_confirm_brought_home_is_what_its_session_takes(
        self,
        application: httpx.AsyncClient,
        table: Table,
        written: str,
        quantity: int,
        unit: str | None,
        label: str,
        bought: str,
        bought_unit: str,
        measure: str,
        after: list[Decimal],
    ) -> None:
        """Vérification monde Cuisiner : « 4 pavés de saumon », Saumon à confirmer, cochés aux courses, sont
        entrés sans aliment sous le nom de la recette ; la session qui les cuit les retire, et les 2 saumons
        reconnus restent."""
        sam = table.eater()
        salmon = table.kitchen.food("saumon")
        recipe = table.rice_and_chicken()
        table.kitchen.ingredient(
            recipe, 3, written, food=salmon, quantity=quantity, unit=unit, confidence=0.5
        )
        line = bought_to_confirm(table, table.household, recipe, 3, label, bought, bought_unit)
        shelf(table, salmon, "2", "pièce")
        session = table.to_store(recipe)
        weighed(table, session)

        pantry = (await preview(application, sam, session)).json()["pantry"]
        response = await store(application, sam, session, await as_proposed(application, sam, session))

        assert pantry == {
            "items": [
                {
                    "food_id": str(line),
                    "label": label,
                    "measure": measure,
                    "before": int(bought),
                    "after": sum(after),
                    "unit": None,
                    "volume": False,
                }
            ],
            "uncountable": 0,
        }
        assert response.status_code == 200, response.text
        assert (left_of(table, table.household, line), held(table, salmon)) == (after, 2)

    @pytest.mark.parametrize(("done_without", "after"), [("line", [Decimal(4)]), ("food", [])])
    async def test_a_food_to_confirm_is_done_without_by_its_own_line(
        self, application: httpx.AsyncClient, table: Table, done_without: str, after: list[Decimal]
    ) -> None:
        """Vérification monde Cuisiner : « On fait sans » le riz arborio à confirmer d'un risotto, le
        rangement le retirait quand même, et le riz acheté pour la session suivante partait avec lui. Faire
        sans l'aliment sûr, lui, ne touche pas la ligne à confirmer qu'on l'a cru être."""
        sam = table.eater()
        salmon = table.kitchen.food("saumon")
        recipe = table.rice_and_chicken()
        table.kitchen.ingredient(recipe, 3, "4 pavés de saumon", food=salmon, quantity=4, confidence=0.5)
        line = bought_to_confirm(table, table.household, recipe, 3, "Pavés de saumon", "4", "u")
        session = table.to_store(recipe, without=[line if done_without == "line" else salmon])
        weighed(table, session)

        response = await store(application, sam, session, await as_proposed(application, sam, session))

        assert response.status_code == 200, response.text
        assert left_of(table, table.household, line) == after

    async def test_what_the_cook_says_is_left_of_a_food_to_confirm_is_what_is_left(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        table.kitchen.ingredient(
            recipe, 3, "4 pavés de saumon", food=table.kitchen.food("saumon"), quantity=4, confidence=0.5
        )
        line = bought_to_confirm(table, table.household, recipe, 3, "Pavés de saumon", "6", "u")
        session = table.to_store(recipe)
        weighed(table, session)
        corrections = [{"food_id": str(line), "remaining": 1}]

        response = await store(
            application,
            sam,
            session,
            await as_proposed(application, sam, session, pantry_corrections=corrections),
        )

        assert response.status_code == 200, response.text
        assert left_of(table, table.household, line) == [1]

    async def test_a_dressing_frozen_before_the_line_to_confirm_was_known_leaves_it_alone(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        """Une session à ranger d'avant 1200 : son instantané ne nomme pas sa ligne de recette."""
        sam = table.eater()
        recipe = table.rice_and_chicken()
        table.kitchen.ingredient(
            recipe, 3, "4 pavés de saumon", food=table.kitchen.food("saumon"), quantity=4, confidence=0.5
        )
        line = bought_to_confirm(table, table.household, recipe, 3, "Pavés de saumon", "4", "u")
        session = table.to_store(recipe)
        weighed(table, session)
        table.fabrique.admin.execute(
            "update public.cook_dressing_recipe"
            " set snapshot = jsonb_set(snapshot, '{lines}',"
            "     (select jsonb_agg(l - 'ingredient_id') from jsonb_array_elements(snapshot -> 'lines') l))"
            " where session_id = %s",
            (session,),
        )

        pantry = (await preview(application, sam, session)).json()["pantry"]
        response = await store(application, sam, session, await as_proposed(application, sam, session))

        assert pantry == {"items": [], "uncountable": 0}
        assert response.status_code == 200, response.text
        assert left_of(table, table.household, line) == [4]

    @pytest.mark.parametrize("grams", [412, 768])
    async def test_a_volume_the_recipe_writes_is_what_the_pantry_loses(
        self, application: httpx.AsyncClient, table: Table, grams: int
    ) -> None:
        """« 40 cl de lait de coco », pesés par la densité de l'aliment : 80 cl au placard en laissent 40,
        sans fraction fantôme ni liquide plus dense effacé (défaut du banc, 395)."""
        sam = table.eater()
        recipe = table.kitchen.recipe("Curry", household=table.household, servings=4)
        coconut_milk = table.kitchen.food("lait de coco")
        table.kitchen.ingredient(
            recipe, 1, "40 cl de lait de coco", food=coconut_milk, quantity=40, unit="cl", grams=grams
        )
        session = table.to_store(recipe)
        shelf(table, coconut_milk, "80", "cl")

        pantry = (await preview(application, sam, session)).json()["pantry"]
        response = await store(application, sam, session, await as_proposed(application, sam, session))

        assert pantry["items"] == [
            {
                "food_id": str(coconut_milk),
                "label": "Au placard",
                "measure": "mass",
                "before": 800,
                "after": 400,
                "unit": None,
                "volume": True,
            }
        ]
        assert response.status_code == 200, response.text
        assert held(table, coconut_milk) == 40

    async def test_the_semi_skimmed_milk_in_the_fridge_is_what_the_whole_milk_of_the_recipe_takes(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        """Vérification finale (T4-33) : les courses ont compté le lait demi-écrémé du frigo pour le lait
        entier de la recette ; la carte du placard le nomme, et ranger le retire."""
        sam = table.eater()
        recipe = table.kitchen.recipe("Gratin de pâtes", household=table.household, servings=4)
        whole_milk, semi_skimmed_milk = (ciqual(table, code) for code in ("19023", "19041"))
        table.kitchen.ingredient(
            recipe, 1, "50 cl de lait", food=whole_milk, quantity=50, unit="cl", grams=515
        )
        session = table.to_store(recipe)
        shelf(table, semi_skimmed_milk, "1.5", "l")

        pantry = (await preview(application, sam, session)).json()["pantry"]
        response = await store(application, sam, session, await as_proposed(application, sam, session))

        assert pantry["items"] == [
            {
                "food_id": str(semi_skimmed_milk),
                "label": "Au placard",
                "measure": "mass",
                "before": 1500,
                "after": 1000,
                "unit": None,
                "volume": True,
            }
        ]
        assert response.status_code == 200, response.text
        assert held(table, semi_skimmed_milk) == 1

    async def test_the_carton_of_the_milk_the_recipe_names_is_the_one_taken(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        recipe = table.kitchen.recipe("Gratin de pâtes", household=table.household, servings=4)
        whole_milk, semi_skimmed_milk = (ciqual(table, code) for code in ("19023", "19041"))
        table.kitchen.ingredient(
            recipe, 1, "50 cl de lait", food=whole_milk, quantity=50, unit="cl", grams=515
        )
        session = table.to_store(recipe)
        shelf(table, semi_skimmed_milk, "1.5", "l")
        shelf(table, whole_milk, "1", "l")

        pantry = (await preview(application, sam, session)).json()["pantry"]

        assert [(item["food_id"], item["after"]) for item in pantry["items"]] == [(str(whole_milk), 500)]
        assert pantry["uncountable"] == 0

    @pytest.mark.parametrize("days", [-4, 1])
    async def test_the_cooking_day_is_one_of_the_last_four(
        self, application: httpx.AsyncClient, table: Table, days: int
    ) -> None:
        sam = table.eater()
        session = table.to_store(table.rice_and_chicken())

        response = await preview(application, sam, session, today() + timedelta(days=days))

        assert (response.status_code, response.json()["code"]) == (422, "cuit_le_invalide")

    async def test_a_dish_without_any_weight_is_weighed_first(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        recipe = table.kitchen.recipe("Soupe", household=table.household, servings=4)
        session = table.to_store(recipe, table.rice_and_chicken())

        response = await preview(application, sam, session)

        body = response.json()
        assert (response.status_code, body["code"], body["recipe_ids"]) == (
            409,
            "pesee_requise",
            [str(recipe)],
        )

    async def test_a_stored_session_has_nothing_left_to_propose(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        session = table.to_store(table.rice_and_chicken())
        assert (
            await store(application, sam, session, await as_proposed(application, sam, session))
        ).is_success

        response = await preview(application, sam, session)

        assert (response.status_code, response.json()["code"], response.json()["state"]) == (
            409,
            "session_etat_incompatible",
            "stored",
        )

    async def test_another_household_finds_nothing(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        table.eater()
        session = table.to_store(table.rice_and_chicken())
        stranger = Table(table.fabrique, table.kitchen).eater()

        response = await preview(application, stranger, session)

        assert (response.status_code, response.json()["code"]) == (404, "session_introuvable")


class TestStoringEverything:
    async def test_storing_twice_stores_once_and_takes_from_the_pantry_once(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam, lea = table.eater(), table.eater()
        recipe = table.rice_and_chicken(freezable=True)
        session = table.to_store(recipe)
        shelf(table, table.rice, "1000")
        body = await as_proposed(
            application, sam, session, placements=[placement(recipe, sam, 1, 1), placement(recipe, lea, 2, 0)]
        )

        first = await store(application, sam, session, body)
        # La réponse perdue : le même « Tout ranger », sous une autre `Idempotency-Key`.
        again = await store(application, sam, session, body)

        assert first.status_code == 200, first.text
        assert again.json() == first.json()
        portions = portions_of(table, session)
        assert sorted(first.json()["portion_ids"]) == sorted(str(portion["id"]) for portion in portions)
        assert sorted((p["for_user_id"], p["location"]) for p in portions) == sorted(
            [(sam.person, "frigo"), (sam.person, "congelateur"), (lea.person, "frigo"), (lea.person, "frigo")]
        )
        assert (sum(p["grams"] for p in portions), sum(p["kcal"] for p in portions)) == (1450, 2120)
        assert not any(p["values_unknown"] for p in portions)
        assert {(p["location"], p["expires_at"].astimezone(PARIS).date()) for p in portions} == {
            ("frigo", fridge_until(today())),
            ("congelateur", freezer_until(today())),
        }
        assert held(table, table.rice) == 600

    async def test_two_phones_storing_at_once_store_once(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam, lea = table.eater(), table.eater()
        session = table.to_store(table.rice_and_chicken())
        shelf(table, table.rice, "1000")
        body = await as_proposed(application, sam, session)

        responses = await asyncio.gather(
            store(application, sam, session, body),
            store(application, lea, session, body | {"key": str(uuid4())}),
        )

        assert sorted(response.status_code for response in responses) == [200, 409]
        assert (len(portions_of(table, session)), held(table, table.rice)) == (4, 600)

    async def test_storing_after_the_other_says_what_is_stored_and_changes_nothing(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam, lea = table.eater(), table.eater()
        session = table.to_store(table.rice_and_chicken())
        shelf(table, table.rice, "1000")
        yesterday = today() - timedelta(days=1)
        lea_body = await as_proposed(application, lea, session)
        sam_body = await as_proposed(
            application,
            sam,
            session,
            cooked_on=yesterday.isoformat(),
            pantry_corrections=[{"food_id": str(table.rice), "remaining": 150}],
        )
        assert (await store(application, lea, session, lea_body)).status_code == 200
        stored = portions_of(table, session)

        refused = await store(application, sam, session, sam_body)

        assert (refused.status_code, refused.json()["code"]) == (409, "session_deja_rangee")
        assert refused.json()["stored"] == {
            "portions": 4,
            "cooked_on": today().isoformat(),
            "stored_by": name_of(table, lea),
        }
        assert (portions_of(table, session), held(table, table.rice)) == (stored, 600)

    async def test_stored_from_my_other_phone_names_no_one(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        session = table.to_store(table.rice_and_chicken())
        body = await as_proposed(application, sam, session)
        assert (await store(application, sam, session, body)).status_code == 200

        refused = await store(application, sam, session, body | {"key": str(uuid4())})

        assert (refused.status_code, refused.json()["stored"]["stored_by"]) == (409, None)

    async def test_the_other_phone_reads_the_session_stored_in_its_dressing(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam, lea = table.eater(), table.eater()
        session = table.to_store(table.rice_and_chicken())
        before = await dressing_of(application, sam, session)
        assert before.json()["stored"] is None
        cooked_on = today() - timedelta(days=2)
        body = await as_proposed(application, lea, session, cooked_on=cooked_on.isoformat())
        assert (await store(application, lea, session, body)).status_code == 200

        unchanged = await application.get(
            f"/api/v1/cooking-sessions/{session}/dressing",
            headers=sam.headers | {"If-None-Match": before.headers["ETag"]},
        )
        mine = await dressing_of(application, lea, session)

        assert unchanged.status_code == 200, "rangée, la session change l'`ETag` de son dressage"
        assert unchanged.json()["stored"] == {
            "portions": 4,
            "cooked_on": cooked_on.isoformat(),
            "stored_by": name_of(table, lea),
        }
        assert mine.json()["stored"]["stored_by"] is None

    async def test_a_dressing_changed_meanwhile_stores_nothing_and_shows_the_new_one(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam, lea = table.eater(), table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        shelf(table, table.rice, "1000")
        body = await as_proposed(application, sam, session)
        changed = await application.put(
            f"/api/v1/cooking-sessions/{session}/dressing",
            headers=lea.headers | WRITE | {"If-Match": '"v1"', "Idempotency-Key": f'"{uuid4()}"'},
            json={"recipes": [{"recipe_id": str(recipe), "containers": 2, "split": None}]},
        )
        assert changed.status_code == 200, changed.text

        response = await store(application, sam, session, body)

        assert (response.status_code, response.json()["code"]) == (409, "dressage_change")
        assert response.json()["changed_by"] == name_of(table, lea)
        assert response.json()["dressing"]["version"] == 2
        assert response.json()["dressing"]["recipes"][0]["containers"] == 2
        assert (portions_of(table, session), held(table, table.rice)) == ([], 1000)

    async def test_a_recipe_not_cooked_leaves_its_ingredients_in_the_pantry(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        kept, dropped = table.rice_and_chicken(), table.rice_and_chicken("Riz au poulet, bis")
        session = table.to_store(kept, dropped=[dropped])
        shelf(table, table.rice, "1000")

        response = await store(application, sam, session, await as_proposed(application, sam, session))

        assert response.status_code == 200, response.text
        assert held(table, table.rice) == 600
        assert sum(portion["kcal"] for portion in portions_of(table, session)) == 2120

    async def test_a_food_the_session_did_without_counts_neither_in_the_weight_nor_in_the_values(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        """« On fait sans » le poulet aux courses : les parts pèsent le riz cuit seul, 1 000 g, n'ont que ses
        1 400 kcal, et le poulet du placard n'a pas servi (spec § 9.4 : chaque recette le note)."""
        sam = table.eater()
        session = table.to_store(table.rice_and_chicken(), without=[table.chicken])
        shelf(table, table.chicken, "200")

        response = await store(application, sam, session, await as_proposed(application, sam, session))

        assert response.status_code == 200, response.text
        portions = portions_of(table, session)
        assert (sum(p["grams"] for p in portions), sum(p["kcal"] for p in portions)) == (1000, 1400)
        assert held(table, table.chicken) == 200

    async def test_each_container_carries_its_share_of_the_estimate_margin(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam, lea = table.eater(), table.eater()
        recipe = table.rice_and_chicken()
        eggs = table.kitchen.food("oeuf", {"energie_kcal": 140, "proteines_g": 12})
        table.kitchen.ingredient(recipe, 3, "2 oeufs", food=eggs, quantity=2, grams=100)
        session = table.to_store(recipe)

        response = await store(application, sam, session, await as_proposed(application, sam, session))

        assert response.status_code == 200, response.text
        portions = cursor_rows(
            table,
            "select for_user_id, kcal_margin, protein_g_margin from public.portion"
            " where cook_session_id = %s",
            session,
        )
        assert {portion["for_user_id"] for portion in portions} == {sam.person, lea.person}
        assert sum(portion["kcal_margin"] for portion in portions) == pytest.approx(
            140 * PIECE_MARGIN, abs=Decimal("0.2")
        )
        assert sum(portion["protein_g_margin"] for portion in portions) == pytest.approx(
            12 * PIECE_MARGIN, abs=Decimal("0.2")
        )

    async def test_a_dish_without_values_is_stored_with_none_counted(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        table.kitchen.ingredient(recipe, 3, "du beurre", food=table.kitchen.food("beurre"))
        session = table.to_store(recipe)

        response = await store(application, sam, session, await as_proposed(application, sam, session))

        assert response.status_code == 200, response.text
        assert {(p["kcal"], p["grams"] > 0, p["values_unknown"]) for p in portions_of(table, session)} == {
            (0, True, True)
        }

    async def test_what_the_cook_says_is_left_is_what_is_left(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        session = table.to_store(table.rice_and_chicken())
        shelf(table, table.rice, "1000")
        shelf(table, table.chicken, "800")
        corrections = [{"food_id": str(table.rice), "remaining": 900}]

        response = await store(
            application,
            sam,
            session,
            await as_proposed(application, sam, session, pantry_corrections=corrections),
        )

        assert response.status_code == 200, response.text
        assert (held(table, table.rice), held(table, table.chicken)) == (900, 200)

    async def test_leaving_the_pantry_alone_touches_nothing(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        session = table.to_store(table.rice_and_chicken())
        shelf(table, table.rice, "1000")

        body = await as_proposed(application, sam, session, touch_pantry=False)
        response = await store(application, sam, session, body)

        assert response.status_code == 200, response.text
        assert held(table, table.rice) == 1000

    async def test_cooked_three_days_ago_the_fridge_holds_until_tomorrow(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        session = table.to_store(table.rice_and_chicken())
        cooked_on = today() - timedelta(days=3)
        body = await as_proposed(application, sam, session, cooked_on=cooked_on.isoformat())

        response = await store(application, sam, session, body)

        assert response.status_code == 200, response.text
        assert {p["expires_at"].astimezone(PARIS).date() for p in portions_of(table, session)} == {
            today() + timedelta(days=1)
        }

    async def test_a_container_frozen_more_than_two_days_after_cooking_stores_nothing(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken(freezable=True)
        session = table.to_store(recipe)
        cooked_on = today() - timedelta(days=3)
        body = await as_proposed(
            application,
            sam,
            session,
            cooked_on=cooked_on.isoformat(),
            placements=[placement(recipe, sam, 3, 1)],
        )

        response = await store(application, sam, session, body)

        assert (response.status_code, response.json()["code"]) == (422, "congeler_trop_tard")
        assert portions_of(table, session) == []


class TestThePlaces:
    """Où ranger est un état du dressage, avec sa version (spec § 12.3, critère 38)."""

    async def test_a_moved_container_is_seen_by_the_other_phone(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam, lea = table.eater(), table.eater()
        recipe = table.rice_and_chicken(freezable=True)
        session = table.to_store(recipe)
        moved = [placement(recipe, sam, 1, 1), placement(recipe, lea, 2, 0)]

        response = await place(application, sam, session, moved)

        assert response.status_code == 200, response.text
        assert response.json() == {"version": 2}
        assert response.headers["ETag"] == '"v2"'
        seen = (await preview(application, lea, session)).json()
        assert (seen["version"], seen["placements"]) == (2, moved)

    async def test_storing_what_the_other_phone_showed_before_a_move_stores_nothing(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam, lea = table.eater(), table.eater()
        recipe = table.rice_and_chicken(freezable=True)
        session = table.to_store(recipe)
        stale = await as_proposed(application, lea, session)
        moved = [placement(recipe, sam, 1, 1), placement(recipe, lea, 2, 0)]
        assert (await place(application, sam, session, moved)).status_code == 200

        refused = await store(application, lea, session, stale)

        assert (refused.status_code, refused.json()["code"]) == (409, "dressage_change")
        assert refused.json()["changed_by"] == name_of(table, sam)
        assert portions_of(table, session) == []
        stored = await store(application, lea, session, await as_proposed(application, lea, session))
        assert stored.status_code == 200, stored.text
        assert sorted(portion["location"] for portion in portions_of(table, session)) == [
            "congelateur",
            "frigo",
            "frigo",
            "frigo",
        ]

    async def test_a_dressing_changed_on_my_other_phone_names_no_one(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam, lea = table.eater(), table.eater()
        recipe = table.rice_and_chicken(freezable=True)
        session = table.to_store(recipe)
        stale = await as_proposed(application, sam, session)
        moved = [placement(recipe, sam, 1, 1), placement(recipe, lea, 2, 0)]
        assert (await place(application, sam, session, moved)).status_code == 200

        refused = await store(application, sam, session, stale)

        assert (refused.status_code, refused.json()["code"], refused.json()["changed_by"]) == (
            409,
            "dressage_change",
            None,
        )

    async def test_the_same_places_again_keep_the_version(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken(freezable=True)
        session = table.to_store(recipe)
        moved = [placement(recipe, sam, 3, 1)]
        await place(application, sam, session, moved)

        again = await place(application, sam, session, moved, version=2)

        assert again.json() == {"version": 2}

    async def test_a_warning_counts_what_stays_in_the_fridge(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken(freezable=None)
        session = table.to_store(recipe)

        await place(application, sam, session, [placement(recipe, sam, 3, 1)])

        assert [
            warning["count"] for warning in (await preview(application, sam, session)).json()["warnings"]
        ] == [3]

    async def test_a_new_count_starts_again_from_the_proposal(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken(freezable=True)
        session = table.to_store(recipe)
        await place(application, sam, session, [placement(recipe, sam, 1, 3)])

        changed = await application.put(
            f"/api/v1/cooking-sessions/{session}/dressing",
            headers=sam.headers | WRITE | {"If-Match": '"v2"', "Idempotency-Key": f'"{uuid4()}"'},
            json={"recipes": [{"recipe_id": str(recipe), "containers": 5, "split": None}]},
        )

        assert changed.status_code == 200, changed.text
        seen = (await preview(application, sam, session)).json()
        assert (seen["version"], seen["placements"]) == (3, [placement(recipe, sam, 2, 3)])

    async def test_a_weighing_keeps_the_places(self, application: httpx.AsyncClient, table: Table) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken(freezable=True)
        session = table.to_store(recipe)
        await place(application, sam, session, [placement(recipe, sam, 1, 3)])

        weighed = await application.post(
            f"/api/v1/cooking-sessions/{session}/dressing/weighings",
            headers=sam.headers | WRITE | {"Idempotency-Key": f'"{uuid4()}"'},
            json={"recipe_id": str(recipe), "grams": 1400},
        )

        assert weighed.status_code == 200, weighed.text
        assert (await preview(application, sam, session)).json()["placements"] == [
            placement(recipe, sam, 1, 3)
        ]

    async def test_a_stale_version_is_refused_with_the_current_one(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam, lea = table.eater(), table.eater()
        recipe = table.rice_and_chicken(freezable=True)
        session = table.to_store(recipe)
        await place(application, sam, session, [placement(recipe, sam, 1, 1), placement(recipe, lea, 2, 0)])

        response = await place(
            application, lea, session, [placement(recipe, sam, 2, 0), placement(recipe, lea, 0, 2)]
        )

        assert (response.status_code, response.headers["ETag"]) == (412, '"v2"')
        assert (await preview(application, lea, session)).json()["placements"] == [
            placement(recipe, sam, 1, 1),
            placement(recipe, lea, 2, 0),
        ]

    async def test_places_that_do_not_store_each_container_once_are_refused(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken(freezable=True)
        session = table.to_store(recipe)

        response = await place(application, sam, session, [placement(recipe, sam, 4, 1)])

        assert (response.status_code, response.json()["code"]) == (422, "rangement_invalide")
        assert (await preview(application, sam, session)).json()["version"] == 1

    async def test_a_stored_session_takes_no_more_places(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken(freezable=True)
        session = table.to_store(recipe)
        await store(application, sam, session, await as_proposed(application, sam, session))

        response = await place(application, sam, session, [placement(recipe, sam, 0, 4)])

        assert (response.status_code, response.json()["code"]) == (409, "session_etat_incompatible")


class TestRefusals:
    @pytest.mark.parametrize(
        "placements",
        [
            pytest.param(lambda recipe, sam: [placement(recipe, sam, 3, 0)], id="une de moins"),
            pytest.param(lambda recipe, sam: [placement(recipe, sam, 4, 1)], id="une de plus"),
            pytest.param(
                lambda recipe, sam: [placement(recipe, sam, 2, 0), placement(recipe, sam, 2, 0)],
                id="deux fois",
            ),
            pytest.param(lambda recipe, sam: [placement(uuid4(), sam, 4, 0)], id="une autre recette"),
        ],
    )
    async def test_placements_must_be_the_containers_of_the_dressing(
        self, application: httpx.AsyncClient, table: Table, placements: Any
    ) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)

        body = await as_proposed(application, sam, session, placements=placements(recipe, sam))
        response = await store(application, sam, session, body)

        assert (response.status_code, response.json()["code"]) == (422, "rangement_invalide")
        assert portions_of(table, session) == []

    async def test_a_correction_off_the_card_is_refused(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        session = table.to_store(table.rice_and_chicken())
        corrections = [{"food_id": str(table.chicken), "remaining": 100}]

        body = await as_proposed(application, sam, session, pantry_corrections=corrections)
        response = await store(application, sam, session, body)

        assert (response.status_code, response.json()["code"]) == (422, "correction_hors_carte")

    async def test_more_left_than_there_was_is_refused(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        session = table.to_store(table.rice_and_chicken())
        shelf(table, table.rice, "1000")
        corrections = [{"food_id": str(table.rice), "remaining": 1200}]

        body = await as_proposed(application, sam, session, pantry_corrections=corrections)
        response = await store(application, sam, session, body)

        assert (response.status_code, response.json()["code"]) == (422, "correction_au_dela_du_placard")
        assert (portions_of(table, session), held(table, table.rice)) == ([], 1000)

    async def test_a_dish_too_heavy_for_its_containers_is_refused(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        session = table.to_store(table.rice_and_chicken())
        table.fabrique.admin.execute(
            "update public.cook_dressing_recipe set containers = 1, weighed_g = 6000 where session_id = %s",
            (session,),
        )

        response = await store(application, sam, session, await as_proposed(application, sam, session))

        assert (response.status_code, response.json()["code"]) == (422, "barquette_invraisemblable")

    @pytest.mark.parametrize("days", [-4, 1])
    async def test_the_cooking_day_is_one_of_the_last_four(
        self, application: httpx.AsyncClient, table: Table, days: int
    ) -> None:
        sam = table.eater()
        session = table.to_store(table.rice_and_chicken())
        cooked_on = (today() + timedelta(days=days)).isoformat()

        response = await store(
            application, sam, session, await as_proposed(application, sam, session, cooked_on=cooked_on)
        )

        assert (response.status_code, response.json()["code"]) == (422, "cuit_le_invalide")

    async def test_corrections_without_touching_the_pantry_contradict_each_other(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        session = table.to_store(table.rice_and_chicken())
        body = await as_proposed(
            application,
            sam,
            session,
            touch_pantry=False,
            pantry_corrections=[{"food_id": str(table.rice), "remaining": 1}],
        )

        response = await store(application, sam, session, body)

        assert response.status_code == 422
