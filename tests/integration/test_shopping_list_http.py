"""`GET /api/v1/shopping-list` de bout en bout : la liste du foyer, son estimation, son `ETag`.

Le calcul de la liste et de l'estimation a son banc en base (`tests/db/courses-lecture.test.ts`) ; ici, ce que
la route en rend, à qui, et sa lecture conditionnelle. Données inventées.
"""

import secrets
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

URL = "/api/v1/shopping-list"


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


class Shop:
    """Des aliments, un menu, des prix et des coches posés en direct ; le foyer emporte le reste."""

    def __init__(self, fabrique: Fabrique) -> None:
        self._fabrique = fabrique
        self._foods: list[UUID] = []

    def food(self, name: str, subgroup: str | None) -> UUID:
        row = self._fabrique.admin.execute(
            "insert into public.food (source, source_code, name, ciqual_subgroup)"
            " values ('ciqual', %s, %s, %s) returning id",
            (f"test-{secrets.token_hex(8)}", name, subgroup),
        ).fetchone()
        assert row is not None
        self._foods.append(row[0])  # type: ignore[arg-type]
        return row[0]  # type: ignore[return-value]

    def menu(
        self, household: UUID, title: str, needs: dict[UUID, tuple[float, str | None]]
    ) -> tuple[UUID, UUID]:
        """Une session au menu, d'une recette de 4 parts qui demande ces quantités (sans unité : pièces)."""
        admin = self._fabrique.admin
        recipe = self._fabrique.recette(household, titre=title)
        admin.execute("update public.recipe set yield_servings = 4 where id = %s", (recipe,))
        for ordinal, (food, (quantity, unit)) in enumerate(needs.items()):
            admin.execute(
                "insert into public.recipe_ingredient (recipe_id, ordinal, raw_text, food_id, qty, unit)"
                " values (%s, %s, 'un ingrédient', %s, %s, %s)",
                (recipe, ordinal, food, quantity, unit),
            )
        session = uuid4()
        admin.execute(
            "insert into public.cook_session (id, household_id, target_servings, created_on)"
            " values (%s, %s, 4, current_date)",
            (session, household),
        )
        admin.execute(
            "insert into public.cook_session_recipe (session_id, recipe_id, title_copy, servings, position)"
            " values (%s, %s, %s, 4, 1)",
            (session, recipe, title),
        )
        return recipe, session

    def price(self, household: UUID, food: UUID, euros_per_kilo: float) -> None:
        self._fabrique.admin.execute(
            "insert into public.household_price"
            " (household_id, label, food_id, unit, avg_price_eur, last_price_eur)"
            " values (%s, %s, %s, 'kg', %s, %s)",
            (household, f"prix {secrets.token_hex(4)}", food, euros_per_kilo, euros_per_kilo),
        )

    def check(self, member: Member, food: UUID, name: str, pieces: int, at: datetime) -> None:
        """Ce que fait cocher : la quantité prise sur la ligne, et au placard."""
        admin = self._fabrique.admin
        admin.execute(
            "insert into public.shopping_line"
            " (household_id, line_key, food_id, label, taken, checked_by, checked_at)"
            " values (%s, %s, %s, %s, jsonb_build_array(jsonb_build_object('amount', %s, 'unit', 'piece')),"
            " %s, %s)",
            (member.household, f"food:{food}", food, name, pieces, member.person, at),
        )
        admin.execute(
            "insert into public.stock_item (household_id, label, food_id, quantity, unit, location)"
            " values (%s, %s, %s, %s, 'u', 'frigo')",
            (member.household, name, food, pieces),
        )

    def clean(self) -> None:
        self._fabrique.admin.execute("delete from public.food where id = any(%s)", (self._foods,))


@pytest.fixture
def shop(fabrique: Fabrique) -> Iterator[Shop]:
    built = Shop(fabrique)
    yield built
    fabrique.nettoie()
    built.clean()


def _name(fabrique: Fabrique, person: UUID) -> str:
    row = fabrique.admin.execute(
        "select display_name from public.user_profile where id = %s", (person,)
    ).fetchone()
    assert row is not None
    return str(row[0])


