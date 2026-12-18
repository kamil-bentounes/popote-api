"""`GET /api/v1/recipes` et `GET /api/v1/recipes/{id}` de bout en bout. Données inventées.

Le catalogue partagé est grand et bouge sous les autres bancs : chaque cas isole ses recettes par un mot qui
n'appartient qu'à lui, ou par le filtre `mine` d'un foyer neuf.
"""

import json
import secrets
import string
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _catalogue import CatalogueLock
from _client import application_de_test, client_de, cookie
from _connexions import DSN_ADMIN
from _fabrique import Fabrique

from popote_api.infra.db import Base

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import recalcule_les_valeurs_des_recettes

pytestmark = pytest.mark.integration

WRITE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
OWNER = {"POPOTE_ADMIN_DSN": DSN_ADMIN}


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


@dataclass(frozen=True)
class Member:
    household: UUID
    person: UUID
    headers: dict[str, str]


def _member(fabrique: Fabrique) -> Member:
    household = fabrique.foyer()
    person = fabrique.personne(household).id
    return Member(household, person, cookie(fabrique.session(person)))


def _token() -> str:
    return "zq" + "".join(secrets.choice(string.ascii_lowercase) for _ in range(10))


# Le chemin d'une session du menu au rangement, par les transitions que la base permet.
SESSION_PATH = ("menu", "ready", "cooking", "to_store", "stored")


class Kitchen:
    """Des recettes, des aliments et un placard posés en direct, retirés à la fin."""

    def __init__(self, fabrique: Fabrique) -> None:
        self._admin = fabrique.admin
        self._recipes: list[UUID] = []
        self._foods: list[UUID] = []
        self._portions: list[UUID] = []
        self._sessions: list[UUID] = []
        self._catalogue = CatalogueLock(self._admin, shared=False)

    def recipe(
        self,
        title: str,
        *,
        household: UUID | None = None,
        minutes: int | None = None,
        servings: int | None = 4,
        origin: str = "manuelle",
        visibility: str = "privee",
        freezable: bool | None = None,
    ) -> UUID:
        recipe = uuid4()
        catalogue = household is None
        if catalogue:
            self._catalogue.hold()
        self._admin.execute(
            "insert into public.recipe (id, title, origin, owner_household_id, yield_servings,"
            " for_you_min, freezable, visibility, source_url, plannable)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, true)",
            (
                recipe,
                title,
                "importee" if catalogue else origin,
                household,
                servings,
                minutes,
                freezable,
                visibility,
                f"https://exemple.test/{recipe}" if catalogue else None,
            ),
        )
        self._recipes.append(recipe)
        return recipe

    def photograph(self, recipe: UUID) -> None:
        # `tg_recipe_photo` réserve la photo à la connexion du service ; la fixture contourne le déclencheur.
        with self._admin.transaction():
            self._admin.execute("set local session_replication_role = replica")
            self._admin.execute(
                "update public.recipe set image_url = 'https://exemple.test/plat.jpg' where id = %s",
                (recipe,),
            )

    def food(self, name: str, nutrients: dict[str, float] | None = None, subgroup: str | None = None) -> UUID:
        row = self._admin.execute(
            "insert into public.food (source, source_code, name, ciqual_subgroup, nutrients)"
            " values ('ciqual', %s, %s, %s, %s) returning id",
            (f"test-{secrets.token_hex(8)}", name, subgroup, json.dumps(nutrients or {})),
        ).fetchone()
        assert row is not None
        self._foods.append(row[0])  # type: ignore[arg-type]
        return row[0]  # type: ignore[return-value]

    def ingredient(
        self,
        recipe: UUID,
        ordinal: int,
        text: str,
        *,
        food: UUID | None = None,
        quantity: float | None = None,
        unit: str | None = None,
        grams: float | None = None,
        confidence: float | None = None,
    ) -> None:
        self._admin.execute(
            "insert into public.recipe_ingredient"
            " (recipe_id, ordinal, raw_text, food_id, qty, unit, grams_reference, confidence)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s)",
            (recipe, ordinal, text, food, quantity, unit, grams, confidence),
        )

    def step(
        self,
        recipe: UUID,
        ordinal: int,
        text: str,
        *,
        minutes: Decimal | int,
        load_type: str,
        appliance: str | None = None,
        temperature: int | None = None,
        gestures: int | None = None,
        verb: str | None = None,
        hands: int | None = None,
    ) -> None:
        self._admin.execute(
            "insert into public.recipe_step (recipe_id, ordinal, text, duration_min, duration_source,"
            " load_type, appliance_type, temperature_c, gesture_min, verb, hands_min)"
            " values (%s, %s, %s, %s, 'declaree', %s, %s, %s, %s, %s, %s)",
            (recipe, ordinal, text, minutes, load_type, appliance, temperature, gestures, verb, hands),
        )

    def dependency(self, recipe: UUID, before: int, after: int) -> None:
        self._admin.execute(
            "insert into public.recipe_step_dependency (before_id, after_id)"
            " select b.id, a.id from public.recipe_step b, public.recipe_step a"
            " where b.recipe_id = %(recipe)s and b.ordinal = %(before)s"
            " and a.recipe_id = %(recipe)s and a.ordinal = %(after)s",
            {"recipe": recipe, "before": before, "after": after},
        )

    def in_all(self, recipe: UUID) -> Decimal | None:
        row = self._admin.execute("select in_all_min from public.recipe where id = %s", (recipe,)).fetchone()
        assert row is not None
        return row[0]  # type: ignore[return-value]

    def nutrition(self, recipe: UUID, *, kcal: float, protein: float) -> None:
        self._admin.execute(
            "insert into public.recipe_nutrition (recipe_id, grams, kcal, protein_g, fiber_g, carb_g, fat_g,"
            " protein_g_margin, coverage) values (%s, 300, %s, %s, 0, 0, 0, 0, 1)",
            (recipe, kcal, protein),
        )

    def stock(self, household: UUID, food: UUID) -> None:
        self._admin.execute(
            "insert into public.stock_item (household_id, label, food_id, location)"
            " values (%s, 'test', %s, 'frigo')",
            (household, food),
        )

    def like(self, member: Member, recipe: UUID) -> None:
        self._prefer(member, recipe, "like")

    def never(self, member: Member, recipe: UUID) -> None:
        self._prefer(member, recipe, "never")

    def _prefer(self, member: Member, recipe: UUID, kind: str) -> None:
        self._admin.execute(
            "insert into public.recipe_preference (household_id, recipe_id, kind, set_by)"
            " values (%s, %s, %s, %s)",
            (member.household, recipe, kind, member.person),
        )

    def portion(self, household: UUID, recipe: UUID) -> None:
        row = self._admin.execute(
            "insert into public.portion (household_id, recipe_id, label, grams, kcal, protein_g, fiber_g,"
            " carb_g, fat_g, expires_at, source) values (%s, %s, 'test', 300, 400, 20, 1, 1, 1,"
            " now() + interval '3 days', 'manuel') returning id",
            (household, recipe),
        ).fetchone()
        assert row is not None
        self._portions.append(row[0])  # type: ignore[arg-type]

    def on_the_menu(self, household: UUID, recipe: UUID) -> None:
        session = uuid4()
        self._admin.execute(
            "insert into public.cook_session (id, household_id, target_servings, created_on)"
            " values (%s, %s, 4, current_date)",
            (session, household),
        )
        self._admin.execute(
            "insert into public.cook_session_recipe (session_id, recipe_id, title_copy, servings, position)"
            " values (%s, %s, 'test', 4, 0)",
            (session, recipe),
        )
        self._sessions.append(session)

    def added_at(self, recipe: UUID, moment: str) -> None:
        self._admin.execute("update public.recipe set created_at = %s where id = %s", (moment, recipe))

    def cooked(
        self, household: UUID, recipe: UUID, ended_at: str, *, state: str = "stored", dropped: bool = False
    ) -> None:
        """Une session de la recette, menée par ses transitions jusqu'à `state`, finie à `ended_at`."""
        session = uuid4()
        self._admin.execute(
            "insert into public.cook_session (id, household_id, target_servings, created_on)"
            " values (%s, %s, 4, current_date)",
            (session, household),
        )
        self._sessions.append(session)
        self._admin.execute(
            "insert into public.cook_session_recipe"
            " (session_id, recipe_id, title_copy, servings, position, dropped_at)"
            " values (%s, %s, 'test', 4, 0, case when %s then %s::timestamptz end)",
            (session, recipe, dropped, ended_at),
        )
        for step in SESSION_PATH[1 : SESSION_PATH.index(state) + 1]:
            self._admin.execute(
                "update public.cook_session set state = %(step)s,"
                " started_at = case when %(step)s <> 'ready'"
                " then %(ended_at)s::timestamptz - interval '2 hours' end,"
                " ended_at = case when %(step)s in ('to_store', 'stored') then %(ended_at)s::timestamptz end"
                " where id = %(session)s",
                {"step": step, "ended_at": ended_at, "session": session},
            )

    def exists(self, recipe: UUID) -> bool:
        return (
            self._admin.execute("select 1 from public.recipe where id = %s", (recipe,)).fetchone() is not None
        )

    def clean(self) -> None:
        self._admin.execute("delete from public.portion where id = any(%s)", (self._portions,))
        self._admin.execute("delete from public.cook_session where id = any(%s)", (self._sessions,))
        self._admin.execute("delete from public.recipe where id = any(%s)", (self._recipes,))
        self._admin.execute("delete from public.food where id = any(%s)", (self._foods,))
        self._catalogue.release()


