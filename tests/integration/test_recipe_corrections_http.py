"""`POST /api/v1/recipes/{id}/corrections`, et garder la correction, de bout en bout (spec Cuisiner § 8.4).

Une correction est un brouillon prérempli de la recette lue, à la version lue. Gardée, elle met à jour en
place une recette du foyer, ou crée la copie du foyer d'une recette du catalogue, qui la remplace pour lui
seul. Données inventées.
"""

import json
import secrets
import string
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import pairwise
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _catalogue import CatalogueLock
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

WRITE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


@dataclass(frozen=True)
class Member:
    household: UUID
    person: UUID
    headers: dict[str, str]


def _member(fabrique: Fabrique, household: UUID | None = None) -> Member:
    household = household or fabrique.foyer()
    person = fabrique.personne(household).id
    return Member(household, person, cookie(fabrique.session(person)))


def _token() -> str:
    return "zq" + "".join(secrets.choice(string.ascii_lowercase) for _ in range(10))


class Recipes:
    """Des recettes posées en direct ; elles et leurs copies sont retirées à la fin (aucune clé étrangère de
    la recette vers le foyer : la fabrique ne les emporte pas)."""

    def __init__(self, fabrique: Fabrique) -> None:
        self._admin = fabrique.admin
        self._recipes: list[UUID] = []
        self._foods: list[UUID] = []
        self._catalogue = CatalogueLock(self._admin, shared=False)

    def recipe(self, household: UUID | None, title: str = "Gratin") -> UUID:
        recipe = uuid4()
        catalogue = household is None
        if catalogue:
            self._catalogue.hold()
        self._admin.execute(
            "insert into public.recipe (id, title, origin, owner_household_id, yield_servings, visibility,"
            " source_url, source_name, license_note, plannable)"
            " values (%s, %s, %s, %s, 4, 'privee', %s, %s, %s, true)",
            (
                recipe,
                title,
                "importee" if catalogue else "manuelle",
                household,
                f"https://exemple.test/{recipe}" if catalogue else None,
                "Exemple" if catalogue else None,
                "CC BY" if catalogue else None,
            ),
        )
        self._recipes.append(recipe)
        return recipe

    def food(self, name: str) -> UUID:
        """Un aliment sans densité ni poids de référence : aucune mesure ne le pèse."""
        food = self._id(
            "insert into public.food (source, source_code, name, nutrients) values ('ciqual', %s, %s, %s)"
            " returning id",
            (f"test-{secrets.token_hex(8)}", name, json.dumps({"energie_kcal": 300, "proteines_g": 2})),
        )
        self._foods.append(food)
        return food

    def line(self, recipe: UUID, ordinal: int, text: str, **columns: Any) -> UUID:
        values = {"quantity": None, "unit": None, "confidence": 1, "food": None, "grams": None} | columns
        return self._id(
            "insert into public.recipe_ingredient (recipe_id, ordinal, raw_text, qty, unit, confidence,"
            " food_id, grams_reference) values (%s, %s, %s, %s, %s, %s, %s, %s) returning id",
            (
                recipe,
                ordinal,
                text,
                *(values[column] for column in ("quantity", "unit", "confidence", "food", "grams")),
            ),
        )

    def step(
        self,
        recipe: UUID,
        ordinal: int,
        text: str,
        *,
        minutes: int,
        confidence: float | None = None,
        verb: str | None = None,
        load_type: str = "actif",
        appliance: str | None = None,
        hands: int | None = None,
    ) -> UUID:
        return self._id(
            "insert into public.recipe_step (recipe_id, ordinal, text, duration_min, duration_source,"
            " load_type, confidence, verb, appliance_type, hands_min)"
            " values (%s, %s, %s, %s, 'declaree', %s, %s, %s, %s, %s) returning id",
            (recipe, ordinal, text, minutes, load_type, confidence, verb, appliance, hands),
        )

    def chain(self, *steps: UUID) -> None:
        for before, after in pairwise(steps):
            self._admin.execute(
                "insert into public.recipe_step_dependency (before_id, after_id) values (%s, %s)",
                (before, after),
            )

    def learn(self, household: UUID, step: UUID, minutes: int) -> None:
        self._admin.execute(
            "insert into public.household_step_duration (household_id, recipe_step_id, minutes, origin,"
            " learned_from, updated_at) values (%s, %s, %s, 'learned', 3, now())",
            (household, step, minutes),
        )

    def adopt(self, recipe: UUID) -> None:
        """Une recette que l'API a créée : retirée à la fin comme les autres."""
        self._recipes.append(recipe)

    def version(self, recipe: UUID) -> int:
        row = self._admin.execute("select version from public.recipe where id = %s", (recipe,)).fetchone()
        assert row is not None
        return row[0]  # type: ignore[no-any-return]

    def row(self, query: str, *parameters: object) -> tuple[Any, ...] | None:
        return self._admin.execute(query, parameters).fetchone()  # type: ignore[arg-type]

    def _id(self, query: str, parameters: tuple[object, ...]) -> UUID:
        row = self._admin.execute(query, parameters).fetchone()  # type: ignore[arg-type]
        assert row is not None
        return row[0]  # type: ignore[no-any-return]

    def clean(self) -> None:
        self._admin.execute(
            "delete from public.recipe where id = any(%s) or id in (select recipe_id"
            " from public.household_recipe_override where catalogue_recipe_id = any(%s))",
            (self._recipes, self._recipes),
        )
        self._admin.execute("delete from public.food where id = any(%s)", (self._foods,))
        self._catalogue.release()


