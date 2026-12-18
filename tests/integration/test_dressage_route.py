"""Le dressage d'une session à ranger (spec § 12.1, § 12.3 ; plan Cuisiner C6b ; A22, T6) par ses routes.

`GET …/dressing` rend à chacun les barquettes de tous, et à lui seul son diagnostic et son complément ;
`PUT …/dressing` pose le nombre et le partage sous `If-Match` et `Idempotency-Key` ;
`POST …/dressing/weighings` pose le poids pesé. Le banc et le plat de référence sont dans `_dressage.py`.
"""

import asyncio
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de
from _dressage import Eater, Table, containers_of
from _plan import one, ready_session

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

RICE_AND_CHICKEN_G = 1450
WRITE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


async def dressing(
    application: httpx.AsyncClient, eater: Eater, session: UUID, **headers: str
) -> httpx.Response:
    return await application.get(
        f"/api/v1/cooking-sessions/{session}/dressing", headers=eater.headers | headers
    )


async def redress(
    application: httpx.AsyncClient, eater: Eater, session: UUID, version: int, *recipes: dict[str, Any]
) -> httpx.Response:
    return await application.put(
        f"/api/v1/cooking-sessions/{session}/dressing",
        headers=eater.headers | WRITE | {"If-Match": f'"v{version}"', "Idempotency-Key": f'"{uuid4()}"'},
        json={"recipes": list(recipes)},
    )


async def weigh(
    application: httpx.AsyncClient, eater: Eater, session: UUID, recipe: UUID, grams: int, **extra: Any
) -> httpx.Response:
    return await application.post(
        f"/api/v1/cooking-sessions/{session}/dressing/weighings",
        headers=eater.headers | WRITE | {"Idempotency-Key": f'"{uuid4()}"'},
        json={"recipe_id": str(recipe), "grams": grams} | extra,
    )


def change(recipe: UUID, containers: int, split: dict[UUID, int] | None = None) -> dict[str, Any]:
    return {
        "recipe_id": str(recipe),
        "containers": containers,
        "split": None if split is None else {str(person): count for person, count in split.items()},
    }


def shares(*grams_by_eater: tuple[Eater, list[int]]) -> list[dict[str, Any]]:
    return [{"person_id": str(eater.person), "grams": grams} for eater, grams in grams_by_eater]


def numbers_in(document: Any) -> set[float]:
    match document:
        case dict():
            return set().union(*(numbers_in(value) for value in document.values()))
        case list():
            return set().union(*(numbers_in(value) for value in document))
        case bool() | None:
            return set()
        case int() | float():
            return {float(document)}
        case _:
            return set()


