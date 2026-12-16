"""La preuve de bout en bout de la voie « courses, ranger, coût » du monde Cuisiner (plan C10) : l'application
entière contre la pile locale.

Chaque route a ses propres tests ; ceux-ci jouent Sam et Léa comme le front : une clé de ligne, une version
ou une proposition lues dans une réponse servent à l'appel suivant. La base ne reçoit en direct que ce
qu'écrivent d'autres voies, sans route ici : la validation du menu, la cuisine, un brouillon de recette. Les
valeurs sont celles de la spec (§ 12.1) : Sam vise 2 400 kcal et Léa 1 970, si bien que « Riz au poulet »
pesé à 1 180 g fait des barquettes de 324 g et 266 g ; la session range 10 barquettes.

Le pas 9 du plan (le ticket synthétique avec un numéro de carte) attend les brouillons de ticket (C8c) ; le
Budget ne livre pas encore ses opérations « Courses » : la session n'en propose aucune. Données inventées.
"""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from _client import application_de_test, client_de
from _dressage import Eater, Table
from _fabrique import Fabrique
from _plan import add_to_menu, one, ready_session
from test_dressage_route import numbers_in
from test_recipes_http import Kitchen

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

LIST = "/api/v1/shopping-list"
SESSIONS = "/api/v1/cooking-sessions"
WRITE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
FRESH_BROCCOLI, FROZEN_BROCCOLI = "20057", "20204"


@dataclass
class Scene:
    client: httpx.AsyncClient
    table: Table
    sam: Eater
    lea: Eater

    @property
    def admin(self) -> psycopg.Connection[tuple[object, ...]]:
        return self.table.fabrique.admin

    async def write(
        self, eater: Eater, method: str, path: str, body: object = None, **headers: str
    ) -> httpx.Response:
        """Un appui du front : chaque appui porte sa propre clé d'idempotence."""
        sent = eater.headers | WRITE | {"Idempotency-Key": f'"{uuid4()}"'} | headers
        return await self.client.request(method, path, json=body, headers=sent)

    async def read(self, eater: Eater, path: str) -> httpx.Response:
        return await self.client.get(path, headers=eater.headers)

    async def shopping_list(self, eater: Eater) -> dict[str, Any]:
        response = await self.read(eater, LIST)
        assert response.status_code == 200, response.text
        return response.json()  # type: ignore[no-any-return]

    async def line(self, eater: Eater, food: UUID) -> tuple[str, dict[str, Any]]:
        """La ligne de l'aliment, avec son rayon, telle que la liste la montre."""
        return lines(await self.shopping_list(eater))[f"food:{food}"]

    async def take(self, eater: Eater, food: UUID, line: dict[str, Any], grams: float) -> httpx.Response:
        return await self.write(
            eater,
            "PUT",
            f"/api/v1/shopping-lines/food:{food}/taken",
            {"taken": [{"amount": grams, "unit": "g"}]},
            **{"If-Match": f'"v{line["version"]}"'},
        )

    async def open_menu(self, eater: Eater, *recipes: UUID) -> UUID:
        """« Cuisiner » : une session naît au menu, puis chaque recette y est retenue pour 4."""
        session = uuid4()
        opened = await self.write(eater, "POST", SESSIONS, {"id": str(session), "target_servings": 4})
        assert opened.status_code == 201, opened.text
        for recipe in recipes:
            await self.retain(eater, session, recipe)
        return session

    async def retain(self, eater: Eater, session: UUID, recipe: UUID) -> httpx.Response:
        retained = await self.write(
            eater, "POST", f"{SESSIONS}/{session}/recipes", {"recipe_id": str(recipe), "servings": 4}
        )
        assert retained.status_code == 200, retained.text
        return retained

    def shelf(self, food: UUID, grams: int, label: str) -> None:
        self.admin.execute(
            "insert into public.stock_item (household_id, label, food_id, quantity, unit, location)"
            " values (%s, %s, %s, %s, 'g', 'frigo')",
            (self.table.household, label, food, grams),
        )

    async def store(self, eater: Eater, session: UUID) -> httpx.Response:
        """« Tout ranger » tel que proposé."""
        return await self.write(
            eater, "POST", f"{SESSIONS}/{session}/storages", await self.tidy_up(eater, session)
        )

    async def tidy_up(self, eater: Eater, session: UUID) -> dict[str, Any]:
        """Le corps de « Tout ranger » tel que l'écran le propose, sous une clé neuve."""
        proposal = (await self.read(eater, f"{SESSIONS}/{session}/storage-preview")).json()
        return {
            "key": str(uuid4()),
            "dressing_version": proposal["version"],
            "cooked_on": proposal["cooked_on"],
            "placements": proposal["placements"],
        }

    def held(self, food: UUID) -> Decimal:
        total: Decimal = one(
            self.table.fabrique,
            "select coalesce(sum(quantity), 0) as total from public.stock_item"
            " where household_id = %s and food_id = %s",
            self.table.household,
            food,
        )["total"]
        return total

    # Ce que d'autres voies écrivent sans route ici.

    def validate_menu(self, session: UUID) -> None:
        """« Valider le menu » (voie S) : le placard ne couvre pas tout, la session part en courses."""
        self.admin.execute("update public.cook_session set state = 'shopping' where id = %s", (session,))

    def cook(self, session: UUID, *, dropped: tuple[UUID, ...] = ()) -> None:
        """La cuisine (voie S) : tout est cuit sauf `dropped`, puis « C'est cuit ! » prépare le dressage."""
        self.admin.execute(
            "update public.cook_session set state = 'cooking', started_at = now()"
            " where id = %s and state <> 'cooking'",
            (session,),
        )
        self.admin.execute(
            "update public.cook_session_recipe set cooked = not (recipe_id = any(%s)) where session_id = %s",
            (list(dropped), session),
        )
        self.admin.execute(
            "update public.cook_session set state = 'to_store', ended_at = now() where id = %s", (session,)
        )
        self.admin.execute("select private.cuisiner_prepare_le_dressage(%s)", (session,))