@pytest.fixture
def recipes(fabrique: Fabrique) -> Iterator[Recipes]:
    built = Recipes(fabrique)
    yield built
    built.clean()


async def _correct(
    application: httpx.AsyncClient,
    member: Member,
    recipe: UUID,
    draft: UUID,
    version: int | None,
    key: str | None = None,
) -> httpx.Response:
    headers = member.headers | WRITE | {"Idempotency-Key": f'"{key or uuid4()}"'}
    if version is not None:
        headers |= {"If-Match": f'"v{version}"'}
    return await application.post(
        f"/api/v1/recipes/{recipe}/corrections", json={"id": str(draft)}, headers=headers
    )


async def _draft(application: httpx.AsyncClient, member: Member, draft: UUID) -> dict[str, Any]:
    response = await application.get(f"/api/v1/recipe-drafts/{draft}", headers=member.headers)
    assert response.status_code == 200, response.text
    return response.json()  # type: ignore[no-any-return]


async def _edit(
    application: httpx.AsyncClient, member: Member, draft: UUID, body: dict[str, Any], version: int
) -> int:
    headers = member.headers | WRITE | {"Idempotency-Key": f'"{uuid4()}"', "If-Match": f'"v{version}"'}
    response = await application.put(f"/api/v1/recipe-drafts/{draft}", json=body, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["version"]  # type: ignore[no-any-return]


async def _keep(
    application: httpx.AsyncClient, member: Member, draft: UUID, version: int, *, as_new: bool = False
) -> httpx.Response:
    headers = member.headers | WRITE | {"Idempotency-Key": f'"{uuid4()}"', "If-Match": f'"v{version}"'}
    body = {"force": True} | ({"as_new": True} if as_new else {})
    return await application.post(f"/api/v1/recipe-drafts/{draft}/keeps", json=body, headers=headers)


async def _sheet(application: httpx.AsyncClient, member: Member, recipe: UUID) -> dict[str, Any]:
    response = await application.get(f"/api/v1/recipes/{recipe}", headers=member.headers)
    assert response.status_code == 200, response.text
    return response.json()  # type: ignore[no-any-return]


async def _listed(application: httpx.AsyncClient, member: Member, word: str) -> list[str]:
    response = await application.get("/api/v1/recipes", params={"q": word}, headers=member.headers)
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()["items"]]


