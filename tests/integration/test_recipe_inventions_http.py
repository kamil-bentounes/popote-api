"""`POST /api/v1/recipe-inventions` et `POST /api/v1/recipe-drafts/{id}/adjustments` de bout en bout (spec
Cuisiner § 8.5, § 8.6, § 4.7) : l'inventeur est simulé ; la base, la cuisine du foyer, ses allergies, la
lecture, le quota et le brouillon sont réels.

Recettes et aliments inventés.
"""

import secrets
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from fastapi import FastAPI

from popote_api.domain.recipes.invention import Scope, Why
from popote_api.domain.recipes.reading import Failure, Written
from popote_api.domain.tastes import Tastes
from popote_api.ia.graphes.inventer_une_recette import Brief, Correction
from popote_api.ia.routeur import Declined, Unavailable, UnavailableReason
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

PATH = "/api/v1/recipe-inventions"
WRITE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
STEPS = ("Faire revenir la courgette 10 minutes.", "Enfourner 25 minutes à 180 °C.")
WITH_GRUYERE = Written(
    "Gratin de courgette",
    4,
    True,
    ("600 g de courgette", "200 g de jambon", "100 g de gruyère", "1 pincée de sel"),
    STEPS,
)
WITHOUT_GRUYERE = Written(
    "Poêlée de courgette au jambon", 4, True, ("600 g de courgette", "200 g de jambon"), STEPS
)


@dataclass
class FakeInventor:
    """L'inventeur simulé : rend ses issues dans l'ordre et garde chaque demande ; `meanwhile` se passe
    pendant qu'il invente."""

    outcomes: list[Written | Declined | Unavailable | Failure | Exception] = field(default_factory=list)
    briefs: list[Brief] = field(default_factory=list)
    names: list[tuple[str, ...]] = field(default_factory=list)
    meanwhile: Callable[[], object] | None = None

    async def invent(
        self, brief: Brief, *, household_id: UUID, person_id: UUID, member_names: tuple[str, ...]
    ) -> Written | Declined | Unavailable | Failure:
        self.briefs.append(brief)
        self.names.append(member_names)
        if self.meanwhile is not None:
            self.meanwhile()
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


@dataclass(frozen=True)
class Member:
    household: UUID
    person: UUID
    headers: dict[str, str]


@dataclass(frozen=True)
class Kitchen:
    """Quatre aliments du référentiel, que le foyer a appris à reconnaître ; la courgette et le jambon sont
    dans sa cuisine, le gruyère n'y est pas."""

    member: Member
    courgette: UUID
    ham: UUID
    gruyere: UUID
    salt: UUID


@dataclass(frozen=True)
class Invention:
    app: FastAPI
    client: httpx.AsyncClient
    inventor: FakeInventor


def _invention(base: Base, monkeypatch: pytest.MonkeyPatch, **settings: object) -> Invention:
    app = application_de_test(base, monkeypatch, **settings)
    inventor = FakeInventor()
    app.state.recipe_inventor = inventor
    return Invention(app, client_de(app), inventor)


@pytest.fixture
def invention(base: Base, monkeypatch: pytest.MonkeyPatch) -> Invention:
    return _invention(base, monkeypatch)


class Foods:
    """Les aliments posés en direct dans le référentiel, retirés à la fin."""

    def __init__(self, fabrique: Fabrique) -> None:
        self._admin = fabrique.admin
        self._foods: list[UUID] = []

    def add(self, name: str, subgroup: str, kcal: int) -> UUID:
        row = self._admin.execute(
            "insert into public.food (source, source_code, name, ciqual_subgroup, nutrients)"
            " values ('ciqual', %s, %s, %s, jsonb_build_object('energie_kcal', %s)) returning id",
            (f"test-{secrets.token_hex(8)}", name, subgroup, kcal),
        ).fetchone()
        assert row is not None
        self._foods.append(row[0])  # type: ignore[arg-type]
        return row[0]  # type: ignore[return-value]

    def clean(self) -> None:
        self._admin.execute("delete from public.food where id = any(%s)", (self._foods,))


@pytest.fixture
def foods(fabrique: Fabrique) -> Iterator[Foods]:
    built = Foods(fabrique)
    yield built
    built.clean()


def _member(fabrique: Fabrique, household: UUID | None = None) -> Member:
    household = household or fabrique.foyer()
    person = fabrique.personne(household).id
    return Member(household, person, cookie(fabrique.session(person)))