def lines(shopping_list: dict[str, Any]) -> dict[str, tuple[str, dict[str, Any]]]:
    return {
        line["line_key"]: (aisle["aisle"], line)
        for aisle in shopping_list["aisles"]
        for line in aisle["lines"]
    }


def ciqual(fabrique: Fabrique, code: str) -> UUID:
    row = fabrique.admin.execute(
        "select id from public.food where source = 'ciqual' and source_code = %s", (code,)
    ).fetchone()
    assert row is not None, f"le référentiel CIQUAL n'a pas l'aliment {code} : lancer `npm run seed`"
    return row[0]  # type: ignore[no-any-return]


@pytest.fixture
async def scene(base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique) -> AsyncIterator[Scene]:
    kitchen = Kitchen(fabrique)
    table = Table(fabrique, kitchen)
    sam, lea = table.eater((2400, 120)), table.eater((1970, 150))
    for eater, name in ((sam, "Sam"), (lea, "Léa")):
        fabrique.admin.execute(
            "update public.user_profile set display_name = %s where id = %s", (name, eater.person)
        )
    async with client_de(application_de_test(base, monkeypatch)) as client:
        yield Scene(client, table, sam, lea)
    # Le foyer d'abord : ses lignes et son placard nomment les aliments de la cuisine.
    fabrique.nettoie()
    kitchen.clean()