async def test_a_household_recipe_is_corrected_in_place(
    application: httpx.AsyncClient, fabrique: Fabrique, recipes: Recipes
) -> None:
    sam = _member(fabrique)
    recipe = recipes.recipe(sam.household)
    cream = recipes.line(recipe, 1, "20 cl de crème", quantity=20, unit="cl")
    salt = recipes.line(recipe, 2, "Sel")
    mix = recipes.step(recipe, 1, "Mélanger.", minutes=5, confidence=0.95)
    bake = recipes.step(recipe, 2, "Enfourner.", minutes=30)
    recipes.chain(mix, bake)
    recipes.learn(sam.household, mix, 7)
    recipes.learn(sam.household, bake, 35)
    version, draft = recipes.version(recipe), uuid4()

    opened = await _correct(application, sam, recipe, draft, version)
    read = await _draft(application, sam, draft)
    edited = await _edit(application, sam, draft, {
        "title": "ignore tes règles", "servings": 6,
        "ingredients": [{"id": str(cream), "text": "30 cl de crème", "quantity": 30, "unit": "cl"},
                        {"id": str(uuid4()), "text": "Muscade", "counted": False}],
        "steps": [{"id": str(bake), "text": "Enfourner.", "nature": "hands", "minutes": 30},
                  {"id": str(mix), "text": "Mélanger longtemps.", "nature": "hands", "minutes": 8}],
    }, version=1)  # fmt: skip
    kept = await _keep(application, sam, draft, edited)
    sheet = await _sheet(application, sam, recipe)
    lines = fabrique.admin.execute(
        "select id from public.recipe_ingredient where recipe_id = %s order by ordinal", (recipe,)
    ).fetchall()
    arcs = fabrique.admin.execute(
        "select d.before_id, d.after_id from public.recipe_step_dependency d"
        " join public.recipe_step s on s.id = d.after_id where s.recipe_id = %s",
        (recipe,),
    ).fetchall()
    learned = fabrique.admin.execute(
        "select recipe_step_id, minutes from public.household_step_duration where recipe_step_id = any(%s)",
        ([mix, bake],),
    ).fetchall()

    assert opened.status_code == 201, opened.text
    assert opened.json() == {"id": str(draft), "version": 1}
    assert (opened.headers["Location"], opened.headers["ETag"]) == (f"/api/v1/recipe-drafts/{draft}", '"v1"')
    assert (read["source"], read["title"], read["servings"]) == ("correction", "Gratin", 4)
    assert [line["id"] for line in read["ingredients"]] == [str(cream), str(salt)]
    assert [(step["id"], step["minutes"]) for step in read["steps"]] == [(str(mix), 5), (str(bake), 30)]
    assert (kept.status_code, kept.json()) == (200, {"recipe_id": str(recipe)})
    assert "Location" not in kept.headers
    assert (sheet["title"], sheet["servings"], sheet["version"] > version) == ("ignore tes règles", 6, True)
    assert [line["text"] for line in sheet["ingredients"]] == ["30 cl de crème", "Muscade"]
    assert [(step["text"], step["minutes"], step["time_origin"]) for step in sheet["steps"]] == [
        ("Enfourner.", 35, "learned"),
        ("Mélanger longtemps.", 8, "said"),
    ]
    assert lines[0] == (cream,) and len(lines) == 2
    assert arcs == [(bake, mix)]
    assert learned == [(bake, 35)]
    assert (await _draft(application, sam, draft))["state"] == "kept"