def _kitchen(fabrique: Fabrique, foods: Foods) -> Kitchen:
    member = _member(fabrique)
    courgette = foods.add("Courgette du marché", "légumes", 20)
    ham = foods.add("Jambon blanc du test", "charcuteries", 260)
    gruyere = foods.add("Gruyère du test", "fromages", 400)
    salt = foods.add("Sel du test", "sels", 0)
    for term, food in (("courgette", courgette), ("jambon", ham), ("gruyère", gruyere), ("sel", salt)):
        fabrique.admin.execute(
            "insert into public.household_term_food (household_id, term, food_id)"
            " values (%s, public.nom_comparable(%s), %s)",
            (member.household, term, food),
        )
    # Le jambon périme d'abord : il part en tête ; le libellé tapé, lui, ne part jamais.
    for label, food, expires in (("Ma courgette secrète", courgette, 5), ("Jambon", ham, 2)):
        fabrique.admin.execute(
            "insert into public.stock_item (household_id, label, food_id, location, expires_at)"
            " values (%s, %s, %s, 'frigo', now() + make_interval(days => %s))",
            (member.household, label, food, expires),
        )
    return Kitchen(member, courgette, ham, gruyere, salt)


async def _allergic_to_milk(invention: Invention, fabrique: Fabrique, kitchen: Kitchen) -> None:
    fabrique.admin.execute(
        "insert into public.food_allergen (food_id, contains, unverifiable) values"
        " (%s, '{milk}', '{}'), (%s, '{}', '{}'), (%s, '{}', '{}')",
        (kitchen.gruyere, kitchen.courgette, kitchen.salt),
    )
    said = await invention.client.put(
        "/api/v1/me/allergies",
        json={"allergens": ["milk"], "consent": True},
        headers=kitchen.member.headers | WRITE | {"Idempotency-Key": f'"{uuid4()}"'},
    )
    assert said.status_code == 200, said.text


async def _likes(invention: Invention, member: Member, taste: str) -> None:
    said = await invention.client.put(
        f"/api/v1/me/food-preferences/{taste}",
        json={"enabled": True},
        headers=member.headers | WRITE | {"Idempotency-Key": f'"{uuid4()}"'},
    )
    assert said.status_code == 200, said.text


async def _post(invention: Invention, member: Member, body: dict[str, Any]) -> httpx.Response:
    return await invention.client.post(PATH, json=body, headers=member.headers | WRITE)


def _body(draft: UUID, scope: str = "fridge", wish: str = "Un gratin réconfortant") -> dict[str, Any]:
    return {"id": str(draft), "scope": scope, "wish": wish}


async def _draft(invention: Invention, member: Member, draft: UUID) -> dict[str, Any]:
    response = await invention.client.get(f"/api/v1/recipe-drafts/{draft}", headers=member.headers)
    assert response.status_code == 200, response.text
    return response.json()  # type: ignore[no-any-return]


def _display_name(fabrique: Fabrique, member: Member) -> str:
    row = fabrique.admin.execute(
        "select display_name from public.user_profile where id = %s", (member.person,)
    ).fetchone()
    assert row is not None
    return str(row[0])  # type: ignore[call-overload]


def _used(fabrique: Fabrique, member: Member) -> int:
    row = fabrique.admin.execute(
        "select coalesce(sum(used), 0) from public.cook_quota where household_id = %s and kind = 'invent'",
        (member.household,),
    ).fetchone()
    assert row is not None
    return int(row[0])  # type: ignore[call-overload]