async def test_from_the_validated_menu_to_a_ready_session(scene: Scene) -> None:
    """Pas 1 à 4 (critères 8 à 11) : la liste née du menu, les coches de l'un vues par l'autre, un remplaçant,
    puis la session prête.
    """
    sam, lea, table = scene.sam, scene.lea, scene.table
    fresh, frozen = ciqual(table.fabrique, FRESH_BROCCOLI), ciqual(table.fabrique, FROZEN_BROCCOLI)
    gratin = table.kitchen.recipe("Gratin de brocoli", household=table.household, servings=4)
    table.kitchen.ingredient(gratin, 1, "400 g de brocoli", food=fresh, quantity=400, unit="g", grams=400)
    scene.shelf(table.chicken, 600, "Poulet")
    session = await scene.open_menu(sam, table.rice_and_chicken(), gratin)
    scene.validate_menu(session)

    seen = await scene.shopping_list(lea)
    assert {key: (aisle, line["to_buy"]) for key, (aisle, line) in lines(seen).items()} == {
        f"food:{table.rice}": ("other", [{"amount": 400.0, "unit": "g"}]),
        f"food:{fresh}": ("produce", [{"amount": 400.0, "unit": "g"}]),
    }
    assert [line["line_key"] for line in seen["at_home"]] == [f"food:{table.chicken}"]

    _, rice_line = await scene.line(lea, table.rice)
    by_lea = await scene.take(lea, table.rice, rice_line, 400)
    by_sam_too = await scene.take(sam, table.rice, rice_line, 400)

    assert (by_lea.status_code, by_lea.json()["outcome"]) == (200, "checked")
    assert (by_sam_too.status_code, by_sam_too.json()["outcome"]) == (200, "already_done")
    on_sams_phone = await scene.shopping_list(sam)
    assert lines(on_sams_phone)[f"food:{table.rice}"][1]["checked_by"] == str(lea.person)
    assert on_sams_phone["checked_by"] == {str(lea.person): {"name": "Léa"}}
    assert scene.held(table.rice) == 400

    _, broccoli_line = await scene.line(sam, fresh)
    asked = {"If-Match": f'"v{broccoli_line["version"]}"'}
    not_found = await scene.write(
        sam, "POST", f"/api/v1/shopping-lines/food:{fresh}/not-found", {"choice": "replace"}, **asked
    )
    proposal = not_found.json()["proposal"]
    agreed = await scene.write(
        lea,
        "POST",
        f"/api/v1/shopping-lines/food:{fresh}/substitutions",
        {"food_id": proposal["food_id"]},
        **asked,
    )

    assert (not_found.status_code, proposal["food_id"], proposal["aisle"]) == (200, str(frozen), "frozen")
    assert (agreed.status_code, agreed.json()["line_key"]) == (200, f"food:{frozen}")
    aisle, replacement = await scene.line(sam, frozen)
    assert (aisle, replacement["to_buy"]) == ("frozen", [{"amount": 400.0, "unit": "g"}])
    assert f"food:{fresh}" not in lines(await scene.shopping_list(sam))

    last = await scene.take(lea, frozen, replacement, 400)

    assert (last.status_code, last.json()["ready_sessions"]) == (200, [str(session)])
    state = await scene.read(sam, f"{SESSIONS}/{session}")
    assert state.json()["state"] == "ready"