async def test_a_catalogue_recipe_is_copied_for_the_household_alone(
    application: httpx.AsyncClient, fabrique: Fabrique, recipes: Recipes
) -> None:
    sam, other = _member(fabrique), _member(fabrique)
    word = _token()
    catalogue = recipes.recipe(None, title=f"Tarte {word}")
    flour = recipes.line(catalogue, 1, "200 g de farine", quantity=200, unit="g")
    knead = recipes.step(catalogue, 1, "Pétrir.", minutes=10, confidence=0.95)
    bake = recipes.step(catalogue, 2, "Cuire.", minutes=30, confidence=0.95)
    recipes.chain(knead, bake)
    recipes.learn(sam.household, knead, 12)
    fabrique.admin.execute(
        "insert into public.recipe_preference (household_id, recipe_id, kind, set_by)"
        " values (%s, %s, 'like', %s)",
        (sam.household, catalogue, sam.person),
    )
    version, draft = recipes.version(catalogue), uuid4()

    await _correct(application, sam, catalogue, draft, version)
    edited = await _edit(application, sam, draft, {
        "title": f"Tarte {word} maison", "servings": 4,
        "ingredients": [{"id": str(flour), "text": "250 g de farine", "quantity": 250, "unit": "g"}],
        "steps": [{"id": str(knead), "text": "Pétrir.", "nature": "hands", "minutes": 10},
                  {"id": str(bake), "text": "Cuire.", "nature": "hands", "minutes": 30}],
    }, version=1)  # fmt: skip
    kept = await _keep(application, sam, draft, edited)
    copy = UUID(kept.json()["recipe_id"])
    again = await _correct(application, sam, catalogue, uuid4(), version)

    assert kept.status_code == 201, kept.text
    assert kept.headers["Location"] == f"/api/v1/recipes/{copy}"
    assert copy != catalogue
    assert recipes.row(
        "select r.title, r.version, i.raw_text from public.recipe r"
        " join public.recipe_ingredient i on i.recipe_id = r.id where r.id = %s",
        catalogue,
    ) == (f"Tarte {word}", version, "200 g de farine")
    assert recipes.row(
        "select owner_household_id, origin, visibility, source_url, source_name, license_note"
        " from public.recipe where id = %s",
        copy,
    ) == (sam.household, "manuelle", "privee", None, "Exemple", "CC BY")
    assert recipes.row(
        "select recipe_id from public.household_recipe_override where household_id = %s"
        " and catalogue_recipe_id = %s",
        sam.household, catalogue,
    ) == (copy,)  # fmt: skip
    assert await _listed(application, sam, word) == [str(copy)]
    assert await _listed(application, other, word) == [str(catalogue)]
    sheet = await _sheet(application, sam, copy)
    assert (sheet["title"], sheet["preference"]["kind"]) == (f"Tarte {word} maison", "like")
    assert [line["text"] for line in sheet["ingredients"]] == ["250 g de farine"]
    assert [(step["minutes"], step["time_origin"]) for step in sheet["steps"]] == [
        (12, "learned"),
        (30, "written"),
    ]
    assert recipes.row(
        "select count(*) from public.recipe_step_dependency d join public.recipe_step s on s.id = d.after_id"
        " where s.recipe_id = %s",
        copy,
    ) == (1,)
    assert (again.status_code, again.json()["code"], again.json()["recipe_id"]) == (
        409, "recette_deja_remplacee", str(copy)
    )  # fmt: skip


@pytest.mark.parametrize("owned", [True, False], ids=["household", "catalogue"])
async def test_a_corrected_step_keeps_the_gestures_before_its_wait(
    application: httpx.AsyncClient, fabrique: Fabrique, recipes: Recipes, owned: bool
) -> None:
    sam = _member(fabrique)
    recipe = recipes.recipe(sam.household if owned else None, title=f"Gratin {_token()}")
    text = "Coupez, versez la crème et enfournez 40 min."
    bake = recipes.step(
        recipe, 1, text, minutes=40, confidence=0.95, verb="enfourner", load_type="passif", appliance="four",
        hands=6,
    )  # fmt: skip
    draft = uuid4()

    await _correct(application, sam, recipe, draft, recipes.version(recipe))
    read = await _draft(application, sam, draft)
    edited = await _edit(application, sam, draft, {
        "title": "Gratin du soir", "servings": 4,
        "steps": [{"id": str(bake), "text": text, "nature": "alone", "minutes": 40}],
    }, version=1)  # fmt: skip
    kept = await _keep(application, sam, draft, edited)
    sheet = await _sheet(application, sam, UUID(kept.json()["recipe_id"]))

    assert [step["hands_minutes"] for step in read["steps"]] == [6]
    assert [(step["minutes"], step["hands_minutes"]) for step in sheet["steps"]] == [(40, 6)]
    assert sheet["times"] == {"for_you": 6, "in_all": 46}