async def test_with_three_purchases_the_invention_shows_what_to_buy_and_the_server_s_values(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft = uuid4()
    invention.inventor.outcomes = [WITH_GRUYERE]

    response = await _post(invention, kitchen.member, _body(draft, "plus3"))

    assert response.status_code == 201, response.text
    assert response.json() == {
        "draft_id": str(draft),
        "to_buy": [
            {"id": str(kitchen.gruyere), "name": "Gruyère du test", "spoken_name": "le gruyère du test"}
        ],
        "allergy_notice": "unknown",
    }
    [brief] = invention.inventor.briefs
    pantry = ("Jambon blanc du test", "Courgette du marché")  # le jambon périme d'abord
    assert brief == Brief(Scope.PLUS3, "Un gratin réconfortant", pantry)
    # Les prénoms du foyer partent pour être masqués, jamais en clair (`Pseudonyms`).
    assert invention.inventor.names == [(_display_name(fabrique, kitchen.member),)]
    read = await _draft(invention, kitchen.member, draft)
    assert (read["state"], read["source"], read["title"], read["servings"]) == (
        "ready",
        "invented",
        "Gratin de courgette",
        4,
    )
    # (600 * 20 + 200 * 260 + 100 * 400) / 100 / 4 : le calcul du serveur, le modèle n'en dit rien.
    assert read["values"]["kcal"]["value"] == 260
    assert _used(fabrique, kitchen.member) == 1


async def test_a_missing_ingredient_with_the_fridge_alone_is_asked_again_once_with_its_name(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft = uuid4()
    invention.inventor.outcomes = [WITH_GRUYERE, WITHOUT_GRUYERE]

    response = await _post(invention, kitchen.member, _body(draft))

    assert response.status_code == 201, response.text
    assert response.json()["to_buy"] == []
    first, second = invention.inventor.briefs
    assert first.correction is None
    assert second.correction == Correction(Why.NEEDS_INGREDIENT, "Gruyère du test")
    assert (await _draft(invention, kitchen.member, draft))["title"] == "Poêlée de courgette au jambon"
    assert _used(fabrique, kitchen.member) == 1


async def test_what_is_still_not_held_after_one_retry_is_refused_with_why_and_the_food(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft = uuid4()
    invention.inventor.outcomes = [WITH_GRUYERE, WITH_GRUYERE]

    response = await _post(invention, kitchen.member, _body(draft))

    assert response.status_code == 409, response.text
    problem = response.json()
    assert (problem["code"], problem["why"], problem["food"]) == (
        "invention_non_tenue",
        "needs_ingredient",
        {"id": str(kitchen.gruyere), "name": "Gruyère du test"},
    )
    assert len(invention.inventor.briefs) == 2
    assert _used(fabrique, kitchen.member) == 0
    assert (await _draft(invention, kitchen.member, draft))["reason"] == "not_held"


# « Un homard thermidor » sans homard rendait un gratin sans un mot (P2C-1) : spec § 8.5, ce qui n'est pas
# tenu est dit, sans reprise, et l'usage du mois est rendu.
async def test_a_wish_that_names_a_food_the_fridge_lacks_is_refused_at_once_with_that_food(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft = uuid4()
    invention.inventor.outcomes = [WITH_GRUYERE]

    response = await _post(invention, kitchen.member, _body(draft, wish="Un gratin au gruyère"))

    assert response.status_code == 409, response.text
    problem = response.json()
    assert (problem["why"], problem["food"]) == (
        "needs_ingredient",
        {"id": str(kitchen.gruyere), "name": "Gruyère du test"},
    )
    assert len(invention.inventor.briefs) == 1
    assert _used(fabrique, kitchen.member) == 0
    assert (await _draft(invention, kitchen.member, draft))["reason"] == "not_held"


async def test_a_wish_that_names_a_food_three_purchases_allow_holds_with_it_to_buy(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    invention.inventor.outcomes = [WITH_GRUYERE]

    response = await _post(invention, kitchen.member, _body(uuid4(), "plus3", "Un gratin au gruyère"))

    assert response.status_code == 201, response.text
    assert response.json()["to_buy"] == [
        {"id": str(kitchen.gruyere), "name": "Gruyère du test", "spoken_name": "le gruyère du test"}
    ]


def _holds(fabrique: Fabrique, kitchen: Kitchen, food: UUID, *amounts: tuple[str, str]) -> None:
    """Le stock de `food` tient désormais ces quantités, une ligne chacune."""
    fabrique.admin.execute(
        "delete from public.stock_item where household_id = %s and food_id = %s",
        (kitchen.member.household, food),
    )
    for quantity, unit in amounts:
        fabrique.admin.execute(
            "insert into public.stock_item (household_id, label, food_id, quantity, unit, location)"
            " values (%s, 'Du stock', %s, %s, %s, 'frigo')",
            (kitchen.member.household, food, quantity, unit),
        )


# 300 g de courgette au frigo, une recette pour 600 g : « tu as tout ce qu'il faut » était faux (P2C-2).
async def test_with_the_fridge_alone_a_food_held_in_too_small_a_quantity_is_asked_again_then_refused(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    _holds(fabrique, kitchen, kitchen.courgette, ("300", "g"))
    invention.inventor.outcomes = [WITHOUT_GRUYERE, WITHOUT_GRUYERE]

    response = await _post(invention, kitchen.member, _body(uuid4()))

    assert response.status_code == 409, response.text
    problem = response.json()
    assert (problem["why"], problem["food"]) == (
        "needs_ingredient",
        {"id": str(kitchen.courgette), "name": "Courgette du marché"},
    )
    first, second = invention.inventor.briefs
    # Le modèle lit ce que la cuisine en a ; une quantité que le stock ne dit pas ne s'écrit pas.
    assert first.pantry == ("Jambon blanc du test", "Courgette du marché : 300 g")
    assert second.correction == Correction(Why.NEEDS_INGREDIENT, "Courgette du marché")


async def test_with_three_purchases_a_food_held_in_too_small_a_quantity_is_to_buy(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    _holds(fabrique, kitchen, kitchen.courgette, ("300", "g"))
    invention.inventor.outcomes = [WITHOUT_GRUYERE]

    response = await _post(invention, kitchen.member, _body(uuid4(), "plus3"))

    assert response.status_code == 201, response.text
    assert response.json()["to_buy"] == [
        {"id": str(kitchen.courgette), "name": "Courgette du marché", "spoken_name": "la courgette du marché"}
    ]


async def test_the_lines_of_the_stock_add_up_whatever_their_unit(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    _holds(fabrique, kitchen, kitchen.courgette, ("0.4", "kg"), ("200", "g"))
    invention.inventor.outcomes = [WITHOUT_GRUYERE]

    response = await _post(invention, kitchen.member, _body(uuid4()))

    assert response.status_code == 201, response.text
    assert response.json()["to_buy"] == []
    [brief] = invention.inventor.briefs
    assert brief.pantry == ("Jambon blanc du test", "Courgette du marché : 200 g et 0,4 kg")


async def test_an_allergen_of_the_household_is_retried_without_ever_sending_the_allergy(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    await _allergic_to_milk(invention, fabrique, kitchen)
    fabrique.admin.execute(
        "insert into public.food_allergen (food_id, contains, unverifiable) values (%s, '{}', '{}')",
        (kitchen.ham,),
    )
    invention.inventor.outcomes = [WITH_GRUYERE, WITHOUT_GRUYERE]

    response = await _post(invention, kitchen.member, _body(uuid4(), "free"))

    assert response.status_code == 201, response.text
    assert response.json()["allergy_notice"] is None
    assert invention.inventor.briefs[1].correction == Correction(Why.ALLERGEN, "Gruyère du test")
    assert "milk" not in repr(invention.inventor.briefs)


async def test_a_food_whose_allergens_are_unknown_is_refused_when_allergies_are_known(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    await _allergic_to_milk(invention, fabrique, kitchen)  # le jambon n'a aucune ligne d'allergènes
    invention.inventor.outcomes = [WITHOUT_GRUYERE, WITHOUT_GRUYERE]

    response = await _post(invention, kitchen.member, _body(uuid4(), "free"))

    assert response.status_code == 409, response.text
    assert (response.json()["why"], response.json()["food"]["id"]) == ("allergen", str(kitchen.ham))


def _with_steps(*steps: str) -> Written:
    return replace(WITHOUT_GRUYERE, steps=steps)


async def test_an_allergen_that_only_a_step_names_is_retried_then_refused_with_its_name(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    await _allergic_to_milk(invention, fabrique, kitchen)
    milk = foods.add("Lait de chamelle du test", "laits", 60)
    fabrique.admin.execute(
        "insert into public.food_allergen (food_id, contains, unverifiable) values"
        " (%s, '{}', '{}'), (%s, '{milk}', '{}')",
        (kitchen.ham, milk),
    )
    poured = _with_steps(
        "Faire revenir la courgette dans 20 cl de lait de chamelle du test 10 minutes.", STEPS[1]
    )
    invention.inventor.outcomes = [poured, poured]

    response = await _post(invention, kitchen.member, _body(uuid4(), "free"))

    assert response.status_code == 409, response.text
    assert (response.json()["why"], response.json()["food"]) == (
        "allergen",
        {"id": str(milk), "name": "Lait de chamelle du test"},
    )
    assert invention.inventor.briefs[1].correction == Correction(Why.ALLERGEN, "Lait de chamelle du test")


async def test_a_step_that_names_a_food_to_leave_out_is_not_refused(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    await _allergic_to_milk(invention, fabrique, kitchen)
    fabrique.admin.execute(
        "insert into public.food_allergen (food_id, contains, unverifiable) values (%s, '{}', '{}')",
        (kitchen.ham,),
    )
    invention.inventor.outcomes = [
        _with_steps("Faire revenir la courgette sans lait ni beurre 10 minutes.", STEPS[1])
    ]

    response = await _post(invention, kitchen.member, _body(uuid4(), "free"))

    assert response.status_code == 201, response.text
    assert len(invention.inventor.briefs) == 1


WITHOUT_HAM = Written("Gratin de courgette", 4, True, ("600 g de courgette", "200 g de gruyère"), STEPS)


async def test_meat_for_a_vegetarian_household_is_retried_with_its_name_and_the_taste_is_said(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    await _likes(invention, kitchen.member, "vegetarian")
    invention.inventor.outcomes = [WITHOUT_GRUYERE, WITHOUT_HAM]

    response = await _post(invention, kitchen.member, _body(uuid4(), "free"))

    assert response.status_code == 201, response.text
    first, second = invention.inventor.briefs
    assert first.tastes == Tastes(vegetarian=True)
    assert second.correction == Correction(Why.DIET, "Jambon blanc du test")


async def test_meat_that_only_a_step_names_is_refused_for_a_vegetarian_household(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    await _likes(invention, kitchen.member, "vegetarian")
    bacon = foods.add("Lardons fumés du test", "charcuteries", 300)
    topped = replace(WITHOUT_HAM, steps=(STEPS[0], "Parsemer de lardons fumés du test et servir."))
    invention.inventor.outcomes = [topped, topped]

    response = await _post(invention, kitchen.member, _body(uuid4(), "free"))

    assert response.status_code == 409, response.text
    assert (response.json()["why"], response.json()["food"]) == (
        "diet",
        {"id": str(bacon), "name": "Lardons fumés du test"},
    )


async def test_more_protein_is_a_preference_that_refuses_nothing(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    await _likes(invention, kitchen.member, "more_protein")
    invention.inventor.outcomes = [WITHOUT_GRUYERE]

    response = await _post(invention, kitchen.member, _body(uuid4(), "free"))

    assert response.status_code == 201, response.text
    assert [brief.tastes for brief in invention.inventor.briefs] == [Tastes(more_protein=True)]


async def test_a_recipe_the_server_cannot_read_entirely_is_retried_as_incomplete(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    vague = Written("Mystère", 4, True, ("600 g de courgette", "2 brins de zorglub"), STEPS)
    invention.inventor.outcomes = [vague, WITHOUT_GRUYERE]

    response = await _post(invention, kitchen.member, _body(uuid4()))

    assert response.status_code == 201, response.text
    assert invention.inventor.briefs[1].correction == Correction(Why.INCOMPLETE, unread="2 brins de zorglub")


async def test_the_same_invention_again_returns_the_draft_without_inventing_twice(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft = uuid4()
    invention.inventor.outcomes = [WITH_GRUYERE]
    first = await _post(invention, kitchen.member, _body(draft, "plus3"))

    again = await _post(invention, kitchen.member, _body(draft, "plus3"))

    assert again.status_code == 200, again.text
    assert again.json() == first.json()
    assert len(invention.inventor.briefs) == 1
    assert _used(fabrique, kitchen.member) == 1


async def test_another_idea_sends_the_titles_already_shown_for_the_same_wish(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    invention.inventor.outcomes = [WITHOUT_GRUYERE]

    response = await _post(
        invention, kitchen.member, _body(uuid4()) | {"exclude_titles": ["Gratin de courgette"]}
    )

    assert response.status_code == 201, response.text
    assert invention.inventor.briefs[0].excluded_titles == ("Gratin de courgette",)


async def test_a_model_that_declines_gives_the_invention_back(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft = uuid4()
    invention.inventor.outcomes = [Declined("inventer")]

    response = await _post(invention, kitchen.member, _body(draft))

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "invention_refusee"
    assert _used(fabrique, kitchen.member) == 0
    assert (await _draft(invention, kitchen.member, draft))["reason"] == "declined"


async def test_an_invention_no_admitted_link_serves_is_not_yet_possible(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft = uuid4()
    invention.inventor.outcomes = [Unavailable("inventer", UnavailableReason.IMPOSSIBLE, None)]

    response = await _post(invention, kitchen.member, _body(draft, "plus3"))

    assert response.status_code == 503, response.text
    assert response.json()["code"] == "pas_encore_possible"
    assert _used(fabrique, kitchen.member) == 0
    assert (await _draft(invention, kitchen.member, draft))["reason"] == "not_yet"


async def test_an_unavailable_model_gives_the_invention_back_and_a_new_attempt_invents(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft = uuid4()
    invention.inventor.outcomes = [Unavailable("inventer", UnavailableReason.OUTAGE, None), WITH_GRUYERE]

    response = await _post(invention, kitchen.member, _body(draft, "plus3"))

    assert response.status_code == 503, response.text
    assert response.json()["code"] == "assistant_indisponible"
    assert (await _draft(invention, kitchen.member, draft))["reason"] == "unavailable"
    again = await _post(invention, kitchen.member, _body(draft, "plus3"))
    assert again.status_code == 201, again.text
    assert _used(fabrique, kitchen.member) == 1


async def test_the_assistant_limit_says_when_it_comes_back(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    back_at = datetime.now(UTC) + timedelta(hours=2)
    invention.inventor.outcomes = [Unavailable("inventer", UnavailableReason.LIMIT, back_at)]

    response = await _post(invention, kitchen.member, _body(uuid4()))

    assert response.status_code == 429, response.text
    assert response.json()["code"] == "limite_assistant"
    assert 7000 < int(response.headers["Retry-After"]) <= 7200


async def test_an_exhausted_month_refuses_before_inventing(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique, foods: Foods
) -> None:
    invention = _invention(base, monkeypatch, cuisiner_inventions_par_mois=0)
    kitchen = _kitchen(fabrique, foods)
    draft = uuid4()

    response = await _post(invention, kitchen.member, _body(draft))

    assert response.status_code == 429, response.text
    assert response.json()["code"] == "quota_cuisiner_epuise"
    assert invention.inventor.briefs == []
    assert (await _draft(invention, kitchen.member, draft))["reason"] == "quota_exhausted"


async def test_without_a_model_nothing_is_opened(invention: Invention, fabrique: Fabrique) -> None:
    sam = _member(fabrique)
    draft = uuid4()
    invention.app.state.recipe_inventor = None

    response = await _post(invention, sam, _body(draft))

    assert response.status_code == 503, response.text
    missing = await invention.client.get(f"/api/v1/recipe-drafts/{draft}", headers=sam.headers)
    assert missing.status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"scope": "fridge", "wish": "a" * 301},
        {"scope": "fridge", "wish": ""},
        {"scope": "fridge", "wish": "   "},
        {"scope": "fridge", "wish": "Une soupe\x00"},
        {"scope": "everything", "wish": "Une soupe"},
        {"scope": "free", "wish": "Une soupe", "exclude_titles": [f"Soupe {n}" for n in range(11)]},
        {"scope": "free", "wish": "Une soupe", "exclude_titles": ["a" * 121]},
    ],
    ids=[
        "envie-trop-longue",
        "envie-vide",
        "envie-blanche",
        "caractere-de-controle",
        "perimetre-inconnu",
        "trop-de-titres-deja-proposes",
        "titre-deja-propose-trop-long",
    ],
)
async def test_a_request_out_of_bounds_is_refused_before_inventing(
    invention: Invention, fabrique: Fabrique, body: dict[str, Any]
) -> None:
    sam = _member(fabrique)

    response = await _post(invention, sam, {"id": str(uuid4()), **body})

    assert response.status_code == 422, response.text
    assert invention.inventor.briefs == []


async def test_an_identifier_taken_by_a_reading_is_refused(invention: Invention, fabrique: Fabrique) -> None:
    sam = _member(fabrique)
    draft = uuid4()
    fabrique.admin.execute(
        "insert into public.recipe_draft (id, household_id, person_id, state, source_kind)"
        " values (%s, %s, %s, 'failed', 'text')",
        (draft, sam.household, sam.person),
    )

    response = await _post(invention, sam, _body(draft))

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "identifiant_pris"
    assert invention.inventor.briefs == []


async def test_a_person_without_a_household_cannot_invent(invention: Invention, fabrique: Fabrique) -> None:
    alone = cookie(fabrique.session(fabrique.compte()))

    response = await invention.client.post(PATH, json=_body(uuid4()), headers=alone | WRITE)

    assert response.status_code == 403, response.text
    assert response.json()["code"] == "aucun_foyer"
    assert invention.inventor.briefs == []


# ── Ajuster une recette inventée ─────────────────────────────────────────────


def _adjustments(draft: UUID) -> str:
    return f"/api/v1/recipe-drafts/{draft}/adjustments"


async def _adjust(
    invention: Invention,
    member: Member,
    draft: UUID,
    version: int | None,
    phrase: str = "Sans gruyère",
    adjustment: UUID | None = None,
) -> httpx.Response:
    if_match = {} if version is None else {"If-Match": f'"v{version}"'}
    return await invention.client.post(
        _adjustments(draft),
        json={"id": str(adjustment or uuid4()), "phrase": phrase},
        headers=member.headers | WRITE | if_match,
    )


async def _invented(
    invention: Invention, member: Member, written: Written = WITH_GRUYERE, scope: str = "plus3"
) -> tuple[UUID, int]:
    """Un brouillon inventé et sa version."""
    draft = uuid4()
    invention.inventor.outcomes = [written]
    response = await _post(invention, member, _body(draft, scope))
    assert response.status_code == 201, response.text
    return draft, (await _draft(invention, member, draft))["version"]


async def test_an_adjustment_rewrites_the_invented_recipe_and_counts_as_an_invention(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft, version = await _invented(invention, kitchen.member)
    _, _, gruyere, salt = (await _draft(invention, kitchen.member, draft))["ingredients"]
    invention.inventor.outcomes = [WITHOUT_GRUYERE]

    response = await _adjust(invention, kitchen.member, draft, version, "Sans gruyère")

    assert response.status_code == 200, response.text
    assert response.json() == {
        "draft_id": str(draft),
        "version": version + 1,
        "to_buy": [],
        "allergy_notice": "unknown",
        "changes": [
            {"part": "title", "before": WITH_GRUYERE.title, "after": WITHOUT_GRUYERE.title},
            {
                "part": "ingredient",
                "change": "removed",
                "id": gruyere["id"],
                "before": gruyere["text"],
                "after": None,
            },
            {
                "part": "ingredient",
                "change": "removed",
                "id": salt["id"],
                "before": salt["text"],
                "after": None,
            },
        ],
    }
    assert response.headers["ETag"] == f'"v{version + 1}"'
    pantry = ("Jambon blanc du test", "Courgette du marché")
    assert invention.inventor.briefs[1] == Brief(Scope.PLUS3, "Sans gruyère", pantry, adjusting=WITH_GRUYERE)
    read = await _draft(invention, kitchen.member, draft)
    assert (read["title"], read["version"], read["source"]) == (
        "Poêlée de courgette au jambon",
        version + 1,
        "invented",
    )
    assert _used(fabrique, kitchen.member) == 2


async def test_an_adjustment_is_judged_like_an_invention_and_what_does_not_hold_leaves_the_recipe(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft, version = await _invented(invention, kitchen.member, WITHOUT_GRUYERE, "fridge")
    invention.inventor.outcomes = [WITH_GRUYERE, WITH_GRUYERE]

    response = await _adjust(invention, kitchen.member, draft, version, "Plus gourmand")

    assert response.status_code == 409, response.text
    assert (response.json()["code"], response.json()["why"]) == ("invention_non_tenue", "needs_ingredient")
    retried = invention.inventor.briefs[2]
    assert (retried.adjusting, retried.correction) == (
        WITHOUT_GRUYERE,
        Correction(Why.NEEDS_INGREDIENT, "Gruyère du test"),
    )
    read = await _draft(invention, kitchen.member, draft)
    assert (read["state"], read["title"], read["version"]) == ("ready", WITHOUT_GRUYERE.title, version)
    assert _used(fabrique, kitchen.member) == 1


async def test_an_adjustment_that_names_a_food_the_fridge_lacks_is_refused_at_once_and_leaves_the_recipe(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft, version = await _invented(invention, kitchen.member, WITHOUT_GRUYERE, "fridge")
    invention.inventor.outcomes = [WITH_GRUYERE]

    response = await _adjust(invention, kitchen.member, draft, version, "Avec du gruyère")

    assert response.status_code == 409, response.text
    refused = response.json()
    assert (refused["why"], refused["food"]["name"]) == ("needs_ingredient", "Gruyère du test")
    assert len(invention.inventor.briefs) == 2
    read = await _draft(invention, kitchen.member, draft)
    assert (read["state"], read["version"]) == ("ready", version)


async def test_an_adjustment_holds_the_vegetarian_household_like_an_invention(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft, version = await _invented(invention, kitchen.member, WITHOUT_HAM, "free")
    await _likes(invention, kitchen.member, "vegetarian")
    invention.inventor.outcomes = [WITHOUT_GRUYERE, WITHOUT_GRUYERE]

    response = await _adjust(invention, kitchen.member, draft, version, "Avec du jambon")

    assert response.status_code == 409, response.text
    assert response.json()["why"] == "diet"
    adjusting, retried = invention.inventor.briefs[1:]
    assert adjusting.tastes == Tastes(vegetarian=True)
    assert retried.correction == Correction(Why.DIET, "Jambon blanc du test")


async def test_the_same_adjustment_again_returns_its_version_without_inventing_again(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft, version = await _invented(invention, kitchen.member)
    adjustment = uuid4()
    invention.inventor.outcomes = [WITHOUT_GRUYERE]
    first = await _adjust(invention, kitchen.member, draft, version, adjustment=adjustment)

    again = await _adjust(invention, kitchen.member, draft, version, adjustment=adjustment)

    assert (first.status_code, again.status_code) == (200, 200), again.text
    assert again.json() == first.json()
    assert again.headers["ETag"] == first.headers["ETag"]
    assert len(invention.inventor.briefs) == 2
    assert _used(fabrique, kitchen.member) == 2


async def test_an_adjustment_of_a_version_already_changed_is_refused_before_inventing(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft, version = await _invented(invention, kitchen.member)

    response = await _adjust(invention, kitchen.member, draft, version - 1)

    assert response.status_code == 412, response.text
    assert response.headers["ETag"] == f'"v{version}"'
    assert len(invention.inventor.briefs) == 1


async def test_an_adjustment_without_if_match_is_refused_before_inventing(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft, _ = await _invented(invention, kitchen.member)

    response = await _adjust(invention, kitchen.member, draft, None)

    assert response.status_code == 428, response.text
    assert len(invention.inventor.briefs) == 1


async def test_a_change_of_the_draft_while_adjusting_refuses_it_and_gives_the_invention_back(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft, version = await _invented(invention, kitchen.member)
    invention.inventor.outcomes = [WITHOUT_GRUYERE]
    invention.inventor.meanwhile = lambda: fabrique.admin.execute(
        "update public.recipe_draft set version = version + 1 where id = %s", (draft,)
    )

    response = await _adjust(invention, kitchen.member, draft, version)

    assert response.status_code == 412, response.text
    assert response.headers["ETag"] == f'"v{version + 1}"'
    assert (await _draft(invention, kitchen.member, draft))["title"] == WITH_GRUYERE.title
    assert _used(fabrique, kitchen.member) == 1


async def test_a_twin_adjustment_written_meanwhile_is_replayed_and_gives_the_invention_back(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft, version = await _invented(invention, kitchen.member)
    adjustment = uuid4()
    invention.inventor.outcomes = [WITHOUT_GRUYERE]
    invention.inventor.meanwhile = lambda: fabrique.admin.execute(
        "update public.recipe_draft set version = version + 1, adjusted_by = %s where id = %s",
        (adjustment, draft),
    )

    response = await _adjust(invention, kitchen.member, draft, version, adjustment=adjustment)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "draft_id": str(draft),
        "version": version + 1,
        "to_buy": [
            {"id": str(kitchen.gruyere), "name": "Gruyère du test", "spoken_name": "le gruyère du test"}
        ],
        "allergy_notice": "unknown",
        "changes": [],
    }
    assert response.headers["ETag"] == f'"v{version + 1}"'
    assert (await _draft(invention, kitchen.member, draft))["title"] == WITH_GRUYERE.title
    assert _used(fabrique, kitchen.member) == 1


@pytest.mark.parametrize(
    ("state", "code"),
    [("reading", "brouillon_non_lu"), ("failed", "brouillon_non_lu"), ("kept", "brouillon_garde")],
)
async def test_only_a_ready_draft_is_adjusted(
    invention: Invention, fabrique: Fabrique, state: str, code: str
) -> None:
    sam = _member(fabrique)
    draft = uuid4()
    fabrique.admin.execute(
        "insert into public.recipe_draft"
        " (id, household_id, person_id, state, source_kind, invention_scope, lease_until)"
        " values (%s, %s, %s, %s, 'invented', 'free',"
        " case when %s = 'reading' then now() + interval '1 minute' end)",
        (draft, sam.household, sam.person, state, state),
    )

    response = await _adjust(invention, sam, draft, 1)

    assert response.status_code == 409, response.text
    assert response.json()["code"] == code
    assert invention.inventor.briefs == []


async def test_the_draft_of_another_member_of_the_household_is_not_found(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft, version = await _invented(invention, kitchen.member)
    lea = _member(fabrique, kitchen.member.household)

    response = await _adjust(invention, lea, draft, version)

    assert response.status_code == 404, response.text
    assert response.json()["code"] == "brouillon_introuvable"
    assert len(invention.inventor.briefs) == 1


async def test_a_declined_adjustment_leaves_the_recipe_and_gives_the_invention_back(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft, version = await _invented(invention, kitchen.member)
    invention.inventor.outcomes = [Declined("inventer")]

    response = await _adjust(invention, kitchen.member, draft, version)

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "invention_refusee"
    read = await _draft(invention, kitchen.member, draft)
    assert (read["state"], read["version"]) == ("ready", version)
    assert _used(fabrique, kitchen.member) == 1


async def test_a_recipe_too_long_to_adjust_is_refused_as_too_large(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft, version = await _invented(invention, kitchen.member)
    invention.inventor.outcomes = [Failure.TOO_LARGE]

    response = await _adjust(invention, kitchen.member, draft, version)

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "recette_trop_grande"
    assert _used(fabrique, kitchen.member) == 1


async def test_an_exhausted_month_refuses_the_adjustment_before_inventing(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique, foods: Foods
) -> None:
    invention = _invention(base, monkeypatch, cuisiner_inventions_par_mois=1)
    kitchen = _kitchen(fabrique, foods)
    draft, version = await _invented(invention, kitchen.member)

    response = await _adjust(invention, kitchen.member, draft, version)

    assert response.status_code == 429, response.text
    assert response.json()["code"] == "quota_cuisiner_epuise"
    assert len(invention.inventor.briefs) == 1
    assert (await _draft(invention, kitchen.member, draft))["version"] == version


async def test_without_a_model_the_adjustment_is_refused(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft, version = await _invented(invention, kitchen.member)
    invention.app.state.recipe_inventor = None

    response = await _adjust(invention, kitchen.member, draft, version)

    assert response.status_code == 503, response.text
    assert (await _draft(invention, kitchen.member, draft))["version"] == version


@pytest.mark.parametrize(
    "phrase", ["a" * 301, "", "   ", "Sans crème\x00"], ids=["trop-longue", "vide", "blanche", "controle"]
)
async def test_an_adjustment_out_of_bounds_is_refused_before_inventing(
    invention: Invention, fabrique: Fabrique, phrase: str
) -> None:
    sam = _member(fabrique)

    response = await _adjust(invention, sam, uuid4(), 1, phrase)

    assert response.status_code == 422, response.text
    assert invention.inventor.briefs == []


async def test_a_draft_invented_again_after_it_expired_does_not_replay_an_old_adjustment(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    draft, version = await _invented(invention, kitchen.member)
    adjustment = uuid4()
    invention.inventor.outcomes = [WITHOUT_GRUYERE]
    assert (
        await _adjust(invention, kitchen.member, draft, version, adjustment=adjustment)
    ).status_code == 200
    fabrique.admin.execute(
        "update public.recipe_draft set expires_at = now() - interval '1 second' where id = %s", (draft,)
    )
    invention.inventor.outcomes = [WITH_GRUYERE]
    assert (await _post(invention, kitchen.member, _body(draft, "plus3"))).status_code == 201
    reopened = (await _draft(invention, kitchen.member, draft))["version"]
    invention.inventor.outcomes = [WITHOUT_GRUYERE]

    response = await _adjust(invention, kitchen.member, draft, reopened, adjustment=adjustment)

    assert response.status_code == 200, response.text
    assert response.json()["version"] == reopened + 1
    assert len(invention.inventor.briefs) == 4
