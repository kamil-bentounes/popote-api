"""La liste de courses de bout en bout : la lire (`GET /api/v1/shopping-list`), cocher et décocher une ligne.

Le calcul de la liste, de l'estimation, du cochage et du décochage a ses bancs en base (`courses-lecture`,
`courses-cocher`, `courses-decocher` dans `tests/db/`) ; ici, ce que les routes en rendent, à qui, et leurs
conditions. Données inventées.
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
RICE_300 = {"taken": [{"amount": 300, "unit": "g"}]}
WRITE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}


def _taken_url(line_key: str) -> str:
    return f"/api/v1/shopping-lines/{line_key}/taken"


async def _gesture(
    application: httpx.AsyncClient, method: str, line_key: str, headers: dict[str, str]
) -> httpx.Response:
    """Coche (`PUT`, 300 g) ou décoche (`DELETE`) la ligne."""
    body = RICE_300 if method == "PUT" else None
    return await application.request(method, _taken_url(line_key), json=body, headers=headers | WRITE)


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


async def test_lea_checks_a_line_and_sam_sees_it(
    application: httpx.AsyncClient, fabrique: Fabrique, shop: Shop
) -> None:
    sam = _member(fabrique)
    lea = _member(fabrique, sam.household)
    rice = shop.food("Riz", None)
    shop.menu(sam.household, "Riz blanc", {rice: (300, "g")})

    response = await application.put(
        _taken_url(f"food:{rice}"), json=RICE_300, headers=lea.headers | WRITE | {"If-Match": '"v0"'}
    )

    assert response.status_code == 200, response.text
    assert response.headers["ETag"] == '"v1"'
    body = response.json()
    assert (body["outcome"], body["ready_sessions"]) == ("checked", [])
    [line] = body["shopping_list"]["aisles"][0]["lines"]
    assert (line["state"], line["taken"], line["checked_by"], line["version"]) == (
        "checked",
        [{"amount": 300.0, "unit": "g"}],
        str(lea.person),
        1,
    )
    seen_by_sam = (await application.get(URL, headers=sam.headers)).json()
    assert seen_by_sam["checked_by"] == {str(lea.person): {"name": _name(fabrique, lea.person)}}
    assert seen_by_sam["last_aisle_of_other"]["aisle"] == "other"


async def test_checking_again_is_already_done(
    application: httpx.AsyncClient, fabrique: Fabrique, shop: Shop
) -> None:
    sam = _member(fabrique)
    rice = shop.food("Riz", None)
    shop.menu(sam.household, "Riz blanc", {rice: (300, "g")})
    url = _taken_url(f"food:{rice}")
    await application.put(url, json=RICE_300, headers=sam.headers | WRITE | {"If-Match": '"v0"'})

    again = await application.put(url, json=RICE_300, headers=sam.headers | WRITE | {"If-Match": '"v0"'})

    assert again.status_code == 200, again.text
    assert again.headers["ETag"] == '"v1"'
    assert again.json()["outcome"] == "already_done"


async def test_the_last_line_makes_the_session_ready(
    application: httpx.AsyncClient, fabrique: Fabrique, shop: Shop
) -> None:
    sam = _member(fabrique)
    rice = shop.food("Riz", None)
    _, session = shop.menu(sam.household, "Riz blanc", {rice: (300, "g")})
    fabrique.admin.execute("update public.cook_session set state = 'shopping' where id = %s", (session,))

    response = await application.put(
        _taken_url(f"food:{rice}"), json=RICE_300, headers=sam.headers | WRITE | {"If-Match": '"v0"'}
    )

    assert response.status_code == 200, response.text
    assert response.json()["ready_sessions"] == [str(session)]


async def test_a_line_that_changed_answers_409_with_the_list(
    application: httpx.AsyncClient, fabrique: Fabrique, shop: Shop
) -> None:
    sam = _member(fabrique)
    lea = _member(fabrique, sam.household)
    rice = shop.food("Riz", None)
    shop.menu(sam.household, "Riz blanc", {rice: (300, "g")})
    url = _taken_url(f"food:{rice}")
    await application.put(url, json=RICE_300, headers=lea.headers | WRITE | {"If-Match": '"v0"'})

    response = await application.put(
        url,
        json={"taken": [{"amount": 250, "unit": "g"}]},
        headers=sam.headers | WRITE | {"If-Match": '"v0"'},
    )

    assert response.status_code == 409, response.text
    body = response.json()
    assert body["code"] == "ligne_changee"
    [line] = body["shopping_list"]["aisles"][0]["lines"]
    assert (line["checked_by"], line["version"]) == (str(lea.person), 1)


async def test_another_household_cannot_check_the_line(
    application: httpx.AsyncClient, fabrique: Fabrique, shop: Shop
) -> None:
    sam = _member(fabrique)
    neighbour = _member(fabrique)
    rice = shop.food("Riz", None)
    shop.menu(sam.household, "Riz blanc", {rice: (300, "g")})

    response = await application.put(
        _taken_url(f"food:{rice}"), json=RICE_300, headers=neighbour.headers | WRITE | {"If-Match": '"v0"'}
    )

    assert response.status_code == 409
    assert response.json()["shopping_list"]["aisles"] == []
    assert (await application.get(URL, headers=sam.headers)).json()["counts"] == {"done": 0, "total": 1}


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
@pytest.mark.parametrize(("if_match", "status"), [(None, 428), ('"3"', 400), ("*", 400), ('W/"v0"', 400)])
async def test_a_gesture_needs_the_version_read(
    application: httpx.AsyncClient, fabrique: Fabrique, method: str, if_match: str | None, status: int
) -> None:
    sam = _member(fabrique)
    headers = sam.headers | ({"If-Match": if_match} if if_match else {})

    response = await _gesture(application, method, f"food:{uuid4()}", headers)

    assert response.status_code == status, response.text


@pytest.mark.parametrize(
    "taken",
    [
        [{"amount": 0, "unit": "g"}],
        [{"amount": -1, "unit": "g"}],
        [{"amount": 100_001, "unit": "g"}],
        [{"amount": 10_001, "unit": "cl"}],
        [{"amount": 1_001, "unit": "piece"}],
        [{"amount": 1, "unit": "kg"}],
        [{"amount": "300", "unit": "g"}],
        [{"amount": 300, "unit": "g", "note": "bio"}],
        [{"amount": 300, "unit": "g"}, {"amount": 1, "unit": "g"}],
        [{"amount": 1, "unit": "g"}, {"amount": 1, "unit": "cl"}, {"amount": 1, "unit": "piece"}],
        [],
    ],
)
async def test_a_taken_quantity_out_of_bounds_is_422(
    application: httpx.AsyncClient, fabrique: Fabrique, taken: list[dict[str, object]]
) -> None:
    sam = _member(fabrique)

    response = await application.put(
        _taken_url(f"food:{uuid4()}"),
        json={"taken": taken},
        headers=sam.headers | WRITE | {"If-Match": '"v0"'},
    )

    assert response.status_code == 422, response.text


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
@pytest.mark.parametrize("line_key", ["riz", "food:pas-un-uuid", "label:Riz", f"label:{'x' * 81}"])
async def test_a_malformed_line_key_is_422(
    application: httpx.AsyncClient, fabrique: Fabrique, method: str, line_key: str
) -> None:
    sam = _member(fabrique)

    response = await _gesture(application, method, line_key, sam.headers | {"If-Match": '"v0"'})

    assert response.status_code == 422, response.text


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
async def test_a_person_without_a_household_cannot_touch_a_line(
    application: httpx.AsyncClient, fabrique: Fabrique, method: str
) -> None:
    account = fabrique.compte()

    response = await _gesture(
        application, method, f"food:{uuid4()}", cookie(fabrique.session(account)) | {"If-Match": '"v0"'}
    )

    assert response.status_code == 403
    assert response.json()["code"] == "aucun_foyer"


async def test_lea_unchecks_the_line_sam_checked(
    application: httpx.AsyncClient, fabrique: Fabrique, shop: Shop
) -> None:
    sam = _member(fabrique)
    lea = _member(fabrique, sam.household)
    rice = shop.food("Riz", None)
    shop.menu(sam.household, "Riz blanc", {rice: (300, "g")})
    key = f"food:{rice}"
    await _gesture(application, "PUT", key, sam.headers | {"If-Match": '"v0"'})

    response = await _gesture(application, "DELETE", key, lea.headers | {"If-Match": '"v1"'})

    assert response.status_code == 200, response.text
    assert response.headers["ETag"] == '"v2"'
    body = response.json()
    assert (body["outcome"], body["removed"], body["kept"]) == (
        "unchecked",
        [{"amount": 300.0, "unit": "g"}],
        [],
    )
    [line] = body["shopping_list"]["aisles"][0]["lines"]
    assert (line["state"], line["taken"], line["checked_by"], line["version"]) == ("to_buy", None, None, 2)


async def test_unchecking_what_the_pantry_used_keeps_it(
    application: httpx.AsyncClient, fabrique: Fabrique, shop: Shop
) -> None:
    sam = _member(fabrique)
    rice = shop.food("Riz", None)
    shop.menu(sam.household, "Riz blanc", {rice: (300, "g")})
    key = f"food:{rice}"
    await _gesture(application, "PUT", key, sam.headers | {"If-Match": '"v0"'})
    fabrique.admin.execute("update public.stock_item set quantity = 100 where shopping_line_id = %s", (key,))

    response = await _gesture(application, "DELETE", key, sam.headers | {"If-Match": '"v1"'})

    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["removed"], body["kept"]) == (
        [{"amount": 100.0, "unit": "g"}],
        [{"amount": 200.0, "unit": "g"}],
    )


async def test_unchecking_again_is_already_done(
    application: httpx.AsyncClient, fabrique: Fabrique, shop: Shop
) -> None:
    sam = _member(fabrique)
    rice = shop.food("Riz", None)
    shop.menu(sam.household, "Riz blanc", {rice: (300, "g")})
    key = f"food:{rice}"
    await _gesture(application, "PUT", key, sam.headers | {"If-Match": '"v0"'})
    await _gesture(application, "DELETE", key, sam.headers | {"If-Match": '"v1"'})

    again = await _gesture(application, "DELETE", key, sam.headers | {"If-Match": '"v1"'})

    assert again.status_code == 200, again.text
    assert again.headers["ETag"] == '"v2"'
    assert (again.json()["outcome"], again.json()["removed"], again.json()["kept"]) == (
        "already_done",
        [],
        [],
    )


async def test_unchecking_a_stale_version_answers_409_with_the_list(
    application: httpx.AsyncClient, fabrique: Fabrique, shop: Shop
) -> None:
    sam = _member(fabrique)
    rice = shop.food("Riz", None)
    shop.menu(sam.household, "Riz blanc", {rice: (300, "g")})
    key = f"food:{rice}"
    await _gesture(application, "PUT", key, sam.headers | {"If-Match": '"v0"'})

    response = await _gesture(application, "DELETE", key, sam.headers | {"If-Match": '"v0"'})

    assert response.status_code == 409, response.text
    body = response.json()
    assert body["code"] == "ligne_changee"
    [line] = body["shopping_list"]["aisles"][0]["lines"]
    assert (line["state"], line["version"]) == ("checked", 1)