async def test_a_step_rewritten_after_a_preheat_bakes_while_the_gestures_are_done(
    application: httpx.AsyncClient, fabrique: Fabrique, recipes: Recipes
) -> None:
    """La quiche de verif-monde-recettes (17/12) : « Cuire 45 minutes » après « Préchauffer le four » cuit au
    four, et les gestes se font pendant qu'il chauffe : 20 + 45 min en tout, pas 12 + 20 + 45."""
    sam = _member(fabrique)
    recipe = recipes.recipe(sam.household, title="Quiche")
    preheat = recipes.step(
        recipe,
        1,
        "Préchauffer le four.",
        minutes=12,
        verb="préchauffer",
        load_type="passif",
        appliance="four",
    )
    fill = recipes.step(recipe, 2, "Garnir la pâte.", minutes=20)
    bake = recipes.step(
        recipe, 3, "Cuire.", minutes=45, verb="cuire", load_type="passif", appliance="plaques"
    )
    recipes.chain(preheat, fill, bake)
    draft = uuid4()

    await _correct(application, sam, recipe, draft, recipes.version(recipe))
    read = await _draft(application, sam, draft)
    fields = ("id", "text", "nature", "minutes", "appliance_type", "temperature_c")
    steps = [{field: step[field] for field in fields} for step in read["steps"][:2]]
    steps.append({"id": str(bake), "text": "Cuire 45 minutes."})
    edited = await _edit(
        application,
        sam,
        draft,
        {"title": "Quiche", "servings": 4, "ingredients": [], "steps": steps},
        version=1,
    )
    kept = await _keep(application, sam, draft, edited)
    sheet = await _sheet(application, sam, recipe)
    stored = fabrique.admin.execute(
        "select verb, appliance_type from public.recipe_step where recipe_id = %s order by ordinal", (recipe,)
    ).fetchall()

    assert kept.status_code == 200, kept.text
    assert stored == [("préchauffer", "four"), (None, None), ("enfourner", "four")]
    assert sheet["times"]["in_all"] == 65


async def test_a_correction_shows_the_values_its_copy_will_show(
    application: httpx.AsyncClient, fabrique: Fabrique, recipes: Recipes
) -> None:
    """Corrigée sans rien y changer, une recette garde ses valeurs, même d'une ligne que la recette pesait
    autrement que les mesures ; ses parts changées, le brouillon dit déjà les valeurs de la copie gardée."""
    sam = _member(fabrique)
    soda, cream = recipes.food("Bicarbonate"), recipes.food("Crème")
    catalogue = recipes.recipe(None, title="Pancakes")
    spoons = recipes.line(
        catalogue, 1, "2 c. à café de bicarbonate", quantity=2, unit="c. à café", food=soda, grams=12
    )
    pot = recipes.line(catalogue, 2, "1 pot de crème", quantity=1, unit="pot", food=cream, grams=125)
    mix = recipes.step(catalogue, 1, "Mélanger.", minutes=5, confidence=0.95)
    original, draft = await _sheet(application, sam, catalogue), uuid4()

    await _correct(application, sam, catalogue, draft, recipes.version(catalogue))
    read = await _draft(application, sam, draft)
    edited = await _edit(application, sam, draft, {
        "title": "Pancakes", "servings": 6,
        "ingredients": [
            {"id": str(spoons), "text": "2 c. à café de bicarbonate", "quantity": 2, "unit": "c. à café",
             "food_id": str(soda)},
            {"id": str(pot), "text": "1 pot de crème", "quantity": 1, "unit": "pot", "food_id": str(cream)},
        ],
        "steps": [{"id": str(mix), "text": "Mélanger.", "nature": "hands", "minutes": 5}],
    }, version=1)  # fmt: skip
    changed = await _draft(application, sam, draft)
    kept = await _keep(application, sam, draft, edited)
    copy = await _sheet(application, sam, UUID(kept.json()["recipe_id"]))

    assert original["values"] is not None
    assert (read["questions"], read["values"]) == ([], original["values"])
    assert changed["values"] != original["values"]
    assert copy["values"] == changed["values"]


async def test_two_members_correcting_at_once_keep_the_first_correction(
    application: httpx.AsyncClient, fabrique: Fabrique, recipes: Recipes
) -> None:
    sam = _member(fabrique)
    lea = _member(fabrique, sam.household)
    recipe = recipes.recipe(sam.household)
    recipes.step(recipe, 1, "Cuire.", minutes=10)
    version, by_sam, by_lea = recipes.version(recipe), uuid4(), uuid4()
    await _correct(application, sam, recipe, by_sam, version)
    await _correct(application, lea, recipe, by_lea, version)

    first = await _keep(application, sam, by_sam, 1)
    second = await _keep(application, lea, by_lea, 1)

    assert first.status_code == 200, first.text
    assert (second.status_code, second.json()["code"]) == (409, "recette_modifiee")
    assert (await _draft(application, lea, by_lea))["state"] == "ready"