async def test_rice_300_g_from_the_list_to_the_pantry(scene: Scene) -> None:
    """Pas 5 et 6 (critères 26 et 46) : le riz du placard va d'abord à la session en cuisine ; la ligne cochée
    tient quand une recette part et redemande la différence quand le besoin monte ; « Je repasserai » garde la
    sauce soja après la session ; décocher après le rangement ne fait pas passer le placard sous zéro.
    """
    sam, lea, table, kitchen = scene.sam, scene.lea, scene.table, scene.table.kitchen
    soy, tomato = kitchen.food("Sauce soja"), kitchen.food("Tomate")

    def recipe(title: str, *ingredients: tuple[UUID, int]) -> UUID:
        created = kitchen.recipe(title, household=table.household, servings=4)
        for ordinal, (food, grams) in enumerate(ingredients, start=1):
            kitchen.ingredient(created, ordinal, title, food=food, quantity=grams, unit="g", grams=grams)
        return created

    monday = ready_session(table.fabrique, table.household)
    add_to_menu(table.fabrique, monday, recipe("Riz du lundi", (table.rice, 300)), servings=4, position=1)
    scene.admin.execute("update public.cook_session set state = 'cooking' where id = %s", (monday,))
    scene.shelf(table.rice, 300, "Riz")
    white_rice, salad = recipe("Riz blanc", (table.rice, 300)), recipe("Salade", (tomato, 400))
    sunday = await scene.open_menu(sam, white_rice, salad)
    scene.validate_menu(sunday)

    seen = await scene.shopping_list(lea)
    _, rice_line = lines(seen)[f"food:{table.rice}"]
    assert rice_line["to_buy"] == [{"amount": 300.0, "unit": "g"}]
    assert seen["at_home"] == []
    checked = await scene.take(lea, table.rice, rice_line, 300)
    assert checked.json()["outcome"] == "checked"

    menu = await scene.read(sam, f"{SESSIONS}/{sunday}")
    removed = await scene.write(
        sam, "DELETE", f"{SESSIONS}/{sunday}/recipes/{salad}", **{"If-Match": menu.headers["ETag"]}
    )
    assert removed.status_code == 200, removed.text
    after_removal = lines(await scene.shopping_list(sam))
    assert f"food:{tomato}" not in after_removal
    assert after_removal[f"food:{table.rice}"][1]["state"] == "checked"

    await scene.retain(sam, sunday, recipe("Riz cantonais", (table.rice, 200), (soy, 2)))
    _, partly = await scene.line(sam, table.rice)
    assert (partly["state"], partly["to_buy"]) == ("partly", [{"amount": 200.0, "unit": "g"}])
    completed = await scene.take(sam, table.rice, partly, 200)
    assert (completed.json()["outcome"], completed.json()["ready_sessions"]) == ("checked", [])

    finished = await scene.write(
        sam, "POST", f"{SESSIONS}/{sunday}/shopping-completions", {"mode": "keep_them"}
    )

    assert finished.status_code == 200, finished.text
    assert finished.json() == {"state": "ready", "blocking": []}
    # Une seule session en cuisine par foyer : celle de lundi est rangée avant.
    for session in (monday, sunday):
        scene.cook(session)
        assert (await scene.store(sam, session)).status_code == 200
    _, soy_line = await scene.line(sam, soy)
    assert soy_line["state"] == "to_resume"

    _, rice_after = await scene.line(lea, table.rice)
    unchecked = await scene.write(
        lea,
        "DELETE",
        f"/api/v1/shopping-lines/food:{table.rice}/taken",
        **{"If-Match": f'"v{rice_after["version"]}"'},
    )

    assert unchecked.status_code == 200, unchecked.text
    assert (unchecked.json()["removed"], unchecked.json()["kept"]) == ([], [{"amount": 500.0, "unit": "g"}])
    assert scene.held(table.rice) == 0


