"""`POST /api/v1/recipe-inventions` de bout en bout (spec Cuisiner § 8.5, § 8.6, § 4.7) : l'inventeur est
simulé ; la base, la cuisine du foyer, ses allergies, la lecture, le quota et le brouillon sont réels.

Recettes et aliments inventés.
"""

import secrets
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from fastapi import FastAPI

from popote_api.domain.recipes.invention import Scope, Why
from popote_api.domain.recipes.reading import Written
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
    """L'inventeur simulé : rend ses issues dans l'ordre et garde chaque demande."""

    outcomes: list[Written | Declined | Unavailable | Exception] = field(default_factory=list)
    briefs: list[Brief] = field(default_factory=list)
    names: list[tuple[str, ...]] = field(default_factory=list)

    async def invent(
        self, brief: Brief, *, household_id: UUID, person_id: UUID, member_names: tuple[str, ...]
    ) -> Written | Declined | Unavailable:
        self.briefs.append(brief)
        self.names.append(member_names)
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
        "to_buy": [{"id": str(kitchen.gruyere), "name": "Gruyère du test"}],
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


async def test_a_recipe_the_server_cannot_read_entirely_is_retried_as_incomplete(
    invention: Invention, fabrique: Fabrique, foods: Foods
) -> None:
    kitchen = _kitchen(fabrique, foods)
    vague = Written("Mystère", 4, True, ("600 g de courgette", "2 brins de zorglub"), STEPS)
    invention.inventor.outcomes = [vague, WITHOUT_GRUYERE]

    response = await _post(invention, kitchen.member, _body(uuid4()))

    assert response.status_code == 201, response.text
    assert invention.inventor.briefs[1].correction == Correction(Why.INCOMPLETE)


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
    ],
    ids=["envie-trop-longue", "envie-vide", "envie-blanche", "caractere-de-controle", "perimetre-inconnu"],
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