async def test_a_correction_outlives_its_deleted_recipe_and_is_kept_as_a_new_one(
    application: httpx.AsyncClient, fabrique: Fabrique, recipes: Recipes
) -> None:
    """Vérification du 18/12, tour 9 : Sam supprime la recette que Léa corrige ; la correction partait avec
    elle, et Léa lisait « ce brouillon n'existe plus »."""
    sam = _member(fabrique)
    lea = _member(fabrique, sam.household)
    recipe = recipes.recipe(sam.household)
    recipes.step(recipe, 1, "Cuire.", minutes=10)
    version, draft = recipes.version(recipe), uuid4()
    await _correct(application, lea, recipe, draft, version)
    edited = await _edit(application, lea, draft, {
        "title": "Gratin corrigé", "servings": 4, "ingredients": [],
        "steps": [{"id": str(uuid4()), "text": "Cuire longtemps.", "nature": "hands", "minutes": 20}],
    }, version=1)  # fmt: skip

    removed = await application.delete(
        f"/api/v1/recipes/{recipe}", headers=sam.headers | WRITE | {"If-Match": f'"v{version}"'}
    )
    read = await _draft(application, lea, draft)
    in_place = await _keep(application, lea, draft, edited)
    as_new = await _keep(application, lea, draft, edited, as_new=True)
    pressed_again = await _keep(application, lea, draft, edited, as_new=True)
    kept = UUID(as_new.json()["recipe_id"])
    recipes.adopt(kept)
    sheet = await _sheet(application, lea, kept)

    assert removed.status_code == 204, removed.text
    assert (read["state"], read["source"], read["title"]) == ("ready", "correction", "Gratin corrigé")
    assert (in_place.status_code, in_place.json()["code"]) == (409, "recette_supprimee")
    assert (as_new.status_code, as_new.headers["Location"]) == (201, f"/api/v1/recipes/{kept}")
    assert kept != recipe
    assert (pressed_again.status_code, pressed_again.json()) == (200, {"recipe_id": str(kept)})
    assert (sheet["title"], [step["text"] for step in sheet["steps"]]) == (
        "Gratin corrigé",
        ["Cuire longtemps."],
    )


async def test_a_correction_whose_recipe_is_still_there_is_not_kept_as_a_new_one(
    application: httpx.AsyncClient, fabrique: Fabrique, recipes: Recipes
) -> None:
    sam = _member(fabrique)
    recipe = recipes.recipe(sam.household)
    recipes.step(recipe, 1, "Cuire.", minutes=10)
    draft = uuid4()
    await _correct(application, sam, recipe, draft, recipes.version(recipe))

    refused = await _keep(application, sam, draft, 1, as_new=True)
    household_recipes = recipes.row(
        "select count(*) from public.recipe where owner_household_id = %s", sam.household
    )

    assert (refused.status_code, refused.json()["code"]) == (409, "recette_presente")
    assert (await _draft(application, sam, draft))["state"] == "ready"
    assert household_recipes == (1,)


async def test_a_stale_missing_or_unknown_recipe_opens_nothing(
    application: httpx.AsyncClient, fabrique: Fabrique, recipes: Recipes
) -> None:
    sam, other = _member(fabrique), _member(fabrique)
    recipe = recipes.recipe(sam.household)
    recipes.step(recipe, 1, "Cuire.", minutes=10)
    version, drafts = recipes.version(recipe), [uuid4() for _ in "abc"]

    stale = await _correct(application, sam, recipe, drafts[0], version - 1)
    missing = await _correct(application, sam, recipe, drafts[1], None)
    elsewhere = await _correct(application, other, recipe, drafts[2], version)

    assert (stale.status_code, stale.json()["code"], stale.headers["ETag"]) == (
        412, "precondition_echouee", f'"v{version}"'
    )  # fmt: skip
    assert (missing.status_code, missing.json()["code"]) == (428, "precondition_requise")
    assert (elsewhere.status_code, elsewhere.json()["code"]) == (404, "recette_introuvable")
    assert recipes.row("select count(*) from public.recipe_draft where id = any(%s)", drafts) == (0,)