async def test_ten_containers_stored_once_then_lea_leaves(scene: Scene) -> None:
    """Pas 7 à 10 (critères 19, 20, 22, 37, 38, 48) : le dressage, la pesée, « Tout ranger » sur deux
    téléphones pendant que Léa change le partage, le coût sans Budget, puis le départ de Léa.
    """
    sam, lea, table = scene.sam, scene.lea, scene.table
    tonight, sunday = table.rice_and_chicken(), table.rice_and_chicken("Riz au poulet du dimanche")
    gratin = table.kitchen.recipe("Gratin", household=table.household, servings=4)
    gruyere = table.kitchen.food("Gruyère")
    table.kitchen.ingredient(gratin, 1, "100 g de gruyère", food=gruyere, quantity=100, unit="g", grams=100)
    session = ready_session(table.fabrique, table.household)
    for position, (recipe, servings) in enumerate(((tonight, 4), (sunday, 6), (gratin, 4)), start=1):
        add_to_menu(table.fabrique, session, recipe, servings=servings, position=position)
    scene.shelf(table.rice, 2000, "Riz")
    scene.shelf(gruyere, 200, "Gruyère")
    scene.cook(session, dropped=(gratin,))
    dressing_url = f"{SESSIONS}/{session}/dressing"

    for_sam, for_lea = (
        (await scene.read(sam, dressing_url)).json(),
        (await scene.read(lea, dressing_url)).json(),
    )

    assert [recipe["recipe_id"] for recipe in for_sam["recipes"]] == [str(tonight), str(sunday)]
    assert [recipe["complement"] for recipe in for_sam["recipes"]] == [None, None]
    assert for_lea["recipes"][0]["complement"] is not None
    targets = scene.admin.execute(
        "select kcal, protein_g, fiber_g, carb_g, fat_g from public.nutrition_target"
        " where user_profile_id = any(%s)",
        ([sam.person, lea.person],),
    ).fetchall()
    forbidden = {float(value) for row in targets for value in row}
    forbidden |= {float(value) * 0.35 for row in targets for value in row[:2]}
    assert numbers_in(for_sam) & forbidden == set()

    weighings = f"{dressing_url}/weighings"
    too_heavy = await scene.write(sam, "POST", weighings, {"recipe_id": str(tonight), "grams": 2950})
    weighed = await scene.write(sam, "POST", weighings, {"recipe_id": str(tonight), "grams": 1180})

    assert (too_heavy.status_code, too_heavy.json()["confirm_required"]) == (422, True)
    assert weighed.json() == {"version": 2, "weighed_g": 1180}
    shares = (await scene.read(lea, dressing_url)).json()["recipes"][0]["shares"]
    assert shares == [
        {"person_id": str(sam.person), "grams": [324, 324]},
        {"person_id": str(lea.person), "grams": [266, 266]},
    ]

    on_sams_screen = await scene.tidy_up(sam, session)
    split = {str(sam.person): 3, str(lea.person): 1}
    changed = await scene.write(
        lea,
        "PUT",
        dressing_url,
        {"recipes": [{"recipe_id": str(tonight), "containers": 4, "split": split}]},
        **{"If-Match": f'"v{on_sams_screen["dressing_version"]}"'},
    )
    refused = await scene.write(sam, "POST", f"{SESSIONS}/{session}/storages", on_sams_screen)

    assert changed.status_code == 200, changed.text
    assert (refused.status_code, refused.json()["code"]) == (409, "dressage_change")
    assert refused.json()["dressing"]["version"] == on_sams_screen["dressing_version"] + 1
    assert scene.held(table.rice) == 2000

    tidy_up = await scene.tidy_up(sam, session)
    on_both_phones = await asyncio.gather(
        scene.write(sam, "POST", f"{SESSIONS}/{session}/storages", tidy_up),
        scene.write(lea, "POST", f"{SESSIONS}/{session}/storages", tidy_up | {"key": str(uuid4())}),
    )

    (stored,) = (response for response in on_both_phones if response.status_code == 200)
    (too_late,) = (response for response in on_both_phones if response is not stored)
    assert (too_late.status_code, too_late.json()["code"]) == (409, "session_deja_rangee")
    assert too_late.json()["stored"]["portions"] == len(stored.json()["portion_ids"]) == 10
    containers = scene.admin.execute(
        "select recipe_id, count(*), sum(grams), sum(kcal) from public.portion where cook_session_id = %s"
        " group by recipe_id",
        (session,),
    ).fetchall()
    assert {row[0]: row[1:] for row in containers}[tonight] == (4, 1180, 2120)
    assert sum(row[1] for row in containers) == 10
    assert (scene.held(table.rice), scene.held(gruyere)) == (1000, 200)

    cost = await scene.read(sam, f"{SESSIONS}/{session}/cost")
    candidates = await scene.read(sam, f"{SESSIONS}/{session}/cost-candidates")

    assert cost.json() == {"cents_per_part": None, "approximate": False, "speakable": False}
    assert candidates.json() == {"items": [], "speakable": False}

    scene.admin.execute(
        "insert into public.recipe_draft (id, household_id, person_id, state, source_kind)"
        " values (gen_random_uuid(), %s, %s, 'ready', 'text')",
        (table.household, lea.person),
    )
    left = await scene.write(lea, "POST", "/api/v1/me/household-departure")

    assert left.status_code == 200, left.text
    drafts = one(
        table.fabrique, "select count(*) as drafts from public.recipe_draft where person_id = %s", lea.person
    )
    assert drafts == {"drafts": 0}
    after = await scene.read(sam, f"{SESSIONS}/{session}")
    assert (after.status_code, after.json()["state"]) == (200, "stored")
    remaining = one(
        table.fabrique,
        "select count(*) as containers from public.portion where cook_session_id = %s",
        session,
    )
    assert remaining == {"containers": 10}