async def test_the_household_reads_its_list_with_its_estimate(
    application: httpx.AsyncClient, fabrique: Fabrique, shop: Shop
) -> None:
    sam = _member(fabrique)
    lea = _member(fabrique, sam.household)
    rice = shop.food("Riz", None)
    zucchini = shop.food("Courgette", "légumes")
    recipe, session = shop.menu(sam.household, "Risotto", {rice: (300, "g"), zucchini: (2, None)})
    shop.price(sam.household, rice, 2.4)
    checked_at = datetime.now(UTC) - timedelta(minutes=5)
    shop.check(lea, zucchini, "Courgette", 2, checked_at)

    response = await application.get(URL, headers=sam.headers)

    assert response.status_code == 200, response.text
    body = response.json()
    other = body.pop("last_aisle_of_other")
    assert datetime.fromisoformat(other.pop("checked_at")) == checked_at
    assert other == {"person_id": str(lea.person), "aisle": "produce"}
    for_risotto = {"recipes": [{"recipe_id": str(recipe), "title": "Risotto"}], "manual": False}
    assert body == {
        "aisles": [
            {
                "aisle": "produce",
                "lines": [
                    {
                        "line_key": f"food:{zucchini}",
                        "name": "Courgette",
                        "state": "checked",
                        "to_buy": [],
                        "taken": [{"amount": 2.0, "unit": "piece"}],
                        "at_home": [{"amount": 2.0, "unit": "piece"}],
                        "at_home_unknown": False,
                        "checked_by": str(lea.person),
                        "needs": [{"session_id": str(session), "amount": 2.0, "unit": "piece"}],
                        "for": for_risotto,
                        "recurring": False,
                        "version": 1,
                    }
                ],
            },
            {
                "aisle": "other",
                "lines": [
                    {
                        "line_key": f"food:{rice}",
                        "name": "Riz",
                        "state": "to_buy",
                        "to_buy": [{"amount": 300.0, "unit": "g"}],
                        "taken": None,
                        "at_home": [],
                        "at_home_unknown": False,
                        "checked_by": None,
                        "needs": [{"session_id": str(session), "amount": 300.0, "unit": "g"}],
                        "for": for_risotto,
                        "recurring": False,
                        "version": 0,
                    }
                ],
            },
        ],
        "at_home": [],
        "counts": {"done": 1, "total": 2},
        "estimate_cents": 72,
        "checked_by": {str(lea.person): {"name": _name(fabrique, lea.person)}},
    }


async def test_the_list_answers_304_to_its_etag_until_it_changes(
    application: httpx.AsyncClient, fabrique: Fabrique, shop: Shop
) -> None:
    sam = _member(fabrique)
    rice = shop.food("Riz", None)
    shop.menu(sam.household, "Riz blanc", {rice: (300, "g")})
    first = await application.get(URL, headers=sam.headers)
    etag = {"If-None-Match": first.headers["ETag"]}

    again = await application.get(URL, headers=sam.headers | etag)
    assert again.status_code == 304
    assert again.content == b""

    shop.price(sam.household, rice, 2.4)
    changed = await application.get(URL, headers=sam.headers | etag)
    assert changed.status_code == 200
    assert changed.json()["estimate_cents"] == 72


async def test_another_household_reads_none_of_it(
    application: httpx.AsyncClient, fabrique: Fabrique, shop: Shop
) -> None:
    sam = _member(fabrique)
    neighbour = _member(fabrique)
    rice = shop.food("Riz", None)
    shop.menu(sam.household, "Riz blanc", {rice: (300, "g")})

    response = await application.get(URL, headers=neighbour.headers)

    assert response.status_code == 200
    assert response.json() == {
        "aisles": [],
        "at_home": [],
        "counts": {"done": 0, "total": 0},
        "estimate_cents": None,
        "checked_by": {},
        "last_aisle_of_other": None,
    }


async def test_a_person_without_a_household_is_refused(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    account = fabrique.compte()

    response = await application.get(URL, headers=cookie(fabrique.session(account)))

    assert response.status_code == 403
    assert response.json()["code"] == "aucun_foyer"