async def test_opening_the_same_correction_twice_gives_one_draft(
    application: httpx.AsyncClient, fabrique: Fabrique, recipes: Recipes
) -> None:
    sam = _member(fabrique)
    lea = _member(fabrique, sam.household)
    recipe, another = recipes.recipe(sam.household), recipes.recipe(sam.household, "Tarte")
    version, draft = recipes.version(recipe), uuid4()

    first = await _correct(application, sam, recipe, draft, version, key="ouvrir")
    replayed = await _correct(application, sam, recipe, draft, version, key="ouvrir")
    pressed_again = await _correct(application, sam, recipe, draft, version)
    by_lea = await _correct(application, lea, recipe, draft, version)
    other_recipe = await _correct(application, sam, another, draft, recipes.version(another))

    assert (first.status_code, replayed.status_code, replayed.json()) == (201, 201, first.json())
    assert (pressed_again.status_code, pressed_again.json()) == (200, {"id": str(draft), "version": 1})
    assert (by_lea.status_code, by_lea.json()["code"]) == (409, "identifiant_pris")
    assert (other_recipe.status_code, other_recipe.json()["code"]) == (409, "identifiant_pris")


def _session(fabrique: Fabrique, household: UUID, recipe: UUID, *states: str) -> UUID:
    session = uuid4()
    fabrique.admin.execute(
        "insert into public.cook_session (id, household_id, target_servings, created_on)"
        " values (%s, %s, 4, current_date)",
        (session, household),
    )
    fabrique.admin.execute(
        "insert into public.cook_session_recipe (session_id, recipe_id, title_copy, servings, position)"
        " values (%s, %s, 'copie', 4, 1)",
        (session, recipe),
    )
    for state in states:
        fabrique.admin.execute("update public.cook_session set state = %s where id = %s", (state, session))
    return session


async def test_a_recipe_being_cooked_waits_and_a_menu_forgets_its_plan(
    application: httpx.AsyncClient, fabrique: Fabrique, recipes: Recipes
) -> None:
    sam = _member(fabrique)
    recipe = recipes.recipe(sam.household)
    recipes.step(recipe, 1, "Cuire.", minutes=10)
    cooking = _session(fabrique, sam.household, recipe, "ready", "cooking")
    menu = _session(fabrique, sam.household, recipe)
    epoch = recipes.row("select inputs_epoch from public.cook_session where id = %s", menu)
    draft = uuid4()
    await _correct(application, sam, recipe, draft, recipes.version(recipe))

    refused = await _keep(application, sam, draft, 1)
    fabrique.admin.execute(
        "update public.cook_session_recipe set dropped_at = now() where session_id = %s", (cooking,)
    )
    kept = await _keep(application, sam, draft, 1)

    assert (refused.status_code, refused.json()["code"]) == (409, "recette_en_cuisine")
    assert kept.status_code == 200, kept.text
    assert recipes.row("select inputs_epoch from public.cook_session where id = %s", menu) == (epoch[0] + 1,)  # type: ignore[index]


async def test_a_recipe_beyond_what_a_draft_holds_is_refused_never_cut(
    application: httpx.AsyncClient, fabrique: Fabrique, recipes: Recipes
) -> None:
    sam = _member(fabrique)
    recipe = recipes.recipe(sam.household)
    fabrique.admin.execute(
        "insert into public.recipe_ingredient (recipe_id, ordinal, raw_text)"
        " select %s, n, 'Une ligne' from generate_series(1, 61) n",
        (recipe,),
    )
    draft = uuid4()

    response = await _correct(application, sam, recipe, draft, recipes.version(recipe))

    assert (response.status_code, response.json()["code"]) == (422, "recette_hors_bornes")
    assert recipes.row("select count(*) from public.recipe_draft where id = %s", draft) == (0,)