@pytest.fixture
def kitchen(fabrique: Fabrique) -> Iterator[Kitchen]:
    built = Kitchen(fabrique)
    yield built
    built.clean()


async def _list(application: httpx.AsyncClient, member: Member, **params: Any) -> httpx.Response:
    return await application.get("/api/v1/recipes", params=params, headers=member.headers)


async def _page(application: httpx.AsyncClient, member: Member, **params: Any) -> dict[str, Any]:
    response = await _list(application, member, **params)
    assert response.status_code == 200, response.text
    return response.json()  # type: ignore[no-any-return]


def _ids(page: dict[str, Any]) -> list[str]:
    return [item["id"] for item in page["items"]]


async def test_search_ignores_accents_and_ranks_by_the_words_found_in_the_title(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    token = _token()
    in_title = kitchen.recipe(f"Crème {token}")
    in_ingredient = kitchen.recipe(f"Tarte {token}")
    kitchen.ingredient(in_ingredient, 0, "20 cl de crème fraîche")
    kitchen.recipe(f"Soupe {token}")

    page = await _page(application, _member(fabrique), q=f"  CREME\t{token} ")

    assert _ids(page) == [str(in_title), str(in_ingredient)]
    assert page["next_cursor"] is None


async def test_a_word_searched_in_the_plural_finds_it_written_in_the_singular(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    """« oeufs » trouve « 1 oeuf, battu » comme « marron » trouve « marrons » (verif-monde-recettes, 16/12) ;
    le singulier se cherche en fin de mot : « pois » ne trouve pas « poivre »."""
    member, token = _member(fabrique), _token()
    shortbread = kitchen.recipe(f"Sablé {token}")
    kitchen.ingredient(shortbread, 0, "1 oeuf, battu")
    stew = kitchen.recipe(f"Potée {token}")
    kitchen.ingredient(stew, 0, "1 chou")
    peppered = kitchen.recipe(f"Soupe {token}")
    kitchen.ingredient(peppered, 0, "1 pincée de poivre")

    eggs = await _page(application, member, q=f"Œufs {token}")
    cabbage = await _page(application, member, q=f"choux {token}")
    peas = await _page(application, member, q=f"pois {token}")
    in_title = await _page(application, member, q=f"sables {token}")

    assert _ids(eggs) == [str(shortbread)]
    assert _ids(cabbage) == [str(stew)]
    assert _ids(peas) == []
    assert _ids(in_title) == [str(shortbread)]


async def test_a_shared_recipe_without_servings_leaves_the_list_but_its_sheet_still_opens(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    token = _token()
    written = kitchen.recipe(f"Wings {token}")
    unwritten = kitchen.recipe(f"Wings {token} au four", servings=None)
    own = kitchen.recipe(f"Wings {token} maison", household=member.household, servings=None)

    page = await _page(application, member, q=token)
    sheet = await _sheet(application, member, unwritten)

    assert _ids(page) == [str(written), str(own)]
    assert sheet.status_code == 200, sheet.text


async def test_two_filters_combine(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    quick = kitchen.recipe("Omelette", household=member.household, minutes=15)
    quicker = kitchen.recipe("Salade", household=member.household, minutes=10, freezable=True)
    kitchen.recipe("Pot-au-feu", household=member.household, minutes=45)
    kitchen.recipe(f"Radis {_token()}", minutes=5)

    both = await _page(application, member, filters=["mine", "quick"])
    three = await _page(application, member, filters=["mine", "quick", "freezable"])

    assert _ids(both) == [str(quicker), str(quick)]
    assert both["items"][0] == {
        "id": str(quicker),
        "title": "Salade",
        "image_id": None,
        "active_min": 10,
        "kcal": None,
        "protein_g": None,
        "freezable": True,
        "missing_count": None,
        "provenance": "added",
    }
    assert _ids(three) == [str(quicker)]


async def test_with_my_fridge_counts_what_is_missing(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    leek, cream, egg, flour = (kitchen.food(name) for name in ("Poireau", "Crème", "Oeuf", "Farine"))
    kitchen.stock(member.household, leek)
    two_missing = kitchen.recipe("a tarte", household=member.household)
    all_there = kitchen.recipe("b poêlée", household=member.household)
    three_missing = kitchen.recipe("c quiche", household=member.household)
    for ordinal, food in enumerate((leek, cream, egg)):
        kitchen.ingredient(two_missing, ordinal, "un ingrédient", food=food)
    kitchen.ingredient(all_there, 0, "un poireau", food=leek)
    for ordinal, food in enumerate((leek, cream, egg, flour)):
        kitchen.ingredient(three_missing, ordinal, "un ingrédient", food=food)

    page = await _page(application, member, filters=["mine", "with_fridge"])

    assert [(item["id"], item["missing_count"]) for item in page["items"]] == [
        (str(two_missing), 2),
        (str(all_there), 0),
    ]


async def test_with_my_fridge_tap_water_is_never_missing(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    # Comme la liste de courses : l'eau du robinet ne s'achète pas, elle ne manque donc jamais.
    member = _member(fabrique)
    row = fabrique.admin.execute(
        "select id from public.food where source = 'ciqual' and source_code = '18066'"
    ).fetchone()
    assert row is not None, "l'eau du robinet du référentiel (npm run seed)"
    tap_water = row[0]
    leek, cream, egg = (kitchen.food(name) for name in ("Poireau", "Crème", "Oeuf"))
    kitchen.stock(member.household, leek)
    soup = kitchen.recipe("soupe", household=member.household)
    for ordinal, food in enumerate((leek, cream, egg, tap_water)):
        kitchen.ingredient(soup, ordinal, "un ingrédient", food=food)

    page = await _page(application, member, filters=["mine", "with_fridge"])

    assert [(item["id"], item["missing_count"]) for item in page["items"]] == [(str(soup), 2)]


async def test_eleven_pages_follow_one_total_order_while_a_recipe_arrives(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    titles, times = ("ail", "bette", "chou"), (None, 5, 5, 12)
    written = {
        kitchen.recipe(titles[index % 3], household=member.household, minutes=times[index % 4]): (
            titles[index % 3],
            times[index % 4],
        )
        for index in range(101)
    }
    liked = next(iter(written))
    kitchen.like(member, liked)

    def key(recipe: UUID) -> tuple[bool, bool, int, str, UUID]:
        title, minutes = written[recipe]
        return (recipe != liked, minutes is None, minutes or 0, title, recipe)

    pages = [await _page(application, member, filters="mine")]
    before = kitchen.recipe("aaa", household=member.household, minutes=1)
    after = kitchen.recipe("zut", household=member.household)
    while (cursor := pages[-1]["next_cursor"]) is not None:
        pages.append(await _page(application, member, filters="mine", cursor=cursor))

    read = [recipe for page in pages for recipe in _ids(page)]
    assert len(pages) == 11
    assert read == [str(recipe) for recipe in sorted(written, key=key)] + [str(after)]
    assert str(before) not in read


async def test_a_page_holds_at_most_ten_recipes(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    for index in range(4):
        kitchen.recipe(f"recette {index}", household=member.household)

    three = await _page(application, member, filters="mine", limit=3)

    assert len(three["items"]) == 3
    for limit in (0, 11):
        refused = await _list(application, member, limit=limit)
        assert refused.status_code == 422, refused.text


@pytest.mark.parametrize(
    "params",
    [
        {"filters": "cheap"},
        {"q": "x" * 101},
        {"q": "tarte\x00"},
        {"q": "tarte\x1b"},
    ],
    ids=["unknown-filter", "long-query", "nul", "escape"],
)
async def test_a_parameter_outside_the_closed_list_is_refused(
    application: httpx.AsyncClient, fabrique: Fabrique, params: dict[str, str]
) -> None:
    refused = await _list(application, _member(fabrique), **params)

    assert refused.status_code == 422, refused.text


async def test_a_forged_cursor_or_one_from_the_other_mode_is_refused(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    for index in range(2):
        kitchen.recipe(f"recette {index}", household=member.household)
    listed = await _page(application, member, filters="mine", limit=1)

    for params in ({"cursor": "pas-un-curseur"}, {"q": "recette", "cursor": listed["next_cursor"]}):
        refused = await _list(application, member, filters="mine", **params)
        assert refused.status_code == 400, refused.text
        assert refused.json()["code"] == "curseur_invalide"


async def test_a_title_comes_back_as_written_and_a_photo_gives_an_image(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    token = _token()
    member = _member(fabrique)
    written = f"<b>{token}</b> & <script>alert(1)</script>"
    plain = kitchen.recipe(written, household=member.household)
    pictured = kitchen.recipe(f"{token} au four", household=member.household, origin="generee")
    kitchen.photograph(pictured)
    catalogue = kitchen.recipe(f"{token} du catalogue")

    page = await _page(application, member, q=token)

    items = {item["id"]: item for item in page["items"]}
    assert (items[str(plain)]["title"], items[str(plain)]["image_id"]) == (written, None)
    assert items[str(pictured)]["image_id"] == str(pictured)
    assert {recipe: items[str(recipe)]["provenance"] for recipe in (plain, pictured, catalogue)} == {
        plain: "added",
        pictured: "invented",
        catalogue: "catalogue",
    }


async def test_no_result_is_an_empty_page(application: httpx.AsyncClient, fabrique: Fabrique) -> None:
    page = await _page(application, _member(fabrique), q=_token())

    assert page == {"items": [], "next_cursor": None}


async def test_the_list_answers_304_to_its_own_etag(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    recipe = kitchen.recipe("Gratin", household=member.household)
    kitchen.nutrition(recipe, kcal=512.5, protein=31.25)
    first = await _list(application, member, filters="mine")

    again = await application.get(
        "/api/v1/recipes",
        params={"filters": "mine"},
        headers=member.headers | {"If-None-Match": first.headers["ETag"]},
    )

    assert (first.json()["items"][0]["kcal"], first.json()["items"][0]["protein_g"]) == (513, 31.3)
    assert again.status_code == 304


async def _recent(application: httpx.AsyncClient, member: Member) -> list[str]:
    response = await application.get("/api/v1/recipes/recent", headers=member.headers)
    assert response.status_code == 200, response.text
    return _ids(response.json())


async def test_my_recipes_are_the_last_added_or_cooked_the_latest_first(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    added_first = kitchen.recipe("Ajoutée d'abord", household=member.household)
    kitchen.added_at(added_first, "2026-11-01T10:00:00+01:00")
    added_then = kitchen.recipe("Ajoutée ensuite", household=member.household)
    kitchen.added_at(added_then, "2026-11-03T10:00:00+01:00")
    cooked_from_catalogue = kitchen.recipe(_token())
    kitchen.cooked(member.household, cooked_from_catalogue, "2026-11-05T12:00:00+01:00")
    kitchen.cooked(member.household, added_first, "2026-11-07T12:00:00+01:00")
    kitchen.recipe(_token())

    assert await _recent(application, member) == [
        str(added_first),
        str(cooked_from_catalogue),
        str(added_then),
    ]


async def test_only_the_four_latest_come_back(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    recipes = [kitchen.recipe(f"Recette {day}", household=member.household) for day in range(1, 6)]
    for day, recipe in enumerate(recipes, start=1):
        kitchen.added_at(recipe, f"2026-11-0{day}T10:00:00+01:00")

    assert await _recent(application, member) == [str(recipe) for recipe in reversed(recipes[1:])]


async def test_a_recipe_not_cooked_never_again_or_from_another_household_is_not_among_mine(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member, neighbour = _member(fabrique), _member(fabrique)
    dropped = kitchen.recipe(_token())
    kitchen.cooked(member.household, dropped, "2026-11-05T12:00:00+01:00", dropped=True)
    # Après la session rangée : un foyer n'a qu'une session en cours à la fois.
    still_cooking = kitchen.recipe(_token())
    kitchen.cooked(member.household, still_cooking, "2026-11-05T12:00:00+01:00", state="cooking")
    never_again = kitchen.recipe("Plus jamais", household=member.household)
    kitchen.never(member, never_again)
    cooked_next_door = kitchen.recipe(_token())
    kitchen.cooked(neighbour.household, cooked_next_door, "2026-11-05T12:00:00+01:00")
    kitchen.recipe("Chez le voisin", household=neighbour.household)

    assert await _recent(application, member) == []


async def test_a_catalogue_recipe_the_household_replaced_gives_way_to_its_copy(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    catalogue = kitchen.recipe(_token())
    kitchen.cooked(member.household, catalogue, "2026-11-05T12:00:00+01:00")
    copy = kitchen.recipe("Ma version", household=member.household)
    kitchen.added_at(copy, "2026-11-01T10:00:00+01:00")
    fabrique.admin.execute(
        "insert into public.household_recipe_override (household_id, catalogue_recipe_id, recipe_id)"
        " values (%s, %s, %s)",
        (member.household, catalogue, copy),
    )

    assert await _recent(application, member) == [str(copy)]


async def test_a_recent_recipe_says_what_its_tile_in_the_list_says(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    recipe = kitchen.recipe("Gratin", household=member.household, minutes=25, freezable=True)
    kitchen.photograph(recipe)
    kitchen.nutrition(recipe, kcal=512.4, protein=21.26)

    response = await application.get("/api/v1/recipes/recent", headers=member.headers)
    listed = await _page(application, member, filters="mine")

    assert response.json()["items"] == listed["items"]
    again = await application.get(
        "/api/v1/recipes/recent", headers=member.headers | {"If-None-Match": response.headers["ETag"]}
    )
    assert again.status_code == 304


EGG_NUTRIENTS = {"energie_kcal": 140, "proteines_g": 12.5, "glucides_g": 0.5, "lipides_g": 10}
FLOUR_NUTRIENTS = {"energie_kcal": 350, "proteines_g": 10, "glucides_g": 72, "lipides_g": 1, "fibres_g": 4}


def _quiche(kitchen: Kitchen, household: UUID | None, title: str = "Quiche") -> UUID:
    flour = kitchen.food("Farine", FLOUR_NUTRIENTS)
    egg = kitchen.food("Oeuf", EGG_NUTRIENTS)
    salt = kitchen.food("Sel", subgroup="sels")
    recipe = kitchen.recipe(title, household=household, servings=4)
    kitchen.ingredient(recipe, 0, "200 g de farine", food=flour, quantity=200, unit="g", grams=200)
    kitchen.ingredient(recipe, 1, "3 oeufs", food=egg, quantity=3, grams=165)
    kitchen.ingredient(recipe, 2, "du sel", food=salt)
    kitchen.step(recipe, 0, "Mélanger la farine et les oeufs.", minutes=10, load_type="actif")
    kitchen.step(recipe, 1, "Cuire.", minutes=30, load_type="passif", appliance="four", temperature=180)
    return recipe


async def _sheet(
    application: httpx.AsyncClient, member: Member, recipe: UUID, **params: Any
) -> httpx.Response:
    return await application.get(f"/api/v1/recipes/{recipe}", params=params, headers=member.headers)


async def test_once_recomputed_the_tile_and_protein_say_what_the_sheet_says(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    word = _token()
    # Des valeurs écrites par l'ancienne appli, qui comptait une recette couverte aux trois quarts.
    weighed = _quiche(kitchen, None, title=f"Quiche {word}")
    kitchen.nutrition(weighed, kcal=512.5, protein=12.5)
    doubtful = kitchen.recipe(f"Caviar {word}")
    eggplant = kitchen.food("Aubergine", {"energie_kcal": 25, "proteines_g": 1})
    kitchen.ingredient(doubtful, 0, "2 aubergines", food=eggplant, quantity=2, grams=500, confidence=0.5)
    kitchen.nutrition(doubtful, kcal=60, protein=40)
    recipes = ["--recette", str(weighed), "--recette", str(doubtful)]
    said: list[str] = []

    assert recalcule_les_valeurs_des_recettes.main(recipes, OWNER, said.append) == 0
    assert _ids(await _page(application, member, q=word, filters="protein")) == [str(doubtful)]
    assert recalcule_les_valeurs_des_recettes.main([*recipes, "--applique"], OWNER, said.append) == 0
    assert recalcule_les_valeurs_des_recettes.main([*recipes, "--applique"], OWNER, said.append) == 1

    tiles = {
        item["id"]: (item["kcal"], item["protein_g"])
        for item in (await _page(application, member, q=word))["items"]
    }
    sheets = {}
    for recipe in (weighed, doubtful):
        values = (await _sheet(application, member, recipe)).json()["values"]
        sheets[str(recipe)] = (
            (None, None) if values is None else (values["kcal"]["value"], values["protein_g"]["value"])
        )
    assert tiles == sheets == {str(weighed): (233, 10.2), str(doubtful): (None, None)}
    assert _ids(await _page(application, member, q=word, filters="protein")) == []
    assert (
        "2 recettes lues : 1 valeur à écrire, 1 à effacer (la fiche les dit inconnues), 0 déjà juste." in said
    )


async def test_six_servings_of_a_recipe_for_four_multiply_quantities_by_one_and_a_half(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    recipe = _quiche(kitchen, member.household)

    response = await _sheet(application, member, recipe, servings=6)

    assert response.status_code == 200, response.text
    sheet = response.json()
    assert (sheet["servings"], sheet["recipe_servings"]) == (6, 4)
    assert [(line["quantity"], line["unit"], line["state"]) for line in sheet["ingredients"]] == [
        (300, "g", "recognized"),
        (4.5, None, "recognized"),
        (None, None, "seasoning"),
    ]
    assert sheet["ingredients"][0]["text"] == "200 g de farine"
    assert sheet["ingredients"][0]["food"]["name"] == "Farine"
    assert [
        (step["nature"], step["minutes"], step["time_origin"], step["appliance_type"], step["temperature_c"])
        for step in sheet["steps"]
    ] == [("hands", 15, "written", None, None), ("alone", 30, "written", "four", 180)]
    assert sheet["times"] == {"for_you": 15, "in_all": 45}
    assert sheet["values_unknown"] is None
    # Par part de la recette, quelles que soient les parts choisies : (700 + 231) / 4, l'oeuf à 10 % près.
    assert sheet["values"]["kcal"] == {"value": 233, "low": 227, "high": 239}


async def test_the_tile_and_the_sheet_give_the_same_time_for_you(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    word = _token()
    # Les gestes mesurés d'une étape (`gesture_min`, 0092) ne comptent pas : « pour toi », ce sont les étapes
    # « tes gestes » et « à surveiller », chacune arrondie à la minute (spec Cuisiner § 4.3).
    timed = kitchen.recipe(f"Mijoté {word}", household=member.household)
    kitchen.step(timed, 0, "Émincer.", minutes=Decimal("4.5"), load_type="actif", gestures=6)
    kitchen.step(timed, 1, "Saisir en remuant.", minutes=6, load_type="bloquant", appliance="plaques")
    kitchen.step(timed, 2, "Laisser mijoter.", minutes=30, load_type="passif", gestures=3)
    alone = kitchen.recipe(f"Caviar {word}", household=member.household)
    kitchen.step(alone, 0, "Rôtir.", minutes=60, load_type="passif", appliance="four", gestures=2)

    page = await _page(application, member, q=word)
    tiles = {item["id"]: item["active_min"] for item in page["items"]}
    sheets = {}
    for recipe in (timed, alone):
        response = await _sheet(application, member, recipe)
        assert response.status_code == 200, response.text
        sheets[str(recipe)] = response.json()["times"]["for_you"]

    assert tiles == sheets == {str(timed): 11, str(alone): None}


async def test_the_gestures_before_a_wait_count_for_you_on_the_tile_the_sheet_and_in_all(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    """Couper et verser avant d'enfourner : 6 minutes à tes mains, puis 40 sans toi (verif-monde-recettes)."""
    member = _member(fabrique)
    word = _token()
    recipe = kitchen.recipe(f"Gratin {word}", household=member.household)
    kitchen.step(recipe, 0, "Mélanger.", minutes=5, load_type="actif")
    kitchen.step(
        recipe,
        1,
        "Coupez, versez la crème et enfournez 40 min.",
        minutes=40,
        load_type="passif",
        appliance="four",
        verb="enfourner",
        hands=6,
    )

    page = await _page(application, member, q=word)
    sheet = await _sheet(application, member, recipe)
    doubled = await _sheet(application, member, recipe, servings=8)

    assert sheet.status_code == 200, sheet.text
    assert [item["active_min"] for item in page["items"]] == [11]
    assert sheet.json()["times"] == {"for_you": 11, "in_all": 51}
    assert kitchen.in_all(recipe) == 51
    steps = [(step["minutes"], step["hands_minutes"]) for step in sheet.json()["steps"]]
    assert steps == [(5, None), (40, 6)]
    assert doubled.json()["steps"][1]["hands_minutes"] == 12


async def test_the_base_keeps_the_time_in_all_the_sheet_gives(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    # Râper attend l'émincé, pas le mijoté : on râpe pendant que ça mijote (47 min l'une après l'autre).
    recipe = kitchen.recipe("Mijoté", household=member.household)
    kitchen.step(recipe, 0, "Émincer.", minutes=Decimal("9.5"), load_type="actif")
    kitchen.step(recipe, 1, "Laisser mijoter.", minutes=30, load_type="passif")
    kitchen.step(recipe, 2, "Râper le fromage.", minutes=5, load_type="actif")
    kitchen.step(recipe, 3, "Servir.", minutes=2, load_type="actif")
    kitchen.dependency(recipe, 0, 2)
    kitchen.dependency(recipe, 1, 3)
    kitchen.dependency(recipe, 2, 3)

    sheet = await _sheet(application, member, recipe)

    assert sheet.status_code == 200, sheet.text
    assert sheet.json()["times"]["in_all"] == kitchen.in_all(recipe) == 42


async def test_the_base_and_the_sheet_do_a_step_written_meanwhile_during_the_one_before(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    # On râpe pendant que ça mijote (42 min l'une après l'autre).
    simmered = kitchen.recipe("Mijoté", household=member.household)
    kitchen.step(simmered, 0, "Émincer.", minutes=5, load_type="actif")
    kitchen.step(simmered, 1, "Laisser mijoter.", minutes=30, load_type="passif")
    kitchen.step(simmered, 2, "Pendant ce temps, râper le fromage.", minutes=4, load_type="actif")
    kitchen.step(simmered, 3, "Servir.", minutes=3, load_type="actif")
    # On coupe la salade pendant que le gratin cuit (28 min) ; les arcs écrits sont ceux d'une recette gardée,
    # la chaîne par défaut.
    baked = kitchen.recipe("Gratin", household=member.household)
    kitchen.step(
        baked, 0, "Enfourner le gratin le temps de réaliser la salade.", minutes=20, load_type="passif"
    )
    kitchen.step(baked, 1, "Couper la salade.", minutes=6, load_type="actif")
    kitchen.step(baked, 2, "Servir.", minutes=2, load_type="actif")
    kitchen.dependency(baked, 0, 1)
    kitchen.dependency(baked, 1, 2)

    simmered_sheet = await _sheet(application, member, simmered)
    baked_sheet = await _sheet(application, member, baked)

    assert simmered_sheet.status_code == 200, simmered_sheet.text
    assert simmered_sheet.json()["times"]["in_all"] == kitchen.in_all(simmered) == 38
    assert baked_sheet.status_code == 200, baked_sheet.text
    assert baked_sheet.json()["times"]["in_all"] == kitchen.in_all(baked) == 22


async def test_the_base_and_the_sheet_prepare_while_the_oven_preheats(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    # Quiche lorraine : 12 min de préchauffage pendant 17 min de gestes, puis 48 min au four (77 l'une après
    # l'autre).
    recipe = kitchen.recipe("Quiche", household=member.household)
    kitchen.step(
        recipe,
        0,
        "Préchauffer le four.",
        minutes=12,
        load_type="passif",
        appliance="four",
        verb="préchauffer",
    )
    kitchen.step(recipe, 1, "Étaler la pâte.", minutes=10, load_type="actif", verb="étaler")
    kitchen.step(recipe, 2, "Battre les œufs et la crème.", minutes=7, load_type="actif", verb="battre")
    kitchen.step(
        recipe, 3, "Enfourner 48 min.", minutes=48, load_type="passif", appliance="four", verb="enfourner"
    )

    sheet = await _sheet(application, member, recipe)

    assert sheet.status_code == 200, sheet.text
    assert sheet.json()["times"]["in_all"] == kitchen.in_all(recipe) == 65


async def test_the_sheet_names_every_appliance_of_the_catalogue(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    """Le catalogue repris de l'ancienne appli a aussi des blenders, des autocuiseurs… : la fiche les nomme
    (verif-monde-cuisine, 17/12)."""
    member = _member(fabrique)
    recipe = kitchen.recipe(f"Velouté {_token()}", servings=4)
    kitchen.step(recipe, 0, "Cuire les légumes.", minutes=20, load_type="passif", appliance="plaques")
    kitchen.step(recipe, 1, "Mixer au blender.", minutes=2, load_type="actif", appliance="blender")

    response = await _sheet(application, member, recipe)

    assert response.status_code == 200, response.text
    assert [(step["text"], step["appliance_type"]) for step in response.json()["steps"]] == [
        ("Cuire les légumes.", "plaques"),
        ("Mixer au blender.", "blender"),
    ]


async def test_the_sheet_scales_the_duration_its_household_learned_or_said(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    """Mélanger appris en 8 min pour quatre (sur trois mesures), la cuisson dite à 25 : pour six, 12
    et 25 ; un autre foyer lit la recette écrite."""
    member, stranger = _member(fabrique), _member(fabrique)
    recipe = kitchen.recipe(f"Quiche {_token()}", servings=4)
    kitchen.step(recipe, 0, "Mélanger la farine et les oeufs.", minutes=10, load_type="actif")
    kitchen.step(recipe, 1, "Cuire.", minutes=30, load_type="passif", appliance="four", temperature=180)
    fabrique.admin.execute(
        "insert into public.household_step_duration"
        " (household_id, recipe_step_id, minutes, origin, learned_from, updated_at)"
        " select %s, s.id, case s.ordinal when 0 then 8 else 25 end,"
        "        case s.ordinal when 0 then 'learned' else 'said' end,"
        "        case s.ordinal when 0 then 3 end, now()"
        "   from public.recipe_step s where s.recipe_id = %s",
        (member.household, recipe),
    )

    own = (await _sheet(application, member, recipe, servings=6)).json()
    other = (await _sheet(application, stranger, recipe, servings=6)).json()

    def read(sheet: dict[str, Any]) -> list[tuple[int, str, int | None]]:
        return [(step["minutes"], step["time_origin"], step["learned_from"]) for step in sheet["steps"]]

    assert read(own) == [(12, "learned", 3), (25, "said", None)]
    assert own["times"] == {"for_you": 12, "in_all": 37}
    assert read(other) == [(15, "written", None), (30, "written", None)]
    assert other["times"] == {"for_you": 15, "in_all": 45}


async def test_without_servings_the_sheet_is_written_for_the_recipe_servings(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    recipe = _quiche(kitchen, member.household)

    sheet = (await _sheet(application, member, recipe)).json()

    assert sheet["servings"] == 4
    assert [line["quantity"] for line in sheet["ingredients"]] == [200, 3, None]
    assert sheet["times"] == {"for_you": 10, "in_all": 40}
    assert sheet["preference"] == {"kind": None, "version": 0}
    assert sheet["provenance"] == "added"


async def test_servings_go_from_one_to_twenty(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    recipe = kitchen.recipe("Soupe", household=member.household)

    for servings in (0, 21):
        refused = await _sheet(application, member, recipe, servings=servings)
        assert refused.status_code == 422, refused.text
    assert (await _sheet(application, member, recipe, servings=20)).status_code == 200


async def test_a_recipe_with_nothing_to_weigh_shows_no_values_rather_than_zero(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    recipe = kitchen.recipe("Soupe", household=member.household)

    sheet = (await _sheet(application, member, recipe)).json()

    assert (sheet["ingredients"], sheet["values"], sheet["values_unknown"]) == ([], None, None)


async def test_a_recipe_without_written_servings_reads_as_written_only(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    recipe = kitchen.recipe("Soupe", household=member.household, servings=None)
    kitchen.ingredient(recipe, 0, "1 litre d'eau", quantity=1, unit="l")

    sheet = (await _sheet(application, member, recipe)).json()
    refused = await _sheet(application, member, recipe, servings=2)

    assert (sheet["servings"], sheet["recipe_servings"]) == (None, None)
    assert sheet["ingredients"][0]["quantity"] == 1
    assert (sheet["values"], sheet["values_unknown"]) == (None, {"reason": "no_servings", "count": 0})
    assert refused.status_code == 422, refused.text
    assert refused.json()["code"] == "recette_sans_parts"


async def test_unknown_values_name_the_most_frequent_reason(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    egg = kitchen.food("Oeuf", EGG_NUTRIENTS)
    recipe = kitchen.recipe("Omelette", household=member.household)
    kitchen.ingredient(recipe, 0, "des oeufs", food=egg, quantity=3)
    kitchen.ingredient(recipe, 1, "un truc", quantity=1)
    kitchen.ingredient(recipe, 2, "un machin", quantity=2)

    sheet = (await _sheet(application, member, recipe)).json()

    assert (sheet["values"], sheet["values_unknown"]) == (None, {"reason": "not_recognized", "count": 2})
    assert [line["food"] for line in sheet["ingredients"][1:]] == [None, None]


async def test_a_food_recognized_without_certainty_is_not_named_the_line_is(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    chickpea = kitchen.food("Pois chiche, sec", subgroup="légumineuses")
    recipe = kitchen.recipe("Houmous", household=member.household)
    kitchen.ingredient(
        recipe,
        0,
        "100 g Pois chiches (cuits)",
        food=chickpea,
        quantity=100,
        unit="g",
        grams=100,
        confidence=0.5,
    )

    sheet = (await _sheet(application, member, recipe)).json()

    assert [(line["text"], line["state"], line["food"]) for line in sheet["ingredients"]] == [
        ("100 g Pois chiches (cuits)", "to_confirm", None)
    ]


async def test_a_line_says_the_name_it_writes_without_its_quantity_nor_its_measure(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    """Vérification finale (verif-banc, tour 4, T4-7) : une ligne sans aliment, « 1 cuil. à café Piment
    doux », ne se reconnaissait pas dans l'étape qui dit « le piment doux » : la cuisine la nomme ainsi."""
    member = _member(fabrique)
    recipe = kitchen.recipe("Ramen", household=member.household)
    kitchen.ingredient(recipe, 0, "1 cuil. à café Piment doux", quantity=1, unit="c. à café")
    kitchen.ingredient(
        recipe, 1, "2 Cuil. à soupe Velouté de tomates, aux herbes", quantity=2, unit="c. à soupe"
    )
    kitchen.ingredient(recipe, 2, "Sel")

    sheet = (await _sheet(application, member, recipe)).json()

    assert [line["name"] for line in sheet["ingredients"]] == ["Piment doux", "Velouté de tomates", "Sel"]


async def test_a_recognized_food_says_its_name_in_the_table_and_its_everyday_name(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    """La fiche montre l'aliment tel que Popote l'a reconnu ; la cuisine le dit comme la liste de courses."""
    member = _member(fabrique)
    butter = kitchen.food("Beurre à 82% MG, doux")
    recipe = kitchen.recipe("Hachis parmentier", household=member.household)
    kitchen.ingredient(recipe, 0, "50 g de beurre", food=butter, quantity=50, unit="g", grams=50)

    sheet = (await _sheet(application, member, recipe)).json()

    assert sheet["ingredients"][0]["food"] == {
        "id": str(butter),
        "name": "Beurre à 82% MG, doux",
        "everyday_name": "Beurre",
    }


async def test_the_sheet_carries_the_preference_and_answers_304_to_its_etag(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    recipe = kitchen.recipe(f"Velouté {_token()}")
    kitchen.like(member, recipe)
    first = await _sheet(application, member, recipe)

    again = await application.get(
        f"/api/v1/recipes/{recipe}", headers=member.headers | {"If-None-Match": first.headers["ETag"]}
    )

    assert first.json()["preference"] == {"kind": "like", "version": 1}
    assert first.json()["provenance"] == "catalogue"
    assert again.status_code == 304


async def test_a_recipe_of_another_household_is_not_found_even_public(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    elsewhere = kitchen.recipe("Tarte", household=fabrique.foyer(), visibility="publique")

    for recipe in (elsewhere, uuid4()):
        response = await _sheet(application, member, recipe)
        assert response.status_code == 404, response.text
        assert response.json()["code"] == "recette_introuvable"


async def _prefer(
    application: httpx.AsyncClient, member: Member, recipe: UUID, kind: str | None, if_match: str | None
) -> httpx.Response:
    headers = member.headers | WRITE | {"Idempotency-Key": f'"{uuid4()}"'}
    if if_match is not None:
        headers |= {"If-Match": if_match}
    return await application.put(f"/api/v1/recipes/{recipe}/preference", json={"kind": kind}, headers=headers)


async def test_a_preference_resent_under_its_key_replays_its_answer_and_changes_nothing(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    recipe = kitchen.recipe(f"Gratin {_token()}")
    headers = member.headers | WRITE | {"Idempotency-Key": f'"{uuid4()}"', "If-Match": '"v0"'}
    url = f"/api/v1/recipes/{recipe}/preference"

    first = await application.put(url, json={"kind": "like"}, headers=headers)
    await _prefer(application, member, recipe, "never", first.headers["ETag"])
    replayed = await application.put(url, json={"kind": "like"}, headers=headers)

    assert (replayed.status_code, replayed.json(), replayed.headers["ETag"]) == (
        200,
        {"kind": "like", "version": 1},
        '"v1"',
    )
    assert (await _sheet(application, member, recipe)).json()["preference"] == {"kind": "never", "version": 2}


async def test_never_replaces_like_and_is_undone_from_the_sheet(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    recipe = kitchen.recipe(f"Gratin {_token()}")

    liked = await _prefer(application, member, recipe, "like", '"v0"')
    never = await _prefer(application, member, recipe, "never", liked.headers["ETag"])
    shown = (await _sheet(application, member, recipe)).json()["preference"]
    undone = await _prefer(application, member, recipe, None, '"v2"')

    assert (liked.status_code, liked.json(), liked.headers["ETag"]) == (
        200,
        {"kind": "like", "version": 1},
        '"v1"',
    )
    assert (never.status_code, never.json(), never.headers["ETag"]) == (
        200,
        {"kind": "never", "version": 2},
        '"v2"',
    )
    assert shown == {"kind": "never", "version": 2}
    assert (undone.status_code, undone.json(), undone.headers["ETag"]) == (
        200,
        {"kind": None, "version": 0},
        '"v0"',
    )


async def test_a_catalogue_recipe_put_aside_is_found_again_under_mine_only(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    """« Plus jamais » promet qu'elle reste sous « Mes recettes », pour y revenir (spec Cuisiner § 7.2)."""
    member, token = _member(fabrique), _token()
    recipe = kitchen.recipe(f"Gratin {token}")
    tart = kitchen.recipe(f"Tarte {token}")
    await _prefer(application, member, recipe, "never", '"v0"')

    listed = await _page(application, member, q=token)
    mine = await _page(application, member, filters=["mine"])
    searched = await _page(application, member, q=token, filters=["mine"])

    assert _ids(listed) == [str(tart)]
    assert _ids(mine) == [str(recipe)]
    assert _ids(searched) == [str(recipe)]


async def test_a_stale_preference_is_refused_with_the_current_one_but_a_replay_succeeds(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    recipe = kitchen.recipe(f"Gratin {_token()}")
    await _prefer(application, member, recipe, "like", '"v0"')

    stale = await _prefer(application, member, recipe, "never", '"v0"')
    replay = await _prefer(application, member, recipe, "like", '"v0"')

    assert stale.status_code == 412, stale.text
    assert stale.json()["code"] == "precondition_echouee"
    assert stale.json()["current"] == {"kind": "like", "version": 1}
    assert stale.headers["ETag"] == '"v1"'
    assert (replay.status_code, replay.json()) == (200, {"kind": "like", "version": 1})


async def test_a_preference_needs_a_version_and_a_known_kind(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    recipe = kitchen.recipe(f"Gratin {_token()}")
    path = f"/api/v1/recipes/{recipe}/preference"

    missing = await _prefer(application, member, recipe, "like", None)
    not_a_version = [
        await _prefer(application, member, recipe, "like", value) for value in ("*", 'W/"v0"', '"0"', "v0")
    ]
    invalid = [
        await application.put(
            path,
            json=body,
            headers=member.headers | WRITE | {"If-Match": '"v0"', "Idempotency-Key": f'"{uuid4()}"'},
        )
        for body in ({"kind": "love"}, {}, {"kind": "like", "version": 0})
    ]

    assert (missing.status_code, missing.json()["code"]) == (428, "precondition_requise")
    assert [response.status_code for response in not_a_version] == [428, 412, 412, 400]
    assert [response.status_code for response in invalid] == [422, 422, 422]
    assert (await _sheet(application, member, recipe)).json()["preference"] == {"kind": None, "version": 0}


async def test_a_preference_on_a_recipe_of_another_household_is_not_found(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    elsewhere = kitchen.recipe("Tarte", household=fabrique.foyer(), visibility="publique")

    for recipe in (elsewhere, uuid4()):
        response = await _prefer(application, member, recipe, "like", '"v0"')
        assert (response.status_code, response.json()["code"]) == (404, "recette_introuvable")


async def _delete(
    application: httpx.AsyncClient, member: Member, recipe: UUID, if_match: str | None = '"v1"'
) -> httpx.Response:
    headers = member.headers | WRITE if if_match is None else member.headers | WRITE | {"If-Match": if_match}
    return await application.delete(f"/api/v1/recipes/{recipe}", headers=headers)


async def test_a_household_recipe_never_cooked_is_deleted_at_the_version_read(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    recipe = kitchen.recipe("Tarte", household=member.household)
    kitchen.ingredient(recipe, 0, "2 œufs")
    read = (await _sheet(application, member, recipe)).json()["version"]

    deleted = await _delete(application, member, recipe, f'"v{read}"')
    replay = await _delete(application, member, recipe, f'"v{read}"')

    assert (deleted.status_code, deleted.content) == (204, b"")
    assert not kitchen.exists(recipe)
    assert (replay.status_code, replay.json()["code"]) == (404, "recette_introuvable")


async def test_deleting_a_recipe_needs_the_version_read(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    recipe = kitchen.recipe("Tarte", household=member.household)
    kitchen.ingredient(recipe, 0, "2 œufs")

    missing = await _delete(application, member, recipe, None)
    stale = await _delete(application, member, recipe, '"v1"')

    assert (missing.status_code, missing.json()["code"]) == (428, "precondition_requise")
    assert (stale.status_code, stale.json()["code"], stale.headers["ETag"]) == (
        412,
        "precondition_echouee",
        '"v2"',
    )
    assert kitchen.exists(recipe)


async def test_deleting_a_catalogue_recipe_or_a_cooked_one_is_refused(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    catalogue = kitchen.recipe(f"Gratin {_token()}")
    cooked = kitchen.recipe("Tarte", household=member.household)
    kitchen.portion(member.household, cooked)

    refused = await _delete(application, member, catalogue)
    kept = await _delete(application, member, cooked)

    assert (refused.status_code, refused.json()["code"]) == (403, "recette_du_catalogue")
    assert (kept.status_code, kept.json()["code"]) == (409, "recette_deja_cuisinee")
    assert kitchen.exists(catalogue)
    assert kitchen.exists(cooked)


async def test_deleting_a_recipe_on_the_menu_of_a_session_says_so(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    recipe = kitchen.recipe("Tarte", household=member.household)
    kitchen.on_the_menu(member.household, recipe)

    response = await _delete(application, member, recipe)

    assert (response.status_code, response.json()["code"]) == (409, "recette_au_menu")
    assert kitchen.exists(recipe)


async def test_deleting_a_recipe_of_another_household_is_not_found(
    application: httpx.AsyncClient, fabrique: Fabrique, kitchen: Kitchen
) -> None:
    member = _member(fabrique)
    elsewhere = kitchen.recipe("Tarte", household=fabrique.foyer(), visibility="publique")

    for recipe in (elsewhere, uuid4()):
        response = await _delete(application, member, recipe)
        assert (response.status_code, response.json()["code"]) == (404, "recette_introuvable")
    assert kitchen.exists(elsewhere)