class TestTheDressing:
    async def test_each_eater_sees_every_share_and_only_their_own_advice(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        # Repas visés : 840 kcal et 42 g de protéines pour Sam, 630 kcal et 52,5 g pour Léa. Le plat se
        # partage à 4 contre 3 ; chaque barquette fait 530 kcal x 4/3 ou x 1 : les deux sont légers, et Léa
        # manque de protéines (35,6 g sur 52,5) : 175 g de skyr.
        sam, lea = table.eater((2400, 120)), table.eater((1800, 150))
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)

        for_sam, for_lea = (
            await dressing(application, sam, session),
            await dressing(application, lea, session),
        )

        assert for_sam.status_code == 200, for_sam.text
        assert for_sam.headers["etag"] == '"v1"'
        expected = {
            "recipe_id": str(recipe),
            "title": "Riz au poulet",
            "containers": 4,
            "split": None,
            "estimated_g": RICE_AND_CHICKEN_G,
            "weighed_g": None,
            "values_unknown": False,
            "by_goals": True,
            "shares": shares((sam, [414, 414]), (lea, [311, 311])),
            "diagnosis": {"kind": "light", "proposed_count": 3},
        }
        assert for_sam.json() == {"version": 1, "stored": None, "recipes": [expected | {"complement": None}]}
        assert for_lea.json() == {
            "version": 1,
            "stored": None,
            "recipes": [expected | {"complement": {"food": "skyr", "grams": 175}}],
        }

    async def test_no_target_reaches_any_response(self, application: httpx.AsyncClient, table: Table) -> None:
        # Critère 48 : ni les objectifs de l'autre, ni les siens, ni leur repas visé ; le rapport des poids
        # les laisse deviner, c'est le risque accepté de la spec (A22).
        targets = {"sam": (2437, 131), "lea": (1789, 97)}
        sam, lea = table.eater(targets["sam"]), table.eater(targets["lea"])
        session = table.to_store(table.rice_and_chicken())
        rows = table.fabrique.admin.execute(
            "select kcal, protein_g, fiber_g, carb_g, fat_g from public.nutrition_target"
            " where user_profile_id = any(%s)",
            ([sam.person, lea.person],),
        ).fetchall()
        forbidden = {float(value) for row in rows for value in row}
        forbidden |= {float(value) * 0.35 for row in rows for value in row[:2]}

        for eater in (sam, lea):
            response = await dressing(application, eater, session)
            assert response.status_code == 200
            assert numbers_in(response.json()) & forbidden == set()

    async def test_a_recipe_without_values_is_shared_equally(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam, lea = table.eater((2400, 120)), table.eater((1800, 150))
        recipe = table.kitchen.recipe("Riz salé", household=table.household, servings=4)
        table.kitchen.ingredient(
            recipe, 1, "400 g de riz", food=table.rice, quantity=400, unit="g", grams=400
        )
        table.kitchen.ingredient(recipe, 2, "un peu de sel de Guérande")
        table.kitchen.step(recipe, 1, "Cuire le riz.", minutes=12, load_type="passif", appliance="plaques")
        session = table.to_store(recipe)

        body = (await dressing(application, sam, session)).json()

        dressed = body["recipes"][0]
        assert (dressed["estimated_g"], dressed["values_unknown"], dressed["by_goals"]) == (1000, True, False)
        assert (dressed["diagnosis"], dressed["complement"]) == (None, None)
        assert dressed["shares"] == shares((sam, [250, 250]), (lea, [250, 250]))

    async def test_a_recipe_that_heats_nothing_keeps_its_raw_weight(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        # Spec § 12.1 : le poids des ingrédients « corrigé de ce que la cuisson change » ; sans cuisson, rien
        # ne change. Un blender ne cuit pas.
        sam = table.eater()
        recipe = table.kitchen.recipe("Taboulé au poulet", household=table.household, servings=4)
        table.kitchen.ingredient(
            recipe, 1, "400 g de riz", food=table.rice, quantity=400, unit="g", grams=400
        )
        table.kitchen.ingredient(
            recipe, 2, "600 g de poulet", food=table.chicken, quantity=600, unit="g", grams=600
        )
        table.kitchen.step(recipe, 1, "Mixer la sauce.", minutes=2, load_type="actif", appliance="blender")
        table.kitchen.step(recipe, 2, "Mélanger.", minutes=3, load_type="actif")
        session = table.to_store(recipe)

        body = (await dressing(application, sam, session)).json()

        assert body["recipes"][0]["estimated_g"] == 1000

    async def test_without_any_target_the_dish_is_shared_equally(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam, lea = table.eater(), table.eater()
        session = table.to_store(table.rice_and_chicken())

        recipe = (await dressing(application, sam, session)).json()["recipes"][0]

        assert recipe["shares"] == shares((sam, [363, 363]), (lea, [362, 362]))
        assert (recipe["diagnosis"], recipe["complement"], recipe["by_goals"]) == (None, None, False)

    async def test_three_eaters_one_without_targets_counts_as_their_mean(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        # Repas visés 840, 630 et leur moyenne 735 : 1 450 g se partagent 553, 414 et 483.
        sam, lea, tom = table.eater((2400, 120)), table.eater((1800, 150)), table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        await redress(application, sam, session, 1, change(recipe, 3))

        body = (await dressing(application, tom, session)).json()

        assert body["recipes"][0]["shares"] == shares((sam, [553]), (lea, [414]), (tom, [483]))
        assert body["recipes"][0]["by_goals"] is True
        assert (body["recipes"][0]["diagnosis"], body["recipes"][0]["complement"]) == (None, None)

    async def test_a_household_of_one_takes_every_container(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater((2400, 120))
        session = table.to_store(table.rice_and_chicken())

        recipe = (await dressing(application, sam, session)).json()["recipes"][0]

        assert recipe["shares"] == shares((sam, [363, 363, 362, 362]))

    async def test_a_dropped_recipe_is_not_dressed(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        cooked, dropped = table.rice_and_chicken(), table.rice_and_chicken("Riz au poulet bis")
        session = table.to_store(cooked, dropped=[dropped])

        body = (await dressing(application, sam, session)).json()

        assert [recipe["recipe_id"] for recipe in body["recipes"]] == [str(cooked)]

    async def test_a_recipe_without_any_weight_waits_for_the_scales(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        recipe = table.kitchen.recipe("Soupe du marché", household=table.household, servings=4)
        table.kitchen.ingredient(recipe, 1, "des légumes")
        session = table.to_store(recipe)

        waiting = (await dressing(application, sam, session)).json()["recipes"][0]
        weighed = await weigh(application, sam, session, recipe, 1800)

        assert (waiting["estimated_g"], waiting["shares"]) == (None, [])
        assert weighed.status_code == 200, weighed.text
        recipe_now = (await dressing(application, sam, session)).json()["recipes"][0]
        assert recipe_now["shares"] == shares((sam, [450, 450, 450, 450]))

    async def test_a_counted_ingredient_without_a_weight_waits_for_the_scales(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        # Deux boîtes dont le foyer n'a pas dit le poids : le riz seul (1 000 g cuits) ne serait pas le plat,
        # et une vraie pesée ne doit pas passer pour un oubli du récipient.
        sam = table.eater()
        recipe = table.kitchen.recipe("Riz aux pois chiches", household=table.household, servings=4)
        table.kitchen.ingredient(
            recipe, 1, "400 g de riz", food=table.rice, quantity=400, unit="g", grams=400
        )
        chickpeas = table.kitchen.food("pois chiche", {"energie_kcal": 120, "proteines_g": 7})
        table.kitchen.ingredient(
            recipe, 2, "2 boîtes de pois chiches", food=chickpeas, quantity=2, unit="boîte"
        )
        table.kitchen.step(recipe, 1, "Cuire le riz.", minutes=12, load_type="passif", appliance="plaques")
        session = table.to_store(recipe)

        waiting = (await dressing(application, sam, session)).json()["recipes"][0]
        weighed = await weigh(application, sam, session, recipe, 2600)

        assert (waiting["estimated_g"], waiting["shares"]) == (None, [])
        assert weighed.status_code == 200, weighed.text

    async def test_a_measured_seasoning_keeps_the_estimate(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        # Une cuillère de sel ne pèse rien qui compte : le plat reste estimé sans elle.
        sam = table.eater()
        recipe = table.kitchen.recipe("Riz salé à la cuillère", household=table.household, servings=4)
        table.kitchen.ingredient(
            recipe, 1, "400 g de riz", food=table.rice, quantity=400, unit="g", grams=400
        )
        salt = table.kitchen.food("sel", subgroup="sels")
        table.kitchen.ingredient(recipe, 2, "1 c. à café de sel", food=salt, quantity=1, unit="c. à café")
        table.kitchen.step(recipe, 1, "Cuire le riz.", minutes=12, load_type="passif", appliance="plaques")
        session = table.to_store(recipe)

        body = (await dressing(application, sam, session)).json()

        assert body["recipes"][0]["estimated_g"] == 1000

    async def test_a_recipe_lighter_than_a_gram_waits_for_the_scales(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        recipe = table.kitchen.recipe("Riz à la pincée", household=table.household, servings=4)
        table.kitchen.ingredient(
            recipe, 1, "0,1 g de riz", food=table.rice, quantity=0.1, unit="g", grams=0.1
        )
        session = table.to_store(recipe)

        response = await dressing(application, sam, session)

        assert response.status_code == 200, response.text
        waiting = response.json()["recipes"][0]
        assert (waiting["estimated_g"], waiting["shares"]) == (None, [])

    async def test_the_snapshot_holds_when_the_recipe_changes(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam, _ = table.eater((2400, 120)), table.eater((1800, 150))
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        before = (await dressing(application, sam, session)).json()

        admin = table.fabrique.admin
        admin.execute(
            "update public.recipe_ingredient set qty = 900, grams_reference = 900 where recipe_id = %s",
            (recipe,),
        )
        admin.execute(
            "update public.food set nutrients = '{\"energie_kcal\": 10}' where id = %s", (table.chicken,)
        )
        admin.execute("update public.food_yield_factor set factor = 1 where food_id = %s", (table.rice,))
        admin.execute(
            "update public.recipe set title = 'Autre chose', yield_servings = 2 where id = %s", (recipe,)
        )

        assert (await dressing(application, sam, session)).json() == before

    async def test_a_split_naming_someone_gone_falls_back_to_equal_shares(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam, lea = table.eater(), table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        table.fabrique.admin.execute(
            "update public.cook_dressing_recipe set split = jsonb_build_object(%s::text, 4)"
            " where session_id = %s",
            (str(uuid4()), session),
        )

        recipe_now = (await dressing(application, sam, session)).json()["recipes"][0]

        assert (recipe_now["split"], recipe_now["shares"]) == (
            None,
            shares((sam, [363, 363]), (lea, [362, 362])),
        )

    async def test_an_unchanged_dressing_answers_304(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        session = table.to_store(table.rice_and_chicken())

        response = await dressing(application, sam, session, **{"If-None-Match": '"v1"'})

        assert response.status_code == 304

    async def test_another_household_finds_nothing(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        stranger = Table(table.fabrique, table.kitchen).eater()

        responses = [
            await dressing(application, stranger, session),
            await redress(application, stranger, session, 1, change(recipe, 2)),
            await weigh(application, stranger, session, recipe, 1400),
        ]

        assert [(r.status_code, r.json()["code"]) for r in responses] == [(404, "session_introuvable")] * 3

    async def test_a_session_still_cooking_has_no_dressing(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        session = ready_session(table.fabrique, table.household)

        response = await dressing(application, sam, session)

        assert (response.status_code, response.json()["code"], response.json()["state"]) == (
            409,
            "session_etat_incompatible",
            "ready",
        )


class TestTheSplit:
    async def test_a_split_reshares_and_moves_the_version(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam, lea = table.eater(), table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)

        response = await redress(
            application, lea, session, 1, change(recipe, 3, {sam.person: 2, lea.person: 1})
        )

        assert response.status_code == 200, response.text
        assert response.headers["etag"] == '"v2"'
        body = response.json()
        dressed = body["recipes"][0]
        assert (body["version"], dressed["containers"]) == (2, 3)
        assert dressed["split"] == {str(sam.person): 2, str(lea.person): 1}
        assert dressed["shares"] == shares((sam, [484, 483]), (lea, [483]))

    async def test_the_same_split_again_keeps_the_version(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)

        response = await redress(application, sam, session, 1, change(recipe, 4))

        assert (response.status_code, response.headers["etag"]) == (200, '"v1"')

    async def test_a_stale_version_is_refused_with_the_current_one(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        await redress(application, sam, session, 1, change(recipe, 3))

        response = await redress(application, sam, session, 1, change(recipe, 5))

        assert (response.status_code, response.headers["etag"]) == (412, '"v2"')
        assert containers_of(table, session, recipe) == 3

    async def test_of_two_simultaneous_splits_the_second_is_refused(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam, lea = table.eater(), table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)

        first, second = await asyncio.gather(
            redress(application, sam, session, 1, change(recipe, 3)),
            redress(application, lea, session, 1, change(recipe, 5)),
        )

        assert sorted([first.status_code, second.status_code]) == [200, 412]
        winner = 3 if first.status_code == 200 else 5
        assert containers_of(table, session, recipe) == winner
        assert one(
            table.fabrique, "select dressing_version from public.cook_session where id = %s", session
        ) == {"dressing_version": 2}

    async def test_a_split_for_someone_outside_the_household_is_refused(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        stranger = Table(table.fabrique, table.kitchen).eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)

        response = await redress(
            application, sam, session, 1, change(recipe, 4, {sam.person: 3, stranger.person: 1})
        )

        assert (response.status_code, response.json()["code"]) == (409, "partage_hors_du_foyer")
        assert containers_of(table, session, recipe) == 4

    @pytest.mark.parametrize(
        "recipe_change",
        [
            pytest.param(
                lambda sam, recipe: change(recipe, 4, {sam: 3}), id="le partage ne fait pas le compte"
            ),
            pytest.param(lambda sam, recipe: change(recipe, 0), id="aucune barquette"),
            pytest.param(lambda sam, recipe: change(recipe, 41), id="plus de quarante barquettes"),
            pytest.param(
                lambda sam, recipe: change(recipe, 2, {sam: 3, uuid4(): -1}), id="un compte négatif"
            ),
        ],
    )
    async def test_a_malformed_split_is_refused(
        self, application: httpx.AsyncClient, table: Table, recipe_change: Any
    ) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)

        response = await redress(application, sam, session, 1, recipe_change(sam.person, recipe))

        assert response.status_code == 422, response.text
        assert containers_of(table, session, recipe) == 4

    async def test_a_recipe_not_dressed_is_refused(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        cooked, dropped = table.rice_and_chicken(), table.rice_and_chicken("Riz au poulet bis")
        session = table.to_store(cooked, dropped=[dropped])

        responses = [
            await redress(application, sam, session, 1, change(cooked, 3), change(dropped, 2)),
            await weigh(application, sam, session, dropped, 1400),
        ]

        assert [(r.status_code, r.json()["code"]) for r in responses] == [(422, "recette_non_dressee")] * 2
        assert containers_of(table, session, cooked) == 4

    async def test_a_split_after_storing_is_refused(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        table.fabrique.admin.execute(
            "update public.cook_session set state = 'stored' where id = %s", (session,)
        )

        response = await redress(application, sam, session, 1, change(recipe, 3))

        assert (response.status_code, response.json()["code"], response.json()["state"]) == (
            409,
            "session_etat_incompatible",
            "stored",
        )


class TestTheScales:
    async def test_a_weighing_sets_the_weight_and_keeps_the_advice(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam, lea = table.eater((2400, 120)), table.eater((1800, 150))
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        before = (await dressing(application, lea, session)).json()["recipes"][0]

        response = await weigh(application, lea, session, recipe, 1400)

        assert response.status_code == 200, response.text
        assert (response.headers["etag"], response.json()) == ('"v2"', {"version": 2, "weighed_g": 1400})
        after = (await dressing(application, lea, session)).json()["recipes"][0]
        assert after["weighed_g"] == 1400
        assert after["shares"] == shares((sam, [400, 400]), (lea, [300, 300]))
        assert (after["diagnosis"], after["complement"]) == (before["diagnosis"], before["complement"])

    async def test_a_weight_far_from_the_estimate_asks_for_confirmation(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        # 724 g : moins de la moitié des 1 450 g estimés, « sans le récipient ? ».
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)

        refused = await weigh(application, sam, session, recipe, 724)
        confirmed = await weigh(application, sam, session, recipe, 724, confirm=True)

        assert refused.status_code == 422
        assert (refused.json()["code"], refused.json()["confirm_required"]) == ("poids_hors_bornes", True)
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json() == {"version": 2, "weighed_g": 724}

    async def test_the_bounds_are_half_and_double_the_estimate(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)

        statuses = [
            (await weigh(application, sam, session, recipe, grams)).status_code for grams in (725, 2900, 2901)
        ]

        assert statuses == [200, 200, 422]

    async def test_without_an_estimate_a_container_heavier_than_a_serving_asks_for_confirmation(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        # Vérification monde Cuisiner : 20 000 g pour 4 barquettes, un zéro de trop, faisaient 4 barquettes
        # de 5 kg sans un mot.
        sam = table.eater()
        recipe = table.kitchen.recipe("Soupe du marché", household=table.household, servings=4)
        table.kitchen.ingredient(recipe, 1, "des légumes")
        session = table.to_store(recipe)

        refused = await weigh(application, sam, session, recipe, 20000)
        confirmed = await weigh(application, sam, session, recipe, 20000, confirm=True)

        assert refused.status_code == 422
        assert (refused.json()["code"], refused.json()["confirm_required"]) == ("poids_hors_bornes", True)
        assert confirmed.status_code == 200, confirmed.text

    async def test_weighing_the_same_weight_again_keeps_the_version(
        self, application: httpx.AsyncClient, table: Table
    ) -> None:
        sam = table.eater()
        recipe = table.rice_and_chicken()
        session = table.to_store(recipe)
        await weigh(application, sam, session, recipe, 1400)

        response = await weigh(application, sam, session, recipe, 1400)

        assert response.headers["etag"] == '"v2"'
